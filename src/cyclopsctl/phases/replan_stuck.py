"""Run one stuck replan against the earliest open phase that still has pending work.

The run loop calls this only after it has decided there is no eligible task and
no gate step. This module does not order those steps. A finished attempt
increments the phase ``stuckReplans`` counter, including an empty patch and a
second rejection. An interrupt applies nothing and does not increment.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

from cyclopsctl.agent_reply import joined_assistant_text
from cyclopsctl.budget import BudgetConfig, RunBudget
from cyclopsctl.config import PhasesRunConfig
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.memory import record_runtime_fact
from cyclopsctl.phases.definitions import (
    PhasesDefinitionError,
    load_phases_definitions,
)
from cyclopsctl.phases.predicates import (
    current_phase_name,
    open_phase_names,
    ordered_phase_names,
    phase_settled,
    tasks_in_phase,
)
from cyclopsctl.phases.replan_context import (
    ReplanContextError,
    build_stuck_replan_context,
)
from cyclopsctl.phases.replan_log import append_replan_log
from cyclopsctl.phases.replan_patch import (
    AppliedReplan,
    ReplanPatchError,
    apply_replan_patch,
    capture_replan_snapshot,
)
from cyclopsctl.phases.selection import PhasesContext, task_eligible
from cyclopsctl.phases.state import (
    PhaseCounterState,
    PhaseStateError,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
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
from cyclopsctl.tasks.cli import get_next_task
from cyclopsctl.tasks.models import resolve_replan_model
from cyclopsctl.tasks.store import TaskStore, TaskStoreError

logger = logging.getLogger(__name__)

StuckOutcome = Literal["applied", "unchanged", "rejected"]
_PHASE = "stuck-replan"
_RUNNABLE = frozenset({"pending", "in-progress"})


class ReplanStuckError(Exception):
    """Stuck replan could not be started (not a patch rejection or a cap stop)."""


@dataclass(frozen=True)
class StuckTarget:
    """Earliest open phase that still has a pending task and nothing eligible."""

    phase: str
    pending_task_id: int
    lookup_reason: str


@dataclass(frozen=True)
class StuckReplanResult:
    """Outcome of one ``run_stuck_replan`` call."""

    ran: bool
    stopped: bool
    reason: str | None
    phase: str | None
    outcome: StuckOutcome | None
    attempts: int
    stuck_replans: int
    pending_task_id: int | None = None
    added_ids: tuple[int, ...] = ()
    deferred_ids: tuple[int, ...] = ()

    @property
    def exit_code(self) -> int | None:
        """Process exit for a stuck stop; ``None`` when the run may continue."""
        return 5 if self.stopped else None


def detect_stuck_phase(
    project_root: Path,
    tag: str,
    *,
    held_ids: Collection[int] | None = None,
) -> StuckTarget | None:
    """Return the stuck target, or ``None`` when a task is eligible or a gate step is due.

    A gate step is a waiting or failed gate, a passed gate whose replan is still
    pending, or a pending gate whose phase is already settled. The last phase
    is eligible for a stuck replan even when it has no gate.
    """
    root = project_root.resolve()
    try:
        config = load_phases_definitions(root, tag)
    except PhasesDefinitionError as exc:
        raise ReplanStuckError(str(exc)) from exc
    if config is None:
        return None
    try:
        tasks = _load_tasks(root, tag)
    except TaskStoreError as exc:
        raise ReplanStuckError(str(exc)) from exc
    state = load_phase_state(resolve_phase_state_path(root), tag)
    if _any_eligible(config, state, tasks):
        return None
    if _gate_step_due(config, state, tasks, held_ids=held_ids):
        return None
    open_names = open_phase_names(config, state)
    held = {task_id for task_id in (held_ids or ()) if isinstance(task_id, int)}
    for name in ordered_phase_names(config):
        if name not in open_names:
            continue
        pending_id = _first_pending_id(name, tasks, held_ids=held)
        if pending_id is None:
            continue
        lookup = get_next_task(root, tag=tag)
        reason = lookup.reason or (
            f"phase {name!r} has pending task {pending_id} and nothing is eligible"
        )
        return StuckTarget(phase=name, pending_task_id=pending_id, lookup_reason=reason)
    return None


def run_stuck_replan(
    project_root: Path,
    *,
    tag: str,
    phases: PhasesRunConfig | None = None,
    budget: BudgetConfig | None = None,
    create_agent: CreateAgentFn | None = None,
    send_fn: SendFn | None = None,
    wait_fn: WaitFn | None = None,
    api_key: str | None = None,
    list_models: Callable[..., Any] | None = None,
    stop_requested: Callable[[], bool] | None = None,
    held_ids: Collection[int] | None = None,
) -> StuckReplanResult:
    """Run at most one stuck replan, or stop when disabled or at the cap.

    Does not loop back into task selection. The caller decides whether the
    queue is still stuck after this returns.
    """
    root = project_root.resolve()
    settings = phases or PhasesRunConfig()
    limits = budget or BudgetConfig()
    target = detect_stuck_phase(root, tag, held_ids=held_ids)
    if target is None:
        return StuckReplanResult(
            ran=False,
            stopped=False,
            reason=None,
            phase=None,
            outcome=None,
            attempts=0,
            stuck_replans=0,
        )

    count = _stuck_count(root, tag, target.phase)
    if not settings.replan_on_stuck or count >= settings.max_stuck_replans:
        why = "disabled" if not settings.replan_on_stuck else "cap"
        return StuckReplanResult(
            ran=False,
            stopped=True,
            reason=_stop_reason(target, count=count, cap=settings.max_stuck_replans, why=why),
            phase=target.phase,
            outcome=None,
            attempts=0,
            stuck_replans=count,
            pending_task_id=target.pending_task_id,
        )

    model = resolve_replan_model(
        settings.replan_model,
        api_key=api_key,
        list_models=list_models,
        log_fn=lambda line: logger.info("%s", line),
    )
    run_budget = _replan_budget(limits)
    prompt = _initial_prompt(root, tag, target, settings.max_new_tasks)
    first = _one_attempt(
        root,
        tag=tag,
        target=target,
        prompt=prompt,
        model=model,
        api_key=api_key,
        max_new_tasks=settings.max_new_tasks,
        budget=run_budget,
        create_agent=create_agent,
        send_fn=send_fn,
        wait_fn=wait_fn,
        stop_requested=stop_requested,
    )
    _log_attempt(root, tag, target, first)
    if first.outcome != "rejected":
        updated = _increment_stuck(root, tag, target.phase)
        _record_applied_fact(root, target, first, source_attempt=1)
        return _result(
            target,
            first.outcome,
            attempts=1,
            stuck_replans=updated,
            applied=first.applied,
        )

    repair = _repair_prompt(invalid_response=first.raw_patch, error_message=first.reason or "")
    second = _one_attempt(
        root,
        tag=tag,
        target=target,
        prompt=repair,
        model=model,
        api_key=api_key,
        max_new_tasks=settings.max_new_tasks,
        budget=run_budget,
        create_agent=create_agent,
        send_fn=send_fn,
        wait_fn=wait_fn,
        stop_requested=stop_requested,
    )
    _log_attempt(root, tag, target, second)
    updated = _increment_stuck(root, tag, target.phase)
    _record_applied_fact(root, target, second, source_attempt=2)
    if second.outcome == "rejected":
        logger.warning(
            "Stuck replan for phase %s rejected twice (%s); counts toward the cap (%s)",
            target.phase,
            second.reason,
            updated,
        )
    return _result(
        target,
        second.outcome,
        attempts=2,
        stuck_replans=updated,
        applied=second.applied,
    )


def reset_stuck_replans_for_phase(project_root: Path, *, tag: str, phase: str) -> bool:
    """Zero ``stuckReplans`` for ``phase`` after a task in that phase becomes done.

    Returns True when a non-zero counter was cleared. Missing phase config is a
    no-op so unphased projects stay untouched.
    """
    root = project_root.resolve()
    phase_name = phase.strip()
    tag_name = tag.strip()
    if not phase_name or not tag_name:
        return False
    try:
        config = load_phases_definitions(root, tag_name)
    except PhasesDefinitionError:
        return False
    if config is None:
        return False
    if phase_name not in ordered_phase_names(config):
        return False
    path = resolve_phase_state_path(root)
    try:
        state = load_phase_state(path, tag_name)
    except PhaseStateError:
        return False
    counter = state.phases.get(phase_name)
    if counter is None or counter.stuck_replans == 0:
        return False
    counter.stuck_replans = 0
    state.phases[phase_name] = counter
    save_phase_state(path, state)
    return True


@dataclass
class _Attempt:
    outcome: StuckOutcome
    raw_patch: str
    reason: str | None
    applied: AppliedReplan | None
    agent_id: str | None
    run_id: str | None


def _any_eligible(
    config: Any,
    state: PhaseTagState,
    tasks: list[dict[str, Any]],
) -> bool:
    indexed = {str(task.get("id")): task for task in tasks}
    phases_ctx = PhasesContext(config=config, tag_state=state)
    for task in tasks:
        status = task.get("status")
        if not isinstance(status, str) or status.strip() not in _RUNNABLE:
            continue
        if task_eligible(task, indexed, phases_ctx):
            return True
    return False


def _gate_step_due(
    config: Any,
    state: PhaseTagState,
    tasks: list[dict[str, Any]],
    *,
    held_ids: Collection[int] | None = None,
) -> bool:
    name = current_phase_name(config, state)
    if name is None:
        return False
    phase = next((item for item in config.phases if item.name == name), None)
    if phase is None or phase.gate is None:
        return False
    gate = state.gate_state(phase.gate.id)
    if gate.state in {"waiting", "failed"}:
        return True
    if gate.state == "passed" and gate.replan == "pending":
        return True
    if gate.state == "pending" and phase_settled(name, tasks, held_ids=held_ids):
        return True
    return False


def _first_pending_id(
    phase_name: str,
    tasks: list[dict[str, Any]],
    *,
    held_ids: Collection[int] | None = None,
) -> int | None:
    ids: list[int] = []
    for task in tasks_in_phase(phase_name, tasks):
        status = task.get("status")
        if not isinstance(status, str) or status.strip() != "pending":
            continue
        raw = task.get("id")
        if isinstance(raw, int) and not isinstance(raw, bool):
            if held_ids and raw in held_ids:
                continue
            ids.append(raw)
    if not ids:
        return None
    return min(ids)


def _load_tasks(project_root: Path, tag: str) -> list[dict[str, Any]]:
    store = TaskStore(project_root)
    loaded = store.load_tag_tasks(tag)
    return [task for task in loaded if isinstance(task, dict)]


def _stuck_count(project_root: Path, tag: str, phase: str) -> int:
    state = load_phase_state(resolve_phase_state_path(project_root), tag)
    counter = state.phases.get(phase)
    if counter is None:
        return 0
    return counter.stuck_replans


def _increment_stuck(project_root: Path, tag: str, phase: str) -> int:
    path = resolve_phase_state_path(project_root)
    state = load_phase_state(path, tag)
    counter = state.phases.get(phase, PhaseCounterState())
    counter.stuck_replans += 1
    state.phases[phase] = counter
    save_phase_state(path, state)
    return counter.stuck_replans


def _stop_reason(target: StuckTarget, *, count: int, cap: int, why: str) -> str:
    if why == "disabled":
        return (
            f"stuck in phase {target.phase!r} on task {target.pending_task_id} "
            "(stuck replans disabled)"
        )
    return (
        f"stuck in phase {target.phase!r} on task {target.pending_task_id} "
        f"(stuckReplans {count}/{cap})"
    )


def _one_attempt(
    project_root: Path,
    *,
    tag: str,
    target: StuckTarget,
    prompt: str,
    model: Any,
    api_key: str | None,
    max_new_tasks: int,
    budget: RunBudget,
    create_agent: CreateAgentFn | None,
    send_fn: SendFn | None,
    wait_fn: WaitFn | None,
    stop_requested: Callable[[], bool] | None,
) -> _Attempt:
    snapshot = capture_replan_snapshot(project_root)
    agent = create_local_agent(
        model=model,
        project_root=project_root,
        api_key=api_key,
        create_agent=create_agent,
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
            phase=_PHASE,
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
                phase=_PHASE,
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
    try:
        applied = apply_replan_patch(
            project_root,
            reply,
            tag=tag,
            target_phase=target.phase,
            max_new_tasks=max_new_tasks,
            snapshot=snapshot,
            default_tier="medium",
        )
    except ReplanPatchError as exc:
        return _Attempt(
            outcome="rejected",
            raw_patch=reply,
            reason=str(exc),
            applied=None,
            agent_id=result.agent_id,
            run_id=result.run_id,
        )
    outcome: StuckOutcome = "unchanged" if _no_changes(applied) else "applied"
    return _Attempt(
        outcome=outcome,
        raw_patch=reply,
        reason=None,
        applied=applied,
        agent_id=result.agent_id,
        run_id=result.run_id,
    )


def _log_attempt(
    project_root: Path,
    tag: str,
    target: StuckTarget,
    attempt: _Attempt,
) -> None:
    append_replan_log(
        project_root,
        tag=tag,
        kind="stuck",
        phase=target.phase,
        raw_patch=attempt.raw_patch,
        outcome=attempt.outcome,
        agent_id=attempt.agent_id,
        run_id=attempt.run_id,
        rejection_reason=attempt.reason,
    )


def _record_applied_fact(
    project_root: Path,
    target: StuckTarget,
    attempt: _Attempt,
    *,
    source_attempt: int,
) -> None:
    if attempt.outcome != "applied" or attempt.applied is None:
        return
    record_runtime_fact(
        project_root,
        (
            f"Stuck replan applied on phase {target.phase} "
            f"(attempt {source_attempt}): edited {list(attempt.applied.edited_ids)}, "
            f"added {list(attempt.applied.added_ids)}, "
            f"deferred {list(attempt.applied.deferred_ids)}. {attempt.applied.summary}"
        ),
        source_task=_fact_task_id(attempt.applied),
        extra_tags=("phases",),
    )


def _initial_prompt(
    project_root: Path,
    tag: str,
    target: StuckTarget,
    max_new_tasks: int,
) -> str:
    try:
        return build_stuck_replan_context(
            project_root,
            tag=tag,
            target_phase=target.phase,
            lookup_reason=target.lookup_reason,
            max_new_tasks=max_new_tasks,
        )
    except ReplanContextError as exc:
        raise ReplanStuckError(str(exc)) from exc


def _repair_prompt(*, invalid_response: str, error_message: str) -> str:
    return (
        "Your previous stuck replan patch was rejected. "
        "Reply with one corrected JSON object of the form "
        '{"summary": "...", "ops": [...]} and nothing else. '
        "Do not edit queue files.\n\n"
        f"Validation error:\n{error_message}\n\n"
        f"Rejected reply:\n{invalid_response}\n"
    )


def _replan_budget(budget: BudgetConfig) -> RunBudget:
    impl = budget.for_phase("implementation")
    return RunBudget(
        phase=_PHASE,
        deadline_seconds=impl.deadline_seconds,
        idle_seconds=impl.idle_seconds,
    )


def _no_changes(applied: AppliedReplan) -> bool:
    return not applied.edited_ids and not applied.added_ids and not applied.deferred_ids


def _fact_task_id(applied: AppliedReplan) -> int | None:
    for group in (applied.edited_ids, applied.added_ids, applied.deferred_ids):
        if group:
            return group[0]
    return None


def _result(
    target: StuckTarget,
    outcome: StuckOutcome,
    *,
    attempts: int,
    stuck_replans: int,
    applied: AppliedReplan | None = None,
) -> StuckReplanResult:
    return StuckReplanResult(
        ran=True,
        stopped=False,
        reason=None,
        phase=target.phase,
        outcome=outcome,
        attempts=attempts,
        stuck_replans=stuck_replans,
        pending_task_id=target.pending_task_id,
        added_ids=applied.added_ids if applied is not None else (),
        deferred_ids=applied.deferred_ids if applied is not None else (),
    )
