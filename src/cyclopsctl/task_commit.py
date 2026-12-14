"""Decide which paths a local task may stage, without invoking git.

Compares a baseline porcelain snapshot with the current one. Gitignored files
never appear in porcelain, so they are neither staged nor breaches.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any
from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.cloud_executor import _is_secret_path, _porcelain_path
from cyclopsctl.console import detached_console_popen_kwargs
from cyclopsctl.subprocess_util import run_bytes
from cyclopsctl.git_summary import RunFn, _default_run_fn
from cyclopsctl.tasks.tag_filename import sanitize_tag_filename
from cyclopsctl.git_summary import _is_orchestrator_state_line
from cyclopsctl.topics import TOPIC_ID_PATTERN
from cyclopsctl.state import write_atomic

_HANDOVER_PATHS = frozenset(
    {
        "current-handover-prompt.md",
        "update-handover-prompt.md",
    }
)
_HANDOVER_BACKUPS = frozenset(
    {
        "current-handover-prompt.md.bak",
        "update-handover-prompt.md.bak",
    }
)
_BOOKKEEPING_EXACT = frozenset({"ai-context.md", "CHANGELOG.md", "README.md"})
_SUBJECT_MAX = 72
# Windows CreateProcess rejects a command line of 32767 characters, including
# the program name and a terminating NUL. Stay under that after quoting.
_MAX_GIT_COMMAND_CHARS = 30_000
REOPEN_NOTE_MAX_DIFFSTAT_CHARS = 4_000
REOPEN_NOTE_REL = Path(".cyclopsctl/reopen-note")


@dataclass(frozen=True)
class TaskCommitPlan:
    """Stage list, path breaches, and the commit subject plus trailer."""

    stage_paths: tuple[str, ...]
    breaches: tuple[str, ...]
    subject: str
    body: str


@dataclass(frozen=True)
class CommitBaselineResult:
    """Outcome of ensuring a per-task porcelain baseline on disk."""

    baseline_path: Path | None
    skip_commit: bool
    reused: bool


WarningFn = Callable[[str], None]


def commit_baseline_path(
    project_root: Path,
    tag: str | None,
    task_id: int | str,
) -> Path:
    """``.cyclopsctl/commit-baseline/<sanitized-tag>/<task-id>.txt``."""
    safe_tag = sanitize_tag_filename(tag or "master")
    return project_root / ".cyclopsctl" / "commit-baseline" / safe_tag / f"{task_id}.txt"


def ensure_commit_baseline(
    project_root: Path,
    tag: str | None,
    task_id: int | str,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
    on_warning: WarningFn | None = None,
) -> CommitBaselineResult:
    """Capture ``git status --porcelain`` once per task, or reuse an existing file.

    When the project is not inside a git work tree, no file is written,
    ``skip_commit`` is true, and one warning is emitted when ``on_warning`` is set.
    """
    path = commit_baseline_path(project_root, tag, task_id)
    if path.is_file():
        return CommitBaselineResult(
            baseline_path=path,
            skip_commit=False,
            reused=True,
        )
    runner = run_fn or _default_run_fn
    if not _is_git_work_tree(project_root, runner=runner, timeout=timeout):
        message = (
            f"Task {task_id}: project is not a git work tree; "
            "skipping commit baseline (commits will be skipped later)"
        )
        if on_warning is not None:
            on_warning(message)
        return CommitBaselineResult(
            baseline_path=None,
            skip_commit=True,
            reused=False,
        )
    porcelain = _capture_porcelain(project_root, runner=runner, timeout=timeout)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(porcelain, encoding="utf-8", newline="\n")
    return CommitBaselineResult(
        baseline_path=path,
        skip_commit=False,
        reused=False,
    )


def _is_git_work_tree(
    project_root: Path,
    *,
    runner: RunFn,
    timeout: float,
) -> bool:
    try:
        completed = runner(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if completed.returncode != 0:
        return False
    return (completed.stdout or "").strip().lower() == "true"


def _capture_porcelain(
    project_root: Path,
    *,
    runner: RunFn,
    timeout: float,
) -> str:
    try:
        completed = runner(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return completed.stdout or ""


def format_task_commit_subject(task_id: int | str, title: str) -> str:
    """``task <id>: <title>`` with newlines flattened and length capped at 72."""
    flat_title = title.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    subject = f"task {task_id}: {flat_title}"
    if len(subject) > _SUBJECT_MAX:
        return subject[:_SUBJECT_MAX]
    return subject


def format_task_commit_body(task_id: int | str) -> str:
    """Trailer line recorded in the commit body."""
    return f"Cyclopsctl-Task: {task_id}"


class TaskCommitError(Exception):
    """Local per-task commit stopped the cycle. Process exit code is 1."""

    exit_code = 1


class PathBreachError(TaskCommitError):
    """Changed paths sit outside the task allowlist."""

    def __init__(self, task_id: int | str, paths: tuple[str, ...]) -> None:
        self.task_id = task_id
        self.paths = paths
        listed = ", ".join(paths)
        super().__init__(f"Task {task_id}: path breach: {listed}")


class ReopenUncommittedOwnerError(TaskCommitError):
    """A path breach would reopen a done owner that never committed in this run."""

    exit_code = 2
    incident_key = "reopen_uncommitted_owner"

    def __init__(
        self,
        caller_task_id: int,
        *,
        owner_task_ids: tuple[int, ...],
        breach_paths: tuple[str, ...],
    ) -> None:
        self.caller_task_id = caller_task_id
        self.owner_task_ids = owner_task_ids
        self.breach_paths = breach_paths
        owners = ", ".join(str(owner_id) for owner_id in owner_task_ids)
        paths = ", ".join(breach_paths)
        super().__init__(
            f"Task {caller_task_id}: cannot reopen uncommitted owner(s) {owners} "
            f"for paths {paths}"
        )


def reopen_note_path(
    project_root: Path,
    tag: str | None,
    owner_task_id: int | str,
) -> Path:
    """``.cyclopsctl/reopen-note/<sanitized-tag>/<owner-id>.json``."""
    safe_tag = sanitize_tag_filename(tag or "master")
    return (
        project_root.resolve()
        / REOPEN_NOTE_REL
        / safe_tag
        / f"{owner_task_id}.json"
    )


def capture_git_diff_stat_for_paths(
    project_root: Path,
    paths: Sequence[str],
    *,
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
    max_chars: int = REOPEN_NOTE_MAX_DIFFSTAT_CHARS,
) -> str:
    """Capped ``git diff --stat HEAD --`` for the given path list."""
    if not paths:
        return ""
    runner = run_fn or _default_run_fn
    args = ["git", "diff", "--stat", "HEAD", "--", *paths]
    try:
        completed = runner(args, cwd=project_root, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    text = (completed.stdout or "").strip()
    if len(text) > max_chars:
        return text[:max_chars] + "\n...(truncated)"
    return text


def write_reopen_note(
    project_root: Path,
    tag: str | None,
    owner_task_id: int,
    *,
    caller_task_id: int,
    caller_title: str,
    breach_paths: Sequence[str],
    diff_stat: str,
) -> Path:
    """Write the owner's reopen sidecar atomically."""
    payload = {
        "breach_paths": list(breach_paths),
        "caller_task_id": caller_task_id,
        "caller_title": caller_title,
        "diff_stat": diff_stat,
    }
    path = reopen_note_path(project_root, tag, owner_task_id)
    write_atomic(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", newline="")
    return path


def read_reopen_note(
    project_root: Path,
    tag: str | None,
    owner_task_id: int | str,
) -> dict[str, Any] | None:
    path = reopen_note_path(project_root, tag, owner_task_id)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def delete_reopen_note(
    project_root: Path,
    tag: str | None,
    owner_task_id: int | str,
) -> None:
    reopen_note_path(project_root, tag, owner_task_id).unlink(missing_ok=True)


def format_reopen_context_section(note: Mapping[str, Any]) -> str:
    """Markdown block injected before the owner's implementation prompt."""
    caller_id = note.get("caller_task_id")
    caller_title = note.get("caller_title") or ""
    breach_paths = note.get("breach_paths")
    diff_stat = note.get("diff_stat") or ""
    if not isinstance(caller_id, int):
        return ""
    if not isinstance(breach_paths, list):
        breach_paths = []
    listed = ", ".join(str(path) for path in breach_paths if isinstance(path, str))
    lines = [
        "## Reopen context",
        "",
        (
            f"Task **{caller_id}** ({caller_title}) changed paths outside its allowlist "
            f"that belong to this task: {listed}."
        ),
        "",
        "Diff stat:",
        "```",
        str(diff_stat).strip() or "(no diff)",
        "```",
        "",
        (
            f"Incorporate or cleanly resolve what task **{caller_id}** needed in those "
            "files, then finish this task's scope."
        ),
    ]
    return "\n".join(lines)


def read_commit_baseline(path: Path) -> str:
    """Porcelain text stored by :func:`ensure_commit_baseline`."""
    return path.read_text(encoding="utf-8")


def porcelain_paths_outside_denylist(porcelain: str) -> tuple[str, ...]:
    """Forward-slash paths in porcelain that are not on the per-task commit denylist."""
    paths: list[str] = []
    for line in porcelain.splitlines():
        if len(line) < 4 or not line.strip():
            continue
        path = _porcelain_path(line)
        if not path or _is_denied(path):
            continue
        paths.append(path)
    return tuple(sorted(set(paths)))


def capture_porcelain(
    project_root: Path,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
) -> str:
    """Current ``git status --porcelain --untracked-files=all`` text."""
    runner = run_fn or _default_run_fn
    return _capture_porcelain(project_root, runner=runner, timeout=timeout)


def delete_commit_baseline(path: Path) -> None:
    """Remove a task baseline after an allowed finish (commit, skip, or hold-release)."""
    path.unlink(missing_ok=True)


def git_author_ident_configured(
    project_root: Path,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 15.0,
) -> bool:
    """True when ``git var GIT_AUTHOR_IDENT`` exits 0.

    A non-zero exit means Git has no usable ``user.name`` or ``user.email``.
    This never writes git config.
    """
    runner = run_fn or _default_run_fn
    try:
        completed = runner(
            ["git", "var", "GIT_AUTHOR_IDENT"],
            cwd=project_root,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def _cmdline_arg_length(arg: str) -> int:
    """Exact character count ``subprocess.list2cmdline([arg])`` produces."""
    if arg and not any(ch in arg for ch in (" ", "\t", "\\", '"')):
        return len(arg)
    return len(subprocess.list2cmdline([arg]))


def git_command_line_length(args: Sequence[str]) -> int:
    """Characters Windows would place in ``CreateProcess`` ``lpCommandLine``.

    Matches ``len(subprocess.list2cmdline(list(args)))`` without rebuilding
    the full quoted string on every incremental check. The same measure is
    used on every platform so a chunk that fits here also fits under the
    32767-character Windows limit.
    """
    if not args:
        return 0
    return sum(_cmdline_arg_length(arg) for arg in args) + len(args) - 1


_GIT_ADD_PREFIX_LEN = git_command_line_length(["git", "add", "--"])


def git_add_commands(paths: Sequence[str]) -> list[list[str]]:
    """``git add --`` commands whose command lines stay within the budget.

    Paths stay in order. A single path that is already over the budget is
    still emitted alone. An empty list is one ``git add --`` with no paths,
    matching the previous one-shot call.
    """
    if not paths:
        return [["git", "add", "--"]]
    commands: list[list[str]] = []
    current: list[str] = []
    current_len = _GIT_ADD_PREFIX_LEN
    for path in paths:
        addition = 1 + _cmdline_arg_length(path)
        if current and current_len + addition > _MAX_GIT_COMMAND_CHARS:
            commands.append(["git", "add", "--", *current])
            current = [path]
            current_len = _GIT_ADD_PREFIX_LEN + addition
            continue
        current.append(path)
        current_len += addition
    if current:
        commands.append(["git", "add", "--", *current])
    return commands


def _stage_git_paths_via_stdin(
    project_root: Path,
    paths: Sequence[str],
    *,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    """Stage ``paths`` in one ``git add`` call by streaming NUL-delimited pathspecs on stdin."""
    args = ["git", "add", "--pathspec-from-file=-", "--pathspec-file-nul"]
    payload = "\0".join(paths).encode("utf-8")
    try:
        completed = run_bytes(
            args,
            cwd=str(project_root),
            input_bytes=payload,
            timeout=timeout,
            creationflags=detached_console_popen_kwargs().get("creationflags"),
        )
    except OSError as exc:
        detail = str(exc).strip() or "git add failed"
        raise TaskCommitError(detail) from exc
    return subprocess.CompletedProcess(
        args,
        completed.returncode,
        (completed.stdout or b"").decode("utf-8", errors="replace"),
        (completed.stderr or b"").decode("utf-8", errors="replace"),
    )


def stage_git_paths(
    project_root: Path,
    paths: Sequence[str],
    *,
    run_fn: RunFn | None = None,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    """Stage ``paths`` without placing the whole list on one command line.

    For real git execution (default runner), streams NUL-delimited pathspecs
    over stdin via ``git add --pathspec-from-file=- --pathspec-file-nul`` so
    even thousands of paths run in one short subprocess invocation. Custom
    ``run_fn`` hooks (and older Git without ``--pathspec-from-file``) fall
    back to chunked ``git add -- <paths>`` commands.

    A non-zero ``git add`` stops the sequence and is returned. ``OSError``
    from ``git add``, including WinError 206, is :class:`TaskCommitError`.
    """
    if not paths:
        return subprocess.CompletedProcess(["git", "add", "--"], 0, "", "")
    if run_fn is None or run_fn is _default_run_fn:
        completed = _stage_git_paths_via_stdin(project_root, paths, timeout=timeout)
        stderr_lower = (completed.stderr or "").lower()
        if completed.returncode == 0 or "pathspec-from-file" not in stderr_lower:
            return completed
    runner = run_fn or _default_run_fn
    last = subprocess.CompletedProcess(["git", "add", "--"], 0, "", "")
    for args in git_add_commands(paths):
        try:
            last = runner(args, cwd=project_root, timeout=timeout)
        except OSError as exc:
            detail = str(exc).strip() or "git add failed"
            raise TaskCommitError(detail) from exc
        if last.returncode != 0:
            return last
    return last


def commit_staged_plan(
    project_root: Path,
    plan: TaskCommitPlan,
    *,
    run_fn: RunFn | None = None,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    """Stage ``plan.stage_paths``, then one ``git commit`` with subject and trailer.

    No ``--no-verify`` and no git-config changes. Caller skips this when
    ``stage_paths`` is empty. ``OSError`` from add or commit, including
    WinError 206, is :class:`TaskCommitError`.
    """
    runner = run_fn or _default_run_fn
    added = stage_git_paths(
        project_root,
        plan.stage_paths,
        run_fn=run_fn,
        timeout=timeout,
    )
    if added.returncode != 0:
        return added
    try:
        return runner(
            ["git", "commit", "-m", plan.subject, "-m", plan.body],
            cwd=project_root,
            timeout=timeout,
        )
    except OSError as exc:
        detail = str(exc).strip() or "git commit failed"
        raise TaskCommitError(detail) from exc


def plan_task_commit(
    baseline_porcelain: str,
    current_porcelain: str,
    task_paths: list[str] | None,
    *,
    task_id: int | str,
    title: str,
    extra_allowed_paths: Sequence[str] = (),
    run_start_porcelain: str = "",
) -> TaskCommitPlan:
    """Select stage paths and breaches from two ``git status --porcelain`` snapshots.

    ``task_paths`` empty or missing allows every changed path outside the
    denylist. A non-empty list allows a change only when it sits inside that
    list, under ``docs/``, is exactly ``ai-context.md``, ``CHANGELOG.md``, or
    ``README.md``, is ``ai-context/topics/<valid-id>.md``, or is a companion
    lockfile of a listed manifest.

    A path whose porcelain signature already matches the baseline is ignored.
    It is not staged and it is not a breach. Likewise, a path outside the task
    allowlist whose signature already matched ``run_start_porcelain`` (pre-existing
    dirty work introduced before this run started, e.g. between a cancelled run
    and a resumed run with a reused baseline) is ignored rather than treated as
    a task path breach.
    """
    baseline = _index_porcelain(baseline_porcelain)
    run_start = _index_porcelain(run_start_porcelain)
    allowed = _merge_allowed_paths(task_paths, extra_allowed_paths)
    stage: list[str] = []
    breaches: list[str] = []
    for path, signature in _index_porcelain(current_porcelain).items():
        if signature == baseline.get(path):
            continue
        if _is_denied(path):
            continue
        if allowed and not _is_allowed(path, allowed):
            if signature == run_start.get(path):
                continue
            breaches.append(path)
            continue
        stage.append(path)
    return TaskCommitPlan(
        stage_paths=tuple(stage),
        breaches=tuple(breaches),
        subject=format_task_commit_subject(task_id, title),
        body=format_task_commit_body(task_id),
    )


def _index_porcelain(text: str) -> dict[str, tuple[str, str]]:
    """Map each forward-slash path to ``(status, path)`` from a porcelain blob."""
    indexed: dict[str, tuple[str, str]] = {}
    for line in text.splitlines():
        if len(line) < 4:
            continue
        path = _porcelain_path(line)
        if not path:
            continue
        indexed[path] = (line[:2], path)
    return indexed


def _normalize_task_paths(task_paths: list[str] | None) -> tuple[str, ...]:
    if not task_paths:
        return ()
    normalized: list[str] = []
    for raw in task_paths:
        path = raw.replace("\\", "/").strip().strip("/")
        if path:
            normalized.append(path)
    return tuple(normalized)


def _merge_allowed_paths(
    task_paths: list[str] | None,
    extra_allowed_paths: Sequence[str],
) -> tuple[str, ...]:
    """Union of normalized ``task_paths`` and ``extra_allowed_paths``."""
    merged = list(_normalize_task_paths(task_paths))
    seen = set(merged)
    for path in _normalize_task_paths(list(extra_allowed_paths)):
        if path not in seen:
            merged.append(path)
            seen.add(path)
    return tuple(merged)


_TEST_DIR_PREFIXES = ("tests/", "test/", "__tests__/", "spec/")


def is_test_or_fixture_path(
    path: str,
    *,
    failing_test_files: Collection[str] = (),
) -> bool:
    """True for test/fixture paths; false for denylisted and production source."""
    normalized = path.replace("\\", "/").strip().strip("/")
    if not normalized or _is_denied(normalized):
        return False
    failing = {
        entry.replace("\\", "/").strip().strip("/")
        for entry in failing_test_files
        if entry
    }
    if normalized in failing:
        return True
    for prefix in _TEST_DIR_PREFIXES:
        bare = prefix.rstrip("/")
        if normalized == bare or normalized.startswith(prefix):
            return True
    basename = normalized.rsplit("/", 1)[-1]
    if basename.endswith("_test.py"):
        return True
    if basename.startswith("test_") and basename.endswith(".py"):
        return True
    if basename.endswith("_test.go"):
        return True
    if ".test." in basename:
        return True
    if ".spec." in basename:
        return True
    return False


def is_ignored_worktree_noise(path: str) -> bool:
    """Handover files, their backups, secrets, and orchestrator state.

    A worktree agent must not land these. They are reverted and are not a
    path breach. Other paths outside the task list, including ``docs/`` and
    ``CHANGELOG.md``, still are.
    """
    normalized = path.replace("\\", "/").strip().strip("/")
    if not normalized:
        return False
    if normalized in _HANDOVER_BACKUPS:
        return True
    return _is_denied(normalized)


_BUILD_CACHE_DIR_NAMES = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".hypothesis",
        "node_modules",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".turbo",
        ".parcel-cache",
        ".gradle",
        ".venv",
    }
)
_ROOT_BUILD_OUTPUT_DIRS = frozenset({"target"})
_BUILD_ARTIFACT_SUFFIXES = (".pyc", ".pyo")


def _is_build_artifact_path(path: str) -> bool:
    """True for standard toolchain build/cache outputs that must never be staged or flagged."""
    normalized = path.replace("\\", "/").strip().strip("/")
    if not normalized:
        return False
    parts = normalized.split("/")
    if parts[0] in _ROOT_BUILD_OUTPUT_DIRS:
        return True
    if any(part in _BUILD_CACHE_DIR_NAMES for part in parts):
        return True
    return normalized.endswith(_BUILD_ARTIFACT_SUFFIXES)


def _is_denied(path: str) -> bool:
    probe = f"?? {path}"
    if _is_orchestrator_state_line(probe):
        return True
    if _is_secret_path(path):
        return True
    if _is_build_artifact_path(path):
        return True
    return path in _HANDOVER_PATHS


# Manifest basename → sibling lockfile basenames. Cargo is not here: one
# workspace lockfile lives at the repo root, not beside a member manifest.
_SIBLING_LOCKFILES: dict[str, tuple[str, ...]] = {
    "package.json": (
        "package-lock.json",
        "npm-shrinkwrap.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
    ),
    "pyproject.toml": ("uv.lock", "poetry.lock"),
    "requirements.txt": ("uv.lock", "poetry.lock"),
    "Pipfile": ("Pipfile.lock",),
    "go.mod": ("go.sum",),
    "composer.json": ("composer.lock",),
    "Gemfile": ("Gemfile.lock",),
}


def _sibling_path(manifest: str, name: str) -> str:
    parent, sep, _base = manifest.rpartition("/")
    if sep:
        return f"{parent}/{name}"
    return name


def _companion_lockfiles(task_paths: tuple[str, ...]) -> frozenset[str]:
    """Lockfiles owned by manifests already present in ``task_paths``.

    Paths are repo-relative with forward slashes. A listed ``Cargo.toml`` at
    any depth allows only the repo-root ``Cargo.lock``. Other manifests allow
    the sibling lockfile that tool rewrites. Directory entries do not imply a
    manifest; the manifest path itself must be listed.
    """
    found: set[str] = set()
    for allowed in task_paths:
        name = allowed.rsplit("/", 1)[-1]
        if name == "Cargo.toml":
            found.add("Cargo.lock")
            continue
        for lock_name in _SIBLING_LOCKFILES.get(name, ()):
            found.add(_sibling_path(allowed, lock_name))
    return frozenset(found)


def _is_companion_lockfile(path: str, task_paths: tuple[str, ...]) -> bool:
    """True when ``path`` is a lockfile of a manifest in ``task_paths``."""
    if not task_paths:
        return False
    return path in _companion_lockfiles(task_paths)


def _is_ai_context_topic_bookkeeping(path: str) -> bool:
    parts = path.split("/")
    if len(parts) != 3 or parts[0] != "ai-context" or parts[1] != "topics":
        return False
    filename = parts[2]
    if not filename.endswith(".md") or len(filename) < 4:
        return False
    topic_id = filename[:-3]
    return TOPIC_ID_PATTERN.match(topic_id) is not None


def _is_bookkeeping(path: str) -> bool:
    return (
        path in _BOOKKEEPING_EXACT
        or path.startswith("docs/")
        or _is_ai_context_topic_bookkeeping(path)
    )


def _task_id(task: Mapping[str, Any]) -> int | None:
    raw_id = task.get("id")
    if isinstance(raw_id, bool):
        return None
    if isinstance(raw_id, int):
        return raw_id
    if isinstance(raw_id, str) and raw_id.isdigit():
        return int(raw_id)
    return None


def _tasks_by_id(tasks: Sequence[Mapping[str, Any]]) -> dict[int, Mapping[str, Any]]:
    found: dict[int, Mapping[str, Any]] = {}
    for task in tasks:
        task_id = _task_id(task)
        if task_id is not None:
            found[task_id] = task
    return found


def _dependency_ids(task: Mapping[str, Any]) -> tuple[int, ...]:
    deps = task.get("dependencies") or []
    if not isinstance(deps, list):
        return ()
    found: list[int] = []
    for dep in deps:
        if isinstance(dep, bool):
            continue
        if isinstance(dep, int):
            found.append(dep)
        elif isinstance(dep, str) and dep.isdigit():
            found.append(int(dep))
    return tuple(found)


def _listed_paths(task: Mapping[str, Any]) -> tuple[str, ...]:
    raw_paths = task.get("paths")
    if not isinstance(raw_paths, list):
        return ()
    return _normalize_task_paths([str(entry) for entry in raw_paths])


def done_dependency_owners(
    tasks: Sequence[Mapping[str, Any]],
    task_id: int,
) -> dict[str, int]:
    """Map each path on a done dependency to the nearest such task.

    Direct dependencies are visited before their own dependencies. The first
    done task that lists a path owns it.
    """
    by_id = _tasks_by_id(tasks)
    owners: dict[str, int] = {}
    seen: set[int] = set()

    def walk(current: int) -> None:
        task = by_id.get(current)
        if task is None:
            return
        for dep_id in _dependency_ids(task):
            if dep_id in seen:
                continue
            seen.add(dep_id)
            dep_task = by_id.get(dep_id)
            if dep_task is None:
                continue
            if str(dep_task.get("status") or "").strip() == "done":
                for path in _listed_paths(dep_task):
                    owners.setdefault(path, dep_id)
            walk(dep_id)

    walk(task_id)
    return owners


def paths_from_done_dependencies(
    tasks: Sequence[Mapping[str, Any]],
    task_id: int,
) -> tuple[str, ...]:
    """Paths listed on done dependencies, nearest owner first."""
    return tuple(done_dependency_owners(tasks, task_id))


def owner_for_breach(path: str, owners: Mapping[str, int]) -> int | None:
    """Task id of the listed path that contains ``path``, preferring the longer prefix."""
    best_length = -1
    best_owner: int | None = None
    for listed, owner_id in owners.items():
        if path == listed or path.startswith(f"{listed}/"):
            if len(listed) > best_length:
                best_length = len(listed)
                best_owner = owner_id
    return best_owner


def split_breach_owners(
    breaches: Sequence[str],
    owners: Mapping[str, int],
) -> tuple[dict[int, tuple[str, ...]], tuple[str, ...]]:
    """Split breach paths into those owned by a done dependency and the rest."""
    by_owner: dict[int, list[str]] = {}
    other: list[str] = []
    for path in breaches:
        owner = owner_for_breach(path, owners)
        if owner is None:
            other.append(path)
        else:
            by_owner.setdefault(owner, []).append(path)
    return (
        {owner_id: tuple(paths) for owner_id, paths in by_owner.items()},
        tuple(other),
    )


def porcelain_omitting(porcelain: str, paths: Sequence[str]) -> str:
    """Porcelain text with lines for ``paths`` removed."""
    omit = {path.replace("\\", "/").strip().strip("/") for path in paths if path}
    kept: list[str] = []
    for line in porcelain.splitlines():
        path = _porcelain_path(line) if len(line) >= 4 else ""
        if path and path in omit:
            continue
        kept.append(line)
    if not kept:
        return ""
    return "\n".join(kept) + "\n"


def write_commit_baseline(
    project_root: Path,
    tag: str | None,
    task_id: int | str,
    porcelain: str,
) -> Path:
    """Write ``porcelain`` as the task baseline, replacing any existing file."""
    path = commit_baseline_path(project_root, tag, task_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(porcelain, encoding="utf-8", newline="\n")
    return path


def _is_allowed(path: str, task_paths: tuple[str, ...]) -> bool:
    if _is_bookkeeping(path):
        return True
    if any(path == allowed or path.startswith(f"{allowed}/") for allowed in task_paths):
        return True
    if _is_companion_lockfile(path, task_paths):
        return True
    return False


def _is_worktree_allowed(path: str, task_paths: tuple[str, ...]) -> bool:
    """Worktree agents may touch explicit task ``paths`` and their lockfiles.

    Bookkeeping paths are not implied. A companion lockfile is allowed when
    its manifest is already in ``task_paths``.
    """
    if any(path == allowed or path.startswith(f"{allowed}/") for allowed in task_paths):
        return True
    if _is_companion_lockfile(path, task_paths):
        return True
    return False


def worktree_path_breaches(
    changed_paths: Sequence[str],
    task_paths: list[str] | None,
) -> tuple[str, ...]:
    """Paths changed in a worktree that sit outside the task path list.

    Changes outside ``task_paths`` are breaches, including ``docs/`` and
    ``CHANGELOG.md``. Handover files, their ``.bak`` copies, secrets, and
    ``.cyclopsctl/`` are not breaches. A companion lockfile of a listed
    manifest is not a breach. Empty or missing ``task_paths`` treats every
    other changed path as a breach.
    """
    allowed = _normalize_task_paths(task_paths)
    breaches: list[str] = []
    for raw in changed_paths:
        path = raw.replace("\\", "/").strip().strip("/")
        if not path or is_ignored_worktree_noise(path):
            continue
        if allowed and _is_worktree_allowed(path, allowed):
            continue
        breaches.append(path)
    return tuple(sorted(set(breaches)))
