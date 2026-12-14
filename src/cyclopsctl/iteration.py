"""When the iteration loop idles, promotes, measures, or finishes.

``advance_iteration`` is the only caller of measure, plan, and attempt
promotion. Rules run in order:

1. No objective, or status ``done`` / ``stopped``: ``idle``.
2. A task without ``attempt`` that is not ``done`` or ``cancelled``: ``idle``.
3. An attempt task that is ``pending`` or ``in-progress``: ``idle``.
4. A ``deferred`` attempt whose dependencies are ``done``: if the deadline is
   already past, mark ``done`` / ``deadline``, restore, and return ``finished``.
   Otherwise set the lowest such id to ``pending`` and return ``promoted``.
5. One measurement, then stop rules. A stop restores unless this measurement
   became ``best`` and returns ``finished`` without planning. Otherwise capture
   the diffstat, restore unless this measurement became ``best``, and call the
   planner. Planner ``stopped`` (two barren plans, restore and runtime fact
   inside the planner) returns ``finished``. A patch that leaves an attempt
   ``pending`` returns ``promoted``. A barren plan below that cap returns
   ``idle``.

Ctrl+C during measure or plan writes no measurement for that interrupt, does
not restore because of the interrupt, and raises ``RunInterruptedError``.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_measure import (
    IterationMeasureRun,
    record_iteration_measurement,
    run_iteration_measure,
)
from cyclopsctl.iteration_objectives import (
    Clock,
    IterationObjective,
    Measurement,
    ObjectiveReason,
    begin_iteration_measurement,
    deadline_reached,
    is_strict_improvement,
    load_objective,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.iteration_plan import (
    IterationPlanRun,
    append_iteration_ledger,
    capture_pre_planner_diffstat,
    run_iteration_planner,
)
from cyclopsctl.iteration_tree import (
    commit_winning_tree,
    restore_winning_tree,
    snapshot_baseline_tree,
)
from cyclopsctl.memory import record_runtime_fact
from cyclopsctl.tasks.store import (
    TaskStoreNotFoundError,
    load_tag_tasks,
    resolve_tasks_json_path,
    save_tag_tasks,
)

logger = logging.getLogger(__name__)

AdvanceResult = Literal["idle", "promoted", "finished"]

ITERATION_LOG_REL = Path(".cyclopsctl/logs/iteration.jsonl")
_PLANNER_META_REL = Path(".cyclopsctl/iteration-planner-meta.json")
_STRATEGIES = frozenset({"exploit", "explore", "falsify", "formalize"})
IterationKind = Literal["measure", "plan"]

_KINDS: frozenset[str] = frozenset({"measure", "plan"})


class IterationLogError(ValueError):
    """Invalid iteration audit log fields."""

MeasureFn = Callable[..., IterationMeasureRun]
PlanFn = Callable[..., IterationPlanRun]
RestoreFn = Callable[..., bool]
CommitFn = Callable[..., str | None]
DiffstatFn = Callable[..., str]
SnapshotFn = Callable[..., str]


class IterationAdvanceError(Exception):
    """``advance_iteration`` could not apply a rule."""


def unfinished_scaffold(project_root: Path, tag: str) -> bool:
    """True when a task without ``attempt`` is still not done or cancelled."""
    return _scaffold_waiting(_load_tasks(project_root.resolve(), tag))


def objective_is_open(project_root: Path, tag: str) -> bool:
    """True when the tag objective is ``pending`` or ``running``."""
    objective = load_objective(resolve_objectives_path(project_root.resolve()), tag)
    return objective is not None and objective.status in ("pending", "running")


def missing_iteration_objective_message(project_root: Path, tag: str) -> str | None:
    """Error text when a yes left no objective after the scaffold is finished.

    Returns None while scaffold work remains, when iteration is off, when the
    tag has no tasks, or when an objective is already stored.
    """
    from cyclopsctl.prd_capabilities import load_capability_choice

    root = project_root.resolve()
    tasks = _load_tasks(root, tag)
    if not tasks or _scaffold_waiting(tasks):
        return None
    if load_objective(resolve_objectives_path(root), tag) is not None:
        return None
    choice = load_capability_choice(root, tag)
    if choice is None or not choice.allow_iteration:
        return None
    return (
        f"Iteration is on for tag {tag}, but .cyclopsctl/tasks/objectives.json "
        "has no objective for that tag. Re-parse the PRD so the scored loop can load it."
    )


def iteration_measurement_pending(project_root: Path, *, tag: str) -> bool:
    """True when the next ``advance_iteration`` call would measure.

    Scaffold work, a runnable attempt, an eligible deferred attempt, and a
    terminal or missing objective all wait. A barren plan leaves this true,
    which is how the run avoids measuring again until an attempt finishes.
    """
    objective = load_objective(resolve_objectives_path(project_root.resolve()), tag)
    if objective is None or objective.status in ("done", "stopped"):
        return False
    tasks = _load_tasks(project_root.resolve(), tag)
    if _scaffold_waiting(tasks) or _attempt_runnable(tasks) or _eligible_deferred(tasks):
        return False
    return True


def advance_iteration(
    project_root: Path,
    *,
    tag: str,
    config: Any | None = None,
    api_key: str | None = None,
    clock: Clock | None = None,
    stop_requested: Callable[[], bool] | None = None,
    measure: MeasureFn | None = None,
    plan: PlanFn | None = None,
    restore: RestoreFn | None = None,
    commit_tree: CommitFn | None = None,
    diffstat: DiffstatFn | None = None,
    snapshot: SnapshotFn | None = None,
    list_models: Callable[..., Any] | None = None,
    create_agent: Callable[..., Any] | None = None,
    send_fn: Callable[..., Any] | None = None,
    wait_fn: Callable[..., Any] | None = None,
) -> AdvanceResult:
    """Apply one iteration step and return ``idle``, ``promoted``, or ``finished``."""
    root = project_root.resolve()
    objectives_path = resolve_objectives_path(root)
    objective = load_objective(objectives_path, tag)
    if objective is None or objective.status in ("done", "stopped"):
        return "idle"

    tasks = _load_tasks(root, tag)
    if _scaffold_waiting(tasks):
        return "idle"
    if _attempt_runnable(tasks):
        return "idle"

    eligible = _eligible_deferred(tasks)
    if eligible and _deadline_past(objective, clock):
        return _finish_deadline(root, tag, objective, restore)
    if eligible:
        chosen = min(eligible)
        _set_status(root, tag, tasks, chosen, "pending")
        return "promoted"

    return _measure_and_maybe_plan(
        root,
        tag,
        objective,
        config=config,
        api_key=api_key,
        clock=clock,
        stop_requested=stop_requested,
        measure=measure,
        plan=plan,
        restore=restore,
        commit_tree=commit_tree,
        diffstat=diffstat,
        snapshot=snapshot,
        list_models=list_models,
        create_agent=create_agent,
        send_fn=send_fn,
        wait_fn=wait_fn,
    )


def _deadline_past(objective: IterationObjective, clock: Clock | None) -> bool:
    if objective.deadline is None:
        return False
    moment = (clock or _utc_now)()
    return deadline_reached(objective.deadline, moment)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _finish_deadline(
    project_root: Path,
    tag: str,
    objective: IterationObjective,
    restore: RestoreFn | None,
) -> AdvanceResult:
    objective.status = "done"
    objective.reason = "deadline"
    save_objective(resolve_objectives_path(project_root), tag, objective)
    _restore(
        project_root,
        objective,
        became_best=False,
        restore=restore,
        preserve_paths=list(objective.preserve_paths),
    )
    return "finished"


def _measure_and_maybe_plan(
    project_root: Path,
    tag: str,
    objective: IterationObjective,
    *,
    config: Any | None,
    api_key: str | None,
    clock: Clock | None,
    stop_requested: Callable[[], bool] | None,
    measure: MeasureFn | None,
    plan: PlanFn | None,
    restore: RestoreFn | None,
    commit_tree: CommitFn | None,
    diffstat: DiffstatFn | None,
    snapshot: SnapshotFn | None,
    list_models: Callable[..., Any] | None,
    create_agent: Callable[..., Any] | None,
    send_fn: Callable[..., Any] | None,
    wait_fn: Callable[..., Any] | None,
) -> AdvanceResult:
    prior_tree = objective.best.tree if objective.best is not None else None
    begin_iteration_measurement(objective)
    settings = _iteration_settings(config)
    n = len(objective.measurements)
    preserve_paths = list(objective.preserve_paths)
    if n == 0:
        _capture_baseline_tree(
            project_root,
            tag,
            objective,
            snapshot=snapshot,
            preserve_paths=preserve_paths,
        )
    hypothesis, strategy = _load_planner_meta(project_root, tag)
    run_measure = measure or run_iteration_measure
    measure_kwargs: dict[str, Any] = {
        "project_root": project_root,
        "n": n,
        "config": settings,
        "stop_requested": stop_requested,
        "attempt_index": n,
    }
    if n >= 1:
        if objective.best is not None and objective.best.tree:
            reference_tree = objective.best.tree
        else:
            reference_tree = objective.baseline_tree
        measure_kwargs["protected_paths"] = list(objective.protected_paths)
        measure_kwargs["reference_tree"] = reference_tree
    measured = _call_measure(run_measure, objective, **measure_kwargs)
    if measured.interrupted:
        save_objective(resolve_objectives_path(project_root), tag, objective)
        raise RunInterruptedError(
            "iteration measurement interrupted",
            phase="measure",
        )

    at = _stamp(clock)
    record = measured.measurement_record(at=at)
    if record is None:
        raise IterationAdvanceError("measurement produced no record")
    if hypothesis is not None:
        record.hypothesis = hypothesis
    if strategy is not None:
        record.strategy = strategy

    calibration_notes = _record_timeout_calibrations(
        project_root,
        tag=tag,
        calibrations=measured.timeout_calibrations,
    )

    if measured.baseline_timed_out:
        objective.measurements.append(record)
        objective.status = "stopped"
        objective.reason = "baseline_timeout"
        save_objective(resolve_objectives_path(project_root), tag, objective)
        _append_measure_audit(
            project_root,
            tag=tag,
            record=record,
            stop_reason="baseline_timeout",
            clock=clock,
        )
        append_iteration_ledger(
            project_root,
            tag=tag,
            kind="measure",
            n=record.n,
            attempt=0,
            failure_kind=record.failure_kind,
            stage_durations=record.stage_durations,
            exit_code=record.exit_code,
            timeout_seconds=record.timeout_seconds,
            notes=calibration_notes or None,
            timestamp=clock() if clock is not None else None,
        )
        _record_baseline_timeout_diagnosis(
            project_root,
            tag=tag,
            objective=objective,
            record=record,
        )
        _restore(
            project_root,
            objective,
            became_best=False,
            restore=restore,
            preserve_paths=preserve_paths,
        )
        return "finished"

    tree: str | None = None
    if (
        record.ok
        and record.score is not None
        and is_strict_improvement(
            objective.direction,
            record.score,
            objective.best,
            min_delta=objective.min_delta,
            valid=record.valid,
        )
    ):
        commit = commit_tree or commit_winning_tree
        tree = commit(
            project_root,
            tag=tag,
            measurement=record,
            preserve_paths=preserve_paths,
        )
    improved, reason = record_iteration_measurement(
        objective,
        record,
        tree=tree,
        clock=clock,
    )
    save_objective(resolve_objectives_path(project_root), tag, objective)
    _append_measure_audit(
        project_root,
        tag=tag,
        record=record,
        stop_reason=reason,
        clock=clock,
    )
    if reason is not None:
        _restore(
            project_root,
            objective,
            became_best=improved,
            restore=restore,
            preserve_paths=preserve_paths,
        )
        return "finished"

    capture = diffstat or _default_diffstat
    captured_diffstat = capture(
        project_root,
        baseline_tree=prior_tree,
        preserve_paths=preserve_paths,
    )
    append_iteration_ledger(
        project_root,
        tag=tag,
        kind="measure",
        n=record.n,
        attempt=_latest_attempt_number(_load_tasks(project_root, tag)),
        diffstat=captured_diffstat,
        failure_kind=record.failure_kind,
        stage_durations=record.stage_durations,
        exit_code=record.exit_code,
        timeout_seconds=record.timeout_seconds,
        notes=calibration_notes or None,
        timestamp=clock() if clock is not None else None,
    )
    _restore(
        project_root,
        objective,
        became_best=improved,
        restore=restore,
        preserve_paths=preserve_paths,
    )

    run_plan = plan or _default_plan
    planned = run_plan(
        project_root,
        tag=tag,
        config=config if config is not None else settings,
        api_key=api_key,
        pre_restore_diffstat=captured_diffstat,
        list_models=list_models,
        create_agent=create_agent,
        send_fn=send_fn,
        wait_fn=wait_fn,
        stop_requested=stop_requested,
    )
    if planned.outcome == "applied" and planned.summary:
        append_iteration_ledger(
            project_root,
            tag=tag,
            kind="plan",
            attempt=planned.attempt,
            summary=planned.summary,
            timestamp=clock() if clock is not None else None,
        )
    _append_plan_audit(project_root, tag=tag, planned=planned, clock=clock)
    _store_planner_meta(project_root, tag, planned)
    if planned.outcome == "stopped":
        return "finished"
    if planned.outcome == "applied" and _attempt_runnable(_load_tasks(project_root, tag)):
        return "promoted"
    return "idle"


def _default_plan(
    project_root: Path,
    *,
    tag: str,
    config: Any,
    api_key: str | None = None,
    pre_restore_diffstat: str | None = None,
    list_models: Callable[..., Any] | None = None,
    create_agent: Callable[..., Any] | None = None,
    send_fn: Callable[..., Any] | None = None,
    wait_fn: Callable[..., Any] | None = None,
    stop_requested: Callable[[], bool] | None = None,
) -> IterationPlanRun:
    return run_iteration_planner(
        project_root,
        tag=tag,
        config=config,
        api_key=api_key,
        pre_restore_diffstat=pre_restore_diffstat,
        list_models=list_models,
        create_agent=create_agent,
        send_fn=send_fn,
        wait_fn=wait_fn,
        stop_requested=stop_requested,
    )


def _restore(
    project_root: Path,
    objective: IterationObjective,
    *,
    became_best: bool,
    restore: RestoreFn | None,
    preserve_paths: list[str] | None = None,
) -> None:
    tree = objective.best.tree if objective.best is not None else None
    fn = restore or restore_winning_tree
    fn(
        project_root,
        tree=tree,
        became_best=became_best,
        preserve_paths=list(objective.preserve_paths if preserve_paths is None else preserve_paths),
    )


def _default_diffstat(
    project_root: Path,
    *,
    baseline_tree: str | None,
    preserve_paths: list[str] | None = None,
) -> str:
    """Call the diffstat helper.

    ``preserve_paths`` is part of the loop contract for injected fakes. The
    current helper omits denylisted paths and does not take this argument.
    """
    del preserve_paths
    return capture_pre_planner_diffstat(project_root, baseline_tree=baseline_tree)


def _capture_baseline_tree(
    project_root: Path,
    tag: str,
    objective: IterationObjective,
    *,
    snapshot: SnapshotFn | None,
    preserve_paths: list[str],
) -> None:
    """Store the scaffold worktree sha. Protected paths are not checked at n == 0."""
    snap = snapshot or snapshot_baseline_tree
    sha = snap(project_root, preserve_paths=preserve_paths)
    if not isinstance(sha, str):
        return
    cleaned = sha.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return
    objective.baseline_tree = cleaned
    save_objective(resolve_objectives_path(project_root), tag, objective)


def _call_measure(run_measure: MeasureFn, objective: IterationObjective, **kwargs: Any) -> IterationMeasureRun:
    """Run measure, and skip confirm-on-win when the first score is invalid."""
    import cyclopsctl.iteration_measure as measure_mod

    original = measure_mod._confirm_on_win

    def _guard(obj: IterationObjective, initial: IterationMeasureRun, **kw: Any) -> IterationMeasureRun:
        if initial.error is None and not initial.interrupted:
            parsed = measure_mod.parse_measure_payload(initial.output_tail)
            if parsed.ok and not parsed.valid:
                return initial
        return original(obj, initial, **kw)

    measure_mod._confirm_on_win = _guard
    try:
        return run_measure(objective, **kwargs)
    finally:
        measure_mod._confirm_on_win = original


def _planner_meta_path(project_root: Path) -> Path:
    return project_root / _PLANNER_META_REL


def _store_planner_meta(project_root: Path, tag: str, planned: Any) -> None:
    hypothesis = _clean_hypothesis(getattr(planned, "hypothesis", None))
    strategy = _clean_strategy(getattr(planned, "strategy", None))
    path = _planner_meta_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"tag": tag, "hypothesis": hypothesis, "strategy": strategy}
    path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")


def _load_planner_meta(project_root: Path, tag: str) -> tuple[str | None, str | None]:
    path = _planner_meta_path(project_root)
    if not path.is_file():
        return None, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(payload, dict) or payload.get("tag") != tag:
        return None, None
    return _clean_hypothesis(payload.get("hypothesis")), _clean_strategy(payload.get("strategy"))


def _clean_hypothesis(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 500:
        return None
    return text


def _clean_strategy(value: Any) -> str | None:
    if not isinstance(value, str) or value not in _STRATEGIES:
        return None
    return value


def _iteration_settings(config: Any | None) -> IterationConfig:
    if isinstance(config, IterationConfig):
        return config
    settings = getattr(config, "iteration", None)
    if isinstance(settings, IterationConfig):
        return settings
    return IterationConfig()


def _stamp(clock: Clock | None) -> str:
    return (clock or _utc_now)().isoformat()


def _load_tasks(project_root: Path, tag: str) -> list[dict[str, Any]]:
    path = resolve_tasks_json_path(project_root)
    if not path.is_file():
        return []
    try:
        tasks = load_tag_tasks(path, tag)
    except TaskStoreNotFoundError:
        return []
    return [task for task in tasks if isinstance(task, dict)]


def _set_status(
    project_root: Path,
    tag: str,
    tasks: list[dict[str, Any]],
    task_id: int,
    status: str,
) -> None:
    for task in tasks:
        if task.get("id") == task_id:
            task["status"] = status
            break
    else:
        raise IterationAdvanceError(f"task {task_id} not found for tag {tag!r}")
    save_tag_tasks(resolve_tasks_json_path(project_root), tasks, tag=tag)


def _has_attempt(task: dict[str, Any]) -> bool:
    return task.get("attempt") is not None


def _latest_attempt_number(tasks: list[dict[str, Any]]) -> int:
    highest = 0
    for task in tasks:
        raw = task.get("attempt")
        if isinstance(raw, bool) or not isinstance(raw, int):
            continue
        if raw > highest:
            highest = raw
    return highest


def _scaffold_waiting(tasks: list[dict[str, Any]]) -> bool:
    for task in tasks:
        if _has_attempt(task):
            continue
        status = task.get("status")
        if status not in ("done", "cancelled"):
            return True
    return False


def _attempt_runnable(tasks: list[dict[str, Any]]) -> bool:
    for task in tasks:
        if _has_attempt(task) and task.get("status") in ("pending", "in-progress"):
            return True
    return False


def _eligible_deferred(tasks: list[dict[str, Any]]) -> list[int]:
    by_id = {
        int(task["id"]): task
        for task in tasks
        if isinstance(task.get("id"), int) and not isinstance(task.get("id"), bool)
    }
    ready: list[int] = []
    for task in tasks:
        if not _has_attempt(task) or task.get("status") != "deferred":
            continue
        task_id = task.get("id")
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            continue
        if _dependencies_done(task, by_id):
            ready.append(task_id)
    return ready


def resolve_iteration_log_path(project_root: Path) -> Path:
    """``.cyclopsctl/logs/iteration.jsonl`` under *project_root*."""
    return (project_root.resolve() / ITERATION_LOG_REL).resolve()


def _record_timeout_calibrations(
    project_root: Path,
    *,
    tag: str,
    calibrations: tuple[Any, ...],
) -> list[str]:
    notes: list[str] = []
    for cal in calibrations:
        note = cal.note()
        notes.append(note)
        logger.warning("iteration tag %s: %s", tag, note)
        record_runtime_fact(
            project_root,
            f"Iteration tag {tag}: {note}.",
            source_task=None,
            extra_tags=("iteration",),
        )
    return notes


def _record_baseline_timeout_diagnosis(
    project_root: Path,
    *,
    tag: str,
    objective: IterationObjective,
    record: Measurement,
) -> None:
    stage = "screen" if record.failure_kind == "screen_timeout" else "check"
    command = objective.screen if stage == "screen" else objective.check
    timeout_part = (
        f" after {int(round(record.timeout_seconds))}s"
        if record.timeout_seconds is not None
        else ""
    )
    protected_part = ""
    if objective.protected_paths:
        protected_part = (
            f" Protected paths ({', '.join(objective.protected_paths)}) prevent "
            "the planner from trimming a slow protected check."
        )
    detail = (
        f"Baseline {stage} timed out{timeout_part} on Attempt 0 before any "
        f"iteration edits (`{command or stage}`). Stopped with reason "
        f"`baseline_timeout` instead of burning maxFailures.{protected_part} "
        f"Increase {stage}TimeoutSeconds / measure_timeout_seconds or lighten "
        f"the {stage} command."
    )
    logger.warning("iteration tag %s: %s", tag, detail)
    record_runtime_fact(
        project_root,
        f"Iteration tag {tag}: {detail}",
        source_task=None,
        extra_tags=("iteration",),
    )
    print(f"iteration baseline stopped: reason=baseline_timeout ({detail})", file=sys.stderr)


def append_iteration_log(
    project_root: Path,
    *,
    tag: str,
    kind: IterationKind,
    outcome: str,
    score: int | float | None = None,
    rejection_reason: str | None = None,
    failure_kind: str | None = None,
    stage_durations: Mapping[str, float] | None = None,
    exit_code: int | None = None,
    timeout_seconds: float | None = None,
    timestamp: datetime | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Append one JSON line describing a measurement or planner outcome."""
    if kind not in _KINDS:
        raise IterationLogError(f"iteration kind must be measure or plan (got: {kind!r})")
    tag_name = tag.strip()
    if not tag_name:
        raise IterationLogError("iteration log tag must be a non-empty string")
    outcome_name = _non_empty_text(outcome, field="outcome")
    ts = timestamp or (datetime.now(timezone.utc))
    record: dict[str, Any] = {
        "time": ts.isoformat(),
        "tag": tag_name,
        "kind": kind,
        "outcome": outcome_name,
    }
    if score is not None:
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise IterationLogError("iteration log score must be a number")
        record["score"] = score
    reason = _optional_log_text(rejection_reason)
    if reason is not None:
        record["rejection_reason"] = reason
    cleaned_failure_kind = _optional_log_text(failure_kind)
    if cleaned_failure_kind is not None:
        record["failure_kind"] = cleaned_failure_kind
    if stage_durations:
        record["stage_durations"] = {
            str(k): round(float(v), 2) for k, v in stage_durations.items()
        }
    if exit_code is not None and not isinstance(exit_code, bool):
        record["exit_code"] = int(exit_code)
    if timeout_seconds is not None and not isinstance(timeout_seconds, bool):
        record["timeout_seconds"] = float(timeout_seconds)

    path = log_path or resolve_iteration_log_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, default=str, sort_keys=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return record


def _append_measure_audit(
    project_root: Path,
    *,
    tag: str,
    record: Measurement,
    stop_reason: ObjectiveReason | None,
    clock: Clock | None,
) -> None:
    if stop_reason is not None:
        outcome = stop_reason
        rejection: str | None = (
            record.error if (stop_reason == "baseline_timeout" and not record.ok) else None
        )
    elif not record.ok:
        outcome = "failed"
        rejection = record.error
    else:
        outcome = "continued"
        rejection = None
    append_iteration_log(
        project_root,
        tag=tag,
        kind="measure",
        outcome=outcome,
        score=record.score if record.ok else None,
        rejection_reason=rejection,
        failure_kind=record.failure_kind if not record.ok else None,
        stage_durations=record.stage_durations,
        exit_code=record.exit_code if not record.ok else None,
        timeout_seconds=record.timeout_seconds if not record.ok else None,
        timestamp=clock() if clock is not None else None,
    )


def _append_plan_audit(
    project_root: Path,
    *,
    tag: str,
    planned: IterationPlanRun,
    clock: Clock | None,
) -> None:
    append_iteration_log(
        project_root,
        tag=tag,
        kind="plan",
        outcome=planned.outcome,
        rejection_reason=planned.reason,
        timestamp=clock() if clock is not None else None,
    )


def _non_empty_text(value: Any, *, field: str) -> str:
    if not isinstance(value, str):
        raise IterationLogError(f"iteration log {field} must be a string")
    stripped = value.strip()
    if not stripped:
        raise IterationLogError(f"iteration log {field} must be non-empty")
    return stripped


def _optional_log_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise IterationLogError("iteration log text fields must be strings")
    stripped = value.strip()
    return stripped or None


def _dependencies_done(task: dict[str, Any], by_id: dict[int, dict[str, Any]]) -> bool:
    raw = task.get("dependencies") or []
    if not isinstance(raw, list):
        return False
    for dep in raw:
        if isinstance(dep, bool) or not isinstance(dep, (int, str)):
            return False
        try:
            dep_id = int(dep)
        except (TypeError, ValueError):
            return False
        other = by_id.get(dep_id)
        if other is None or other.get("status") != "done":
            return False
    return True
