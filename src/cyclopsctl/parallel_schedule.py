"""Choose a non-overlapping batch of local tasks for one cycle."""

from __future__ import annotations


def run_loop_setting_sources() -> list[str]:
    """``setting_sources`` for run-loop agents (empty list blocks cursor rules)."""
    return []

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cyclopsctl.git_summary import RunFn
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.prompt import (
    AiContextAttachment,
    HandoverTestBudget,
    compose_agent_prompt,
    render_synced_handover,
)
from cyclopsctl.routing import load_complexity_report
from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.tag_filename import sanitize_tag_filename
from cyclopsctl.host import MEMORY_HEADROOM_MIN_FRACTION, MemoryStatus
from cyclopsctl.cloud_executor import _porcelain_path
from cyclopsctl.task_commit import (
    _is_allowed,
    _is_denied,
    _is_worktree_allowed,
    _normalize_task_paths,
    capture_porcelain,
    commit_baseline_path,
    TaskCommitError,
    commit_staged_plan,
    delete_commit_baseline,
    ensure_commit_baseline,
    git_author_ident_configured,
    plan_task_commit,
    porcelain_paths_outside_denylist,
    read_commit_baseline,
    worktree_path_breaches,
)
from cyclopsctl.phases.selection import (
    PhasesContext,
    dependencies_satisfied,
    phase_is_open,
)
from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR
from cyclopsctl.tasks.paths import paths_overlap

MemoryStatusFn = Callable[[], MemoryStatus | None]


class DirtyMainCheckoutError(Exception):
    """A multi-task batch refused because the main checkout has uncommitted paths."""

    exit_code = 1

    def __init__(self, paths: tuple[str, ...]) -> None:
        self.paths = paths
        listed = ", ".join(paths)
        super().__init__(f"multi-task batch requires a clean main checkout: {listed}")


CleanMainFn = Callable[[tuple[int, ...], tuple[str, ...]], None]


class ParallelWorktreeError(Exception):
    """Detached worktree setup for a multi-task batch failed before agents start."""

    exit_code = 1

    def __init__(self, message: str) -> None:
        super().__init__(message)


class ParallelBatchIncompleteError(Exception):
    """A batch finished its other members, then stopped because one was parked or its commit failed."""

    exit_code = 1

    def __init__(self, *, parked: tuple[int, ...] = (), failed: tuple[int, ...] = ()) -> None:
        self.parked = parked
        self.failed = failed
        parts: list[str] = []
        if parked:
            parts.append("parked " + ", ".join(str(task_id) for task_id in parked))
        if failed:
            parts.append("commit failed " + ", ".join(str(task_id) for task_id in failed))
        detail = "; ".join(parts) if parts else "parked or uncommitted tasks"
        super().__init__(f"parallel batch incomplete: {detail}")


PARALLEL_UPDATE_MAIN_LINE = (
    "The implementation is already on the main checkout; "
    "do not edit files outside docs/, ai-context.md, CHANGELOG.md, and README.md."
)


PARALLEL_RECORDS_REL = Path(".cyclopsctl/parallel")
PARALLEL_PHASE_IMPLEMENTING = "implementing"
PARALLEL_PHASE_READY_TO_LAND = "ready-to-land"
PARALLEL_PHASE_PARKED = "parked"
PARALLEL_PARK_REASON_BREACH = "breach"
PARALLEL_PARK_REASON_CONFLICT = "conflict"


@dataclass(frozen=True)
class BatchPlan:
    """Tasks that run together, plus the log lines that explain the choice."""

    task_ids: tuple[int, ...]
    log_lines: tuple[str, ...]

    @property
    def slots_used(self) -> int:
        """Each member consumes one ``--cycles`` slot."""
        return len(self.task_ids)


def plan_local_batch(
    tasks: Sequence[Mapping[str, Any]],
    *,
    anchor_id: int,
    max_agents: int,
    cycles_remaining: int,
    pinned: bool = False,
    phases_ctx: PhasesContext | None = None,
    memory_status_fn: MemoryStatusFn | None = None,
    min_free_fraction: float = MEMORY_HEADROOM_MIN_FRACTION,
) -> BatchPlan:
    """Build a batch starting at ``anchor_id``.

    Partners are later pending tasks in numeric id order (the same order
    ``tasks next`` uses among pending tasks). The batch holds at most
    ``min(max_agents, cycles_remaining)`` tasks.
    """
    by_id = {_task_id(task): task for task in tasks if _task_id(task) is not None}
    anchor = by_id.get(anchor_id)
    if anchor is None:
        return BatchPlan(
            task_ids=(anchor_id,),
            log_lines=("running one at a time",),
        )

    reason = _single_reason(
        anchor,
        max_agents=max_agents,
        cycles_remaining=cycles_remaining,
        pinned=pinned,
    )
    if reason is not None:
        return BatchPlan(
            task_ids=(anchor_id,),
            log_lines=(f"running one at a time: {reason}",),
        )

    limit = min(max_agents, cycles_remaining)
    members: list[Mapping[str, Any]] = [anchor]
    lines: list[str] = []
    memory_checked = False
    memory_ok = True

    for candidate in _pending_after(tasks, anchor_id=anchor_id):
        if len(members) >= limit:
            break
        candidate_id = _task_id(candidate)
        assert candidate_id is not None
        if not dependencies_satisfied(candidate, tasks_by_id=_tasks_by_id(by_id)):
            lines.append(f"stop {candidate_id}: dependencies")
            break
        if not phase_is_open(candidate, phases_ctx):
            lines.append(f"stop {candidate_id}: phase")
            break
        if _is_cloud(candidate):
            lines.append(f"stop {candidate_id}: cloud task")
            break
        candidate_paths = _partner_paths(candidate)
        if candidate_paths is None:
            continue
        overlap_with = _first_overlap(candidate_paths, members)
        if overlap_with is not None:
            lines.append(f"skip {candidate_id}: paths overlap {overlap_with}")
            continue
        if len(members) == 1:
            if not memory_checked:
                memory_checked = True
                memory_ok = _memory_allows_partner(
                    memory_status_fn,
                    min_free_fraction=min_free_fraction,
                )
            if not memory_ok:
                lines.append("not enough free memory for a second agent")
                break
        members.append(candidate)

    ids = tuple(task_id for task in members if (task_id := _task_id(task)) is not None)
    if len(ids) == 1:
        lines.append("running one at a time")
    else:
        lines.append("batch: " + ", ".join(str(task_id) for task_id in ids))
    return BatchPlan(task_ids=ids, log_lines=tuple(lines))


def dirty_main_paths(
    project_root: Path,
    *,
    run_fn: RunFn | None = None,
) -> tuple[str, ...]:
    """Porcelain paths outside the per-task commit denylist."""
    porcelain = capture_porcelain(project_root, run_fn=run_fn)
    return porcelain_paths_outside_denylist(porcelain)


def render_clean_main_checkout_prompt(
    paths: tuple[str, ...],
    task_ids: tuple[int, ...],
) -> str:
    """One-shot prompt that may commit or delete dirt blocking a parallel batch.

    Cyclopsctl does not trust the reply. It re-reads porcelain and still
    refuses the batch when any listed class of path remains.
    """
    listed = "\n".join(f"- {path}" for path in paths)
    ids = ", ".join(str(task_id) for task_id in task_ids)
    return (
        "The main checkout is blocking a parallel batch of local tasks "
        f"({ids}). A batch of two or more cannot start while git status "
        "shows paths outside cyclopsctl's denylist. Worktree landing would "
        "mix this dirt with the task diffs.\n\n"
        "These paths are blocking the batch:\n"
        f"{listed}\n\n"
        "Make the checkout clean except for paths cyclopsctl already ignores: "
        "anything under `.cyclopsctl/`, `current-handover-prompt.md`, and "
        "`update-handover-prompt.md`. Leave those files alone.\n\n"
        "You may commit outstanding project files that are real work, in as "
        "few commits as the changes need. You may delete untracked junk that "
        "is not project source, such as temp directories, editor backups, and "
        "test leftovers.\n\n"
        "Do not push. Do not change git config. Do not amend or reset history. "
        "Do not commit secrets (`.env`, credentials, private keys). Do not edit "
        "the task queue, the handover prompts, or anything under `.cyclopsctl/`. "
        "Do not start the batch tasks.\n\n"
        "When you finish, `git status` should be empty or show only the ignored "
        "paths above. Cyclopsctl checks that itself and will still stop the "
        "batch if anything else remains."
    )


def ensure_clean_main_for_multi_task_batch(
    project_root: Path,
    task_ids: tuple[int, ...],
    *,
    run_fn: RunFn | None = None,
    recover_fn: CleanMainFn | None = None,
) -> None:
    """Refuse a batch of two or more when porcelain has paths outside the denylist.

    ``recover_fn`` may run once to commit or delete that dirt. The porcelain
    check runs again afterward. A tree that is still dirty raises
    ``DirtyMainCheckoutError`` and does not start the batch.
    """
    if len(task_ids) < 2:
        return
    paths = dirty_main_paths(project_root, run_fn=run_fn)
    if not paths:
        return
    if recover_fn is not None:
        recover_fn(task_ids, paths)
        paths = dirty_main_paths(project_root, run_fn=run_fn)
        if not paths:
            return
    print(str(DirtyMainCheckoutError(paths)), file=sys.stderr)
    raise DirtyMainCheckoutError(paths)


def parallel_worktree_path(project_root: Path, task_id: int) -> Path:
    """Sibling worktree directory for ``task_id`` (outside the main checkout)."""
    root = project_root.resolve()
    return root.parent / f"{root.name}.cyclopsctl-worktrees" / str(task_id)


def parallel_record_path(project_root: Path, tag: str, task_id: int) -> Path:
    """``.cyclopsctl/parallel/<tag>/<task-id>.json`` on the main checkout."""
    root = project_root.resolve()
    tag_dir = root / PARALLEL_RECORDS_REL / sanitize_tag_filename(tag)
    return tag_dir / f"{task_id}.json"


def ensure_parallel_worktrees_for_batch(
    project_root: Path,
    task_ids: tuple[int, ...],
    *,
    tag: str = "",
    run_fn: RunFn | None = None,
) -> None:
    """Create detached worktrees and parallel records for every batch member."""
    if len(task_ids) < 2:
        return
    runner = run_fn or _default_git_run_fn
    root = project_root.resolve()

    main_common = _git_common_dir(root, runner)
    if main_common is None:
        _fail_parallel_worktree("git repository not found for worktree setup")

    for task_id in task_ids:
        worktree_path = parallel_worktree_path(root, task_id)
        if not _worktree_path_allowed(worktree_path, root):
            _fail_parallel_worktree(
                f"worktree path must be outside the project: {worktree_path}"
            )
        if _is_registered_worktree(worktree_path, root, runner):
            _write_parallel_record(
                root,
                tag=tag,
                task_id=task_id,
                worktree_path=worktree_path,
                run_fn=runner,
            )
            continue
        if _sibling_inside_foreign_repo(worktree_path, main_common, runner):
            _fail_parallel_worktree(
                "worktree path sits inside a different git repository: "
                f"{worktree_path}"
            )
        _git_worktree_add_detach(worktree_path, root, runner)
        _write_parallel_record(
            root,
            tag=tag,
            task_id=task_id,
            worktree_path=worktree_path,
            run_fn=runner,
        )


PARALLEL_WORKTREE_HEADING = "## Parallel worktree"
_CURRENT_TASK_HEADING = "## Current Task:"


def render_parallel_worktree_handover(
    *,
    main_project_root: Path,
    worktree_root: Path,
    task_id: int,
    tag: str | None = None,
    current_handover: Path | None = None,
    complexity_report: Path | None = None,
    test_budget: HandoverTestBudget | None = None,
    show_task_fn: Callable[..., Any] | None = None,
) -> str:
    """Build an in-memory implementation handover for a worktree agent."""
    from cyclopsctl.bootstrap import (
        _complexity_for_task,
        _detect_git_branch,
        _hydrate_model_tier_from_report,
        _replace_complexity,
        _tech_stack_from_existing_handover,
        _verification_command_from_existing_handover,
        collect_done_cloud_dependency_results,
        config_project_fallback_name,
    )
    from cyclopsctl.config import DEFAULT_COMPLEXITY_REPORT, DEFAULT_CURRENT_HANDOVER
    from cyclopsctl.tasks.cli import TasksCliError, get_task_show_detail
    from cyclopsctl.tasks.store import TaskStoreError

    main = main_project_root.resolve()
    worktree = worktree_root.resolve()
    handover_path = current_handover or (main / DEFAULT_CURRENT_HANDOVER)
    report_path = complexity_report or (main / DEFAULT_COMPLEXITY_REPORT)
    loader = show_task_fn or get_task_show_detail
    try:
        task_detail = loader(main, str(task_id), tag=tag)
    except (TasksCliError, TaskStoreError) as exc:
        raise ParallelWorktreeError(
            f"cannot render parallel handover for task {task_id}: {exc}"
        ) from exc

    report = load_complexity_report(report_path)
    task_detail = _hydrate_model_tier_from_report(task_detail, report)
    complexity = _complexity_for_task(report, task_detail)
    if complexity is not None and task_detail.complexity != complexity:
        task_detail = _replace_complexity(task_detail, complexity)

    verification_command = (
        _verification_command_from_existing_handover(handover_path)
        or "python -m pytest"
    )
    done_cloud_dependencies = collect_done_cloud_dependency_results(
        main,
        tag,
        task_detail,
    )
    handover_text = render_synced_handover(
        task=task_detail,
        project_name=config_project_fallback_name(main),
        project_root=worktree,
        tech_stack=_tech_stack_from_existing_handover(handover_path)
        or "See ai-context.md",
        branch=_detect_git_branch(main),
        verification_command=verification_command,
        test_budget=test_budget,
        done_cloud_dependencies=done_cloud_dependencies,
    )
    return _inject_parallel_worktree_rules(handover_text, task_detail)


def compose_parallel_worktree_implementation_prompt(
    *,
    main_project_root: Path,
    worktree_root: Path,
    task_id: int,
    ai_context_path: Path,
    tag: str | None = None,
    current_handover: Path | None = None,
    complexity_report: Path | None = None,
    test_budget: HandoverTestBudget | None = None,
    require_ai_context: bool = False,
    max_chars: int | None = None,
    attach_ai_context: bool = True,
    show_task_fn: Callable[..., Any] | None = None,
) -> tuple[str, AiContextAttachment]:
    """``compose_agent_prompt`` for one batch member in its worktree."""
    from cyclopsctl.memory import facts_section_for_task
    from cyclopsctl.tasks.cli import TasksCliError, get_task_show_detail
    from cyclopsctl.tasks.store import TaskStoreError
    from cyclopsctl.tasks.types import NextTaskResult

    body = render_parallel_worktree_handover(
        main_project_root=main_project_root,
        worktree_root=worktree_root,
        task_id=task_id,
        tag=tag,
        current_handover=current_handover,
        complexity_report=complexity_report,
        test_budget=test_budget,
        show_task_fn=show_task_fn,
    )
    loader = show_task_fn or get_task_show_detail
    try:
        detail = loader(main_project_root, str(task_id), tag=tag)
    except (TasksCliError, TaskStoreError):
        detail = None
    task_for_facts: NextTaskResult | None = None
    if detail is not None:
        task_for_facts = NextTaskResult(
            task_id=str(task_id),
            title=detail.title,
            status=detail.status,
            priority=detail.priority,
            complexity=detail.complexity,
            tag=tag,
            description=detail.description,
        )
    facts_section = ""
    if attach_ai_context and task_for_facts is not None:
        facts_section = facts_section_for_task(
            main_project_root.resolve(),
            tag=tag,
            task=task_for_facts,
            show_task_fn=show_task_fn or get_task_show_detail,
        )
    topic_ids: list[str] | None = None
    if detail is not None:
        topic_ids = _resolve_and_store_member_topics(
            main_project_root,
            task_id=task_id,
            tag=tag,
            paths=list(detail.paths or []),
            title=detail.title or "",
            description=detail.description or "",
            details=detail.details or "",
            ai_context_path=ai_context_path,
        )
        from cyclopsctl.loop import upsert_attached_topics_section

        body = upsert_attached_topics_section(body, topic_ids)
    return compose_agent_prompt(
        body,
        ai_context_path,
        require_ai_context=require_ai_context,
        max_chars=max_chars,
        attach_ai_context=attach_ai_context,
        facts_section=facts_section,
        topic_ids=topic_ids if attach_ai_context else None,
    )


def _resolve_and_store_member_topics(
    project_root: Path,
    *,
    task_id: int,
    tag: str | None,
    paths: list[str],
    title: str,
    description: str,
    details: str,
    ai_context_path: Path,
) -> list[str]:
    """Resolve this member's topic ids and persist them on that task only."""
    from cyclopsctl.config import MemoryConfig
    from cyclopsctl.tasks.store import assign_task_topics
    from cyclopsctl.topics import resolve_topics

    memory = MemoryConfig()
    topics_dir = ai_context_path.parent / "ai-context" / "topics"
    selected, _dropped = resolve_topics(
        paths,
        title,
        description,
        details,
        topics_dir,
        memory.topics_per_task,
        memory.topic_max_chars,
        memory.topics_max_chars,
        task_id=str(task_id),
    )
    assign_task_topics(project_root, task_id, selected, tag=tag)
    return selected


def _stored_member_topic_ids(
    project_root: Path,
    task_id: int,
    tag: str | None,
) -> list[str] | None:
    from cyclopsctl.tasks.models import load_task_record
    from cyclopsctl.tasks.store import TaskStore, TaskStoreError

    try:
        records = TaskStore(project_root).load_tag_tasks(tag or "")
    except TaskStoreError:
        return None
    for record in records:
        raw_id = record.get("id")
        if raw_id is None or str(raw_id) != str(task_id):
            continue
        if "topics" not in record:
            return None
        try:
            return load_task_record(record).topics
        except ValueError:
            return None
    return None


def _parallel_worktree_rules_block(task: Mapping[str, Any] | Any) -> str:
    paths_raw = getattr(task, "paths", None)
    if paths_raw is None and isinstance(task, Mapping):
        raw = task.get("paths")
        paths = tuple(str(entry) for entry in raw) if isinstance(raw, list) else ()
    elif paths_raw:
        paths = tuple(str(entry) for entry in paths_raw)
    else:
        paths = ()

    path_lines = [f"- `{entry}`" for entry in paths] if paths else ["- (none declared)"]
    rules = [
        PARALLEL_WORKTREE_HEADING,
        "",
        "Your working directory is this git worktree, not the main checkout.",
        "",
        "### Path list",
        "",
        "Edit **only** these paths:",
        "",
        *path_lines,
        "",
        "- Do **not** edit anything under `.cyclopsctl/`.",
        "- Do **not** commit.",
        (
            "- If `current-handover-prompt.md` on the main checkout names a "
            "different task, ignore it."
        ),
        "- Do **not** create or modify the task store.",
        "- Do **not** run `cyclopsctl memory add` or `cyclopsctl tasks set-status`.",
        "",
    ]
    return "\n".join(rules)


def _inject_parallel_worktree_rules(handover_text: str, task: Any) -> str:
    block = _parallel_worktree_rules_block(task)
    if _CURRENT_TASK_HEADING in handover_text:
        return handover_text.replace(
            _CURRENT_TASK_HEADING,
            block + _CURRENT_TASK_HEADING,
            1,
        )
    return handover_text.rstrip() + "\n\n" + block


def _fail_parallel_worktree(message: str) -> None:
    print(message, file=sys.stderr)
    raise ParallelWorktreeError(message)


def _default_git_run_fn(
    args: list[str],
    *,
    cwd: Path,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    return run_text(args, cwd=str(cwd), timeout=timeout)


def _git_toplevel(directory: Path, run_fn: RunFn) -> Path | None:
    try:
        completed = run_fn(
            ["git", "-C", str(directory), "rev-parse", "--show-toplevel"],
            cwd=directory,
            timeout=30.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    text = (completed.stdout or "").strip()
    if not text:
        return None
    return Path(text).resolve()


def _git_common_dir(directory: Path, run_fn: RunFn) -> Path | None:
    try:
        completed = run_fn(
            ["git", "-C", str(directory), "rev-parse", "--git-common-dir"],
            cwd=directory,
            timeout=30.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    text = (completed.stdout or "").strip()
    if not text:
        return None
    raw = Path(text)
    if not raw.is_absolute():
        raw = (directory / raw).resolve()
    else:
        raw = raw.resolve()
    return raw


def _worktree_path_allowed(worktree_path: Path, project_root: Path) -> bool:
    root = project_root.resolve()
    resolved = worktree_path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        pass
    else:
        return False
    cyclopsctl = root / ".cyclopsctl"
    try:
        resolved.relative_to(cyclopsctl)
    except ValueError:
        return True
    return False


def _sibling_inside_foreign_repo(
    worktree_path: Path,
    main_common: Path,
    run_fn: RunFn,
) -> bool:
    main = main_common.resolve()
    target = worktree_path.resolve()
    current: Path | None = target
    while current is not None:
        common = _git_common_dir(current, run_fn)
        if common is not None and common != main:
            top = _git_toplevel(current, run_fn)
            if top is not None and _path_under_tree(target, top):
                return True
        if current == main or current.parent == current:
            break
        current = current.parent
    return False


def _path_under_tree(path: Path, toplevel: Path) -> bool:
    resolved = path.resolve()
    top = toplevel.resolve()
    return resolved == top or top in resolved.parents


def _registered_worktree_paths(
    project_root: Path,
    run_fn: RunFn,
) -> set[Path]:
    try:
        completed = run_fn(
            ["git", "worktree", "list", "--porcelain"],
            cwd=project_root,
            timeout=30.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return set()
    if completed.returncode != 0:
        return set()
    paths: set[Path] = set()
    for line in (completed.stdout or "").splitlines():
        if line.startswith("worktree "):
            paths.add(Path(line.removeprefix("worktree ").strip()).resolve())
    return paths


def _is_registered_worktree(
    worktree_path: Path,
    project_root: Path,
    run_fn: RunFn,
) -> bool:
    return worktree_path.resolve() in _registered_worktree_paths(project_root, run_fn)


def _git_worktree_add_detach(
    worktree_path: Path,
    project_root: Path,
    run_fn: RunFn,
) -> None:
    worktree_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        completed = run_fn(
            ["git", "worktree", "add", "--detach", str(worktree_path), "HEAD"],
            cwd=project_root,
            timeout=120.0,
        )
    except FileNotFoundError as exc:
        _fail_parallel_worktree(f"git not available for worktree setup: {exc}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        _fail_parallel_worktree(f"git worktree add failed: {exc}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        message = "git worktree add failed"
        if detail:
            message = f"{message}: {detail}"
        _fail_parallel_worktree(message)


def _git_rev_parse(directory: Path, ref: str, run_fn: RunFn) -> str | None:
    try:
        completed = run_fn(
            ["git", "rev-parse", ref],
            cwd=directory,
            timeout=30.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    text = (completed.stdout or "").strip()
    return text or None


def _write_parallel_record(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    worktree_path: Path,
    run_fn: RunFn | None = None,
) -> Path:
    runner = run_fn or _default_git_run_fn
    record_path = parallel_record_path(project_root, tag, task_id)
    existing = load_parallel_record(project_root, tag, task_id)
    baseline_commit: str | None = None
    if existing and isinstance(existing.get("baselineCommit"), str):
        candidate = existing["baselineCommit"].strip()
        if candidate:
            baseline_commit = candidate
    if baseline_commit is None:
        baseline_commit = _git_rev_parse(worktree_path, "HEAD", runner)
    if baseline_commit is None:
        baseline_commit = _git_rev_parse(project_root, "HEAD", runner)
    payload: dict[str, Any] = {
        "worktreePath": worktree_path.resolve().as_posix(),
        "taskId": task_id,
        "phase": PARALLEL_PHASE_IMPLEMENTING,
    }
    if baseline_commit:
        payload["baselineCommit"] = baseline_commit
    write_atomic(record_path, json.dumps(payload, indent=2) + "\n")
    return record_path


def worktree_paths_changed_since(
    worktree: Path,
    baseline_commit: str,
    *,
    run_fn: RunFn | None = None,
) -> tuple[str, ...]:
    """Tracked and untracked paths that differ from ``baseline_commit``."""
    runner = run_fn or _default_git_run_fn
    paths: set[str] = set()
    try:
        completed = runner(
            ["git", "diff", "--name-only", baseline_commit],
            cwd=worktree,
            timeout=60.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        completed = None
    if completed is not None and completed.returncode == 0:
        for line in (completed.stdout or "").splitlines():
            normalized = line.strip().replace("\\", "/")
            if normalized:
                paths.add(normalized)
    try:
        completed = runner(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=worktree,
            timeout=60.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        completed = None
    if completed is not None and completed.returncode == 0:
        for line in (completed.stdout or "").splitlines():
            normalized = line.strip().replace("\\", "/")
            if normalized:
                paths.add(normalized)
    return tuple(sorted(paths))


def discard_ignored_worktree_changes(
    worktree: Path,
    baseline: str,
    paths: Sequence[str],
    runner: RunFn,
) -> None:
    """Restore handover files, secrets, and orchestrator state in a worktree.

    Untracked handover backups are deleted. A failed checkout of a path that
    was never in ``baseline`` deletes the worktree file.
    """
    from cyclopsctl.task_commit import is_ignored_worktree_noise

    if not baseline:
        return
    for raw in paths:
        path = raw.replace("\\", "/").strip().strip("/")
        if not path or not is_ignored_worktree_noise(path):
            continue
        try:
            completed = runner(
                ["git", "checkout", baseline, "--", path],
                cwd=worktree,
                timeout=60.0,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            completed = None
        if completed is not None and completed.returncode == 0:
            continue
        target = worktree / path
        if target.is_file() or target.is_symlink():
            target.unlink(missing_ok=True)


def parallel_worktree_path_breaches(
    worktree: Path,
    task_paths: list[str] | None,
    *,
    baseline_commit: str | None = None,
    record: Mapping[str, Any] | None = None,
    run_fn: RunFn | None = None,
) -> tuple[str, ...]:
    """Return breach paths for a worktree diff against its creation commit."""
    commit = baseline_commit
    if not commit and record is not None:
        raw = record.get("baselineCommit")
        if isinstance(raw, str) and raw.strip():
            commit = raw.strip()
    if not commit:
        commit = _git_rev_parse(worktree, "HEAD", run_fn or _default_git_run_fn)
    if not commit:
        return ()
    changed = worktree_paths_changed_since(worktree, commit, run_fn=run_fn)
    return worktree_path_breaches(changed, task_paths)


def release_parallel_record(project_root: Path, tag: str, task_id: int) -> bool:
    """Delete one parallel record. The worktree directory is left in place.

    Used when ``max_agents`` is 1 so a leftover worktree cannot pull the task
    back onto the parallel path.
    """
    path = parallel_record_path(project_root, tag, task_id)
    if not path.is_file():
        return False
    path.unlink()
    return True


def load_parallel_record(
    project_root: Path,
    tag: str,
    task_id: int,
) -> dict[str, Any] | None:
    """Read one parallel record, or None when the file is missing or invalid."""
    path = parallel_record_path(project_root, tag, task_id)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def write_parallel_record_phase(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    phase: str,
    worktree_path: Path | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Update phase (and optional fields) on the task's parallel record."""
    current = load_parallel_record(project_root, tag, task_id) or {}
    path = worktree_path or parallel_worktree_path(project_root, task_id)
    stored = current.get("worktreePath")
    payload: dict[str, Any] = {
        "worktreePath": stored if isinstance(stored, str) and stored else path.resolve().as_posix(),
        "taskId": task_id,
        "phase": phase,
    }
    if phase != PARALLEL_PHASE_IMPLEMENTING:
        for key, value in current.items():
            if key not in payload:
                payload[key] = value
    if phase == PARALLEL_PHASE_IMPLEMENTING:
        baseline = current.get("baselineCommit")
        if isinstance(baseline, str) and baseline.strip():
            payload["baselineCommit"] = baseline.strip()
        payload.pop("resumeVerify", None)
    if extra:
        payload.update(extra)
    if phase == PARALLEL_PHASE_IMPLEMENTING:
        payload.pop("skipCommit", None)
        payload.pop("verificationFailed", None)
        payload.pop("reason", None)
        payload.pop("breachPaths", None)
        payload.pop("conflictPaths", None)
    record_path = parallel_record_path(project_root, tag, task_id)
    write_atomic(record_path, json.dumps(payload, indent=2) + "\n")


def prepend_worktree_pythonpath(worktree: Path, existing: str | None) -> str:
    """`<worktree>/src` (when present) then `<worktree>`, in front of ``existing``."""
    root = worktree.resolve()
    parts: list[str] = []
    src = root / "src"
    if src.is_dir():
        parts.append(str(src))
    parts.append(str(root))
    if existing:
        parts.append(existing)
    return os.pathsep.join(parts)


def worktree_subprocess_env(
    worktree: Path,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Environment for a verification subprocess rooted at ``worktree``."""
    env = dict(base if base is not None else os.environ)
    env["PYTHONPATH"] = prepend_worktree_pythonpath(worktree, env.get("PYTHONPATH"))
    return env


def parallel_verification_log_path(
    project_root: Path,
    task_id: int,
    cycle_number: int,
    *,
    flake: bool = False,
    attempt: int = 0,
) -> Path:
    """Main-checkout log ``verify-task-<id>-cycle-<N>.log`` plus flake or fix suffix."""
    stem = f"verify-task-{task_id}-cycle-{cycle_number}"
    if flake:
        stem += "-flake"
    elif attempt:
        stem += f"-fix{attempt}"
    return project_root / ".cyclopsctl" / "logs" / f"{stem}.log"


class ParallelAgentHandle:
    """One worktree implementation agent sharing the process bridge."""

    def wait(self) -> None:
        """Block until this agent finishes implementation."""

    def cancel(self) -> None:
        """Cancel the in-flight implementation run."""

    def run_verify_fix(self, prompt: str) -> None:
        """Same agent, verification-fix prompt. Default: no fix round."""


@dataclass(frozen=True)
class ParallelVerifyOutcome:
    """Per-task result after the serialized verification lock."""

    task_id: int
    ready_to_land: bool
    skip_commit: bool
    passed: bool | None


def _ordinary_verification_failure(result: Any) -> bool:
    return (
        not result.passed
        and not result.timed_out
        and not result.interrupted
        and result.launch_error is None
        and result.exit_code not in (0, None)
    )


def _verify_one_worktree(
    *,
    project_root: Path,
    worktree: Path,
    task_id: int,
    cycle_number: int,
    command: str,
    handle: ParallelAgentHandle,
    max_fix_attempts: int,
    timeout_seconds: float | None,
    max_memory_bytes: int | None,
    max_process_memory_bytes: int | None,
    base_env: Mapping[str, str] | None,
    run_command: Callable[..., Any],
    stop_requested: Callable[[], bool] | None,
    on_phase: Callable[[str, str, str], None] | None = None,
) -> tuple[Any, bool]:
    """Run the suite, one flake retry, then verify-fix, all with worktree cwd.

    The second value is true when the flake retry passed.
    """
    from cyclopsctl.verification import build_verification_fix_prompt

    env = worktree_subprocess_env(worktree, base_env)

    def _emit(phase: str, detail: str = "") -> None:
        if on_phase is not None:
            on_phase(str(task_id), phase, detail)

    def _invoke(log_path: Path) -> Any:
        _emit("verifying", log_path.name)
        return run_command(
            command,
            project_root=worktree,
            log_path=log_path,
            timeout_seconds=timeout_seconds,
            max_memory_bytes=max_memory_bytes,
            max_process_memory_bytes=max_process_memory_bytes,
            env=env,
            stop_requested=stop_requested,
        )

    result = _invoke(parallel_verification_log_path(project_root, task_id, cycle_number))
    if result.passed:
        return result, False
    if _ordinary_verification_failure(result):
        result = _invoke(
            parallel_verification_log_path(
                project_root, task_id, cycle_number, flake=True
            )
        )
        if result.passed:
            return result, True
    for attempt in range(1, max_fix_attempts + 1):
        prompt = build_verification_fix_prompt(
            result,
            task_id=task_id,
            attempt=attempt,
            max_attempts=max_fix_attempts,
        )
        _emit("verify-fix", "")
        handle.run_verify_fix(prompt)
        result = _invoke(
            parallel_verification_log_path(
                project_root, task_id, cycle_number, attempt=attempt
            )
        )
        if result.passed:
            return result, False
    return result, False


TaskPathsFn = Callable[[int], list[str] | None]
GitRunFn = Callable[..., subprocess.CompletedProcess[str]]


def paths_to_land(
    changed_paths: Sequence[str],
    task_paths: list[str] | None,
) -> tuple[str, ...]:
    """Changed paths limited to the task allowlist, excluding the commit denylist.

    A companion lockfile of a listed manifest is included (same rule as
    :func:`cyclopsctl.task_commit.worktree_path_breaches`). Empty or missing
    ``task_paths`` selects nothing.
    """
    allowed = _normalize_task_paths(task_paths)
    selected: list[str] = []
    for raw in changed_paths:
        path = raw.replace("\\", "/").strip().strip("/")
        if not path or _is_denied(path):
            continue
        if not allowed or not _is_worktree_allowed(path, allowed):
            continue
        selected.append(path)
    return tuple(sorted(set(selected)))


def _untracked_paths(worktree: Path, runner: RunFn) -> set[str]:
    try:
        completed = runner(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=worktree,
            timeout=60.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return set()
    if completed.returncode != 0:
        return set()
    found: set[str] = set()
    for line in (completed.stdout or "").splitlines():
        normalized = line.strip().replace("\\", "/")
        if normalized:
            found.add(normalized)
    return found


def _tracked_diff(worktree: Path, baseline: str, paths: Sequence[str], runner: RunFn) -> str | None:
    if not paths:
        return ""
    try:
        completed = runner(
            ["git", "diff", "--binary", "--no-renames", baseline, "--", *paths],
            cwd=worktree,
            timeout=60.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout or ""


def _apply_patch(main: Path, patch: str) -> bool:
    """Return True when ``git apply`` accepts the patch. Empty patch succeeds.

    A patch that is already on the main checkout also succeeds. A resume after
    a failed commit must not park the task for re-applying its own diff.
    ``--ignore-whitespace`` lets a CRLF checkout take an LF patch.
    """
    if not patch.strip():
        return True
    if _patch_already_applied(main, patch):
        return True
    for check in (True, False):
        args = ["git", "apply", "--whitespace=nowarn", "--ignore-whitespace"]
        if check:
            args.append("--check")
        try:
            completed = run_text(
                args,
                cwd=str(main),
                input_text=patch,
                timeout=60.0,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            return False
        if completed.returncode != 0:
            return False
    return True


def _patch_already_applied(main: Path, patch: str) -> bool:
    try:
        completed = run_text(
            [
                "git",
                "apply",
                "--reverse",
                "--check",
                "--whitespace=nowarn",
                "--ignore-whitespace",
            ],
            cwd=str(main),
            input_text=patch,
            timeout=60.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def _path_in_head(main: Path, path: str, runner: RunFn) -> bool:
    try:
        completed = runner(
            ["git", "cat-file", "-e", f"HEAD:{path}"],
            cwd=main,
            timeout=30.0,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def _restore_main_paths(main: Path, paths: Sequence[str], runner: RunFn) -> None:
    """Put ``paths`` back to ``HEAD``. Drop files that HEAD does not contain."""
    tracked = [path for path in paths if _path_in_head(main, path, runner)]
    if tracked:
        try:
            runner(
                ["git", "checkout", "HEAD", "--", *tracked],
                cwd=main,
                timeout=60.0,
            )
        except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
            pass
    for path in paths:
        if path in tracked:
            continue
        target = main / path
        if target.is_file() or target.is_symlink():
            target.unlink(missing_ok=True)
        elif target.is_dir():
            shutil.rmtree(target, ignore_errors=True)


def _copy_untracked(worktree: Path, main: Path, paths: Sequence[str]) -> bool:
    """Copy untracked files. False when a destination already has different bytes."""
    for path in paths:
        source = worktree / path
        dest = main / path
        if not source.is_file():
            return False
        if dest.exists():
            if dest.is_file() and dest.read_bytes() == source.read_bytes():
                continue
            return False
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
    return True


def _park_conflict(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    worktree: Path,
    paths: Sequence[str],
) -> None:
    listed = ", ".join(paths)
    print(f"Task {task_id}: apply conflict: {listed}", file=sys.stderr)
    write_parallel_record_phase(
        project_root,
        tag=tag,
        task_id=task_id,
        phase=PARALLEL_PHASE_PARKED,
        worktree_path=worktree,
        extra={
            "reason": PARALLEL_PARK_REASON_CONFLICT,
            "conflictPaths": list(paths),
        },
    )


def land_ready_worktrees(
    project_root: Path,
    *,
    tag: str,
    task_ids: Sequence[int],
    task_paths_for: TaskPathsFn | None = None,
    git_run_fn: RunFn | None = None,
    on_phase: Callable[[str, str, str], None] | None = None,
) -> None:
    """Copy each ready-to-land worktree diff onto the main checkout.

    Members are applied in ascending task id. A conflict restores the touched
    paths to ``HEAD``, parks that record, and continues with the other tasks.
    The update phase and the per-task commit run later, on the main checkout.
    Porcelain baselines for ready tasks are captured here, before any apply.
    """
    runner = git_run_fn or _default_git_run_fn
    root = project_root.resolve()
    for task_id in sorted(task_ids):
        record = load_parallel_record(root, tag, task_id)
        if record is None or record.get("phase") != PARALLEL_PHASE_READY_TO_LAND:
            continue
        ensure_commit_baseline(root, tag, task_id, run_fn=runner)
    for task_id in sorted(task_ids):
        record = load_parallel_record(root, tag, task_id)
        if record is None or record.get("phase") != PARALLEL_PHASE_READY_TO_LAND:
            continue
        raw_worktree = record.get("worktreePath")
        worktree = Path(raw_worktree) if isinstance(raw_worktree, str) and raw_worktree else parallel_worktree_path(root, task_id)
        baseline = record.get("baselineCommit")
        commit = baseline.strip() if isinstance(baseline, str) else ""
        if not commit:
            commit = _git_rev_parse(worktree, "HEAD", runner) or ""
        task_paths = task_paths_for(task_id) if task_paths_for is not None else None
        changed = worktree_paths_changed_since(worktree, commit, run_fn=runner) if commit else ()
        selected = paths_to_land(changed, task_paths if isinstance(task_paths, list) else None)
        if not selected:
            continue
        untracked = _untracked_paths(worktree, runner)
        tracked = [path for path in selected if path not in untracked]
        copied = [path for path in selected if path in untracked]
        patch = _tracked_diff(worktree, commit, tracked, runner) if commit else None
        if patch is None or not _apply_patch(root, patch):
            _restore_main_paths(root, selected, runner)
            _park_conflict(root, tag=tag, task_id=task_id, worktree=worktree, paths=selected)
            if on_phase is not None:
                on_phase(
                    str(task_id),
                    PARALLEL_PHASE_PARKED,
                    PARALLEL_PARK_REASON_CONFLICT + "\n" + "\n".join(selected),
                )
            continue
        if not _copy_untracked(worktree, root, copied):
            _restore_main_paths(root, selected, runner)
            _park_conflict(root, tag=tag, task_id=task_id, worktree=worktree, paths=selected)
            if on_phase is not None:
                on_phase(
                    str(task_id),
                    PARALLEL_PHASE_PARKED,
                    PARALLEL_PARK_REASON_CONFLICT + "\n" + "\n".join(selected),
                )


UpdateFn = Callable[[int, str], None]


def parallel_main_update_prompt(update_body: str) -> str:
    """Normal update prompt plus the main-checkout bookkeeping line."""
    return f"{update_body.rstrip()}\n\n{PARALLEL_UPDATE_MAIN_LINE}\n"


def compose_parallel_main_update_prompt(
    update_body: str,
    *,
    project_root: Path,
    task_id: int,
    tag: str | None = None,
    ai_context_path: Path | None = None,
    attach_ai_context: bool = True,
) -> str:
    """Update prompt for a new main-checkout session.

    The worktree implementation agent is already closed, so this session needs
    its own copy of policy and that task's topic bodies. The update block names
    topic ids and does not repeat their bodies.
    """
    from cyclopsctl.loop import compose_update_phase_message

    topic_ids = _stored_member_topic_ids(project_root, task_id, tag)
    message = compose_update_phase_message(
        parallel_main_update_prompt(update_body),
        topic_ids,
    )
    context_path = ai_context_path or (project_root / "ai-context.md")
    composed, _attachment = compose_agent_prompt(
        message,
        context_path,
        attach_ai_context=attach_ai_context,
        topic_ids=topic_ids,
    )
    return composed


def _absorb_porcelain(baseline: str, current: str, absorb: set[str]) -> str:
    """Treat ``absorb`` paths as unchanged by copying their current porcelain lines."""
    if not absorb:
        return baseline
    current_lines: dict[str, str] = {}
    for line in current.splitlines():
        if len(line) < 4:
            continue
        path = _porcelain_path(line)
        if path in absorb:
            current_lines[path] = line
    kept: list[str] = []
    seen: set[str] = set()
    for line in baseline.splitlines():
        if len(line) < 4:
            kept.append(line)
            continue
        path = _porcelain_path(line)
        if path in absorb and path in current_lines:
            kept.append(current_lines[path])
            seen.add(path)
        else:
            kept.append(line)
    for path, line in current_lines.items():
        if path not in seen:
            kept.append(line)
    text = "\n".join(kept)
    return f"{text}\n" if text else ""


def parallel_record_task_ids(project_root: Path, tag: str) -> tuple[int, ...]:
    """Task ids that still have a parallel record for ``tag``."""
    tag_dir = project_root.resolve() / PARALLEL_RECORDS_REL / sanitize_tag_filename(tag)
    if not tag_dir.is_dir():
        return ()
    ids: list[int] = []
    for path in tag_dir.glob("*.json"):
        try:
            ids.append(int(path.stem))
        except ValueError:
            continue
    return tuple(sorted(set(ids)))


def _foreign_member_paths(
    path: str,
    task_id: int,
    task_ids: Sequence[int],
    task_paths_for: TaskPathsFn | None,
) -> bool:
    """True when ``path`` sits in another batch member's path list and not this task's."""
    mine = task_paths_for(task_id) if task_paths_for is not None else None
    mine_paths = _normalize_task_paths(mine if isinstance(mine, list) else None)
    if _is_allowed(path, mine_paths):
        return False
    for other_id in task_ids:
        if other_id == task_id or task_paths_for is None:
            continue
        other = task_paths_for(other_id)
        allowed = _normalize_task_paths(other if isinstance(other, list) else None)
        if allowed and _is_worktree_allowed(path, allowed):
            return True
    return False


def _remove_parallel_worktree(main: Path, worktree: Path, runner: RunFn) -> None:
    if not worktree.exists():
        return
    try:
        runner(
            ["git", "worktree", "remove", "--force", str(worktree)],
            cwd=main,
            timeout=60.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return


def _advance_main_handover(
    project_root: Path,
    *,
    tag: str,
    finished_task_id: int,
) -> None:
    from cyclopsctl.bootstrap import write_next_handover
    from cyclopsctl.tasks.cli import get_next_task, get_task_show_detail

    write_next_handover(
        project_root=project_root,
        current_handover=project_root / "current-handover-prompt.md",
        complexity_report=project_root / ".cyclopsctl" / "reports" / "complexity-report.json",
        tag=tag,
        get_next_task_fn=get_next_task,
        show_task_fn=get_task_show_detail,
        exclude_task_ids={finished_task_id},
    )


def _task_title(project_root: Path, tag: str, task_id: int) -> str:
    from cyclopsctl.tasks.cli import get_task_by_id

    try:
        lookup = get_task_by_id(project_root, str(task_id), tag=tag)
    except Exception:
        return ""
    if not lookup.found or lookup.task is None:
        return ""
    title = getattr(lookup.task, "title", "")
    return title if isinstance(title, str) else ""


def finish_landed_tasks(
    project_root: Path,
    *,
    tag: str,
    task_ids: Sequence[int],
    update_body: str,
    update_fn: UpdateFn,
    task_paths_for: TaskPathsFn | None = None,
    commit_per_task: bool = True,
    record_flake_facts: bool = True,
    git_run_fn: RunFn | None = None,
    on_phase: Callable[[str, str, str], None] | None = None,
) -> None:
    """Update, commit, and clear each task whose diff landed on the main checkout.

    Members run in ascending id order. The update callable is invoked with the
    main-checkout prompt and must edit the main repo only. A parked member or a
    failed commit is left in place; the other ready members still finish, then
    ``ParallelBatchIncompleteError`` is raised.
    """
    from cyclopsctl.memory import record_runtime_fact
    from cyclopsctl.tasks.cli import DONE_STATUS, set_task_status

    root = project_root.resolve()
    runner = git_run_fn or _default_git_run_fn
    skipped_dirty: set[str] = set()
    parked: list[int] = []
    failed: list[int] = []
    ordered = sorted(task_ids)
    known_ids = tuple(dict.fromkeys([*ordered, *parallel_record_task_ids(root, tag)]))

    for task_id in ordered:
        record = load_parallel_record(root, tag, task_id)
        if record is None:
            continue
        if record.get("phase") == PARALLEL_PHASE_PARKED:
            parked.append(task_id)
            continue
        if record.get("phase") != PARALLEL_PHASE_READY_TO_LAND:
            continue

        def _emit(phase: str, detail: str = "") -> None:
            if on_phase is not None:
                on_phase(str(task_id), phase, detail)

        _emit("update", "")
        try:
            update_fn(
                task_id,
                compose_parallel_main_update_prompt(
                    update_body,
                    project_root=root,
                    task_id=task_id,
                    tag=tag,
                    attach_ai_context=True,
                ),
            )
        except Exception:
            _emit("update", "failed")
            failed.append(task_id)
            continue
        raw_worktree = record.get("worktreePath")
        worktree = (
            Path(raw_worktree)
            if isinstance(raw_worktree, str) and raw_worktree
            else parallel_worktree_path(root, task_id)
        )
        baseline_path = commit_baseline_path(root, tag, task_id)
        skip_commit = bool(record.get("skipCommit")) or not commit_per_task
        no_identity = commit_per_task and not git_author_ident_configured(root, run_fn=runner)
        current = capture_porcelain(root, run_fn=runner)
        absorb = set(skipped_dirty)
        for line in current.splitlines():
            if len(line) < 4:
                continue
            path = _porcelain_path(line)
            if path and _foreign_member_paths(path, task_id, known_ids, task_paths_for):
                absorb.add(path)
        plan = None
        if baseline_path.is_file():
            plan = plan_task_commit(
                _absorb_porcelain(read_commit_baseline(baseline_path), current, absorb),
                current,
                task_paths_for(task_id) if task_paths_for is not None else None,
                task_id=task_id,
                title=_task_title(root, tag, task_id),
            )
        if plan is not None and (skip_commit or no_identity):
            skipped_dirty.update(plan.stage_paths)
        commit_failed = False
        if plan is not None and not skip_commit and not no_identity:
            if plan.breaches:
                print(
                    f"Task {task_id}: path breach: {', '.join(plan.breaches)}",
                    file=sys.stderr,
                )
                failed.append(task_id)
                commit_failed = True
            elif plan.stage_paths:
                try:
                    completed = commit_staged_plan(root, plan, run_fn=runner)
                except TaskCommitError as exc:
                    print(str(exc), file=sys.stderr)
                    failed.append(task_id)
                    commit_failed = True
                else:
                    if completed.returncode != 0:
                        detail = (completed.stderr or completed.stdout or "").strip()
                        print(detail or f"Task {task_id}: git commit failed", file=sys.stderr)
                        failed.append(task_id)
                        commit_failed = True
        if commit_failed:
            _emit("update", "failed")
            continue
        try:
            set_task_status(root, str(task_id), DONE_STATUS, tag=tag)
        except Exception as exc:
            print(f"Task {task_id}: could not mark done: {exc}", file=sys.stderr)
            failed.append(task_id)
            _emit("update", "failed")
            continue
        if record_flake_facts and record.get("flakeRetry"):
            record_runtime_fact(
                root,
                (
                    f"Task {task_id}: verification failed once and passed on an "
                    "immediate rerun with no agent fix."
                ),
                source_task=task_id,
                extra_tags=("verification", "flaky"),
            )
        try:
            _advance_main_handover(root, tag=tag, finished_task_id=task_id)
        except Exception as exc:
            print(f"Task {task_id}: could not advance handover: {exc}", file=sys.stderr)
        _remove_parallel_worktree(root, worktree, runner)
        parallel_record_path(root, tag, task_id).unlink(missing_ok=True)
        if baseline_path.is_file():
            delete_commit_baseline(baseline_path)
        if skip_commit:
            _emit("done", "not committing")
        else:
            _emit("done", "")

    if parked or failed:
        raise ParallelBatchIncompleteError(parked=tuple(parked), failed=tuple(failed))


def _record_worktree(project_root: Path, record: Mapping[str, Any], task_id: int) -> Path:
    raw = record.get("worktreePath")
    if isinstance(raw, str) and raw.strip():
        return Path(raw)
    return parallel_worktree_path(project_root, task_id)


def prepare_parallel_resume(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    status: str | None,
) -> str:
    """Classify an in-progress parallel record for the next run.

    Returns ``implement``, ``apply``, ``conflict``, ``main``, or ``none``.
    ``main`` means the worktree is gone: the record is deleted so the caller
    starts a normal implementation on the main checkout. ``conflict`` is flipped
    to ``ready-to-land`` so the caller retries apply once. ``implement`` reuses
    the worktree and the original baseline.
    """
    if (status or "").strip().lower() != "in-progress":
        return "none"
    record = load_parallel_record(project_root, tag, task_id)
    if record is None:
        return "none"
    worktree = _record_worktree(project_root, record, task_id)
    if not worktree.is_dir():
        parallel_record_path(project_root, tag, task_id).unlink(missing_ok=True)
        return "main"
    phase = record.get("phase")
    reason = record.get("reason")
    if phase == PARALLEL_PHASE_IMPLEMENTING or (
        phase == PARALLEL_PHASE_PARKED and reason == PARALLEL_PARK_REASON_BREACH
    ):
        write_parallel_record_phase(
            project_root,
            tag=tag,
            task_id=task_id,
            phase=PARALLEL_PHASE_IMPLEMENTING,
            worktree_path=worktree,
        )
        return "implement"
    if phase == PARALLEL_PHASE_READY_TO_LAND:
        return "apply"
    if phase == PARALLEL_PHASE_PARKED and reason == PARALLEL_PARK_REASON_CONFLICT:
        write_parallel_record_phase(
            project_root,
            tag=tag,
            task_id=task_id,
            phase=PARALLEL_PHASE_READY_TO_LAND,
            worktree_path=worktree,
        )
        return "conflict"
    return "none"


def _resume_kind_after_ignored_breach(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    status: str | None,
    task_paths_for: TaskPathsFn | None,
) -> str | None:
    """Resume verification when a park was only handover or orchestrator noise.

    Returns ``verify`` after reverting those paths, or ``None`` so the normal
    resume classification runs. A real path breach still re-implements.
    """
    if (status or "").strip().lower() != "in-progress":
        return None
    record = load_parallel_record(project_root, tag, task_id)
    if record is None:
        return None
    if record.get("phase") != PARALLEL_PHASE_PARKED:
        return None
    if record.get("reason") != PARALLEL_PARK_REASON_BREACH:
        return None
    from cyclopsctl.task_commit import is_ignored_worktree_noise

    raw_breaches = record.get("breachPaths")
    if isinstance(raw_breaches, list):
        for raw in raw_breaches:
            if not isinstance(raw, str):
                return None
            path = raw.replace("\\", "/").strip().strip("/")
            if path and not is_ignored_worktree_noise(path):
                return None
    elif raw_breaches is not None:
        return None
    worktree = _record_worktree(project_root, record, task_id)
    if not worktree.is_dir():
        return None
    raw_baseline = record.get("baselineCommit")
    baseline = raw_baseline.strip() if isinstance(raw_baseline, str) else ""
    if not baseline:
        return None
    runner = _default_git_run_fn
    changed = worktree_paths_changed_since(worktree, baseline, run_fn=runner)
    discard_ignored_worktree_changes(worktree, baseline, changed, runner)
    task_paths = task_paths_for(task_id) if task_paths_for is not None else None
    remaining = parallel_worktree_path_breaches(
        worktree,
        task_paths if isinstance(task_paths, list) else None,
        baseline_commit=baseline,
        run_fn=runner,
    )
    if remaining:
        return None
    write_parallel_record_phase(
        project_root,
        tag=tag,
        task_id=task_id,
        phase=PARALLEL_PHASE_IMPLEMENTING,
        worktree_path=worktree,
        extra={"resumeVerify": True},
    )
    return "verify"


def resume_parallel_record(
    project_root: Path,
    *,
    tag: str,
    task_id: int,
    status: str | None,
    start_agent: Callable[[int, Path], ParallelAgentHandle] | None = None,
    run_main: Callable[[], None] | None = None,
    task_paths_for: TaskPathsFn | None = None,
    update_fn: UpdateFn | None = None,
    update_body: str = "",
    commit_per_task: bool = True,
    record_flake_facts: bool = True,
    cycle_number: int = 1,
    command: str | None = None,
    on_failure: str = "continue",
    verification_due: bool = False,
    max_fix_attempts: int = 0,
    timeout_seconds: float | None = None,
    max_memory_bytes: int | None = None,
    max_process_memory_bytes: int | None = None,
    stop_requested: Callable[[], bool] | None = None,
    run_command: Callable[..., Any] | None = None,
) -> str:
    """Continue one in-progress parallel record from the phase it already reached.

    ``apply`` and ``conflict`` do not start an implementation agent. A conflict
    retries apply once; a second conflict leaves the record parked and raises
    ``ParallelBatchIncompleteError``. A missing worktree deletes the record and,
    when ``run_main`` is set, runs that normal main-checkout implementation.
    """
    kind = _resume_kind_after_ignored_breach(
        project_root,
        tag=tag,
        task_id=task_id,
        status=status,
        task_paths_for=task_paths_for,
    )
    if kind is None:
        kind = prepare_parallel_resume(
            project_root,
            tag=tag,
            task_id=task_id,
            status=status,
        )
    if kind == "main" and run_main is not None:
        run_main()
        return kind
    if kind in {"none", "main"}:
        return kind
    if kind in {"implement", "verify"}:
        if start_agent is None:
            raise ParallelWorktreeError(
                f"parallel resume for task {task_id} needs an implementation agent"
            )
        run_parallel_worktree_batch(
            project_root=project_root,
            tag=tag,
            task_ids=(task_id,),
            cycle_number=cycle_number,
            command=command,
            on_failure=on_failure,
            start_agent=start_agent,
            verification_due=verification_due,
            max_fix_attempts=max_fix_attempts,
            timeout_seconds=timeout_seconds,
            max_memory_bytes=max_memory_bytes,
            max_process_memory_bytes=max_process_memory_bytes,
            stop_requested=stop_requested,
            task_paths_for=task_paths_for,
            run_command=run_command,
        )
    land_ready_worktrees(
        project_root,
        tag=tag,
        task_ids=(task_id,),
        task_paths_for=task_paths_for,
    )
    if update_fn is not None:
        finish_landed_tasks(
            project_root,
            tag=tag,
            task_ids=(task_id,),
            update_body=update_body,
            update_fn=update_fn,
            task_paths_for=task_paths_for,
            commit_per_task=commit_per_task,
            record_flake_facts=record_flake_facts,
        )
    else:
        record = load_parallel_record(project_root, tag, task_id)
        if record is not None and record.get("phase") == PARALLEL_PHASE_PARKED:
            raise ParallelBatchIncompleteError(parked=(task_id,))
    return kind


def run_parallel_worktree_batch(
    *,
    project_root: Path,
    tag: str,
    task_ids: Sequence[int],
    cycle_number: int,
    command: str | None,
    on_failure: str,
    start_agent: Callable[[int, Path], ParallelAgentHandle],
    verification_due: bool = True,
    max_fix_attempts: int = 0,
    timeout_seconds: float | None = None,
    max_memory_bytes: int | None = None,
    max_process_memory_bytes: int | None = None,
    base_env: Mapping[str, str] | None = None,
    run_command: Callable[..., Any] | None = None,
    stop_requested: Callable[[], bool] | None = None,
    apply_fn: Callable[[int], None] | None = None,
    update_fn: Callable[[int], None] | None = None,
    task_paths_for: TaskPathsFn | None = None,
    git_run_fn: GitRunFn | None = None,
    on_phase: Callable[[str, str, str], None] | None = None,
) -> tuple[ParallelVerifyOutcome, ...]:
    """Start batch agents together, then verify each finished worktree alone.

    Passing verification, or verification that was not run, sets the parallel
    record to ``ready-to-land``. Update and apply are not called. ``on_failure``
    ``stop`` cancels the other agents, reverts records to ``implementing``, and
    raises ``VerificationFailedError``. ``continue`` finishes the other
    verifications and marks a red task ``ready-to-land`` with ``skipCommit``.

    ``on_phase`` receives ``(task_id, phase, detail)`` when a member enters
    implementing, waiting to verify, verifying, verify-fix, ready-to-land, or
    parked. ``None`` reports nothing. This function does not emit an update phase.
    """
    del apply_fn, update_fn  # landing and the update phase are a later step
    from cyclopsctl.verification import VerificationFailedError, run_verification_command

    root = project_root.resolve()
    invoke = run_command or run_verification_command
    verify_lock = threading.Lock()
    cancel_all = threading.Event()
    handles: dict[int, ParallelAgentHandle] = {}
    handles_lock = threading.Lock()
    outcomes: dict[int, ParallelVerifyOutcome] = {}
    agent_errors: list[BaseException] = []
    stop_error: list[VerificationFailedError] = []
    interrupt_error: list[BaseException] = []

    def _worktree_for(task_id: int) -> Path:
        record = load_parallel_record(root, tag, task_id)
        raw = record.get("worktreePath") if record else None
        if isinstance(raw, str) and raw:
            return Path(raw)
        return parallel_worktree_path(root, task_id)

    def _revert_implementing() -> None:
        for task_id in task_ids:
            write_parallel_record_phase(
                root,
                tag=tag,
                task_id=task_id,
                phase=PARALLEL_PHASE_IMPLEMENTING,
                worktree_path=_worktree_for(task_id),
            )

    def _cancel_agents(*, except_id: int | None = None) -> None:
        with handles_lock:
            snapshot = list(handles.items())
        for agent_id, handle in snapshot:
            if except_id is not None and agent_id == except_id:
                continue
            try:
                handle.cancel()
            except Exception:
                agent_errors.append(
                    RuntimeError(f"cancel failed for task {agent_id}")
                )

    def _cancel_others(except_id: int) -> None:
        _cancel_agents(except_id=except_id)

    def _raise_parallel_interrupt() -> None:
        from cyclopsctl.interrupt import RunInterruptedError

        interrupt_error.append(
            RunInterruptedError(
                cycle_number=cycle_number,
                phase="parallel",
            )
        )

    def _resolve_task_paths(task_id: int) -> list[str] | None:
        if task_paths_for is None:
            return None
        raw = task_paths_for(task_id)
        return raw if isinstance(raw, list) else None

    def _emit(task_id: int, phase: str, detail: str = "") -> None:
        if on_phase is not None:
            on_phase(str(task_id), phase, detail)

    def _finish(task_id: int, handle: ParallelAgentHandle) -> None:
        if cancel_all.is_set():
            return
        with verify_lock:
            if cancel_all.is_set():
                return
            worktree = _worktree_for(task_id)
            record = load_parallel_record(root, tag, task_id)
            task_paths = _resolve_task_paths(task_id)
            baseline_commit = ""
            if record is not None:
                raw_baseline = record.get("baselineCommit")
                if isinstance(raw_baseline, str):
                    baseline_commit = raw_baseline.strip()
            if baseline_commit:
                changed = worktree_paths_changed_since(
                    worktree,
                    baseline_commit,
                    run_fn=git_run_fn,
                )
                discard_ignored_worktree_changes(
                    worktree,
                    baseline_commit,
                    changed,
                    git_run_fn or _default_git_run_fn,
                )
            breaches = parallel_worktree_path_breaches(
                worktree,
                task_paths,
                record=record,
                run_fn=git_run_fn,
            )
            if breaches:
                listed = ", ".join(breaches)
                print(
                    f"Task {task_id}: worktree path breach: {listed}",
                    file=sys.stderr,
                )
                write_parallel_record_phase(
                    root,
                    tag=tag,
                    task_id=task_id,
                    phase=PARALLEL_PHASE_PARKED,
                    worktree_path=worktree,
                    extra={
                        "reason": PARALLEL_PARK_REASON_BREACH,
                        "breachPaths": list(breaches),
                    },
                )
                _emit(
                    task_id,
                    PARALLEL_PHASE_PARKED,
                    "breach\n" + "\n".join(breaches),
                )
                outcomes[task_id] = ParallelVerifyOutcome(
                    task_id=task_id,
                    ready_to_land=False,
                    skip_commit=True,
                    passed=None,
                )
                return
            ran = bool(verification_due and command)
            result = None
            flake_passed = False
            if ran:
                assert command is not None
                result, flake_passed = _verify_one_worktree(
                    project_root=root,
                    worktree=_worktree_for(task_id),
                    task_id=task_id,
                    cycle_number=cycle_number,
                    command=command,
                    handle=handle,
                    max_fix_attempts=max_fix_attempts,
                    timeout_seconds=timeout_seconds,
                    max_memory_bytes=max_memory_bytes,
                    max_process_memory_bytes=max_process_memory_bytes,
                    base_env=base_env,
                    run_command=invoke,
                    stop_requested=stop_requested,
                    on_phase=on_phase,
                )
                if result is not None and getattr(result, "interrupted", False):
                    cancel_all.set()
                    _cancel_agents()
                    _raise_parallel_interrupt()
                    return
            passed = None if result is None else bool(result.passed)
            if passed is False and on_failure == "stop":
                cancel_all.set()
                _cancel_others(task_id)
                _revert_implementing()
                log_path = getattr(result, "log_path", None)
                stop_error.append(
                    VerificationFailedError(
                        f"Verification failed for task {task_id} in cycle {cycle_number}: "
                        f"{result.describe()}. Log: {log_path}. "
                        '([verification] on_failure = "stop")',
                        cycle_number=cycle_number,
                        task_id=task_id,
                        log_path=log_path,
                    )
                )
                return
            skip_commit = passed is False
            extra: dict[str, Any] = {}
            if skip_commit:
                extra["skipCommit"] = True
            if flake_passed:
                extra["flakeRetry"] = True
            write_parallel_record_phase(
                root,
                tag=tag,
                task_id=task_id,
                phase=PARALLEL_PHASE_READY_TO_LAND,
                worktree_path=_worktree_for(task_id),
                extra=extra or None,
            )
            ready_detail = (
                "verify-failed" if passed is False and on_failure == "continue" else ""
            )
            _emit(task_id, PARALLEL_PHASE_READY_TO_LAND, ready_detail)
            outcomes[task_id] = ParallelVerifyOutcome(
                task_id=task_id,
                ready_to_land=True,
                skip_commit=skip_commit,
                passed=passed,
            )

    def _worker(task_id: int) -> None:
        record = load_parallel_record(root, tag, task_id)
        if record is not None and record.get("phase") == PARALLEL_PHASE_READY_TO_LAND:
            _emit(task_id, PARALLEL_PHASE_READY_TO_LAND, "")
            outcomes[task_id] = ParallelVerifyOutcome(
                task_id=task_id,
                ready_to_land=True,
                skip_commit=bool(record.get("skipCommit")),
                passed=None,
            )
            return
        if cancel_all.is_set():
            return
        worktree = _worktree_for(task_id)
        resume_verify = bool(record and record.get("resumeVerify"))
        _emit(task_id, PARALLEL_PHASE_IMPLEMENTING, "")
        try:
            handle = start_agent(task_id, worktree)
        except BaseException as exc:
            agent_errors.append(exc)
            return
        with handles_lock:
            handles[task_id] = handle
        try:
            if resume_verify and not cancel_all.is_set():
                write_parallel_record_phase(
                    root,
                    tag=tag,
                    task_id=task_id,
                    phase=PARALLEL_PHASE_IMPLEMENTING,
                    worktree_path=worktree,
                )
            elif not cancel_all.is_set():
                handle.wait()
            if not cancel_all.is_set():
                _emit(task_id, "waiting to verify", "")
                _finish(task_id, handle)
        except BaseException as exc:
            agent_errors.append(exc)

    threads = [
        threading.Thread(target=_worker, args=(task_id,), name=f"parallel-task-{task_id}")
        for task_id in task_ids
    ]
    for thread in threads:
        thread.start()
    while True:
        if stop_requested and stop_requested() and not cancel_all.is_set():
            cancel_all.set()
            _cancel_agents()
            _raise_parallel_interrupt()
        alive = [thread for thread in threads if thread.is_alive()]
        if not alive:
            break
        for thread in alive:
            thread.join(timeout=0.05)
    for thread in threads:
        thread.join()
    if interrupt_error:
        raise interrupt_error[0]
    if stop_error:
        raise stop_error[0]
    if agent_errors:
        raise agent_errors[0]
    return tuple(outcomes[task_id] for task_id in task_ids if task_id in outcomes)


def _single_reason(
    anchor: Mapping[str, Any],
    *,
    max_agents: int,
    cycles_remaining: int,
    pinned: bool,
) -> str | None:
    if max_agents <= 1:
        return "max_agents"
    if cycles_remaining <= 1:
        return "cycles"
    if pinned:
        return "pinned task"
    if _status(anchor) == "in-progress":
        return "in-progress task"
    if _is_cloud(anchor):
        return "cloud task"
    if _anchor_path_exclusive(anchor):
        return "no path list"
    return None


def _pending_after(
    tasks: Sequence[Mapping[str, Any]],
    *,
    anchor_id: int,
) -> list[Mapping[str, Any]]:
    pending = [
        task
        for task in tasks
        if _task_id(task) not in (None, anchor_id) and _status(task) == "pending"
    ]
    pending.sort(key=lambda task: _task_id(task) or 0)
    return pending


def _anchor_path_exclusive(task: Mapping[str, Any]) -> bool:
    raw = task.get("paths")
    if not isinstance(raw, list) or len(raw) == 0:
        return True
    return any(str(entry) == "." for entry in raw)


def _partner_paths(task: Mapping[str, Any]) -> list[str] | None:
    """Path list a partner may contribute, or None when it must not join."""
    raw = task.get("paths")
    if not isinstance(raw, list) or len(raw) == 0:
        return None
    paths = [str(entry) for entry in raw]
    if any(entry == "." for entry in paths):
        return None
    return paths


def _first_overlap(
    paths: Sequence[str],
    members: Sequence[Mapping[str, Any]],
) -> int | None:
    for member in members:
        member_paths = member.get("paths")
        if not isinstance(member_paths, list):
            continue
        if paths_overlap(paths, [str(entry) for entry in member_paths]):
            return _task_id(member)
    return None


def _memory_allows_partner(
    memory_status_fn: MemoryStatusFn | None,
    *,
    min_free_fraction: float,
) -> bool:
    """One host read. Unmeasurable memory does not block a partner."""
    if memory_status_fn is None:
        from cyclopsctl.host import memory_status

        memory_status_fn = memory_status
    status = memory_status_fn()
    if status is None:
        return True
    return status.available_fraction >= min_free_fraction


def _is_cloud(task: Mapping[str, Any]) -> bool:
    return task.get("executor") == CLOUD_EXECUTOR


def _status(task: Mapping[str, Any]) -> str:
    raw = task.get("status")
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _task_id(task: Mapping[str, Any]) -> int | None:
    raw = task.get("id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _tasks_by_id(
    by_id: Mapping[int, Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    return {str(task_id): task for task_id, task in by_id.items()}
