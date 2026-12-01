"""Main implement → update cycle orchestration (task 8)."""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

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
from cyclopsctl.phase_exit import (
    EXIT_CLOUD_TASKS_HELD,
    PhaseRunStop,
    format_held_cloud_task_line,
    phase_run_stop_from_evaluation,
    phase_run_stop_from_gate_hold,
    phase_run_stop_from_step_limit,
    phase_run_stop_from_stuck,
)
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
    INSTANT_FAILURE_BACKOFF_SECONDS,
    AgentRunError,
    RunFailureKind,
    SendRunResult,
    is_empty_detail_run_failure,
    retry_delay_seconds,
    should_retry_transient_failure,
    should_retry_with_composer_after_opus_failure,
)
from cyclopsctl.sdk_bridge import active_managed_bridge, recover_managed_bridge
from cyclopsctl.host import wait_for_memory_headroom as _wait_for_memory_headroom
from cyclopsctl.state import RunStateStatus, RunStateTracker, recover_stale_running_state

CLOUD_CYCLE_MODEL_ID = "cloud"
from cyclopsctl.git_summary import (
    WorktreeFingerprint,
    capture_cycle_git_diff_summary,
    capture_git_head,
    capture_worktree_fingerprint,
    worktree_changed_since,
)
from cyclopsctl.path_repair import append_path_repair_log, render_path_repair_prompt
from cyclopsctl.task_commit import (
    PathBreachError,
    TaskCommitError,
    capture_porcelain,
    commit_baseline_path,
    commit_staged_plan,
    delete_commit_baseline,
    done_dependency_owners,
    ensure_commit_baseline,
    git_author_ident_configured,
    plan_task_commit,
    porcelain_omitting,
    read_commit_baseline,
    split_breach_owners,
    write_commit_baseline,
)
from cyclopsctl.transcript_export import write_transcript_sidecar
from cyclopsctl.verification import (
    VerificationFailedError,
    VerificationResult,
    build_verification_fix_prompt,
    run_verification_command,
    unique_verification_log_path,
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
from cyclopsctl.phases.agent_guard import (
    PhaseFilesGuardResult,
    PhaseFilesSnapshot,
    capture_phase_files_snapshot,
    guard_phase_files_after_agent_activity,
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
    verification_detail: str = ""


@dataclass
class CloudCycleContext:
    """Inputs for one cloud cycle. ``cloud_sdk`` overrides ``CloudSdk.real`` in tests."""

    config: CyclopsctlConfig
    cloud_sdk: Any = None
    api_key: str | None = None
    log: CycleLogger | None = None
    cycle_number: int = 1
    get_next_task_fn: GetNextTaskFn | None = None
    exclude_task_ids: set[int] | None = None
    clock: Callable[[], float] | None = None
    sleep_fn: SleepFn | None = None
    state_tracker: RunStateTracker | None = None
    interrupt: RunInterruptController | None = None


@dataclass(frozen=True)
class CloudCycleResult:
    """Cloud attempt plus the cycle summary. Failures keep the executor outcome."""

    outcome: Any
    cycle: CycleOutcome


@dataclass(frozen=True)
class HeldTask:
    """In-memory cloud hold for the rest of one cyclopsctl run."""

    task_id: int
    reason: str
    advice: str


@dataclass
class RunLoopResult:
    """Result after completing the configured number of verified cycles."""

    completed_cycles: int
    outcomes: list[CycleOutcome] = field(default_factory=list)
    skipped_tasks: list[SkippedTask] = field(default_factory=list)
    empty_queue: bool = False
    empty_queue_tag: str | None = None
    dry_run: bool = False
    dry_run_gate_id: str | None = None
    # Set when the loop stops on a gate or stuck replan.
    phase_stop: str | None = None
    phase_stop_exit: int | None = None
    phase_run_stop: PhaseRunStop | None = None
    # Latest cloud precondition or remote failure, unchanged for a later hold.
    cloud_outcome: Any = None
    # Cloud tasks held after precondition or remote failure (not persisted between runs).
    held: dict[int, HeldTask] = field(default_factory=dict)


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
    due this cycle. A finished non-zero exit is repeated once (flake log)
    before any fix agent; timeout, interrupt, and launch failure are not.
    On a failure that remains, the same agent gets up to
    ``[verification] max_fix_attempts`` targeted fix follow-ups; a suite that
    is still red afterwards either stops the run (``on_failure = "stop"``) or
    is recorded as a runtime fact and the cycle continues. The re-run after a
    fix attempt is not flake-retried. ``run_by`` ``agent`` and ``off`` never
    reach this path (``due`` is false).

    A fix follow-up whose agent run fails (bridge stream drop, budget breach,
    backend refusal) is absorbed the same way as a fix that did not help: the
    suite is re-run and ``on_failure`` decides. Only an operator interrupt
    propagates. The implementation itself is already finished on disk, so an
    ``AgentRunError`` here must never end the run with exit code 2.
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

    def _run(attempt: int, *, log_path: Path | None = None) -> VerificationResult:
        # A retried cycle must not overwrite the previous attempt's log: the
        # first run's output is exactly what explains why the retry happened.
        if log_path is None:
            log_path = unique_verification_log_path(
                config.project_root, cycle_number, attempt=attempt
            )
        _persist("verification running" if attempt == 0 else f"verification re-run {attempt}")
        log.log_suite_start(
            cycle_number=cycle_number,
            command=command,
            attempt=attempt,
            log_path=log_path,
            timeout_minutes=verification.timeout_minutes,
        )
        started = time.monotonic()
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
        log.log_suite_result(
            cycle_number=cycle_number,
            attempt=attempt,
            passed=result.passed,
            detail=result.describe(),
            log_path=result.log_path or log_path,
            elapsed_seconds=time.monotonic() - started,
        )
        return result

    def _flake_log_path() -> Path:
        """``verify-cycle-<N>-flake.log``, or ``-r2``/``-r3`` when that name exists.

        Same collision suffix as :func:`unique_verification_log_path`.
        """
        base = (
            config.project_root
            / ".cyclopsctl"
            / "logs"
            / f"verify-cycle-{cycle_number}-flake.log"
        )
        if not base.exists():
            return base
        for retry in range(2, 101):
            candidate = base.with_name(f"{base.stem}-r{retry}{base.suffix}")
            if not candidate.exists():
                return candidate
        return base

    result = _run(0)
    if result.passed:
        _persist("verification passed")
        return result

    # Flags win over the exit code: a timed-out process can also be non-zero.
    # Only a finished ordinary failure is worth one immediate repeat.
    ordinary_failure = (
        not result.timed_out
        and not result.interrupted
        and result.launch_error is None
        and result.exit_code not in (0, None)
    )
    if ordinary_failure:
        # attempt=1 labels the dashboard step "re-run #1" (the one repeat).
        # The log name is ``-flake``, not ``-fixN``, so it is not a fix attempt.
        result = _run(1, log_path=_flake_log_path())
        if result.passed:
            _persist("verification passed")
            _record_runtime_fact(
                config,
                task_id=task.numeric_id,
                text=(
                    f"Task {task.numeric_id}: verification failed once and passed on an "
                    "immediate rerun with no agent fix."
                ),
                extra_tags=("verification", "flaky"),
            )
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
            fix = session.run_verify_fix(
                _agent_prompt(config, prompt, attach_ai_context=False),
            )
        except AgentRunError as fix_exc:
            if fix_exc.interrupted:
                raise
            # The implementation is finished and on disk; only the optional
            # fix round died (bridge stream drop, budget, backend refusal).
            # Ending the whole run here would discard a completed task over a
            # best-effort follow-up, so treat it like a fix that did not help:
            # re-run the suite to see what state the agent left, then apply
            # [verification] on_failure as usual.
            fix = SendRunResult(
                agent_id=fix_exc.agent_id or impl.agent_id,
                run_id=fix_exc.run_id or "",
                status="cancelled" if fix_exc.budget_exceeded else "error",
                result=fix_exc.result_detail or "",
            )
            reason = _describe_verify_fix_failure(fix_exc)
            log.log_warning(
                "Verification fix agent run failed; cyclopsctl keeps the cycle going "
                "and re-runs the suite to record the state the agent left behind.",
                cycle_number=cycle_number,
                task_id=task.numeric_id,
                attempt=attempt,
                max_attempts=max_fix,
                reason=reason,
                agent_id=fix_exc.agent_id,
                run_id=fix_exc.run_id,
                same_agent_continued=fix_exc.same_agent_continued,
                instant_retries=fix_exc.instant_retries,
            )
            _record_runtime_fact(
                config,
                task_id=task.numeric_id,
                text=(
                    f"Task {task.numeric_id}: the verification-fix agent run failed "
                    f"({reason}) in fix attempt {attempt}/{max_fix}; cyclopsctl "
                    "continued the cycle. Long fix rounds that re-run the full suite "
                    "are the usual cause; keep fix tests targeted."
                ),
                extra_tags=("verification", "drop"),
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
        _raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="verify-fix",
            agent_id=fix.agent_id,
            run_id=fix.run_id,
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
    phase_files_at_start = capture_phase_files_snapshot(config.project_root)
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
        if _task_is_cloud(config, selected_task):
            _report_cloud_dry_run(
                config,
                selected_task,
                log,
                cycle_number=cycle_number,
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
    _record_protected_hashes_at_cycle_start(
        config,
        log=log,
        cycle_number=cycle_number,
    )
    _ensure_commit_baseline_before_implementation(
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

        phase_guard_impl = guard_phase_files_after_agent_activity(
            config.project_root,
            phase_files_at_start,
        )
        _log_phase_files_guard(
            log=log,
            cycle_number=cycle_number,
            task_id=selected_task.numeric_id,
            phase="implementation",
            result=phase_guard_impl,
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

        repair_action = _repair_path_breach_or_abort(
            config,
            task=selected_task,
            session=session,
            log=log,
            cycle_number=cycle_number,
            get_task_by_id_fn=get_task_by_id_fn,
            allow_repair=True,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
        )
        if repair_action == "repaired":
            repaired_guard = guard_handover_files_after_implementation(
                current_handover_path=config.current_handover,
                update_handover_path=config.update_handover,
                current_handover_at_start=handover_at_start,
                update_handover_at_start=update_handover_at_start,
                strict=config.strict_handover,
            )
            if (
                repaired_guard.current_handover_modified
                or repaired_guard.update_handover_modified
            ):
                log.log_warning(
                    "Restored handover file(s) modified during path repair",
                    cycle_number=cycle_number,
                    task_id=selected_task.numeric_id,
                )
        if repair_action == "reopened":
            completed_at = datetime.now(timezone.utc)
            return CycleOutcome(
                cycle_number=cycle_number,
                task_id=selected_task.numeric_id,
                task_title=selected_task.title,
                model_id=routing.model.id,
                agent_id=impl.agent_id,
                impl_run_id=impl.run_id,
                update_run_id="",
                verification_result="reopened",
                duration_seconds=max(0.0, (completed_at - started_at).total_seconds()),
            )
        verification_result = _run_orchestrator_verification(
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
                failure_reason = _describe_update_failure(update_exc)
                update = SendRunResult(
                    agent_id=update_exc.agent_id or impl.agent_id,
                    run_id=update_exc.run_id or "",
                    status="cancelled" if update_exc.budget_exceeded else "error",
                    result=update_exc.result_detail or "",
                )
                log.log_warning(
                    (
                        "Update phase exceeded its budget; "
                        if update_exc.budget_exceeded
                        else "Update phase run failed before finishing; "
                    )
                    + "cyclopsctl is finishing the bookkeeping itself (set-status done, "
                    "next handover). Docs and facts for this task were not written by "
                    "the agent.",
                    cycle_number=cycle_number,
                    task_id=selected_task.numeric_id,
                    reason=failure_reason,
                    agent_id=update_exc.agent_id,
                    run_id=update_exc.run_id,
                    instant_retries=update_exc.instant_retries,
                )
                if update_exc.budget_exceeded:
                    fact_text = (
                        f"Task {selected_task.numeric_id}: the update phase was cancelled "
                        f"({failure_reason}); cyclopsctl marked the task done and wrote the "
                        "next handover. The update phase is bookkeeping only: never run "
                        "tests or builds there."
                    )
                    fact_tags: tuple[str, ...] = ("budget", "update")
                else:
                    fact_text = (
                        f"Task {selected_task.numeric_id}: the update-phase agent run failed "
                        f"({failure_reason}); cyclopsctl marked the task done and wrote the "
                        "next handover. Docs/facts for this task may be missing - check "
                        "docs/index.md and ai-context.md when touching the same area."
                    )
                    fact_tags = ("infrastructure", "update")
                _record_runtime_fact(
                    config,
                    task_id=selected_task.numeric_id,
                    text=fact_text,
                    extra_tags=fact_tags,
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

        phase_guard_update = guard_phase_files_after_agent_activity(
            config.project_root,
            phase_files_at_start,
        )
        _log_phase_files_guard(
            log=log,
            cycle_number=cycle_number,
            task_id=selected_task.numeric_id,
            phase="update",
            result=phase_guard_update,
        )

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

        _repair_path_breach_or_abort(
            config,
            task=selected_task,
            session=session,
            log=log,
            cycle_number=cycle_number,
            get_task_by_id_fn=get_task_by_id_fn,
            allow_repair=False,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
        )
        _commit_verified_local_task(
            config,
            task=selected_task,
            verification_result=verification_result,
            get_task_by_id_fn=get_task_by_id_fn,
            log=log,
            cycle_number=cycle_number,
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
            # ``# Task ID: 0`` is a finished queue only when no phase gate is
            # still holding work. Runnable pending tasks are still an error.
            # Deferred tasks parked by a failed gate are not a finished queue;
            # when a gate still holds the queue, the next resolve runs gate steps.
            from cyclopsctl.phases.selection import load_phase_queue_hold

            if (
                load_phase_queue_hold(config.project_root, config.tag) is None
                and not _exclude_holds_pending_cloud_task(config, write_exclude)
            ):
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

def _is_bridge_connect_failure(exc: AgentRunError) -> bool:
    """Whether the failure is the local bridge refusing/dropping connections."""
    message = str(exc).lower()
    if "bridge request failed" not in message:
        return False
    return any(hint in message for hint in _BRIDGE_CONNECT_FAILURE_HINTS)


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
        bridge_error_code=exc.bridge_error_code,
        run_duration_seconds=exc.run_duration_seconds,
        activity_seen=exc.activity_seen,
    )
    wrapped.instant_retries = exc.instant_retries
    wrapped.is_host_pressure = True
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


def _log_run_queue_capabilities(
    config: CyclopsctlConfig,
    log: CycleLogger,
    *,
    active_tag: str | None,
) -> None:
    """Best-effort queue capability line at run start (never stops the run)."""
    if config.dry_run or not active_tag:
        return
    try:
        from cyclopsctl.capabilities import (
            check_queue_capabilities,
            format_capabilities,
            report_queue_capabilities_line,
        )
        from cyclopsctl.console import print_operator_line
        from cyclopsctl.tasks.store import TaskStore

        store = TaskStore(config.project_root)
        caps = check_queue_capabilities(
            store, active_tag, config, config.project_root
        )
        report_queue_capabilities_line(
            caps,
            console=print_operator_line,
            log_info=log._logger.info,
        )
        line = format_capabilities(caps)
        needs_attention = caps.cloud_tasks > 0 and (
            not caps.cloud_configured
            or (
                caps.cloud_tasks_needing_repo > 0
                and caps.has_origin_remote is False
            )
        )
        note = getattr(log, "note_run_warning", None)
        if line and needs_attention and callable(note):
            note(line)
    except Exception:
        logging.getLogger(__name__).debug(
            "Queue capability check failed; continuing run",
            exc_info=True,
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

    The implementation is already finished and on disk, and the update phase
    is bookkeeping cyclopsctl can do itself. Two failures qualify:

    - a budget cancellation (the update agent ran out of time, typically by
      re-running a test suite it was told not to run);
    - an empty-detail run error, i.e. an infrastructure drop or a backend
      refusal ("Authentication error ...") that the session's in-place
      resends and same-agent continue could not get past. Ending the whole
      run there would throw away a verified implementation over bookkeeping.

    Interrupts and failures the SDK explains (``result_detail``) propagate.
    """
    if exc.interrupted:
        return False
    if exc.budget_exceeded:
        return True
    return is_empty_detail_run_failure(exc)


def _describe_update_failure(exc: AgentRunError) -> str:
    if exc.budget_exceeded:
        return exc.result_detail or "budget exceeded"
    if exc.bridge_error_code:
        return f"run error: {exc.bridge_error_code}"
    return "run error with no SDK detail (infrastructure drop)"


def _describe_verify_fix_failure(exc: AgentRunError) -> str:
    """One-line reason for a verify-fix agent failure (log line and runtime fact)."""
    if exc.budget_exceeded:
        return exc.result_detail or "budget exceeded"
    if exc.result_detail:
        return f"run error: {exc.result_detail}"
    if exc.bridge_error_code:
        return f"run error: {exc.bridge_error_code}"
    if exc.kind == RunFailureKind.STARTUP:
        return f"send/wait failed: {exc}"
    return "run error with no SDK detail (infrastructure drop)"


def _record_protected_hashes_at_cycle_start(
    config: CyclopsctlConfig,
    *,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Snapshot protected-file digests when phased gates are configured."""
    from cyclopsctl.phases.definitions import load_phases_definitions
    from cyclopsctl.phases.protected import record_protected_hashes_at_cycle_start
    from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path, save_phase_state

    tag = config.tag or "master"
    try:
        phases_config = load_phases_definitions(config.project_root, tag)
    except Exception as exc:
        log.log_warning(
            "Could not load phases definitions at cycle start",
            cycle_number=cycle_number,
            error=str(exc),
        )
        return
    if phases_config is None:
        return
    path = resolve_phase_state_path(config.project_root)
    tag_state = load_phase_state(path, tag)
    if not record_protected_hashes_at_cycle_start(config.project_root, phases_config, tag_state):
        return
    try:
        save_phase_state(path, tag_state)
    except Exception as exc:
        log.log_warning(
            "Could not persist protected-file hashes at cycle start",
            cycle_number=cycle_number,
            error=str(exc),
        )


def _log_phase_files_guard(
    *,
    log: CycleLogger,
    cycle_number: int,
    task_id: int,
    phase: str,
    result: PhaseFilesGuardResult,
) -> None:
    if not (result.phases_modified or result.phase_state_modified):
        return
    log.log_warning(
        f"Restored phase JSON file(s) modified during {phase}",
        cycle_number=cycle_number,
        task_id=task_id,
        phase=phase,
        phases_modified=result.phases_modified,
        phase_state_modified=result.phase_state_modified,
        phases_restored=result.phases_restored,
        phase_state_restored=result.phase_state_restored,
    )


def _local_commit_baseline(
    config: CyclopsctlConfig,
    task: NextTaskResult,
) -> Path | None:
    """Baseline file for a local cycle when per-task commits are on.

    The directory tag is :func:`_resolve_active_tag` (explicit config tag,
    otherwise the store's current tag). Cloud cycles never reach this helper.
    Missing file means the project is not a git work tree (commit already
    skipped at baseline time).
    """
    if config.dry_run or not config.git.commit_per_task:
        return None
    if _task_is_cloud(config, task):
        return None
    path = commit_baseline_path(
        config.project_root,
        _resolve_active_tag(config),
        task.numeric_id,
    )
    if not path.is_file():
        return None
    return path


def _task_paths_for_commit(
    config: CyclopsctlConfig,
    task: NextTaskResult,
) -> list[str] | None:
    return _effective_task_paths(config, task.numeric_id)


def _effective_task_paths(
    config: CyclopsctlConfig,
    task_id: int,
) -> list[str] | None:
    """This task's own ``paths``.

    Missing or empty ``paths`` stays missing or empty so the planner still
    treats that as "stage every non-denied change". Done-dependency paths are
    not added here; a breach on those files reopens the dependency instead.
    """
    record = _load_task_record(config, task_id)
    if record is None:
        return None
    raw = record.get("paths")
    if not isinstance(raw, list):
        return None
    return [str(item) for item in raw]


def _plan_local_task_commit(
    config: CyclopsctlConfig,
    task: NextTaskResult,
    baseline: Path,
):
    return plan_task_commit(
        read_commit_baseline(baseline),
        capture_porcelain(config.project_root),
        _task_paths_for_commit(config, task),
        task_id=task.numeric_id,
        title=task.title,
    )


def _revert_done_to_in_progress(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    get_task_by_id_fn: GetTaskByIdFn,
) -> None:
    """Put the task back to in-progress when a commit block follows a done mark."""
    try:
        lookup = get_task_by_id_fn(config.project_root, task.task_id, tag=config.tag)
    except (TasksCliError, TaskStoreError):
        return
    if not lookup.found or lookup.task is None:
        return
    status = (lookup.task.status or "").strip()
    if status != DONE_STATUS:
        return
    try:
        set_task_status(config.project_root, task.task_id, IN_PROGRESS_STATUS, tag=config.tag)
    except (TasksCliError, TaskStoreError):
        return


def _done_dependency_owners_for(
    config: CyclopsctlConfig,
    task_id: int,
) -> dict[str, int]:
    try:
        from cyclopsctl.tasks.store import TaskStore, TaskStoreError

        tasks = TaskStore(config.project_root).load_tag_tasks(_resolve_active_tag(config))
    except (OSError, ValueError, TaskStoreError):
        return {}
    return done_dependency_owners(tasks, task_id)


def _raise_path_breach(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    breaches: tuple[str, ...],
    get_task_by_id_fn: GetTaskByIdFn,
) -> None:
    print(str(PathBreachError(task.numeric_id, breaches)), file=sys.stderr)
    _revert_done_to_in_progress(
        config,
        task=task,
        get_task_by_id_fn=get_task_by_id_fn,
    )
    raise PathBreachError(task.numeric_id, breaches)


def _reopen_breach_owners(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    owned: dict[int, tuple[str, ...]],
    log: CycleLogger,
    cycle_number: int,
    raw_get_next_task: GetNextTaskFn,
    resume_exclude: set[int],
) -> None:
    """Set each owning task back to in-progress and point the handover at the lowest one."""
    from cyclopsctl.bootstrap import write_next_handover
    from cyclopsctl.prompt import HandoverTestBudget

    tag = _resolve_active_tag(config)
    current = capture_porcelain(config.project_root)
    set_task_status(
        config.project_root,
        task.task_id,
        "pending",
        tag=config.tag,
    )
    for owner_id, paths in sorted(owned.items()):
        set_task_status(
            config.project_root,
            str(owner_id),
            IN_PROGRESS_STATUS,
            tag=config.tag,
        )
        write_commit_baseline(
            config.project_root,
            tag,
            owner_id,
            porcelain_omitting(current, paths),
        )
    write_exclude = set(resume_exclude)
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
    owner_ids = ", ".join(str(owner_id) for owner_id in sorted(owned))
    log.log_warning(
        f"Task {task.numeric_id}: reopened task {owner_ids} to fix a path breach",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        reopened_task_ids=owner_ids,
        next_task_id=written_task_id,
    )


def _repair_path_breach_or_abort(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    session: CycleSession,
    log: CycleLogger,
    cycle_number: int,
    get_task_by_id_fn: GetTaskByIdFn,
    allow_repair: bool,
    raw_get_next_task: GetNextTaskFn,
    resume_exclude: set[int],
) -> str:
    """Repair one breach, reopen the owning task, or abort.

    Returns ``clear`` when nothing was outside the allowlist, ``repaired``
    when the agent moved the extra paths back and the cycle can continue, or
    ``reopened`` when a done dependency was put back in progress and this
    cycle should stop before verification. A stray path that remains raises
    :class:`PathBreachError`.
    """
    baseline = _local_commit_baseline(config, task)
    if baseline is None:
        return "clear"
    plan = _plan_local_task_commit(config, task, baseline)
    if not plan.breaches:
        return "clear"
    if not allow_repair:
        _raise_path_breach(
            config,
            task=task,
            breaches=plan.breaches,
            get_task_by_id_fn=get_task_by_id_fn,
        )
    owners = _done_dependency_owners_for(config, task.numeric_id)
    owned, other = split_breach_owners(plan.breaches, owners)
    original = plan.breaches
    tag = _resolve_active_tag(config) or "master"
    if other:
        listed = ", ".join(other)
        log.log_warning(
            f"Task {task.numeric_id}: asking the agent to move {listed} back into the task paths",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )
        allowed = _task_paths_for_commit(config, task) or []
        owned_paths = tuple(path for paths in owned.values() for path in paths)
        prompt = render_path_repair_prompt(
            task_id=task.numeric_id,
            allowed_paths=allowed,
            breach_paths=other,
            owned_paths=owned_paths,
        )
        try:
            session.run_verify_fix(_agent_prompt(config, prompt, attach_ai_context=False))
        except AgentRunError:
            append_path_repair_log(
                config.project_root,
                tag=tag,
                task_id=task.numeric_id,
                breach_paths=original,
                action="aborted",
                remaining_paths=original,
            )
            _raise_path_breach(
                config,
                task=task,
                breaches=original,
                get_task_by_id_fn=get_task_by_id_fn,
            )
        plan = _plan_local_task_commit(config, task, baseline)
        owned, other = split_breach_owners(plan.breaches, owners)
        if other:
            append_path_repair_log(
                config.project_root,
                tag=tag,
                task_id=task.numeric_id,
                breach_paths=original,
                action="aborted",
                remaining_paths=plan.breaches,
            )
            _raise_path_breach(
                config,
                task=task,
                breaches=plan.breaches,
                get_task_by_id_fn=get_task_by_id_fn,
            )
    if owned:
        _reopen_breach_owners(
            config,
            task=task,
            owned=owned,
            log=log,
            cycle_number=cycle_number,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
        )
        append_path_repair_log(
            config.project_root,
            tag=tag,
            task_id=task.numeric_id,
            breach_paths=original,
            action="reopened",
            reopened_task_ids=tuple(sorted(owned)),
            remaining_paths=tuple(path for paths in owned.values() for path in paths),
        )
        return "reopened"
    append_path_repair_log(
        config.project_root,
        tag=tag,
        task_id=task.numeric_id,
        breach_paths=original,
        action="repaired",
    )
    return "repaired"


def _commit_verified_local_task(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    verification_result: VerificationResult | None,
    get_task_by_id_fn: GetTaskByIdFn,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Stage the planner's paths after a passed or skipped verification.

    ``commit_per_task`` false, dry-run, and cloud tasks skip this step. A
    non-repo (no baseline file) finishes without a commit. Missing
    ``user.name`` / ``user.email`` and an empty stage list finish the task,
    delete the baseline, and do not commit. A still-red suite (only reached
    when ``on_failure`` is continue) does not commit, deletes the baseline,
    and still finishes. A failed ``git commit`` leaves the task in-progress,
    keeps the baseline, and does not advance the handover.
    """
    if config.dry_run or not config.git.commit_per_task or _task_is_cloud(config, task):
        return
    baseline = _local_commit_baseline(config, task)
    if verification_result is not None and not verification_result.passed:
        log.log_warning(
            f"Task {task.numeric_id}: verification failed; not committing.",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )
        if baseline is not None:
            delete_commit_baseline(baseline)
        return
    if baseline is None:
        return
    if not git_author_ident_configured(config.project_root):
        log.log_warning(
            f"Task {task.numeric_id}: git has no user.name or user.email; not committing.",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )
        delete_commit_baseline(baseline)
        return
    plan = _plan_local_task_commit(config, task, baseline)
    if plan.breaches:
        print(str(PathBreachError(task.numeric_id, plan.breaches)), file=sys.stderr)
        _revert_done_to_in_progress(
            config,
            task=task,
            get_task_by_id_fn=get_task_by_id_fn,
        )
        raise PathBreachError(task.numeric_id, plan.breaches)
    if not plan.stage_paths:
        log.log_warning(
            f"Task {task.numeric_id}: no file changes to commit.",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )
        delete_commit_baseline(baseline)
        return
    completed = commit_staged_plan(config.project_root, plan)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        print(detail or f"Task {task.numeric_id}: git commit failed", file=sys.stderr)
        _revert_done_to_in_progress(
            config,
            task=task,
            get_task_by_id_fn=get_task_by_id_fn,
        )
        raise TaskCommitError(
            detail or f"Task {task.numeric_id}: git commit failed"
        )
    delete_commit_baseline(baseline)
    log.log_warning(
        f"Task {task.numeric_id}: committed {len(plan.stage_paths)} path(s)",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        subject=plan.subject,
    )


def _ensure_commit_baseline_before_implementation(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Record porcelain before the implementation agent when missing (local cycles).

    The baseline directory uses :func:`_resolve_active_tag`, so an unset config
    tag follows the queue's current tag instead of always using ``master``.
    """
    if config.dry_run:
        return

    def _warn(message: str) -> None:
        log.log_warning(
            message,
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )

    ensure_commit_baseline(
        config.project_root,
        _resolve_active_tag(config),
        task.numeric_id,
        on_warning=_warn,
    )


def _recover_dirty_main_checkout(
    config: CyclopsctlConfig,
    *,
    task_ids: tuple[int, ...],
    paths: tuple[str, ...],
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Ask one agent to clear dirt that blocks a parallel batch.

    A failed or timed-out agent does not raise. The caller re-reads porcelain
    and still refuses the batch when paths remain.
    """
    from cyclopsctl.budget import BudgetConfig
    from cyclopsctl.parallel_schedule import (
        dirty_main_paths,
        render_clean_main_checkout_prompt,
    )

    log.log_warning(
        "main checkout is dirty; asking an agent to clean it before the parallel batch",
        cycle_number=cycle_number,
        batch_task_ids=list(task_ids),
        dirty_path_count=len(paths),
    )
    session = None
    try:
        routing = model_router.route(task_ids[0])
        budget = config.budget
        cleanup_budget = BudgetConfig(
            implementation_timeout_minutes=budget.update_timeout_minutes,
            update_timeout_minutes=budget.update_timeout_minutes,
            idle_timeout_minutes=budget.idle_timeout_minutes,
            test_timeout_minutes=budget.test_timeout_minutes,
        )
        session = make_session(
            model=routing.model,
            project_root=config.project_root,
            budget=cleanup_budget,
        )
        session.start_implementation(
            render_clean_main_checkout_prompt(paths, task_ids)
        )
    except Exception as exc:
        log.log_warning(
            "clean-main agent failed",
            cycle_number=cycle_number,
            batch_task_ids=list(task_ids),
            error=str(exc),
        )
    finally:
        if session is not None:
            session.close()
    remaining = dirty_main_paths(config.project_root)
    if remaining:
        log.log_warning(
            "main checkout still dirty after cleanup agent",
            cycle_number=cycle_number,
            batch_task_ids=list(task_ids),
            dirty_path_count=len(remaining),
        )
        return
    log.log_warning(
        "main checkout is clean after cleanup agent; continuing the parallel batch",
        cycle_number=cycle_number,
        batch_task_ids=list(task_ids),
    )


def _plan_and_mark_local_batch(
    config: CyclopsctlConfig,
    *,
    anchor_id: int,
    cycles_remaining: int,
    log: CycleLogger,
    cycle_number: int,
    recover_fn: Callable[..., None] | None = None,
):
    """Plan the non-overlapping batch and mark every member in-progress.

    A missing task store leaves the existing one-task cycle unchanged.
    """
    from cyclopsctl.parallel_schedule import (
        ensure_clean_main_for_multi_task_batch,
        ensure_parallel_worktrees_for_batch,
        plan_local_batch,
    )
    from cyclopsctl.tasks.cli import (
        TasksCliError,
        _load_phases_context_for_selection,
        set_task_status,
    )
    from cyclopsctl.tasks.store import TaskStore, TaskStoreError

    try:
        tasks = TaskStore(config.project_root).load_tag_tasks(config.tag)
        phases_ctx = _load_phases_context_for_selection(
            config.project_root,
            config.tag or "",
        )
    except (TasksCliError, TaskStoreError, OSError, ValueError):
        return None

    plan = plan_local_batch(
        tasks,
        anchor_id=anchor_id,
        max_agents=config.parallel.max_agents,
        cycles_remaining=cycles_remaining,
        pinned=config.pinned_task_id is not None,
        phases_ctx=phases_ctx,
    )
    for line in plan.log_lines:
        log.log_warning(
            line,
            cycle_number=cycle_number,
            batch_task_ids=list(plan.task_ids),
        )
    if config.dry_run:
        return plan
    if len(plan.task_ids) >= 2:
        ensure_clean_main_for_multi_task_batch(
            config.project_root,
            plan.task_ids,
            recover_fn=recover_fn,
        )
        ensure_parallel_worktrees_for_batch(
            config.project_root,
            plan.task_ids,
            tag=config.tag or "",
        )
    for task_id in plan.task_ids:
        try:
            set_task_status(
                config.project_root,
                str(task_id),
                IN_PROGRESS_STATUS,
                tag=config.tag,
            )
        except (TasksCliError, TaskStoreError) as exc:
            log.log_warning(
                "Could not mark batch task in-progress",
                cycle_number=cycle_number,
                task_id=task_id,
                error=str(exc),
            )
    return plan


def _resume_one_parallel_record(
    config: CyclopsctlConfig,
    *,
    task_id: int,
    status: str | None,
    cycle_number: int,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    interrupt: RunInterruptController | None,
) -> str:
    """Resume one in-progress parallel record, or return ``none`` / ``main``."""
    from cyclopsctl.parallel_schedule import resume_parallel_record
    from cyclopsctl.prompt import HandoverTestBudget

    if config.dry_run:
        return "none"

    verification = config.verification
    command = _resolve_verification_command(config) if verification.due(cycle_number) else None
    budget = HandoverTestBudget.from_configs(
        config.budget,
        config.resources,
        verification,
    )

    def start_agent(member_id: int, worktree: Path):
        from cyclopsctl.parallel_schedule import compose_parallel_worktree_implementation_prompt

        routing = model_router.route(member_id)
        session = make_session(model=routing.model, project_root=worktree)
        prompt, _attachment = compose_parallel_worktree_implementation_prompt(
            main_project_root=config.project_root,
            worktree_root=worktree,
            task_id=member_id,
            ai_context_path=config.ai_context,
            tag=config.tag,
            test_budget=budget,
            require_ai_context=config.require_ai_context,
        )

        class _Handle:
            def wait(self) -> None:
                session.start_implementation(prompt)

            def cancel(self) -> None:
                session.cancel_active_run()

            def run_verify_fix(self, fix_prompt: str) -> None:
                session.run_verify_fix(fix_prompt)

        return _Handle()

    def _task_paths_for(member_id: int) -> list[str] | None:
        from cyclopsctl.tasks.cli import get_task_by_id

        try:
            lookup = get_task_by_id(
                config.project_root,
                str(member_id),
                tag=config.tag,
            )
        except Exception:
            return None
        if not lookup.found or lookup.task is None:
            return None
        return _effective_task_paths(config, member_id)

    def _update_on_main(member_id: int, prompt: str) -> None:
        _run_parallel_main_update(
            config,
            task_id=member_id,
            prompt=prompt,
            model_router=model_router,
            make_session=make_session,
        )

    return resume_parallel_record(
        config.project_root,
        tag=config.tag or "",
        task_id=task_id,
        status=status,
        start_agent=start_agent,
        task_paths_for=_task_paths_for,
        update_fn=_update_on_main,
        update_body=config.update_handover_text(),
        commit_per_task=config.git.commit_per_task,
        record_flake_facts=config.memory.auto_runtime_facts,
        cycle_number=cycle_number,
        command=command,
        on_failure=verification.on_failure,
        verification_due=verification.due(cycle_number),
        max_fix_attempts=verification.max_fix_attempts,
        timeout_seconds=verification.timeout_seconds,
        max_memory_bytes=config.resources.max_memory_bytes,
        max_process_memory_bytes=config.resources.max_process_memory_bytes,
        stop_requested=(
            (lambda: interrupt.stop_requested) if interrupt is not None else None
        ),
    )


def _run_parallel_main_update(
    config: CyclopsctlConfig,
    *,
    task_id: int,
    prompt: str,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
) -> None:
    """Run the update prompt on a new main-checkout agent.

    The implementation agent lived in a worktree and is already closed.
    ``run_update`` requires that same session, so this starts an update agent.
    """
    routing = model_router.route(task_id)
    session = make_session(model=routing.model, project_root=config.project_root)
    try:
        session.start_update(_agent_prompt(config, prompt, attach_ai_context=False))
    finally:
        session.close()


def _run_parallel_worktree_batch(
    config: CyclopsctlConfig,
    *,
    task_ids: tuple[int, ...],
    cycle_number: int,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    interrupt: RunInterruptController | None,
) -> None:
    """Concurrent worktree agents, then land, update, and commit on main."""
    from cyclopsctl.parallel_schedule import (
        compose_parallel_worktree_implementation_prompt,
        finish_landed_tasks,
        land_ready_worktrees,
        run_parallel_worktree_batch,
    )
    from cyclopsctl.prompt import HandoverTestBudget

    verification = config.verification
    command = _resolve_verification_command(config) if verification.due(cycle_number) else None
    budget = HandoverTestBudget.from_configs(
        config.budget,
        config.resources,
        verification,
    )

    def start_agent(task_id: int, worktree: Path):
        routing = model_router.route(task_id)
        session = make_session(model=routing.model, project_root=worktree)
        prompt, _attachment = compose_parallel_worktree_implementation_prompt(
            main_project_root=config.project_root,
            worktree_root=worktree,
            task_id=task_id,
            ai_context_path=config.ai_context,
            tag=config.tag,
            test_budget=budget,
            require_ai_context=config.require_ai_context,
        )

        class _Handle:
            def wait(self) -> None:
                session.start_implementation(prompt)

            def cancel(self) -> None:
                session.cancel_active_run()

            def run_verify_fix(self, fix_prompt: str) -> None:
                session.run_verify_fix(fix_prompt)

        return _Handle()

    def _task_paths_for(task_id: int) -> list[str] | None:
        from cyclopsctl.tasks.cli import get_task_by_id

        try:
            lookup = get_task_by_id(
                config.project_root,
                str(task_id),
                tag=config.tag,
            )
        except Exception:
            return None
        if not lookup.found or lookup.task is None:
            return None
        return _effective_task_paths(config, task_id)

    log.log_warning(
        "Starting parallel worktree agents",
        cycle_number=cycle_number,
        batch_task_ids=list(task_ids),
    )
    run_parallel_worktree_batch(
        project_root=config.project_root,
        tag=config.tag or "",
        task_ids=task_ids,
        cycle_number=cycle_number,
        command=command,
        on_failure=verification.on_failure,
        start_agent=start_agent,
        verification_due=verification.due(cycle_number),
        max_fix_attempts=verification.max_fix_attempts,
        timeout_seconds=verification.timeout_seconds,
        max_memory_bytes=config.resources.max_memory_bytes,
        max_process_memory_bytes=config.resources.max_process_memory_bytes,
        stop_requested=(
            (lambda: interrupt.stop_requested) if interrupt is not None else None
        ),
        task_paths_for=_task_paths_for,
    )
    land_ready_worktrees(
        project_root=config.project_root,
        tag=config.tag or "",
        task_ids=task_ids,
        task_paths_for=_task_paths_for,
    )

    def _update_on_main(task_id: int, prompt: str) -> None:
        _run_parallel_main_update(
            config,
            task_id=task_id,
            prompt=prompt,
            model_router=model_router,
            make_session=make_session,
        )

    log.log_warning(
        "Running update and per-task commit on main",
        cycle_number=cycle_number,
        batch_task_ids=list(task_ids),
    )
    finish_landed_tasks(
        config.project_root,
        tag=config.tag or "",
        task_ids=task_ids,
        update_body=config.update_handover_text(),
        update_fn=_update_on_main,
        task_paths_for=_task_paths_for,
        commit_per_task=config.git.commit_per_task,
        record_flake_facts=config.memory.auto_runtime_facts,
    )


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
        _reset_stuck_replans_after_done(config, lookup.task, log=log, cycle_number=cycle_number)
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
    _reset_stuck_replans_after_done(config, lookup.task, log=log, cycle_number=cycle_number)


def _reset_stuck_replans_after_done(
    config: CyclopsctlConfig,
    task_detail: object,
    *,
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Zero the phase stuck-replan counter once a task in that phase is done."""
    phase_name = getattr(task_detail, "phase", None)
    tag = (config.tag or "").strip()
    if not tag or not isinstance(phase_name, str) or not phase_name.strip():
        return
    from cyclopsctl.phases.replan_stuck import reset_stuck_replans_for_phase
    from cyclopsctl.phases.state import PhaseStateError

    try:
        reset_stuck_replans_for_phase(
            config.project_root,
            tag=tag,
            phase=phase_name.strip(),
        )
    except (OSError, PhaseStateError) as exc:
        numeric = getattr(task_detail, "numeric_id", None)
        log.log_warning(
            "Could not reset stuck replan counter after task became done",
            cycle_number=cycle_number,
            task_id=numeric,
            phase=phase_name.strip(),
            error=str(exc),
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


def _exclude_holds_pending_cloud_task(
    config: CyclopsctlConfig,
    exclude: set[int],
) -> bool:
    """True when ``exclude`` contains a still-pending cloud task.

    A held cloud task stays pending. Later tasks that depend on it are not a
    deadlock: the run should stop with exit 6 instead of ``TaskQueueBlockedError``.
    """
    if not exclude:
        return False
    try:
        from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR
        from cyclopsctl.tasks.store import TaskStore

        tasks = TaskStore(config.project_root).load_tag_tasks(config.tag or "")
    except (TaskStoreError, OSError, ValueError):
        return False
    for task in tasks:
        if task.get("executor") != CLOUD_EXECUTOR:
            continue
        status = str(task.get("status", "pending")).strip().lower()
        if status in {"done", "cancelled"}:
            continue
        raw_id = task.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            continue
        if raw_id in exclude:
            return True
    return False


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


_MAX_PHASE_STEPS_PER_RUN = 32
_PhaseIdleAction = str  # "retry" selects again; "stop" means the run already finished


def _load_task_record(config: CyclopsctlConfig, task_id: int) -> dict[str, Any] | None:
    """Return the stored task dict for ``task_id`` on the active tag."""
    from cyclopsctl.tasks.store import TaskStore

    try:
        store = TaskStore(config.project_root)
        tag = config.tag or store.current_tag()
        records = store.load_tag_tasks(tag)
    except (TaskStoreError, OSError, ValueError):
        return None
    for record in records:
        raw_id = record.get("id")
        if raw_id == task_id or (isinstance(raw_id, str) and raw_id.isdigit() and int(raw_id) == task_id):
            return record
    return None


def _task_is_cloud(config: CyclopsctlConfig, task: NextTaskResult) -> bool:
    from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR

    record = _load_task_record(config, task.numeric_id)
    if record is None:
        return False
    return record.get("executor") == CLOUD_EXECUTOR


def _report_cloud_dry_run(
    config: CyclopsctlConfig,
    task: NextTaskResult,
    log: CycleLogger,
    *,
    cycle_number: int,
) -> None:
    """Log cloud executor dry-run lines without SDK calls or cloud on-disk writes."""
    from cyclopsctl.cloud_executor import (
        CloudPaths,
        format_precondition_check,
        format_precondition_summary,
        list_precondition_checks,
        load_record,
    )
    from cyclopsctl.console import print_operator_line
    from cyclopsctl.tasks.store import TaskStore

    store_record = _load_task_record(config, task.numeric_id) or {}
    checks = list_precondition_checks(store_record, config.cloud, config.project_root)

    lines = [
        "executor: cloud",
        format_precondition_summary(checks),
    ]
    for check in checks:
        state = "ok" if check.ok else "failed"
        lines.append(f"check {state}: {format_precondition_check(check)}")

    tag = config.tag or ""
    if not tag:
        tag = TaskStore(config.project_root).current_tag()
    paths = CloudPaths(project_root=config.project_root, tag=tag)
    cloud_record = load_record(config.project_root / paths.record_path(task.numeric_id))
    if (
        cloud_record is not None
        and cloud_record.is_open_attempt()
        and cloud_record.run_id.strip()
    ):
        lines.append(f"would reattach run {cloud_record.run_id}")

    for line in lines:
        message = f"[cycle {cycle_number}/{config.cycles}] dry-run {line}"
        print_operator_line(message)
        log._logger.info(message)


def _cloud_sdk_for_cycle(ctx: CloudCycleContext) -> Any:
    if ctx.cloud_sdk is not None:
        return ctx.cloud_sdk
    from cyclopsctl.cloud_executor import CloudSdk

    # Disabled cloud returns PreconditionFailure before any SDK call. Building a
    # bridge Client here would fail runs that only need the startup log.
    if not ctx.config.cloud.is_configured():
        def _unavailable(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("cloud executor is not enabled")

        return CloudSdk(
            create_agent=_unavailable,
            send=_unavailable,
            get_run=_unavailable,
            cancel_run=_unavailable,
            resume_agent=_unavailable,
            list_runs=_unavailable,
        )

    from cursor_sdk import _client as sdk_client

    client = getattr(sdk_client, "_DEFAULT_CLIENT", None)
    if client is None:
        from cursor_sdk import Client

        client = Client(api_key=ctx.api_key) if ctx.api_key else Client()
    return CloudSdk.real(client)


def _result_path_for_task(record: Mapping[str, Any], *, tag: str, task_id: int) -> str:
    from cyclopsctl.tasks.cloud_fields import default_result_path

    raw = record.get("resultPath")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return default_result_path(tag, task_id)


def _cloud_failure_hold_details(outcome: Any) -> tuple[str, str] | None:
    from cyclopsctl.cloud_executor import CloudOutcome, PreconditionFailure

    if isinstance(outcome, PreconditionFailure):
        return outcome.reason, outcome.advice
    if isinstance(outcome, CloudOutcome) and outcome.kind == "remote_failure":
        error = (outcome.error or outcome.kind).strip()
        return error or outcome.kind, ""
    return None


def _write_cloud_precondition_last_error(
    config: CyclopsctlConfig,
    *,
    tag: str,
    task_id: int,
    error: str,
) -> None:
    from cyclopsctl.cloud_executor import CloudPaths, CloudTaskRecord, load_record, save_record

    paths = CloudPaths(project_root=config.project_root, tag=tag)
    record_path = config.project_root / paths.record_path(task_id)
    record = load_record(record_path) or CloudTaskRecord()
    record.last_error = error
    save_record(record_path, record)


def _hold_failed_cloud_task(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    outcome: Any,
    held: dict[int, HeldTask],
    resume_exclude: set[int],
    log: CycleLogger,
    cycle_number: int,
) -> None:
    """Revert a failed cloud attempt to pending and exclude the task for this run."""
    details = _cloud_failure_hold_details(outcome)
    if details is None:
        return

    reason, advice = details
    from cyclopsctl.cloud_executor import CloudOutcome, PreconditionFailure
    from cyclopsctl.tasks.store import TaskStore

    store_tag = config.tag or ""
    try:
        store = TaskStore(config.project_root)
        if not store_tag:
            store_tag = store.current_tag()
    except (TaskStoreError, OSError, ValueError):
        store_tag = config.tag or ""

    try:
        set_task_status(config.project_root, task.task_id, "pending", tag=config.tag)
    except (TasksCliError, TaskStoreError) as exc:
        log.log_warning(
            "Could not reset held cloud task to pending",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            error=str(exc),
        )

    if isinstance(outcome, PreconditionFailure):
        _write_cloud_precondition_last_error(
            config,
            tag=store_tag,
            task_id=task.numeric_id,
            error=reason,
        )

    if isinstance(outcome, CloudOutcome) and outcome.kind == "remote_failure":
        fact = (outcome.error or outcome.kind).strip() or outcome.kind
        _record_runtime_fact(
            config,
            task_id=task.numeric_id,
            text=f"cloud task {task.numeric_id} remote failure: {fact}",
            extra_tags=("cloud",),
        )

    held[task.numeric_id] = HeldTask(
        task_id=task.numeric_id,
        reason=reason,
        advice=advice,
    )
    resume_exclude.add(task.numeric_id)
    message = f"task {task.numeric_id} held: {reason}"
    if advice:
        message = f"{message}; {advice}"
    log.log_warning(
        message,
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        hold_reason=reason,
        hold_advice=advice,
    )


def _publish_checkout_after_handover(
    config: CyclopsctlConfig,
    *,
    log: CycleLogger,
    emit: Callable[[str], None] | None = None,
) -> None:
    """Push the handover written after the cloud cycle.

    The cycle commits project files before the agent starts, then rewrites
    ``current-handover-prompt.md``. That rewrite is what Cursor still shows as
    a pending change after GitHub already has the earlier commit.
    """
    if not config.cloud.is_configured():
        return
    from cyclopsctl.cloud_executor import (
        PreconditionFailure,
        RepoInfo,
        publish_repo_for_cloud,
    )

    published = publish_repo_for_cloud(config.project_root)
    if isinstance(published, PreconditionFailure):
        if published.reason in {
            "not a git repository",
            "no origin remote",
            "git is not available",
            "origin is not a GitHub repository",
        }:
            return
        log.log_warning(f"could not publish the updated handover: {published.reason}")
        return
    if isinstance(published, RepoInfo) and published.published_paths and emit is not None:
        count = len(published.published_paths)
        noun = "file" if count == 1 else "files"
        emit(f"publishing · committed and pushed {count} project {noun}")


def _write_handover_after_cloud_task(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    get_next_task_fn: GetNextTaskFn,
    exclude_task_ids: set[int],
) -> None:
    """Rewrite the handover from ``tasks next``, excluding the task just finished."""
    from cyclopsctl.bootstrap import write_next_handover
    from cyclopsctl.prompt import HandoverTestBudget

    write_exclude = set(exclude_task_ids)
    write_exclude.add(task.numeric_id)
    write_next_handover(
        project_root=config.project_root,
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        tag=config.tag,
        get_next_task_fn=get_next_task_fn,
        show_task_fn=get_task_show_detail,
        exclude_task_ids=write_exclude or None,
        test_budget=HandoverTestBudget.from_configs(
            config.budget, config.resources, config.verification
        ),
    )


def _cloud_activity_handlers(
    log: CycleLogger,
    *,
    state_tracker: RunStateTracker | None,
    cycle_number: int,
    total_cycles: int,
    task: NextTaskResult,
) -> tuple[Callable[[str], None], Callable[[str, float], None]]:
    """Build activity lines for the dashboard and optional state milestones."""

    sink = activity_callback_for_logger(log)

    def emit(line: str) -> None:
        if sink is not None:
            sink(line)

    def on_activity(status: str, elapsed: float) -> None:
        if status == "running":
            line = f"running ({elapsed:.0f}s)"
        else:
            line = status
        emit(line)
        if (
            status == "running"
            and state_tracker is not None
            and state_tracker.enabled
        ):
            state_tracker.persist(
                cycle_number=cycle_number,
                total_cycles=total_cycles,
                phase="cloud",
                last_event=line,
                task_id=task.numeric_id,
                task_title=task.title,
            )

    return emit, on_activity


def run_cloud_cycle(ctx: CloudCycleContext, task: NextTaskResult) -> CloudCycleResult:
    """Run one cloud task without a local agent, update phase, or verification.

    ``finished`` marks the task done, writes ``resultPath``, records a runtime
    fact, and refreshes the handover. ``PreconditionFailure`` and
    ``remote_failure`` are returned unchanged.
    """
    from cyclopsctl.cloud_executor import (
        CloudOutcome,
        CloudPaths,
        PreconditionFailure,
        execute_cloud_task,
        list_precondition_checks,
        write_result,
    )
    from cyclopsctl.tasks.store import TaskStore

    config = ctx.config
    log = ctx.log or DEFAULT_CYCLE_LOGGER
    tracker = ctx.state_tracker
    started_at = datetime.now(timezone.utc)
    git_start_head: str | None = None
    if config.git_summary:
        git_start_head = capture_git_head(config.project_root)
    handover_at_start = capture_pre_update_snapshot(
        config.current_handover,
        allow_missing=True,
    )
    log.log_cycle_start(
        cycle_number=ctx.cycle_number,
        total_cycles=config.cycles,
        next_task_id=task.numeric_id,
        next_task_title=task.title,
        model_id=CLOUD_CYCLE_MODEL_ID,
        handover_task_id=handover_at_start.snapshot.task_id,
        timestamp=started_at,
    )
    if tracker is not None and tracker.enabled:
        tracker.persist(
            cycle_number=ctx.cycle_number,
            total_cycles=config.cycles,
            phase="cloud",
            last_event="cloud cycle started",
            task_id=task.numeric_id,
            task_title=task.title,
        )
    emit_activity, on_activity = _cloud_activity_handlers(
        log,
        state_tracker=tracker,
        cycle_number=ctx.cycle_number,
        total_cycles=config.cycles,
        task=task,
    )
    emit_activity("started")
    _mark_task_in_progress(
        config,
        task=task,
        log=log,
        cycle_number=ctx.cycle_number,
    )
    record = _load_task_record(config, task.numeric_id) or {}
    if bool(record.get("needsRepo")) and config.cloud.is_configured():
        from cyclopsctl.cloud_executor import (
            CLOUD_PUBLISH_WARNING,
            RepoInfo,
            publish_repo_for_cloud,
        )
        from cyclopsctl.console import print_operator_line

        note = getattr(log, "note_run_warning", None)
        if callable(note):
            note(CLOUD_PUBLISH_WARNING)
        else:
            print_operator_line(CLOUD_PUBLISH_WARNING)
        published = publish_repo_for_cloud(config.project_root)
        if isinstance(published, RepoInfo) and published.published_paths:
            count = len(published.published_paths)
            noun = "file" if count == 1 else "files"
            emit_activity(f"publishing · committed and pushed {count} project {noun}")
    cloud_checks = list_precondition_checks(record, config.cloud, config.project_root)
    note_checks = getattr(log, "note_cloud_checks", None)
    if callable(note_checks):
        note_checks(cloud_checks)
    tag = config.tag or ""
    store = TaskStore(config.project_root)
    if not tag:
        tag = store.current_tag()
    paths = CloudPaths(project_root=config.project_root, tag=tag)
    stop_requested = (
        (lambda: ctx.interrupt.stop_requested) if ctx.interrupt is not None else None
    )
    try:
        outcome = execute_cloud_task(
            record,
            tag,
            store,
            config.cloud,
            paths,
            _cloud_sdk_for_cycle(ctx),
            clock=ctx.clock or time.monotonic,
            sleep=ctx.sleep_fn or time.sleep,
            logger=logger,
            on_activity=on_activity,
            stop_requested=stop_requested,
        )
    except KeyboardInterrupt:
        from cyclopsctl.cloud_executor import load_record

        cloud_record = load_record(config.project_root / paths.record_path(task.numeric_id))
        raise RunInterruptedError(
            cycle_number=ctx.cycle_number,
            phase="cloud",
            agent_id=(cloud_record.agent_id if cloud_record else None) or None,
            run_id=(cloud_record.run_id if cloud_record else None) or None,
        ) from None
    finished = isinstance(outcome, CloudOutcome) and outcome.kind == "finished"
    agent_id = outcome.agent_id if isinstance(outcome, CloudOutcome) else ""
    run_id = outcome.run_id if isinstance(outcome, CloudOutcome) else ""
    if finished:
        rel = _result_path_for_task(record, tag=tag, task_id=task.numeric_id)
        write_result(config.project_root / rel, outcome.result_text)
        try:
            set_task_status(config.project_root, task.task_id, DONE_STATUS, tag=config.tag)
        except (TasksCliError, TaskStoreError) as exc:
            log.log_warning(
                "Could not mark cloud task done",
                cycle_number=ctx.cycle_number,
                task_id=task.numeric_id,
                error=str(exc),
            )
        shown = get_task_show_detail(config.project_root, task.task_id, tag=config.tag)
        _reset_stuck_replans_after_done(
            config,
            shown,
            log=log,
            cycle_number=ctx.cycle_number,
        )
        branch = (outcome.branch or "").strip()
        fact = (
            f"task {task.numeric_id} ({task.title}) completed by cloud agent; "
            f"result at {rel}"
        )
        if branch:
            fact += f"; pushed branch {branch}"
        _record_runtime_fact(
            config,
            task_id=task.numeric_id,
            text=fact,
            extra_tags=("cloud",),
        )
        _write_handover_after_cloud_task(
            config,
            task=task,
            get_next_task_fn=ctx.get_next_task_fn or get_next_task,
            exclude_task_ids=ctx.exclude_task_ids or set(),
        )
        _publish_checkout_after_handover(config, log=log, emit=emit_activity)
        verification_result = "cloud"
    else:
        verification_result = (
            outcome.kind if isinstance(outcome, CloudOutcome) else type(outcome).__name__
        )
        if not isinstance(outcome, (CloudOutcome, PreconditionFailure)):
            raise TypeError(f"unexpected cloud outcome: {outcome!r}")

    hold_detail = ""
    hold = _cloud_failure_hold_details(outcome)
    if hold is not None:
        reason, advice = hold
        hold_detail = f"{reason}; {advice}" if advice else reason
        activity_tail = f"held · {hold_detail}"
    else:
        activity_tail = "finished" if finished else verification_result
    emit_activity(str(activity_tail))
    if hold_detail:
        state = getattr(log, "state", None)
        if state is not None and hasattr(state, "verification_detail"):
            state.verification_detail = hold_detail

    if tracker is not None and tracker.enabled:
        tracker.persist(
            cycle_number=ctx.cycle_number,
            total_cycles=config.cycles,
            phase="cloud",
            last_event=f"cloud {activity_tail}",
            task_id=task.numeric_id,
            task_title=task.title,
            agent_id=agent_id or None,
            run_id=run_id or None,
        )

    completed_at = datetime.now(timezone.utc)
    git_diff_summary = None
    if config.git_summary:
        git_diff_summary = capture_cycle_git_diff_summary(
            config.project_root,
            git_start_head,
        )
    after_handover = snapshot_handover(config.current_handover, allow_missing=True)
    impl_status = "finished" if finished else verification_result
    cycle_log = CycleLogRecord(
        cycle_number=ctx.cycle_number,
        total_cycles=config.cycles,
        next_task_id=task.numeric_id,
        next_task_title=task.title,
        model_id=CLOUD_CYCLE_MODEL_ID,
        agent_id=agent_id,
        impl_run_id=run_id,
        impl_status=impl_status,
        update_run_id="",
        update_status="",
        handover_before_task_id=handover_at_start.snapshot.task_id,
        handover_after_task_id=after_handover.task_id,
        handover_before_hash=handover_at_start.snapshot.content_hash,
        handover_after_hash=after_handover.content_hash,
        verification_result=verification_result,
        started_at=started_at,
        completed_at=completed_at,
        git_diff_summary=git_diff_summary,
    )
    log.log_cycle(cycle_log)
    cycle = CycleOutcome(
        cycle_number=ctx.cycle_number,
        task_id=task.numeric_id,
        task_title=task.title,
        model_id=CLOUD_CYCLE_MODEL_ID,
        agent_id=agent_id,
        impl_run_id=run_id,
        update_run_id="",
        verification_result=verification_result,
        duration_seconds=max(0.0, (completed_at - started_at).total_seconds()),
        git_diff_summary=git_diff_summary,
        verification_detail=hold_detail,
    )
    return CloudCycleResult(outcome=outcome, cycle=cycle)


def _refresh_handover_after_phase_change(
    config: CyclopsctlConfig,
    *,
    tag: str | None,
    get_next_task_fn: GetNextTaskFn,
    exclude_task_ids: set[int],
) -> None:
    """Rewrite the handover from ``tasks next`` after a pass or an applied patch."""
    from cyclopsctl.bootstrap import write_next_handover
    from cyclopsctl.prompt import HandoverTestBudget

    write_next_handover(
        project_root=config.project_root,
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        tag=tag,
        get_next_task_fn=get_next_task_fn,
        show_task_fn=get_task_show_detail,
        exclude_task_ids=exclude_task_ids or None,
        test_budget=HandoverTestBudget.from_configs(
            config.budget, config.resources, config.verification
        ),
    )


def _idle_stop_state_status(
    *,
    gate_state: str | None,
    phase_stop: str | None,
) -> RunStateStatus:
    if phase_stop == "stuck":
        return RunStateStatus.FAILED
    if gate_state in ("failed", "error"):
        return RunStateStatus.FAILED
    if phase_stop in ("failed", "error"):
        return RunStateStatus.FAILED
    return RunStateStatus.RUNNING


def _persist_gate_or_replan_idle_stop(
    tracker: RunStateTracker,
    *,
    config: CyclopsctlConfig,
    cycle_number: int,
    result: RunLoopResult,
    message: str,
    log_fields: dict[str, object],
) -> None:
    """Leave ``state.json`` when a gate or replan step ends the run without clearing."""
    if not tracker.enabled:
        return

    replan_kind = log_fields.get("replan_kind")
    gate_id = log_fields.get("gate_id")
    stuck_replans = log_fields.get("stuck_replans")

    run_phase: str | None = None
    gate_id_out: str | None = None
    replan_kind_out: str | None = None

    if replan_kind in ("gate", "stuck"):
        run_phase = "replan"
        replan_kind_out = str(replan_kind)
        if isinstance(gate_id, str) and gate_id.strip():
            gate_id_out = gate_id.strip()
    elif isinstance(gate_id, str) and gate_id.strip():
        run_phase = "gate"
        gate_id_out = gate_id.strip()
    elif result.phase_stop == "stuck" or stuck_replans is not None:
        run_phase = "replan"
        replan_kind_out = "stuck"
    elif result.phase_stop in ("failed", "waiting", "error"):
        run_phase = "gate"

    if run_phase is None:
        return

    gate_state = log_fields.get("gate_state")
    gate_state_text = str(gate_state) if gate_state is not None else None
    status = _idle_stop_state_status(
        gate_state=gate_state_text,
        phase_stop=result.phase_stop,
    )
    tracker.persist(
        cycle_number=max(1, cycle_number),
        total_cycles=config.cycles,
        phase=run_phase,
        last_event=message,
        status=status,
        gate_id=gate_id_out,
        replan_kind=replan_kind_out,
    )


def _persist_replan_agent_failure(
    tracker: RunStateTracker,
    *,
    config: CyclopsctlConfig,
    cycle_number: int,
    exc: AgentRunError,
    replan_kind: str,
    gate_id: str | None,
) -> None:
    if not tracker.enabled:
        return
    tracker.persist(
        cycle_number=max(1, cycle_number),
        total_cycles=config.cycles,
        phase="replan",
        replan_kind=replan_kind,
        gate_id=gate_id,
        last_event=f"replan failed ({replan_kind})",
        agent_id=exc.agent_id,
        run_id=exc.run_id,
        status=RunStateStatus.FAILED,
    )


def _finish_dry_run_idle(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    lookup: NextTaskLookup,
    resume_exclude: set[int],
    raw_list_pending: ListPendingTasksFn,
    tracker: RunStateTracker,
    prior_completed_task_ids: list[int] | None,
    log: CycleLogger,
    cycle_number: int,
) -> RunLoopResult:
    """Stop a dry run when selection is empty; name the blocking gate without checks."""
    from cyclopsctl.phases.selection import load_phase_queue_hold

    tag = _active_phase_tag(config, lookup)
    gate_hold = load_phase_queue_hold(config.project_root, tag)
    if gate_hold is not None:
        result.dry_run_gate_id = gate_hold.gate_id
        return _finish_idle_run(
            config,
            result=result,
            lookup=lookup,
            tracker=tracker,
            prior_completed_task_ids=prior_completed_task_ids,
            log=log,
            message=(
                f"Dry-run stops at gate {gate_hold.gate_id} "
                f"({gate_hold.state_label()})"
            ),
            empty_queue=False,
            cycle_number=cycle_number,
            gate_id=gate_hold.gate_id,
            gate_state=gate_hold.gate_state,
            phase=gate_hold.phase_name,
        )
    _raise_if_queue_blocked(
        config,
        lookup=lookup,
        resume_exclude=resume_exclude,
        raw_list_pending=raw_list_pending,
    )
    return _finish_idle_run(
        config,
        result=result,
        lookup=lookup,
        tracker=tracker,
        prior_completed_task_ids=prior_completed_task_ids,
        log=log,
        message="Task queue empty; dry-run stopping",
        empty_queue=True,
        cycle_number=cycle_number,
    )


def _finish_idle_run(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    lookup: NextTaskLookup,
    tracker: RunStateTracker,
    prior_completed_task_ids: list[int] | None,
    log: CycleLogger,
    message: str,
    empty_queue: bool,
    cycle_number: int,
    **log_fields: object,
) -> RunLoopResult:
    """Stop the run with no further task cycle. Persists history when any cycle finished."""
    log.log_warning(
        message,
        completed_cycles=result.completed_cycles,
        requested_cycles=config.cycles,
        skipped_tasks=len(result.skipped_tasks),
        tag=lookup.tag,
        **log_fields,
    )
    if empty_queue:
        result.empty_queue = True
        result.empty_queue_tag = lookup.tag
        tracker.mark_completed()
    else:
        fields = dict(log_fields)
        fields.pop("cycle_number", None)
        _persist_gate_or_replan_idle_stop(
            tracker,
            config=config,
            cycle_number=cycle_number,
            result=result,
            message=message,
            log_fields=fields,
        )
    if result.completed_cycles > 0 and not config.dry_run:
        _persist_run_history(
            config,
            completed_task_ids=[item.task_id for item in result.outcomes],
            prior_completed_task_ids=prior_completed_task_ids,
        )
    return result


def _active_phase_tag(config: CyclopsctlConfig, lookup: NextTaskLookup) -> str | None:
    tag = (lookup.tag or config.tag or "").strip()
    if tag:
        return tag
    return _resolve_active_tag(config)


def _run_one_gate_replan(
    config: CyclopsctlConfig,
    *,
    tag: str,
    api_key: str | None,
    stop_requested: Callable[[], bool] | None,
):
    from cyclopsctl.phases.replan_gate import run_pending_gate_replan

    return run_pending_gate_replan(
        config.project_root,
        tag=tag,
        phases=config.phases,
        budget=config.budget,
        api_key=api_key,
        stop_requested=stop_requested,
    )


def _evaluate_settled_pending_gate(
    config: CyclopsctlConfig,
    *,
    tag: str,
    held_ids: set[int] | None = None,
):
    """Evaluate the current gate when it is still pending and its phase is settled."""
    from cyclopsctl.phases.definitions import PhasesDefinitionError, load_phases_definitions
    from cyclopsctl.phases.evaluate import evaluate_gate
    from cyclopsctl.phases.predicates import current_phase_name, phase_settled
    from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
    from cyclopsctl.tasks.store import TaskStore, TaskStoreError

    root = config.project_root
    try:
        phases = load_phases_definitions(root, tag)
    except PhasesDefinitionError:
        raise
    if phases is None:
        return None
    name = current_phase_name(phases, load_phase_state(resolve_phase_state_path(root), tag))
    if name is None:
        return None
    phase = next((item for item in phases.phases if item.name == name), None)
    if phase is None or phase.gate is None:
        return None
    try:
        tasks = TaskStore(root).load_tag_tasks(tag)
    except TaskStoreError:
        raise
    tag_state = load_phase_state(resolve_phase_state_path(root), tag)
    runtime = tag_state.gate_state(phase.gate.id)
    if runtime.state != "pending" or not phase_settled(name, tasks, held_ids=held_ids):
        return None
    return evaluate_gate(
        root,
        config=phases,
        tag_state=tag_state,
        tasks=tasks,
        phase_name=name,
    )


def _finish_if_held_cloud_tasks(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    lookup: NextTaskLookup,
    resume_exclude: set[int],
    raw_get_next_task: GetNextTaskFn,
    tracker: RunStateTracker,
    prior_completed_task_ids: list[int] | None,
    log: CycleLogger,
    cycle_number: int,
) -> _PhaseIdleAction | None:
    """Stop with exit 6 when only in-memory cloud holds block further work."""
    if not result.held:
        return None
    tag = _active_phase_tag(config, lookup)
    _include_pending_cloud_tasks_when_disabled(config, result, tag)
    _emit_held_cloud_task_lines(result, log)
    result.phase_stop = "held"
    result.phase_stop_exit = EXIT_CLOUD_TASKS_HELD
    from cyclopsctl.bootstrap import write_next_handover
    from cyclopsctl.prompt import HandoverTestBudget

    write_next_handover(
        project_root=config.project_root,
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        tag=tag,
        get_next_task_fn=raw_get_next_task,
        show_task_fn=get_task_show_detail,
        exclude_task_ids=set(resume_exclude) | set(result.held),
        hold_fallback_task_ids=tuple(sorted(result.held)),
        test_budget=HandoverTestBudget.from_configs(
            config.budget, config.resources, config.verification
        ),
    )
    _publish_checkout_after_handover(config, log=log)
    _finish_idle_run(
        config,
        result=result,
        lookup=lookup,
        tracker=tracker,
        prior_completed_task_ids=prior_completed_task_ids,
        log=log,
        message="Cloud task(s) held; stopping without treating the queue as finished",
        empty_queue=False,
        cycle_number=cycle_number,
        held_task_ids=sorted(result.held),
    )
    return "stop"


def _include_pending_cloud_tasks_when_disabled(
    config: CyclopsctlConfig,
    result: RunLoopResult,
    tag: str,
) -> None:
    """Name every remaining cloud task when the executor is off.

    A disabled run holds a cloud task only after selecting it. Later cloud
    tasks stay pending behind unfinished dependencies and would otherwise be
    missing from the exit-6 lines.
    """
    if config.cloud.is_configured():
        return
    sample = next(iter(result.held.values()))
    try:
        from cyclopsctl.tasks.store import TaskStore

        tasks = TaskStore(config.project_root).load_tag_tasks(tag)
    except (TaskStoreError, OSError, ValueError):
        return
    from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR

    for task in tasks:
        if task.get("executor") != CLOUD_EXECUTOR:
            continue
        status = str(task.get("status", "pending")).strip().lower()
        if status in {"done", "cancelled"}:
            continue
        raw_id = task.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            continue
        if raw_id in result.held:
            continue
        result.held[raw_id] = HeldTask(
            task_id=raw_id,
            reason=sample.reason,
            advice=sample.advice,
        )


def _emit_held_cloud_task_lines(result: RunLoopResult, log: CycleLogger) -> None:
    """Print and log one line per held cloud task. Does not change the stop code."""
    for task_id in sorted(result.held):
        held = result.held[task_id]
        line = format_held_cloud_task_line(
            task_id=held.task_id,
            reason=held.reason,
            advice=held.advice,
        )
        print(line)
        log.log_warning(
            line,
            task_id=task_id,
            hold_reason=held.reason,
            hold_advice=held.advice,
        )


def _advance_when_no_eligible_task(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    lookup: NextTaskLookup,
    resume_exclude: set[int],
    raw_get_next_task: GetNextTaskFn,
    raw_list_pending: ListPendingTasksFn,
    log: CycleLogger,
    tracker: RunStateTracker,
    prior_completed_task_ids: list[int] | None,
    api_key: str | None,
    stop_requested: Callable[[], bool] | None,
    cycle_number: int,
) -> _PhaseIdleAction:
    """PRD steps 2–6 when no task is eligible. ``retry`` does not consume a cycle.

    Unphased tags and ``--dry-run`` keep the legacy empty/blocked stop. Dry-run
    gate listing is a later task and must not run checks or replan agents.
    """
    from cyclopsctl.phases.definitions import PhasesDefinitionError, load_phases_definitions
    from cyclopsctl.phases.replan_gate import find_pending_gate_replan
    from cyclopsctl.phases.replan_stuck import run_stuck_replan
    from cyclopsctl.phases.selection import load_phase_queue_hold

    def finish(message: str, *, empty_queue: bool, **fields: object) -> _PhaseIdleAction:
        _finish_idle_run(
            config,
            result=result,
            lookup=lookup,
            tracker=tracker,
            prior_completed_task_ids=prior_completed_task_ids,
            log=log,
            message=message,
            empty_queue=empty_queue,
            cycle_number=cycle_number,
            **fields,
        )
        return "stop"

    tag = _active_phase_tag(config, lookup)
    phases = None
    if tag and not config.dry_run:
        try:
            phases = load_phases_definitions(config.project_root, tag)
        except PhasesDefinitionError:
            raise

    if phases is None:
        if result.held:
            held_stop = _finish_if_held_cloud_tasks(
                config,
                result=result,
                lookup=lookup,
                resume_exclude=resume_exclude,
                raw_get_next_task=raw_get_next_task,
                tracker=tracker,
                prior_completed_task_ids=prior_completed_task_ids,
                log=log,
                cycle_number=cycle_number,
            )
            if held_stop == "stop":
                return "stop"
        _raise_if_queue_blocked(
            config,
            lookup=lookup,
            resume_exclude=resume_exclude,
            raw_list_pending=raw_list_pending,
        )
        gate_hold = load_phase_queue_hold(config.project_root, tag)
        if gate_hold is not None:
            _refresh_handover_after_phase_change(
                config,
                tag=tag,
                get_next_task_fn=raw_get_next_task,
                exclude_task_ids=resume_exclude,
            )
            return finish(
                f"Gate {gate_hold.gate_id} is {gate_hold.state_label()}; "
                "stopping without treating the queue as finished",
                empty_queue=False,
                gate_id=gate_hold.gate_id,
                gate_state=gate_hold.gate_state,
                phase=gate_hold.phase_name,
            )
        return finish("Task queue empty; stopping run", empty_queue=True)

    assert tag is not None
    pending_replan = find_pending_gate_replan(config.project_root, tag)
    if pending_replan is not None:
        if tracker.enabled:
            tracker.persist(
                cycle_number=max(1, cycle_number),
                total_cycles=config.cycles,
                phase="replan",
                replan_kind="gate",
                gate_id=pending_replan.gate_id,
                last_event="gate replan running",
            )
        try:
            replan = _run_one_gate_replan(
                config, tag=tag, api_key=api_key, stop_requested=stop_requested
            )
        except AgentRunError as exc:
            _persist_replan_agent_failure(
                tracker,
                config=config,
                cycle_number=cycle_number,
                exc=exc,
                replan_kind="gate",
                gate_id=pending_replan.gate_id,
            )
            raise
        log.log_warning(
            f"Gate {pending_replan.gate_id} replan {replan.outcome or 'not run'}",
            gate_id=pending_replan.gate_id,
            outcome=replan.outcome,
            attempts=replan.attempts,
            target_phase=pending_replan.target_phase,
        )
        if replan.ran:
            if replan.outcome == "applied":
                _refresh_handover_after_phase_change(
                    config,
                    tag=tag,
                    get_next_task_fn=raw_get_next_task,
                    exclude_task_ids=resume_exclude,
                )
            return "retry"

    evaluation = _evaluate_settled_pending_gate(
        config, tag=tag, held_ids=set(result.held)
    )
    if evaluation is not None and evaluation.outcome != "unchanged":
        log.log_warning(
            f"Gate {evaluation.gate_id} evaluated: {evaluation.outcome}",
            gate_id=evaluation.gate_id,
            outcome=evaluation.outcome,
            phase=evaluation.phase_name,
        )
        if evaluation.outcome == "passed":
            _refresh_handover_after_phase_change(
                config,
                tag=tag,
                get_next_task_fn=raw_get_next_task,
                exclude_task_ids=resume_exclude,
            )
            follow = find_pending_gate_replan(config.project_root, tag)
            if follow is not None:
                if tracker.enabled:
                    tracker.persist(
                        cycle_number=max(1, cycle_number),
                        total_cycles=config.cycles,
                        phase="replan",
                        replan_kind="gate",
                        gate_id=follow.gate_id,
                        last_event="gate replan running",
                    )
                try:
                    replan = _run_one_gate_replan(
                        config, tag=tag, api_key=api_key, stop_requested=stop_requested
                    )
                except AgentRunError as exc:
                    _persist_replan_agent_failure(
                        tracker,
                        config=config,
                        cycle_number=cycle_number,
                        exc=exc,
                        replan_kind="gate",
                        gate_id=follow.gate_id,
                    )
                    raise
                log.log_warning(
                    f"Gate {follow.gate_id} replan {replan.outcome or 'not run'}",
                    gate_id=follow.gate_id,
                    outcome=replan.outcome,
                    attempts=replan.attempts,
                    target_phase=follow.target_phase,
                )
                if replan.ran and replan.outcome == "applied":
                    _refresh_handover_after_phase_change(
                        config,
                        tag=tag,
                        get_next_task_fn=raw_get_next_task,
                        exclude_task_ids=resume_exclude,
                    )
            return "retry"
        result.phase_stop = evaluation.outcome
        result.phase_stop_exit = evaluation.process_exit
        result.phase_run_stop = phase_run_stop_from_evaluation(evaluation)
        if evaluation.outcome in {"waiting", "failed"} and result.held:
            _emit_held_cloud_task_lines(result, log)
        _refresh_handover_after_phase_change(
            config,
            tag=tag,
            get_next_task_fn=raw_get_next_task,
            exclude_task_ids=resume_exclude,
        )
        return finish(
            f"Gate {evaluation.gate_id} is {evaluation.outcome}; "
            "stopping without treating the queue as finished",
            empty_queue=False,
            gate_id=evaluation.gate_id,
            gate_state=evaluation.outcome,
            phase=evaluation.phase_name,
        )

    gate_hold = load_phase_queue_hold(config.project_root, tag)
    if gate_hold is not None and gate_hold.gate_state in {"waiting", "failed"}:
        from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path

        result.phase_stop = gate_hold.gate_state
        result.phase_stop_exit = 3 if gate_hold.gate_state == "waiting" else 4
        hold_runtime = load_phase_state(
            resolve_phase_state_path(config.project_root), tag
        ).gate_state(gate_hold.gate_id)
        result.phase_run_stop = phase_run_stop_from_gate_hold(
            gate_id=gate_hold.gate_id,
            phase_name=gate_hold.phase_name,
            gate_state=gate_hold.gate_state,
            exit_code=result.phase_stop_exit,
            reason=hold_runtime.reason,
            waiting_for=hold_runtime.waiting_for,
        )
        if result.held:
            _emit_held_cloud_task_lines(result, log)
        _refresh_handover_after_phase_change(
            config,
            tag=tag,
            get_next_task_fn=raw_get_next_task,
            exclude_task_ids=resume_exclude,
        )
        return finish(
            f"Gate {gate_hold.gate_id} is {gate_hold.state_label()}; "
            "stopping without treating the queue as finished",
            empty_queue=False,
            gate_id=gate_hold.gate_id,
            gate_state=gate_hold.gate_state,
            phase=gate_hold.phase_name,
        )
    if (
        gate_hold is not None
        and gate_hold.gate_state == "passed"
        and gate_hold.replan == "pending"
    ):
        return finish(
            f"Gate {gate_hold.gate_id} replan is still pending; "
            "stopping without treating the queue as finished",
            empty_queue=False,
            gate_id=gate_hold.gate_id,
            gate_state=gate_hold.gate_state,
            phase=gate_hold.phase_name,
            replan_kind="gate",
        )

    if result.held:
        return _finish_if_held_cloud_tasks(
            config,
            result=result,
            lookup=lookup,
            resume_exclude=resume_exclude,
            raw_get_next_task=raw_get_next_task,
            tracker=tracker,
            prior_completed_task_ids=prior_completed_task_ids,
            log=log,
            cycle_number=cycle_number,
        ) or "stop"

    if tracker.enabled:
        tracker.persist(
            cycle_number=max(1, cycle_number),
            total_cycles=config.cycles,
            phase="replan",
            replan_kind="stuck",
            last_event="stuck replan running",
        )
    try:
        stuck = run_stuck_replan(
            config.project_root,
            tag=tag,
            phases=config.phases,
            budget=config.budget,
            api_key=api_key,
            stop_requested=stop_requested,
        )
    except AgentRunError as exc:
        _persist_replan_agent_failure(
            tracker,
            config=config,
            cycle_number=cycle_number,
            exc=exc,
            replan_kind="stuck",
            gate_id=None,
        )
        raise
    if stuck.stopped:
        result.phase_stop = "stuck"
        result.phase_stop_exit = stuck.exit_code
        result.phase_run_stop = phase_run_stop_from_stuck(stuck)
        return finish(
            stuck.reason or f"stuck in phase {stuck.phase}",
            empty_queue=False,
            phase=stuck.phase,
            stuck_replans=stuck.stuck_replans,
            replan_kind="stuck",
        )
    if stuck.ran:
        log.log_warning(
            f"Stuck replan for phase {stuck.phase}: {stuck.outcome}",
            phase=stuck.phase,
            outcome=stuck.outcome,
            attempts=stuck.attempts,
            stuck_replans=stuck.stuck_replans,
        )
        if stuck.outcome == "applied":
            _refresh_handover_after_phase_change(
                config,
                tag=tag,
                get_next_task_fn=raw_get_next_task,
                exclude_task_ids=resume_exclude,
            )
        return "retry"

    _raise_if_queue_blocked(
        config,
        lookup=lookup,
        resume_exclude=resume_exclude,
        raw_list_pending=raw_list_pending,
    )
    if gate_hold is not None:
        _refresh_handover_after_phase_change(
            config,
            tag=tag,
            get_next_task_fn=raw_get_next_task,
            exclude_task_ids=resume_exclude,
        )
        return finish(
            f"Gate {gate_hold.gate_id} is {gate_hold.state_label()}; "
            "stopping without treating the queue as finished",
            empty_queue=False,
            gate_id=gate_hold.gate_id,
            gate_state=gate_hold.gate_state,
            phase=gate_hold.phase_name,
        )
    held_stop = _finish_if_held_cloud_tasks(
        config,
        result=result,
        lookup=lookup,
        resume_exclude=resume_exclude,
        raw_get_next_task=raw_get_next_task,
        tracker=tracker,
        prior_completed_task_ids=prior_completed_task_ids,
        log=log,
        cycle_number=cycle_number,
    )
    if held_stop == "stop":
        return "stop"
    return finish("Task queue empty; stopping run", empty_queue=True)


_CLOUD_AGREED_MESSAGE = (
    "Cloud execution is on: this tag agreed to cloud tasks. "
    "Set [cloud] enabled = false to pause."
)


def _tag_has_open_cloud_task(project_root: Path, tag: str) -> bool:
    from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR
    from cyclopsctl.tasks.store import TaskStore

    try:
        tasks = TaskStore(project_root).load_tag_tasks(tag)
    except (TaskStoreError, OSError, ValueError):
        return False
    for task in tasks:
        if task.get("executor") != CLOUD_EXECUTOR:
            continue
        status = str(task.get("status", "pending")).strip().lower()
        if status not in {"done", "cancelled"}:
            return True
    return False


def _enable_cloud_after_operator_yes(
    config: CyclopsctlConfig,
    log: CycleLogger,
) -> CyclopsctlConfig:
    """Turn execution on when cloud tasks were accepted and ``enabled`` was omitted.

    An explicit ``enabled = false`` is a pause and is left alone. A dry run
    does not rewrite ``cyclopsctl.toml``.
    """
    if config.dry_run or config.cloud.enabled or config.cloud.enabled_specified:
        return config
    from cyclopsctl.config import (
        DEFAULT_CONFIG_FILENAME,
        cloud_enabled_in_toml,
        persist_cloud_enabled,
    )
    from cyclopsctl.console import print_operator_line
    from cyclopsctl.prd_capabilities import load_capability_choice
    from cyclopsctl.tasks.store import TaskStore

    tag = config.tag
    if not tag:
        try:
            tag = TaskStore(config.project_root).current_tag()
        except (TaskStoreError, OSError, ValueError):
            return config
    choice = load_capability_choice(config.project_root, tag)
    if choice is None or not choice.mark_cloud:
        return config
    if not _tag_has_open_cloud_task(config.project_root, tag):
        return config
    path = config.config_path or (config.project_root / DEFAULT_CONFIG_FILENAME)
    if path.is_file():
        recorded = cloud_enabled_in_toml(path.read_text(encoding="utf-8"))
        if recorded is False:
            return config
    persist_cloud_enabled(path, enabled=True, only_if_omitted=True)
    log.log_warning(_CLOUD_AGREED_MESSAGE)
    note = getattr(log, "note_run_warning", None)
    if callable(note):
        note(_CLOUD_AGREED_MESSAGE)
    else:
        print_operator_line(_CLOUD_AGREED_MESSAGE)
    return replace(
        config,
        cloud=replace(config.cloud, enabled=True, enabled_specified=True),
    )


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
    cloud_sdk: Any = None,
    cloud_clock: Callable[[], float] | None = None,
    cloud_sleep: SleepFn | None = None,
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
    config = _enable_cloud_after_operator_yes(config, log)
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
    sleep = sleep_fn or _default_sleep
    make_session = session_factory or (
        lambda **kwargs: CycleSession(
            project_root=kwargs.pop("project_root", config.project_root),
            api_key=api_key,
            on_activity=activity_callback,
            on_plan_update=plan_callback,
            budget=kwargs.pop("budget", config.budget),
            stop_requested=stop_requested,
            # In-place resends after instant backend rejections follow the
            # operator's transient-retry switch.
            instant_failure_backoff_seconds=(
                INSTANT_FAILURE_BACKOFF_SECONDS if config.retry_transient_enabled else ()
            ),
            sleep_fn=sleep,
            **kwargs,
        )
    )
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
    _log_run_queue_capabilities(config, log, active_tag=active_tag)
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
            api_key=api_key,
            cloud_sdk=cloud_sdk,
            cloud_clock=cloud_clock,
            cloud_sleep=cloud_sleep,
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
    api_key: str | None = None,
    cloud_sdk: Any = None,
    cloud_clock: Callable[[], float] | None = None,
    cloud_sleep: SleepFn | None = None,
) -> RunLoopResult:
    resume_exclude: set[int] = set()
    session_completed_ids: list[int] = []
    cycles_remaining = config.cycles
    cycle_index = 0
    attempt_number = 0
    phase_steps = 0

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
            if config.dry_run:
                return _finish_dry_run_idle(
                    config,
                    result=result,
                    lookup=lookup,
                    resume_exclude=resume_exclude,
                    raw_list_pending=raw_list_pending,
                    tracker=tracker,
                    prior_completed_task_ids=prior_completed_task_ids,
                    log=log,
                    cycle_number=cycle_number,
                )
            action = _advance_when_no_eligible_task(
                config,
                result=result,
                lookup=lookup,
                resume_exclude=resume_exclude,
                raw_get_next_task=raw_get_next_task,
                raw_list_pending=raw_list_pending,
                log=log,
                tracker=tracker,
                prior_completed_task_ids=prior_completed_task_ids,
                api_key=api_key,
                stop_requested=(
                    (lambda: interrupt.stop_requested) if interrupt is not None else None
                ),
                cycle_number=cycle_number,
            )
            if action == "retry":
                phase_steps += 1
                if phase_steps > _MAX_PHASE_STEPS_PER_RUN:
                    result.phase_stop = "error"
                    result.phase_stop_exit = 2
                    result.phase_run_stop = phase_run_stop_from_step_limit()
                    return _finish_idle_run(
                        config,
                        result=result,
                        lookup=lookup,
                        tracker=tracker,
                        prior_completed_task_ids=prior_completed_task_ids,
                        log=log,
                        message=(
                            "Phase steps exceeded the per-run limit; "
                            "stopping without treating the queue as finished"
                        ),
                        empty_queue=False,
                        cycle_number=cycle_number,
                    )
                # Gate checks and replans are not task cycles.
                attempt_number -= 1
                continue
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
        resumed = _resume_one_parallel_record(
            config,
            task_id=lookup.task.numeric_id,
            status=lookup.task.status,
            cycle_number=cycle_number,
            model_router=model_router,
            make_session=make_session,
            interrupt=interrupt,
        )
        if resumed not in {"none", "main"}:
            # One resumed record consumes one cycle. The next iteration still
            # runs phase gates when nothing is eligible, including after a park.
            result.completed_cycles += 1
            cycles_remaining -= 1
            cycle_index += 1
            continue
        batch_plan = _plan_and_mark_local_batch(
            config,
            anchor_id=lookup.task.numeric_id,
            cycles_remaining=cycles_remaining,
            log=log,
            cycle_number=cycle_number,
            recover_fn=lambda task_ids, paths: _recover_dirty_main_checkout(
                config,
                task_ids=task_ids,
                paths=paths,
                model_router=model_router,
                make_session=make_session,
                log=log,
                cycle_number=cycle_number,
            ),
        )
        if (
            batch_plan is not None
            and len(batch_plan.task_ids) >= 2
            and not config.dry_run
        ):
            _run_parallel_worktree_batch(
                config,
                task_ids=batch_plan.task_ids,
                cycle_number=cycle_number,
                model_router=model_router,
                make_session=make_session,
                log=log,
                interrupt=interrupt,
            )
            if tracker.enabled:
                tracker.mark_completed()
            return result
        if not config.dry_run and _task_is_cloud(config, lookup.task):
            cloud_result = run_cloud_cycle(
                CloudCycleContext(
                    config=config,
                    cloud_sdk=cloud_sdk,
                    api_key=api_key,
                    log=log,
                    cycle_number=cycle_number,
                    get_next_task_fn=raw_get_next_task,
                    exclude_task_ids=set(resume_exclude),
                    clock=cloud_clock,
                    sleep_fn=cloud_sleep,
                    state_tracker=tracker if tracker.enabled else None,
                    interrupt=interrupt,
                ),
                lookup.task,
            )
            finished = getattr(cloud_result.outcome, "kind", None) == "finished"
            if finished:
                result.cloud_outcome = None
            else:
                result.cloud_outcome = cloud_result.outcome
                _hold_failed_cloud_task(
                    config,
                    task=lookup.task,
                    outcome=cloud_result.outcome,
                    held=result.held,
                    resume_exclude=resume_exclude,
                    log=log,
                    cycle_number=cycle_number,
                )
            result.outcomes.append(cloud_result.cycle)
            if finished:
                session_completed_ids.append(cloud_result.cycle.task_id)
                _persist_run_history(
                    config,
                    completed_task_ids=[
                        item.task_id
                        for item in result.outcomes
                        if item.verification_result not in {"remote_failure", "PreconditionFailure"}
                    ],
                    prior_completed_task_ids=prior_completed_task_ids,
                )
            result.completed_cycles += 1
            cycles_remaining -= 1
            cycle_index += 1
            continue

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
        if outcome.verification_result != "reopened":
            session_completed_ids.append(outcome.task_id)
        result.completed_cycles += 1
        cycles_remaining -= 1
        cycle_index += 1
        if config.dry_run:
            resume_exclude.add(outcome.task_id)
        # Persist right after the store says ``done`` (reconciled inside the
        # cycle) so a later hard kill cannot lose or invent completed ids.
        # A reopen leaves the current task in progress, so it is not history.
        if not config.dry_run:
            _persist_run_history(
                config,
                completed_task_ids=[
                    item.task_id
                    for item in result.outcomes
                    if item.verification_result != "reopened"
                ],
                prior_completed_task_ids=prior_completed_task_ids,
            )

    if result.held:
        lookup, _skipped, _dropped = _resolve_runnable_task(
            config,
            resolve_selected=resolve_selected,
            completed_task_ids=completed_task_ids,
            resume_exclude=resume_exclude,
            task_is_done=task_is_done,
            log=log,
            cycle_number=max(cycle_index, 1),
        )
        if not lookup.found:
            held_stop = _finish_if_held_cloud_tasks(
                config,
                result=result,
                lookup=lookup,
                resume_exclude=resume_exclude,
                raw_get_next_task=raw_get_next_task,
                tracker=tracker,
                prior_completed_task_ids=prior_completed_task_ids,
                log=log,
                cycle_number=max(cycle_index, 1),
            )
            if held_stop == "stop":
                return result

    tracker.mark_completed()
    if result.completed_cycles > 0 and not config.dry_run:
        completed_task_ids_run = [
            outcome.task_id
            for outcome in result.outcomes
            if outcome.verification_result != "reopened"
        ]
        _persist_run_history(
            config,
            completed_task_ids=completed_task_ids_run,
            prior_completed_task_ids=prior_completed_task_ids,
        )
    return result
