"""Commit-baseline, path-breach repair, reopen, and local task commit helpers.

Extracted from :mod:`cyclopsctl.loop` so cycle orchestration stays focused on
sequencing. Tracks consecutive out-of-``paths`` restores across cycles to break
silent revert loops, and honors ``run_start_porcelain`` so pre-existing
uncommitted files are never overwritten by ``git checkout HEAD -- <path>``.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from cyclopsctl.config import CyclopsctlConfig
from cyclopsctl.failure_recovery import (
    append_failure_recovery_log,
    restore_introduced_paths,
)
from cyclopsctl.logging import CycleLogger
from cyclopsctl.path_repair import append_path_repair_log, render_path_repair_prompt
from cyclopsctl.routing import ModelRouter, ModelTier
from cyclopsctl.runner import AgentRunError
from cyclopsctl.session import CycleSession
from cyclopsctl.task_commit import (
    PathBreachError,
    ReopenUncommittedOwnerError,
    TaskCommitError,
    capture_git_diff_stat_for_paths,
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
    write_reopen_note,
)
from cyclopsctl.task_selection import (
    GetNextTaskFn,
    GetTaskByIdFn,
)
from cyclopsctl.tasks.cli import (
    DONE_STATUS,
    IN_PROGRESS_STATUS,
    TasksCliError,
    set_task_status,
)
from cyclopsctl.tasks.store import TaskStoreError
from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.verification import VerificationResult

if TYPE_CHECKING:
    from cyclopsctl.task_commit import TaskCommitPlan

REPEATED_RESTORE_THRESHOLD = 2


def capture_run_start_porcelain(
    project_root: Path,
    *,
    dry_run: bool = False,
) -> str:
    """Capture ``git status --porcelain`` once at ``run_cycles`` startup."""
    if dry_run:
        return ""
    return capture_porcelain(project_root)


def reset_unrestored_paths(
    consecutive_restored_paths: dict[str, int],
    cycle_restored_paths: set[str],
) -> None:
    """Reset consecutive restore counts for paths not restored in this cycle."""
    for path in list(consecutive_restored_paths):
        if path not in cycle_restored_paths:
            consecutive_restored_paths.pop(path, None)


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
    from cyclopsctl import loop as _loop

    if config.dry_run or not config.git.commit_per_task:
        return None
    if _loop._task_is_cloud(config, task):
        return None
    path = commit_baseline_path(
        config.project_root,
        _loop._resolve_active_tag(config),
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
    from cyclopsctl import loop as _loop

    record = _loop._load_task_record(config, task_id)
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
    extra_allowed_paths: Sequence[str] = (),
    run_start_porcelain: str = "",
) -> TaskCommitPlan:
    from cyclopsctl import loop as _loop

    return plan_task_commit(
        read_commit_baseline(baseline),
        capture_porcelain(config.project_root),
        _loop._task_paths_for_commit(config, task),
        task_id=task.numeric_id,
        title=task.title,
        extra_allowed_paths=extra_allowed_paths,
        run_start_porcelain=run_start_porcelain,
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
    from cyclopsctl import loop as _loop

    try:
        from cyclopsctl.tasks.store import TaskStore

        tasks = TaskStore(config.project_root).load_tag_tasks(
            _loop._resolve_active_tag(config)
        )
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
    model_router: ModelRouter | None = None,
    escalated_tier_by_task: dict[int, ModelTier] | None = None,
) -> None:
    """Set each owning task back to in-progress and point the handover at the lowest one."""
    from cyclopsctl import loop as _loop

    tag = _loop._resolve_active_tag(config)
    current = capture_porcelain(config.project_root)
    delete_commit_baseline(commit_baseline_path(config.project_root, tag, task.numeric_id))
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
        diff_stat = capture_git_diff_stat_for_paths(config.project_root, paths)
        write_reopen_note(
            config.project_root,
            tag,
            owner_id,
            caller_task_id=task.numeric_id,
            caller_title=task.title,
            breach_paths=paths,
            diff_stat=diff_stat,
        )
        if model_router is not None and escalated_tier_by_task is not None:
            _loop._escalate_task_tier(
                owner_id,
                current_tier=model_router.complexity_report.tier_for(owner_id),
                escalated_tiers=escalated_tier_by_task,
                config=config,
                log=log,
                reason="reopened after path breach",
                cycle_number=cycle_number,
            )
    write_exclude = set(resume_exclude)
    _handover_text, written_task_id = _loop._write_task_handover(
        config,
        get_next_task_fn=raw_get_next_task,
        exclude_task_ids=write_exclude or None,
    )
    owner_ids = ", ".join(str(owner_id) for owner_id in sorted(owned))
    log.log_warning(
        f"Task {task.numeric_id}: reopened task {owner_ids} to fix a path breach",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        reopened_task_ids=owner_ids,
        next_task_id=written_task_id,
    )


def _restore_other_breaches(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    paths: tuple[str, ...],
    log: CycleLogger,
    cycle_number: int,
    run_start_porcelain: str = "",
    consecutive_restored_paths: dict[str, int] | None = None,
    cycle_restored_paths: set[str] | None = None,
) -> bool:
    """Restore paths this task introduced. True when those paths are no longer breaches.

    When ``consecutive_restored_paths`` is provided and any path would reach
    :data:`REPEATED_RESTORE_THRESHOLD` (2) consecutive cycles, stops silently
    reverting and raises :class:`PathBreachError` naming the conflicting path(s).
    """
    from cyclopsctl import loop as _loop

    baseline = _local_commit_baseline(config, task)
    if baseline is None or not paths:
        return False

    if consecutive_restored_paths is not None:
        repeated: list[str] = []
        for raw in paths:
            norm = raw.replace("\\", "/").strip()
            if cycle_restored_paths is not None and norm in cycle_restored_paths:
                continue
            if consecutive_restored_paths.get(norm, 0) + 1 >= REPEATED_RESTORE_THRESHOLD:
                consecutive_restored_paths[norm] = consecutive_restored_paths.get(norm, 0) + 1
                if cycle_restored_paths is not None:
                    cycle_restored_paths.add(norm)
                repeated.append(norm)
        if repeated:
            listed = ", ".join(repeated)
            log.log_warning(
                f"Task {task.numeric_id}: repeated out-of-paths restore loop on {listed}; halting silent revert",
                cycle_number=cycle_number,
                task_id=task.numeric_id,
            )
            raise PathBreachError(task.numeric_id, tuple(repeated))

    result = restore_introduced_paths(
        config.project_root,
        paths,
        baseline_porcelain=read_commit_baseline(baseline),
        run_start_porcelain=run_start_porcelain,
    )
    if result.unrestored:
        return False
    plan = _plan_local_task_commit(
        config, task, baseline, run_start_porcelain=run_start_porcelain
    )
    if any(path in plan.breaches for path in paths):
        return False
    if consecutive_restored_paths is not None:
        for restored_path in result.restored:
            if cycle_restored_paths is not None and restored_path in cycle_restored_paths:
                continue
            consecutive_restored_paths[restored_path] = (
                consecutive_restored_paths.get(restored_path, 0) + 1
            )
            if cycle_restored_paths is not None:
                cycle_restored_paths.add(restored_path)
    listed = ", ".join(result.restored)
    log.log_warning(
        f"Task {task.numeric_id}: restored {listed} outside the task paths and continued",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
    )
    append_failure_recovery_log(
        config.project_root,
        action="restored",
        kind="path_breach",
        task_id=task.numeric_id,
        tag=_loop._resolve_active_tag(config) or "master",
        restored=result.restored,
    )
    return True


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
    uncommitted_completions: set[int] | None = None,
    extra_allowed_paths: Sequence[str] = (),
    model_router: ModelRouter | None = None,
    escalated_tier_by_task: dict[int, ModelTier] | None = None,
    run_start_porcelain: str = "",
    consecutive_restored_paths: dict[str, int] | None = None,
    cycle_restored_paths: set[str] | None = None,
) -> str:
    """Repair one breach, reopen the owning task, or restore and continue.

    Returns ``clear`` when nothing was outside the allowlist, ``repaired``
    when the agent moved the extra paths back and the cycle can continue, or
    ``reopened`` when a done dependency was put back in progress and this
    cycle should stop before verification. Paths this task introduced are
    restored to the pre-task tree when the agent does not move them. A path
    that was already dirty when the task started (or at run start) still raises
    :class:`PathBreachError`.
    """
    from cyclopsctl import loop as _loop

    baseline = _local_commit_baseline(config, task)
    if baseline is None:
        return "clear"
    plan = _plan_local_task_commit(
        config,
        task,
        baseline,
        extra_allowed_paths=extra_allowed_paths,
        run_start_porcelain=run_start_porcelain,
    )
    if not plan.breaches:
        return "clear"
    owners = _done_dependency_owners_for(config, task.numeric_id)
    owned, other = split_breach_owners(plan.breaches, owners)
    original = plan.breaches
    tag = _loop._resolve_active_tag(config) or "master"
    agent_repaired = False
    agent_invoked = False
    if allow_repair and other:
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
        agent_invoked = True
        agent_failed = False
        try:
            session.run_verify_fix(_loop._agent_prompt(config, prompt, attach_ai_context=False))
        except AgentRunError:
            agent_failed = True
        plan = _plan_local_task_commit(
            config,
            task,
            baseline,
            extra_allowed_paths=extra_allowed_paths,
            run_start_porcelain=run_start_porcelain,
        )
        owned, other = split_breach_owners(plan.breaches, owners)
        if other and not _restore_other_breaches(
            config,
            task=task,
            paths=other,
            log=log,
            cycle_number=cycle_number,
            run_start_porcelain=run_start_porcelain,
            consecutive_restored_paths=consecutive_restored_paths,
            cycle_restored_paths=cycle_restored_paths,
        ):
            append_path_repair_log(
                config.project_root,
                tag=tag,
                task_id=task.numeric_id,
                breach_paths=original,
                action="aborted",
                remaining_paths=plan.breaches if not agent_failed else original,
            )
            _raise_path_breach(
                config,
                task=task,
                breaches=original if agent_failed else plan.breaches,
                get_task_by_id_fn=get_task_by_id_fn,
            )
        if not other and not agent_failed:
            agent_repaired = True
        plan = _plan_local_task_commit(
            config,
            task,
            baseline,
            extra_allowed_paths=extra_allowed_paths,
            run_start_porcelain=run_start_porcelain,
        )
        owned, other = split_breach_owners(plan.breaches, owners)
    elif other and not _restore_other_breaches(
        config,
        task=task,
        paths=other,
        log=log,
        cycle_number=cycle_number,
        run_start_porcelain=run_start_porcelain,
        consecutive_restored_paths=consecutive_restored_paths,
        cycle_restored_paths=cycle_restored_paths,
    ):
        _raise_path_breach(
            config,
            task=task,
            breaches=plan.breaches,
            get_task_by_id_fn=get_task_by_id_fn,
        )
    elif other:
        plan = _plan_local_task_commit(
            config,
            task,
            baseline,
            extra_allowed_paths=extra_allowed_paths,
            run_start_porcelain=run_start_porcelain,
        )
        owned, other = split_breach_owners(plan.breaches, owners)
    if other:
        _raise_path_breach(
            config,
            task=task,
            breaches=plan.breaches,
            get_task_by_id_fn=get_task_by_id_fn,
        )
    if owned:
        uncommitted = uncommitted_completions or set()
        if uncommitted and all(owner_id in uncommitted for owner_id in owned):
            owner_ids = tuple(sorted(owned))
            breach_paths = tuple(path for paths in owned.values() for path in paths)
            append_path_repair_log(
                config.project_root,
                tag=tag,
                task_id=task.numeric_id,
                breach_paths=original,
                action="aborted",
                remaining_paths=breach_paths,
            )
            raise ReopenUncommittedOwnerError(
                task.numeric_id,
                owner_task_ids=owner_ids,
                breach_paths=breach_paths,
            )
        _reopen_breach_owners(
            config,
            task=task,
            owned=owned,
            log=log,
            cycle_number=cycle_number,
            raw_get_next_task=raw_get_next_task,
            resume_exclude=resume_exclude,
            model_router=model_router,
            escalated_tier_by_task=escalated_tier_by_task,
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
        _loop._note_reopen_pairs(task.numeric_id, tuple(sorted(owned)))
        return "reopened"
    if agent_repaired:
        append_path_repair_log(
            config.project_root,
            tag=tag,
            task_id=task.numeric_id,
            breach_paths=original,
            action="repaired",
        )
    if agent_invoked:
        return "repaired"
    return "clear"


def _commit_verified_local_task(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    verification_result: VerificationResult | None,
    get_task_by_id_fn: GetTaskByIdFn,
    log: CycleLogger,
    cycle_number: int,
    extra_allowed_paths: Sequence[str] = (),
    run_start_porcelain: str = "",
) -> bool:
    """Stage the planner's paths after a passed or skipped verification.

    ``commit_per_task`` false, dry-run, and cloud tasks skip this step. A
    non-repo (no baseline file) finishes without a commit. Missing
    ``user.name`` / ``user.email`` and an empty stage list finish the task,
    delete the baseline, and do not commit. A still-red suite (only reached
    when ``on_failure`` is continue) does not commit, deletes the baseline,
    and still finishes. A failed ``git commit`` leaves the task in-progress,
    keeps the baseline, and does not advance the handover.

    Returns ``True`` when a local commit was created for this task.
    """
    from cyclopsctl import loop as _loop

    if config.dry_run or not config.git.commit_per_task or _loop._task_is_cloud(config, task):
        return False
    baseline = _local_commit_baseline(config, task)
    if verification_result is not None and not verification_result.passed:
        log.log_warning(
            f"Task {task.numeric_id}: verification failed; not committing.",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )
        if baseline is not None:
            delete_commit_baseline(baseline)
        return False
    if baseline is None:
        return False
    if not _loop.git_author_ident_configured(config.project_root):
        log.log_warning(
            f"Task {task.numeric_id}: git has no user.name or user.email; not committing.",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
        )
        delete_commit_baseline(baseline)
        return False
    plan = _plan_local_task_commit(
        config,
        task,
        baseline,
        extra_allowed_paths=extra_allowed_paths,
        run_start_porcelain=run_start_porcelain,
    )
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
        return False
    try:
        completed = _loop.commit_staged_plan(config.project_root, plan)
    except TaskCommitError as exc:
        print(str(exc), file=sys.stderr)
        _revert_done_to_in_progress(
            config,
            task=task,
            get_task_by_id_fn=get_task_by_id_fn,
        )
        raise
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
    return True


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
    from cyclopsctl import loop as _loop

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
        _loop._resolve_active_tag(config),
        task.numeric_id,
        on_warning=_warn,
    )
