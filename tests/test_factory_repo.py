"""Tests for factory git repository detection."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cyclopsctl.factory.git_repo import RepoError, detect_repo


def _fake_runner(responses: dict[tuple[str, ...], subprocess.CompletedProcess[str]]):
    def runner(project_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        key = tuple(args)
        if key not in responses:
            raise AssertionError(f"unexpected git args: {args}")
        return responses[key]

    return runner


def test_detect_repo_accepts_common_github_origin_shapes() -> None:
    origin = "https://github.com/acme/widget.git"
    cases = (
        "https://github.com/acme/widget",
        "ssh://git@github.com/acme/widget",
        "git@github.com:acme/widget",
    )
    for url in cases:
        runner = _fake_runner(
            {
                ("rev-parse", "--is-inside-work-tree"): subprocess.CompletedProcess(
                    args=[], returncode=0, stdout="true\n", stderr=""
                ),
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=f"{url}\n", stderr=""
                ),
            }
        )
        assert detect_repo(Path("/repo"), git_runner=runner) == ("acme", "widget")

    runner = _fake_runner(
        {
            ("rev-parse", "--is-inside-work-tree"): subprocess.CompletedProcess(
                args=[], returncode=0, stdout="true\n", stderr=""
            ),
            ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                args=[], returncode=0, stdout=f"{origin}\n", stderr=""
            ),
        }
    )
    assert detect_repo(Path("/repo"), git_runner=runner) == ("acme", "widget")


def test_detect_repo_rejects_non_github_origin() -> None:
    url = "https://gitlab.com/acme/widget"
    runner = _fake_runner(
        {
            ("rev-parse", "--is-inside-work-tree"): subprocess.CompletedProcess(
                args=[], returncode=0, stdout="true\n", stderr=""
            ),
            ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                args=[], returncode=0, stdout=f"{url}\n", stderr=""
            ),
        }
    )
    with pytest.raises(RepoError, match=url):
        detect_repo(Path("/repo"), git_runner=runner)


def test_detect_repo_requires_origin_url() -> None:
    runner = _fake_runner(
        {
            ("rev-parse", "--is-inside-work-tree"): subprocess.CompletedProcess(
                args=[], returncode=0, stdout="true\n", stderr=""
            ),
            ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            ),
        }
    )
    with pytest.raises(RepoError, match="no origin remote"):
        detect_repo(Path("/repo"), git_runner=runner)


def test_detect_repo_requires_git_work_tree() -> None:
    runner = _fake_runner(
        {
            ("rev-parse", "--is-inside-work-tree"): subprocess.CompletedProcess(
                args=[], returncode=128, stdout="", stderr="fatal: not a git repository\n"
            ),
        }
    )
    with pytest.raises(RepoError, match="not a git repository"):
        detect_repo(Path("/repo"), git_runner=runner)