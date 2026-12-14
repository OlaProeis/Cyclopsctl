"""Winning commit on ``refs/cyclopsctl/best/<tag>`` without moving HEAD.

On a strict improvement the caller asks for a snapshot. The snapshot uses a
temporary ``GIT_INDEX_FILE`` started from ``HEAD``, then porcelain so the
private index matches the worktree. ``.cyclopsctl`` and secret paths are left
out. ``write-tree`` and ``commit-tree`` create the commit; ``update-ref``
points the per-tag best ref at it. The operator index and ``HEAD`` stay put.

A directory that is not a worktree is initialized with ``git init`` and the
snapshot continues. ``HEAD`` may stay unborn; the best ref is a separate
commit. A missing ``git`` binary, a failed ``git init``, a tag containing
``/`` or ``..``, or any later git error logs one warning and stores
``tree: null``. The measurement stays ``ok``.

``restore_winning_tree`` writes the worktree back to a stored tree when that
measurement did not become best. ``HEAD``, the index, secret paths, and
``.cyclopsctl`` stay as they are. Callers use it before the planner and on
stop paths (including deadline, operator stop, and planner stop). A Ctrl+C
path must not call it.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath

from cyclopsctl.cloud_executor import _is_secret_path, _porcelain_path
from cyclopsctl.iteration_objectives import Measurement
from cyclopsctl.subprocess_util import run_bytes, run_text

logger = logging.getLogger(__name__)


def matches_iteration_patterns(rel_path: str, patterns: Sequence[str]) -> bool:
    """True when a relative path matches any iteration glob.

    Paths are normalized to POSIX (backslashes become ``/``). ``*`` matches
    inside one path segment. ``**`` matches zero or more directories. A
    trailing ``/`` is treated as ``/**``.
    """
    path_parts = _posix_parts(rel_path)
    if not path_parts:
        return False
    for pattern in patterns:
        if _pattern_matches(path_parts, pattern):
            return True
    return False


def snapshot_baseline_tree(
    repo_root: Path,
    *,
    preserve_paths: Sequence[str] = (),
) -> str:
    """Tree sha of the worktree, excluding orchestrator, secret, and preserve paths.

    Uses ``git write-tree`` on a temporary index. Does not move ``HEAD`` or
    the operator index. Returns ``""`` and logs one warning when git cannot
    snapshot the worktree.
    """
    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("iteration baseline snapshot skipped: %s", reason)

    root = Path(repo_root)
    base_env = os.environ.copy()
    inside = _git(["git", "rev-parse", "--is-inside-work-tree"], root, base_env)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        warn("git worktree is not available")
        return ""

    head = _git(["git", "rev-parse", "--verify", "HEAD"], root, base_env)
    head_sha = (head.stdout or "").strip() if head.returncode == 0 else ""

    status = _git(["git", "status", "--porcelain", "-uall"], root, base_env)
    if status.returncode != 0:
        warn(_git_reason("status", status))
        return ""

    def skip_preserve(path: str) -> bool:
        return matches_iteration_patterns(path, preserve_paths)

    index_path: str | None = None
    try:
        handle = tempfile.NamedTemporaryFile(prefix="cyclopsctl-baseline-", delete=False)
        index_path = handle.name
        handle.close()
        index_env = base_env.copy()
        index_env["GIT_INDEX_FILE"] = index_path

        if head_sha:
            seeded = _git(["git", "read-tree", "HEAD"], root, index_env)
        else:
            seeded = _git(["git", "read-tree", "--empty"], root, index_env)
        if seeded.returncode != 0:
            warn(_git_reason("read-tree", seeded))
            return ""

        if not _apply_porcelain(
            root,
            index_env,
            status.stdout or "",
            warn,
            extra_skip=skip_preserve,
        ):
            return ""
        if not _strip_denied(root, index_env, warn, extra_skip=skip_preserve):
            return ""

        written = _git(["git", "write-tree"], root, index_env)
        if written.returncode != 0:
            warn(_git_reason("write-tree", written))
            return ""
        tree = (written.stdout or "").strip()
        if not tree:
            warn("write-tree returned an empty sha")
            return ""
        return tree
    finally:
        if index_path is not None:
            Path(index_path).unlink(missing_ok=True)


def verify_protected_paths(
    repo_root: Path,
    reference_tree: str,
    protected_paths: Sequence[str],
) -> list[str]:
    """Sorted worktree paths that differ from ``reference_tree`` and match globs.

    Collects modified, deleted, and untracked paths with the same diff and
    porcelain rules as the pre-planner diffstat. Returns ``[]`` when nothing
    protected changed, when ``protected_paths`` is empty, or when git cannot
    compare the worktree (one warning).
    """
    if not protected_paths or not (reference_tree or "").strip():
        return []

    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("iteration protected-path check skipped: %s", reason)

    root = Path(repo_root)
    base_env = os.environ.copy()
    inside = _git(["git", "rev-parse", "--is-inside-work-tree"], root, base_env)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        warn("git worktree is not available")
        return []

    baseline = reference_tree.strip()
    listed = _git(
        ["git", "diff", "--name-only", "--no-renames", "-z", baseline],
        root,
        base_env,
    )
    if listed.returncode != 0:
        warn(_git_reason("diff", listed))
        return []

    status = _git(["git", "status", "--porcelain", "-uall", "-z"], root, base_env)
    if status.returncode != 0:
        warn(_git_reason("status", status))
        return []

    changed: set[str] = set()
    for raw in (listed.stdout or "").split("\0"):
        path = raw.replace("\\", "/")
        if not path or _denied(path):
            continue
        changed.add(path)
    for path in _porcelain_paths(status.stdout or ""):
        if _denied(path):
            continue
        changed.add(path)

    hits = [
        path
        for path in changed
        if matches_iteration_patterns(path, protected_paths)
    ]
    return sorted(hits)


def _posix_parts(path: str) -> tuple[str, ...]:
    text = path.replace("\\", "/").strip()
    pure = PurePosixPath(text)
    parts = [part for part in pure.parts if part not in ("", ".", "/")]
    if parts and parts[0] == "/":
        parts = parts[1:]
    return tuple(parts)


def _pattern_matches(path_parts: tuple[str, ...], pattern: str) -> bool:
    raw = pattern.replace("\\", "/").strip()
    if not raw:
        return False
    trailing_dir = raw.endswith("/")
    parts = _posix_parts(raw)
    if not parts:
        return False
    if trailing_dir and parts[-1] != "**":
        parts = [*parts, "**"]
    return _match_glob(path_parts, tuple(parts))


def _match_glob(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    def rec(i: int, j: int) -> bool:
        if j == len(pattern):
            return i == len(path)
        token = pattern[j]
        if token == "**":
            if rec(i, j + 1):
                return True
            return i < len(path) and rec(i + 1, j)
        if i >= len(path):
            return False
        if not fnmatch.fnmatchcase(path[i], token):
            return False
        return rec(i + 1, j + 1)

    return rec(0, 0)


def best_ref(tag: str) -> str | None:
    """``refs/cyclopsctl/best/<tag>``, or ``None`` when ``tag`` cannot be one component."""
    if not isinstance(tag, str) or not tag or "/" in tag or ".." in tag:
        return None
    return f"refs/cyclopsctl/best/{tag}"


def commit_winning_tree(
    project_root: Path,
    *,
    tag: str,
    measurement: Measurement,
    preserve_paths: Sequence[str] = (),
) -> str | None:
    """Snapshot the worktree onto the per-tag best ref.

    Stores the tree sha on ``measurement`` when the commit is created. On skip
    or git failure stores ``None``, logs one warning, and leaves ``measurement.ok``
    unchanged. Paths matching ``preserve_paths`` are stripped from the temporary
    index with ``.cyclopsctl`` and secrets. Does not move ``HEAD`` or the
    operator index.
    """
    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("iteration best ref skipped: %s", reason)

    if not measurement.ok or measurement.score is None:
        return None

    ref = best_ref(tag)
    if ref is None:
        warn(f"tag {tag!r} cannot name a best ref")
        measurement.tree = None
        return None

    root = Path(project_root)
    base_env = os.environ.copy()
    if not _ensure_worktree(root, base_env, warn):
        measurement.tree = None
        return None

    head = _git(["git", "rev-parse", "--verify", "HEAD"], root, base_env)
    head_sha = (head.stdout or "").strip() if head.returncode == 0 else ""

    status = _git(
        ["git", "status", "--porcelain", "-uall"],
        root,
        base_env,
    )
    if status.returncode != 0:
        warn(_git_reason("status", status))
        measurement.tree = None
        return None

    index_path: str | None = None
    try:
        handle = tempfile.NamedTemporaryFile(prefix="cyclopsctl-index-", delete=False)
        index_path = handle.name
        handle.close()
        index_env = base_env.copy()
        index_env["GIT_INDEX_FILE"] = index_path

        if head_sha:
            seeded = _git(["git", "read-tree", "HEAD"], root, index_env)
        else:
            seeded = _git(["git", "read-tree", "--empty"], root, index_env)
        if seeded.returncode != 0:
            warn(_git_reason("read-tree", seeded))
            measurement.tree = None
            return None

        def skip_preserve(path: str) -> bool:
            return matches_iteration_patterns(path, preserve_paths)

        if not _apply_porcelain(
            root, index_env, status.stdout or "", warn, extra_skip=skip_preserve
        ):
            measurement.tree = None
            return None
        if not _strip_denied(root, index_env, warn, extra_skip=skip_preserve):
            measurement.tree = None
            return None

        written = _git(["git", "write-tree"], root, index_env)
        if written.returncode != 0:
            warn(_git_reason("write-tree", written))
            measurement.tree = None
            return None
        tree = (written.stdout or "").strip()
        if not tree:
            warn("write-tree returned an empty sha")
            measurement.tree = None
            return None

        commit_cmd = [
            "git",
            "commit-tree",
            tree,
            "-m",
            f"iteration {tag} measurement {measurement.n}: {measurement.score}",
            "-m",
            f"Cyclopsctl-Iteration: {tag}",
        ]
        if head_sha:
            commit_cmd[3:3] = ["-p", head_sha]
        committed = _git(commit_cmd, root, _identity_env(root, base_env))
        if committed.returncode != 0:
            warn(_git_reason("commit-tree", committed))
            measurement.tree = None
            return None
        commit = (committed.stdout or "").strip()
        if not commit:
            warn("commit-tree returned an empty sha")
            measurement.tree = None
            return None

        updated = _git(["git", "update-ref", ref, commit], root, base_env)
        if updated.returncode != 0:
            warn(_git_reason("update-ref", updated))
            measurement.tree = None
            return None
    finally:
        if index_path is not None:
            Path(index_path).unlink(missing_ok=True)

    measurement.tree = tree
    return tree


def restore_winning_tree(
    project_root: Path,
    *,
    tree: str | None,
    became_best: bool,
    preserve_paths: Sequence[str] = (),
) -> bool:
    """Make the worktree match ``tree`` after a measurement that lost or tied.

    Returns ``True`` when files were checked out. Returns ``False`` without a
    warning when ``became_best`` is set or ``tree`` is null. A missing
    worktree or a git error logs one warning and returns ``False``. Does not
    move ``HEAD`` or the index. Secret paths, ``.cyclopsctl``, and
    ``preserve_paths`` stay on disk: matching untracked files are not deleted
    and matching modified files are not overwritten.
    """
    if became_best or not tree:
        return False

    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("iteration worktree restore skipped: %s", reason)

    root = Path(project_root)
    base_env = os.environ.copy()
    inside = _git(["git", "rev-parse", "--is-inside-work-tree"], root, base_env)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        warn("git worktree is not available")
        return False

    listed = _git(["git", "ls-tree", "-r", "--name-only", "-z", tree], root, base_env)
    if listed.returncode != 0:
        warn(_git_reason("ls-tree", listed))
        return False
    in_tree = {path for path in (listed.stdout or "").split("\0") if path}

    diff = _git(
        ["git", "diff", "--name-status", "--no-renames", "-z", tree],
        root,
        base_env,
    )
    if diff.returncode != 0:
        warn(_git_reason("diff", diff))
        return False

    status = _git(["git", "status", "--porcelain", "-uall", "-z"], root, base_env)
    if status.returncode != 0:
        warn(_git_reason("status", status))
        return False

    write_paths: list[str] = []
    remove_paths: list[str] = []
    seen: set[str] = set()
    for path in _diff_paths(diff.stdout or ""):
        _queue_restore(
            path, in_tree, seen, write_paths, remove_paths, preserve_paths
        )
    for path in _porcelain_paths(status.stdout or ""):
        _queue_restore(
            path, in_tree, seen, write_paths, remove_paths, preserve_paths
        )

    for path in write_paths:
        blob = _git_bytes(["git", "cat-file", "blob", f"{tree}:{path}"], root, base_env)
        if blob.returncode != 0:
            warn(_git_reason("cat-file", blob))
            return False
        target = root / Path(path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob.stdout or b"")
        except OSError as exc:
            warn(f"write {path}: {exc}")
            return False
    for path in remove_paths:
        target = root / Path(path)
        try:
            if target.is_file() or target.is_symlink():
                target.unlink()
        except OSError as exc:
            warn(f"remove {path}: {exc}")
            return False
    return True


def _is_retained_on_restore(rel_path: str, preserve_paths: Sequence[str]) -> bool:
    """True when restore must leave this path untouched on disk.

    Covers ``.cyclopsctl``, secret paths, and iteration ``preserve_paths``.
    """
    return _denied(rel_path) or matches_iteration_patterns(rel_path, preserve_paths)


def _queue_restore(
    path: str,
    in_tree: set[str],
    seen: set[str],
    write_paths: list[str],
    remove_paths: list[str],
    preserve_paths: Sequence[str] = (),
) -> None:
    if not path or path in seen or _is_retained_on_restore(path, preserve_paths):
        return
    seen.add(path)
    if path in in_tree:
        write_paths.append(path)
    else:
        remove_paths.append(path)


def _diff_paths(payload: str) -> list[str]:
    """Paths from ``git diff --name-status -z`` (status byte, path, NUL)."""
    paths: list[str] = []
    parts = payload.split("\0")
    index = 0
    while index + 1 < len(parts):
        status = parts[index]
        path = parts[index + 1]
        index += 2
        if not status or not path:
            continue
        # Rename records are disabled via --no-renames; ignore a stray score field.
        if status.startswith(("R", "C")) and index < len(parts):
            path = parts[index]
            index += 1
        paths.append(path.replace("\\", "/"))
    return paths


def _porcelain_paths(payload: str) -> list[str]:
    """Paths from ``git status --porcelain -z`` that the attempt added or edited."""
    paths: list[str] = []
    parts = payload.split("\0")
    index = 0
    while index < len(parts):
        entry = parts[index]
        index += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        path = entry[3:].replace("\\", "/")
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        if xy.startswith(("R", "C")) and index < len(parts):
            path = parts[index].replace("\\", "/")
            index += 1
        if path:
            paths.append(path)
    return paths


def _apply_porcelain(
    root: Path,
    env: dict[str, str],
    porcelain: str,
    warn,
    extra_skip: Callable[[str], bool] | None = None,
) -> bool:
    """Stage each porcelain path so the private index matches the worktree."""
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        path = _porcelain_path(line)
        if not path:
            continue
        old = _rename_source(line)
        if old is not None and not _git_ok(
            ["git", "update-index", "--force-remove", "--", old],
            root,
            env,
            warn,
            "update-index",
        ):
            return False
        if _denied(path) or (extra_skip is not None and extra_skip(path)):
            if not _git_ok(
                ["git", "update-index", "--force-remove", "--", path],
                root,
                env,
                warn,
                "update-index",
            ):
                return False
            continue
        target = root / Path(path)
        if target.is_file():
            if not _git_ok(
                ["git", "add", "--force", "--", path],
                root,
                env,
                warn,
                "add",
            ):
                return False
        elif not _git_ok(
            ["git", "update-index", "--force-remove", "--", path],
            root,
            env,
            warn,
            "update-index",
        ):
            return False
    return True


def _strip_denied(
    root: Path,
    env: dict[str, str],
    warn,
    extra_skip: Callable[[str], bool] | None = None,
) -> bool:
    listed = _git(["git", "ls-files", "-z"], root, env)
    if listed.returncode != 0:
        warn(_git_reason("ls-files", listed))
        return False
    for path in (listed.stdout or "").split("\0"):
        if not path or not (
            _denied(path) or (extra_skip is not None and extra_skip(path))
        ):
            continue
        if not _git_ok(
            ["git", "update-index", "--force-remove", "--", path],
            root,
            env,
            warn,
            "update-index",
        ):
            return False
    return True


def _ensure_worktree(root: Path, env: dict[str, str], warn) -> bool:
    """Return True when ``root`` is a worktree, initializing one if needed.

    A missing ``git`` binary is a skip. Any other failed worktree check runs
    ``git init`` so a winning snapshot can be stored without a branch commit.
    """
    inside = _git(["git", "rev-parse", "--is-inside-work-tree"], root, env)
    if inside.returncode == 0 and (inside.stdout or "").strip() == "true":
        return True
    if inside.returncode == 127:
        warn("git worktree is not available")
        return False
    init = _git(["git", "init"], root, env)
    if init.returncode != 0:
        warn(_git_reason("init", init))
        return False
    logger.warning("initialized a git repository at %s", root)
    return True


def _identity_env(root: Path, env: dict[str, str]) -> dict[str, str]:
    """Use the operator identity, or a cyclopsctl fallback for ``commit-tree``.

    The fallback is process-local. It does not write ``user.name`` into the
    repository.
    """
    email = _git(["git", "config", "--get", "user.email"], root, env)
    if email.returncode == 0 and (email.stdout or "").strip():
        return env
    cloned = env.copy()
    cloned.setdefault("GIT_AUTHOR_NAME", "cyclopsctl")
    cloned.setdefault("GIT_AUTHOR_EMAIL", "cyclopsctl@localhost")
    cloned.setdefault("GIT_COMMITTER_NAME", "cyclopsctl")
    cloned.setdefault("GIT_COMMITTER_EMAIL", "cyclopsctl@localhost")
    return cloned


def _git_ok(
    args: list[str],
    root: Path,
    env: dict[str, str],
    warn,
    label: str,
) -> bool:
    completed = _git(args, root, env)
    if completed.returncode == 0:
        return True
    # Removing a path that was never in this index is fine.
    if label == "update-index" and "needs merge" not in _git_reason(label, completed).lower():
        blob = f"{completed.stderr or ''}{completed.stdout or ''}".lower()
        if "did not match any files" in blob or "cannot remove" in blob:
            return True
    warn(_git_reason(label, completed))
    return False


def denied_iteration_path(path: str) -> bool:
    """True for paths excluded from winning commits and planner diffstats."""
    return _denied(path)


def _denied(path: str) -> bool:
    normalized = path.replace("\\", "/").strip("/")
    if not normalized or normalized.split("/", 1)[0] == ".cyclopsctl":
        return True
    return _is_secret_path(normalized)


def _rename_source(line: str) -> str | None:
    raw = line[3:].strip()
    if " -> " not in raw:
        return None
    source = raw.split(" -> ", 1)[0].strip().strip('"').replace("\\", "/")
    return source or None


def _git_bytes(
    args: list[str],
    root: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[bytes]:
    try:
        return run_bytes(
            args,
            cwd=str(root),
            env=env,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, b"", str(exc).encode("utf-8"))


def _git(
    args: list[str],
    root: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    try:
        return run_text(
            args,
            cwd=str(root),
            env=env,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))


def _git_reason(
    label: str,
    completed: subprocess.CompletedProcess[str] | subprocess.CompletedProcess[bytes],
) -> str:
    raw = completed.stderr or completed.stdout or b""
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    text = " ".join(raw.split())
    if len(text) > 180:
        text = text[:177] + "..."
    return text or f"{label} exited {completed.returncode}"
