"""Subprocess coverage for ``python -m cyclopsctl`` and argv normalization."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]

from cyclopsctl.cli import _normalize_argv, main


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO_ROOT / "src")
    return env


def test_module_bare_argv_devnull_stdio_windows_requires_terminal() -> None:
    # On Windows, both DEVNULL streams still report as TTYs; PIPE on stdout
    # matches a non-interactive module invocation (see tests/test_cli.py).
    stdout = subprocess.PIPE if sys.platform == "win32" else subprocess.DEVNULL
    result = subprocess.run(
        [sys.executable, "-m", "cyclopsctl"],
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.PIPE,
        text=True,
        cwd=_REPO_ROOT,
        env=_subprocess_env(),
        timeout=30,
    )
    combined = (result.stderr or "") + (result.stdout or "")
    if sys.platform == "win32":
        assert result.returncode == 2
        assert "requires a terminal" in combined
    else:
        assert result.returncode != 2


def test_module_memory_help_lists_memory_subcommand() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "cyclopsctl", "memory", "--help"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=_REPO_ROOT,
        env=_subprocess_env(),
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "memory" in result.stdout


def test_module_cycles_flag_not_unknown_command() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "cyclopsctl", "--cycles", "3"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        cwd=_REPO_ROOT,
        env=_subprocess_env(),
        timeout=30,
    )
    assert "unknown command" not in (result.stderr or "").lower()


def test_normalize_argv_empty_defaults_to_launch() -> None:
    assert _normalize_argv([]) == ["launch"]


def test_main_empty_argv_routes_to_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cyclopsctl.cli._dispatch_bare_argv_desk", lambda _argv: None)
    monkeypatch.setattr("cyclopsctl.cli._launch_command", lambda *_a, **_k: 0)
    monkeypatch.setattr("cyclopsctl.cli._pause_before_exit", lambda _code: None)

    def _parse_launch(argv, parser):
        assert argv == ["launch"]
        return MagicMock(command="launch"), None

    monkeypatch.setattr("cyclopsctl.cli._parse_args", _parse_launch)
    assert main([]) == 0