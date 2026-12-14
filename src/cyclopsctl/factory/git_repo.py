"""Detect GitHub owner/repo from a checkout's origin remote."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from cyclopsctl.subprocess_util import run_text

GitRunner = Callable[[Path, list[str]], subprocess.CompletedProcess[str]]


class RepoError(Exception):
    """Raised when the project root is not a GitHub git checkout with origin."""


def _default_git_runner(project_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    return run_text(
        ["git", "-C", str(project_root), *args],
        env=env,
    )


def _strip_repo_suffix(repo: str) -> str:
    repo = repo.rstrip("/")
    if repo.endswith(".git"):
        repo = repo[:-4]
    return repo


def _segments_from_path(path: str) -> list[str]:
    trimmed = path.strip("/")
    if not trimmed:
        return []
    return [part for part in trimmed.split("/") if part]


def _owner_repo_from_segments(origin: str, segments: list[str]) -> tuple[str, str]:
    if len(segments) != 2:
        raise RepoError(f"invalid GitHub origin path in {origin!r}")
    owner, repo = segments[0], _strip_repo_suffix(segments[1])
    return owner, repo


def _parse_github_origin(origin: str) -> tuple[str, str]:
    url = origin.strip()
    if not url:
        raise RepoError("no origin remote")

    scp_match = re.match(r"^git@github\.com:(?P<path>.+)$", url)
    if scp_match is not None:
        return _owner_repo_from_segments(url, _segments_from_path(scp_match.group("path")))

    ssh_match = re.match(r"^ssh://git@github\.com/(?P<path>.+)$", url)
    if ssh_match is not None:
        return _owner_repo_from_segments(url, _segments_from_path(ssh_match.group("path")))

    https_match = re.match(r"^https://(?P<host>[^/]+)/(?P<path>.+)$", url)
    if https_match is not None:
        host = https_match.group("host")
        if host != "github.com":
            raise RepoError(f"origin is not a github.com remote: {origin}")
        return _owner_repo_from_segments(url, _segments_from_path(https_match.group("path")))

    # Non-matching scheme with explicit github mention is still invalid path shape.
    if "github.com" in url:
        raise RepoError(f"unrecognized github.com origin URL: {origin}")

    raise RepoError(f"origin is not a github.com remote: {origin}")


def detect_repo(project_root: Path, *, git_runner: GitRunner | None = None) -> tuple[str, str]:
    """Return ``(owner, repo)`` for the checkout's ``origin`` on GitHub."""
    runner = git_runner or _default_git_runner
    try:
        rev_parse = runner(project_root, ["rev-parse", "--is-inside-work-tree"])
    except FileNotFoundError as exc:
        raise RepoError("git was not found on PATH") from exc

    if rev_parse.returncode != 0:
        raise RepoError(f"not a git repository: {project_root}")

    remote = runner(project_root, ["remote", "get-url", "origin"])
    if remote.returncode != 0 or not (remote.stdout or "").strip():
        raise RepoError("no origin remote")

    return _parse_github_origin(remote.stdout)