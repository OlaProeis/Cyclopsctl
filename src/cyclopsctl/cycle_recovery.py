"""Exception recovery, repeated path-breach escalation, and desk restart context.

Extracted from :mod:`cyclopsctl.loop`. Symbols are re-exported there so existing
callers keep importing them from the cycle loop.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from cyclopsctl.alignment import HandoverAlignmentError
from cyclopsctl.config import ConfigError, CyclopsctlConfig
from cyclopsctl.cycle_commit import REPEATED_RESTORE_THRESHOLD
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.logging import CycleLogger
from cyclopsctl.parallel_schedule import (
    DirtyMainCheckoutError,
    ParallelBatchIncompleteError,
    ParallelWorktreeError,
)
from cyclopsctl.recovery import LoopGuard, run_recovery
from cyclopsctl.routing import ModelRouter, ModelTier
from cyclopsctl.runner import STARTUP_EXIT_CODE, AgentRunError
from cyclopsctl.task_commit import (
    PathBreachError,
    ReopenUncommittedOwnerError,
    TaskCommitError,
    commit_baseline_path,
    delete_commit_baseline,
)
from cyclopsctl.task_selection import TaskQueueBlockedError
from cyclopsctl.verification import VerificationFailedError
from cyclopsctl.verify import (
    AiContextVerificationError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
)

_RUN_ID_RE = re.compile(r"[A-Za-z0-9._-]+")
_RESTART_CONTEXT_FIELDS = (
    "previous_run_id",
    "attempt",
    "reason",
    "error_type",
    "failure_class",
    "task_id",
    "native_crash",
)


def _loop_mod():
    from cyclopsctl import loop as loop_mod

    return loop_mod


def _recovery_case(
    exc: BaseException,
) -> tuple[str, int, str, tuple[int, ...], Path | None] | None:
    """Map a recoverable exit-1 or exit-2 error to recovery arguments."""
    from cyclopsctl.preflight import PreflightError
    from cyclopsctl.tasks.parse_prd import ParseCancelled

    if isinstance(
        exc,
        (
            RunInterruptedError,
            ConfigError,
            PreflightError,
            ParseCancelled,
        ),
    ):
        return None
    affected = _affected_task_ids(exc)
    log_path = getattr(exc, "log_path", None)
    failure_log = log_path if isinstance(log_path, Path) else None
    if isinstance(exc, ReopenUncommittedOwnerError):
        return ("reopen_uncommitted_owner", 2, exc.incident_key, affected, failure_log)
    if isinstance(exc, PathBreachError):
        return ("path_breach", 1, "path_breach", affected, failure_log)
    if isinstance(exc, TaskCommitError):
        return ("task_commit", 1, "task_commit", affected, failure_log)
    if isinstance(exc, DirtyMainCheckoutError):
        return ("dirty_main_checkout", 1, "dirty_main_checkout", affected, failure_log)
    if isinstance(exc, ParallelWorktreeError):
        return ("parallel_worktree", 1, "parallel_worktree", affected, failure_log)
    if isinstance(exc, ParallelBatchIncompleteError):
        return (
            "parallel_batch_incomplete",
            1,
            "parallel_batch_incomplete",
            affected,
            failure_log,
        )
    if isinstance(exc, VerificationFailedError):
        return ("verification_failed", 2, "verification_failed", affected, failure_log)
    if isinstance(exc, HandoverVerificationError):
        return ("handover_verification", 2, "handover_verification", affected, failure_log)
    if isinstance(exc, HandoverAlignmentError):
        return ("handover_alignment", 2, "handover_alignment", affected, failure_log)
    if isinstance(exc, ImplementationHandoverViolationError):
        return (
            "implementation_handover",
            2,
            "implementation_handover",
            affected,
            failure_log,
        )
    if isinstance(exc, AiContextVerificationError):
        return ("ai_context_verification", 2, "ai_context_verification", affected, failure_log)
    if isinstance(exc, TaskQueueBlockedError):
        return ("task_queue_blocked", 2, "task_queue_blocked", affected, failure_log)
    if isinstance(exc, AgentRunError):
        if exc.exit_code == STARTUP_EXIT_CODE:
            return None
        return ("agent_run", 2, "agent_run", affected, failure_log)
    return None


def _affected_task_ids(exc: BaseException) -> tuple[int, ...]:
    found: list[int] = []

    def add(value: object) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, int):
            found.append(value)
            return
        if isinstance(value, str) and value.strip().isdigit():
            found.append(int(value.strip()))

    add(getattr(exc, "task_id", None))
    add(getattr(exc, "caller_task_id", None))
    owners = getattr(exc, "owner_task_ids", ())
    if isinstance(owners, (list, tuple)):
        for owner_id in owners:
            add(owner_id)
    deduped: list[int] = []
    for task_id in found:
        if task_id not in deduped:
            deduped.append(task_id)
    return tuple(deduped)


def _reset_guard_after_recovery(
    guard: LoopGuard,
    incident_key: str,
    affected_task_ids: Sequence[int],
) -> None:
    if incident_key.startswith("loop:task:"):
        guard.reset_non_advance(int(incident_key.rsplit(":", 1)[-1]))
    elif incident_key.startswith("loop:"):
        parts = incident_key.split(":")
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            guard.reset_reopen_pair(int(parts[1]), int(parts[2]))
    for task_id in affected_task_ids:
        guard.reset_non_advance(int(task_id))
        for caller_id, owner_id in list(guard.pair_reopens):
            if int(task_id) in (caller_id, owner_id):
                guard.reset_reopen_pair(caller_id, owner_id)


def _refresh_after_recovery(
    config: CyclopsctlConfig,
    *,
    affected_task_ids: Sequence[int],
    raw_get_next_task: Callable[..., Any],
    resume_exclude: set[int],
    log: CycleLogger,
) -> None:
    """Drop commit baselines and rewrite the handover after a recovery resume."""
    loop_mod = _loop_mod()
    tag = loop_mod._resolve_active_tag(config)
    for task_id in affected_task_ids:
        delete_commit_baseline(commit_baseline_path(config.project_root, tag, int(task_id)))
    try:
        loop_mod._write_task_handover(
            config,
            get_next_task_fn=raw_get_next_task,
            exclude_task_ids=set(resume_exclude) or None,
            tag=tag,
        )
    except Exception as exc:
        log.log_warning(
            f"Recovery resume could not refresh the handover: {exc}",
            error=str(exc),
        )


def _invoke_run_recovery(
    state: Any,
    *,
    kind: str,
    exit_code: int,
    incident_key: str,
    error_text: str,
    affected_task_ids: Sequence[int],
    failure_log_path: Path | None,
    raw_get_next_task: Callable[..., Any],
    resume_exclude: set[int],
    log: CycleLogger,
    failed_model_id: str | None = None,
    bridge_error_code: str | None = None,
    model_router: ModelRouter | None = None,
    excluded_models_by_task: dict[int, set[str]] | None = None,
    fallback_notes_by_task: dict[int, str] | None = None,
    exc: BaseException | None = None,
    cycle_number: int = 0,
    escalated_tier_by_task: dict[int, ModelTier] | None = None,
) -> bool:
    """Run one recovery attempt. True when the current step should be retried."""
    loop_mod = _loop_mod()
    if not loop_mod._recovery_should_invoke(state):
        return False
    fn = state.run_recovery_fn or run_recovery
    tag = loop_mod._resolve_active_tag(state.config) or "master"
    log.log_warning(
        f"Starting recovery agent ({kind}, exit {exit_code}, incident={incident_key})",
        kind=kind,
        exit_code=exit_code,
        incident_key=incident_key,
    )
    try:
        outcome = fn(
            state.config.project_root,
            state.config,
            tag=tag,
            kind=kind,
            exit_code=exit_code,
            incident_key=incident_key,
            error_text=error_text,
            affected_task_ids=tuple(affected_task_ids),
            incident_attempts=state.incident_attempts,
            run_attempts=state.run_recovery_attempts,
            loop_guard=state.guard,
            failure_log_path=failure_log_path,
            api_key=state.api_key,
            stop_requested=state.stop_requested,
            failed_model_id=failed_model_id,
            bridge_error_code=bridge_error_code,
            print_on_halt=False,
        )
    except RunInterruptedError:
        raise
    except Exception as recovery_exc:
        # A recovery agent that cannot start must not replace the original exit.
        log.log_warning(
            f"Recovery agent failed ({kind}); keeping exit {exit_code}: {recovery_exc}",
            kind=kind,
            exit_code=exit_code,
            incident_key=incident_key,
            error=str(recovery_exc),
        )
        return False
    state.incident_attempts[incident_key] = int(state.incident_attempts.get(incident_key, 0)) + 1
    state.run_recovery_attempts += 1
    action = str(getattr(outcome, "action", "") or "")
    diagnosis = str(getattr(outcome, "diagnosis", "") or "")
    log.log_warning(
        f"Recovery finished ({kind}): action={action} — {diagnosis}",
        kind=kind,
        exit_code=exit_code,
        incident_key=incident_key,
        action=action,
        diagnosis=diagnosis,
    )
    if action in {"halt", "capped"} and exc is not None:
        setattr(exc, "recovery_diagnosis", diagnosis)
        setattr(exc, "recovery_action", action)
    if action == "retry_with_fallback_model":
        target_task_id = loop_mod._recovery_fallback_target_task_id(outcome, affected_task_ids)
        if (
            target_task_id is None
            or not failed_model_id
            or model_router is None
            or excluded_models_by_task is None
            or fallback_notes_by_task is None
        ):
            log.log_warning(
                "Recovery requested model fallback but target task or failed "
                "model is missing; keeping original exit",
                kind=kind,
                exit_code=exit_code,
                incident_key=incident_key,
                action=action,
                target_task_id=target_task_id,
                failed_model_id=failed_model_id,
            )
            return False
        excluded = excluded_models_by_task.setdefault(target_task_id, set())
        excluded.add(failed_model_id)
        next_model = model_router.next_fallback_model(
            failed_model_id,
            excluded_model_ids=excluded,
        )
        if next_model is None:
            log.log_warning(
                "Recovery requested model fallback but no cross-provider model "
                "remains; keeping original exit",
                kind=kind,
                exit_code=exit_code,
                incident_key=incident_key,
                task_id=target_task_id,
                failed_model_id=failed_model_id,
                excluded_model_ids=sorted(excluded),
            )
            return False
        fallback_notes_by_task[target_task_id] = loop_mod._recovery_model_fallback_resume_note(
            diagnosis=str(getattr(outcome, "diagnosis", "") or ""),
            failed_model_id=failed_model_id,
            fallback_model_id=next_model.id,
        )
    if action not in loop_mod._RECOVERY_RESUME_ACTIONS:
        return False
    if (
        escalated_tier_by_task is not None
        and affected_task_ids
        and kind != "verification_failed"
    ):
        for escalated_task_id in affected_task_ids:
            loop_mod._escalate_task_tier(
                int(escalated_task_id),
                current_tier=model_router.complexity_report.tier_for(int(escalated_task_id))
                if model_router is not None
                else None,
                escalated_tiers=escalated_tier_by_task,
                config=state.config,
                log=log,
                reason=f"recovery {action}",
                cycle_number=cycle_number,
            )
    state.result.recovery_attempts += 1
    _reset_guard_after_recovery(state.guard, incident_key, affected_task_ids)
    _refresh_after_recovery(
        state.config,
        affected_task_ids=affected_task_ids,
        raw_get_next_task=raw_get_next_task,
        resume_exclude=resume_exclude,
        log=log,
    )
    return True


def _offer_exception_recovery(
    exc: BaseException,
    *,
    fallback_task_id: int | None = None,
    failed_model_id: str | None = None,
    model_router: ModelRouter,
    escalated_tier_by_task: dict[int, ModelTier],
    config: CyclopsctlConfig,
    log: CycleLogger,
    cycle_number: int,
    resume: Callable[..., bool],
) -> bool:
    """Offer one recovery resume for a recoverable exception."""
    if isinstance(exc, RunInterruptedError):
        raise exc
    case = _recovery_case(exc)
    if case is None:
        return False
    kind, exit_code, incident_key, affected, failure_log = case
    affected_task_ids: tuple[int, ...] = affected
    if not affected_task_ids and fallback_task_id is not None:
        affected_task_ids = (fallback_task_id,)
    if isinstance(exc, VerificationFailedError):
        loop_mod = _loop_mod()
        verify_task_id = exc.task_id
        if verify_task_id is not None:
            loop_mod._escalate_task_tier(
                verify_task_id,
                current_tier=model_router.complexity_report.tier_for(verify_task_id),
                escalated_tiers=escalated_tier_by_task,
                config=config,
                log=log,
                reason="verification failure",
                cycle_number=cycle_number,
            )
        elif fallback_task_id is not None:
            loop_mod._escalate_task_tier(
                fallback_task_id,
                current_tier=model_router.complexity_report.tier_for(fallback_task_id),
                escalated_tiers=escalated_tier_by_task,
                config=config,
                log=log,
                reason="verification failure",
                cycle_number=cycle_number,
            )
    if ":" not in incident_key and affected_task_ids:
        incident_key = f"{incident_key}:{affected_task_ids[0]}"
    bridge_error_code = getattr(exc, "bridge_error_code", None)
    return resume(
        kind=kind,
        exit_code=exit_code,
        incident_key=incident_key,
        error_text=str(exc),
        affected_task_ids=affected_task_ids,
        failure_log_path=failure_log,
        failed_model_id=failed_model_id,
        bridge_error_code=bridge_error_code,
        exc=exc,
    )


def repeated_restore_paths(
    exc: BaseException,
    consecutive_restored_paths: Mapping[str, int],
) -> tuple[str, ...]:
    """Paths on ``exc`` that have already been restored on two consecutive cycles."""
    if not isinstance(exc, PathBreachError):
        return ()
    repeated: list[str] = []
    for raw in exc.paths:
        norm = str(raw).replace("\\", "/").strip()
        if consecutive_restored_paths.get(norm, 0) >= REPEATED_RESTORE_THRESHOLD:
            repeated.append(norm)
    return tuple(repeated)


def escalate_repeated_path_breach(
    exc: BaseException,
    *,
    consecutive_restored_paths: Mapping[str, int],
    task_id: int,
    resume: Callable[..., bool],
) -> bool:
    """Escalate one repeated out-of-paths restore to ``run_recovery``.

    Returns True when recovery resumes the cycle. Returns False when ``exc``
    is not a repeated restore. Raises :class:`PathBreachError` naming the
    conflicting path when recovery halts or is disabled.
    """
    repeated = repeated_restore_paths(exc, consecutive_restored_paths)
    if not repeated:
        return False
    path = repeated[0]
    resumed = resume(
        kind="repeated_path_breach_loop",
        exit_code=1,
        incident_key=f"repeated_restore:{path}",
        error_text=(
            f"{path} was modified and reverted on consecutive cycles "
            "(typically a broken pre-existing file outside task paths)."
        ),
        affected_task_ids=(int(task_id),),
        exc=exc,
    )
    if resumed:
        return True
    if isinstance(exc, PathBreachError) and tuple(exc.paths) == repeated:
        raise exc
    raise PathBreachError(task_id, repeated)


def restart_context_path(project_root: Path, run_id: str) -> Path:
    return (
        project_root / ".cyclopsctl" / "desk" / "restart-context" / f"{run_id}.json"
    )


def load_and_consume_restart_context(
    project_root: Path,
    run_id: str | None,
) -> dict[str, Any] | None:
    """Read and delete ``.cyclopsctl/desk/restart-context/<run-id>.json``.

    Returns the desk restart fields, or None when there is no run id or file.
    A file that is not valid JSON is left in place.
    """
    if run_id is None:
        return None
    cleaned = str(run_id).strip()
    if not cleaned or _RUN_ID_RE.fullmatch(cleaned) is None:
        return None
    path = restart_context_path(project_root, cleaned)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    context = {key: payload.get(key) for key in _RESTART_CONTEXT_FIELDS}
    path.unlink()
    return context


def _restart_task_id(context: Mapping[str, Any]) -> int | None:
    raw = context.get("task_id")
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    return None


def apply_restart_context_tier(
    context: Mapping[str, Any],
    *,
    config: CyclopsctlConfig,
    model_router: ModelRouter | None,
    escalated_tiers: dict[int, ModelTier],
    log: CycleLogger,
    cycle_number: int = 0,
) -> ModelTier | None:
    """Raise the failing task's capability tier by one rung when that is possible."""
    task_id = _restart_task_id(context)
    if task_id is None:
        return None
    current_tier = None
    if model_router is not None:
        current_tier = model_router.complexity_report.tier_for(task_id)
    return _loop_mod()._escalate_task_tier(
        task_id,
        current_tier=current_tier,
        escalated_tiers=escalated_tiers,
        config=config,
        log=log,
        reason="desk restart",
        cycle_number=cycle_number,
    )
