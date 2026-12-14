"""Pre-planner diffstat, planner prompt assembly, agent run, and add-patch apply.

Captures a capped ``git diff --stat`` against the pre-measurement winning tree
or ``HEAD`` before the worktree is restored. The planner agent runs in the
project root with one repair retry. ``tasks.json`` and ``objectives.json`` are
snapshotted like a gate replan and restored when they drift.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.agent_reply import joined_assistant_text
from cyclopsctl.budget import RunBudget
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_objectives import (
    IterationObjective,
    Measurement,
    load_objective,
    plateau_streak,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.iteration_tree import (
    denied_iteration_path,
    matches_iteration_patterns,
    restore_winning_tree,
)
from cyclopsctl.memory import record_runtime_fact
from cyclopsctl.phases.replan_patch import read_snapshot_bytes, restore_snapshot_bytes
from cyclopsctl.routing import ModelTier, legacy_score_to_tier, normalize_model_tier
from cyclopsctl.runner import (
    AgentRunError,
    CreateAgentFn,
    SendFn,
    WaitFn,
    cancel_run,
    create_local_agent,
    invoke_send,
    send_and_wait,
)
from cyclopsctl.sdk_bridge import ensure_bridge_timeout_covers
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.tasks.lock import planner_apply_lock
from cyclopsctl.tasks.models import resolve_replan_model
from cyclopsctl.tasks.parse_prd import ParsePrdError, extract_json_text
from cyclopsctl.tasks.store import (
    CircularDependencyError,
    load_tasks_document,
    merge_complexity_rows,
    resolve_tasks_json_path,
    save_tasks_document,
    validate_no_circular_dependencies,
)

PACKAGE_ROOT = Path(__file__).resolve().parent
ITERATE_PROMPT_TEMPLATE = PACKAGE_ROOT / "templates" / "iterate-prompt.md"
DOMAIN_RESEARCH_TEMPLATE = PACKAGE_ROOT / "templates" / "iteration-domain-research.md"
DOMAIN_LEAN_TEMPLATE = PACKAGE_ROOT / "templates" / "iteration-domain-lean.md"
_PLAN_STRATEGIES = frozenset({"exploit", "explore", "falsify", "formalize"})
_MAX_HYPOTHESIS_LEN = 500

logger = logging.getLogger(__name__)

_DIFFSTAT_MAX_LINES = 100
_LEDGER_DIFFSTAT_MAX_LINES = 20
_LEDGER_MAX_ENTRIES = 20
_LOG_TAIL_LINES = 200
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_PLAN_PHASE = "iteration-plan"
_BARREN_STOP = 2
_PLANNER_TOOLS: tuple[str, ...] = ("read", "grep", "glob", "ls")
ITERATION_LEDGER_REL = Path(".cyclopsctl/logs/iteration-ledger.jsonl")

IterationPlanOutcome = Literal["applied", "barren", "stopped"]


def capture_pre_planner_diffstat(
    project_root: Path,
    *,
    baseline_tree: str | None,
    preserve_paths: Sequence[str] = (),
    run_git: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> str:
    """Diff the worktree against ``baseline_tree``, or ``HEAD`` when that is null.

    Paths on the winning-commit denylist and paths matching ``preserve_paths``
    are omitted from the code diffstat. When preserved files changed, a one-line
    footer lists them. The code diffstat is capped at 100 lines. When git is
    unavailable, logs one warning and returns ``""``.
    """
    runner = run_git or _git
    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("iteration pre-planner diffstat skipped: %s", reason)

    root = Path(project_root)
    base_env = os.environ.copy()
    inside = runner(["git", "rev-parse", "--is-inside-work-tree"], root, base_env)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        warn("git worktree is not available")
        return ""

    baseline = (baseline_tree or "").strip() or None
    if baseline is None:
        head = runner(["git", "rev-parse", "--verify", "HEAD"], root, base_env)
        if head.returncode != 0:
            baseline = _EMPTY_TREE
        else:
            baseline = (head.stdout or "").strip() or _EMPTY_TREE

    paths = _changed_paths(root, baseline, base_env, runner, warn)
    preserved = [
        path for path in paths if matches_iteration_patterns(path, preserve_paths)
    ]
    code_paths = [path for path in paths if path not in set(preserved)]
    if not code_paths and not preserved:
        return ""

    lines: list[str] = []
    if code_paths:
        stat = runner(
            ["git", "diff", "--stat", "--no-renames", baseline, "--", *code_paths],
            root,
            base_env,
        )
        if stat.returncode != 0:
            warn(_git_reason("diff", stat))
            return ""

        lines = [line for line in (stat.stdout or "").splitlines() if line.strip()]
        shown = _paths_in_diffstat(lines)
        for path in code_paths:
            if path in shown:
                continue
            extra = _untracked_diffstat_line(root, path, runner, base_env)
            if extra is not None:
                insert_at = max(len(lines) - 1, 0) if lines else 0
                lines.insert(insert_at, extra)

        if len(lines) > _DIFFSTAT_MAX_LINES:
            lines = lines[:_DIFFSTAT_MAX_LINES]
            lines.append(f"... diffstat truncated at {_DIFFSTAT_MAX_LINES} lines")

    if preserved:
        listed = ", ".join(sorted(preserved))
        lines.append(f"Preserved artifacts updated: {listed}")
    return "\n".join(lines)


class IterationPlanError(Exception):
    """Invalid planner inputs, a rejected patch, or a missing bundled template."""


class IterationPlanPatchError(IterationPlanError):
    """The planner patch is invalid and was not written."""


_ADD_TASK_FIELDS = frozenset(
    {
        "title",
        "description",
        "details",
        "testStrategy",
        "priority",
        "dependencies",
        "complexity",
        "modelTier",
    }
)
_FORBIDDEN_TASK_FIELDS = frozenset(
    {"attempt", "phase", "executor", "executorReason", "needsRepo", "resultPath"}
)


@dataclass(frozen=True)
class AppliedIterationPlan:
    """Ids written by a planner patch."""

    summary: str
    added_ids: tuple[int, ...]
    promoted_id: int | None
    attempt: int


@dataclass(frozen=True)
class IterationPlanSnapshot:
    """Bytes of ``tasks.json`` and ``objectives.json`` before the planner runs."""

    tasks: bytes | None
    objectives: bytes | None


@dataclass(frozen=True)
class IterationPlanRun:
    """Outcome of one ``run_iteration_planner`` call."""

    outcome: IterationPlanOutcome
    barren_plans: int
    added_ids: tuple[int, ...] = ()
    reason: str | None = None
    summary: str | None = None
    attempt: int | None = None
    hypothesis: str | None = None
    strategy: str | None = None


def _substitute_placeholders(text: str, mapping: Mapping[str, str]) -> str:
    rendered = text
    for key, value in mapping.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
    return rendered


def load_iterate_prompt_template() -> str:
    if not ITERATE_PROMPT_TEMPLATE.is_file():
        raise IterationPlanError(
            f"iterate prompt template not found: {ITERATE_PROMPT_TEMPLATE}"
        )
    return ITERATE_PROMPT_TEMPLATE.read_text(encoding="utf-8")


def format_score_series(measurements: Sequence[Measurement]) -> str:
    """JSON score series: ``n``, ``ok``, and ``score`` or ``error`` per record."""
    series: list[dict[str, Any]] = []
    for item in measurements:
        entry: dict[str, Any] = {"n": item.n, "ok": item.ok}
        if item.ok:
            entry["score"] = item.score
        else:
            entry["error"] = item.error
            if item.failure_kind is not None:
                entry["failure_kind"] = item.failure_kind
        if item.stage_durations:
            entry["stage_durations"] = dict(item.stage_durations)
        series.append(entry)
    return json.dumps(series, indent=2, ensure_ascii=False)


def planner_objective_json(objective: IterationObjective) -> str:
    """Objective fields for the planner prompt (no embedded measurements list)."""
    payload = objective.to_dict()
    payload.pop("measurements", None)
    return json.dumps(payload, indent=2, ensure_ascii=False)


def resolve_iteration_ledger_path(project_root: Path) -> Path:
    """``.cyclopsctl/logs/iteration-ledger.jsonl`` under *project_root*."""
    return (project_root.resolve() / ITERATION_LEDGER_REL).resolve()


def _trim_ledger_diffstat(diffstat: str | None) -> str:
    text = (diffstat or "").strip()
    if not text:
        return ""
    lines = text.splitlines()
    if len(lines) <= _LEDGER_DIFFSTAT_MAX_LINES:
        return "\n".join(lines)
    kept = lines[:_LEDGER_DIFFSTAT_MAX_LINES]
    kept.append(f"... ({len(lines) - _LEDGER_DIFFSTAT_MAX_LINES} more lines)")
    return "\n".join(kept)


def append_iteration_ledger(
    project_root: Path,
    *,
    tag: str,
    kind: Literal["measure", "plan"],
    n: int | None = None,
    attempt: int | None = None,
    diffstat: str | None = None,
    summary: str | None = None,
    timestamp: datetime | None = None,
    ledger_path: Path | None = None,
    valid: bool | None = None,
    constraints: Mapping[str, bool] | None = None,
    hypothesis: str | None = None,
    strategy: str | None = None,
    failure_kind: str | None = None,
    stage_durations: Mapping[str, float] | None = None,
    exit_code: int | None = None,
    timeout_seconds: float | None = None,
    notes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Append one compact experiment-ledger line for the planner."""
    ts = timestamp or datetime.now(timezone.utc)
    record: dict[str, Any] = {
        "time": ts.isoformat(),
        "tag": tag.strip(),
        "kind": kind,
    }
    if n is not None:
        record["n"] = n
    if attempt is not None:
        record["attempt"] = attempt
    trimmed = _trim_ledger_diffstat(diffstat)
    if trimmed:
        record["diffstat"] = trimmed
    if summary and summary.strip():
        record["summary"] = summary.strip()
    if valid is not None:
        record["valid"] = valid
    if constraints:
        record["constraints"] = {str(key): bool(value) for key, value in constraints.items()}
    cleaned_hypothesis = (hypothesis or "").strip()
    if cleaned_hypothesis:
        record["hypothesis"] = cleaned_hypothesis
    if strategy:
        record["strategy"] = strategy
    if failure_kind and failure_kind.strip():
        record["failure_kind"] = failure_kind.strip()
    if stage_durations:
        record["stage_durations"] = {
            str(k): round(float(v), 2) for k, v in stage_durations.items()
        }
    if exit_code is not None and not isinstance(exit_code, bool):
        record["exit_code"] = int(exit_code)
    if timeout_seconds is not None and not isinstance(timeout_seconds, bool):
        record["timeout_seconds"] = float(timeout_seconds)
    cleaned_notes = [note.strip() for note in (notes or ()) if isinstance(note, str) and note.strip()]
    if cleaned_notes:
        record["notes"] = cleaned_notes

    path = ledger_path or resolve_iteration_ledger_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
    return record


def load_iteration_ledger(
    project_root: Path,
    *,
    tag: str,
    ledger_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Read ledger records for *tag*; ignore corrupt lines cleanly."""
    path = ledger_path or resolve_iteration_ledger_path(project_root)
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("tag") == tag:
            entries.append(payload)
    return entries


def format_parts_comparison(
    best_measurement: Measurement | None,
    latest_measurement: Measurement | None,
) -> str:
    """JSON comparison of ``parts`` between ``best`` and ``latest`` measurements."""
    best_parts = best_measurement.parts if best_measurement is not None else {}
    latest_parts = latest_measurement.parts if latest_measurement is not None else {}
    keys = sorted(set(best_parts) | set(latest_parts))
    if not keys:
        return "{}"
    comparison: dict[str, dict[str, Any]] = {}
    for key in keys:
        entry: dict[str, Any] = {}
        has_best = key in best_parts
        has_latest = key in latest_parts
        if has_best:
            entry["best"] = best_parts[key]
        if has_latest:
            entry["latest"] = latest_parts[key]
        if (
            has_best
            and has_latest
            and isinstance(best_parts[key], (int, float))
            and not isinstance(best_parts[key], bool)
            and isinstance(latest_parts[key], (int, float))
            and not isinstance(latest_parts[key], bool)
        ):
            entry["delta"] = round(float(latest_parts[key]) - float(best_parts[key]), 6)
        comparison[key] = entry
    return json.dumps(comparison, indent=2, ensure_ascii=False)


def format_experiment_ledger(
    objective: IterationObjective,
    tasks: Sequence[Any],
    ledger_entries: Sequence[dict[str, Any]] = (),
    *,
    max_entries: int = _LEDGER_MAX_ENTRIES,
) -> str:
    """Build a compact JSON cross-attempt ledger for the planner prompt."""
    tasks_by_attempt: dict[int, list[str]] = {}
    for task in tasks:
        if not isinstance(task, dict):
            continue
        attempt_val = task.get("attempt")
        if isinstance(attempt_val, bool) or not isinstance(attempt_val, int):
            continue
        title = str(task.get("title", "")).strip()
        if title:
            tasks_by_attempt.setdefault(attempt_val, []).append(title)

    measure_meta_by_n: dict[int, dict[str, Any]] = {}
    plan_summary_by_attempt: dict[int, str] = {}
    plan_meta_by_attempt: dict[int, dict[str, Any]] = {}
    for entry in ledger_entries:
        kind = entry.get("kind")
        if kind == "measure":
            n_val = entry.get("n")
            if isinstance(n_val, int) and not isinstance(n_val, bool):
                measure_meta_by_n[n_val] = entry
        elif kind == "plan":
            att_val = entry.get("attempt")
            if isinstance(att_val, int) and not isinstance(att_val, bool):
                plan_meta_by_attempt[att_val] = entry
                summary = entry.get("summary")
                if isinstance(summary, str) and summary.strip():
                    plan_summary_by_attempt[att_val] = summary.strip()

    best_n = objective.best.n if objective.best is not None else None
    measurements = objective.measurements[-max(1, max_entries) :]
    rows: list[dict[str, Any]] = []
    for item in measurements:
        meta = measure_meta_by_n.get(item.n, {})
        attempt_num = meta.get("attempt")
        if not isinstance(attempt_num, int) or isinstance(attempt_num, bool):
            attempt_num = 0 if item.n == 0 else (item.n if item.n in tasks_by_attempt else None)

        row: dict[str, Any] = {
            "n": item.n,
            "ok": item.ok,
            "is_best": best_n is not None and item.n == best_n,
        }
        if item.ok:
            row["score"] = item.score
        else:
            row["error"] = item.error
            if item.failure_kind is not None:
                row["failure_kind"] = item.failure_kind
            if item.exit_code is not None:
                row["exit_code"] = item.exit_code
            if item.timeout_seconds is not None:
                row["timeout_seconds"] = item.timeout_seconds
        if item.stage_durations:
            row["stage_durations"] = dict(item.stage_durations)
        if item.parts:
            row["parts"] = dict(item.parts)
        if attempt_num is not None:
            row["attempt"] = attempt_num
            if attempt_num in plan_summary_by_attempt:
                row["plan_summary"] = plan_summary_by_attempt[attempt_num]
            if attempt_num in tasks_by_attempt:
                row["tasks"] = tasks_by_attempt[attempt_num]
        diffstat_text = meta.get("diffstat")
        if isinstance(diffstat_text, str) and diffstat_text.strip():
            row["diffstat"] = diffstat_text.strip()
        meta_notes = meta.get("notes")
        if isinstance(meta_notes, list):
            cleaned_meta_notes = [n.strip() for n in meta_notes if isinstance(n, str) and n.strip()]
            if cleaned_meta_notes:
                row["notes"] = cleaned_meta_notes
        if not item.valid:
            row["valid"] = False
        if item.constraints:
            row["constraints"] = dict(item.constraints)
        if item.hypothesis:
            row["hypothesis"] = item.hypothesis
        if item.strategy:
            row["strategy"] = item.strategy
        _copy_ledger_research_fields(row, meta)
        if isinstance(attempt_num, int):
            _copy_ledger_research_fields(row, plan_meta_by_attempt.get(attempt_num, {}))
        if item.samples is not None:
            row["samples"] = list(item.samples)
        if item.cost is not None:
            row["cost"] = item.cost
        rows.append(row)
    return json.dumps(rows, indent=2, ensure_ascii=False)


def build_iteration_planner_prompt(
    *,
    objective_json: str,
    measure_command: str,
    best_json: str,
    latest_measurement_json: str,
    score_series_json: str,
    pre_restore_diffstat: str,
    measure_log_tail: str,
    task_summaries_json: str,
    max_new_tasks: int,
    parts_comparison_json: str = "{}",
    experiment_ledger_json: str = "[]",
    objective: IterationObjective | None = None,
) -> str:
    """Render ``iterate-prompt.md`` with planner inputs from cyclopsctl."""
    diffstat = (pre_restore_diffstat or "").strip() or "(empty)"
    log_tail = (measure_log_tail or "").strip() or "(no measure log captured)"
    best = (best_json or "").strip() or "null"
    parts_comparison = (parts_comparison_json or "").strip() or "{}"
    experiment_ledger = (experiment_ledger_json or "").strip() or "[]"
    rendered = _substitute_placeholders(
        load_iterate_prompt_template(),
        {
            "OBJECTIVE_JSON": objective_json.strip() or "{}",
            "MEASURE_COMMAND": measure_command.strip() or "(none)",
            "BEST_JSON": best,
            "LATEST_MEASUREMENT_JSON": latest_measurement_json.strip() or "{}",
            "PARTS_COMPARISON_JSON": parts_comparison,
            "SCORE_SERIES_JSON": score_series_json.strip() or "[]",
            "EXPERIMENT_LEDGER_JSON": experiment_ledger,
            "PRE_RESTORE_DIFFSTAT": diffstat,
            "MEASURE_LOG_TAIL": log_tail,
            "TASK_SUMMARIES_JSON": task_summaries_json.strip() or "[]",
            "MAX_NEW_TASKS": str(max(1, int(max_new_tasks))),
            "TIMEOUT_DIAGNOSTIC_SECTION": _timeout_diagnostic_section(objective),
            "STAGNATION_PIVOT_SECTION": _stagnation_pivot_section(objective),
            "DOMAIN_GUIDANCE": _domain_guidance(objective),
        },
    )
    return rendered


def render_iteration_planner_prompt(
    objective: IterationObjective,
    **kwargs: Any,
) -> str:
    """Render the planner prompt, including pivot and domain sections."""
    return build_iteration_planner_prompt(objective=objective, **kwargs)


def parse_iteration_plan_reply(source: Any) -> dict[str, Any]:
    """Parse a planner reply, including optional hypothesis and strategy."""
    return parse_iteration_plan_patch(source)


def parse_iteration_plan_patch(source: Any) -> dict[str, Any]:
    """Parse ``{summary, ops}`` from text or an agent run result."""
    if isinstance(source, str):
        text = source
    else:
        text = joined_assistant_text(source)
    try:
        json_text = extract_json_text(text)
    except ParsePrdError as exc:
        raise IterationPlanPatchError(str(exc)) from exc
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise IterationPlanPatchError(f"invalid JSON in planner patch: {exc}") from exc
    return _require_patch_shape(payload)


def capture_iteration_plan_snapshot(project_root: Path) -> IterationPlanSnapshot:
    """Read ``tasks.json`` and ``objectives.json`` before the planner agent runs."""
    root = project_root.resolve()
    return IterationPlanSnapshot(
        tasks=read_snapshot_bytes(resolve_tasks_json_path(root)),
        objectives=read_snapshot_bytes(resolve_objectives_path(root)),
    )


def run_iteration_planner(
    project_root: Path,
    *,
    tag: str,
    config: Any,
    api_key: str | None = None,
    pre_restore_diffstat: str | None = None,
    list_models: Callable[..., Any] | None = None,
    create_agent: CreateAgentFn | None = None,
    send_fn: SendFn | None = None,
    wait_fn: WaitFn | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> IterationPlanRun:
    """Run the local planner once, with one repair retry on an invalid patch.

    Empty ops and a failed repair increment ``barrenPlans``. A timeout or agent
    error increments it without a retry. At ``barrenPlans >= 2`` the objective
    is ``stopped`` / ``planner``, the winning tree is restored, and a runtime
    fact is recorded. Ctrl+C applies nothing, restores nothing, and raises
    ``RunInterruptedError`` for the caller to exit 130.
    """
    root = project_root.resolve()
    settings = _iteration_settings(config)
    model = resolve_replan_model(
        settings.model,
        api_key=api_key,
        list_models=list_models,
        log_fn=lambda line: logger.info("%s", line),
    )
    ensure_bridge_timeout_covers(float(settings.plan_timeout_seconds))
    budget = RunBudget(
        phase=_PLAN_PHASE,
        deadline_seconds=float(settings.plan_timeout_seconds),
        idle_seconds=None,
    )
    prompt = _planner_prompt(
        root,
        tag,
        max_new_tasks=settings.max_new_tasks,
        pre_restore_diffstat=pre_restore_diffstat,
    )

    def _attempt(prompt_text: str) -> tuple[str, IterationPlanSnapshot]:
        return _one_planner_attempt(
            root,
            prompt=prompt_text,
            model=model,
            api_key=api_key,
            budget=budget,
            create_agent=create_agent,
            send_fn=send_fn,
            wait_fn=wait_fn,
            stop_requested=stop_requested,
        )

    try:
        reply, snapshot = _attempt(prompt)
    except AgentRunError as exc:
        _reraise_interrupt(exc)
        return _record_barren(root, tag, reason=str(exc))

    try:
        return _accept_planner_reply(
            root,
            tag,
            reply,
            snapshot=snapshot,
            max_new_tasks=settings.max_new_tasks,
        )
    except IterationPlanPatchError as exc:
        repair = _repair_prompt(invalid_response=reply, error_message=str(exc))
        try:
            repaired, repaired_snapshot = _attempt(repair)
        except AgentRunError as agent_exc:
            _reraise_interrupt(agent_exc)
            return _record_barren(root, tag, reason=str(agent_exc))
        try:
            return _accept_planner_reply(
                root,
                tag,
                repaired,
                snapshot=repaired_snapshot,
                max_new_tasks=settings.max_new_tasks,
            )
        except IterationPlanPatchError as repair_exc:
            return _record_barren(root, tag, reason=str(repair_exc))


def apply_iteration_plan_patch(
    project_root: Path,
    patch: Any,
    *,
    tag: str,
    max_new_tasks: int,
    snapshot: IterationPlanSnapshot | None = None,
) -> AppliedIterationPlan:
    """Validate an ``add``-only planner patch and persist it under one lock.

    New tasks share ``attempt`` = one more than the highest attempt already in
    the tag (or ``1``). They are stored as ``deferred``. The lowest new task
    whose dependencies are already ``done`` is promoted to ``pending``.
    ``barrenPlans`` on the tag objective is reset to 0 after a successful add.
    An empty ``ops`` list is not applied and does not change either file.
    """
    if max_new_tasks < 1:
        raise IterationPlanPatchError(
            f"max_new_tasks must be at least 1 (got: {max_new_tasks})"
        )
    parsed = patch if _is_patch_dict(patch) else parse_iteration_plan_patch(patch)

    root = project_root.resolve()
    tasks_path = resolve_tasks_json_path(root)
    objectives_path = resolve_objectives_path(root)

    with planner_apply_lock(tasks_path, objectives_path):
        if snapshot is not None:
            _reject_if_plan_drifted(root, snapshot)
        if not parsed["ops"]:
            raise IterationPlanPatchError(
                "planner patch ops is empty; nothing was applied"
            )
        document = load_tasks_document(tasks_path)
        tag_data = document.get(tag)
        if not isinstance(tag_data, dict):
            raise IterationPlanPatchError(f"tag not found in tasks document: {tag}")
        raw_tasks = tag_data.get("tasks")
        if not isinstance(raw_tasks, list):
            raise IterationPlanPatchError(f"tag {tag!r} is missing a tasks array")
        tasks = [dict(task) for task in raw_tasks if isinstance(task, dict)]

        objective = load_objective(objectives_path, tag)
        if objective is None:
            raise IterationPlanPatchError(
                f"no iteration objective for tag {tag!r}"
            )

        added, promoted, attempt, complexity_rows = _apply_add_ops(
            tasks,
            parsed["ops"],
            max_new_tasks=max_new_tasks,
        )
        try:
            validate_no_circular_dependencies(tasks)
        except CircularDependencyError as exc:
            raise IterationPlanPatchError(str(exc)) from exc

        tag_entry = dict(tag_data)
        tag_entry["tasks"] = tasks
        document[tag] = tag_entry
        save_tasks_document(tasks_path, document, validate_cycles=False)
        objective.barren_plans = 0
        save_objective(objectives_path, tag, objective)
        if complexity_rows:
            merge_complexity_rows(root, tag, complexity_rows)

    return AppliedIterationPlan(
        summary=parsed["summary"],
        added_ids=tuple(added),
        promoted_id=promoted,
        attempt=attempt,
    )


def _iteration_settings(config: Any) -> IterationConfig:
    settings = getattr(config, "iteration", config)
    if isinstance(settings, IterationConfig):
        return settings
    return IterationConfig()


def _planner_prompt(
    project_root: Path,
    tag: str,
    *,
    max_new_tasks: int,
    pre_restore_diffstat: str | None = None,
) -> str:
    objective = load_objective(resolve_objectives_path(project_root), tag)
    if objective is None:
        raise IterationPlanError(f"no iteration objective for tag {tag!r}")
    document = load_tasks_document(resolve_tasks_json_path(project_root))
    tag_data = document.get(tag)
    if not isinstance(tag_data, dict) or not isinstance(tag_data.get("tasks"), list):
        raise IterationPlanError(f"tag not found in tasks document: {tag}")
    latest = objective.measurements[-1] if objective.measurements else None
    best = objective.best
    best_measurement = (
        next((item for item in objective.measurements if item.n == best.n), None)
        if best is not None
        else None
    )
    diffstat_text = (
        pre_restore_diffstat
        if pre_restore_diffstat is not None
        else capture_pre_planner_diffstat(
            project_root,
            baseline_tree=best.tree if best is not None else None,
            preserve_paths=objective.preserve_paths,
        )
    )
    ledger_entries = load_iteration_ledger(project_root, tag=tag)
    return build_iteration_planner_prompt(
        objective_json=planner_objective_json(objective),
        measure_command=objective.measure,
        best_json=json.dumps(best.to_dict(), indent=2) if best is not None else "null",
        latest_measurement_json=json.dumps(latest.to_dict(), indent=2) if latest is not None else "{}",
        parts_comparison_json=format_parts_comparison(best_measurement, latest),
        score_series_json=format_score_series(objective.measurements),
        experiment_ledger_json=format_experiment_ledger(
            objective,
            tag_data["tasks"],
            ledger_entries,
        ),
        pre_restore_diffstat=diffstat_text,
        measure_log_tail=_measure_log_tail(project_root, latest.log if latest is not None else None),
        task_summaries_json=json.dumps(
            _task_summaries(tag_data["tasks"]),
            indent=2,
            ensure_ascii=False,
        ),
        max_new_tasks=max_new_tasks,
        objective=objective,
    )


def _task_summaries(tasks: list[Any]) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        entry: dict[str, Any] = {
            "id": task.get("id"),
            "title": task.get("title", ""),
            "status": task.get("status", ""),
        }
        if task.get("attempt") is not None:
            entry["attempt"] = task.get("attempt")
        summaries.append(entry)
    return summaries


def _measure_log_tail(project_root: Path, relative: str | None) -> str:
    if not relative:
        return ""
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        return ""
    target = project_root / path
    if not target.is_file():
        return ""
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-_LOG_TAIL_LINES:])


def _one_planner_attempt(
    project_root: Path,
    *,
    prompt: str,
    model: Any,
    api_key: str | None,
    budget: RunBudget,
    create_agent: CreateAgentFn | None,
    send_fn: SendFn | None,
    wait_fn: WaitFn | None,
    stop_requested: Callable[[], bool] | None,
) -> tuple[str, IterationPlanSnapshot]:
    snapshot = capture_iteration_plan_snapshot(project_root)
    agent = create_local_agent(
        model=model,
        project_root=project_root,
        api_key=api_key,
        create_agent=create_agent,
        tools=list(_PLANNER_TOOLS),
    )
    captured: dict[str, Any] = {}

    def _capturing_send(agent_obj: Any, prompt_text: str) -> Any:
        run = invoke_send(agent_obj, prompt_text, send_fn)
        captured["run"] = run
        return run

    reply = ""
    try:
        result = send_and_wait(
            agent,
            prompt,
            phase=_PLAN_PHASE,
            send_fn=_capturing_send,
            wait_fn=wait_fn,
            budget=budget,
            stop_requested=stop_requested,
        )
        # Read before close. GetRunConversation fails after CloseAgent, and
        # Run.result is only the last assistant segment.
        reply = joined_assistant_text(captured.get("run")).strip()
        if not reply:
            reply = (result.result or "").strip()
    except AgentRunError as exc:
        if exc.interrupted:
            cancel_run(captured.get("run"))
            raise RunInterruptedError(
                str(exc),
                phase=_PLAN_PHASE,
                agent_id=exc.agent_id,
                run_id=exc.run_id,
            ) from exc
        raise
    except RunInterruptedError:
        cancel_run(captured.get("run"))
        raise
    finally:
        close = getattr(agent, "close", None)
        if callable(close):
            close()

    return reply, snapshot


def _accept_planner_reply(
    project_root: Path,
    tag: str,
    reply: str,
    *,
    snapshot: IterationPlanSnapshot,
    max_new_tasks: int,
) -> IterationPlanRun:
    parsed = parse_iteration_plan_patch(reply)
    if not parsed["ops"]:
        _reject_if_plan_drifted_locked(project_root, snapshot)
        return _record_barren(
            project_root,
            tag,
            reason="planner patch ops is empty",
        )
    applied = apply_iteration_plan_patch(
        project_root,
        parsed,
        tag=tag,
        max_new_tasks=max_new_tasks,
        snapshot=snapshot,
    )
    return IterationPlanRun(
        outcome="applied",
        barren_plans=0,
        added_ids=applied.added_ids,
        reason=None,
        summary=applied.summary,
        attempt=applied.attempt,
        hypothesis=parsed.get("hypothesis"),
        strategy=parsed.get("strategy"),
    )


def _record_barren(project_root: Path, tag: str, *, reason: str) -> IterationPlanRun:
    objectives_path = resolve_objectives_path(project_root)
    tasks_path = resolve_tasks_json_path(project_root)
    with planner_apply_lock(tasks_path, objectives_path):
        objective = load_objective(objectives_path, tag)
        if objective is None:
            raise IterationPlanError(f"no iteration objective for tag {tag!r}")
        objective.barren_plans += 1
        stopped = objective.barren_plans >= _BARREN_STOP
        if stopped:
            objective.status = "stopped"
            objective.reason = "planner"
        save_objective(objectives_path, tag, objective)
        barren_plans = objective.barren_plans
        tree = objective.best.tree if objective.best is not None else None

    if not stopped:
        return IterationPlanRun(outcome="barren", barren_plans=barren_plans, reason=reason)

    restore_winning_tree(project_root, tree=tree, became_best=False)
    record_runtime_fact(
        project_root,
        (
            f"Iteration planner stopped for tag {tag} after {barren_plans} barren plans "
            f"(reason planner). {reason}"
        ),
        source_task=None,
        extra_tags=("iteration",),
    )
    print(
        f"iteration planner stopped: barrenPlans={barren_plans} reason=planner ({reason})",
        file=sys.stderr,
    )
    return IterationPlanRun(outcome="stopped", barren_plans=barren_plans, reason="planner")


def _reject_if_plan_drifted_locked(
    project_root: Path,
    snapshot: IterationPlanSnapshot,
) -> None:
    root = project_root.resolve()
    tasks_path = resolve_tasks_json_path(root)
    objectives_path = resolve_objectives_path(root)
    with planner_apply_lock(tasks_path, objectives_path):
        _reject_if_plan_drifted(root, snapshot)


def _reject_if_plan_drifted(project_root: Path, snapshot: IterationPlanSnapshot) -> None:
    tasks_path = resolve_tasks_json_path(project_root)
    objectives_path = resolve_objectives_path(project_root)
    current = {
        "tasks": read_snapshot_bytes(tasks_path),
        "objectives": read_snapshot_bytes(objectives_path),
    }
    expected = {"tasks": snapshot.tasks, "objectives": snapshot.objectives}
    drifted = [name for name in expected if current[name] != expected[name]]
    if not drifted:
        return
    restore_snapshot_bytes(tasks_path, snapshot.tasks)
    restore_snapshot_bytes(objectives_path, snapshot.objectives)
    names = ", ".join(drifted)
    raise IterationPlanPatchError(
        f"iteration plan snapshot drifted ({names}); restored files and rejected the patch"
    )


def _repair_prompt(*, invalid_response: str, error_message: str) -> str:
    return (
        "Your previous iteration planner patch was rejected. "
        "Reply with one corrected JSON object of the form "
        '{"summary": "...", "ops": [...]} and nothing else. '
        "Do not edit queue files.\n\n"
        f"Validation error:\n{error_message}\n\n"
        f"Rejected reply:\n{invalid_response}\n"
    )


def _reraise_interrupt(exc: AgentRunError) -> None:
    if not exc.interrupted:
        return
    raise RunInterruptedError(
        str(exc),
        phase=_PLAN_PHASE,
        agent_id=exc.agent_id,
        run_id=exc.run_id,
    ) from exc


def _is_patch_dict(value: Any) -> bool:
    return isinstance(value, dict) and "ops" in value and "summary" in value


def _require_patch_shape(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise IterationPlanPatchError("planner patch must be a JSON object")
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise IterationPlanPatchError("planner patch summary must be a non-empty string")
    ops = payload.get("ops")
    if not isinstance(ops, list):
        raise IterationPlanPatchError("planner patch ops must be a list")
    parsed: dict[str, Any] = {"summary": summary.strip(), "ops": ops}
    parsed.update(_optional_reply_meta(payload))
    return parsed


def _apply_add_ops(
    tasks: list[dict[str, Any]],
    ops: list[Any],
    *,
    max_new_tasks: int,
) -> tuple[list[int], int | None, int, list[dict[str, Any]]]:
    prepared = _prepare_ops(ops, max_new_tasks=max_new_tasks)
    by_id = _index_tasks(tasks)
    existing_ids = set(by_id)
    next_id = _max_task_id(tasks) + 1
    attempt = _max_attempt(tasks) + 1
    refs: dict[str, int] = {}
    pending_deps: list[tuple[dict[str, Any], Any, int]] = []
    added: list[int] = []
    complexity_rows: list[dict[str, Any]] = []

    for index, op, reason, body in prepared:
        ref_name = _require_ref(op, index=index, refs=refs, by_id=by_id)
        new_id = next_id
        next_id += 1
        record: dict[str, Any] = {
            "id": new_id,
            "title": _require_title(body, index=index),
            "description": _optional_text(body.get("description"), index=index),
            "details": _optional_text(body.get("details"), index=index),
            "testStrategy": _optional_text(body.get("testStrategy"), index=index),
            "priority": _optional_text(body.get("priority"), index=index) or "medium",
            "dependencies": [],
            "status": "deferred",
            "attempt": attempt,
        }
        score: int | None = None
        if "complexity" in body and body.get("complexity") is not None:
            score = _complexity_score(body.get("complexity"), index=index)
            record["complexity"] = score

        model_tier: ModelTier | None = None
        if "modelTier" in body and body.get("modelTier") is not None:
            try:
                model_tier = normalize_model_tier(body.get("modelTier"))
            except ValueError as exc:
                raise IterationPlanPatchError(f"op {index} (add) {exc}") from exc
        elif score is not None:
            model_tier = legacy_score_to_tier(score)

        if model_tier is not None:
            record["modelTier"] = model_tier

        if score is not None or model_tier is not None:
            row: dict[str, Any] = {
                "taskId": new_id,
                "taskTitle": record["title"],
                "reasoning": reason,
            }
            if score is not None:
                row["complexityScore"] = score
            if model_tier is not None:
                row["modelTier"] = model_tier
            complexity_rows.append(row)
        tasks.append(record)
        by_id[new_id] = record
        refs[ref_name] = new_id
        added.append(new_id)
        pending_deps.append((record, body.get("dependencies", []), index))

    for record, raw_deps, index in pending_deps:
        record["dependencies"] = _resolve_new_dependencies(
            raw_deps,
            index=index,
            owner_id=record["id"],
            refs=refs,
            existing_ids=existing_ids,
        )

    promoted = _promote_lowest_ready(added, by_id)
    return added, promoted, attempt, complexity_rows


def _prepare_ops(
    ops: list[Any],
    *,
    max_new_tasks: int,
) -> list[tuple[int, dict[str, Any], str, dict[str, Any]]]:
    add_count = sum(1 for op in ops if isinstance(op, dict) and op.get("op") == "add")
    if add_count > max_new_tasks:
        raise IterationPlanPatchError(
            f"patch adds {add_count} tasks; max_new_tasks is {max_new_tasks}"
        )
    prepared: list[tuple[int, dict[str, Any], str, dict[str, Any]]] = []
    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise IterationPlanPatchError(f"op {index} must be an object")
        kind = op.get("op")
        if kind in ("edit", "defer"):
            raise IterationPlanPatchError(
                f"op {index} is {kind!r}; planner patches allow only add"
            )
        if kind != "add":
            raise IterationPlanPatchError(
                f"op {index} has unsupported kind {kind!r}; allowed: add"
            )
        reason = op.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise IterationPlanPatchError(f"op {index} (add) requires a non-empty reason")
        body = op.get("task")
        if not isinstance(body, dict):
            raise IterationPlanPatchError(f"op {index} (add) task must be an object")
        forbidden = set(body) & _FORBIDDEN_TASK_FIELDS
        if forbidden:
            names = ", ".join(sorted(str(name) for name in forbidden))
            raise IterationPlanPatchError(
                f"op {index} (add) sets fields a planner cannot set: {names}"
            )
        unknown = set(body) - _ADD_TASK_FIELDS
        if unknown:
            names = ", ".join(sorted(str(name) for name in unknown))
            raise IterationPlanPatchError(
                f"op {index} (add) sets fields a planner cannot set: {names}"
            )
        prepared.append((index, op, reason.strip(), body))
    return prepared


def _require_ref(
    op: dict[str, Any],
    *,
    index: int,
    refs: dict[str, int],
    by_id: dict[int, dict[str, Any]],
) -> str:
    ref = op.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        raise IterationPlanPatchError(f"op {index} (add) requires a non-empty ref")
    ref_name = ref.strip()
    if ref_name in refs or _numeric_id(ref_name) in by_id:
        raise IterationPlanPatchError(f"op {index} (add) ref {ref_name!r} is already used")
    return ref_name


def _require_title(body: dict[str, Any], *, index: int) -> str:
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise IterationPlanPatchError(f"op {index} (add) is missing title")
    return title.strip()


def _resolve_new_dependencies(
    raw: Any,
    *,
    index: int,
    owner_id: int,
    refs: dict[str, int],
    existing_ids: set[int],
) -> list[str]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise IterationPlanPatchError(f"op {index} dependencies must be a list")
    resolved: list[str] = []
    for item in raw:
        existing = _existing_dependency_id(item, existing_ids)
        if existing is not None:
            raise IterationPlanPatchError(
                f"op {index} depends on existing task {existing}; "
                "dependencies may name only refs from this patch"
            )
        if not isinstance(item, str) or not item.strip() or item.strip() not in refs:
            raise IterationPlanPatchError(
                f"op {index} depends on {item!r}; "
                "dependencies may name only refs from this patch"
            )
        dep_id = refs[item.strip()]
        if dep_id == owner_id:
            raise IterationPlanPatchError(f"op {index} task {owner_id} depends on itself")
        resolved.append(str(dep_id))
    return resolved


def _existing_dependency_id(item: Any, existing_ids: set[int]) -> int | None:
    numeric = _numeric_id(item)
    if numeric is not None and numeric in existing_ids:
        return numeric
    return None


def _promote_lowest_ready(
    added: list[int],
    by_id: dict[int, dict[str, Any]],
) -> int | None:
    ready: list[int] = []
    for task_id in added:
        task = by_id[task_id]
        dependencies = task.get("dependencies") or []
        if _dependencies_done(dependencies, by_id):
            ready.append(task_id)
    if not ready:
        return None
    promoted = min(ready)
    by_id[promoted]["status"] = "pending"
    return promoted


def _dependencies_done(
    dependencies: list[Any],
    by_id: dict[int, dict[str, Any]],
) -> bool:
    for raw in dependencies:
        numeric = _numeric_id(raw)
        if numeric is None or numeric not in by_id:
            return False
        if str(by_id[numeric].get("status", "")).strip() != "done":
            return False
    return True


def _index_tasks(tasks: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    by_id: dict[int, dict[str, Any]] = {}
    for task in tasks:
        numeric = _numeric_id(task.get("id"))
        if numeric is None:
            raise IterationPlanPatchError(f"task id must be an integer: {task.get('id')!r}")
        by_id[numeric] = task
    return by_id


def _max_task_id(tasks: list[dict[str, Any]]) -> int:
    highest = 0
    for task in tasks:
        numeric = _numeric_id(task.get("id"))
        if numeric is not None and numeric > highest:
            highest = numeric
    return highest


def _max_attempt(tasks: list[dict[str, Any]]) -> int:
    highest = 0
    for task in tasks:
        raw = task.get("attempt")
        if isinstance(raw, bool) or not isinstance(raw, int):
            continue
        if raw > highest:
            highest = raw
    return highest


def _numeric_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _optional_text(value: Any, *, index: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise IterationPlanPatchError(f"op {index} task text fields must be strings")
    return value.strip()


def _complexity_score(value: Any, *, index: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise IterationPlanPatchError(
            f"op {index} (add) complexity must be an integer from 1 to 10"
        )
    if value < 1 or value > 10:
        raise IterationPlanPatchError(
            f"op {index} (add) complexity must be from 1 to 10 (got: {value})"
        )
    return value


def _changed_paths(
    root: Path,
    baseline: str,
    env: dict[str, str],
    runner: Callable[..., subprocess.CompletedProcess[str]],
    warn: Callable[[str], None],
) -> list[str]:
    listed = runner(
        ["git", "diff", "--name-only", "--no-renames", "-z", baseline],
        root,
        env,
    )
    if listed.returncode != 0:
        warn(_git_reason("diff", listed))
        return []

    status = runner(["git", "status", "--porcelain", "-uall", "-z"], root, env)
    if status.returncode != 0:
        warn(_git_reason("status", status))
        return []

    ordered: list[str] = []
    seen: set[str] = set()
    for raw in (listed.stdout or "").split("\0"):
        path = raw.replace("\\", "/")
        if not path or denied_iteration_path(path) or path in seen:
            continue
        seen.add(path)
        ordered.append(path)
    for path in _porcelain_paths(status.stdout or ""):
        if denied_iteration_path(path) or path in seen:
            continue
        seen.add(path)
        ordered.append(path)
    return ordered


def _porcelain_paths(payload: str) -> list[str]:
    paths: list[str] = []
    parts = payload.split("\0")
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        path = entry[3:].replace("\\", "/")
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        if xy.startswith(("R", "C")) and index < len(parts):
            path = parts[index].replace("\\", "/")
            index += 1
        if path:
            paths.append(path)
    return paths


def _paths_in_diffstat(lines: list[str]) -> set[str]:
    found: set[str] = set()
    for line in lines:
        if "|" not in line or "changed" in line:
            continue
        path = line.split("|", 1)[0].strip().replace("\\", "/")
        if path:
            found.add(path)
    return found


def _untracked_diffstat_line(
    root: Path,
    path: str,
    runner: Callable[..., subprocess.CompletedProcess[str]],
    env: dict[str, str],
) -> str | None:
    target = root / Path(path)
    if not target.is_file():
        return None
    null_device = "NUL" if os.name == "nt" else "/dev/null"
    completed = runner(
        ["git", "diff", "--no-index", "--stat", "--no-renames", "--", null_device, path],
        root,
        env,
    )
    if completed.returncode not in (0, 1):
        return None
    for line in (completed.stdout or "").splitlines():
        if "|" in line and path in line.replace("\\", "/"):
            return line.rstrip()
    return None


def _git(
    args: list[str],
    root: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    try:
        return run_text(
            args,
            cwd=str(root),
            env=env,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def _timeout_diagnostic_section(objective: IterationObjective | None) -> str:
    if objective is None or not objective.measurements:
        return ""
    latest = objective.measurements[-1]
    if latest.ok or latest.failure_kind not in (
        "check_timeout",
        "screen_timeout",
        "measure_timeout",
    ):
        return ""
    stage = latest.failure_kind.split("_", 1)[0]
    command = (
        objective.check
        if stage == "check"
        else objective.screen
        if stage == "screen"
        else objective.measure
    )
    elapsed = (
        f"{latest.stage_durations[stage]:.2f}s"
        if latest.stage_durations and stage in latest.stage_durations
        else "unknown"
    )
    budget = (
        f"{latest.timeout_seconds:g}s"
        if latest.timeout_seconds is not None
        else "configured timeout"
    )
    lines = [
        "## Timeout diagnostics",
        "",
        f"The latest attempt (n={latest.n}) failed with `{latest.failure_kind}` "
        f"(not a test assertion failure): `{stage}` ran for {elapsed} and hit the "
        f"{budget} timeout (`{command or stage}`).",
    ]
    recent_timings = [
        f"n={item.n}: {item.stage_durations[stage]:.2f}s"
        f"{' (timed out)' if (not item.ok and item.failure_kind == latest.failure_kind) else ''}"
        for item in objective.measurements[-5:]
        if item.stage_durations and stage in item.stage_durations
    ]
    if recent_timings:
        lines.append(f"Recent `{stage}` wall times: {', '.join(recent_timings)}.")
    if objective.protected_paths:
        lines.append(
            "Protected paths (`"
            + "`, `".join(objective.protected_paths)
            + "`) cannot be edited; optimize non-protected hot paths called by the "
            f"`{stage}` command rather than modifying protected files."
        )
    lines.append("")
    return "\n".join(lines)


def _stagnation_pivot_section(objective: IterationObjective | None) -> str:
    if objective is None or objective.pivot_after is None:
        return ""
    current_plateau = plateau_streak(objective.measurements, objective.best)
    if current_plateau < objective.pivot_after:
        return ""
    return (
        "## Stagnation pivot required\n\n"
        f"{current_plateau} of {objective.plateau} consecutive non-improving "
        "attempts have reached the stagnation pivot. Set \"strategy\" to "
        "\"explore\" or \"falsify\". Do not make incremental parameter tweaks "
        "to the previous approach; propose a structurally different "
        "representation, or a targeted counterexample or diagnostic experiment.\n"
    )


def _domain_guidance(objective: IterationObjective | None) -> str:
    if objective is None or objective.domain == "default":
        return ""
    path = (
        DOMAIN_RESEARCH_TEMPLATE
        if objective.domain == "research"
        else DOMAIN_LEAN_TEMPLATE
    )
    if not path.is_file():
        raise IterationPlanError(f"iteration domain template not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def _optional_reply_meta(payload: Mapping[str, Any]) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    if "hypothesis" in payload and payload.get("hypothesis") is not None:
        hypothesis = payload.get("hypothesis")
        if not isinstance(hypothesis, str):
            raise IterationPlanPatchError("planner patch hypothesis must be a string")
        text = hypothesis.strip()
        if not text or len(text) > _MAX_HYPOTHESIS_LEN:
            raise IterationPlanPatchError(
                "planner patch hypothesis must be a non-empty string of at most "
                f"{_MAX_HYPOTHESIS_LEN} characters"
            )
        extra["hypothesis"] = text
    if "strategy" in payload and payload.get("strategy") is not None:
        strategy = payload.get("strategy")
        if not isinstance(strategy, str) or strategy not in _PLAN_STRATEGIES:
            raise IterationPlanPatchError(
                "planner patch strategy must be one of: exploit, explore, falsify, formalize"
            )
        extra["strategy"] = strategy
    return extra


def _copy_ledger_research_fields(row: dict[str, Any], source: Mapping[str, Any]) -> None:
    """Fill hypothesis fields from a ledger record when the row lacks them."""
    if "valid" not in row and isinstance(source.get("valid"), bool):
        row["valid"] = source["valid"]
    constraints = source.get("constraints")
    if "constraints" not in row and isinstance(constraints, dict):
        row["constraints"] = dict(constraints)
    hypothesis = source.get("hypothesis")
    if "hypothesis" not in row and isinstance(hypothesis, str) and hypothesis.strip():
        row["hypothesis"] = hypothesis.strip()
    strategy = source.get("strategy")
    if "strategy" not in row and isinstance(strategy, str) and strategy in _PLAN_STRATEGIES:
        row["strategy"] = strategy


def _git_reason(label: str, completed: subprocess.CompletedProcess[str]) -> str:
    text = " ".join((completed.stderr or completed.stdout or "").split())
    if len(text) > 180:
        text = text[:177] + "..."
    return text or f"{label} exited {completed.returncode}"