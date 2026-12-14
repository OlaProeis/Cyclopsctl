"""PRD bootstrap pipeline via native task backend."""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cyclopsctl.config import (
    DEFAULT_AI_CONTEXT,
    DEFAULT_COMPLEXITY_REPORT,
    DEFAULT_CURRENT_HANDOVER,
    CloudConfig,
    discover_config_path,
    load_config_file,
    parse_cloud_config,
)
from cyclopsctl.env import load_project_env
from cyclopsctl.prompt import (
    ExternalAgentDependencyResult,
    HandoverTestBudget,
    render_synced_handover,
)
from cyclopsctl.routing import ComplexityReport, load_complexity_report
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.tasks.backend import (
    TaskBackend,
    TaskBackendConfig,
    get_task_backend,
)
from cyclopsctl.tasks.cli import TasksCliError
from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR, default_result_path
from cyclopsctl.tasks.store import (
    DEFAULT_TAG,
    NATIVE_COMPLEXITY_REPORT_REL,
    TaskStore,
    TaskStoreError,
    native_tasks_storage_exists,
)
from cyclopsctl.tasks.types import NextTaskResult, TaskShowDetail, call_get_next_task
from cyclopsctl.workflow_gen import (
    WorkflowGenError,
    generate_workflow_from_bootstrap,
    normalize_force_paths,
)

DEFAULT_PRD = Path("prd.md")
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

WORKFLOW_TEMPLATE_MAP: dict[str, str] = {
    "ai-context.md": "ai-context.md",
    "update-handover-prompt.md": "update-handover-prompt.md",
    "docs-index.md": "docs/index.md",
}


class BootstrapError(RuntimeError):
    """Invalid bootstrap inputs or pipeline failure."""


def _log_bootstrap_parse_outcome(message: str) -> None:
    print(f"cyclopsctl bootstrap: {message}", file=sys.stderr)


@dataclass(frozen=True)
class _ParseOutcomeConfig:
    cloud: CloudConfig


def report_after_successful_parse(
    project_root: Path,
    tag: str | None,
    cloud_assessment: object | None,
    *,
    console: Callable[[str], None] = _log_bootstrap_parse_outcome,
) -> None:
    """After tasks are persisted, print queue needs, assessment, and cloud task reasons."""
    from cyclopsctl.capabilities import check_queue_capabilities, report_parse_outcome

    resolved_root = project_root.resolve()
    store = TaskStore(resolved_root, backend="native")
    active_tag = (tag or store.current_tag() or DEFAULT_TAG).strip() or DEFAULT_TAG
    tasks = store.load_tag_tasks(active_tag)

    config_path = discover_config_path(None, resolved_root)
    file_cfg: dict = {}
    if config_path is not None and config_path.is_file():
        file_cfg = load_config_file(config_path)
    cloud = parse_cloud_config({}, file_cfg)
    caps_cfg = _ParseOutcomeConfig(cloud=cloud)
    caps = check_queue_capabilities(store, active_tag, caps_cfg, resolved_root)
    report_parse_outcome(console, caps, cloud_assessment, tasks)


def _guard_destructive_reparse(config: "BootstrapConfig") -> None:
    """
    Refuse a re-parse that would overwrite an existing task list.

    Replacing the tag resets every ``done`` status, so it is only allowed with
    an explicit ``--replace``. This applies regardless of whether the PRD
    changed: re-running ``bootstrap`` with an *unchanged* PRD previously
    slipped through and wiped progress.
    """
    # Lazy import: project_setup imports from this module.
    from cyclopsctl.project_setup import (
        DEFAULT_TAG,
        load_last_parsed_prd,
        tasks_exist_in_tag,
    )

    if config.replace:
        return
    last = load_last_parsed_prd(config.project_root)
    effective_tag = config.tag or (last.tag if last is not None else None) or DEFAULT_TAG
    if not tasks_exist_in_tag(config.project_root, tag=effective_tag):
        return

    prd_path = resolve_prd_path(config)
    try:
        prd_display = prd_path.relative_to(config.project_root).as_posix()
    except ValueError:
        prd_display = prd_path.name
    raise BootstrapError(
        f"Tasks already exist in tag {effective_tag!r}; re-parsing would replace "
        f"them and reset their statuses. Run `cyclopsctl launch --prd "
        f"{prd_display}` to start a new phase tag (keeps history), pass "
        f"`--tag <name>` to target a fresh tag, `--append` to add to the "
        f"existing queue, or `--replace` to overwrite deliberately. Use "
        f"`--sync-handover-only` to regenerate the handover without re-parsing."
    )


@dataclass(frozen=True)
class BootstrapConfig:
    """Validated configuration for ``cyclopsctl bootstrap``."""

    project_root: Path
    from_prd: Path | None
    current_handover: Path
    complexity_report: Path
    ai_context: Path
    tag: str | None = None
    skip_analyze: bool = False
    sync_handover_only: bool = False
    append: bool = False
    # Explicit opt-in to overwrite an existing tag (resets statuses).
    replace: bool = False
    with_workflow: bool = False
    force_workflow: bool = False
    force_workflow_paths: frozenset[str] = frozenset()
    tech_stack: str | None = None
    test_cmd: str | None = None
    allow_phases: bool | None = None
    mark_cloud: bool | None = None
    allow_iteration: bool | None = None
    assume_yes: bool = False


@dataclass(frozen=True)
class BootstrapResult:
    """Outcome of a bootstrap pipeline run."""

    handover_path: Path
    task_id: int | None
    copied_templates: tuple[str, ...]


def resolve_bootstrap_config(
    *,
    project_root: Path | None = None,
    from_prd: Path | None = None,
    current_handover: Path | None = None,
    complexity_report: Path | None = None,
    ai_context: Path | None = None,
    tag: str | None = None,
    skip_analyze: bool = False,
    sync_handover_only: bool = False,
    append: bool = False,
    replace: bool = False,
    with_workflow: bool = False,
    force_workflow: bool = False,
    force_workflow_paths: list[str] | None = None,
    tech_stack: str | None = None,
    test_cmd: str | None = None,
    allow_phases: bool | None = None,
    mark_cloud: bool | None = None,
    allow_iteration: bool | None = None,
    assume_yes: bool = False,
) -> BootstrapConfig:
    root = (project_root or Path.cwd()).resolve()
    if not root.is_dir():
        raise BootstrapError(f"Project root is not a directory: {root}")
    if append and replace:
        raise BootstrapError("--append and --replace are mutually exclusive")

    if complexity_report is not None:
        resolved_report = complexity_report.expanduser().resolve()
    else:
        resolved_report = (root / NATIVE_COMPLEXITY_REPORT_REL).resolve()

    return BootstrapConfig(
        project_root=root,
        from_prd=from_prd,
        current_handover=(current_handover or root / DEFAULT_CURRENT_HANDOVER).resolve(),
        complexity_report=resolved_report,
        ai_context=(ai_context or root / DEFAULT_AI_CONTEXT).resolve(),
        tag=tag.strip() if tag and tag.strip() else None,
        skip_analyze=skip_analyze,
        sync_handover_only=sync_handover_only,
        append=append,
        replace=replace,
        with_workflow=with_workflow,
        force_workflow=force_workflow,
        force_workflow_paths=normalize_force_paths(root, force_workflow_paths),
        tech_stack=tech_stack.strip() if tech_stack and tech_stack.strip() else None,
        test_cmd=test_cmd.strip() if test_cmd and test_cmd.strip() else None,
        allow_phases=allow_phases,
        mark_cloud=mark_cloud,
        allow_iteration=allow_iteration,
        assume_yes=assume_yes,
    )


def resolve_bootstrap_backend(
    config: BootstrapConfig,
) -> TaskBackend:
    """Return the native task backend implementation for bootstrap."""
    _ = config
    return get_task_backend(TaskBackendConfig())


def project_tasks_ready(project_root: Path) -> bool:
    """Return True when native task storage exists."""
    return (project_root / ".cyclopsctl/tasks").is_dir()


def resolve_prd_path(config: BootstrapConfig) -> Path:
    if config.from_prd is not None:
        candidate = config.from_prd
        if not candidate.is_absolute():
            candidate = config.project_root / candidate
        candidate = candidate.resolve()
    else:
        candidate = (config.project_root / DEFAULT_PRD).resolve()

    if not candidate.is_file():
        raise BootstrapError(f"PRD file not found: {candidate}")
    return candidate


def _project_name_from_prd(prd_path: Path) -> str:
    try:
        for line in prd_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                title = stripped.lstrip("#").strip()
                if title.lower().startswith("prd:"):
                    return title.split(":", 1)[1].strip()
                return title
    except OSError:
        pass
    return config_project_fallback_name(prd_path.parent)


def config_project_fallback_name(project_root: Path) -> str:
    return project_root.name or "Project"


_TECH_STACK_PREFIX = "- **Tech stack:**"


def _tech_stack_from_existing_handover(handover_path: Path) -> str | None:
    if not handover_path.is_file():
        return None
    try:
        text = handover_path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith(_TECH_STACK_PREFIX):
            continue
        # The label's closing ``**`` sits after the colon. Splitting on the
        # first colon captured that marker and the next rewrite prepended
        # another ``** ``, so the line grew on every cycle.
        value = stripped[len(_TECH_STACK_PREFIX) :].strip()
        while value.startswith("** "):
            value = value[3:].lstrip()
        return value or None
    return None


DEFAULT_VERIFICATION_COMMAND = "python -m pytest"


def _verification_command_from_existing_handover(handover_path: Path) -> str | None:
    """Read the command inside the ``## Verification`` fenced block, if any."""
    from cyclopsctl.verification import verification_command_from_handover

    return verification_command_from_handover(handover_path)


def _detect_verification_command(
    project_root: Path,
    prd_path: Path | None = None,
) -> str:
    """Resolve the project's test command from PRD, README, or repo metadata."""
    from cyclopsctl.workflow_gen import WorkflowGenError, resolve_workflow_inputs

    resolved_prd = prd_path
    if resolved_prd is None:
        default_prd = project_root / DEFAULT_PRD
        if default_prd.is_file():
            resolved_prd = default_prd
    try:
        inputs = resolve_workflow_inputs(
            project_root=project_root,
            prd_path=resolved_prd,
        )
    except (WorkflowGenError, OSError):
        return DEFAULT_VERIFICATION_COMMAND
    return inputs.test_cmd or DEFAULT_VERIFICATION_COMMAND


def _detect_git_branch(project_root: Path) -> str:
    try:
        completed = run_text(
            ["git", "branch", "--show-current"],
            cwd=str(project_root),
        )
    except OSError:
        return "master"
    branch = (completed.stdout or "").strip()
    return branch or "master"


def _default_tech_stack(config: BootstrapConfig, prd_path: Path | None) -> str:
    existing = _tech_stack_from_existing_handover(config.current_handover)
    if existing:
        return existing
    if prd_path is not None and prd_path.is_file():
        return "See prd.md and ai-context.md"
    return "See ai-context.md"


def copy_workflow_templates(project_root: Path) -> tuple[str, ...]:
    """Copy bundled workflow templates into the project when targets are absent."""
    if not TEMPLATES_DIR.is_dir():
        raise BootstrapError(f"Bundled workflow templates missing: {TEMPLATES_DIR}")

    copied: list[str] = []
    for template_name, destination in WORKFLOW_TEMPLATE_MAP.items():
        source = TEMPLATES_DIR / template_name
        if not source.is_file():
            raise BootstrapError(f"Bundled workflow template missing: {source}")
        target = project_root / destination
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(destination)
    return tuple(copied)


def _task_id_index(tasks: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    by_id: dict[int, dict[str, Any]] = {}
    for record in tasks:
        raw_id = record.get("id")
        if isinstance(raw_id, bool):
            continue
        if isinstance(raw_id, int):
            by_id[raw_id] = record
        elif isinstance(raw_id, str) and raw_id.isdigit():
            by_id[int(raw_id)] = record
    return by_id


def collect_done_cloud_dependency_results(
    project_root: Path,
    tag: str | None,
    task: TaskShowDetail,
) -> tuple[ExternalAgentDependencyResult, ...]:
    """Done cloud dependencies of ``task`` for the handover results section."""
    if not task.dependencies:
        return ()
    if not native_tasks_storage_exists(project_root):
        return ()
    store = TaskStore(project_root, backend="native")
    try:
        resolved_tag = tag if tag is not None else store.current_tag()
        by_id = _task_id_index(store.load_tag_tasks(resolved_tag))
    except TaskStoreError:
        return ()

    results: list[ExternalAgentDependencyResult] = []
    for dep_str in task.dependencies:
        if not dep_str.isdigit():
            continue
        dep_id = int(dep_str)
        dep = by_id.get(dep_id)
        if dep is None or dep.get("status") != "done":
            continue
        if dep.get("executor") != CLOUD_EXECUTOR:
            continue
        title = str(dep.get("title") or "").strip() or f"Task {dep_id}"
        path_raw = dep.get("resultPath")
        if isinstance(path_raw, str) and path_raw.strip():
            result_path = path_raw.strip()
        else:
            result_path = default_result_path(resolved_tag, dep_id)
        results.append(
            ExternalAgentDependencyResult(
                task_id=dep_id,
                title=title,
                result_path=result_path,
            )
        )
    return tuple(results)


def task_show_from_next_result(task: NextTaskResult) -> TaskShowDetail:
    """Build a minimal show record when the task queue has no full detail."""
    return TaskShowDetail(
        task_id=task.task_id,
        title=task.title,
        description=task.description,
        details=None,
        test_strategy=None,
        priority=task.priority,
        dependencies=(),
        status=task.status,
        complexity=task.complexity,
    )


def write_next_handover(
    *,
    project_root: Path,
    current_handover: Path,
    complexity_report: Path,
    tag: str | None,
    get_next_task_fn: Callable[..., object],
    show_task_fn: Callable[..., TaskShowDetail] | None = None,
    project_name: str | None = None,
    tech_stack: str | None = None,
    branch: str | None = None,
    verification_command: str | None = None,
    exclude_task_ids: set[int] | None = None,
    hold_fallback_task_ids: Sequence[int] | None = None,
    test_budget: HandoverTestBudget | None = None,
) -> tuple[str, int | None]:
    """Write ``current-handover-prompt.md`` for dependency-aware ``tasks next``.

    ``verification_command`` defaults to the command in the existing handover's
    ``## Verification`` block so the project's test command survives cycles.
    """
    if verification_command is None:
        verification_command = (
            _verification_command_from_existing_handover(current_handover)
            or _detect_verification_command(project_root)
        )
    lookup = call_get_next_task(
        get_next_task_fn,
        project_root,
        tag=tag,
        exclude_task_ids=exclude_task_ids,
    )
    found = bool(getattr(lookup, "found", False))
    task = getattr(lookup, "task", None)
    task_detail: TaskShowDetail | None = None
    task_id: int | None = None
    if found and task is not None:
        task_id = int(task.numeric_id)
        shown: TaskShowDetail | None = None
        if show_task_fn is not None:
            try:
                shown = show_task_fn(project_root, str(task_id), tag=tag)
            except (TasksCliError, TaskStoreError):
                shown = None
        task_detail = shown or task_show_from_next_result(task)
        report = load_complexity_report(complexity_report)
        task_detail = _hydrate_model_tier_from_report(task_detail, report)
        complexity = _complexity_for_task(report, task_detail)
        if complexity is not None and task_detail.complexity != complexity:
            task_detail = _replace_complexity(task_detail, complexity)

    if task_detail is None and hold_fallback_task_ids and show_task_fn is not None:
        for fallback_id in hold_fallback_task_ids:
            try:
                task_detail = show_task_fn(project_root, str(fallback_id), tag=tag)
            except (TasksCliError, TaskStoreError):
                task_detail = None
            if task_detail is not None:
                task_id = int(task_detail.numeric_id)
                report = load_complexity_report(complexity_report)
                task_detail = _hydrate_model_tier_from_report(task_detail, report)
                complexity = _complexity_for_task(report, task_detail)
                if complexity is not None and task_detail.complexity != complexity:
                    task_detail = _replace_complexity(task_detail, complexity)
                break

    gate_hold = None
    if task_detail is None:
        from cyclopsctl.phases.selection import load_phase_queue_hold

        gate_hold = load_phase_queue_hold(project_root, tag)
    done_cloud_dependencies: tuple[ExternalAgentDependencyResult, ...] = ()
    if task_detail is not None:
        done_cloud_dependencies = collect_done_cloud_dependency_results(
            project_root,
            tag,
            task_detail,
        )
    handover_text = render_synced_handover(
        task=task_detail,
        project_name=project_name or config_project_fallback_name(project_root),
        project_root=project_root,
        tech_stack=tech_stack
        or _tech_stack_from_existing_handover(current_handover)
        or "See ai-context.md",
        branch=branch or _detect_git_branch(project_root),
        verification_command=verification_command,
        test_budget=test_budget,
        gate_hold=gate_hold,
        done_cloud_dependencies=done_cloud_dependencies,
    )
    current_handover.parent.mkdir(parents=True, exist_ok=True)
    current_handover.write_text(handover_text, encoding="utf-8", newline="\n")
    return handover_text, task_id


def sync_current_handover(
    config: BootstrapConfig,
    *,
    backend: TaskBackend | None = None,
) -> tuple[str, int | None]:
    resolved_backend = backend or resolve_bootstrap_backend(config)
    prd_path = (
        resolve_prd_path(config)
        if config.from_prd or (config.project_root / DEFAULT_PRD).is_file()
        else None
    )
    project_name = (
        _project_name_from_prd(prd_path)
        if prd_path is not None
        else config_project_fallback_name(config.project_root)
    )
    return write_next_handover(
        project_root=config.project_root,
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        tag=config.tag,
        get_next_task_fn=lambda root, tag=None, **_kwargs: resolved_backend.get_next(
            root, tag=tag
        ),
        show_task_fn=lambda root, task_id, tag=None: resolved_backend.show(
            root, task_id, tag=tag
        ),
        project_name=project_name,
        tech_stack=_default_tech_stack(config, prd_path),
        branch=_detect_git_branch(config.project_root),
        verification_command=(
            config.test_cmd
            or _verification_command_from_existing_handover(config.current_handover)
            or _detect_verification_command(config.project_root, prd_path)
        ),
    )


def _hydrate_model_tier_from_report(
    task_detail: TaskShowDetail,
    report: ComplexityReport,
) -> TaskShowDetail:
    """Fill ``model_tier`` and ``oversized`` from the tag report when absent on the task."""
    if task_detail.model_tier is not None:
        return task_detail
    tier = report.tier_for(task_detail.numeric_id)
    if tier is None and not report.is_oversized(task_detail.numeric_id):
        return task_detail
    oversized = task_detail.oversized
    if report.is_oversized(task_detail.numeric_id):
        oversized = True
    return replace(task_detail, model_tier=tier, oversized=oversized)


def _complexity_for_task(report: ComplexityReport, task_detail) -> int | None:
    if task_detail.complexity is not None:
        return task_detail.complexity
    return report.score_for(task_detail.numeric_id)


def _replace_complexity(task_detail: TaskShowDetail, complexity: int) -> TaskShowDetail:
    return replace(task_detail, complexity=complexity)


def run_bootstrap(
    config: BootstrapConfig,
    *,
    backend: TaskBackend | None = None,
) -> BootstrapResult:
    """
    Execute the PRD bootstrap pipeline.

    Pseudocode: ensure task storage → parse_prd → analyze_complexity →
    sync_current_handover → optionally_copy_workflow_templates.
    """
    copied: tuple[str, ...] = ()
    resolved_backend = backend or resolve_bootstrap_backend(config)
    from cyclopsctl.tasks.parse_prd import ParseCancelled

    try:
        if not config.sync_handover_only:
            if not config.append:
                _guard_destructive_reparse(config)
            if not project_tasks_ready(config.project_root):
                resolved_backend.init_project(config.project_root)
            prd_path = resolve_prd_path(config)
            load_project_env(config.project_root)
            from cyclopsctl.prd_capabilities import resolve_prd_capabilities
            from cyclopsctl.tasks.store import DEFAULT_TAG, TaskStore

            store = TaskStore(config.project_root, backend="native")
            try:
                current_tag = store.current_tag()
            except TaskStoreError:
                current_tag = None
            active_tag = config.tag or current_tag or DEFAULT_TAG
            capability = resolve_prd_capabilities(
                config.project_root,
                prd_path,
                tag=active_tag,
                allow_phases=config.allow_phases,
                mark_cloud=config.mark_cloud,
                allow_iteration=config.allow_iteration,
            )
            parse_result = resolved_backend.parse_prd(
                config.project_root,
                prd_path,
                append=config.append,
                tag=config.tag,
                allow_phases=capability.allow_phases,
                mark_tasks=capability.mark_cloud,
                allow_iteration=bool(getattr(capability, "allow_iteration", False)),
                assume_yes=config.assume_yes,
            )
            cloud_assessment = (
                parse_result.cloud_assessment
                if parse_result is not None
                else None
            )
            report_after_successful_parse(
                config.project_root,
                config.tag,
                cloud_assessment,
            )
            if not config.skip_analyze:
                resolved_backend.analyze_complexity(
                    config.project_root,
                    tag=config.tag,
                )

        _, task_id = sync_current_handover(
            config,
            backend=resolved_backend,
        )

        if config.with_workflow:
            workflow_result = generate_workflow_from_bootstrap(
                project_root=config.project_root,
                from_prd=config.from_prd,
                tech_stack=config.tech_stack,
                test_cmd=config.test_cmd,
                force_workflow=config.force_workflow,
                force_paths=sorted(config.force_workflow_paths),
            )
            copied = workflow_result.generated_paths
    except ParseCancelled:
        raise
    except (
        TasksCliError,
        TaskStoreError,
        WorkflowGenError,
        ValueError,
        RuntimeError,
    ) as exc:
        raise BootstrapError(str(exc)) from exc

    return BootstrapResult(
        handover_path=config.current_handover,
        task_id=task_id,
        copied_templates=copied,
    )
