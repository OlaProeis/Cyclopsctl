"""Run the dedicated gate-replan agent and record its outcome.

Called by the run loop when a passed gate still has ``replan: pending``
(including after a crash). Stuck replans and cycle selection stay elsewhere.

A rejection is sent back once. A second rejection records ``rejected`` and
returns so the caller can enter the next phase. An interrupt cancels the
in-flight run, applies nothing, and leaves the gate ``pending``.
"""

from __future__ import annotations

import logging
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
from cyclopsctl.phases.predicates import ordered_phase_names
from cyclopsctl.phases.replan_context import (
    ReplanContextError,
    build_gate_replan_context,
)
from cyclopsctl.phases.replan_log import append_replan_log
from cyclopsctl.phases.replan_patch import (
    AppliedReplan,
    ReplanPatchError,
    apply_replan_patch,
    capture_replan_snapshot,
)
from cyclopsctl.phases.state import (
    GateRuntimeState,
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
from cyclopsctl.tasks.models import resolve_replan_model

logger = logging.getLogger(__name__)

GateReplanOutcomeName = Literal["applied", "unchanged", "rejected"]

_PHASE = "gate-replan"


class ReplanGateError(Exception):
    """Gate replan could not be started (not a patch rejection)."""


@dataclass(frozen=True)
class PendingGateReplan:
    """A passed gate whose replan has not been settled."""

    gate_id: str
    finished_phase: str
    target_phase: str


@dataclass(frozen=True)
class GateReplanResult:
    """Outcome of one ``run_pending_gate_replan`` call."""

    ran: bool
    outcome: GateReplanOutcomeName | None
    gate_id: str | None
    finished_phase: str | None
    target_phase: str | None
    attempts: int
    added_ids: tuple[int, ...] = ()
    deferred_ids: tuple[int, ...] = ()

    @property
    def continues(self) -> bool:
        """True when the next phase may be selected (settled or nothing to do)."""
        return not self.ran or self.outcome in {"applied", "unchanged", "rejected"}


def run_pending_gate_replan(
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
) -> GateReplanResult:
    """Run at most one pending gate replan (two agent attempts on rejection).

    When no gate is ``passed`` with ``replan == pending``, returns ``ran=False``
    without creating an agent. A still-pending replan (crash before this
    function finished) is picked up on the next call and run once.
    """
    root = project_root.resolve()
    settings = phases or PhasesRunConfig()
    limits = budget or BudgetConfig()
    pending = find_pending_gate_replan(root, tag)
    if pending is None:
        return GateReplanResult(
            ran=False,
            outcome=None,
            gate_id=None,
            finished_phase=None,
            target_phase=None,
            attempts=0,
        )

    model = resolve_replan_model(
        settings.replan_model,
        api_key=api_key,
        list_models=list_models,
        log_fn=lambda line: logger.info("%s", line),
    )
    run_budget = _replan_budget(limits)
    prompt = _initial_prompt(root, tag, pending, settings.max_new_tasks)

    first = _one_attempt(
        root,
        tag=tag,
        pending=pending,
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
    _log_attempt(root, tag, pending, first)
    if first.outcome != "rejected":
        _store_replan_outcome(root, tag, pending.gate_id, first.outcome)
        _record_applied_fact(root, pending, first, source_attempt=1)
        return _result(pending, first.outcome, attempts=1, applied=first.applied)

    repair = _repair_prompt(invalid_response=first.raw_patch, error_message=first.reason or "")
    second = _one_attempt(
        root,
        tag=tag,
        pending=pending,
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
    _log_attempt(root, tag, pending, second)
    _store_replan_outcome(root, tag, pending.gate_id, second.outcome)
    _record_applied_fact(root, pending, second, source_attempt=2)
    if second.outcome == "rejected":
        logger.warning(
            "Gate %s replan rejected twice (%s); continuing into phase %s",
            pending.gate_id,
            second.reason,
            pending.target_phase,
        )
    return _result(pending, second.outcome, attempts=2, applied=second.applied)


def find_pending_gate_replan(project_root: Path, tag: str) -> PendingGateReplan | None:
    """Earliest passed gate whose replan is still ``pending``, else ``None``."""
    root = project_root.resolve()
    try:
        config = load_phases_definitions(root, tag)
    except PhasesDefinitionError as exc:
        raise ReplanGateError(str(exc)) from exc
    if config is None:
        return None
    names = ordered_phase_names(config)
    state = load_phase_state(resolve_phase_state_path(root), tag)
    for index, phase in enumerate(config.phases):
        gate_def = phase.gate
        if gate_def is None:
            continue
        runtime = state.gate_state(gate_def.id)
        if runtime.state != "passed" or runtime.replan != "pending":
            continue
        if index + 1 >= len(names):
            raise ReplanGateError(
                f"gate {gate_def.id} replan is pending but phase {phase.name!r} "
                "has no later phase"
            )
        return PendingGateReplan(
            gate_id=gate_def.id,
            finished_phase=phase.name,
            target_phase=names[index + 1],
        )
    return None


@dataclass
class _Attempt:
    outcome: GateReplanOutcomeName
    raw_patch: str
    reason: str | None
    applied: AppliedReplan | None
    agent_id: str | None
    run_id: str | None


def _one_attempt(
    project_root: Path,
    *,
    tag: str,
    pending: PendingGateReplan,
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
            target_phase=pending.target_phase,
            max_new_tasks=max_new_tasks,
            snapshot=snapshot,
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
    outcome: GateReplanOutcomeName = (
        "unchanged" if _no_changes(applied) else "applied"
    )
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
    pending: PendingGateReplan,
    attempt: _Attempt,
) -> None:
    append_replan_log(
        project_root,
        tag=tag,
        kind="gate",
        gate_id=pending.gate_id,
        phase=pending.target_phase,
        raw_patch=attempt.raw_patch,
        outcome=attempt.outcome,
        agent_id=attempt.agent_id,
        run_id=attempt.run_id,
        rejection_reason=attempt.reason,
    )


def _record_applied_fact(
    project_root: Path,
    pending: PendingGateReplan,
    attempt: _Attempt,
    *,
    source_attempt: int,
) -> None:
    if attempt.outcome != "applied" or attempt.applied is None:
        return
    record_runtime_fact(
        project_root,
        _applied_fact(pending, attempt.applied, source_attempt=source_attempt),
        source_task=_fact_task_id(attempt.applied),
        extra_tags=("phases",),
    )


def _store_replan_outcome(
    project_root: Path,
    tag: str,
    gate_id: str,
    outcome: GateReplanOutcomeName,
) -> None:
    path = resolve_phase_state_path(project_root)
    state = load_phase_state(path, tag)
    current = state.gates.get(gate_id, GateRuntimeState())
    current.replan = outcome
    state.gates[gate_id] = current
    save_phase_state(path, state)


def _initial_prompt(
    project_root: Path,
    tag: str,
    pending: PendingGateReplan,
    max_new_tasks: int,
) -> str:
    try:
        return build_gate_replan_context(
            project_root,
            tag=tag,
            finished_phase=pending.finished_phase,
            target_phase=pending.target_phase,
            max_new_tasks=max_new_tasks,
        )
    except ReplanContextError as exc:
        raise ReplanGateError(str(exc)) from exc


def _repair_prompt(*, invalid_response: str, error_message: str) -> str:
    return (
        "Your previous gate replan patch was rejected. "
        "Reply with one corrected JSON object of the form "
        '{"summary": "...", "ops": [...]} and nothing else. '
        "Do not edit queue files.\n\n"
        f"Validation error:\n{error_message}\n\n"
        f"Rejected reply:\n{invalid_response}\n"
    )


def _replan_budget(budget: BudgetConfig) -> RunBudget:
    """Use the implementation wall-clock and idle limits for the replan agent."""
    impl = budget.for_phase("implementation")
    return RunBudget(
        phase=_PHASE,
        deadline_seconds=impl.deadline_seconds,
        idle_seconds=impl.idle_seconds,
    )


def _no_changes(applied: AppliedReplan) -> bool:
    return not applied.edited_ids and not applied.added_ids and not applied.deferred_ids


def _applied_fact(
    pending: PendingGateReplan,
    applied: AppliedReplan,
    *,
    source_attempt: int,
) -> str:
    return (
        f"Gate {pending.gate_id} replan applied on phase {pending.target_phase} "
        f"(attempt {source_attempt}): edited {list(applied.edited_ids)}, "
        f"added {list(applied.added_ids)}, deferred {list(applied.deferred_ids)}. "
        f"{applied.summary}"
    )


def _fact_task_id(applied: AppliedReplan) -> int | None:
    for group in (applied.edited_ids, applied.added_ids, applied.deferred_ids):
        if group:
            return group[0]
    return None


def _result(
    pending: PendingGateReplan,
    outcome: GateReplanOutcomeName,
    *,
    attempts: int,
    applied: AppliedReplan | None = None,
) -> GateReplanResult:
    return GateReplanResult(
        ran=True,
        outcome=outcome,
        gate_id=pending.gate_id,
        finished_phase=pending.finished_phase,
        target_phase=pending.target_phase,
        attempts=attempts,
        added_ids=applied.added_ids if applied is not None else (),
        deferred_ids=applied.deferred_ids if applied is not None else (),
    )
