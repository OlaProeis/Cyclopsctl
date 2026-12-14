"""Factory CLI: dispatch, status, listen flags, and import boundaries."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from cyclopsctl.cli import _KNOWN_COMMANDS, _normalize_argv
from cyclopsctl.state import release_lock, try_lock

_REPO_ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_ON_FACTORY_IMPORT = ("cursor_sdk",)


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO_ROOT / "src")
    return env


def _import_boundary_cmd(module: str) -> str:
    forbidden = ", ".join(repr(m) for m in FORBIDDEN_ON_FACTORY_IMPORT)
    return (
        f"import {module}; import sys; "
        f"bad = [m for m in [{forbidden}] if m in sys.modules]; "
        "assert not bad, f'Forbidden imports: {bad}'"
    )


_CLI_HELP_WITH_BLOCKED_FACTORY = r"""
import builtins
import sys

_real_import = builtins.__import__

def _blocked_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "cyclopsctl.factory" or name.startswith("cyclopsctl.factory."):
        raise ImportError("blocked for test")
    return _real_import(name, globals, locals, fromlist, level)

builtins.__import__ = _blocked_import
import cyclopsctl.cli
raise SystemExit(cyclopsctl.cli.main(["--help"]))
"""


def test_bare_factory_exits_zero_without_factory_dir(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "cyclopsctl", "factory"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=tmp_path,
        env=_subprocess_env(),
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "listen" in result.stdout or "listen" in result.stderr
    assert not (tmp_path / ".cyclopsctl" / "factory").exists()


def test_factory_module_import_boundary() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _import_boundary_cmd("cyclopsctl.factory")],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
        env=_subprocess_env(),
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_cli_help_import_boundary_with_blocked_factory() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _CLI_HELP_WITH_BLOCKED_FACTORY.strip()],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=_REPO_ROOT,
        env=_subprocess_env(),
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_factory_not_rewritten_to_launch() -> None:
    assert "factory" in _KNOWN_COMMANDS
    assert _normalize_argv(["factory", "status"]) == ["factory", "status"]


def test_factory_status_without_registry_exits_one(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclopsctl",
            "factory",
            "status",
            "--project-root",
            str(tmp_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=_subprocess_env(),
        timeout=30,
    )
    assert result.returncode == 1
    assert "no registry" in (result.stdout + result.stderr)


def test_factory_status_json_includes_bootstrapped(tmp_path: Path) -> None:
    registry_dir = tmp_path / ".cyclopsctl" / "factory"
    registry_dir.mkdir(parents=True)
    (registry_dir / "registry.json").write_text(
        json.dumps(
            {
                "version": 1,
                "repo": "acme/widget",
                "login": "octocat",
                "bootstrapped": True,
                "items": {},
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclopsctl",
            "factory",
            "status",
            "--format",
            "json",
            "--project-root",
            str(tmp_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=_subprocess_env(),
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "bootstrapped" in result.stdout


def test_listen_once_while_listener_lock_held_exits_one(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def holder() -> None:
        assert try_lock("listener", tmp_path, timeout_ms=0, retry_ms=0)
        started.set()
        release.wait()
        release_lock("listener", tmp_path)

    thread = threading.Thread(target=holder)
    thread.start()
    assert started.wait(timeout=5)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclopsctl",
            "factory",
            "listen",
            "--once",
            "--project-root",
            str(tmp_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=_subprocess_env(),
        timeout=30,
    )
    release.set()
    thread.join(timeout=5)

    assert result.returncode == 1
    assert "factory listener already running" in (result.stdout + result.stderr)


@pytest.mark.parametrize(
    ("interval", "expect_ok"),
    [
        (0, False),
        (59, False),
        (60, True),
    ],
)
def test_factory_listen_interval_validation(
    tmp_path: Path, interval: int, expect_ok: bool
) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclopsctl",
            "factory",
            "listen",
            "--once",
            "--interval",
            str(interval),
            "--project-root",
            str(tmp_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=_subprocess_env(),
        timeout=30,
    )
    if expect_ok:
        stderr_lower = result.stderr.lower()
        assert "interval must be" not in stderr_lower
    else:
        assert result.returncode == 1
        assert "interval" in result.stderr.lower()