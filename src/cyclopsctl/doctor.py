"""Preflight-only diagnostics before a long cyclopsctl run (task 5)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from rich.console import Console
from rich.table import Table

from cyclopsctl.alignment import compare_handover_to_backend_next
from cyclopsctl.config import DoctorConfig, LaunchConfig, MemoryConfig
from cyclopsctl.errors import GENERAL_EXIT_CODE, STARTUP_EXIT_CODE
from cyclopsctl.preflight import PreflightError, check_cursor_api_key
from cyclopsctl.memory import MAX_ALWAYS_FACTS, facts_path, load_facts
from cyclopsctl.prompt import (
    PromptError,
    _H2_HEADING_RE,
    _POLICY_ALLOWED_HEADINGS,
    extract_policy,
    is_policy_form,
    parse_task_id,
    read_prompt_text,
)
from cyclopsctl.topics import (
    generate_topic_index_block,
    load_all_topics,
    load_topic,
    read_topic_index,
)
from cyclopsctl.routing import parse_complexity_report_data
from cyclopsctl.sdk_bridge import (
    SdkBridgeError,
    bridge_env_configured,
    managed_sdk_bridge,
    needs_windows_bridge_bootstrap,
)
from cyclopsctl.tasks.cli import get_next_task, list_pending_tasks
from cyclopsctl.tasks.types import NextTaskLookup
from cyclopsctl.project_setup import (
    is_brownfield_attach_context,
    project_has_non_empty_tasks,
)
from cyclopsctl.tasks.backend import TaskBackend, TaskBackendConfig, get_task_backend
from cyclopsctl.tasks.cli import TasksCliError
from cyclopsctl.tasks.store import native_tasks_storage_exists
from cyclopsctl.upgrade import (
    PROJECT_METADATA_REL,
    ProjectMetadataError,
    assess_project_upgrade,
)
from cyclopsctl.capabilities import check_queue_capabilities
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.config import CloudConfig
from cyclopsctl.tasks.store import (
    NATIVE_TASKS_JSON_REL,
    TaskStore,
    TaskStoreCorruptError,
    load_tasks_document,
)

_BROWNFIELD_BACKEND_ERRORS = (TasksCliError, ValueError, RuntimeError)

_STARTUP_CHECKS = frozenset({"CURSOR_API_KEY", "Cursor SDK bridge"})


_ENV_STUB_CONTENT = """# Cyclopsctl — add your API key below
# Get a Cursor key from https://cursor.com/settings
CURSOR_API_KEY=
"""


@dataclass(frozen=True)
class DiagnosticCheck:
    """Single doctor diagnostic outcome."""

    name: str
    passed: bool
    detail: str
    informational: bool = False
    remediation: str | None = None


def _project_root_hint(project_root: Path) -> str:
    return str(project_root)


def _attach_init_remediation(project_root: Path) -> str:
    root = _project_root_hint(project_root)
    return (
        f"Run `cyclopsctl init --attach --yes --project-root {root}` "
        "to scaffold from the existing task queue."
    )


def _suggests_attach_init(project_root: Path) -> bool:
    return project_has_non_empty_tasks(project_root) and is_brownfield_attach_context(
        project_root
    )


def remediation_for_check(check: DiagnosticCheck, project_root: Path) -> str | None:
    """Return context-aware remediation text for a check when applicable."""
    root = _project_root_hint(project_root)

    if check.name == "CURSOR_API_KEY" and not check.passed:
        return (
            "Create `.env` in the project root with `CURSOR_API_KEY=...`, or export the key "
            f"in your shell. Run `cyclopsctl init --project-root {root}` to scaffold starter files."
        )

    if check.name == "Cursor SDK bridge" and not check.passed:
        return (
            "Ensure the Cursor SDK bridge is running or set bridge environment variables. "
            "On Windows, restart the terminal and retry `cyclopsctl doctor`."
        )

    if check.name == "Handover Task ID":
        if not check.passed:
            if "not found" in check.detail.lower():
                if _suggests_attach_init(project_root):
                    return _attach_init_remediation(project_root)
                return (
                    f"Run `cyclopsctl init --project-root {root}` to scaffold handover files, "
                    f"or `cyclopsctl bootstrap --from-prd prd.md --project-root {root}`."
                )
            return (
                "Add `# Task ID: <n>` (parent task only) to the handover file. "
                f"Run `cyclopsctl bootstrap --sync-handover-only --project-root {root}` "
                "to regenerate from the task queue."
            )
        return None

    if check.name == "Native tasks" and not check.passed:
        if _suggests_attach_init(project_root):
            return _attach_init_remediation(project_root)
        return (
            f"Run `cyclopsctl init --project-root {root}` "
            f"or `cyclopsctl bootstrap --from-prd prd.md --project-root {root}`."
        )

    if check.name == "Complexity report" and not check.passed:
        if "not found" in check.detail.lower():
            return (
                f"Run `cyclopsctl bootstrap --project-root {root}` "
                "to analyze complexity after parse-prd."
            )
        return (
            f"Fix the JSON syntax or re-run `cyclopsctl bootstrap --project-root {root}`."
        )

    if check.name == "Backend next":
        if not check.passed:
            if _suggests_attach_init(project_root):
                return _attach_init_remediation(project_root)
            return (
                f"Run `cyclopsctl bootstrap --from-prd prd.md --project-root {root}` "
                "to initialize the native task queue."
            )
        if check.informational and "queue is empty" in check.detail.lower():
            return (
                f"Run `cyclopsctl bootstrap --from-prd prd.md --project-root {root}` "
                "or `cyclopsctl tasks parse-prd --append --input=prd.md`."
            )
        return None

    if check.name == "Task queue list" and check.informational and "0 pending" in check.detail:
        return (
            f"Run `cyclopsctl bootstrap --from-prd prd.md --project-root {root}` "
            "or `cyclopsctl tasks parse-prd --append --input=prd.md`."
        )

    if check.name in {"Update handover", "ai-context"} and not check.passed:
        if _suggests_attach_init(project_root):
            return _attach_init_remediation(project_root)
        return f"Run `cyclopsctl init --project-root {root}` to scaffold missing workflow files."

    if check.name == "Handover drift" and check.informational:
        return (
            f"Run `cyclopsctl bootstrap --sync-handover-only --project-root {root}`, "
            "or `cyclopsctl tasks show <id>` to inspect queue state. "
            "See docs/guides/testing-guide.md."
        )

    if check.name == "Handover in queue" and check.informational:
        return (
            f"Sync handover from the lowest pending parent with "
            f"`cyclopsctl bootstrap --sync-handover-only --project-root {root}`."
        )

    if check.name == "Handover task status" and check.informational:
        return (
            f"Rewrite `current-handover-prompt.md` for the next pending parent task "
            f"or run `cyclopsctl bootstrap --sync-handover-only --project-root {root}`."
        )

    if check.name == "Stale workflow" and check.informational:
        return (
            f"Run `cyclopsctl init --refresh-workflow --project-root {root}` "
            "to safely regenerate stale workflow files, or merge native "
            "`cyclopsctl tasks` CLI references manually."
        )

    if check.name == "Active tag" and check.informational:
        return (
            f"Align tag with `cyclopsctl tasks use-tag <name> --project-root {root}` "
            "or pass `--tag` matching the active queue."
        )

    if check.name == "Complexity report" and check.informational and "not found" in check.detail.lower():
        return (
            f"Run `cyclopsctl bootstrap --project-root {root}` "
            "to analyze complexity after parse-prd."
        )

    if check.name == "Cloud" and check.informational:
        if "[cloud] is not enabled" in check.detail:
            return (
                f"Enable `[cloud]` in cyclopsctl.toml at {root} "
                "(set `enabled = true`) before running cloud tasks."
            )
        if "no origin remote" in check.detail.lower():
            return (
                "Add a Git `origin` remote for this repository "
                "(cloud tasks with needsRepo require a pushed remote)."
            )

    return None


def enrich_checks_with_remediation(
    checks: list[DiagnosticCheck],
    project_root: Path,
) -> list[DiagnosticCheck]:
    """Attach remediation hints to checks that need them."""
    enriched: list[DiagnosticCheck] = []
    for check in checks:
        remediation = check.remediation or remediation_for_check(check, project_root)
        if remediation is None:
            enriched.append(check)
        else:
            enriched.append(replace(check, remediation=remediation))
    return enriched


def format_check_detail(check: DiagnosticCheck) -> str:
    """Render check detail plus optional remediation for plain and Rich output."""
    if check.remediation is None:
        return check.detail
    return f"{check.detail}\n  Remediation: {check.remediation}"


def check_api_key(*, env: Mapping[str, str] | None = None) -> DiagnosticCheck:
    """Verify ``CURSOR_API_KEY`` is present after optional ``.env`` loading."""
    try:
        check_cursor_api_key(env=env)
    except PreflightError as exc:
        return DiagnosticCheck(name="CURSOR_API_KEY", passed=False, detail=str(exc))
    return DiagnosticCheck(
        name="CURSOR_API_KEY",
        passed=True,
        detail="CURSOR_API_KEY is set",
    )


def check_path_file(path: Path, *, name: str) -> DiagnosticCheck:
    """Verify a project file exists at ``path``."""
    if path.is_file():
        return DiagnosticCheck(
            name=name,
            passed=True,
            detail=f"Found {path.name} at {path}",
        )
    return DiagnosticCheck(
        name=name,
        passed=False,
        detail=f"{name} not found: {path}",
    )


def check_update_handover(path: Path) -> DiagnosticCheck:
    """Verify the update handover prompt file exists."""
    return check_path_file(path, name="Update handover")


def check_ai_context(path: Path) -> DiagnosticCheck:
    """Verify ``ai-context.md`` (or configured path) exists."""
    return check_path_file(path, name="ai-context")


def check_handover_task_id(path: Path) -> DiagnosticCheck:
    """Verify the handover file exists and contains a parseable parent Task ID."""
    if not path.is_file():
        return DiagnosticCheck(
            name="Handover Task ID",
            passed=False,
            detail=f"Handover file not found: {path}",
        )
    try:
        raw = read_prompt_text(path)
        task_id = parse_task_id(raw, required=True)
    except PromptError as exc:
        return DiagnosticCheck(
            name="Handover Task ID",
            passed=False,
            detail=str(exc),
        )
    if task_id == 0:
        return DiagnosticCheck(
            name="Handover Task ID",
            passed=False,
            detail=(
                f"Handover has placeholder Task ID 0 in {path.name}. "
                "Sync the handover from the task queue before starting a run."
            ),
        )
    return DiagnosticCheck(
        name="Handover Task ID",
        passed=True,
        detail=f"Parsed Task ID {task_id} from {path.name}",
    )


def check_native_tasks_directory(project_root: Path) -> DiagnosticCheck:
    """Verify native tasks storage is readable when present; greenfield passes informatively."""
    tasks_json = (project_root / NATIVE_TASKS_JSON_REL).resolve()
    if not tasks_json.is_file():
        tasks_dir = tasks_json.parent
        if tasks_dir.is_dir():
            return DiagnosticCheck(
                name="Native tasks",
                passed=False,
                detail=f"Native tasks directory exists but tasks.json is missing: {tasks_json}",
            )
        return DiagnosticCheck(
            name="Native tasks",
            passed=True,
            detail="No native tasks yet (greenfield)",
            informational=True,
        )

    try:
        load_tasks_document(tasks_json)
    except TaskStoreCorruptError as exc:
        return DiagnosticCheck(
            name="Native tasks",
            passed=False,
            detail=str(exc),
        )
    except OSError as exc:
        return DiagnosticCheck(
            name="Native tasks",
            passed=False,
            detail=f"Cannot read native tasks at {tasks_json}: {exc}",
        )

    return DiagnosticCheck(
        name="Native tasks",
        passed=True,
        detail=f"Readable native tasks at {tasks_json.name}",
    )


def check_complexity_report_readable(
    path: Path,
    *,
    warn_missing: bool = False,
) -> DiagnosticCheck:
    """Verify the complexity report file exists and contains valid JSON."""
    if not path.is_file():
        if warn_missing:
            return DiagnosticCheck(
                name="Complexity report",
                passed=True,
                detail=f"Complexity report not found: {path}",
                informational=True,
            )
        return DiagnosticCheck(
            name="Complexity report",
            passed=False,
            detail=f"Complexity report not found: {path}",
        )
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return DiagnosticCheck(
            name="Complexity report",
            passed=False,
            detail=f"Cannot read complexity report at {path}: {exc}",
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return DiagnosticCheck(
            name="Complexity report",
            passed=False,
            detail=f"Invalid JSON in complexity report at {path}: {exc}",
        )
    if not isinstance(data, dict):
        return DiagnosticCheck(
            name="Complexity report",
            passed=False,
            detail=f"Complexity report root must be a JSON object: {path}",
        )

    report = parse_complexity_report_data(data)
    count = len(set(report.tiers) | set(report.scores))
    noun = "entry" if count == 1 else "entries"
    return DiagnosticCheck(
        name="Complexity report",
        passed=True,
        detail=f"Readable JSON with {count} complexity {noun} at {path.name}",
    )


def check_tasks_pending_list(
    project_root: Path,
    *,
    tag: str | None = None,
    runner: Callable | None = None,
    backend: TaskBackend | None = None,
) -> DiagnosticCheck:
    """Verify pending task listing succeeds and summarize the queue."""
    try:
        if backend is not None:
            tasks = backend.list_pending(project_root, tag=tag)
        else:
            tasks = list_pending_tasks(project_root, tag=tag)
    except (TasksCliError, ValueError, RuntimeError) as exc:
        return DiagnosticCheck(
            name="Task queue list",
            passed=False,
            detail=str(exc),
        )

    count = len(tasks)
    noun = "task" if count == 1 else "tasks"
    if count == 0:
        tag_part = f" (tag={tag!r})" if tag else ""
        return DiagnosticCheck(
            name="Task queue list",
            passed=True,
            detail=f"0 pending tasks{tag_part}",
            informational=True,
        )

    tag_part = f", tag={tag!r}" if tag else ""
    return DiagnosticCheck(
        name="Task queue list",
        passed=True,
        detail=f"{count} pending {noun}{tag_part}",
    )


def check_tasks_next(
    project_root: Path,
    *,
    tag: str | None = None,
    runner: Callable | None = None,
    backend: TaskBackend | None = None,
) -> DiagnosticCheck:
    """Verify next-task lookup succeeds and reports a task or an empty queue."""
    try:
        if backend is not None:
            lookup = backend.get_next(project_root, tag=tag)
        else:
            lookup = get_next_task(project_root, tag=tag)
    except (TasksCliError, ValueError, RuntimeError) as exc:
        return DiagnosticCheck(
            name="Backend next",
            passed=False,
            detail=str(exc),
        )

    return _format_next_task_check(lookup)


def _format_next_task_check(lookup: NextTaskLookup) -> DiagnosticCheck:
    if lookup.found and lookup.task is not None:
        task = lookup.task
        tag_part = f", tag={lookup.tag!r}" if lookup.tag else ""
        return DiagnosticCheck(
            name="Backend next",
            passed=True,
            detail=(
                f"Next task #{task.task_id}: {task.title!r}{tag_part}"
            ),
        )

    tag_part = f" (tag={lookup.tag!r})" if lookup.tag else ""
    return DiagnosticCheck(
        name="Backend next",
        passed=True,
        detail=f"Task queue is empty{tag_part}",
        informational=True,
    )


def check_sdk_bridge(
    project_root: Path,
    *,
    bridge_manager: Callable[[Path], Iterator[object | None]] | None = None,
) -> DiagnosticCheck:
    """Verify Cursor SDK bridge reachability where applicable."""
    if bridge_env_configured():
        return DiagnosticCheck(
            name="Cursor SDK bridge",
            passed=True,
            detail="Bridge endpoint configured via environment",
        )
    if not needs_windows_bridge_bootstrap():
        return DiagnosticCheck(
            name="Cursor SDK bridge",
            passed=True,
            detail="Bridge bootstrap not required on this platform",
        )

    manager = bridge_manager or managed_sdk_bridge
    try:
        with manager(project_root):
            pass
    except SdkBridgeError as exc:
        return DiagnosticCheck(
            name="Cursor SDK bridge",
            passed=False,
            detail=str(exc),
        )
    return DiagnosticCheck(
        name="Cursor SDK bridge",
        passed=True,
        detail="Windows bridge bootstrap succeeded",
    )


def check_project_version(project_root: Path) -> DiagnosticCheck | None:
    """Report layout and package version drift for an initialized project.

    Returns ``None`` when the repo has neither a native task store nor
    ``.cyclopsctl/project.json``.
    """
    if not native_tasks_storage_exists(project_root) and not (
        project_root / PROJECT_METADATA_REL
    ).exists():
        return None
    try:
        plan = assess_project_upgrade(project_root)
    except ProjectMetadataError as exc:
        return DiagnosticCheck(
            name="Project version",
            passed=False,
            informational=False,
            detail=f"project.json: {exc}",
            remediation=None,
        )
    if not plan.initialized:
        return None

    root = _project_root_hint(project_root)
    recorded = plan.recorded_layout_version
    current = plan.current_layout_version
    installed = plan.installed_cyclopsctl_version
    recorded_version = plan.recorded_cyclopsctl_version

    if plan.newer_than_installed:
        return DiagnosticCheck(
            name="Project version",
            passed=True,
            informational=True,
            detail=(
                f"Project uses layout v{recorded} (cyclopsctl {recorded_version}), "
                f"newer than installed cyclopsctl {installed} (layout v{current})"
            ),
            remediation=(
                "Upgrade your installed cyclopsctl package before running tasks on this project."
            ),
        )

    if plan.needs_upgrade:
        if not plan.metadata_present:
            layout_part = "project.json missing (inferred legacy layout v1)"
        else:
            layout_part = f"layout v{recorded} -> v{current}"
        pending_ids = ", ".join(item.migration_id for item in plan.pending)
        detail = f"{layout_part}; pending: {pending_ids}" if pending_ids else layout_part
        return DiagnosticCheck(
            name="Project version",
            passed=True,
            informational=True,
            detail=detail,
            remediation=(
                f"Run `cyclopsctl upgrade --project-root {root}` "
                "to apply pending project upgrades."
            ),
        )

    if recorded_version == installed:
        return DiagnosticCheck(
            name="Project version",
            passed=True,
            informational=False,
            detail=f"Layout v{recorded} matches installed cyclopsctl {installed}",
        )

    return DiagnosticCheck(
        name="Project version",
        passed=True,
        informational=True,
        detail=(
            f"Layout v{recorded} is current "
            f"(project stamped by cyclopsctl {recorded_version}, installed {installed})"
        ),
        remediation=(
            f"Run `cyclopsctl upgrade --project-root {root}` to refresh project metadata."
        ),
    )


def check_installed_reference_files(project_root: Path) -> DiagnosticCheck:
    """Rewrite reference copies that differ from the running install and report it.

    The source is the templates in the cyclopsctl package that is executing.
    Files that already match are left untouched.
    """
    from cyclopsctl.version import get_package_version
    from cyclopsctl.workflow_gen import (
        WorkflowGenError,
        reference_sync_detail,
        sync_installed_reference_files,
    )

    try:
        updated = sync_installed_reference_files(project_root)
    except WorkflowGenError as exc:
        return DiagnosticCheck(
            name="Reference files",
            passed=False,
            detail=str(exc),
        )
    detail, informational = reference_sync_detail(
        updated,
        version=get_package_version(),
    )
    return DiagnosticCheck(
        name="Reference files",
        passed=True,
        detail=detail,
        informational=informational,
    )


def check_stale_workflow_files(
    project_root: Path,
    *,
    ai_context: Path | None = None,
    update_handover: Path | None = None,
    current_handover: Path | None = None,
) -> DiagnosticCheck:
    """Warn when workflow files predate native ``cyclopsctl tasks`` conventions."""
    from cyclopsctl.workflow_gen import detect_stale_workflow_files

    stale_entries = detect_stale_workflow_files(
        project_root,
        ai_context=ai_context,
        update_handover=update_handover,
        current_handover=current_handover,
    )

    if stale_entries:
        details = [
            f"{entry.relative_path} ({', '.join(entry.reasons)})"
            for entry in stale_entries
        ]
        return DiagnosticCheck(
            name="Stale workflow",
            passed=True,
            detail=f"Workflow files need native CLI upgrade: {'; '.join(details)}",
            informational=True,
        )
    return DiagnosticCheck(
        name="Stale workflow",
        passed=True,
        detail="Workflow files use native cyclopsctl tasks CLI references",
    )


def check_ai_context_size(
    ai_context: Path,
    *,
    max_chars: int | None = None,
) -> DiagnosticCheck | None:
    """Warn when ``ai-context.md`` is so large that cyclopsctl truncates it.

    Everything past ``ai_context_max_chars`` is silently dropped from the
    prompt, and even below the cut a huge preamble slows every agent turn.
    ``## Project Memory`` sections are excluded from the measurement because
    cyclopsctl strips them before attaching the file.
    """
    from cyclopsctl.config import DEFAULT_AI_CONTEXT_MAX_CHARS
    from cyclopsctl.memory import strip_project_memory_section
    from cyclopsctl.prompt import LARGE_PROMPT_WARN_CHARS

    if not ai_context.is_file():
        return None
    try:
        raw = ai_context.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    size = len(strip_project_memory_section(raw))
    limit = max_chars if max_chars is not None else DEFAULT_AI_CONTEXT_MAX_CHARS
    if size > limit:
        return DiagnosticCheck(
            name="ai-context size",
            passed=True,
            informational=True,
            detail=(
                f"{ai_context.name} is {size:,} characters without Project Memory; cyclopsctl "
                f"truncates the prompt attachment at {limit:,}, so the agent never sees the tail. Move detail "
                "into docs/ and facts (`cyclopsctl memory add`), dedupe repeated sections, "
                "and keep the file well under the limit."
            ),
        )
    if size > LARGE_PROMPT_WARN_CHARS:
        return DiagnosticCheck(
            name="ai-context size",
            passed=True,
            informational=True,
            detail=(
                f"{ai_context.name} is {size:,} characters; that is prepended to every "
                "implementation prompt. Consider moving long sections into docs/."
            ),
        )
    return None


def check_active_tag_mismatch(
    project_root: Path,
    backend: TaskBackend,
    *,
    config_tag: str | None = None,
) -> DiagnosticCheck | None:
    """Warn when configured tag differs from backend active tag."""
    if not config_tag:
        return None

    active_tag = backend.current_tag(project_root)
    if active_tag == config_tag:
        return DiagnosticCheck(
            name="Active tag",
            passed=True,
            detail=f"Active tag {active_tag!r} matches config",
        )

    return DiagnosticCheck(
        name="Active tag",
        passed=True,
        detail=(
            f"Config tag {config_tag!r} differs from active tag {active_tag!r} "
            f"in task state"
        ),
        informational=True,
    )


def check_cloud_queue(
    project_root: Path,
    *,
    tag: str,
    cloud: CloudConfig,
    run_git: Callable[..., object] | None = None,
) -> DiagnosticCheck:
    """Warn when remaining cloud tasks need executor config or a Git origin."""

    @dataclass(frozen=True)
    class _CapsConfig:
        cloud: CloudConfig

    store = TaskStore(project_root=project_root)
    git_runner = run_git or _doctor_default_run_git
    caps = check_queue_capabilities(
        store,
        tag,
        _CapsConfig(cloud=cloud),
        project_root,
        run_git=git_runner,
    )

    if caps.cloud_tasks == 0:
        return DiagnosticCheck(
            name="Cloud",
            passed=True,
            detail="No remaining cloud tasks",
        )

    warnings: list[str] = []
    if not caps.cloud_configured:
        n = caps.cloud_tasks
        if n == 1:
            warnings.append("1 cloud task remains and [cloud] is not enabled")
        else:
            warnings.append(f"{n} cloud tasks remain and [cloud] is not enabled")

    if caps.cloud_tasks_needing_repo > 0 and caps.has_origin_remote is False:
        n = caps.cloud_tasks_needing_repo
        if n == 1:
            warnings.append(
                "1 cloud task needs the repository and there is no origin remote"
            )
        else:
            warnings.append(
                f"{n} cloud tasks need the repository and there is no origin remote"
            )

    if warnings:
        return DiagnosticCheck(
            name="Cloud",
            passed=True,
            detail="; ".join(warnings),
            informational=True,
        )

    task_word = "task" if caps.cloud_tasks == 1 else "tasks"
    return DiagnosticCheck(
        name="Cloud",
        passed=True,
        detail=f"{caps.cloud_tasks} cloud {task_word} remain; [cloud] is enabled",
    )


def _doctor_default_run_git(
    args: list[str] | str,
    **_kwargs: object,
) -> subprocess.CompletedProcess[str]:
    """UTF-8 git runner used when ``check_cloud_tasks`` is not given ``run_git``."""
    cwd = _kwargs.get("cwd")
    cwd_str = str(cwd) if cwd is not None else None
    if isinstance(args, str):
        return run_text(args, cwd=cwd_str)
    return run_text(list(args), cwd=cwd_str)


def check_resource_caps(
    project_root: Path,
    *,
    resources_configured: bool,
    which: Callable[[str], str | None] | None = None,
) -> DiagnosticCheck | None:
    """Warn when a heavy build system is present and no ``[resources]`` caps are set.

    Defaults already cap build jobs / test threads, but on 32 GB hosts a Rust
    or C++ workspace usually needs an explicit, lower setting. Also points at
    ``.wslconfig`` when WSL is available, because VM memory is outside any
    process-tree cap.
    """
    from cyclopsctl.resources import detect_heavy_build_markers

    markers = detect_heavy_build_markers(project_root)
    if not markers:
        return None
    lookup = which or shutil.which
    wsl_hint = ""
    if sys.platform == "win32" and lookup("wsl") is not None:
        wsl_hint = (
            " WSL detected: cap VM memory in %USERPROFILE%\\.wslconfig "
            "([wsl2] memory=...) since VMs are outside process-tree limits."
        )
    if resources_configured:
        return DiagnosticCheck(
            name="Resource caps",
            passed=True,
            detail=f"[resources] configured for {', '.join(markers)}.{wsl_hint}",
            informational=bool(wsl_hint),
        )
    return DiagnosticCheck(
        name="Resource caps",
        passed=True,
        detail=(
            f"Heavy build markers ({', '.join(markers)}) without an explicit "
            f"[resources] section; defaults cap build jobs at half the CPUs and "
            f"test threads at 2.{wsl_hint}"
        ),
        informational=True,
        remediation=(
            "Add [resources] to cyclopsctl.toml (max_build_jobs, max_test_threads, "
            "node_max_old_space_mb) sized for this machine's RAM."
        ),
    )


_RE_LEAN_VERSION_LINE = re.compile(
    r"Lean\s+\(version\s+([^\s,]+)",
    re.IGNORECASE,
)

_LEAN_ELAN_INSTALL_REMEDIATION = (
    "Install elan (Lean version manager): https://github.com/leanprover/elan#installation. "
    "From the Lake workspace directory, run `elan toolchain install` to match lean-toolchain, "
    "then `lake build`."
)


def find_lake_workspace(project_root: Path) -> Path | None:
    """Return the Lake workspace root when ``lakefile.*`` exists at root or under ``lean/``."""
    root = project_root.resolve()
    for candidate in (root, root / "lean"):
        if (candidate / "lakefile.lean").is_file() or (candidate / "lakefile.toml").is_file():
            return candidate
    return None


def _read_lean_toolchain_version(workspace: Path) -> str | None:
    path = workspace / "lean-toolchain"
    if not path.is_file():
        return None
    lines = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        return None
    spec = lines[0]
    if ":" in spec:
        spec = spec.rsplit(":", 1)[-1]
    return spec.strip().lstrip("v")


def _extract_lean_version_from_output(text: str) -> str | None:
    match = _RE_LEAN_VERSION_LINE.search(text)
    if match:
        return match.group(1).lstrip("v")
    fallback = re.search(r"\b(v?[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.]+)?)\b", text)
    if fallback:
        return fallback.group(1).lstrip("v")
    return None


def _lakefile_references_mathlib(workspace: Path) -> bool:
    for name in ("lakefile.lean", "lakefile.toml"):
        path = workspace / name
        if path.is_file() and "mathlib" in path.read_text(encoding="utf-8", errors="replace").lower():
            return True
    return False


def _lean_default_runner(
    args: list[str],
    *,
    cwd: str | None = None,
    **_kwargs: object,
) -> subprocess.CompletedProcess[str]:
    return run_text(args, cwd=cwd, timeout=30)


def check_lean_toolchain(
    project_root: Path,
    *,
    which: Callable[[str], str | None] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[DiagnosticCheck]:
    """Verify Lean 4 toolchain when a Lake manifest is present; otherwise return no checks."""
    workspace = find_lake_workspace(project_root)
    if workspace is None:
        return []

    lookup = which or shutil.which
    invoke = runner or _lean_default_runner
    cwd = str(workspace)
    checks: list[DiagnosticCheck] = []

    lake_path = lookup("lake")
    lean_path = lookup("lean")
    if lake_path is None:
        return [
            DiagnosticCheck(
                name="Lean toolchain",
                passed=False,
                detail="`lake` not found on PATH",
                remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
            )
        ]

    try:
        lake_completed = invoke(["lake", "--version"], cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [
            DiagnosticCheck(
                name="Lean toolchain",
                passed=False,
                detail=f"`lake --version` failed: {exc}",
                remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
            )
        ]

    if lake_completed.returncode != 0:
        detail = (lake_completed.stderr or lake_completed.stdout or "").strip() or "non-zero exit"
        return [
            DiagnosticCheck(
                name="Lean toolchain",
                passed=False,
                detail=f"`lake --version` failed: {detail}",
                remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
            )
        ]

    if lean_path is None:
        return [
            DiagnosticCheck(
                name="Lean toolchain",
                passed=False,
                detail="`lean` not found on PATH",
                remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
            )
        ]

    try:
        lean_completed = invoke(["lean", "--version"], cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [
            DiagnosticCheck(
                name="Lean toolchain",
                passed=False,
                detail=f"`lean --version` failed: {exc}",
                remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
            )
        ]

    if lean_completed.returncode != 0:
        detail = (lean_completed.stderr or lean_completed.stdout or "").strip() or "non-zero exit"
        return [
            DiagnosticCheck(
                name="Lean toolchain",
                passed=False,
                detail=f"`lean --version` failed: {detail}",
                remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
            )
        ]

    lean_version = _extract_lean_version_from_output(
        (lean_completed.stdout or "") + "\n" + (lean_completed.stderr or "")
    )
    expected = _read_lean_toolchain_version(workspace)
    proj_resolved = project_root.resolve()
    ws_resolved = workspace.resolve()
    if ws_resolved == proj_resolved:
        workspace_hint = "."
    else:
        workspace_hint = ws_resolved.relative_to(proj_resolved).as_posix()

    if expected is not None:
        if lean_version is None:
            return [
                DiagnosticCheck(
                    name="Lean toolchain",
                    passed=False,
                    detail=(
                        f"Could not parse Lean version from `lean --version` "
                        f"(expected {expected} from lean-toolchain)"
                    ),
                    remediation=_LEAN_ELAN_INSTALL_REMEDIATION,
                )
            ]
        if lean_version != expected:
            return [
                DiagnosticCheck(
                    name="Lean toolchain",
                    passed=False,
                    detail=(
                        f"Lean version {lean_version} does not match lean-toolchain ({expected}) "
                        f"in {workspace_hint}"
                    ),
                    remediation=(
                        f"In {cwd}, run `elan toolchain install` or `lake exe cache get` "
                        "to align with lean-toolchain."
                    ),
                )
            ]
        version_part = f"; lean {lean_version} matches lean-toolchain"
    else:
        version_part = f"; lean {lean_version}" if lean_version else ""

    checks.append(
        DiagnosticCheck(
            name="Lean toolchain",
            passed=True,
            detail=f"Lake workspace ({workspace_hint}): lake and lean on PATH{version_part}",
        )
    )

    elan_path = lookup("elan")
    if elan_path is None:
        checks.append(
            DiagnosticCheck(
                name="Lean elan",
                passed=True,
                informational=True,
                detail="`elan` not on PATH (lake/lean are available)",
                remediation=(
                    "Install elan for easier toolchain switching: "
                    "https://github.com/leanprover/elan#installation"
                ),
            )
        )

    if _lakefile_references_mathlib(workspace) and not (workspace / ".lake" / "packages" / "mathlib").is_dir():
        checks.append(
            DiagnosticCheck(
                name="Lean Mathlib cache",
                passed=True,
                informational=True,
                detail="lakefile references mathlib but .lake/packages/mathlib is missing",
                remediation=f"From {cwd}, run `lake exe cache get` to fetch prebuilt Mathlib artifacts.",
            )
        )

    return checks


def check_workspace_dirty(project_root: Path) -> DiagnosticCheck | None:
    """Report uncommitted git changes as an informational brownfield warning."""
    try:
        completed = run_text(
            ["git", "status", "--porcelain"],
            cwd=str(project_root),
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

    if completed.returncode != 0:
        return None

    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        return DiagnosticCheck(
            name="Workspace dirty",
            passed=True,
            detail="Worktree clean",
        )

    count = len(lines)
    noun = "change" if count == 1 else "changes"
    return DiagnosticCheck(
        name="Workspace dirty",
        passed=True,
        detail=f"{count} uncommitted {noun} in worktree",
        informational=True,
    )


def check_handover_in_queue(
    handover_path: Path,
    project_root: Path,
    backend: TaskBackend,
    *,
    tag: str | None = None,
) -> DiagnosticCheck | None:
    """Warn when the handover parent task id is absent from the queue."""
    if not handover_path.is_file():
        return None
    try:
        raw = read_prompt_text(handover_path)
        handover_task_id = parse_task_id(raw, required=False)
    except PromptError:
        return None
    if handover_task_id is None or handover_task_id == 0:
        return None

    try:
        backend.show(project_root, str(handover_task_id), tag=tag)
    except _BROWNFIELD_BACKEND_ERRORS as exc:
        message = str(exc).lower()
        if "not found" in message:
            return DiagnosticCheck(
                name="Handover in queue",
                passed=True,
                detail=f"Handover task {handover_task_id} not found in queue",
                informational=True,
            )
        return DiagnosticCheck(
            name="Handover in queue",
            passed=False,
            detail=str(exc),
        )

    return DiagnosticCheck(
        name="Handover in queue",
        passed=True,
        detail=f"Handover task {handover_task_id} exists in queue",
    )


def check_handover_task_status(
    handover_path: Path,
    project_root: Path,
    backend: TaskBackend,
    *,
    tag: str | None = None,
) -> DiagnosticCheck | None:
    """Warn when handover points at a done task while pending work remains."""
    if not handover_path.is_file():
        return None
    try:
        raw = read_prompt_text(handover_path)
        handover_task_id = parse_task_id(raw, required=False)
    except PromptError:
        return None
    if handover_task_id is None or handover_task_id == 0:
        return None

    try:
        pending = backend.list_pending(project_root, tag=tag)
    except _BROWNFIELD_BACKEND_ERRORS as exc:
        return DiagnosticCheck(
            name="Handover task status",
            passed=False,
            detail=str(exc),
        )

    if not pending:
        return DiagnosticCheck(
            name="Handover task status",
            passed=True,
            detail="No pending tasks in queue",
            informational=True,
        )

    try:
        detail = backend.show(project_root, str(handover_task_id), tag=tag)
    except _BROWNFIELD_BACKEND_ERRORS as exc:
        message = str(exc).lower()
        if "not found" in message:
            return None
        return DiagnosticCheck(
            name="Handover task status",
            passed=False,
            detail=str(exc),
        )

    status = (detail.status or "").strip().lower()
    if status == "done":
        return DiagnosticCheck(
            name="Handover task status",
            passed=True,
            detail=(
                f"Handover task {handover_task_id} is done but "
                f"{len(pending)} pending task(s) remain"
            ),
            informational=True,
        )

    return DiagnosticCheck(
        name="Handover task status",
        passed=True,
        detail=f"Handover task {handover_task_id} status is {status or 'unknown'}",
    )


def check_handover_drift(
    handover_path: Path,
    project_root: Path,
    backend: TaskBackend,
    *,
    tag: str | None = None,
) -> DiagnosticCheck:
    """Warn when handover Task ID is missing or differs from ``backend.get_next()``."""
    if not handover_path.is_file():
        return DiagnosticCheck(
            name="Handover drift",
            passed=True,
            detail=f"Handover file not found: {handover_path}",
            informational=True,
        )

    try:
        raw = read_prompt_text(handover_path)
        handover_task_id = parse_task_id(raw, required=False)
    except PromptError as exc:
        return DiagnosticCheck(
            name="Handover drift",
            passed=True,
            detail=str(exc),
            informational=True,
        )

    if handover_task_id is None:
        return DiagnosticCheck(
            name="Handover drift",
            passed=True,
            detail=f"Handover missing `# Task ID:` marker in {handover_path.name}",
            informational=True,
        )
    if handover_task_id == 0:
        return DiagnosticCheck(
            name="Handover drift",
            passed=True,
            detail=(
                f"Handover has placeholder Task ID 0 in {handover_path.name}; "
                "sync from queue before starting a run"
            ),
            informational=True,
        )

    alignment = compare_handover_to_backend_next(
        handover_path,
        project_root,
        backend,
        tag=tag,
    )
    if not alignment.checked:
        reason = alignment.skipped_reason or "alignment check skipped"
        return DiagnosticCheck(
            name="Handover drift",
            passed=True,
            detail=reason,
            informational=True,
        )
    if alignment.aligned:
        return DiagnosticCheck(
            name="Handover drift",
            passed=True,
            detail=(
                f"Handover task {alignment.handover_task_id} matches "
                f"backend.get_next() task {alignment.next_task_id}"
            ),
        )

    return DiagnosticCheck(
        name="Handover drift",
        passed=True,
        detail=(
            f"Handover task {alignment.handover_task_id} differs from "
            f"backend.get_next() task {alignment.next_task_id}"
        ),
        informational=True,
    )


def check_context(
    project_root: Path,
    *,
    ai_context: Path | None = None,
    memory: MemoryConfig | None = None,
) -> DiagnosticCheck | None:
    """Informational checks for policy form, topics, index, and always facts."""
    memory_cfg = memory if memory is not None else MemoryConfig()
    context_path = ai_context if ai_context is not None else project_root / "ai-context.md"
    topics_dir = project_root / "ai-context" / "topics"
    findings: list[str] = []

    topics: list = []
    if topics_dir.is_dir():
        topics = load_all_topics(topics_dir)
        for path in sorted(topics_dir.glob("*.md")):
            topic = load_topic(path)
            rel = path.relative_to(project_root).as_posix()
            if topic.char_count > memory_cfg.topic_max_chars:
                findings.append(
                    f"{rel} is {topic.char_count} characters "
                    f"(limit {memory_cfg.topic_max_chars})"
                )
            if topic.error is not None:
                findings.append(f"{rel}: {topic.error}")

        by_id: dict[str, list[str]] = {}
        for path in sorted(topics_dir.glob("*.md")):
            topic = load_topic(path)
            if not topic.id or topic.error is not None:
                continue
            rel = path.relative_to(project_root).as_posix()
            by_id.setdefault(topic.id, []).append(rel)
        for topic_id, paths in sorted(by_id.items()):
            if len(paths) > 1:
                findings.append(
                    f"topics share id {topic_id!r}: {', '.join(paths)}"
                )

    ai_text: str | None = None
    if context_path.is_file():
        try:
            ai_text = context_path.read_text(encoding="utf-8")
        except OSError:
            ai_text = None

    if ai_text is not None:
        if not is_policy_form(ai_text):
            findings.append(
                "Run cyclopsctl memory migrate to send the short policy instead of "
                "the whole file."
            )
        else:
            policy = extract_policy(ai_text, -1)
            if len(policy) > memory_cfg.policy_max_chars:
                findings.append(
                    f"allowlisted policy is {len(policy)} chars "
                    f"(limit {memory_cfg.policy_max_chars})"
                )
            for match in _H2_HEADING_RE.finditer(ai_text):
                heading = match.group(0).rstrip()
                if heading not in _POLICY_ALLOWED_HEADINGS:
                    findings.append(f"{heading}: move to a topic or delete")

        if topics:
            expected = read_topic_index(generate_topic_index_block(topics))
            actual = read_topic_index(ai_text)
            if actual is None:
                findings.append("topic index block is missing")
            elif actual != expected:
                findings.append("topic index block does not match topic files")
    elif topics:
        findings.append("topic index block is missing")

    always_ids = [
        fact.id
        for fact in load_facts(facts_path(project_root))
        if "always" in {tag.lower() for tag in fact.tags}
    ]
    if len(always_ids) > MAX_ALWAYS_FACTS:
        extra = ", ".join(str(fact_id) for fact_id in always_ids[MAX_ALWAYS_FACTS:])
        findings.append(f"more than {MAX_ALWAYS_FACTS} facts are tagged always: {extra}")

    if not findings:
        return None
    return DiagnosticCheck(
        name="context",
        passed=True,
        informational=True,
        detail="; ".join(findings),
    )


def run_brownfield_readiness_checks(
    project_root: Path,
    backend: TaskBackend,
    *,
    current_handover: Path,
    ai_context: Path | None = None,
    update_handover: Path | None = None,
    config_tag: str | None = None,
    include_workspace_dirty: bool = True,
) -> list[DiagnosticCheck]:
    """Run warn-by-default brownfield readiness checks via ``TaskBackend``."""
    checks: list[DiagnosticCheck] = [
        check_handover_drift(
            current_handover,
            project_root,
            backend,
            tag=config_tag,
        ),
    ]

    in_queue = check_handover_in_queue(
        current_handover,
        project_root,
        backend,
        tag=config_tag,
    )
    if in_queue is not None:
        checks.append(in_queue)

    task_status = check_handover_task_status(
        current_handover,
        project_root,
        backend,
        tag=config_tag,
    )
    if task_status is not None:
        checks.append(task_status)

    checks.append(
        check_stale_workflow_files(
            project_root,
            ai_context=ai_context,
            update_handover=update_handover,
            current_handover=current_handover,
        )
    )
    checks.append(check_installed_reference_files(project_root))

    size_check = check_ai_context_size(
        ai_context if ai_context is not None else project_root / "ai-context.md"
    )
    if size_check is not None:
        checks.append(size_check)

    tag_check = check_active_tag_mismatch(
        project_root,
        backend,
        config_tag=config_tag,
    )
    if tag_check is not None:
        checks.append(tag_check)

    if include_workspace_dirty:
        dirty_check = check_workspace_dirty(project_root)
        if dirty_check is not None:
            checks.append(dirty_check)

    return checks


def _resolve_brownfield_backend(
    config: DoctorConfig | LaunchConfig,
    *,
    runner: Callable | None = None,
) -> TaskBackend:
    _ = (config, runner)
    return get_task_backend(TaskBackendConfig(task_backend="native"))


def run_diagnostics(
    config: DoctorConfig,
    *,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    runner: Callable | None = None,
    lean_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    bridge_manager: Callable[[Path], Iterator[object | None]] | None = None,
    brownfield_ai_context: Path | None = None,
    brownfield_update_handover: Path | None = None,
    include_workspace_dirty: bool = False,
) -> list[DiagnosticCheck]:
    """Run all doctor checks and return ordered results."""
    checks = [check_api_key(env=env)]
    checks.append(check_sdk_bridge(config.project_root, bridge_manager=bridge_manager))
    checks.append(check_native_tasks_directory(config.project_root))
    resource_check = check_resource_caps(
        config.project_root,
        resources_configured=config.resources_configured,
        which=which,
    )
    if resource_check is not None:
        checks.append(resource_check)
    version_check = check_project_version(config.project_root)
    if version_check is not None:
        checks.append(version_check)

    checks.extend(
        check_lean_toolchain(
            config.project_root,
            which=which,
            runner=lean_runner,
        )
    )

    if native_tasks_storage_exists(config.project_root):
        backend = _resolve_brownfield_backend(config, runner=runner)
        active_tag = config.tag or backend.current_tag(config.project_root)
        checks.append(
            check_complexity_report_readable(
                config.complexity_report,
                warn_missing=True,
            )
        )
        checks.append(
            check_cloud_queue(
                config.project_root,
                tag=active_tag,
                cloud=config.cloud,
            )
        )
        checks.extend(
            run_brownfield_readiness_checks(
                config.project_root,
                backend,
                current_handover=config.current_handover,
                ai_context=brownfield_ai_context,
                update_handover=brownfield_update_handover,
                config_tag=config.tag,
                include_workspace_dirty=include_workspace_dirty,
            )
        )

    memory_cfg = getattr(config, "memory", None)
    context_check = check_context(
        config.project_root,
        ai_context=brownfield_ai_context,
        memory=memory_cfg if isinstance(memory_cfg, MemoryConfig) else None,
    )
    if context_check is not None:
        checks.append(context_check)

    return enrich_checks_with_remediation(checks, config.project_root)


def run_launch_diagnostics(
    config: LaunchConfig,
    *,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    runner: Callable | None = None,
    bridge_manager: Callable[[Path], Iterator[object | None]] | None = None,
) -> list[DiagnosticCheck]:
    """Run launcher preflight checks (doctor checks plus file and list summary)."""
    doctor_config = DoctorConfig(
        project_root=config.project_root,
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        task_backend=config.task_backend,
        tag=config.tag,
        plain=config.plain,
        state_file=config.state_file,
    )
    checks = run_diagnostics(
        doctor_config,
        env=env,
        which=which,
        runner=runner,
        bridge_manager=bridge_manager,
        brownfield_ai_context=config.ai_context,
        brownfield_update_handover=config.update_handover,
        include_workspace_dirty=True,
    )
    native_backend = get_task_backend(TaskBackendConfig(task_backend="native"))
    launch_checks = [
        check_update_handover(config.update_handover),
        check_ai_context(config.ai_context),
        check_tasks_next(
            config.project_root,
            tag=config.tag,
            backend=native_backend,
        ),
        check_tasks_pending_list(
            config.project_root,
            tag=config.tag,
            backend=native_backend,
        ),
    ]
    checks.extend(launch_checks)
    return enrich_checks_with_remediation(checks, config.project_root)


def exit_code_for_checks(checks: list[DiagnosticCheck]) -> int:
    """Map failed checks to startup vs general exit codes."""
    if all(check.passed for check in checks):
        return 0
    if any(not check.passed and check.name in _STARTUP_CHECKS for check in checks):
        return STARTUP_EXIT_CODE
    return GENERAL_EXIT_CODE


def format_diagnostics_plain(checks: list[DiagnosticCheck]) -> str:
    """Render doctor results as plain text."""
    lines: list[str] = ["Cyclopsctl doctor diagnostics", ""]
    for check in checks:
        status = "PASS" if check.passed else "FAIL"
        if check.passed and check.informational:
            status = "NOTE"
        lines.append(f"[{status}] {check.name}: {format_check_detail(check)}")
    lines.append("")
    if all(check.passed for check in checks):
        lines.append("All checks passed.")
    else:
        failed = sum(1 for check in checks if not check.passed)
        lines.append(f"{failed} check(s) failed.")
    return "\n".join(lines)


def render_diagnostics_rich(checks: list[DiagnosticCheck]) -> Table:
    """Build a Rich table for TTY output."""
    table = Table(title="Cyclopsctl doctor diagnostics", show_header=True)
    table.add_column("Status", style="bold", no_wrap=True)
    table.add_column("Check")
    table.add_column("Detail")

    for check in checks:
        if not check.passed:
            status = "[red]FAIL[/red]"
        elif check.informational:
            status = "[cyan]NOTE[/cyan]"
        else:
            status = "[green]PASS[/green]"
        table.add_row(status, check.name, format_check_detail(check))

    return table


def print_diagnostics(
    checks: list[DiagnosticCheck],
    *,
    plain: bool,
    stderr_is_tty: bool | None = None,
) -> None:
    """Print doctor results to stderr using Rich when appropriate."""
    use_rich = not plain and (stderr_is_tty if stderr_is_tty is not None else sys.stderr.isatty())
    if use_rich:
        console = Console(stderr=True)
        console.print(render_diagnostics_rich(checks))
        if all(check.passed for check in checks):
            console.print("[green]All checks passed.[/green]")
        else:
            failed = sum(1 for check in checks if not check.passed)
            console.print(f"[red]{failed} check(s) failed.[/red]")
        return

    print(format_diagnostics_plain(checks), file=sys.stderr)


def apply_safe_fixes(
    checks: list[DiagnosticCheck],
    config: DoctorConfig,
) -> list[str]:
    """Apply limited safe filesystem fixes; never run parse-prd or agents."""
    actions: list[str] = []
    env_path = (config.project_root / ".env").resolve()

    failed_names = {check.name for check in checks if not check.passed}
    if "CURSOR_API_KEY" in failed_names and not env_path.is_file():
        env_path.write_text(_ENV_STUB_CONTENT, encoding="utf-8", newline="\n")
        actions.append(f"Created stub .env at {env_path}")

    return actions


def format_fix_actions(actions: list[str]) -> str:
    """Render auto-fix actions as plain text."""
    if not actions:
        return ""
    lines = ["Applied safe fixes:", *([f"  - {action}" for action in actions]), ""]
    return "\n".join(lines)


def print_fix_actions(
    actions: list[str],
    *,
    plain: bool,
    stderr_is_tty: bool | None = None,
) -> None:
    """Print auto-fix summary to stderr."""
    if not actions:
        return
    use_rich = not plain and (stderr_is_tty if stderr_is_tty is not None else sys.stderr.isatty())
    if use_rich:
        console = Console(stderr=True)
        console.print("[cyan]Applied safe fixes:[/cyan]")
        for action in actions:
            console.print(f"  - {action}")
        console.print("")
        return
    print(format_fix_actions(actions), file=sys.stderr)


@contextmanager
def _noop_bridge(_workspace: Path) -> Iterator[None]:
    yield None


def run_doctor(
    config: DoctorConfig,
    *,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    runner: Callable | None = None,
    bridge_manager: Callable[[Path], Iterator[object | None]] | None = None,
    stderr_is_tty: bool | None = None,
) -> int:
    """Execute doctor diagnostics and return a process exit code."""
    if bridge_manager is None and not needs_windows_bridge_bootstrap():
        bridge_manager = _noop_bridge

    checks = run_diagnostics(
        config,
        env=env,
        which=which,
        runner=runner,
        bridge_manager=bridge_manager,
    )
    if config.fix:
        fix_actions = apply_safe_fixes(checks, config)
        print_fix_actions(fix_actions, plain=config.plain, stderr_is_tty=stderr_is_tty)
        if fix_actions:
            checks = run_diagnostics(
                config,
                env=env,
                which=which,
                runner=runner,
                bridge_manager=bridge_manager,
            )
    print_diagnostics(checks, plain=config.plain, stderr_is_tty=stderr_is_tty)
    return exit_code_for_checks(checks)
