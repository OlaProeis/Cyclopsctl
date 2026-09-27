"""Main implement → update cycle orchestration (task 8)."""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from pathlib import Path

from cyclopsctl.config import ConfigError, CyclopsctlConfig
from cyclopsctl.alignment import format_alignment_mismatch_message, verify_handover_alignment
from cyclopsctl.history import (
    StartupResolution,
    build_history_from_run,
    drop_completed_task_id,
    format_history_mismatch_message,
    history_applies_to_tag,
    load_completed_task_ids,
    merge_completed_task_ids,
    reconcile_history_with_queue,
    resolve_startup,
    write_history,
)
from cyclopsctl.prompt import (
    build_fallback_implementation_prompt,
    compose_agent_prompt,
    snapshot_handover,
)
from cyclopsctl.interrupt import RunInterruptController, RunInterruptedError
from cyclopsctl.logging import CycleLogRecord, CycleLogger, DEFAULT_CYCLE_LOGGER
from cyclopsctl.routing import ModelRouter, RoutingDecision
from cyclopsctl.session import CycleSession
from cyclopsctl.tui import (
    TaskQueueSnapshot,
    activity_callback_for_logger,
    build_task_queue_snapshot,
    plan_callback_for_logger,
)
from cyclopsctl.tasks.cli import (
    DONE_STATUS,
    IN_PROGRESS_STATUS,
    TasksCliError,
    get_next_task,
    get_task_by_id,
    get_task_show_detail,
    list_pending_task_results,
    list_tasks,
    set_task_status,
)
from cyclopsctl.tasks.store import TaskStoreError
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult
from cyclopsctl.task_selection import (
    GetTaskByIdFn,
    ListPendingTasksFn,
    TaskQueueBlockedError,
    build_cycle_task_resolver,
    format_selection_mismatch_message,
    handover_selection_fallback_reason,
    task_status_is_runnable,
)
from cyclopsctl.memory import FactsSnapshot
from cyclopsctl.runner import (
    AgentRunError,
    RunFailureKind,
    SendRunResult,
    retry_delay_seconds,
    should_retry_transient_failure,
    should_retry_with_composer_after_opus_failure,
)
from cyclopsctl.sdk_bridge import active_managed_bridge, recover_managed_bridge
from cyclopsctl.state import RunStateStatus, RunStateTracker, recover_stale_running_state
from cyclopsctl.git_summary import (
    WorktreeFingerprint,
    capture_cycle_git_diff_summary,
    capture_git_head,
    capture_worktree_fingerprint,
    worktree_changed_since,
)
from cyclopsctl.transcript_export import write_transcript_sidecar
from cyclopsctl.verification import (
    VerificationFailedError,
    VerificationResult,
    build_verification_fix_prompt,
    run_verification_command,
    verification_log_path,
)
from cyclopsctl.verify import (
    HandoverVerificationError,
    capture_ai_context_snapshot,
    capture_pre_update_snapshot,
    guard_handover_files_after_implementation,
    read_post_update_snapshot,
    verify_ai_context_after_update,
    verify_handover_advanced,
)

logger = logging.getLogger(__name__)

GetNextTaskFn = Callable[..., NextTaskLookup]
SleepFn = Callable[[float], None]
TaskIsDoneFn = Callable[[int], "bool | None"]


@dataclass(frozen=True)
class SkippedTask:
    """Parent task skipped during resume because it was already verified."""

    task_id: int
    task_title: str


@dataclass(frozen=True)
class CycleOutcome:
    """Summary of one verified cyclopsctl cycle."""

    cycle_number: int
    task_id: int
    task_title: str
    model_id: str
    agent_id: str
    impl_run_id: str
    update_run_id: str
    verification_result: str
    duration_seconds: float
    git_diff_summary: str | None = None


@dataclass
class RunLoopResult:
    """Result after completing the configured number of verified cycles."""

    completed_cycles: int
    outcomes: list[CycleOutcome] = field(default_factory=list)
    skipped_tasks: list[SkippedTask] = field(default_factory=list)
    empty_queue: bool = False
    empty_queue_tag: str | None = None
    dry_run: bool = False


def _resolve_router(
    config: CyclopsctlConfig,
    *,
    router: ModelRouter | None,
    api_key: str | None,
) -> ModelRouter:
    if router is not None:
        return router
    return ModelRouter.from_paths(
        complexity_report_path=config.complexity_report,
        default_model=config.default_model,
        routing_config=config.routing,
        api_key=api_key,
    )


def _warn_complexity_report(
    config: CyclopsctlConfig,
    router: ModelRouter,
    log: CycleLogger,
) -> None:
    """Warn once when tasks exist but the complexity report cannot be used."""
    problem = getattr(router, "report_problem", None)
    if problem not in {"missing", "invalid"}:
        return
    try:
        _tag, tasks = list_tasks(config.project_root, tag=config.tag)
    except TasksCliError:
        return
    if not tasks:
        return
    if problem == "missing":
        message = "Complexity report is missing; unscored tasks route to Composer"
    else:
        message = "Complexity report is invalid; unscored tasks route to Composer"
    log.log_warning(
        message,
        complexity_report=str(config.complexity_report),
        problem=problem,
    )
    state = getattr(log, "state", None)
    if state is not None:
        state.complexity_warning = message


def _implementation_prompt(
    config: CyclopsctlConfig,
    *,
    cycle_index: int,
    use_first_prompt_for_cycle_one: bool,
    selected_task: NextTaskLookup,
    handover_fallback_reason: str | None,
) -> str:
    if cycle_index == 0 and use_first_prompt_for_cycle_one:
        return config.first_prompt_text()
    if handover_fallback_reason is not None:
        assert selected_task.task is not None
        task = selected_task.task
        return build_fallback_implementation_prompt(
            task.numeric_id,
            title=task.title,
            description=task.description,
        )
    return config.current_handover_text()


def _is_bootstrap_cycle_one(
    cycle_index: int,
    *,
    use_first_prompt_for_cycle_one: bool,
) -> bool:
    return cycle_index == 0 and use_first_prompt_for_cycle_one


def _agent_prompt(
    config: CyclopsctlConfig,
    body: str,
    *,
    attach_ai_context: bool = True,
    task: NextTaskResult | None = None,
) -> str:
    from cyclopsctl.memory import facts_section_for_task

    facts_section = ""
    if attach_ai_context:
        facts_section = facts_section_for_task(
            config.project_root,
            tag=config.tag,
            task=task,
            show_task_fn=get_task_show_detail,
        )
    composed, _attachment = compose_agent_prompt(
        body,
        config.ai_context,
        require_ai_context=config.require_ai_context,
        max_chars=config.ai_context_max_chars,
        attach_ai_context=attach_ai_context,
        facts_section=facts_section,
    )
    return composed


def _default_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _capture_queue_snapshot(
    config: CyclopsctlConfig,
    *,
    list_pending_fn: ListPendingTasksFn,
    current_task_id: int,
    session_completed_ids: list[int],
) -> TaskQueueSnapshot:
    """Load pending tasks from the backend and build a queue strip snapshot."""
    try:
        pending_tasks = list_pending_fn(config.project_root, tag=config.tag)
    except Exception:
        pending_tasks = []
    return build_task_queue_snapshot(
        pending_tasks,
        current_task_id=current_task_id,
        completed_ids=session_completed_ids,
    )


def _raise_if_interrupted(
    interrupt: RunInterruptController | None,
    *,
    cycle_number: int,
    phase: str,
    agent_id: str | None = None,
    run_id: str | None = None,
) -> None:
    if interrupt is None:
        return
    interrupt.raise_if_requested(
        cycle_number=cycle_number,
        phase=phase,
        agent_id=agent_id,
        run_id=run_id,
    )


_IMPLEMENTATION_OPUS_FALLBACK_ATTEMPTS = 2


def _persist_phase_failure(
    state_tracker: RunStateTracker | None,
    *,
    config: CyclopsctlConfig,
    cycle_number: int,
    task: NextTaskResult,
    exc: AgentRunError,
    phase: str,
) -> None:
    """Record agent/run ids and a ``failed`` status when a phase errors."""
    if state_tracker is None:
        return
    state_tracker.persist(
        cycle_number=cycle_number,
        total_cycles=config.cycles,
        phase=phase,
        last_event=f"{phase} failed",
        task_id=task.numeric_id,
        task_title=task.title,
        agent_id=exc.agent_id,
        run_id=exc.run_id,
        status=RunStateStatus.FAILED,
    )


def _run_implementation_phase(
    config: CyclopsctlConfig,
    *,
    cycle_index: int,
    cycle_number: int,
    use_first_prompt_for_cycle_one: bool,
    lookup: NextTaskLookup,
    handover_fallback_reason: str | None,
    routing: RoutingDecision,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    resume_note: str | None = None,
) -> tuple[CycleSession, SendRunResult, RoutingDecision]:
    """
    Run the implementation prompt; retry once with Composer after Opus billing errors.
    """
    current_routing = routing
    task_id = lookup.task.numeric_id if lookup.task is not None else 0

    for attempt in range(1, _IMPLEMENTATION_OPUS_FALLBACK_ATTEMPTS + 1):
        session = make_session(model=current_routing.model)
        session.__enter__()
        impl_exc: AgentRunError | None = None
        impl: SendRunResult | None = None
        try:
            if interrupt is not None:
                interrupt.set_active_session(session)
            try:
                impl_body = _implementation_prompt(
                    config,
                    cycle_index=cycle_index,
                    use_first_prompt_for_cycle_one=use_first_prompt_for_cycle_one,
                    selected_task=lookup,
                    handover_fallback_reason=handover_fallback_reason,
                )
                if resume_note:
                    impl_body = f"{resume_note.rstrip()}\n\n{impl_body}"
                impl = session.start_implementation(
                    _agent_prompt(
                        config,
                        impl_body,
                        attach_ai_context=True,
                        task=lookup.task,
                    )
                )
                _raise_if_interrupted(
                    interrupt,
                    cycle_number=cycle_number,
                    phase="implementation",
                    agent_id=impl.agent_id,
                    run_id=impl.run_id,
                )
            except AgentRunError as exc:
                impl_exc = exc
            finally:
                if interrupt is not None:
                    interrupt.set_active_session(None)
        except BaseException:
            session.__exit__(*sys.exc_info())
            raise

        if impl_exc is not None:
            session.__exit__(type(impl_exc), impl_exc, impl_exc.__traceback__)
            if (
                attempt < _IMPLEMENTATION_OPUS_FALLBACK_ATTEMPTS
                and current_routing.used_premium
                and should_retry_with_composer_after_opus_failure(impl_exc)
            ):
                premium_label = (
                    "Fable"
                    if current_routing.used_fable
                    else "Opus"
                )
                log.log_warning(
                    f"{premium_label} agent run failed (billing or credits); "
                    "retrying implementation with Composer",
                    cycle_number=cycle_number,
                    attempt=attempt,
                    task_id=task_id,
                    failed_model_id=current_routing.model.id,
                    error=str(impl_exc),
                    result_detail=impl_exc.result_detail,
                    agent_id=impl_exc.agent_id,
                    run_id=impl_exc.run_id,
                )
                model_router.disable_premium_runtime()
                current_routing = model_router.route(task_id)
                _record_runtime_fact(
                    config,
                    task_id=task_id,
                    text=(
                        f"Task {task_id}: {premium_label} ({routing.model.id}) was unavailable "
                        f"(billing/credits); cyclopsctl fell back to {current_routing.model.id}. "
                        "Expect Composer-class output on high-complexity tasks until credits "
                        "are restored."
                    ),
                    extra_tags=("routing",),
                )
                continue
            raise impl_exc

        assert impl is not None
        return session, impl, current_routing

    raise RuntimeError("implementation retry loop exited without result or re-raise")


def _record_runtime_fact(
    config: CyclopsctlConfig,
    *,
    task_id: int | None,
    text: str,
    extra_tags: tuple[str, ...] = (),
) -> None:
    """Append an orchestrator-observed fact when ``[memory] auto_runtime_facts`` is on."""
    if not config.memory.auto_runtime_facts:
        return
    from cyclopsctl.memory import record_runtime_fact

    record_runtime_fact(
        config.project_root,
        text,
        source_task=task_id,
        extra_tags=extra_tags,
    )


def _annotate_work_in_progress(
    config: CyclopsctlConfig,
    *,
    exc: AgentRunError,
    start: WorktreeFingerprint | None,
    log: CycleLogger,
) -> None:
    """Record on ``exc`` whether the agent had already changed the working tree.

    Drives the retry decision: an empty-detail drop with work on disk gets no
    fresh-agent retry (the same-agent continue already ran inside the session).
    """
    if start is None or exc.work_in_progress is not None:
        return
    changed = worktree_changed_since(config.project_root, start)
    exc.work_in_progress = changed
    if changed:
        log.log_warning(
            "Agent run failed after changing the working tree; "
            "fresh-agent retry suppressed to avoid redoing the work",
            phase=exc.phase,
            agent_id=exc.agent_id,
            run_id=exc.run_id,
        )


def _record_agent_failure_fact(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    exc: AgentRunError,
) -> None:
    """Turn budget breaches and productive-run drops into facts for the next attempt."""
    if exc.interrupted:
        return
    phase = exc.phase or "implementation"
    if exc.budget_exceeded:
        _record_runtime_fact(
            config,
            task_id=task.numeric_id,
            text=(
                f"Task {task.numeric_id}: the {phase} run was cancelled by cyclopsctl "
                f"({exc.result_detail}). Keep tests targeted and inside the handover's "
                "Test & Resource Budget; if the task genuinely needs long builds or "
                "suites, split it or move the heavy checks to manual verification."
            ),
            extra_tags=("budget",),
        )
        return
    if exc.kind == RunFailureKind.RUN and not exc.result_detail:
        hint = exc.diagnostic_detail or "no SDK detail"
        _record_runtime_fact(
            config,
            task_id=task.numeric_id,
            text=(
                f"Task {task.numeric_id}: the {phase} agent run dropped mid-work "
                f"({hint}). Long test/build commands are the usual cause; prefer "
                "targeted tests and cap parallelism per the handover budget."
            ),
            extra_tags=("drop",),
        )


def _maybe_nudge_for_facts(
    config: CyclopsctlConfig,
    *,
    session: CycleSession,
    cycle_number: int,
    task: NextTaskResult,
    complexity_score: int | None,
    pre_facts: FactsSnapshot,
    log: CycleLogger,
) -> None:
    """Ask the same agent for facts when the update phase stored none.

    Only for tasks at or above ``memory.nudge_min_complexity``; trivial tasks
    rarely teach anything durable and the extra send is not worth it.
    """
    if not config.memory.nudge:
        return
    score = complexity_score if complexity_score is not None else task.complexity
    if score is None or score < config.memory.nudge_min_complexity:
        return
    from cyclopsctl.memory import facts_grew, render_fact_nudge_prompt

    if facts_grew(pre_facts):
        return
    log.log_warning(
        "Update phase stored no facts; sending same-agent fact nudge",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        complexity_score=score,
    )
    try:
        result = session.run_followup(
            render_fact_nudge_prompt(
                task_id=task.numeric_id,
                project_root=config.project_root,
            ),
            phase="memory-nudge",
        )
    except AgentRunError as exc:
        # A failed nudge must never fail a cycle that otherwise succeeded.
        log.log_warning(
            "Fact nudge failed; continuing without facts",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            error=str(exc),
        )
        return
    log.log_warning(
        "Fact nudge finished",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        run_id=result.run_id,
        facts_added=facts_grew(pre_facts),
    )


def _resolve_verification_command(config: CyclopsctlConfig) -> str | None:
    """``[verification] command`` or the handover's ``## Verification`` block."""
    if config.verification.command:
        return config.verification.command
    from cyclopsctl.bootstrap import _verification_command_from_existing_handover

    return _verification_command_from_existing_handover(config.current_handover)


def _run_orchestrator_verification(
    config: CyclopsctlConfig,
    *,
    session: CycleSession,
    task: NextTaskResult,
    cycle_number: int,
    impl: SendRunResult,
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    state_tracker: RunStateTracker | None,
) -> VerificationResult | None:
    """Run the project's full verification once, after implementation.

    Returns ``None`` when verification is not owned by the orchestrator or not
    due this cycle. On failure the same agent gets up to
    ``[verification] max_fix_attempts`` targeted fix follow-ups; a suite that
    is still red afterwards either stops the run (``on_failure = "stop"``) or
    is recorded as a runtime fact and the cycle continues.
    """
    verification = config.verification
    if not verification.due(cycle_number):
        return None
    command = _resolve_verification_command(config)
    if not command:
        log.log_warning(
            "Verification is owned by cyclopsctl but no command is configured; skipping "
            "(set [verification] command or a ## Verification block in the handover)",
            cycle_number=cycle_number,
        )
        return None

    def _persist(event: str) -> None:
        if state_tracker is None:
            return
        state_tracker.persist(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="verify",
            last_event=event,
            task_id=task.numeric_id,
            task_title=task.title,
            agent_id=impl.agent_id,
            run_id=impl.run_id,
        )

    def _stop_requested() -> bool:
        return interrupt is not None and interrupt.stop_requested

    def _run(attempt: int) -> VerificationResult:
        log_path = verification_log_path(config.project_root, cycle_number, attempt=attempt)
        _persist("verification running" if attempt == 0 else f"verification re-run {attempt}")
        log.log_warning(
            "Running project verification (cyclopsctl-owned)",
            cycle_number=cycle_number,
            command=command,
            attempt=attempt,
            timeout_minutes=verification.timeout_minutes,
            log_path=str(log_path),
        )
        result = run_verification_command(
            command,
            project_root=config.project_root,
            log_path=log_path,
            timeout_seconds=verification.timeout_seconds,
            max_memory_bytes=config.resources.max_memory_bytes,
            max_process_memory_bytes=config.resources.max_process_memory_bytes,
            stop_requested=_stop_requested,
        )
        _raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="verify",
            agent_id=impl.agent_id,
            run_id=impl.run_id,
        )
        log.log_warning(
            "Verification passed" if result.passed else "Verification failed",
            cycle_number=cycle_number,
            attempt=attempt,
            detail=result.describe(),
            log_path=str(result.log_path) if result.log_path else None,
        )
        return result

    result = _run(0)
    if result.passed:
        _persist("verification passed")
        return result

    max_fix = verification.max_fix_attempts
    for attempt in range(1, max_fix + 1):
        _persist(f"verification fix attempt {attempt}/{max_fix}")
        prompt = build_verification_fix_prompt(
            result,
            task_id=task.numeric_id,
            attempt=attempt,
            max_attempts=max_fix,
        )
        if interrupt is not None:
            interrupt.set_active_session(session)
        try:
            fix = session.run_followup(
                _agent_prompt(config, prompt, attach_ai_context=False),
                phase="verify-fix",
            )
        finally:
            if interrupt is not None:
                interrupt.set_active_session(None)
        log.log_run_complete(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="verify-fix",
            agent_id=fix.agent_id,
            run_id=fix.run_id,
            status=fix.status,
        )
        result = _run(attempt)
        if result.passed:
            _persist("verification passed after fix")
            _record_runtime_fact(
                config,
                task_id=task.numeric_id,
                text=(
                    f"Task {task.numeric_id}: cyclopsctl's verification run failed once and "
                    f"passed after {attempt} fix attempt(s). Run the targeted tests for the "
                    "files you touch before finishing so the fix round is not needed."
                ),
                extra_tags=("verification",),
            )
            return result

    _persist("verification still failing")
    _record_runtime_fact(
        config,
        task_id=task.numeric_id,
        text=(
            f"Task {task.numeric_id}: cyclopsctl's verification ({result.describe()}) was "
            f"still failing after {max_fix} fix attempt(s); log: {result.log_path}. "
            "The next task should start by checking whether these failures persist."
        ),
        extra_tags=("verification", "failing"),
    )
    if verification.stop_on_failure:
        raise VerificationFailedError(
            f"Verification failed for task {task.numeric_id} in cycle {cycle_number}: "
            f"{result.describe()}. Log: {result.log_path}. "
            "([verification] on_failure = \"stop\")",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            log_path=result.log_path,
        )
    log.log_warning(
        "Verification still failing; continuing the cycle ([verification] on_failure = "
        "\"continue\"). The failure is recorded as a runtime fact.",
        cycle_number=cycle_number,
        detail=result.describe(),
        log_path=str(result.log_path) if result.log_path else None,
    )
    return result


def _run_single_cycle(
    config: CyclopsctlConfig,
    *,
    cycle_index: int,
    cycle_number: int,
    use_first_prompt_for_cycle_one: bool,
    lookup: NextTaskLookup,
    raw_get_next_task: GetNextTaskFn,
    get_task_by_id_fn: GetTaskByIdFn,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    state_tracker: RunStateTracker | None,
    queue_snapshot: TaskQueueSnapshot,
    exclude_task_ids: set[int] | None = None,
    list_pending_fn: ListPendingTasksFn | None = None,
    resume_note: str | None = None,
) -> CycleOutcome:
    """Execute one implement → update → verify cycle."""
    started_at = datetime.now(timezone.utc)

    if not lookup.found or lookup.task is None:
        raise RuntimeError("empty queue should be handled before _run_single_cycle")
    # A stop requested during a previous attempt's backoff must not start a
    # new agent.
    _raise_if_interrupted(interrupt, cycle_number=cycle_number, phase="start")

    selected_task = lookup.task
    assert selected_task is not None
    routing: RoutingDecision = model_router.route(selected_task.numeric_id)

    bootstrap_cycle_one = _is_bootstrap_cycle_one(
        cycle_index,
        use_first_prompt_for_cycle_one=use_first_prompt_for_cycle_one,
    )
    handover_fallback_reason: str | None = None
    if config.task_source == "handover":
        handover_fallback_reason = handover_selection_fallback_reason(
            config,
            tag=config.tag,
            allow_missing_handover=bootstrap_cycle_one,
            get_task_by_id_fn=get_task_by_id_fn,
        )
        if handover_fallback_reason is not None:
            log.log_warning(
                "Handover unusable for task selection; using backend next",
                cycle_number=cycle_number,
                reason=handover_fallback_reason,
                selected_task_id=selected_task.numeric_id,
                handover_path=config.current_handover,
            )

    resume_exclude = exclude_task_ids or set()
    if resume_exclude:
        backend_next_lookup = raw_get_next_task(
            config.project_root,
            tag=config.tag,
            exclude_task_ids=resume_exclude,
        )
    else:
        backend_next_lookup = raw_get_next_task(
            config.project_root,
            tag=config.tag,
        )
    backend_next_id = None
    if backend_next_lookup.found and backend_next_lookup.task is not None:
        backend_next_id = backend_next_lookup.task.numeric_id

    if (
        backend_next_id is not None
        and selected_task.numeric_id != backend_next_id
        and config.task_source in ("handover", "sequential")
    ):
        log.log_warning(
            format_selection_mismatch_message(
                selected_task_id=selected_task.numeric_id,
                backend_next_id=backend_next_id,
                task_source=config.task_source,
                project_root=config.project_root,
            ),
            cycle_number=cycle_number,
            selected_task_id=selected_task.numeric_id,
            backend_next_id=backend_next_id,
            task_source=config.task_source,
            project_root=config.project_root,
        )

    alignment_expected_id = selected_task.numeric_id
    if config.task_source == "sequential":
        alignment_expected_source = "lowest pending"
    else:
        alignment_expected_source = "selected handover"

    handover_relaxed = bootstrap_cycle_one or handover_fallback_reason is not None
    alignment = verify_handover_alignment(
        config.current_handover,
        alignment_expected_id,
        project_root=config.project_root,
        strict=config.strict_handover,
        skip_when_handover_missing=handover_relaxed,
        expected_source=alignment_expected_source,
        force_skip_reason=(
            f"handover unusable; deferred to backend next ({handover_fallback_reason})"
            if handover_fallback_reason
            else None
        ),
    )
    if alignment.skipped_reason:
        log.log_warning(
            "Skipping handover alignment check",
            cycle_number=cycle_number,
            reason=alignment.skipped_reason,
            handover_path=alignment.handover_path,
            next_task_id=alignment.next_task_id,
        )
    elif alignment.checked and alignment.aligned is False:
        log.log_warning(
            format_alignment_mismatch_message(alignment)
            + " (use --strict-handover to fail fast)",
            cycle_number=cycle_number,
            handover_task_id=alignment.handover_task_id,
            next_task_id=alignment.next_task_id,
            handover_path=alignment.handover_path,
            project_root=alignment.project_root,
        )

    handover_at_start = capture_pre_update_snapshot(
        config.current_handover,
        allow_missing=handover_relaxed,
    )
    update_handover_at_start = capture_pre_update_snapshot(
        config.update_handover,
        allow_missing=False,
    )
    log.log_cycle_start(
        cycle_number=cycle_number,
        total_cycles=config.cycles,
        next_task_id=selected_task.numeric_id,
        next_task_title=selected_task.title,
        model_id=routing.model.id,
        handover_task_id=handover_at_start.snapshot.task_id,
        timestamp=started_at,
        queue_snapshot=queue_snapshot,
    )
    git_start_head: str | None = None
    if config.git_summary:
        git_start_head = capture_git_head(config.project_root)
    worktree_at_start = (
        capture_worktree_fingerprint(config.project_root) if not config.dry_run else None
    )

    if config.dry_run:
        aligned = None if alignment.skipped_reason else alignment.aligned
        log.log_dry_run_plan(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            next_task_id=selected_task.numeric_id,
            next_task_title=selected_task.title,
            model_id=routing.model.id,
            handover_task_id=handover_at_start.snapshot.task_id,
            aligned=aligned,
            timestamp=started_at,
        )
        completed_at = datetime.now(timezone.utc)
        duration_seconds = max(0.0, (completed_at - started_at).total_seconds())
        git_diff_summary = None
        if config.git_summary:
            git_diff_summary = capture_cycle_git_diff_summary(
                config.project_root,
                git_start_head,
            )
        record = CycleLogRecord(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            next_task_id=selected_task.numeric_id,
            next_task_title=selected_task.title,
            model_id=routing.model.id,
            agent_id="",
            impl_run_id="",
            impl_status="dry-run",
            update_run_id="",
            update_status="dry-run",
            handover_before_task_id=handover_at_start.snapshot.task_id,
            handover_after_task_id=handover_at_start.snapshot.task_id,
            handover_before_hash=handover_at_start.snapshot.content_hash,
            handover_after_hash=handover_at_start.snapshot.content_hash,
            verification_result="dry-run",
            started_at=started_at,
            completed_at=completed_at,
            git_diff_summary=git_diff_summary,
        )
        log.log_cycle(record)
        return CycleOutcome(
            cycle_number=cycle_number,
            task_id=selected_task.numeric_id,
            task_title=selected_task.title,
            model_id=routing.model.id,
            agent_id="",
            impl_run_id="",
            update_run_id="",
            verification_result="dry-run",
            duration_seconds=duration_seconds,
            git_diff_summary=git_diff_summary,
        )

    if state_tracker is not None:
        state_tracker.persist(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="implementation",
            last_event="cycle started",
            task_id=selected_task.numeric_id,
            task_title=selected_task.title,
        )
    _mark_task_in_progress(
        config,
        task=selected_task,
        log=log,
        cycle_number=cycle_number,
    )

    try:
        session, impl, routing = _run_implementation_phase(
            config,
            cycle_index=cycle_index,
            cycle_number=cycle_number,
            use_first_prompt_for_cycle_one=use_first_prompt_for_cycle_one,
            lookup=lookup,
            handover_fallback_reason=handover_fallback_reason,
            routing=routing,
            model_router=model_router,
            make_session=make_session,
            log=log,
            interrupt=interrupt,
            resume_note=resume_note,
        )
    except AgentRunError as exc:
        _annotate_work_in_progress(config, exc=exc, start=worktree_at_start, log=log)
        _persist_phase_failure(
            state_tracker,
            config=config,
            cycle_number=cycle_number,
            task=selected_task,
            exc=exc,
            phase="implementation",
        )
        _record_agent_failure_fact(config, task=selected_task, exc=exc)
        raise
    try:
        guard_result = guard_handover_files_after_implementation(
            current_handover_path=config.current_handover,
            update_handover_path=config.update_handover,
            current_handover_at_start=handover_at_start,
            update_handover_at_start=update_handover_at_start,
            strict=config.strict_handover,
        )
        if guard_result.current_handover_modified or guard_result.update_handover_modified:
            log.log_warning(
                "Restored handover file(s) modified during implementation",
                cycle_number=cycle_number,
                current_handover_modified=guard_result.current_handover_modified,
                update_handover_modified=guard_result.update_handover_modified,
                current_handover_restored=guard_result.current_handover_restored,
                update_handover_restored=guard_result.update_handover_restored,
                current_handover_path=config.current_handover,
                update_handover_path=config.update_handover,
            )
            _record_runtime_fact(
                config,
                task_id=selected_task.numeric_id,
                text=(
                    f"Task {selected_task.numeric_id}: the implementation agent edited "
                    "handover file(s); cyclopsctl restored them. Implementation agents "
                    "must never touch current-handover-prompt.md or update-handover-prompt.md."
                ),
                extra_tags=("handover",),
            )

        log.log_run_complete(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="implementation",
            agent_id=impl.agent_id,
            run_id=impl.run_id,
            status=impl.status,
        )
        if state_tracker is not None:
            state_tracker.persist(
                cycle_number=cycle_number,
                total_cycles=config.cycles,
                phase="snapshot",
                last_event="implementation finished",
                task_id=selected_task.numeric_id,
                task_title=selected_task.title,
                agent_id=impl.agent_id,
                run_id=impl.run_id,
            )

        _run_orchestrator_verification(
            config,
            session=session,
            task=selected_task,
            cycle_number=cycle_number,
            impl=impl,
            log=log,
            interrupt=interrupt,
            state_tracker=state_tracker,
        )

        pre_handover = capture_pre_update_snapshot(
            config.current_handover,
            allow_missing=handover_relaxed,
        )
        pre_ai_context = capture_ai_context_snapshot(
            config.ai_context,
            allow_missing=not config.require_ai_context,
        )
        from cyclopsctl.memory import capture_facts_snapshot, facts_path

        pre_facts = capture_facts_snapshot(facts_path(config.project_root))
        log.log_handover_snapshot(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            label="before",
            path=pre_handover.snapshot.path,
            task_id=pre_handover.snapshot.task_id,
            content_hash=pre_handover.snapshot.content_hash,
            missing=pre_handover.snapshot.missing,
            captured_at=pre_handover.captured_at,
        )

        _raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="snapshot",
            agent_id=impl.agent_id,
            run_id=impl.run_id,
        )

        if interrupt is not None:
            interrupt.set_active_session(session)
        try:
            update_body = config.update_handover_text()
            log.log_warning(
                "Sending update phase prompt",
                cycle_number=cycle_number,
                update_handover_path=config.update_handover,
                update_handover_hash_prefix=snapshot_handover(
                    config.update_handover,
                    allow_missing=False,
                ).content_hash[:12],
                update_prompt_chars=len(update_body),
            )
            update_degraded = False
            try:
                update = session.run_update(
                    _agent_prompt(config, update_body, attach_ai_context=False)
                )
            except AgentRunError as update_exc:
                if not _should_degrade_update_breach(update_exc):
                    raise
                # The implementation is finished and on disk; only the
                # bookkeeping agent overran. Cyclopsctl does the bookkeeping
                # itself instead of throwing the whole task away.
                update_degraded = True
                update = SendRunResult(
                    agent_id=update_exc.agent_id or impl.agent_id,
                    run_id=update_exc.run_id or "",
                    status="cancelled",
                    result=update_exc.result_detail or "",
                )
                log.log_warning(
                    "Update phase exceeded its budget; cyclopsctl is finishing the "
                    "bookkeeping itself (set-status done, next handover). Docs and "
                    "facts for this task were not written by the agent.",
                    cycle_number=cycle_number,
                    task_id=selected_task.numeric_id,
                    result_detail=update_exc.result_detail,
                    agent_id=update_exc.agent_id,
                    run_id=update_exc.run_id,
                )
                _record_runtime_fact(
                    config,
                    task_id=selected_task.numeric_id,
                    text=(
                        f"Task {selected_task.numeric_id}: the update phase was cancelled "
                        f"({update_exc.result_detail}); cyclopsctl marked the task done and "
                        "wrote the next handover. The update phase is bookkeeping only: "
                        "never run tests or builds there."
                    ),
                    extra_tags=("budget", "update"),
                )
            _raise_if_interrupted(
                interrupt,
                cycle_number=cycle_number,
                phase="update",
                agent_id=update.agent_id,
                run_id=update.run_id,
            )
            if not update_degraded:
                _maybe_nudge_for_facts(
                    config,
                    session=session,
                    cycle_number=cycle_number,
                    task=selected_task,
                    complexity_score=routing.complexity_score,
                    pre_facts=pre_facts,
                    log=log,
                )
        finally:
            if interrupt is not None:
                interrupt.set_active_session(None)

        log.log_run_complete(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="update",
            agent_id=update.agent_id,
            run_id=update.run_id,
            status=update.status,
        )
        if state_tracker is not None:
            state_tracker.persist(
                cycle_number=cycle_number,
                total_cycles=config.cycles,
                phase="verify",
                last_event="update finished",
                task_id=selected_task.numeric_id,
                task_title=selected_task.title,
                agent_id=update.agent_id,
                run_id=update.run_id,
            )

        _reconcile_task_status_after_update(
            config,
            task=selected_task,
            get_task_by_id_fn=get_task_by_id_fn,
            log=log,
            cycle_number=cycle_number,
        )

        from cyclopsctl.bootstrap import write_next_handover
        from cyclopsctl.prompt import HandoverTestBudget

        # The task that just finished is never a valid "next" task, even when
        # its status write failed or handover-only mode has no task store.
        write_exclude = set(resume_exclude)
        write_exclude.add(selected_task.numeric_id)
        _handover_text, written_task_id = write_next_handover(
            project_root=config.project_root,
            current_handover=config.current_handover,
            complexity_report=config.complexity_report,
            tag=config.tag,
            get_next_task_fn=raw_get_next_task,
            show_task_fn=get_task_show_detail,
            exclude_task_ids=write_exclude or None,
            test_budget=HandoverTestBudget.from_configs(
                config.budget, config.resources, config.verification
            ),
        )
        log.log_warning(
            "Wrote next handover from tasks next",
            cycle_number=cycle_number,
            next_task_id=written_task_id,
            handover_path=config.current_handover,
        )
        if written_task_id is None and list_pending_fn is not None:
            # ``# Task ID: 0`` means "phase complete". Refuse it while runnable
            # work remains behind the excluded frontier.
            _raise_if_queue_blocked(
                config,
                lookup=NextTaskLookup.empty(tag=config.tag),
                resume_exclude=write_exclude,
                raw_list_pending=list_pending_fn,
            )

        after = read_post_update_snapshot(config.current_handover)
        log.log_handover_snapshot(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            label="after",
            path=after.path,
            task_id=after.task_id,
            content_hash=after.content_hash,
            missing=after.missing,
        )

        verify_handover_advanced(
            pre_handover,
            after,
            project_root=config.project_root,
            tag=config.tag,
            get_next_task_fn=raw_get_next_task,
        )
        ai_context_result = verify_ai_context_after_update(
            pre_ai_context,
            require_ai_context=config.require_ai_context,
        )
        for warning in ai_context_result.warnings:
            log.log_warning(
                warning,
                cycle_number=cycle_number,
                ai_context_path=config.ai_context,
            )
        from cyclopsctl.memory import verify_facts_after_update

        verify_facts_after_update(pre_facts)
        log.log_verification_result(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            result="passed",
            before_task_id=pre_handover.snapshot.task_id,
            after_task_id=after.task_id,
            before_hash=pre_handover.snapshot.content_hash,
            after_hash=after.content_hash,
        )
        if state_tracker is not None:
            state_tracker.persist(
                cycle_number=cycle_number,
                total_cycles=config.cycles,
                phase="complete",
                last_event="verification passed",
                task_id=selected_task.numeric_id,
                task_title=selected_task.title,
                agent_id=update.agent_id,
                run_id=update.run_id,
            )
    except AgentRunError as exc:
        _annotate_work_in_progress(config, exc=exc, start=worktree_at_start, log=log)
        _persist_phase_failure(
            state_tracker,
            config=config,
            cycle_number=cycle_number,
            task=selected_task,
            exc=exc,
            phase="update",
        )
        _record_agent_failure_fact(config, task=selected_task, exc=exc)
        raise
    finally:
        session.__exit__(None, None, None)

    completed_at = datetime.now(timezone.utc)
    git_diff_summary = None
    if config.git_summary:
        git_diff_summary = capture_cycle_git_diff_summary(
            config.project_root,
            git_start_head,
        )
    record = CycleLogRecord(
        cycle_number=cycle_number,
        total_cycles=config.cycles,
        next_task_id=selected_task.numeric_id,
        next_task_title=selected_task.title,
        model_id=routing.model.id,
        agent_id=impl.agent_id,
        impl_run_id=impl.run_id,
        impl_status=impl.status,
        update_run_id=update.run_id,
        update_status=update.status,
        handover_before_task_id=pre_handover.snapshot.task_id,
        handover_after_task_id=after.task_id,
        handover_before_hash=pre_handover.snapshot.content_hash,
        handover_after_hash=after.content_hash,
        verification_result="passed",
        started_at=started_at,
        completed_at=completed_at,
        git_diff_summary=git_diff_summary,
    )
    log.log_cycle(record)
    if config.export_transcript_dir is not None:
        write_transcript_sidecar(
            config.export_transcript_dir,
            cycle_number=cycle_number,
            task_id=selected_task.numeric_id,
            agent_id=impl.agent_id,
            run_id=impl.run_id,
            model=routing.model.id,
            status="passed",
        )

    duration_seconds = max(0.0, (completed_at - started_at).total_seconds())

    return CycleOutcome(
        cycle_number=cycle_number,
        task_id=selected_task.numeric_id,
        task_title=selected_task.title,
        model_id=routing.model.id,
        agent_id=impl.agent_id,
        impl_run_id=impl.run_id,
        update_run_id=update.run_id,
        verification_result="passed",
        duration_seconds=duration_seconds,
        git_diff_summary=git_diff_summary,
    )


_BRIDGE_CONNECT_FAILURE_HINTS = (
    "connecterror",
    "connection refused",
    "actively refused",
    "10061",
    # The bridge process died mid-request (socket reset by the peer).
    "readerror",
    "forcibly closed",
    "10054",
    "remoteprotocolerror",
    "connection reset",
)

# Local bridge deaths in one cycle before cyclopsctl stops instead of starting
# yet another agent. The bridge is a local node process: two deaths in a row
# are host pressure (RAM exhausted by builds/tests), not a network blip, and a
# third fresh agent would start a third build on the same box.
MAX_BRIDGE_DEATHS_PER_CYCLE = 2

# Retry after a bridge death waits until this much of physical RAM is free
# again (the orphaned build tree has been killed and its pages reclaimed).
MEMORY_HEADROOM_MIN_FRACTION = 0.25
MEMORY_HEADROOM_MAX_WAIT_SECONDS = 300.0
MEMORY_HEADROOM_POLL_SECONDS = 5.0


def _is_bridge_connect_failure(exc: AgentRunError) -> bool:
    """Whether the failure is the local bridge refusing/dropping connections."""
    message = str(exc).lower()
    if "bridge request failed" not in message:
        return False
    return any(hint in message for hint in _BRIDGE_CONNECT_FAILURE_HINTS)


def _wait_for_memory_headroom(
    *,
    log: CycleLogger,
    cycle_number: int,
    sleep_fn: SleepFn,
    min_fraction: float = MEMORY_HEADROOM_MIN_FRACTION,
    max_wait_seconds: float = MEMORY_HEADROOM_MAX_WAIT_SECONDS,
    poll_seconds: float = MEMORY_HEADROOM_POLL_SECONDS,
) -> bool:
    """Block until free RAM is above ``min_fraction`` or the wait times out.

    Returns ``True`` when headroom was reached (or cannot be measured, in which
    case pressure is never assumed) and ``False`` on timeout.
    """
    from cyclopsctl.host import memory_status

    waited = 0.0
    while True:
        status = memory_status()
        if status is None:
            return True
        if status.available_fraction >= min_fraction:
            if waited > 0:
                log.log_warning(
                    "Memory headroom recovered; resuming retry",
                    cycle_number=cycle_number,
                    available_gb=round(status.available_gb, 1),
                    waited_seconds=int(waited),
                )
            return True
        if waited >= max_wait_seconds:
            log.log_warning(
                "Memory headroom did not recover within the wait budget",
                cycle_number=cycle_number,
                available_gb=round(status.available_gb, 1),
                total_gb=round(status.total_gb, 1),
                waited_seconds=int(waited),
            )
            return False
        if waited == 0:
            log.log_warning(
                "Host is low on memory after the agent run dropped; waiting for "
                "headroom before retrying",
                cycle_number=cycle_number,
                available_gb=round(status.available_gb, 1),
                total_gb=round(status.total_gb, 1),
                min_free_fraction=min_fraction,
            )
        sleep_fn(poll_seconds)
        waited += poll_seconds


def _host_pressure_error(exc: AgentRunError, *, deaths: int) -> AgentRunError:
    """Replace a repeated bridge-death error with an actionable stop message."""
    message = (
        f"{exc} — the local cursor-sdk-bridge died {deaths} times in this cycle. "
        "That is host resource pressure (build/test processes exhausting RAM), "
        "not a network blip, so cyclopsctl stopped instead of starting another "
        "agent on the same box. Lower [resources] max_build_jobs / max_memory_gb, "
        "let cyclopsctl own the full test run ([verification] run_by = "
        "\"orchestrator\"), then relaunch; the task is still pending."
    )
    wrapped = AgentRunError(
        message,
        kind=exc.kind,
        exit_code=exc.exit_code,
        agent_id=exc.agent_id,
        run_id=exc.run_id,
        result_detail=exc.result_detail,
        diagnostic_detail=exc.diagnostic_detail,
        phase=exc.phase,
        cause=exc.cause,
        same_agent_continued=exc.same_agent_continued,
        budget_exceeded=exc.budget_exceeded,
        interrupted=exc.interrupted,
        work_in_progress=exc.work_in_progress,
    )
    wrapped.__cause__ = exc
    return wrapped


def _recover_bridge_before_retry(
    config: CyclopsctlConfig,
    *,
    exc: AgentRunError,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Relaunch the managed bridge before a retry when it died mid-run.

    The bridge is a plain node.exe process; an orchestrated agent that kills
    node processes (port cleanup, test teardown) takes the bridge down, and
    retrying against the dead endpoint can never succeed. Relaunching makes
    the retry meaningful. No-op when there is no managed bridge (non-Windows
    or externally supplied endpoint) or when it is still healthy.
    """
    bridge = active_managed_bridge()
    if bridge is None:
        return
    bridge_alive = bridge.is_alive()
    if bridge_alive and not _is_bridge_connect_failure(exc):
        return
    log.log_warning(
        "cursor-sdk-bridge is down; relaunching before retry",
        cycle_number=cycle_number,
        bridge_alive=bridge_alive,
        error=str(exc),
    )
    try:
        recover_managed_bridge(config.project_root)
    except Exception as bridge_exc:
        log.log_warning(
            "Bridge relaunch failed; retrying cycle anyway",
            cycle_number=cycle_number,
            error=str(bridge_exc),
        )


def _run_cycle_with_retry(
    config: CyclopsctlConfig,
    *,
    cycle_index: int,
    cycle_number: int,
    use_first_prompt_for_cycle_one: bool,
    lookup: NextTaskLookup,
    raw_get_next_task: GetNextTaskFn,
    get_task_by_id_fn: GetTaskByIdFn,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    state_tracker: RunStateTracker | None,
    sleep_fn: SleepFn,
    queue_snapshot: TaskQueueSnapshot,
    exclude_task_ids: set[int] | None = None,
    list_pending_fn: ListPendingTasksFn | None = None,
) -> CycleOutcome:
    max_attempts = config.retry_max_attempts if config.retry_transient_enabled else 1
    bridge_deaths = 0
    resume_note: str | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return _run_single_cycle(
                config,
                cycle_index=cycle_index,
                cycle_number=cycle_number,
                use_first_prompt_for_cycle_one=use_first_prompt_for_cycle_one,
                lookup=lookup,
                raw_get_next_task=raw_get_next_task,
                get_task_by_id_fn=get_task_by_id_fn,
                model_router=model_router,
                make_session=make_session,
                log=log,
                interrupt=interrupt,
                state_tracker=state_tracker,
                queue_snapshot=queue_snapshot,
                exclude_task_ids=exclude_task_ids,
                list_pending_fn=list_pending_fn,
                resume_note=resume_note,
            )
        except AgentRunError as exc:
            if exc.interrupted or (interrupt is not None and interrupt.stop_requested):
                # The operator asked to stop; the agent error is a consequence
                # of cancel/close, not a transient blip. Never retry.
                raise RunInterruptedError(
                    cycle_number=cycle_number,
                    phase=exc.phase or "implementation",
                    agent_id=exc.agent_id,
                    run_id=exc.run_id,
                ) from exc
            if not should_retry_transient_failure(
                exc,
                retry_on_transient=config.retry_transient_enabled,
                failed_attempt=attempt,
                max_attempts=max_attempts,
            ):
                raise
            bridge_died = _is_bridge_connect_failure(exc)
            if bridge_died:
                bridge_deaths += 1
                _record_bridge_death_fact(
                    config,
                    lookup=lookup,
                    exc=exc,
                    cycle_number=cycle_number,
                    deaths=bridge_deaths,
                )
                if bridge_deaths >= MAX_BRIDGE_DEATHS_PER_CYCLE:
                    log.log_error(
                        "cursor-sdk-bridge died repeatedly in one cycle; stopping "
                        "instead of retrying (host under resource pressure)",
                        cycle_number=cycle_number,
                        bridge_deaths=bridge_deaths,
                        attempt=attempt,
                        error=str(exc),
                    )
                    raise _host_pressure_error(exc, deaths=bridge_deaths) from exc
            # Relaunch the bridge first: ``ManagedBridge.close`` also sweeps
            # the orphaned agent/build tree, which is what frees the memory
            # the headroom wait below is looking for.
            _recover_bridge_before_retry(
                config,
                exc=exc,
                log=log,
                cycle_number=cycle_number,
            )
            if bridge_died:
                _wait_for_memory_headroom(
                    log=log,
                    cycle_number=cycle_number,
                    sleep_fn=sleep_fn,
                )
            if exc.work_in_progress:
                resume_note = _resume_after_drop_note(exc, attempt=attempt)
            delay = retry_delay_seconds(
                config.retry_backoff_seconds,
                failed_attempt=attempt,
            )
            log.log_warning(
                "Transient agent failure; retrying cycle",
                cycle_number=cycle_number,
                attempt=attempt,
                max_attempts=max_attempts,
                retry_delay_seconds=delay,
                error=str(exc),
                agent_id=exc.agent_id,
                run_id=exc.run_id,
                work_in_progress=exc.work_in_progress,
            )
            sleep_fn(delay)
    raise RuntimeError("retry loop exited without result or re-raise")


def _resume_after_drop_note(exc: AgentRunError, *, attempt: int) -> str:
    """Preamble for a fresh-agent retry when the previous attempt left edits on disk."""
    return (
        "# Resume note from cyclopsctl\n"
        f"A previous agent (attempt {attempt}) started this same task and its run "
        f"was dropped ({exc.phase or 'implementation'} phase: {exc}). Its edits are "
        "already in the working tree. Before writing code: run `git status` / "
        "`git diff --stat`, read the changed files, and continue from that state "
        "instead of redoing the work. Do not revert those changes unless they are "
        "clearly broken. Do NOT run the full test suite; run only the tests for "
        "the files you touch."
    )


def _record_bridge_death_fact(
    config: CyclopsctlConfig,
    *,
    lookup: NextTaskLookup,
    exc: AgentRunError,
    cycle_number: int,
    deaths: int,
) -> None:
    """Persist a runtime fact so later agents/operators see the pressure pattern."""
    from cyclopsctl.host import format_host_summary

    task_id = lookup.task.numeric_id if lookup.task is not None else None
    text = (
        f"Task {task_id}: cursor-sdk-bridge died during cycle {cycle_number} "
        f"(death {deaths} this cycle, {exc.phase or 'implementation'} phase). "
        f"Host: {format_host_summary()}. Usually caused by builds/tests exhausting "
        "RAM; keep test runs targeted and let cyclopsctl run the full suite."
    )
    try:
        _record_runtime_fact(
            config,
            task_id=task_id,
            text=text,
            extra_tags=("bridge", "resources"),
        )
    except Exception:
        logger.debug("Failed to record bridge death fact", exc_info=True)


def _validate_first_prompt_when_required(
    config: CyclopsctlConfig,
    startup: StartupResolution,
) -> None:
    """Require first-prompt on disk only when cycle 1 will use it."""
    if not startup.use_first_prompt_for_cycle_one:
        return
    if config.first_prompt.is_file():
        return
    raise ConfigError(
        f"first-prompt not found: {config.first_prompt}. "
        "The first-prompt file is only required for greenfield bootstrap "
        "(--fresh or when current-handover-prompt.md is missing or has no "
        "# Task ID:). When the handover is ready, first-prompt is not used."
    )


def _log_startup_resolution(
    log: CycleLogger,
    resolution: StartupResolution,
    *,
    handover_path: Path,
) -> None:
    if resolution.use_first_prompt_for_cycle_one:
        log.log_warning(
            "Starting fresh bootstrap (first-prompt for cycle 1)",
            resumed=False,
            prior_bootstrap_complete=(
                resolution.history.bootstrap_complete
                if resolution.history is not None
                else False
            ),
        )
    elif resolution.resumed:
        log.log_warning(
            "Resuming cyclopsctl run from current handover (bootstrap complete)",
            resumed=True,
            history_path=str(resolution.history_path) if resolution.history_path else None,
            last_handover_task_id=(
                resolution.history.last_handover_task_id
                if resolution.history is not None
                else None
            ),
            last_run_at=(
                resolution.history.last_run_at
                if resolution.history is not None
                else None
            ),
        )
    else:
        log.log_warning(
            "Using current-handover-prompt.md for cycle 1",
            handover_path=str(handover_path),
        )

    validation = resolution.validation
    if validation is not None and validation.checked and validation.aligned is False:
        log.log_warning(
            format_history_mismatch_message(validation),
            handover_task_id=validation.handover_task_id,
            expected_handover_task_id=validation.expected_handover_task_id,
            handover_path=validation.handover_path,
            history_path=validation.history_path,
        )


def _should_degrade_update_breach(exc: AgentRunError) -> bool:
    """Whether an update-phase failure can be absorbed by orchestrator bookkeeping.

    Only a budget cancellation qualifies: the implementation already finished,
    and the update agent merely ran out of time (typically by re-running a
    test suite it was told not to run). Interrupts and real run failures still
    propagate.
    """
    return exc.budget_exceeded and not exc.interrupted


def _mark_task_in_progress(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Record in the task store that this cycle owns ``task``.

    A task left ``in-progress`` by a crash, reboot, or budget breach is what
    ``tasks next`` picks first on the next launch, so the interrupted work is
    continued instead of silently reordered. Best effort: handover-only
    projects have no store.
    """
    if (task.status or "").strip() == IN_PROGRESS_STATUS:
        return
    try:
        set_task_status(config.project_root, task.task_id, IN_PROGRESS_STATUS, tag=config.tag)
    except (TasksCliError, TaskStoreError) as exc:
        log.log_warning(
            "Could not mark task in-progress at cycle start",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            error=str(exc),
        )


def _reconcile_task_status_after_update(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    get_task_by_id_fn: GetTaskByIdFn,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Make sure the finished task is ``done`` in the task store.

    The update-phase agent is instructed to run ``tasks set-status done`` but
    occasionally forgets. Without this the next ``tasks next`` would re-select
    the same task and the cycle would fail on "handover unchanged". Under
    ``--strict-handover`` the omission is an error; otherwise cyclopsctl warns
    and sets the status itself.
    """
    from cyclopsctl.tasks.cli import DONE_STATUS, set_task_status
    from cyclopsctl.tasks.store import TaskStoreError

    try:
        lookup = get_task_by_id_fn(config.project_root, task.task_id, tag=config.tag)
    except (TasksCliError, TaskStoreError) as exc:
        # Handover-only projects have no task store; nothing to reconcile.
        log.log_warning(
            "Could not read task status after update phase",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            error=str(exc),
        )
        return
    if not lookup.found or lookup.task is None:
        return
    status = (lookup.task.status or "").strip()
    if status == DONE_STATUS:
        return

    message = (
        f"Update phase left task {task.numeric_id} with status {status or 'unknown'!r} "
        f"instead of {DONE_STATUS!r}"
    )
    if config.strict_handover:
        raise HandoverVerificationError(
            message + " (strict handover mode: the agent must run "
            f"`cyclopsctl tasks set-status --id {task.numeric_id} --status done`)."
        )
    try:
        set_task_status(config.project_root, task.task_id, DONE_STATUS, tag=config.tag)
    except (TasksCliError, TaskStoreError) as exc:
        log.log_warning(
            message + f"; auto-set failed: {exc}",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            task_status=status,
        )
        return
    log.log_warning(
        message + "; cyclopsctl set it to done",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        task_status=status,
        auto_set_done=True,
    )


def _persist_run_history_after_failure(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    prior_completed_task_ids: list[int] | None,
    log: CycleLogger,
) -> None:
    """Best-effort history write so ``--resume`` knows about verified cycles.

    Called when an exception aborts the run loop after one or more cycles
    completed. Persistence failures are logged, never raised, so the original
    error keeps propagating.
    """
    if result.completed_cycles == 0 or config.dry_run:
        return
    try:
        _persist_run_history(
            config,
            completed_task_ids=[outcome.task_id for outcome in result.outcomes],
            prior_completed_task_ids=prior_completed_task_ids,
        )
    except Exception as persist_exc:
        log.log_warning(
            "Failed to persist run history after run failure",
            error=str(persist_exc),
            completed_cycles=result.completed_cycles,
        )


def _recover_unclean_exit(tracker: RunStateTracker, *, log: CycleLogger) -> None:
    """Mark a ``running`` state from a dead process as interrupted before starting.

    A reboot or hard kill never runs the SIGINT path, so ``state.json`` still
    says ``running``. The in-progress task itself is continued by normal
    selection (``tasks next`` prefers ``in-progress``); this only fixes the
    record and tells the operator what happened.
    """
    if not tracker.enabled:
        return
    try:
        recovery = recover_stale_running_state(tracker.path)
    except OSError as exc:
        log.log_warning("Could not inspect previous run state", error=str(exc))
        return
    if recovery is None:
        return
    previous = recovery.previous
    log.log_warning(
        "Previous run ended without cleanup (killed or rebooted); recorded as interrupted",
        previous_phase=previous.phase,
        previous_task_id=previous.task_id,
        previous_task_title=previous.task_title,
        previous_pid=previous.pid,
        previous_updated_at=previous.updated_at,
        state_path=str(tracker.path),
    )


def _reconcile_history_at_startup(
    config: CyclopsctlConfig,
    *,
    active_tag: str | None,
    task_is_done: TaskIsDoneFn,
    log: CycleLogger,
) -> None:
    """Intersect the persisted skip list with tasks that are done on the active tag.

    Runs before the first task is selected so a poisoned ``run-history.json``
    (ids from another phase, or ids persisted before ``set-status``) heals
    itself without the operator editing the file.
    """
    if config.history_file is None or config.fresh or config.dry_run:
        return
    try:
        reconciliation = reconcile_history_with_queue(
            config.history_file,
            tag=active_tag,
            task_is_done=task_is_done,
        )
    except OSError as exc:
        log.log_warning(
            "Could not reconcile run history with the task queue",
            history_path=str(config.history_file),
            error=str(exc),
        )
        return
    if reconciliation is None or not reconciliation.changed:
        return
    if reconciliation.dropped_ids:
        message = (
            "Run history listed task ids that are not done on the active tag; "
            f"dropped {len(reconciliation.dropped_ids)} stale id(s)"
        )
    else:
        message = "Run history rewritten with the active tag"
    log.log_warning(
        message,
        history_path=str(config.history_file),
        tag=active_tag,
        dropped_task_ids=list(reconciliation.dropped_ids),
        kept_task_ids=list(reconciliation.kept_ids),
    )


def _resolve_active_tag(config: CyclopsctlConfig) -> str | None:
    """Phase tag for this run: explicit config, otherwise the queue's current tag."""
    if config.tag:
        return config.tag
    try:
        from cyclopsctl.tasks.store import TaskStore, TaskStoreError

        return TaskStore(config.project_root).current_tag()
    except (TaskStoreError, OSError, ValueError):
        return None


def _persist_run_history(
    config: CyclopsctlConfig,
    *,
    completed_task_ids: list[int],
    prior_completed_task_ids: list[int] | None = None,
) -> None:
    if config.history_file is None or not completed_task_ids:
        return
    # Prior verified ids are merged regardless of ``--resume``: a plain
    # ``cyclopsctl run`` must not erase the record of earlier sessions, or the
    # next ``--resume`` would re-run finished tasks.
    if prior_completed_task_ids is not None:
        persisted_ids = merge_completed_task_ids(prior_completed_task_ids, completed_task_ids)
    else:
        persisted_ids = completed_task_ids
    final_handover = snapshot_handover(config.current_handover, allow_missing=True)
    history = build_history_from_run(
        project_root=config.project_root,
        completed_task_ids=persisted_ids,
        final_handover=final_handover,
        tag=_resolve_active_tag(config),
    )
    write_history(config.history_file, history)


def _task_done_checker(
    config: CyclopsctlConfig,
    get_task_by_id_fn: GetTaskByIdFn,
) -> TaskIsDoneFn:
    """Build ``task_id -> done?`` against the task store for the active tag.

    ``None`` means the store could not be read (handover-only project); the
    caller then treats history as unverifiable and never skips on it.
    """

    def _is_done(task_id: int) -> bool | None:
        try:
            lookup = get_task_by_id_fn(config.project_root, str(task_id), tag=config.tag)
        except (TasksCliError, TaskStoreError, OSError, ValueError):
            return None
        if not lookup.found or lookup.task is None:
            return False
        return (lookup.task.status or "").strip() == DONE_STATUS

    return _is_done


def _remaining_runnable_ids(
    config: CyclopsctlConfig,
    *,
    raw_list_pending: ListPendingTasksFn,
    exclude: set[int],
) -> tuple[int, ...]:
    """Ids of pending / in-progress tasks on the tag that are not in ``exclude``."""
    try:
        pending = raw_list_pending(config.project_root, tag=config.tag)
    except Exception:
        return ()
    ids: set[int] = set()
    for task in pending:
        try:
            task_id = task.numeric_id
        except (TypeError, ValueError):
            continue
        if task_id in exclude:
            continue
        if not task_status_is_runnable(task.status):
            continue
        ids.add(task_id)
    return tuple(sorted(ids))


def _raise_if_queue_blocked(
    config: CyclopsctlConfig,
    *,
    lookup: NextTaskLookup,
    resume_exclude: set[int],
    raw_list_pending: ListPendingTasksFn,
) -> None:
    """Refuse to treat "nothing runnable" as "phase complete" while work remains."""
    remaining = _remaining_runnable_ids(
        config,
        raw_list_pending=raw_list_pending,
        exclude=resume_exclude,
    )
    if not remaining:
        return
    blocked = tuple(sorted(set(lookup.blocked_task_ids) or set(remaining)))
    raise TaskQueueBlockedError(
        pending_ids=remaining,
        excluded_ids=tuple(sorted(resume_exclude)),
        blocked_ids=blocked,
        tag=lookup.tag or config.tag,
        reason=lookup.reason,
    )


def _resolve_runnable_task(
    config: CyclopsctlConfig,
    *,
    resolve_selected: GetNextTaskFn,
    completed_task_ids: set[int],
    resume_exclude: set[int],
    task_is_done: TaskIsDoneFn,
    log: CycleLogger,
    cycle_number: int,
) -> tuple[NextTaskLookup, list[SkippedTask], list[int]]:
    """Resolve the next task to run, skipping resume-completed ids when enabled.

    The task store is authoritative: an id from run history is skipped only
    when the store says that task is ``done`` on the active tag. Otherwise the
    task runs, the stale id is dropped from ``completed_task_ids`` and from the
    history file, and it is reported in the third tuple element.
    """
    skipped: list[SkippedTask] = []
    dropped: list[int] = []
    exclude = set(resume_exclude)

    while True:
        lookup = resolve_selected(
            config.project_root,
            tag=config.tag,
            exclude_task_ids=exclude or None,
        )
        if not lookup.found or lookup.task is None:
            return lookup, skipped, dropped

        task = lookup.task
        if not config.resume or task.numeric_id not in completed_task_ids:
            return lookup, skipped, dropped

        if task_is_done(task.numeric_id) is True:
            skipped.append(SkippedTask(task_id=task.numeric_id, task_title=task.title))
            log.log_warning(
                "Skipping already completed task (--resume)",
                cycle_number=cycle_number,
                task_id=task.numeric_id,
                task_title=task.title,
            )
            exclude.add(task.numeric_id)
            continue

        # History and queue disagree; the queue wins. Heal the file so the
        # next launch does not trip over the same id.
        completed_task_ids.discard(task.numeric_id)
        dropped.append(task.numeric_id)
        removed = drop_completed_task_id(config.history_file, task.numeric_id)
        log.log_warning(
            f"Run history lists task {task.numeric_id} as completed but the task queue "
            f"says {task.status or 'unknown'!r}; running it and dropping the stale id",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            task_title=task.title,
            task_status=task.status,
            history_path=str(config.history_file) if config.history_file else None,
            history_rewritten=removed,
        )
        return lookup, skipped, dropped


def run_cycles(
    config: CyclopsctlConfig,
    *,
    api_key: str | None = None,
    get_next_task_fn: GetNextTaskFn | None = None,
    list_pending_tasks_fn: ListPendingTasksFn | None = None,
    get_task_by_id_fn: GetTaskByIdFn | None = None,
    router: ModelRouter | None = None,
    session_factory: Callable[..., CycleSession] | None = None,
    cycle_logger: CycleLogger | None = None,
    interrupt: RunInterruptController | None = None,
    sleep_fn: SleepFn | None = None,
    state_tracker: RunStateTracker | None = None,
) -> RunLoopResult:
    """
    Execute ``config.cycles`` verified implement → update cycles.

    Stops on the first ``AgentRunError``, task queue, prompt, session, or
    handover verification failure without starting the next cycle.
    """
    raw_get_next_task = get_next_task_fn or get_next_task
    raw_list_pending = list_pending_tasks_fn or list_pending_task_results
    raw_get_task_by_id = get_task_by_id_fn or get_task_by_id
    resolve_selected, _selection_state = build_cycle_task_resolver(
        config,
        get_next_task_fn=raw_get_next_task,
        list_pending_tasks_fn=raw_list_pending,
        get_task_by_id_fn=raw_get_task_by_id,
    )
    model_router = _resolve_router(config, router=router, api_key=api_key)
    log = cycle_logger or DEFAULT_CYCLE_LOGGER
    _warn_complexity_report(config, model_router, log)
    from cyclopsctl.memory import facts_path, import_project_memory_if_absent

    imported_facts = import_project_memory_if_absent(
        config.ai_context,
        facts_path(config.project_root),
    )
    if imported_facts:
        log.log_warning(
            f"Imported {imported_facts} project-memory bullets into facts",
            imported_facts=imported_facts,
            facts_path=facts_path(config.project_root),
        )
    activity_callback = activity_callback_for_logger(log)
    plan_callback = plan_callback_for_logger(log)
    stop_requested = (
        (lambda: interrupt.stop_requested) if interrupt is not None else None
    )
    make_session = session_factory or (
        lambda **kwargs: CycleSession(
            project_root=config.project_root,
            api_key=api_key,
            on_activity=activity_callback,
            on_plan_update=plan_callback,
            budget=config.budget,
            stop_requested=stop_requested,
            **kwargs,
        )
    )
    sleep = sleep_fn or _default_sleep
    active_tag = _resolve_active_tag(config)
    tracker = (
        state_tracker
        if state_tracker is not None
        else RunStateTracker(
            config.state_file,
            project_root=config.project_root,
            tag=active_tag,
        )
    )
    if tracker.tag is None and active_tag is not None:
        tracker.tag = active_tag
    _recover_unclean_exit(tracker, log=log)

    startup = resolve_startup(
        project_root=config.project_root,
        handover_path=config.current_handover,
        history_path=config.history_file,
        fresh=config.fresh,
        strict=config.strict_handover,
    )
    _validate_first_prompt_when_required(config, startup)
    _log_startup_resolution(log, startup, handover_path=config.current_handover)
    from cyclopsctl.budget import format_budget_summary
    from cyclopsctl.host import format_host_summary
    from cyclopsctl.resources import format_resource_summary
    from cyclopsctl.verification import format_verification_summary

    log.log_warning(
        f"Host: {format_host_summary()}; "
        f"run budgets: {format_budget_summary(config.budget)}; "
        f"resource caps: {format_resource_summary(config.resources)}; "
        f"verification: {format_verification_summary(config.verification)}",
        implementation_timeout_minutes=config.budget.implementation_timeout_minutes,
        update_timeout_minutes=config.budget.update_timeout_minutes,
        idle_timeout_minutes=config.budget.idle_timeout_minutes,
        test_timeout_minutes=config.budget.test_timeout_minutes,
        max_build_jobs=config.resources.effective_build_jobs,
        max_test_threads=config.resources.max_test_threads,
        max_memory_gb=config.resources.max_memory_gb,
        verification_run_by=config.verification.run_by,
        cycle_log=str(config.cycle_log) if config.cycle_log else None,
    )

    task_is_done = _task_done_checker(config, raw_get_task_by_id)
    _reconcile_history_at_startup(
        config,
        active_tag=active_tag,
        task_is_done=task_is_done,
        log=log,
    )
    # Re-read after reconciliation: the file may just have been healed.
    completed_task_ids = (
        set(load_completed_task_ids(config.history_file, tag=active_tag))
        if config.resume
        else set()
    )
    # ``--fresh`` restarts the project from the first prompt, so prior ids are
    # intentionally dropped. A history record tagged for another phase is
    # dropped too: task ids restart at 1 on each PRD.
    prior_applies = (
        startup.history is not None
        and not config.fresh
        and history_applies_to_tag(startup.history, active_tag)
    )
    prior_completed_task_ids = (
        sorted(load_completed_task_ids(config.history_file, tag=active_tag))
        if prior_applies
        else None
    )
    if config.resume and completed_task_ids:
        ids = ", ".join(str(task_id) for task_id in sorted(completed_task_ids))
        log.log_warning(
            f"Task-level resume enabled; will skip completed task IDs: {ids}",
            resume=True,
            completed_task_ids=sorted(completed_task_ids),
        )

    result = RunLoopResult(completed_cycles=0, dry_run=config.dry_run)
    try:
        return _run_cycle_loop(
            config,
            result=result,
            startup=startup,
            resolve_selected=resolve_selected,
            raw_get_next_task=raw_get_next_task,
            raw_list_pending=raw_list_pending,
            get_task_by_id_fn=raw_get_task_by_id,
            model_router=model_router,
            make_session=make_session,
            log=log,
            interrupt=interrupt,
            tracker=tracker,
            sleep=sleep,
            completed_task_ids=completed_task_ids,
            prior_completed_task_ids=prior_completed_task_ids,
            task_is_done=task_is_done,
        )
    except RunInterruptedError as exc:
        _persist_run_history_after_failure(
            config,
            result=result,
            prior_completed_task_ids=prior_completed_task_ids,
            log=log,
        )
        exc.partial_result = result
        raise
    except BaseException:
        # A cycle failed (agent error, verification, queue, ...) after earlier
        # cycles were verified: persist those task ids so --resume can skip
        # them on the next invocation. Task status and the handover were
        # already advanced by the update phase, so this only backfills history.
        _persist_run_history_after_failure(
            config,
            result=result,
            prior_completed_task_ids=prior_completed_task_ids,
            log=log,
        )
        raise


def _run_cycle_loop(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    startup: StartupResolution,
    resolve_selected: GetNextTaskFn,
    raw_get_next_task: GetNextTaskFn,
    raw_list_pending: ListPendingTasksFn,
    get_task_by_id_fn: GetTaskByIdFn,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    tracker: RunStateTracker,
    sleep: SleepFn,
    completed_task_ids: set[int],
    prior_completed_task_ids: list[int] | None,
    task_is_done: TaskIsDoneFn,
) -> RunLoopResult:
    resume_exclude: set[int] = set()
    session_completed_ids: list[int] = []
    cycles_remaining = config.cycles
    cycle_index = 0
    attempt_number = 0

    while cycles_remaining > 0:
        attempt_number += 1
        cycle_number = attempt_number
        _raise_if_interrupted(interrupt, cycle_number=cycle_number, phase="idle")
        if tracker.enabled:
            tracker.persist(
                cycle_number=cycle_number,
                total_cycles=config.cycles,
                phase="idle",
                last_event="waiting to start cycle",
            )

        lookup, skipped, dropped = _resolve_runnable_task(
            config,
            resolve_selected=resolve_selected,
            completed_task_ids=completed_task_ids,
            resume_exclude=resume_exclude,
            task_is_done=task_is_done,
            log=log,
            cycle_number=cycle_number,
        )
        if skipped:
            result.skipped_tasks.extend(skipped)
            resume_exclude.update(task.task_id for task in skipped)
        if dropped and prior_completed_task_ids is not None:
            # A stale id must not be merged back in by a later history write.
            for task_id in dropped:
                while task_id in prior_completed_task_ids:
                    prior_completed_task_ids.remove(task_id)

        _raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="resolve",
        )
        if tracker.enabled:
            tracker.persist(
                cycle_number=cycle_number,
                total_cycles=config.cycles,
                phase="resolve",
                last_event="resolving next task",
            )
        if not lookup.found:
            _raise_if_queue_blocked(
                config,
                lookup=lookup,
                resume_exclude=resume_exclude,
                raw_list_pending=raw_list_pending,
            )
            log.log_warning(
                "Task queue empty; stopping run",
                completed_cycles=result.completed_cycles,
                requested_cycles=config.cycles,
                skipped_tasks=len(result.skipped_tasks),
                tag=lookup.tag,
            )
            result.empty_queue = True
            result.empty_queue_tag = lookup.tag
            tracker.mark_completed()
            if result.completed_cycles > 0 and not config.dry_run:
                completed_task_ids_run = [outcome.task_id for outcome in result.outcomes]
                _persist_run_history(
                    config,
                    completed_task_ids=completed_task_ids_run,
                    prior_completed_task_ids=prior_completed_task_ids,
                )
            return result

        if lookup.found and lookup.task is not None and tracker.enabled:
            tracker.persist(
                cycle_number=cycle_number,
                total_cycles=config.cycles,
                phase="resolve",
                last_event="task selected",
                task_id=lookup.task.numeric_id,
                task_title=lookup.task.title,
            )

        assert lookup.task is not None
        queue_snapshot = _capture_queue_snapshot(
            config,
            list_pending_fn=raw_list_pending,
            current_task_id=lookup.task.numeric_id,
            session_completed_ids=session_completed_ids,
        )

        outcome = _run_cycle_with_retry(
            config,
            cycle_index=cycle_index,
            cycle_number=cycle_number,
            use_first_prompt_for_cycle_one=startup.use_first_prompt_for_cycle_one
            and cycle_index == 0,
            lookup=lookup,
            raw_get_next_task=raw_get_next_task,
            get_task_by_id_fn=get_task_by_id_fn,
            model_router=model_router,
            make_session=make_session,
            log=log,
            interrupt=interrupt,
            state_tracker=tracker if tracker.enabled else None,
            sleep_fn=sleep,
            queue_snapshot=queue_snapshot,
            exclude_task_ids=set(resume_exclude),
            list_pending_fn=raw_list_pending,
        )
        result.outcomes.append(outcome)
        session_completed_ids.append(outcome.task_id)
        result.completed_cycles += 1
        cycles_remaining -= 1
        cycle_index += 1
        # Persist right after the store says ``done`` (reconciled inside the
        # cycle) so a later hard kill cannot lose or invent completed ids.
        if not config.dry_run:
            _persist_run_history(
                config,
                completed_task_ids=[item.task_id for item in result.outcomes],
                prior_completed_task_ids=prior_completed_task_ids,
            )

    tracker.mark_completed()
    if result.completed_cycles > 0 and not config.dry_run:
        completed_task_ids_run = [outcome.task_id for outcome in result.outcomes]
        _persist_run_history(
            config,
            completed_task_ids=completed_task_ids_run,
            prior_completed_task_ids=prior_completed_task_ids,
        )
    return result
