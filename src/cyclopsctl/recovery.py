"""Loop detection, recovery results, and recovery.jsonl audit logging."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cyclopsctl.failure_recovery import FAILURE_RECOVERY_LOG_REL
from cyclopsctl.git_summary import RunFn, _default_run_fn
from cyclopsctl.memory import record_runtime_fact
from cyclopsctl.path_repair import PATH_REPAIR_LOG_REL
from cyclopsctl.task_commit import (
    commit_baseline_path,
    delete_commit_baseline,
    delete_reopen_note,
)
from cyclopsctl.tasks.lock import task_store_lock
from cyclopsctl.tasks.paths import validate_normalize_path_entry
from cyclopsctl.tasks.store import (
    TaskStoreNotFoundError,
    TaskStoreValidationError,
    load_tag_tasks,
    resolve_tasks_json_path,
    save_tag_tasks,
)

_PACKAGE_ROOT = Path(__file__).resolve().parent
_RECOVERY_PROMPT_TEMPLATE = _PACKAGE_ROOT / "templates" / "recovery-prompt.md"
_RECOVERY_PHASE = "recovery"
_RECOVERY_ACTIONS = frozenset(
    {"resolved", "widen_paths", "halt", "retry_with_fallback_model"}
)
_DIAGNOSIS_MAX_CHARS = 500

RECOVERY_LOG_REL = Path(".cyclopsctl/logs/recovery.jsonl")
GIT_OUTPUT_CAP_CHARS = 4_000
FAILURE_LOG_TAIL_LINES = 120
JSONL_TAIL_LINES = 20

_HANDOVER_FORBIDDEN = frozenset(
    {
        "current-handover-prompt.md",
        "update-handover-prompt.md",
        "current-handover-prompt.md.bak",
        "update-handover-prompt.md.bak",
    }
)


@dataclass
class LoopGuard:
    """Counts reopen pairs and non-advancing task turns within one run."""

    loop_threshold: int
    task_non_advance: dict[int, int] = field(default_factory=dict)
    pair_reopens: dict[tuple[int, int], int] = field(default_factory=dict)

    def record_reopen(self, caller_id: int, owner_id: int) -> str | None:
        """Increment the reopen count for ``(caller_id, owner_id)``."""
        key = (caller_id, owner_id)
        self.pair_reopens[key] = self.pair_reopens.get(key, 0) + 1
        if self.pair_reopens[key] >= self.loop_threshold:
            return f"loop:{caller_id}:{owner_id}"
        return None

    def record_non_advance(self, task_id: int) -> str | None:
        """Increment the non-advancing turn count for ``task_id``."""
        self.task_non_advance[task_id] = self.task_non_advance.get(task_id, 0) + 1
        if self.task_non_advance[task_id] >= self.loop_threshold:
            return f"loop:task:{task_id}"
        return None

    def non_advance_count(self, task_id: int) -> int:
        return self.task_non_advance.get(task_id, 0)

    def reopen_pair_count(self, caller_id: int, owner_id: int) -> int:
        return self.pair_reopens.get((caller_id, owner_id), 0)

    def reset_non_advance(self, task_id: int) -> None:
        self.task_non_advance.pop(task_id, None)

    def reset_reopen_pair(self, caller_id: int, owner_id: int) -> None:
        self.pair_reopens.pop((caller_id, owner_id), None)


class RecoveryReplyError(Exception):
    """Raised when the recovery agent reply is not a valid action object."""


@dataclass(frozen=True)
class RecoveryResult:
    """Outcome of one recovery agent invocation or cap check."""

    action: str
    diagnosis: str
    add_paths: tuple[str, ...]
    target_task_id: int | None
    incident_key: str
    agent_id: str | None
    run_id: str | None


def resolve_recovery_log_path(project_root: Path) -> Path:
    """Return the absolute path to ``.cyclopsctl/logs/recovery.jsonl``."""
    return (project_root.resolve() / RECOVERY_LOG_REL).resolve()


def append_recovery_log(
    project_root: Path,
    *,
    tag: str,
    incident_key: str,
    kind: str,
    exit_code: int,
    action: str,
    diagnosis: str,
    add_paths: Sequence[str] = (),
    target_task_id: int | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
    timestamp: datetime | None = None,
) -> dict[str, Any]:
    """Append one JSON line under ``.cyclopsctl/logs/recovery.jsonl``."""
    ts = timestamp or datetime.now(timezone.utc)
    record: dict[str, Any] = {
        "time": ts.isoformat(),
        "tag": tag,
        "incident_key": incident_key,
        "kind": kind,
        "exit_code": exit_code,
        "action": action,
        "diagnosis": diagnosis,
        "add_paths": list(add_paths),
        "target_task_id": target_task_id,
        "agent_id": agent_id,
        "run_id": run_id,
    }
    path = resolve_recovery_log_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")

    paths_note = f", add_paths={list(add_paths)}" if add_paths else ""
    task_note = f", target_task_id={target_task_id}" if target_task_id is not None else ""
    record_runtime_fact(
        project_root,
        (
            f"Recovery {kind} ({incident_key}): action={action}, exit_code={exit_code}"
            f"{task_note}{paths_note}. {diagnosis}"
        ),
        source_task=target_task_id,
        extra_tags=("recovery",),
    )
    return record


def build_diagnostic_packet(
    project_root: Path,
    *,
    tag: str,
    kind: str,
    exit_code: int,
    incident_key: str,
    error_text: str,
    affected_task_ids: Sequence[int],
    loop_guard: LoopGuard | None = None,
    incident_attempts: Mapping[str, int] | None = None,
    failure_log_path: Path | None = None,
    run_fn: RunFn | None = None,
    git_timeout: float = 15.0,
    failed_model_id: str | None = None,
    bridge_error_code: str | None = None,
) -> dict[str, Any]:
    """Assemble bounded context for the recovery agent prompt."""
    root = project_root.resolve()
    tasks_path = resolve_tasks_json_path(root)
    try:
        all_tasks = load_tag_tasks(tasks_path, tag)
    except TaskStoreNotFoundError:
        all_tasks = []

    wanted = {int(task_id) for task_id in affected_task_ids}
    affected_tasks: list[dict[str, Any]] = []
    for raw in all_tasks:
        task_id = raw.get("id")
        if not isinstance(task_id, int) or task_id not in wanted:
            continue
        affected_tasks.append(_summarize_task_record(raw))
    affected_tasks.sort(key=lambda row: int(row["id"]))

    runner = run_fn or _default_run_fn
    status_text = _cap_text(
        _git_output(root, ["status", "--porcelain"], runner=runner, timeout=git_timeout),
        GIT_OUTPUT_CAP_CHARS,
    )
    diff_text = _cap_text(
        _git_output(root, ["diff", "--stat"], runner=runner, timeout=git_timeout),
        GIT_OUTPUT_CAP_CHARS,
    )

    failure_log = _resolve_failure_log_path(root, failure_log_path)
    failure_tail = ""
    if failure_log is not None:
        failure_tail = _tail_file_lines(failure_log, FAILURE_LOG_TAIL_LINES)

    path_repair_tail = _tail_file_lines(
        (root / PATH_REPAIR_LOG_REL).resolve(),
        JSONL_TAIL_LINES,
    )
    failure_recovery_tail = _tail_file_lines(
        (root / FAILURE_RECOVERY_LOG_REL).resolve(),
        JSONL_TAIL_LINES,
    )

    packet: dict[str, Any] = {
        "kind": kind,
        "exit_code": exit_code,
        "incident_key": incident_key,
        "error_text": error_text,
        "affected_tasks": affected_tasks,
        "loop_history": _loop_history_snapshot(loop_guard, incident_attempts),
        "git_status_porcelain": status_text,
        "git_diff_stat": diff_text,
        "failure_log_tail": failure_tail,
        "path_repair_log_tail": path_repair_tail,
        "failure_recovery_log_tail": failure_recovery_tail,
    }
    if failed_model_id:
        packet["failed_model_id"] = failed_model_id
    if bridge_error_code:
        packet["bridge_error_code"] = bridge_error_code
    return packet


def run_recovery(
    project_root: Path,
    config: Any,
    *,
    tag: str,
    kind: str,
    exit_code: int,
    incident_key: str,
    error_text: str,
    affected_task_ids: Sequence[int],
    incident_attempts: Mapping[str, int],
    run_attempts: int,
    loop_guard: LoopGuard | None = None,
    failure_log_path: Path | None = None,
    api_key: str | None = None,
    stop_requested: Callable[[], bool] | None = None,
    agent_factory: Callable[..., Any] | None = None,
    list_models: Callable[[], list[Any]] | None = None,
    failed_model_id: str | None = None,
    bridge_error_code: str | None = None,
    print_on_halt: bool = True,
) -> RecoveryResult:
    """Run one bounded diagnostic/repair agent, or return ``capped`` with no call."""
    recovery = config.recovery
    cap_reason = _recovery_cap_reason(
        recovery,
        incident_key=incident_key,
        incident_attempts=incident_attempts,
        run_attempts=run_attempts,
    )
    if cap_reason is not None:
        return _finish_recovery(
            project_root,
            tag=tag,
            incident_key=incident_key,
            kind=kind,
            exit_code=exit_code,
            action="capped",
            diagnosis=cap_reason,
            add_paths=(),
            target_task_id=None,
            agent_id=None,
            run_id=None,
        )

    if stop_requested is not None and stop_requested():
        from cyclopsctl.interrupt import RunInterruptedError

        raise RunInterruptedError(
            "recovery stopped before the agent started",
            phase=_RECOVERY_PHASE,
        )

    packet = build_diagnostic_packet(
        project_root,
        tag=tag,
        kind=kind,
        exit_code=exit_code,
        incident_key=incident_key,
        error_text=error_text,
        affected_task_ids=affected_task_ids,
        loop_guard=loop_guard,
        incident_attempts=incident_attempts,
        failure_log_path=failure_log_path,
        failed_model_id=failed_model_id,
        bridge_error_code=bridge_error_code,
    )
    prompt = _render_recovery_prompt(packet)
    model = _resolve_recovery_model(recovery, list_models=list_models)
    root = project_root.resolve()
    tasks_path = resolve_tasks_json_path(root)
    tasks_before = _read_optional_bytes(tasks_path)
    from cyclopsctl.phases.agent_guard import (
        capture_phase_files_snapshot,
        guard_phase_files_after_agent_activity,
    )

    phase_snapshot = capture_phase_files_snapshot(root)
    agent = _open_recovery_agent(
        root,
        model=model,
        api_key=api_key,
        agent_factory=agent_factory,
    )
    try:
        reply, agent_id, run_id = _recovery_exchange(
            agent,
            prompt,
            timeout_seconds=int(recovery.timeout_seconds),
            stop_requested=stop_requested,
        )
    finally:
        close = getattr(agent, "close", None)
        if callable(close):
            close()
        _restore_bytes_if_changed(tasks_path, tasks_before)
        guard_phase_files_after_agent_activity(root, phase_snapshot)

    payload = _parse_recovery_reply(reply)
    action = payload["action"]
    diagnosis = payload["diagnosis"]
    add_paths = payload["add_paths"]
    target_task_id = payload["target_task_id"]
    if action == "retry_with_fallback_model":
        if target_task_id is None:
            if len(affected_task_ids) == 1:
                target_task_id = int(affected_task_ids[0])
            else:
                raise RecoveryReplyError(
                    "target_task_id is required for retry_with_fallback_model "
                    "when zero or multiple tasks are affected"
                )
    logged_paths = tuple(add_paths)
    if action in {"widen_paths", "resolved", "retry_with_fallback_model"} and add_paths:
        if target_task_id is None:
            raise RecoveryReplyError("target_task_id is required when add_paths is not empty")
        logged_paths = tuple(widen_task_paths(root, tag, target_task_id, add_paths))
    if action == "halt" and print_on_halt:
        print(f"cyclopsctl recovery halted: {diagnosis}", file=sys.stderr)
    return _finish_recovery(
        root,
        tag=tag,
        incident_key=incident_key,
        kind=kind,
        exit_code=exit_code,
        action=action,
        diagnosis=diagnosis,
        add_paths=logged_paths,
        target_task_id=target_task_id,
        agent_id=agent_id,
        run_id=run_id,
    )


def _recovery_cap_reason(
    recovery: Any,
    *,
    incident_key: str,
    incident_attempts: Mapping[str, int],
    run_attempts: int,
) -> str | None:
    if not recovery.enabled:
        return "recovery disabled"
    incident_count = int(incident_attempts.get(incident_key, 0))
    if incident_count >= int(recovery.max_attempts_per_incident):
        return "recovery incident attempt cap reached"
    if int(run_attempts) >= int(recovery.max_attempts_per_run):
        return "recovery run attempt cap reached"
    return None


def _render_recovery_prompt(packet: Mapping[str, Any]) -> str:
    template = _RECOVERY_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    rendered = json.dumps(packet, indent=2, ensure_ascii=False)
    if "{{ diagnostic_json }}" not in template:
        raise RecoveryReplyError("recovery prompt template is missing {{ diagnostic_json }}")
    return template.replace("{{ diagnostic_json }}", rendered)


def _resolve_recovery_model(
    recovery: Any,
    *,
    list_models: Callable[[], list[Any]] | None,
) -> Any:
    from cursor_sdk import ModelSelection

    raw = str(getattr(recovery, "model", "") or "").strip()
    if raw:
        return ModelSelection(id=raw)
    from cyclopsctl.models import GROK_MODEL_ID, detect_grok_standard

    if list_models is not None:
        listed = list_models()
    else:
        from cyclopsctl.models import _list_cursor_models

        listed = _list_cursor_models()
    selection = detect_grok_standard(listed)
    if selection is not None:
        return selection
    return ModelSelection(id=GROK_MODEL_ID)


def _open_recovery_agent(
    project_root: Path,
    *,
    model: Any,
    api_key: str | None,
    agent_factory: Callable[..., Any] | None,
) -> Any:
    if agent_factory is not None:
        return agent_factory(
            model=model,
            project_root=project_root,
            api_key=api_key,
            setting_sources=[],
        )
    from cyclopsctl.sdk_bridge import create_local_agent

    return create_local_agent(
        model=model,
        project_root=project_root,
        api_key=api_key,
        setting_sources=[],
    )


def _recovery_exchange(
    agent: Any,
    prompt: str,
    *,
    timeout_seconds: int,
    stop_requested: Callable[[], bool] | None,
) -> tuple[str, str | None, str | None]:
    reply, agent_id, run_id = _one_recovery_turn(
        agent,
        prompt,
        timeout_seconds=timeout_seconds,
        stop_requested=stop_requested,
    )
    try:
        _parse_recovery_reply(reply)
    except RecoveryReplyError as exc:
        repair = (
            "The previous reply was not a valid recovery JSON object "
            f"({exc}). Reply with only the JSON object "
            '{"action":"resolved"|"widen_paths"|"halt"|"retry_with_fallback_model",'
            '"diagnosis":"...","add_paths":[],"target_task_id":null}. '
            "diagnosis must be 1 to 500 characters. No markdown fences."
        )
        reply, agent_id, run_id = _one_recovery_turn(
            agent,
            repair,
            timeout_seconds=timeout_seconds,
            stop_requested=stop_requested,
        )
        _parse_recovery_reply(reply)
    return reply, agent_id, run_id


def _one_recovery_turn(
    agent: Any,
    prompt: str,
    *,
    timeout_seconds: int,
    stop_requested: Callable[[], bool] | None,
) -> tuple[str, str | None, str | None]:
    from cyclopsctl.agent_reply import joined_assistant_text
    from cyclopsctl.budget import RunBudget
    from cyclopsctl.interrupt import RunInterruptedError
    from cyclopsctl.runner import AgentRunError, cancel_run, invoke_send, send_and_wait
    from cyclopsctl.sdk_bridge import ensure_bridge_timeout_covers

    ensure_bridge_timeout_covers(float(timeout_seconds))
    budget = RunBudget(
        phase=_RECOVERY_PHASE,
        deadline_seconds=float(timeout_seconds),
        idle_seconds=None,
    )
    captured: dict[str, Any] = {}

    def _capturing_send(agent_obj: Any, prompt_text: str) -> Any:
        run = invoke_send(agent_obj, prompt_text, None)
        captured["run"] = run
        return run

    try:
        result = send_and_wait(
            agent,
            prompt,
            phase=_RECOVERY_PHASE,
            send_fn=_capturing_send,
            budget=budget,
            stop_requested=stop_requested,
        )
    except AgentRunError as exc:
        if exc.interrupted:
            cancel_run(captured.get("run"))
            raise RunInterruptedError(
                str(exc),
                phase=_RECOVERY_PHASE,
                agent_id=exc.agent_id,
                run_id=exc.run_id,
            ) from exc
        raise
    except RunInterruptedError:
        cancel_run(captured.get("run"))
        raise

    reply = joined_assistant_text(captured.get("run")).strip()
    if not reply:
        reply = (result.result or "").strip()
    agent_id = result.agent_id or getattr(agent, "agent_id", None)
    return reply, agent_id, result.run_id


def _parse_recovery_reply(reply: str) -> dict[str, Any]:
    from cyclopsctl.tasks.parse_prd import ParsePrdError, extract_json_text

    try:
        raw = extract_json_text(reply)
        payload = json.loads(raw)
    except (ParsePrdError, json.JSONDecodeError) as exc:
        raise RecoveryReplyError(str(exc)) from exc
    if not isinstance(payload, dict):
        raise RecoveryReplyError("recovery reply must be a JSON object")
    action = payload.get("action")
    if action not in _RECOVERY_ACTIONS:
        raise RecoveryReplyError(
            "action must be resolved, widen_paths, halt, or retry_with_fallback_model"
        )
    diagnosis = payload.get("diagnosis")
    if not isinstance(diagnosis, str):
        raise RecoveryReplyError("diagnosis must be a string")
    diagnosis = diagnosis.strip()
    if not 1 <= len(diagnosis) <= _DIAGNOSIS_MAX_CHARS:
        raise RecoveryReplyError("diagnosis must be 1 to 500 characters")
    add_raw = payload.get("add_paths", [])
    if add_raw is None:
        add_raw = []
    if not isinstance(add_raw, list) or not all(isinstance(item, str) for item in add_raw):
        raise RecoveryReplyError("add_paths must be an array of strings")
    target = payload.get("target_task_id")
    if target is not None and not isinstance(target, int):
        raise RecoveryReplyError("target_task_id must be an integer or null")
    return {
        "action": action,
        "diagnosis": diagnosis,
        "add_paths": add_raw,
        "target_task_id": target,
    }


def _finish_recovery(
    project_root: Path,
    *,
    tag: str,
    incident_key: str,
    kind: str,
    exit_code: int,
    action: str,
    diagnosis: str,
    add_paths: Sequence[str],
    target_task_id: int | None,
    agent_id: str | None,
    run_id: str | None,
) -> RecoveryResult:
    append_recovery_log(
        project_root,
        tag=tag,
        incident_key=incident_key,
        kind=kind,
        exit_code=exit_code,
        action=action,
        diagnosis=diagnosis,
        add_paths=add_paths,
        target_task_id=target_task_id,
        agent_id=agent_id,
        run_id=run_id,
    )
    return RecoveryResult(
        action=action,
        diagnosis=diagnosis,
        add_paths=tuple(add_paths),
        target_task_id=target_task_id,
        incident_key=incident_key,
        agent_id=agent_id,
        run_id=run_id,
    )


def _read_optional_bytes(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def _restore_bytes_if_changed(path: Path, original: bytes | None) -> None:
    if _read_optional_bytes(path) == original:
        return
    if original is None:
        if path.is_file():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(original)


def widen_task_paths(
    project_root: Path,
    tag: str,
    target_task_id: int,
    add_paths: Sequence[str],
) -> list[str]:
    """Validate and append unique repo-relative paths to a task under store lock."""
    if not add_paths:
        return []

    root = project_root.resolve()
    tasks_path = resolve_tasks_json_path(root)
    label = str(target_task_id)
    normalized_new: list[str] = []
    for index, raw in enumerate(add_paths):
        path = validate_normalize_path_entry(raw, task_id=label, index=index)
        _reject_handover_widen_path(path, task_id=target_task_id)
        normalized_new.append(path)

    with task_store_lock(tasks_path):
        tasks = load_tag_tasks(tasks_path, tag)
        target: dict[str, Any] | None = None
        for row in tasks:
            if row.get("id") == target_task_id:
                target = row
                break
        if target is None:
            raise TaskStoreNotFoundError(f"task not found: {target_task_id}")

        raw_paths = target.get("paths")
        existing: list[str] = []
        if isinstance(raw_paths, list):
            existing = [p for p in raw_paths if isinstance(p, str)]
        seen = set(existing)
        added: list[str] = []
        for path in normalized_new:
            if path in seen:
                continue
            seen.add(path)
            existing.append(path)
            added.append(path)
        if not added:
            return []
        target["paths"] = existing
        save_tag_tasks(tasks_path, tasks, tag=tag, merge=True)

    delete_commit_baseline(commit_baseline_path(root, tag, target_task_id))
    delete_reopen_note(root, tag, target_task_id)
    return added


def _summarize_task_record(task: dict[str, Any]) -> dict[str, Any]:
    deps = task.get("dependencies")
    paths = task.get("paths")
    return {
        "id": task.get("id"),
        "title": task.get("title"),
        "status": task.get("status"),
        "dependencies": list(deps) if isinstance(deps, list) else [],
        "paths": list(paths) if isinstance(paths, list) else [],
    }


def _loop_history_snapshot(
    loop_guard: LoopGuard | None,
    incident_attempts: Mapping[str, int] | None,
) -> dict[str, Any]:
    pair_reopens: list[dict[str, int]] = []
    task_non_advance: list[dict[str, int]] = []
    if loop_guard is not None:
        for (caller_id, owner_id), count in sorted(loop_guard.pair_reopens.items()):
            pair_reopens.append(
                {"caller_id": caller_id, "owner_id": owner_id, "count": count}
            )
        for task_id, count in sorted(loop_guard.task_non_advance.items()):
            task_non_advance.append({"task_id": task_id, "count": count})
    attempts: dict[str, int] = {}
    if incident_attempts:
        attempts = {str(key): int(value) for key, value in incident_attempts.items()}
    return {
        "pair_reopens": pair_reopens,
        "task_non_advance": task_non_advance,
        "incident_attempts": attempts,
    }


def _resolve_failure_log_path(
    project_root: Path,
    hint: Path | None,
) -> Path | None:
    if hint is not None:
        resolved = hint if hint.is_absolute() else (project_root / hint)
        return resolved.resolve() if resolved.is_file() else None
    log_dir = project_root / ".cyclopsctl" / "logs"
    if not log_dir.is_dir():
        return None
    candidates: list[Path] = []
    for pattern in ("verify-cycle-*.log", "gate-*.log"):
        candidates.extend(p for p in log_dir.glob(pattern) if p.is_file())
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _git_output(
    project_root: Path,
    git_args: list[str],
    *,
    runner: RunFn,
    timeout: float,
) -> str:
    try:
        completed = runner(
            ["git", *git_args],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed is None:
        return ""
    return f"{completed.stdout or ''}{completed.stderr or ''}"


def _cap_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    omitted = len(text) - max_chars
    marker = f"... ({omitted} chars truncated)\n"
    keep = max_chars - len(marker)
    if keep <= 0:
        return text[:max_chars]
    return marker + text[-keep:]


def _tail_file_lines(path: Path, max_lines: int) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text if text.endswith("\n") or not text else text
    return "\n".join(lines[-max_lines:])


def _reject_handover_widen_path(normalized: str, *, task_id: int) -> None:
    name = normalized.rsplit("/", 1)[-1]
    if name in _HANDOVER_FORBIDDEN or normalized in _HANDOVER_FORBIDDEN:
        raise TaskStoreValidationError(
            f"task {task_id} path must not be a handover file: {normalized!r}"
        )