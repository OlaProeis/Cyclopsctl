"""Main implement → update cycle orchestration (task 8)."""

from __future__ import annotations

import contextvars
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from pathlib import Path

from cyclopsctl.config import (
    ConfigError,
    CyclopsctlConfig,
    DEFAULT_MEMORY_NUDGE_MIN_COMPLEXITY,
)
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
    append_iteration_section_to_implementation_prompt,
    build_fallback_implementation_prompt,
    compose_agent_prompt,
    snapshot_handover,
)
from cyclopsctl.interrupt import (
    RunInterruptController,
    RunInterruptedError,
    update_desk_run_result_context,
)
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
from cyclopsctl.routing import (
    ModelRouter,
    ModelTier,
    RoutingDecision,
    _TIER_RANK,
    legacy_score_to_tier,
    max_model_tier,
    next_higher_tier,
    normalize_model_tier,
)
from cyclopsctl.cycle_recovery import (
    _affected_task_ids,
    _invoke_run_recovery,
    _offer_exception_recovery,
    _recovery_case,
    _refresh_after_recovery,
    _reset_guard_after_recovery,
    apply_restart_context_tier,
    escalate_repeated_path_breach,
    load_and_consume_restart_context,
)
from cyclopsctl.cycle_commit import (
    REPEATED_RESTORE_THRESHOLD,
    _commit_verified_local_task,
    _done_dependency_owners_for,
    _effective_task_paths,
    _ensure_commit_baseline_before_implementation,
    _local_commit_baseline,
    _plan_local_task_commit,
    _raise_path_breach,
    _reopen_breach_owners,
    _repair_path_breach_or_abort,
    _restore_other_breaches,
    _revert_done_to_in_progress,
    _task_paths_for_commit,
    capture_run_start_porcelain,
    reset_unrestored_paths,
)
from cyclopsctl.session import CycleSession
from cyclopsctl.tui import (
    RichCycleLogger,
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
from cyclopsctl.alignment import (
    HandoverAlignmentError,
    format_alignment_mismatch_message,
    verify_handover_alignment,
)
from cyclopsctl.memory import FactsSnapshot
from cyclopsctl.runner import (
    INSTANT_FAILURE_BACKOFF_SECONDS,
    STARTUP_EXIT_CODE,
    ActivityCallback,
    AgentRunError,
    PlanUpdateCallback,
    RunFailureKind,
    SendRunResult,
    is_empty_detail_run_failure,
    retry_delay_seconds,
    should_retry_transient_failure,
    should_retry_with_composer_after_opus_failure,
    should_retry_with_fallback_model,
)
from cyclopsctl.recovery import LoopGuard, run_recovery
from cyclopsctl.sdk_bridge import active_managed_bridge, recover_managed_bridge
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.host import wait_for_memory_headroom as _wait_for_memory_headroom
from cyclopsctl.models import format_model_display_name
from cyclopsctl.state import RunStateStatus, RunStateTracker, recover_stale_running_state

CLOUD_CYCLE_MODEL_ID = "cloud"
from cyclopsctl.git_summary import (
    WorktreeFingerprint,
    capture_cycle_git_diff_summary,
    capture_git_head,
    capture_worktree_content_digest,
    capture_worktree_fingerprint,
    worktree_changed_since,
    worktree_contents_changed_since,
)
from cyclopsctl.failure_recovery import (
    append_failure_recovery_log,
    restore_introduced_paths,
)
from cyclopsctl.parallel_schedule import (
    DirtyMainCheckoutError,
    ParallelBatchIncompleteError,
    ParallelWorktreeError,
)
from cyclopsctl.path_repair import append_path_repair_log, render_path_repair_prompt
from cyclopsctl.task_commit import (
    PathBreachError,
    ReopenUncommittedOwnerError,
    TaskCommitError,
    capture_git_diff_stat_for_paths,
    capture_porcelain,
    commit_baseline_path,
    commit_staged_plan,
    delete_commit_baseline,
    delete_reopen_note,
    done_dependency_owners,
    ensure_commit_baseline,
    format_reopen_context_section,
    git_author_ident_configured,
    is_test_or_fixture_path,
    plan_task_commit,
    porcelain_omitting,
    read_commit_baseline,
    read_reopen_note,
    split_breach_owners,
    write_commit_baseline,
    write_reopen_note,
)
from cyclopsctl.cycle_verification import (
    _OrchestratorVerificationCapture,
    _collect_verify_fix_allowed_paths,
    _describe_verify_fix_failure,
    _escalate_new_verification_regression,
    _failure_ids,
    _paths_changed_between_porcelain,
    _porcelain_status_index,
    _resolve_verification_command,
    _run_orchestrator_verification,
    _run_tag_final_verification,
    _split_baseline_failures,
    _sync_known_baseline_failures,
    _sync_prior_red_signature,
    _verification_metrics_text,
    _verify_fix_diff_text,
    _verify_fix_keeps_tests,
)
from cyclopsctl.transcript_export import write_transcript_sidecar
from cyclopsctl.verification import (
    VerificationFailedError,
    VerificationResult,
    build_verification_fix_prompt,
    extract_failing_test_files,
    extract_failure_signature,
    resolve_verification_plan,
    run_verification_command,
    unique_verification_log_path,
)
from cyclopsctl.verify import (
    AiContextVerificationError,
    HandoverVerificationError,
    ImplementationHandoverViolationError,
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

_ITERATION_ATTEMPT_VERIFICATION_LABEL = "skipped"
_RECOVERY_RESUME_ACTIONS = frozenset(
    {"resolved", "widen_paths", "retry_with_fallback_model"}
)
_recovery_run: contextvars.ContextVar["_RecoveryRun | None"] = contextvars.ContextVar(
    "cyclopsctl_recovery_run",
    default=None,
)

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
    health_sample: Any | None = None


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
    completed_tasks: int = 0
    reopen_attempts: int = 0
    recovery_attempts: int = 0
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
    maintenance_runs: int = 0
    # Tasks added dynamically during this run (e.g. by gate or stuck replan).
    added_tasks: int = 0
    # Runnable task IDs still pending when the run stops on its cycle budget.
    remaining_runnable_task_ids: tuple[int, ...] = ()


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


def _stored_topic_ids(
    config: CyclopsctlConfig,
    task: NextTaskResult | None,
) -> list[str] | None:
    """Topic ids persisted on the task, or None when unset or unreadable."""
    if task is None or not config.tag:
        return None
    from cyclopsctl.tasks.models import load_task_record
    from cyclopsctl.tasks.store import TaskStore, TaskStoreError

    try:
        records = TaskStore(config.project_root).get_tasks_for_tag(config.tag)
    except TaskStoreError:
        return None
    for record in records:
        raw_id = record.get("id")
        if raw_id is None or str(raw_id) != str(task.numeric_id):
            continue
        try:
            return load_task_record(record).topics
        except ValueError:
            logger.warning(
                "task %s has an invalid topics field; omitting attached topics",
                task.numeric_id,
            )
            return None
    return None


_ATTACHED_TOPICS_HEADING = "## Attached topics"
_ATTACHED_TOPICS_NOTE = (
    "These files are already in the prompt above this handover. "
    "Do not open them during implementation."
)
_NO_TOPIC_MATCH_LINE = "No topic file matched this task."
_ATTACHED_TOPICS_SECTION_RE = re.compile(
    r"^## Attached topics\n.*?(?=^## |\Z)",
    re.MULTILINE | re.DOTALL,
)


def _topics_dir(config: CyclopsctlConfig) -> Path:
    return config.ai_context.parent / "ai-context" / "topics"


def _topic_tag(config: CyclopsctlConfig, tag: str | None = None) -> str:
    if tag:
        return tag
    if config.tag:
        return config.tag
    from cyclopsctl.tasks.store import TaskStore

    return TaskStore(config.project_root).current_tag()


def render_handover_attached_topics_section(topic_ids: list[str]) -> str:
    """Handover section listing attached topic ids, without topic bodies."""
    if topic_ids:
        body = f"{', '.join(topic_ids)}\n\n{_ATTACHED_TOPICS_NOTE}"
    else:
        body = _NO_TOPIC_MATCH_LINE
    return f"{_ATTACHED_TOPICS_HEADING}\n\n{body}\n"


_UPDATE_TOPICS_HEADING = "## Topics for this task"
_UPDATE_TOPICS_NO_ATTACHMENT_LINE = (
    "No topic was attached. You may create at most one new topic."
)
_UPDATE_TOPICS_GUIDANCE = (
    "The implementation prompt already included these files.\n"
    "- Edit `ai-context/topics/<id>.md` only to fix a sentence this task made false.\n"
    "- Create at most one new topic, and only for a stable area no current topic's "
    "paths cover.\n"
    "- A topic is not a copy of the doc you just wrote. One line may name the doc path.\n"
    "- Add a fact only for a gotcha that is not already a sentence in an attached topic.\n"
    "- Do not edit the topic index in `ai-context.md`. Cyclopsctl rewrites it after "
    "this step.\n"
    "- Do not edit Rules (DO NOT UPDATE), Implementation Phase Rules, or Update Phase "
    "Rules."
)


def render_update_topics_block(topic_ids: list[str] | None) -> str:
    """Update-phase block naming attached topic ids without topic bodies."""
    if topic_ids:
        ids_line = ", ".join(topic_ids)
    else:
        ids_line = _UPDATE_TOPICS_NO_ATTACHMENT_LINE
    return f"{_UPDATE_TOPICS_HEADING}\n\n{ids_line}\n\n{_UPDATE_TOPICS_GUIDANCE}\n"


def compose_update_phase_message(
    update_body: str,
    topic_ids: list[str] | None,
) -> str:
    """Append the update-phase topics block after the update handover text."""
    block = render_update_topics_block(topic_ids)
    body = update_body.rstrip()
    if not body:
        return block
    return f"{body}\n\n{block}"


def upsert_attached_topics_section(text: str, topic_ids: list[str]) -> str:
    """Replace the Attached topics section, or append it when missing."""
    section = render_handover_attached_topics_section(topic_ids)
    if _ATTACHED_TOPICS_SECTION_RE.search(text):
        return _ATTACHED_TOPICS_SECTION_RE.sub(section, text, count=1)
    stripped = text.rstrip("\n")
    if not stripped:
        return section
    return f"{stripped}\n\n{section}"


def _topic_ids_differ(stored: list[str] | None, resolved: list[str]) -> bool:
    if stored is None:
        return True
    return list(stored) != list(resolved)


def _load_stored_topic_ids(
    config: CyclopsctlConfig,
    task_id: int,
    tag: str,
) -> list[str] | None:
    from cyclopsctl.tasks.models import load_task_record
    from cyclopsctl.tasks.store import TaskStore

    for record in TaskStore(config.project_root).get_tasks_for_tag(tag):
        raw_id = record.get("id")
        if raw_id is None or str(raw_id) != str(task_id):
            continue
        if "topics" not in record:
            return None
        try:
            return load_task_record(record).topics
        except ValueError:
            logger.warning(
                "task %s has an invalid topics field; treating topics as unset",
                task_id,
            )
            return None
    return None


def _topic_task_fields(
    config: CyclopsctlConfig,
    task_id: int,
    tag: str,
) -> tuple[list[str], str, str, str] | None:
    try:
        detail = get_task_show_detail(config.project_root, str(task_id), tag=tag)
    except (TasksCliError, TaskStoreError):
        return None
    return (
        list(detail.paths or []),
        detail.title or "",
        detail.description or "",
        detail.details or "",
    )


def _resolve_task_topic_ids(
    config: CyclopsctlConfig,
    task_id: int,
    tag: str,
) -> list[str] | None:
    fields = _topic_task_fields(config, task_id, tag)
    if fields is None:
        return None
    paths, title, description, details = fields
    from cyclopsctl.topics import resolve_topics

    memory = config.memory
    selected, _dropped = resolve_topics(
        paths,
        title,
        description,
        details,
        _topics_dir(config),
        memory.topics_per_task,
        memory.topic_max_chars,
        memory.topics_max_chars,
        task_id=str(task_id),
    )
    return selected


def _write_attached_topics_section(
    config: CyclopsctlConfig,
    topic_ids: list[str],
) -> None:
    path = config.current_handover
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    updated = upsert_attached_topics_section(text, topic_ids)
    if updated != text:
        path.write_text(updated, encoding="utf-8", newline="\n")


def _stamp_topics_on_handover(
    config: CyclopsctlConfig,
    task_id: int,
    *,
    tag: str | None = None,
) -> None:
    """Resolve topics for ``task_id``, store them, and append the handover section."""
    if task_id <= 0:
        return
    active = _topic_tag(config, tag)
    selected = _resolve_task_topic_ids(config, task_id, active)
    if selected is None:
        return
    from cyclopsctl.tasks.store import assign_task_topics

    assign_task_topics(config.project_root, task_id, selected, tag=active)
    _write_attached_topics_section(config, selected)


def _refresh_attached_topics_before_snapshot(
    config: CyclopsctlConfig,
    task: NextTaskResult,
) -> None:
    """Re-resolve topics after alignment and before the guard snapshot."""
    active = _topic_tag(config)
    selected = _resolve_task_topic_ids(config, task.numeric_id, active)
    if selected is None:
        return
    stored = _load_stored_topic_ids(config, task.numeric_id, active)
    if not _topic_ids_differ(stored, selected):
        return
    from cyclopsctl.tasks.store import assign_task_topics

    assign_task_topics(config.project_root, task.numeric_id, selected, tag=active)
    _write_attached_topics_section(config, selected)


def _refresh_topic_index(config: CyclopsctlConfig) -> None:
    from cyclopsctl.topics import rewrite_topic_index_file

    rewrite_topic_index_file(config.ai_context, _topics_dir(config))


def _write_task_handover(
    config: CyclopsctlConfig,
    *,
    get_next_task_fn: GetNextTaskFn,
    exclude_task_ids: set[int] | None = None,
    tag: str | None = None,
    hold_fallback_task_ids: Sequence[int] | None = None,
) -> tuple[str, int | None]:
    """Write the next handover, then persist and append attached topics."""
    from cyclopsctl.bootstrap import write_next_handover
    from cyclopsctl.prompt import HandoverTestBudget

    active = config.tag if tag is None else tag
    text, task_id = write_next_handover(
        project_root=config.project_root,
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        tag=active,
        get_next_task_fn=get_next_task_fn,
        show_task_fn=get_task_show_detail,
        exclude_task_ids=exclude_task_ids,
        hold_fallback_task_ids=hold_fallback_task_ids,
        test_budget=HandoverTestBudget.from_configs(
            config.budget, config.resources, config.verification
        ),
    )
    if task_id:
        _stamp_topics_on_handover(config, task_id, tag=active)
    return text, task_id


def _agent_prompt(
    config: CyclopsctlConfig,
    body: str,
    *,
    attach_ai_context: bool = True,
    task: NextTaskResult | None = None,
) -> str:
    from cyclopsctl.memory import facts_section_for_task

    facts_section = ""
    topic_ids: list[str] | None = None
    if attach_ai_context:
        topic_ids = _stored_topic_ids(config, task)
        facts_section = facts_section_for_task(
            config.project_root,
            tag=config.tag,
            task=task,
            show_task_fn=get_task_show_detail,
            attached_topic_ids=list(topic_ids or []),
        )
    composed, _attachment = compose_agent_prompt(
        body,
        config.ai_context,
        require_ai_context=config.require_ai_context,
        max_chars=config.ai_context_max_chars,
        attach_ai_context=attach_ai_context,
        facts_section=facts_section,
        topic_ids=topic_ids,
    )
    return composed


def _default_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _remaining_runnable_task_ids(
    config: CyclopsctlConfig,
    *,
    list_pending_fn: ListPendingTasksFn,
) -> tuple[int, ...]:
    """Return sorted remaining runnable task IDs after a cycle-capped stop."""
    try:
        pending_tasks = list_pending_fn(config.project_root, tag=config.tag)
    except Exception:
        return ()
    ids: set[int] = set()
    for task in pending_tasks:
        numeric = getattr(task, "numeric_id", None)
        if isinstance(numeric, int) and not isinstance(numeric, bool):
            ids.add(numeric)
    return tuple(sorted(ids))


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
_CROSS_PROVIDER_FALLBACK_MAX_SWITCHES = 2
_PARTIAL_WORK_FALLBACK_RESUME_NOTE = (
    "Previous model ({failed_model_id}) was refused by its provider mid-task. "
    "Inspect the partial edits already in the working tree and finish the "
    "remaining work for this task without redoing completed parts."
)


def _recovery_model_fallback_resume_note(
    *,
    diagnosis: str,
    failed_model_id: str,
    fallback_model_id: str,
) -> str:
    parts: list[str] = []
    text = diagnosis.strip()
    if text:
        parts.append(f"Recovery diagnosis: {text}")
    parts.append(
        f"The previous model ({failed_model_id}) failed for provider or "
        f"model-specific reasons. Cyclopsctl is retrying on {fallback_model_id}. "
        "Inspect existing working-tree edits and finish this task without "
        "redoing completed work."
    )
    return "\n\n".join(parts)


def _recovery_fallback_target_task_id(
    outcome: Any,
    affected_task_ids: Sequence[int],
) -> int | None:
    target = getattr(outcome, "target_task_id", None)
    if target is not None:
        return int(target)
    if len(affected_task_ids) == 1:
        return int(affected_task_ids[0])
    return None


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


def _append_iteration_context_to_implementation_prompt(
    config: CyclopsctlConfig,
    body: str,
    *,
    lookup: NextTaskLookup,
    task_attempt: int,
) -> str:
    """Add ``## Iteration`` when the selected task is an attempt round."""
    from cyclopsctl.iteration_objectives import load_objective, resolve_objectives_path

    tag = _iteration_tag(config, lookup) or config.tag
    objective = load_objective(resolve_objectives_path(config.project_root), tag)
    if objective is None:
        return body
    return append_iteration_section_to_implementation_prompt(
        body,
        objective=objective,
        attempt=task_attempt,
    )


def _merge_implementation_resume_notes(
    resume_note: str | None,
    fallback_resume_note: str | None,
) -> str | None:
    parts = [p.rstrip() for p in (fallback_resume_note, resume_note) if p]
    if not parts:
        return None
    return "\n\n".join(parts)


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
    excluded_models: set[str] | None = None,
    fallback_resume_note: str | None = None,
    task_attempt: int | None = None,
    escalated_tier_by_task: Mapping[int, ModelTier] | None = None,
) -> tuple[CycleSession, SendRunResult, RoutingDecision]:
    """
    Run the implementation prompt; retry once with Composer after Opus billing errors.
    """
    task_id = lookup.task.numeric_id if lookup.task is not None else 0
    tried_models: set[str] = set(excluded_models or ())
    current_routing = routing
    if current_routing.model.id in tried_models:
        next_model = model_router.next_fallback_model(
            current_routing.model.id,
            excluded_model_ids=tried_models,
        )
        if next_model is None:
            raise RuntimeError(
                f"No cross-provider fallback model remains for task {task_id} "
                f"after excluding {sorted(tried_models)}"
            )
        current_routing = replace(current_routing, model=next_model)

    worktree_at_impl_start = capture_worktree_fingerprint(config.project_root)
    active_resume_note = _merge_implementation_resume_notes(
        resume_note,
        fallback_resume_note,
    )
    opus_attempt = 0
    fallback_switches = 0

    while True:
        opus_attempt += 1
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
                if active_resume_note:
                    impl_body = f"{active_resume_note.rstrip()}\n\n{impl_body}"
                if task_attempt is not None:
                    impl_body = _append_iteration_context_to_implementation_prompt(
                        config,
                        impl_body,
                        lookup=lookup,
                        task_attempt=task_attempt,
                    )
                reopen_note = read_reopen_note(
                    config.project_root,
                    _resolve_active_tag(config),
                    task_id,
                )
                if reopen_note:
                    section = format_reopen_context_section(reopen_note)
                    if section:
                        impl_body = f"{impl_body.rstrip()}\n\n{section}\n"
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
                opus_attempt < _IMPLEMENTATION_OPUS_FALLBACK_ATTEMPTS
                and (current_routing.used_premium or current_routing.used_neon)
                and should_retry_with_composer_after_opus_failure(impl_exc)
            ):
                premium_label = (
                    "Fable"
                    if current_routing.used_fable
                    else "Neon"
                    if current_routing.used_neon
                    else "Opus"
                )
                failed_model_id = current_routing.model.id
                if current_routing.used_neon:
                    model_router.disable_neon_runtime()
                else:
                    model_router.disable_premium_runtime()
                current_routing = _route_for_task(
                    model_router, task_id, escalated_tier_by_task
                )
                log.log_warning(
                    f"{premium_label} agent run failed (billing or credits); "
                    f"retrying implementation with {current_routing.model.id}",
                    cycle_number=cycle_number,
                    attempt=opus_attempt,
                    task_id=task_id,
                    failed_model_id=failed_model_id,
                    fallback_model_id=current_routing.model.id,
                    error=str(impl_exc),
                    result_detail=impl_exc.result_detail,
                    agent_id=impl_exc.agent_id,
                    run_id=impl_exc.run_id,
                )
                _record_runtime_fact(
                    config,
                    task_id=task_id,
                    text=(
                        f"Task {task_id}: {premium_label} ({failed_model_id}) was unavailable "
                        f"(billing/credits); cyclopsctl fell back to {current_routing.model.id} "
                        "for high-complexity tasks until credits are restored."
                    ),
                    extra_tags=("routing",),
                )
                continue
            if (
                should_retry_with_fallback_model(impl_exc)
                and fallback_switches < _CROSS_PROVIDER_FALLBACK_MAX_SWITCHES
            ):
                refused_model_id = current_routing.model.id
                tried_models.add(refused_model_id)
                next_model = model_router.next_fallback_model(
                    refused_model_id,
                    excluded_model_ids=tried_models,
                )
                if next_model is None:
                    raise impl_exc
                log.log_warning(
                    "Provider refused implementation content; switching to a "
                    "cross-provider fallback model",
                    cycle_number=cycle_number,
                    task_id=task_id,
                    refused_model_id=refused_model_id,
                    fallback_model_id=next_model.id,
                    bridge_error_code=impl_exc.bridge_error_code,
                )
                _record_runtime_fact(
                    config,
                    task_id=task_id,
                    text=(
                        f"Task {task_id}: {refused_model_id} refused the implementation "
                        f"request; cyclopsctl retried on {next_model.id}."
                    ),
                    extra_tags=("routing",),
                )
                if worktree_changed_since(config.project_root, worktree_at_impl_start):
                    partial_note = _PARTIAL_WORK_FALLBACK_RESUME_NOTE.format(
                        failed_model_id=refused_model_id,
                    )
                    active_resume_note = (
                        f"{partial_note}\n\n{active_resume_note}"
                        if active_resume_note
                        else partial_note
                    )
                current_routing = replace(current_routing, model=next_model)
                fallback_switches += 1
                continue
            raise impl_exc

        assert impl is not None
        return session, impl, current_routing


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


def _route_for_task(
    model_router: ModelRouter,
    task_id: int,
    escalated_tier_by_task: Mapping[int, ModelTier] | None,
) -> RoutingDecision:
    min_tier = escalated_tier_by_task.get(task_id) if escalated_tier_by_task else None
    return model_router.route(task_id, min_tier=min_tier)


def _escalate_task_tier(
    task_id: int,
    *,
    current_tier: ModelTier | None,
    escalated_tiers: dict[int, ModelTier],
    config: CyclopsctlConfig,
    log: CycleLogger,
    reason: str,
    cycle_number: int,
) -> ModelTier | None:
    if config.routing is not None and not config.routing.escalate_on_failure:
        return None
    base = max_model_tier(current_tier or "low", escalated_tiers.get(task_id))
    assert base is not None
    promoted = next_higher_tier(base)
    if promoted is None:
        return None
    escalated_tiers[task_id] = promoted
    log.log_warning(
        f"Task {task_id}: escalating model tier from {base} to {promoted} ({reason})",
        cycle_number=cycle_number,
        task_id=task_id,
        previous_tier=base,
        escalated_tier=promoted,
        reason=reason,
    )
    _record_runtime_fact(
        config,
        task_id=task_id,
        text=(
            f"Task {task_id}: cyclopsctl escalated the model tier from {base} to "
            f"{promoted} ({reason})."
        ),
        extra_tags=("routing",),
    )
    return promoted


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


def _memory_nudge_threshold_met(
    config: CyclopsctlConfig,
    *,
    complexity_score: int | None,
    model_tier: str | None = None,
) -> bool:
    """True when the task is complex enough to warrant a same-agent fact nudge."""
    explicit_model_tier = model_tier is not None
    effective_tier: ModelTier | None = None
    if model_tier is not None:
        try:
            effective_tier = normalize_model_tier(model_tier, label="model_tier")
        except ValueError:
            effective_tier = None
    if effective_tier is None and complexity_score is not None:
        effective_tier = legacy_score_to_tier(complexity_score)

    min_tier = normalize_model_tier(
        config.memory.nudge_min_tier,
        label="memory.nudge_min_tier",
    )

    if effective_tier is not None and (
        config.memory.nudge_min_complexity == DEFAULT_MEMORY_NUDGE_MIN_COMPLEXITY
        or explicit_model_tier
    ):
        return _TIER_RANK[effective_tier] >= _TIER_RANK[min_tier]

    if (
        complexity_score is not None
        and config.memory.nudge_min_complexity != DEFAULT_MEMORY_NUDGE_MIN_COMPLEXITY
    ):
        return complexity_score >= config.memory.nudge_min_complexity

    if effective_tier is not None:
        return _TIER_RANK[effective_tier] >= _TIER_RANK[min_tier]
    return False


def _maybe_nudge_for_facts(
    config: CyclopsctlConfig,
    *,
    session: CycleSession,
    cycle_number: int,
    task: NextTaskResult,
    complexity_score: int | None,
    model_tier: str | None = None,
    pre_facts: FactsSnapshot,
    log: CycleLogger,
) -> None:
    """Ask the same agent for facts when the update phase stored none.

    Uses ``memory.nudge_min_tier`` when tier routing is available; falls back to
    ``memory.nudge_min_complexity`` only when the operator customized that threshold.
    """
    if not config.memory.nudge:
        return
    if not _memory_nudge_threshold_met(
        config,
        complexity_score=complexity_score,
        model_tier=model_tier,
    ):
        return
    score = complexity_score if complexity_score is not None else task.complexity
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


def _build_cycle_health_sample(
    *,
    cycle_number: int,
    task_id: int,
    capture: _OrchestratorVerificationCapture,
    commit_skipped_red: bool,
) -> Any | None:
    if not capture.active or capture.final_result is None:
        return None
    from cyclopsctl.maintenance import CycleVerificationSample, parse_verification_metrics

    result = capture.final_result
    metrics = parse_verification_metrics(_verification_metrics_text(result))
    return CycleVerificationSample(
        cycle_number=cycle_number,
        task_id=task_id,
        passed=result.passed,
        timed_out=result.timed_out,
        initial_duration_seconds=capture.initial_duration_seconds,
        suite_runs=capture.suite_runs,
        flake_recovered=capture.flake_recovered,
        commit_skipped_red=commit_skipped_red,
        metrics=metrics,
        log_path=result.log_path,
    )


def _with_health_sample(
    outcome: CycleOutcome,
    sample: Any | None,
) -> CycleOutcome:
    if sample is None:
        return outcome
    return replace(outcome, health_sample=sample)


def _should_record_cycle_health_sample(
    config: CyclopsctlConfig,
    outcome: CycleOutcome,
) -> bool:
    if config.dry_run or outcome.model_id == CLOUD_CYCLE_MODEL_ID:
        return False
    if outcome.verification_result in {
        "reopened",
        _ITERATION_ATTEMPT_VERIFICATION_LABEL,
    }:
        return False
    return outcome.health_sample is not None


def _finish_iteration_attempt_cycle(
    config: CyclopsctlConfig,
    *,
    selected_task: NextTaskResult,
    session: CycleSession,
    impl: SendRunResult,
    routing: RoutingDecision,
    started_at: datetime,
    cycle_number: int,
    handover_relaxed: bool,
    git_start_head: str | None,
    iteration_state: dict[str, Any] | None,
    get_task_by_id_fn: GetTaskByIdFn,
    raw_get_next_task: GetNextTaskFn,
    resume_exclude: set[int],
    list_pending_fn: ListPendingTasksFn | None,
    log: CycleLogger,
    state_tracker: RunStateTracker | None,
    interrupt: RunInterruptController | None,
) -> CycleOutcome:
    """After attempt implementation: mark done, advance iteration, skip verify/update/commit."""
    from cyclopsctl.memory import capture_facts_snapshot, facts_path, verify_facts_after_update

    _reconcile_task_status_after_update(
        config,
        task=selected_task,
        get_task_by_id_fn=get_task_by_id_fn,
        log=log,
        cycle_number=cycle_number,
    )

    pre_handover = capture_pre_update_snapshot(
        config.current_handover,
        allow_missing=handover_relaxed,
    )
    pre_ai_context = capture_ai_context_snapshot(
        config.ai_context,
        allow_missing=not config.require_ai_context,
    )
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

    write_exclude = set(resume_exclude)
    write_exclude.add(selected_task.numeric_id)
    iteration_finished = _advance_after_attempt_success(
        config,
        task=selected_task,
        iteration_state=iteration_state,
        log=log,
        cycle_number=cycle_number,
    )
    if iteration_finished:
        written_task_id = 0
        log.log_warning(
            "Wrote iteration finish handover",
            cycle_number=cycle_number,
            next_task_id=0,
            handover_path=config.current_handover,
        )
    else:
        _handover_text, written_task_id = _write_task_handover(
            config,
            get_next_task_fn=raw_get_next_task,
            exclude_task_ids=write_exclude or None,
        )
        log.log_warning(
            "Wrote next handover from tasks next",
            cycle_number=cycle_number,
            next_task_id=written_task_id,
            handover_path=config.current_handover,
        )
    if written_task_id is None and list_pending_fn is not None:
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
            last_event="iteration attempt finished",
            task_id=selected_task.numeric_id,
            task_title=selected_task.title,
            agent_id=impl.agent_id,
            run_id=impl.run_id,
        )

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
        model_id=format_model_display_name(routing.model),
        agent_id=impl.agent_id,
        impl_run_id=impl.run_id,
        impl_status=impl.status,
        update_run_id="",
        update_status=_ITERATION_ATTEMPT_VERIFICATION_LABEL,
        handover_before_task_id=pre_handover.snapshot.task_id,
        handover_after_task_id=after.task_id,
        handover_before_hash=pre_handover.snapshot.content_hash,
        handover_after_hash=after.content_hash,
        verification_result=_ITERATION_ATTEMPT_VERIFICATION_LABEL,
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
        model_id=format_model_display_name(routing.model),
        agent_id=impl.agent_id,
        impl_run_id=impl.run_id,
        update_run_id="",
        verification_result=_ITERATION_ATTEMPT_VERIFICATION_LABEL,
        duration_seconds=duration_seconds,
        git_diff_summary=git_diff_summary,
    )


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
    iteration_state: dict[str, Any] | None = None,
    uncommitted_completions: set[int] | None = None,
    excluded_models: set[str] | None = None,
    fallback_resume_note: str | None = None,
    verification_baseline: dict[str, str | None] | None = None,
    known_baseline_failures: set[str] | None = None,
    escalated_tier_by_task: dict[int, ModelTier] | None = None,
    verification_tier_state: dict[str, int] | None = None,
    run_start_porcelain: str = "",
    consecutive_restored_paths: dict[str, int] | None = None,
    cycle_restored_paths: set[str] | None = None,
) -> CycleOutcome:
    """Execute one implement → update → verify cycle."""
    started_at = datetime.now(timezone.utc)
    verification_capture = _OrchestratorVerificationCapture()

    if not lookup.found or lookup.task is None:
        raise RuntimeError("empty queue should be handled before _run_single_cycle")
    # A stop requested during a previous attempt's backoff must not start a
    # new agent.
    _raise_if_interrupted(interrupt, cycle_number=cycle_number, phase="start")

    selected_task = lookup.task
    assert selected_task is not None
    task_attempt = _task_attempt_number(config, selected_task.numeric_id)
    routing = _route_for_task(
        model_router, selected_task.numeric_id, escalated_tier_by_task
    )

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

    _refresh_attached_topics_before_snapshot(config, selected_task)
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
        model_id=format_model_display_name(routing.model),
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
            model_id=format_model_display_name(routing.model),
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
            model_id=format_model_display_name(routing.model),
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
            model_id=format_model_display_name(routing.model),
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
    if task_attempt is None:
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
            excluded_models=excluded_models,
            fallback_resume_note=fallback_resume_note,
            task_attempt=task_attempt,
            escalated_tier_by_task=escalated_tier_by_task,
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
        delete_reopen_note(
            config.project_root,
            _resolve_active_tag(config),
            selected_task.numeric_id,
        )

        if task_attempt is not None:
            return _finish_iteration_attempt_cycle(
                config,
                selected_task=selected_task,
                session=session,
                impl=impl,
                routing=routing,
                started_at=started_at,
                cycle_number=cycle_number,
                handover_relaxed=handover_relaxed,
                git_start_head=git_start_head,
                iteration_state=iteration_state,
                get_task_by_id_fn=get_task_by_id_fn,
                raw_get_next_task=raw_get_next_task,
                resume_exclude=resume_exclude,
                list_pending_fn=list_pending_fn,
                log=log,
                state_tracker=state_tracker,
                interrupt=interrupt,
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
            uncommitted_completions=uncommitted_completions,
            model_router=model_router,
            escalated_tier_by_task=escalated_tier_by_task,
            run_start_porcelain=run_start_porcelain,
            consecutive_restored_paths=consecutive_restored_paths,
            cycle_restored_paths=cycle_restored_paths,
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
                model_id=format_model_display_name(routing.model),
                agent_id=impl.agent_id,
                impl_run_id=impl.run_id,
                update_run_id="",
                verification_result="reopened",
                duration_seconds=max(0.0, (completed_at - started_at).total_seconds()),
            )
        verify_fix_allowed_paths: list[str] = []
        verification_result = _run_orchestrator_verification(
            config,
            session=session,
            task=selected_task,
            cycle_number=cycle_number,
            impl=impl,
            log=log,
            interrupt=interrupt,
            state_tracker=state_tracker,
            verification_baseline=verification_baseline,
            known_baseline_failures=known_baseline_failures,
            verify_fix_allowed_paths=verify_fix_allowed_paths,
            verification_capture=verification_capture,
            verification_tier_state=verification_tier_state,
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
            update_body = compose_update_phase_message(
                config.update_handover_text(),
                _stored_topic_ids(config, selected_task),
            )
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
            _refresh_topic_index(config)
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
                    model_tier=routing.model_tier,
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

        repair_action = _repair_path_breach_or_abort(
            config,
            task=selected_task,
            session=session,
            log=log,
            cycle_number=cycle_number,
            get_task_by_id_fn=get_task_by_id_fn,
            allow_repair=False,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            uncommitted_completions=uncommitted_completions,
            extra_allowed_paths=verify_fix_allowed_paths,
            model_router=model_router,
            escalated_tier_by_task=escalated_tier_by_task,
            run_start_porcelain=run_start_porcelain,
            consecutive_restored_paths=consecutive_restored_paths,
            cycle_restored_paths=cycle_restored_paths,
        )
        if repair_action == "reopened":
            completed_at = datetime.now(timezone.utc)
            return CycleOutcome(
                cycle_number=cycle_number,
                task_id=selected_task.numeric_id,
                task_title=selected_task.title,
                model_id=format_model_display_name(routing.model),
                agent_id=impl.agent_id,
                impl_run_id=impl.run_id,
                update_run_id=update.run_id,
                verification_result="reopened",
                duration_seconds=max(0.0, (completed_at - started_at).total_seconds()),
            )
        committed = _commit_verified_local_task(
            config,
            task=selected_task,
            verification_result=verification_result,
            get_task_by_id_fn=get_task_by_id_fn,
            log=log,
            cycle_number=cycle_number,
            extra_allowed_paths=verify_fix_allowed_paths,
            run_start_porcelain=run_start_porcelain,
        )
        if uncommitted_completions is not None:
            if committed:
                uncommitted_completions.discard(selected_task.numeric_id)
            else:
                uncommitted_completions.add(selected_task.numeric_id)

        _reconcile_task_status_after_update(
            config,
            task=selected_task,
            get_task_by_id_fn=get_task_by_id_fn,
            log=log,
            cycle_number=cycle_number,
        )

        # The task that just finished is never a valid "next" task, even when
        # its status write failed or handover-only mode has no task store.
        write_exclude = set(resume_exclude)
        write_exclude.add(selected_task.numeric_id)
        iteration_finished = _advance_after_attempt_success(
            config,
            task=selected_task,
            iteration_state=iteration_state,
            log=log,
            cycle_number=cycle_number,
        )
        if iteration_finished:
            written_task_id = 0
            log.log_warning(
                "Wrote iteration finish handover",
                cycle_number=cycle_number,
                next_task_id=0,
                handover_path=config.current_handover,
            )
        else:
            _handover_text, written_task_id = _write_task_handover(
                config,
                get_next_task_fn=raw_get_next_task,
                exclude_task_ids=write_exclude or None,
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
        model_id=format_model_display_name(routing.model),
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
    commit_skipped_red = (
        verification_result is not None
        and not verification_result.passed
        and not committed
    )
    health_sample = _build_cycle_health_sample(
        cycle_number=cycle_number,
        task_id=selected_task.numeric_id,
        capture=verification_capture,
        commit_skipped_red=commit_skipped_red,
    )

    return _with_health_sample(
        CycleOutcome(
            cycle_number=cycle_number,
            task_id=selected_task.numeric_id,
            task_title=selected_task.title,
            model_id=format_model_display_name(routing.model),
            agent_id=impl.agent_id,
            impl_run_id=impl.run_id,
            update_run_id=update.run_id,
            verification_result="passed",
            duration_seconds=duration_seconds,
            git_diff_summary=git_diff_summary,
        ),
        health_sample,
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
    iteration_state: dict[str, Any] | None = None,
    uncommitted_completions: set[int] | None = None,
    excluded_models: set[str] | None = None,
    fallback_resume_note: str | None = None,
    verification_baseline: dict[str, str | None] | None = None,
    known_baseline_failures: set[str] | None = None,
    escalated_tier_by_task: dict[int, ModelTier] | None = None,
    verification_tier_state: dict[str, int] | None = None,
    run_start_porcelain: str = "",
    consecutive_restored_paths: dict[str, int] | None = None,
    cycle_restored_paths: set[str] | None = None,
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
                iteration_state=iteration_state,
                uncommitted_completions=uncommitted_completions,
                excluded_models=excluded_models,
                fallback_resume_note=fallback_resume_note,
                verification_baseline=verification_baseline,
                known_baseline_failures=known_baseline_failures,
                escalated_tier_by_task=escalated_tier_by_task,
                verification_tier_state=verification_tier_state,
                run_start_porcelain=run_start_porcelain,
                consecutive_restored_paths=consecutive_restored_paths,
                cycle_restored_paths=cycle_restored_paths,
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


def _recover_dirty_main_checkout(
    config: CyclopsctlConfig,
    *,
    task_ids: tuple[int, ...],
    paths: tuple[str, ...],
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    cycle_number: int,
    completed_cycles: int = 0,
    escalated_tier_by_task: Mapping[int, ModelTier] | None = None,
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
        routing = _route_for_task(model_router, task_ids[0], escalated_tier_by_task)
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
            setting_sources=None,
        )
        log.begin_clean_main_dashboard(
            cycle_number,
            config.cycles,
            completed_cycles,
            list(task_ids),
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
    log: CycleLogger,
    escalated_tier_by_task: Mapping[int, ModelTier] | None = None,
) -> str:
    """Resume one in-progress parallel record, or return ``none`` / ``main``.

    ``max_agents`` 1 never resumes a worktree. The record is removed and the
    caller runs the task on the main checkout.
    """
    from cyclopsctl.parallel_schedule import release_parallel_record, resume_parallel_record
    from cyclopsctl.prompt import HandoverTestBudget

    if config.dry_run:
        return "none"
    if config.parallel.max_agents <= 1:
        if release_parallel_record(config.project_root, config.tag or "", task_id):
            log.log_warning(
                "max_agents is 1; not resuming the parallel worktree",
                cycle_number=cycle_number,
                task_id=task_id,
            )
        return "none"

    verification = config.verification
    command = _resolve_verification_command(config) if verification.due(cycle_number) else None
    budget = HandoverTestBudget.from_configs(
        config.budget,
        config.resources,
        verification,
    )
    member_sinks = parallel_member_sinks_for_logger(log)

    def start_agent(member_id: int, worktree: Path):
        from cyclopsctl.parallel_schedule import compose_parallel_worktree_implementation_prompt

        routing = _route_for_task(model_router, member_id, escalated_tier_by_task)
        session = make_session(
            model=routing.model,
            project_root=worktree,
            on_activity=member_sinks.activity_for(member_id),
            on_plan_update=member_sinks.plan_for(member_id),
        )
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
                if session.agent_id is None:
                    session.start_verify_fix(fix_prompt)
                else:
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
            escalated_tier_by_task=escalated_tier_by_task,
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
    escalated_tier_by_task: Mapping[int, ModelTier] | None = None,
) -> None:
    """Run the update prompt on a new main-checkout agent.

    The implementation agent lived in a worktree and is already closed.
    ``run_update`` requires that same session, so this starts an update agent.
    """
    routing = _route_for_task(model_router, task_id, escalated_tier_by_task)
    session = make_session(model=routing.model, project_root=config.project_root)
    try:
        session.start_update(_agent_prompt(config, prompt, attach_ai_context=False))
    finally:
        session.close()


class ParallelMemberSinks:
    """Cached per-task activity and plan callbacks for parallel worktree agents."""

    def __init__(self, log: CycleLogger | None) -> None:
        self._log = log
        self._activity: dict[int, ActivityCallback | None] = {}
        self._plan: dict[int, PlanUpdateCallback | None] = {}

    def activity_for(self, task_id: int) -> ActivityCallback | None:
        key = int(task_id)
        if key not in self._activity:
            self._activity[key] = _member_activity_callback(self._log, key)
        return self._activity[key]

    def plan_for(self, task_id: int) -> PlanUpdateCallback | None:
        key = int(task_id)
        if key not in self._plan:
            self._plan[key] = _member_plan_callback(self._log, key)
        return self._plan[key]


def parallel_member_sinks_for_logger(log: CycleLogger | None) -> ParallelMemberSinks:
    """Return per-member sinks that write only into split panes while the batch runs."""
    return ParallelMemberSinks(log)


def _member_activity_callback(
    log: CycleLogger | None,
    task_id: int,
) -> ActivityCallback | None:
    if not isinstance(log, RichCycleLogger):
        return None

    def emit(line: str) -> None:
        log.state.append_member_activity(task_id, line)
        log._maybe_refresh_activity()

    return emit


def _member_plan_callback(
    log: CycleLogger | None,
    task_id: int,
) -> PlanUpdateCallback | None:
    if not isinstance(log, RichCycleLogger):
        return None

    def apply(todos: Sequence[Mapping[str, Any]], merge: bool) -> None:
        log.state.set_member_plan(task_id, todos, merge=merge)
        log._maybe_refresh_activity()

    return apply


def _parallel_batch_dashboard_members(
    config: CyclopsctlConfig,
    task_ids: Sequence[int],
    model_router: ModelRouter,
    *,
    escalated_tier_by_task: Mapping[int, ModelTier] | None = None,
) -> list[dict[str, Any]]:
    members: list[dict[str, Any]] = []
    for task_id in task_ids:
        lookup = get_task_by_id(
            config.project_root,
            str(task_id),
            tag=config.tag,
        )
        title = f"Task {task_id}"
        if lookup.found and lookup.task is not None:
            title = lookup.task.title
        routing = _route_for_task(model_router, task_id, escalated_tier_by_task)
        members.append(
            {
                "id": task_id,
                "title": title,
                "model": format_model_display_name(routing.model),
            }
        )
    return members


def _parallel_batch_on_phase(
    log: CycleLogger,
    *,
    dry_run: bool,
    task_ids: Sequence[int],
) -> Callable[[str, str, str], None] | None:
    """Return a batch phase hook for split-dashboard runs, or ``None`` when omitted."""
    if dry_run or len(task_ids) < 2:
        return None

    def _on_phase(task_id: str, phase: str, detail: str) -> None:
        log.note_parallel_phase(int(task_id), phase, detail)

    return _on_phase


def _parallel_dashboard_brackets_batch(
    log: CycleLogger,
    *,
    dry_run: bool,
    task_ids: Sequence[int],
    cycle_number: int,
    total_cycles: int,
    completed_cycles: int,
    members: Sequence[Mapping[str, Any]],
    queue_snapshot: TaskQueueSnapshot | None,
    verification_due: bool,
    run_batch: Callable[[], None],
) -> None:
    """Open the split dashboard around ``run_parallel_worktree_batch`` when eligible."""
    if dry_run or len(task_ids) < 2:
        run_batch()
        return
    log.begin_parallel_dashboard(
        cycle_number,
        total_cycles,
        completed_cycles,
        members,
        queue_snapshot,
        verification_due,
    )
    try:
        run_batch()
    finally:
        log.end_parallel_dashboard()


def _run_parallel_worktree_batch(
    config: CyclopsctlConfig,
    *,
    task_ids: tuple[int, ...],
    cycle_number: int,
    completed_cycles: int,
    queue_snapshot: TaskQueueSnapshot,
    model_router: ModelRouter,
    make_session: Callable[..., CycleSession],
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    escalated_tier_by_task: Mapping[int, ModelTier] | None = None,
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
    member_sinks = parallel_member_sinks_for_logger(log)

    def start_agent(task_id: int, worktree: Path):
        routing = _route_for_task(model_router, task_id, escalated_tier_by_task)
        session = make_session(
            model=routing.model,
            project_root=worktree,
            on_activity=member_sinks.activity_for(task_id),
            on_plan_update=member_sinks.plan_for(task_id),
        )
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
                if session.agent_id is None:
                    session.start_verify_fix(fix_prompt)
                else:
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
    verification_due = verification.due(cycle_number)
    members = _parallel_batch_dashboard_members(
        config,
        task_ids,
        model_router,
        escalated_tier_by_task=escalated_tier_by_task,
    )
    on_phase = _parallel_batch_on_phase(
        log,
        dry_run=config.dry_run,
        task_ids=task_ids,
    )

    def _run_agents_batch() -> None:
        run_parallel_worktree_batch(
            project_root=config.project_root,
            tag=config.tag or "",
            task_ids=task_ids,
            cycle_number=cycle_number,
            command=command,
            on_failure=verification.on_failure,
            start_agent=start_agent,
            verification_due=verification_due,
            max_fix_attempts=verification.max_fix_attempts,
            timeout_seconds=verification.timeout_seconds,
            max_memory_bytes=config.resources.max_memory_bytes,
            max_process_memory_bytes=config.resources.max_process_memory_bytes,
            stop_requested=(
                (lambda: interrupt.stop_requested) if interrupt is not None else None
            ),
            task_paths_for=_task_paths_for,
            on_phase=on_phase,
        )

    _parallel_dashboard_brackets_batch(
        log,
        dry_run=config.dry_run,
        task_ids=task_ids,
        cycle_number=cycle_number,
        total_cycles=config.cycles,
        completed_cycles=completed_cycles,
        members=members,
        queue_snapshot=queue_snapshot,
        verification_due=verification_due,
        run_batch=_run_agents_batch,
    )
    land_ready_worktrees(
        project_root=config.project_root,
        tag=config.tag or "",
        task_ids=task_ids,
        task_paths_for=_task_paths_for,
        on_phase=on_phase,
    )

    def _update_on_main(task_id: int, prompt: str) -> None:
        _run_parallel_main_update(
            config,
            task_id=task_id,
            prompt=prompt,
            model_router=model_router,
            make_session=make_session,
            escalated_tier_by_task=escalated_tier_by_task,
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
        on_phase=on_phase,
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
_MAX_ITERATION_SPINS = 8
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
    write_exclude = set(exclude_task_ids)
    write_exclude.add(task.numeric_id)
    _write_task_handover(
        config,
        get_next_task_fn=get_next_task_fn,
        exclude_task_ids=write_exclude or None,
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
    from cyclopsctl.tasks.backend import CloudBriefInjection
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
            brief_injection=CloudBriefInjection(
                ai_context_path=config.ai_context,
                ai_context_max_chars=config.ai_context_max_chars,
                memory=config.memory,
            ),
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
    _write_task_handover(
        config,
        get_next_task_fn=get_next_task_fn,
        exclude_task_ids=exclude_task_ids or None,
        tag=tag,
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


def _task_attempt_number(config: CyclopsctlConfig, task_id: int) -> int | None:
    """Stored ``attempt`` for a task, or ``None`` when it is scaffold work."""
    record = _load_task_record(config, task_id)
    if record is None:
        return None
    raw = record.get("attempt")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


def _scored_loop_continues(
    config: CyclopsctlConfig,
    iteration_state: dict[str, Any],
) -> bool:
    """True when the scaffold is done and the objective is still open.

    Attempt work after the ``--cycles`` budget follows the objective caps.
    A barren idle, a dry run, and a finished objective stay on the budget.
    """
    if config.dry_run or iteration_state.get("finished") or iteration_state.get("barren"):
        return False
    tag = _iteration_tag(config)
    if not tag:
        return False
    from cyclopsctl.iteration import objective_is_open, unfinished_scaffold

    try:
        open_objective = objective_is_open(config.project_root, tag)
    except Exception:
        return False
    if not open_objective:
        return False
    return not unfinished_scaffold(config.project_root, tag)


def _raise_if_iteration_objective_missing(
    config: CyclopsctlConfig,
    tag: str | None = None,
) -> None:
    """Fail when a stored yes left nothing for the loop to load."""
    if config.dry_run:
        return
    if not tag:
        tag = _iteration_tag(config)
    if not tag:
        return
    from cyclopsctl.iteration import missing_iteration_objective_message

    message = missing_iteration_objective_message(config.project_root, tag)
    if message:
        raise ConfigError(message)


def _iteration_tag(config: CyclopsctlConfig, lookup: NextTaskLookup | None = None) -> str | None:
    if lookup is not None:
        tag = _active_phase_tag(config, lookup)
        if tag:
            return tag
    return _resolve_active_tag(config)


def _run_advance_iteration(
    config: CyclopsctlConfig,
    *,
    tag: str,
    iteration_state: dict[str, Any] | None,
):
    """One ``advance_iteration`` step. Measure and plan stay inside that function."""
    from cyclopsctl.iteration import advance_iteration

    state = iteration_state or {}
    return advance_iteration(
        config.project_root,
        tag=tag,
        config=config,
        api_key=state.get("api_key"),
        stop_requested=state.get("stop_requested"),
    )


def _latch_barren_idle(
    config: CyclopsctlConfig,
    *,
    tag: str,
    iteration_state: dict[str, Any] | None,
) -> None:
    """Remember a barren plan so this run does not measure again until an attempt ends."""
    if iteration_state is None:
        return
    from cyclopsctl.iteration import iteration_measurement_pending

    if iteration_measurement_pending(config.project_root, tag=tag):
        iteration_state["barren"] = True


def _write_iteration_finished_handover(config: CyclopsctlConfig, *, tag: str) -> None:
    """``# Task ID: 0`` handover naming status, reason, and the winning score."""
    from cyclopsctl.iteration_objectives import load_objective, resolve_objectives_path

    objective = load_objective(resolve_objectives_path(config.project_root), tag)
    status = objective.status if objective is not None else "done"
    reason = objective.reason if objective is not None else None
    if objective is not None and objective.best is not None:
        score = str(objective.best.score)
    else:
        score = "none"
    text = "\n".join(
        [
            "# Session Handover",
            "",
            "# Task ID: 0",
            "",
            "## Status: Iteration finished",
            "",
            f"Status: {status}",
            f"Reason: {reason}",
            f"Winning score: {score}",
            "",
        ]
    )
    config.current_handover.parent.mkdir(parents=True, exist_ok=True)
    config.current_handover.write_text(text, encoding="utf-8", newline="\n")


def _advance_after_attempt_success(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    iteration_state: dict[str, Any] | None,
    log: CycleLogger,
    cycle_number: int,
) -> bool:
    """Measure or promote after an attempt implementation. Return True when finished.

    Scaffold tasks and dry runs keep the existing handover write. A finished
    iteration writes the Task ID 0 handover here, before the normal next-task
    handover. ``promoted`` and ``idle`` leave that write to the caller.
    """
    if config.dry_run or iteration_state is None:
        return False
    attempt = _task_attempt_number(config, task.numeric_id)
    if attempt is None:
        return False
    tag = _iteration_tag(config)
    if not tag:
        return False
    iteration_state["barren"] = False
    _record_runtime_fact(
        config,
        task_id=task.numeric_id,
        text=f"iteration attempt {attempt} task {task.numeric_id}",
        extra_tags=("iteration",),
    )
    outcome = _run_advance_iteration(config, tag=tag, iteration_state=iteration_state)
    log.log_warning(
        f"Iteration advance after task {task.numeric_id}: {outcome}",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        iteration=outcome,
        attempt=attempt,
    )
    if outcome == "finished":
        _write_iteration_finished_handover(config, tag=tag)
        iteration_state["finished"] = True
        return True
    if outcome == "idle":
        _latch_barren_idle(config, tag=tag, iteration_state=iteration_state)
    return False


def _finish_empty_or_advance_iteration(
    config: CyclopsctlConfig,
    *,
    result: RunLoopResult,
    lookup: NextTaskLookup,
    raw_get_next_task: GetNextTaskFn,
    resume_exclude: set[int],
    log: CycleLogger,
    tracker: RunStateTracker,
    prior_completed_task_ids: list[int] | None,
    cycle_number: int,
    iteration_state: dict[str, Any] | None,
    finish: Callable[..., _PhaseIdleAction],
) -> _PhaseIdleAction:
    """Measure only after phase-hold and cloud-hold have declined to stop.

    ``promoted`` rewrites the handover and continues without consuming a cycle.
    ``finished`` writes the Task ID 0 handover and stops exit 0. ``idle`` keeps
    the empty-queue stop. A barren idle is not measured again in this run.
    """
    state = iteration_state or {}
    tag = _iteration_tag(config, lookup)
    _raise_if_iteration_objective_missing(config, tag)
    if tag and not state.get("barren") and not config.dry_run:
        outcome = _run_advance_iteration(config, tag=tag, iteration_state=iteration_state)
        log.log_warning(
            f"Iteration advance on idle queue: {outcome}",
            cycle_number=cycle_number,
            iteration=outcome,
            tag=tag,
        )
        if outcome == "promoted":
            _refresh_handover_after_phase_change(
                config,
                tag=tag,
                get_next_task_fn=raw_get_next_task,
                exclude_task_ids=resume_exclude,
            )
            return "retry-iteration"
        if outcome == "finished":
            _write_iteration_finished_handover(config, tag=tag)
            return finish(
                "Iteration finished",
                empty_queue=True,
                iteration="finished",
            )
        if outcome == "idle":
            _latch_barren_idle(config, tag=tag, iteration_state=iteration_state)
    return finish("Task queue empty; stopping run", empty_queue=True)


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
    verification_tier_state: dict[str, int] | None = None,
    interrupt: RunInterruptController | None = None,
    **log_fields: object,
) -> RunLoopResult:
    """Stop the run with no further task cycle. Persists history when any cycle finished."""
    if empty_queue:
        _run_tag_final_verification(
            config,
            tag=lookup.tag,
            cycle_number=cycle_number,
            verification_tier_state=verification_tier_state,
            log=log,
            interrupt=interrupt,
        )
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


def _phase_task_ids_for_recovery(
    tasks: list[dict[str, Any]],
    phase_name: str,
) -> tuple[int, ...]:
    found: list[int] = []
    for task in tasks:
        if task.get("phase") != phase_name:
            continue
        task_id = task.get("id")
        if not isinstance(task_id, int) or isinstance(task_id, bool):
            continue
        found.append(task_id)
    return tuple(found)


def _run_gate_mechanical_pre_brake_recovery(
    state: _RecoveryRun,
    *,
    run: Any,
    command: str,
    gate_id: str,
    affected_task_ids: Sequence[int],
    raw_get_next_task: GetNextTaskFn,
    resume_exclude: set[int],
    log: CycleLogger,
) -> str:
    """One recovery attempt before a mechanical gate failure brake. Returns the action."""
    from cyclopsctl.phases.evaluate import EXIT_FAILED

    if not _recovery_should_invoke(state):
        return "capped"
    fn = state.run_recovery_fn or run_recovery
    tag = _resolve_active_tag(state.config) or "master"
    incident_key = f"gate:{gate_id}"
    try:
        outcome = fn(
            state.config.project_root,
            state.config,
            tag=tag,
            kind="gate_mechanical_failed",
            exit_code=EXIT_FAILED,
            incident_key=incident_key,
            error_text=run.describe(),
            affected_task_ids=tuple(affected_task_ids),
            incident_attempts=state.incident_attempts,
            run_attempts=state.run_recovery_attempts,
            loop_guard=state.guard,
            failure_log_path=run.log_path,
            api_key=state.api_key,
            stop_requested=state.stop_requested,
        )
    except RunInterruptedError:
        raise
    except Exception as exc:
        log.log_warning(
            f"Recovery agent failed (gate_mechanical_failed); applying gate brake: {exc}",
            kind="gate_mechanical_failed",
            exit_code=EXIT_FAILED,
            incident_key=incident_key,
            error=str(exc),
        )
        return "halt"
    state.incident_attempts[incident_key] = int(state.incident_attempts.get(incident_key, 0)) + 1
    state.run_recovery_attempts += 1
    action = str(getattr(outcome, "action", "") or "")
    if action in _RECOVERY_RESUME_ACTIONS:
        state.result.recovery_attempts += 1
        _reset_guard_after_recovery(state.guard, incident_key, affected_task_ids)
        _refresh_after_recovery(
            state.config,
            affected_task_ids=affected_task_ids,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            log=log,
        )
    return action or "halt"


def _mechanical_gate_pre_brake_recovery_for_evaluate(
    *,
    gate_id: str,
    phase_name: str,
    affected_task_ids: Sequence[int],
    raw_get_next_task: GetNextTaskFn,
    resume_exclude: set[int],
    log: CycleLogger,
):
    """Build ``evaluate_gate``'s pre-brake hook from the active ``_RecoveryRun``, if any."""
    from cyclopsctl.phases.gate_runner import GateRunResult

    state = _recovery_run.get()
    if state is None or not _recovery_should_invoke(state):
        return None

    def pre_brake_recovery(run: GateRunResult, command: str) -> str:
        return _run_gate_mechanical_pre_brake_recovery(
            state,
            run=run,
            command=command,
            gate_id=gate_id,
            affected_task_ids=affected_task_ids,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            log=log,
        )

    return pre_brake_recovery


def _evaluate_settled_pending_gate(
    config: CyclopsctlConfig,
    *,
    tag: str,
    held_ids: set[int] | None = None,
    raw_get_next_task: GetNextTaskFn | None = None,
    resume_exclude: set[int] | None = None,
    log: CycleLogger | None = None,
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
    pre_brake_recovery = None
    if raw_get_next_task is not None and log is not None and resume_exclude is not None:
        pre_brake_recovery = _mechanical_gate_pre_brake_recovery_for_evaluate(
            gate_id=phase.gate.id,
            phase_name=name,
            affected_task_ids=_phase_task_ids_for_recovery(tasks, name),
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            log=log,
        )
    return evaluate_gate(
        root,
        config=phases,
        tag_state=tag_state,
        tasks=tasks,
        phase_name=name,
        pre_brake_recovery=pre_brake_recovery,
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
    _write_task_handover(
        config,
        get_next_task_fn=raw_get_next_task,
        exclude_task_ids=set(resume_exclude) | set(result.held),
        tag=tag,
        hold_fallback_task_ids=tuple(sorted(result.held)),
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
    iteration_state: dict[str, Any] | None = None,
    verification_tier_state: dict[str, int] | None = None,
    interrupt: RunInterruptController | None = None,
    on_tasks_added: Callable[[tuple[int, ...], str], None] | None = None,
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
            verification_tier_state=verification_tier_state,
            interrupt=interrupt,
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
        return _finish_empty_or_advance_iteration(
            config,
            result=result,
            lookup=lookup,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            log=log,
            tracker=tracker,
            prior_completed_task_ids=prior_completed_task_ids,
            cycle_number=cycle_number,
            iteration_state=iteration_state,
            finish=finish,
        )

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
                if replan.added_ids and on_tasks_added is not None:
                    on_tasks_added(replan.added_ids, f"gate {pending_replan.gate_id} replan")
                _refresh_handover_after_phase_change(
                    config,
                    tag=tag,
                    get_next_task_fn=raw_get_next_task,
                    exclude_task_ids=resume_exclude,
                )
            return "retry"

    evaluation = _evaluate_settled_pending_gate(
        config,
        tag=tag,
        held_ids=set(result.held),
        raw_get_next_task=raw_get_next_task,
        resume_exclude=resume_exclude,
        log=log,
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
                    if replan.added_ids and on_tasks_added is not None:
                        on_tasks_added(replan.added_ids, f"gate {follow.gate_id} replan")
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
            if stuck.added_ids and on_tasks_added is not None:
                on_tasks_added(stuck.added_ids, f"stuck replan ({stuck.phase})")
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
    return _finish_empty_or_advance_iteration(
        config,
        result=result,
        lookup=lookup,
        raw_get_next_task=raw_get_next_task,
        resume_exclude=resume_exclude,
        log=log,
        tracker=tracker,
        prior_completed_task_ids=prior_completed_task_ids,
        cycle_number=cycle_number,
        iteration_state=iteration_state,
        finish=finish,
    )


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


@dataclass
class RunLoopCycleSession(CycleSession):
    """Run-loop cycle session: new agents use ``sdk_bridge.create_local_agent``."""

    agent_setting_sources: list[str] = field(default_factory=list)

    def _create_run_loop_agent(self) -> Any:
        from cyclopsctl.sdk_bridge import create_local_agent

        return create_local_agent(
            model=self.model,
            project_root=self.project_root,
            api_key=self.api_key,
            create_agent=self.create_agent,
            setting_sources=self.agent_setting_sources,
        )

    def start_implementation(self, prompt: str) -> SendRunResult:
        if self._agent is not None:
            self.close()
        self._agent = self._create_run_loop_agent()
        self.implementation = self._send_and_wait_phase(
            prompt, phase="implementation"
        )
        return self.implementation

    def start_update(self, prompt: str) -> SendRunResult:
        if self._agent is not None:
            self.close()
        self._agent = self._create_run_loop_agent()
        self.update = self._send_and_wait_phase(prompt, phase="update")
        return self.update

    def start_verify_fix(self, prompt: str) -> SendRunResult:
        if self._agent is not None:
            self.close()
        self._agent = self._create_run_loop_agent()
        return self._send_and_wait_phase(prompt, phase="verify-fix")


def _make_default_cycle_session(
    config: CyclopsctlConfig,
    *,
    api_key: str | None,
    activity_callback: ActivityCallback,
    plan_callback: PlanUpdateCallback,
    stop_requested: Callable[[], bool] | None,
    sleep: Callable[[float], None],
    **kwargs: Any,
) -> CycleSession:
    from cyclopsctl.parallel_schedule import run_loop_setting_sources

    project_root = kwargs.pop("project_root", config.project_root)
    budget = kwargs.pop("budget", config.budget)
    setting_sources = kwargs.pop("setting_sources", run_loop_setting_sources())
    shared: dict[str, Any] = {
        "project_root": project_root,
        "api_key": api_key,
        "on_activity": activity_callback,
        "on_plan_update": plan_callback,
        "budget": budget,
        "stop_requested": stop_requested,
        "instant_failure_backoff_seconds": (
            INSTANT_FAILURE_BACKOFF_SECONDS
            if config.retry_transient_enabled
            else ()
        ),
        "sleep_fn": sleep,
        **kwargs,
    }
    if setting_sources is None:
        return CycleSession(**shared)
    return RunLoopCycleSession(
        agent_setting_sources=setting_sources,
        **shared,
    )


def _outcome_had_update_step(outcome: CycleOutcome) -> bool:
    if outcome.model_id == CLOUD_CYCLE_MODEL_ID:
        return False
    if outcome.verification_result == _ITERATION_ATTEMPT_VERIFICATION_LABEL:
        return False
    return bool(outcome.update_run_id.strip())


def _topics_for_completed_task(config: CyclopsctlConfig, task_id: int) -> list[str]:
    tag = _topic_tag(config)
    from cyclopsctl.tasks.models import load_task_record
    from cyclopsctl.tasks.store import TaskStore, TaskStoreError

    try:
        records = TaskStore(config.project_root).get_tasks_for_tag(tag)
    except TaskStoreError:
        return []
    for record in records:
        raw_id = record.get("id")
        if raw_id is None or str(raw_id) != str(task_id):
            continue
        try:
            return list(load_task_record(record).topics or [])
        except ValueError:
            return []
    return []


def _completed_task_records_for_review(
    config: CyclopsctlConfig,
    result: RunLoopResult,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for outcome in result.outcomes:
        if outcome.verification_result == "reopened":
            continue
        records.append(
            {
                "task_id": outcome.task_id,
                "topics": _topics_for_completed_task(config, outcome.task_id),
                "had_update_step": _outcome_had_update_step(outcome),
            }
        )
    return records


def _is_git_worktree(project_root: Path) -> bool:
    try:
        git_dir = run_text(
            ["git", "-C", str(project_root), "rev-parse", "--git-dir"],
            timeout=30.0,
        )
        common_dir = run_text(
            ["git", "-C", str(project_root), "rev-parse", "--git-common-dir"],
            timeout=30.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False
    if git_dir.returncode != 0 or common_dir.returncode != 0:
        return False
    gd_raw = git_dir.stdout.strip()
    gc_raw = common_dir.stdout.strip()
    if not gd_raw or not gc_raw:
        return False
    gd = Path(gd_raw)
    gc = Path(gc_raw)
    if not gd.is_absolute():
        gd = (project_root / gd).resolve()
    else:
        gd = gd.resolve()
    if not gc.is_absolute():
        gc = (project_root / gc).resolve()
    else:
        gc = gc.resolve()
    return gd != gc


def _format_context_review_summary(findings: Sequence[Any]) -> str:
    kinds = list(dict.fromkeys(str(getattr(item, "kind", "")) for item in findings if getattr(item, "kind", "")))
    if not kinds:
        return f"{len(findings)} finding(s)"
    return f"{len(findings)} finding(s): {', '.join(kinds)}"


def _run_end_context_review(
    config: CyclopsctlConfig,
    result: RunLoopResult,
    *,
    log: CycleLogger | None = None,
    tracker: RunStateTracker | None = None,
    interrupt: RunInterruptController | None = None,
) -> None:
    if config.dry_run:
        return
    completed_task_records = _completed_task_records_for_review(config, result)
    if not completed_task_records:
        print("context review: no completed tasks")
        return
    from cyclopsctl.context_review import (
        print_review_line,
        run_mechanical_check,
        run_review_agent,
    )
    from cyclopsctl.models import COMPOSER_MODEL_ID

    topics_dir = _topics_dir(config)
    findings = run_mechanical_check(
        config.project_root,
        topics_dir,
        config.ai_context,
        config.memory,
        completed_task_records,
    )
    print_review_line(findings)
    review_mode = config.memory.review
    if not findings or review_mode not in {"auto", "always"}:
        return

    findings_summary = _format_context_review_summary(findings)
    completed_cycles = int(getattr(result, "completed_cycles", 0))
    cycle_number = completed_cycles or config.cycles
    model_label = str(COMPOSER_MODEL_ID)
    if log is not None:
        log.log_warning(
            f"Starting end-of-run context review ({findings_summary})",
            findings_count=len(findings),
            findings_summary=findings_summary,
        )
        begin_dashboard = getattr(log, "begin_context_review_dashboard", None)
        if begin_dashboard is not None:
            begin_dashboard(
                cycle_number,
                config.cycles,
                completed_cycles,
                findings_summary,
                model_id=model_label,
            )
    if tracker is not None and tracker.enabled:
        tracker.persist(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="context-review",
            last_event=f"context review starting ({findings_summary})",
        )

    on_activity = activity_callback_for_logger(log) if log is not None else None
    on_plan_update = plan_callback_for_logger(log) if log is not None else None
    stop_requested = (
        (lambda: interrupt.stop_requested) if interrupt is not None else None
    )
    set_agent = getattr(log, "set_context_review_agent", None) if log is not None else None
    review_ok = False
    try:
        review_ok = bool(
            run_review_agent(
                findings,
                config.project_root,
                topics_dir,
                config,
                _is_git_worktree(config.project_root),
                on_activity=on_activity,
                on_plan_update=on_plan_update,
                stop_requested=stop_requested,
                on_agent_created=set_agent,
            )
        )
    except Exception as exc:
        logger.error("context review failed: %s", exc)
    finally:
        if log is not None:
            end_dashboard = getattr(log, "end_context_review_dashboard", None)
            if end_dashboard is not None:
                end_dashboard(ok=review_ok)


@dataclass
class _RecoveryRun:
    """Per-``run_cycles`` loop guard and recovery attempt counters."""

    config: CyclopsctlConfig
    guard: LoopGuard
    incident_attempts: dict[str, int]
    run_recovery_attempts: int
    api_key: str | None
    run_recovery_fn: Callable[..., Any] | None
    stop_requested: Callable[[], bool] | None
    result: RunLoopResult


def _recovery_should_invoke(state: _RecoveryRun) -> bool:
    """True when this run may call ``run_recovery``.

    A missing API key with no injected runner keeps today's exception path so
    unit tests do not start a recovery agent. Production ``run`` passes the key.
    """
    if not state.config.recovery.enabled:
        return False
    if state.run_recovery_fn is not None:
        return True
    return bool(state.api_key)


def _maintenance_should_invoke(
    config: CyclopsctlConfig,
    *,
    api_key: str | None,
    run_maintenance_fn: Callable[..., Any] | None,
) -> bool:
    if not config.maintenance.enabled:
        return False
    if config.dry_run:
        return False
    if run_maintenance_fn is not None:
        return True
    return bool(api_key)


def _apply_maintenance_baseline_refresh(
    verification_baseline: dict[str, str | None],
    known_baseline_failures: set[str],
    outcome: Any,
) -> None:
    if getattr(outcome, "status", None) != "applied":
        return
    after_metrics = getattr(outcome, "after_metrics", None)
    if after_metrics is None:
        verification_baseline["prior_red_signature"] = None
        known_baseline_failures.clear()
        return
    failed = getattr(after_metrics, "failed", None)
    if failed in (0, None) and getattr(after_metrics, "failed_tests", ()):
        failed = len(after_metrics.failed_tests)
    if failed in (0, None):
        verification_baseline["prior_red_signature"] = None
        known_baseline_failures.clear()
        return
    known_baseline_failures.clear()
    known_baseline_failures.update(getattr(after_metrics, "failed_tests", ()) or ())
    verification_baseline["prior_red_signature"] = getattr(
        after_metrics, "failure_signature", None
    )


def _maybe_run_between_cycle_maintenance(
    config: CyclopsctlConfig,
    *,
    outcome: CycleOutcome,
    monitor: Any,
    result: RunLoopResult,
    verification_baseline: dict[str, str | None],
    known_baseline_failures: set[str],
    api_key: str | None,
    run_maintenance_fn: Callable[..., Any] | None,
    tracker: RunStateTracker,
    log: CycleLogger,
    interrupt: RunInterruptController | None,
) -> None:
    if not _should_record_cycle_health_sample(config, outcome):
        return
    sample = outcome.health_sample
    assert sample is not None
    anomaly = monitor.record(sample)
    if anomaly is None or not _maintenance_should_invoke(
        config,
        api_key=api_key,
        run_maintenance_fn=run_maintenance_fn,
    ):
        return

    from cyclopsctl.maintenance import run_maintenance

    tag = _resolve_active_tag(config) or "master"
    log.log_warning(
        f"Starting maintenance agent ({anomaly.kind}, trigger={anomaly.trigger_key})",
        cycle_number=outcome.cycle_number,
        task_id=outcome.task_id,
        anomaly_kind=anomaly.kind,
        trigger_key=anomaly.trigger_key,
    )
    begin_dashboard = getattr(log, "begin_maintenance_dashboard", None)
    if begin_dashboard is not None:
        begin_dashboard(
            outcome.cycle_number,
            config.cycles,
            result.maintenance_runs + 1,
            anomaly.kind,
        )
    if tracker.enabled:
        tracker.persist(
            cycle_number=outcome.cycle_number,
            total_cycles=config.cycles,
            phase="maintenance",
            last_event="maintenance agent starting",
            task_id=outcome.task_id,
            task_title=outcome.task_title,
        )
    stop_requested = (
        (lambda: interrupt.stop_requested) if interrupt is not None else None
    )
    fn = run_maintenance_fn or run_maintenance
    try:
        maintenance_outcome = fn(
            config.project_root,
            config,
            tag=tag,
            anomaly=anomaly,
            before_metrics=sample.metrics,
            before_duration_seconds=sample.initial_duration_seconds,
            verification_command=_resolve_verification_command(config),
            before_timed_out=sample.timed_out,
            maintenance_run_number=result.maintenance_runs + 1,
            log_path=sample.log_path,
            api_key=api_key,
            source_task=sample.task_id,
            stop_requested=stop_requested,
        )
    except RunInterruptedError:
        raise
    monitor.mark_attempted(
        anomaly.trigger_key,
        resolved=(maintenance_outcome.status == "applied"),
    )
    result.maintenance_runs += 1
    _apply_maintenance_baseline_refresh(
        verification_baseline,
        known_baseline_failures,
        maintenance_outcome,
    )
    log.log_warning(
        f"Maintenance finished ({maintenance_outcome.status}): {maintenance_outcome.diagnosis}",
        cycle_number=outcome.cycle_number,
        task_id=outcome.task_id,
        status=maintenance_outcome.status,
        anomaly_kind=maintenance_outcome.anomaly_kind,
        trigger_key=maintenance_outcome.trigger_key,
        rejection_reason=maintenance_outcome.rejection_reason,
    )


def _loop_incident_for_task(guard: LoopGuard, task_id: int) -> tuple[str, tuple[int, ...]] | None:
    """Return the pair incident when a reopen loop is already at the threshold."""
    best: tuple[int, str, tuple[int, ...]] | None = None
    for (caller_id, owner_id), count in guard.pair_reopens.items():
        if count < guard.loop_threshold or task_id not in (caller_id, owner_id):
            continue
        key = f"loop:{caller_id}:{owner_id}"
        affected = (caller_id, owner_id)
        if best is None or count > best[0]:
            best = (count, key, affected)
    if best is not None:
        return best[1], best[2]
    if guard.non_advance_count(task_id) >= guard.loop_threshold:
        return f"loop:task:{task_id}", (task_id,)
    return None


def _note_reopen_pairs(caller_id: int, owner_ids: Sequence[int]) -> None:
    state = _recovery_run.get()
    if state is None:
        return
    for owner_id in owner_ids:
        state.guard.record_reopen(int(caller_id), int(owner_id))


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
    run_recovery_fn: Callable[..., Any] | None = None,
    run_maintenance_fn: Callable[..., Any] | None = None,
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
        lambda **kwargs: _make_default_cycle_session(
            config,
            api_key=api_key,
            activity_callback=activity_callback,
            plan_callback=plan_callback,
            stop_requested=stop_requested,
            sleep=sleep,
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

    run_start_porcelain = capture_run_start_porcelain(
        config.project_root, dry_run=config.dry_run
    )
    result = RunLoopResult(completed_cycles=0, dry_run=config.dry_run)
    try:
        result = _run_cycle_loop(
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
            run_recovery_fn=run_recovery_fn,
            run_maintenance_fn=run_maintenance_fn,
            run_start_porcelain=run_start_porcelain,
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
    review_config = (
        replace(config, cycles=config.cycles + result.added_tasks)
        if result.added_tasks
        else config
    )
    _run_end_context_review(
        review_config,
        result,
        log=log,
        tracker=tracker,
        interrupt=interrupt,
    )
    return result


def _max_total_loop_attempts(config: CyclopsctlConfig) -> int:
    return max(
        config.cycles * config.recovery.max_total_attempts_factor,
        config.cycles + 20,
    )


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
    run_recovery_fn: Callable[..., Any] | None = None,
    run_maintenance_fn: Callable[..., Any] | None = None,
    run_start_porcelain: str = "",
) -> RunLoopResult:
    from cyclopsctl.maintenance import RunHealthMonitor

    resume_exclude: set[int] = set()
    session_completed_ids: list[int] = []
    tasks_remaining = config.cycles
    completed_task_ids_this_run: set[int] = set()
    reopen_attempts = 0
    recovery_attempts = 0
    total_attempts = 0
    max_total_attempts = _max_total_loop_attempts(config)
    cycle_index = 0
    attempt_number = 0
    phase_steps = 0
    iteration_state: dict[str, Any] = {
        "barren": False,
        "finished": False,
        "api_key": api_key,
        "stop_requested": (
            (lambda: interrupt.stop_requested) if interrupt is not None else None
        ),
    }
    iteration_free = False
    iteration_spins = 0
    uncommitted_completions: set[int] = set()
    consecutive_restored_paths: dict[str, int] = {}
    excluded_models_by_task: dict[int, set[str]] = {}
    fallback_notes_by_task: dict[int, str] = {}
    escalated_tier_by_task: dict[int, ModelTier] = {}
    restart_context = load_and_consume_restart_context(
        config.project_root,
        os.environ.get("CYCLOPSCTL_DESK_RUN_ID"),
    )
    if restart_context is not None:
        apply_restart_context_tier(
            restart_context,
            config=config,
            model_router=model_router,
            escalated_tiers=escalated_tier_by_task,
            log=log,
            cycle_number=0,
        )
    verification_baseline: dict[str, str | None] = {"prior_red_signature": None}
    known_baseline_failures: set[str] = set()
    verification_tier_state: dict[str, int] = {"completed_since_full": 0}
    health_monitor = RunHealthMonitor(config.maintenance)
    recovery_state = _RecoveryRun(
        config=config,
        guard=LoopGuard(config.recovery.loop_threshold),
        incident_attempts={},
        run_recovery_attempts=0,
        api_key=api_key,
        run_recovery_fn=run_recovery_fn,
        stop_requested=(
            (lambda: interrupt.stop_requested) if interrupt is not None else None
        ),
        result=result,
    )
    recovery_token = _recovery_run.set(recovery_state)

    def _resume_after_recovery(
        *,
        kind: str,
        exit_code: int,
        incident_key: str,
        error_text: str,
        affected_task_ids: Sequence[int] = (),
        failure_log_path: Path | None = None,
        failed_model_id: str | None = None,
        bridge_error_code: str | None = None,
        exc: BaseException | None = None,
    ) -> bool:
        return _invoke_run_recovery(
            recovery_state,
            kind=kind,
            exit_code=exit_code,
            incident_key=incident_key,
            error_text=error_text,
            affected_task_ids=affected_task_ids,
            failure_log_path=failure_log_path,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            log=log,
            failed_model_id=failed_model_id,
            bridge_error_code=bridge_error_code,
            model_router=model_router,
            excluded_models_by_task=excluded_models_by_task,
            fallback_notes_by_task=fallback_notes_by_task,
            exc=exc,
            cycle_number=cycle_number,
            escalated_tier_by_task=escalated_tier_by_task,
        )

    def _offer_exception_recovery(
        exc: BaseException,
        *,
        fallback_task_id: int | None = None,
        failed_model_id: str | None = None,
    ) -> bool:
        from cyclopsctl.cycle_recovery import (
            _offer_exception_recovery as offer_exception_recovery,
        )

        return offer_exception_recovery(
            exc,
            fallback_task_id=fallback_task_id,
            failed_model_id=failed_model_id,
            model_router=model_router,
            escalated_tier_by_task=escalated_tier_by_task,
            config=config,
            log=log,
            cycle_number=cycle_number,
            resume=_resume_after_recovery,
        )

    def _expand_task_budget(added_ids: tuple[int, ...], source: str) -> None:
        nonlocal config, tasks_remaining, max_total_attempts
        count = len(added_ids)
        if count <= 0:
            return
        tasks_remaining += count
        new_total = config.cycles + count
        config = replace(config, cycles=new_total)
        recovery_state.config = config
        max_total_attempts = _max_total_loop_attempts(config)
        result.added_tasks += count
        update_desk_run_result_context(
            cycles_requested=new_total,
            tasks_added=result.added_tasks,
        )
        dashboard_state = getattr(log, "state", None)
        if dashboard_state is not None and hasattr(dashboard_state, "set_total_cycles"):
            dashboard_state.set_total_cycles(new_total)
        ids_text = ", ".join(str(task_id) for task_id in added_ids)
        log.log_warning(
            f"Added {count} task(s) from {source} (IDs: {ids_text}); "
            f"task budget expanded to {new_total} ({tasks_remaining} remaining)",
            added_task_ids=list(added_ids),
            added_count=count,
            total_cycles=new_total,
            tasks_remaining=tasks_remaining,
            source=source,
        )

    def _consume_task_budget() -> None:
        nonlocal tasks_remaining, iteration_free, iteration_spins
        iteration_spins = 0
        if not iteration_free:
            tasks_remaining -= 1
        was_free = iteration_free
        iteration_free = tasks_remaining <= 0 and _scored_loop_continues(
            config, iteration_state
        )
        if iteration_free and not was_free:
            log.log_warning(
                "Scaffold budget is spent and the scored loop is still open; "
                "continuing until a stop rule",
                completed_cycles=result.completed_cycles,
                requested_cycles=config.cycles,
            )

    def _after_task_turn(
        task_id: int,
        *,
        verification_result: str | None = None,
        cloud_finished: bool = False,
        is_recovery_run: bool = False,
    ) -> None:
        nonlocal reopen_attempts, recovery_attempts
        if is_recovery_run:
            recovery_attempts += 1
            result.recovery_attempts = recovery_attempts
            return
        if verification_result == "reopened":
            reopen_attempts += 1
            result.reopen_attempts = reopen_attempts
            recovery_state.guard.record_non_advance(task_id)
            return
        if cloud_finished:
            counts_as_done = True
        elif verification_result in {"passed", "dry-run"}:
            # Verified local and dry-run turns count toward the task budget.
            counts_as_done = True
        elif verification_result is not None:
            counts_as_done = task_is_done(task_id) is True
        else:
            counts_as_done = task_is_done(task_id) is True
        if not counts_as_done or task_id in completed_task_ids_this_run:
            if not counts_as_done:
                recovery_state.guard.record_non_advance(task_id)
            return
        recovery_state.guard.reset_non_advance(task_id)
        completed_task_ids_this_run.add(task_id)
        excluded_models_by_task.pop(task_id, None)
        escalated_tier_by_task.pop(task_id, None)
        result.completed_tasks += 1
        result.completed_cycles = result.completed_tasks
        update_desk_run_result_context(cycles_finished=result.completed_cycles)
        _consume_task_budget()

    try:
        while tasks_remaining > 0 or iteration_free:
            attempt_number += 1
            total_attempts += 1
            cycle_number = attempt_number
            if total_attempts >= max_total_attempts:
                result.phase_stop = "attempt_limit"
                result.phase_stop_exit = 2
                print(
                    "Run stopped: total loop attempts "
                    f"({total_attempts}) reached the safety limit ({max_total_attempts})",
                    file=sys.stderr,
                )
                tracker.mark_completed()
                return result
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
                try:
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
                        iteration_state=iteration_state,
                        verification_tier_state=verification_tier_state,
                        interrupt=interrupt,
                        on_tasks_added=_expand_task_budget,
                    )
                except Exception as exc:
                    if _offer_exception_recovery(exc):
                        continue
                    raise
                if action in {"retry", "retry-iteration"}:
                    if action == "retry-iteration":
                        iteration_spins += 1
                        if iteration_spins > _MAX_ITERATION_SPINS:
                            result.phase_stop = "error"
                            result.phase_stop_exit = 2
                            result.phase_run_stop = PhaseRunStop(
                                outcome="error",
                                exit_code=2,
                                reason="iteration kept promoting without a task to run",
                            )
                            return _finish_idle_run(
                                config,
                                result=result,
                                lookup=lookup,
                                tracker=tracker,
                                prior_completed_task_ids=prior_completed_task_ids,
                                log=log,
                                message=(
                                    "Iteration kept promoting without a task to run; "
                                    "stopping without treating the queue as finished"
                                ),
                                empty_queue=False,
                                cycle_number=cycle_number,
                            )
                    else:
                        phase_steps += 1
                        if phase_steps > _MAX_PHASE_STEPS_PER_RUN:
                            result.phase_stop = "error"
                            result.phase_stop_exit = 2
                            result.phase_run_stop = phase_run_stop_from_step_limit()
                            if _resume_after_recovery(
                                kind="phase_step_limit",
                                exit_code=2,
                                incident_key="phase_step_limit",
                                error_text="Phase steps exceeded the per-run limit",
                            ):
                                phase_steps = 0
                                result.phase_stop = None
                                result.phase_stop_exit = None
                                result.phase_run_stop = None
                                attempt_number -= 1
                                total_attempts -= 1
                                continue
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
                    # Gate checks, replans, and iteration promotions are not task cycles.
                    attempt_number -= 1
                    total_attempts -= 1
                    continue
                if result.phase_stop == "stuck" and result.phase_stop_exit == 5:
                    stuck_reason = "stuck phase"
                    if result.phase_run_stop is not None and result.phase_run_stop.reason:
                        stuck_reason = result.phase_run_stop.reason
                    if _resume_after_recovery(
                        kind="stuck_phase",
                        exit_code=5,
                        incident_key="stuck_phase",
                        error_text=stuck_reason,
                    ):
                        result.phase_stop = None
                        result.phase_stop_exit = None
                        result.phase_run_stop = None
                        attempt_number -= 1
                        total_attempts -= 1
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
            routed_model_id = _route_for_task(
                model_router,
                lookup.task.numeric_id,
                escalated_tier_by_task,
            ).model.id
            loop_incident = _loop_incident_for_task(
                recovery_state.guard,
                lookup.task.numeric_id,
            )
            if loop_incident is not None and _recovery_should_invoke(recovery_state):
                incident_key, affected_ids = loop_incident
                if _resume_after_recovery(
                    kind="loop_detected",
                    exit_code=2,
                    incident_key=incident_key,
                    error_text=incident_key,
                    affected_task_ids=affected_ids,
                ):
                    attempt_number -= 1
                    total_attempts -= 1
                    continue
                result.phase_stop = "loop_detected"
                result.phase_stop_exit = 2
                tracker.mark_completed()
                return result
            try:
                resumed = _resume_one_parallel_record(
                    config,
                    task_id=lookup.task.numeric_id,
                    status=lookup.task.status,
                    cycle_number=cycle_number,
                    model_router=model_router,
                    make_session=make_session,
                    interrupt=interrupt,
                    log=log,
                    escalated_tier_by_task=escalated_tier_by_task,
                )
            except Exception as exc:
                if _offer_exception_recovery(
                    exc,
                    fallback_task_id=lookup.task.numeric_id,
                    failed_model_id=routed_model_id,
                ):
                    continue
                raise
            if resumed not in {"none", "main"}:
                # Parallel resume turns count against the attempt cap only until the
                # task lands as done. The next iteration still runs phase gates when
                # nothing is eligible, including after a park.
                _after_task_turn(lookup.task.numeric_id)
                cycle_index += 1
                continue
            try:
                batch_plan = _plan_and_mark_local_batch(
                    config,
                    anchor_id=lookup.task.numeric_id,
                    cycles_remaining=tasks_remaining,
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
                        completed_cycles=result.completed_cycles,
                        escalated_tier_by_task=escalated_tier_by_task,
                    ),
                )
            except Exception as exc:
                if _offer_exception_recovery(
                    exc,
                    fallback_task_id=lookup.task.numeric_id,
                    failed_model_id=routed_model_id,
                ):
                    continue
                raise
            if (
                batch_plan is not None
                and len(batch_plan.task_ids) >= 2
                and not config.dry_run
            ):
                batch_queue_snapshot = _capture_queue_snapshot(
                    config,
                    list_pending_fn=raw_list_pending,
                    current_task_id=lookup.task.numeric_id,
                    session_completed_ids=session_completed_ids,
                )
                try:
                    _run_parallel_worktree_batch(
                        config,
                        task_ids=batch_plan.task_ids,
                        cycle_number=cycle_number,
                        completed_cycles=result.completed_cycles,
                        queue_snapshot=batch_queue_snapshot,
                        model_router=model_router,
                        make_session=make_session,
                        log=log,
                        interrupt=interrupt,
                        escalated_tier_by_task=escalated_tier_by_task,
                    )
                except Exception as exc:
                    if _offer_exception_recovery(
                        exc,
                        fallback_task_id=lookup.task.numeric_id,
                        failed_model_id=routed_model_id,
                    ):
                        continue
                    raise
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
                _after_task_turn(
                    cloud_result.cycle.task_id,
                    verification_result=cloud_result.cycle.verification_result,
                    cloud_finished=finished,
                )
                cycle_index += 1
                continue

            queue_snapshot = _capture_queue_snapshot(
                config,
                list_pending_fn=raw_list_pending,
                current_task_id=lookup.task.numeric_id,
                session_completed_ids=session_completed_ids,
            )

            cycle_restored_paths: set[str] = set()
            try:
                active_task_id = lookup.task.numeric_id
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
                    iteration_state=iteration_state,
                    uncommitted_completions=uncommitted_completions,
                    excluded_models=excluded_models_by_task.get(active_task_id),
                    fallback_resume_note=fallback_notes_by_task.pop(active_task_id, None),
                    verification_baseline=verification_baseline,
                    known_baseline_failures=known_baseline_failures,
                    escalated_tier_by_task=escalated_tier_by_task,
                    verification_tier_state=verification_tier_state,
                    run_start_porcelain=run_start_porcelain,
                    consecutive_restored_paths=consecutive_restored_paths,
                    cycle_restored_paths=cycle_restored_paths,
                )
            except Exception as exc:
                if escalate_repeated_path_breach(
                    exc,
                    consecutive_restored_paths=consecutive_restored_paths,
                    task_id=lookup.task.numeric_id,
                    resume=_resume_after_recovery,
                ):
                    continue
                if _offer_exception_recovery(
                    exc,
                    fallback_task_id=lookup.task.numeric_id,
                    failed_model_id=routed_model_id,
                ):
                    continue
                raise
            finally:
                reset_unrestored_paths(consecutive_restored_paths, cycle_restored_paths)
            result.outcomes.append(outcome)
            if outcome.verification_result != "reopened":
                session_completed_ids.append(outcome.task_id)
            _after_task_turn(
                outcome.task_id,
                verification_result=outcome.verification_result,
            )
            if not config.dry_run and outcome.model_id != CLOUD_CYCLE_MODEL_ID:
                _maybe_run_between_cycle_maintenance(
                    config,
                    outcome=outcome,
                    monitor=health_monitor,
                    result=result,
                    verification_baseline=verification_baseline,
                    known_baseline_failures=known_baseline_failures,
                    api_key=api_key,
                    run_maintenance_fn=run_maintenance_fn,
                    tracker=tracker,
                    log=log,
                    interrupt=interrupt,
                )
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
            if iteration_state.get("finished"):
                active_tag = _resolve_active_tag(config)
                _run_tag_final_verification(
                    config,
                    tag=active_tag,
                    cycle_number=cycle_number,
                    verification_tier_state=verification_tier_state,
                    log=log,
                    interrupt=interrupt,
                )
                result.empty_queue = True
                result.empty_queue_tag = active_tag
                tracker.mark_completed()
                return result

        _raise_if_iteration_objective_missing(config)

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

        if not result.empty_queue and not config.dry_run:
            result.remaining_runnable_task_ids = _remaining_runnable_task_ids(
                config,
                list_pending_fn=raw_list_pending,
            )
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
    finally:
        _recovery_run.reset(recovery_token)
