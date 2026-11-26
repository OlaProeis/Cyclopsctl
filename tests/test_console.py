"""Tests for console isolation: IDE terminal detection and new-window dispatch."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from cyclopsctl import cli
from cyclopsctl.console import (
    CONSOLE_MODES,
    OWN_CONSOLE_ENV,
    detached_console_popen_kwargs,
    format_detached_notice,
    format_ide_terminal_warning,
    format_new_console_notice,
    ide_terminal_name,
    merge_creationflags,
    new_console_popen_kwargs,
    own_console,
    running_in_ide_terminal,
    should_run_in_new_console,
)


# --- detection -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, None),
        ({"TERM_PROGRAM": "WindowsTerminal"}, None),
        ({"TERM_PROGRAM": "vscode"}, "VS Code"),
        ({"TERM_PROGRAM": "vscode", "CURSOR_TRACE_ID": "abc"}, "Cursor"),
        ({"CURSOR_TRACE_ID": "abc"}, "Cursor"),
        ({"VSCODE_PID": "12"}, "VS Code"),
        ({"TERM_PROGRAM": "vscode", OWN_CONSOLE_ENV: "1"}, None),
    ],
)
def test_ide_terminal_name(env: dict[str, str], expected: str | None):
    assert ide_terminal_name(env) == expected
    assert running_in_ide_terminal(env) is (expected is not None)


def test_own_console_reads_marker():
    assert own_console({}) is False
    assert own_console({OWN_CONSOLE_ENV: "0"}) is False
    assert own_console({OWN_CONSOLE_ENV: "1"}) is True


# --- mode decision -------------------------------------------------------------


def test_console_modes_are_stable():
    assert CONSOLE_MODES == ("auto", "new-window", "inherit")


def test_should_run_in_new_console_auto_only_inside_ide_on_windows():
    ide = {"TERM_PROGRAM": "vscode", "CURSOR_TRACE_ID": "x"}
    assert should_run_in_new_console("auto", env=ide, platform="win32") is True
    assert should_run_in_new_console(None, env=ide, platform="win32") is True
    assert should_run_in_new_console("auto", env={}, platform="win32") is False
    assert should_run_in_new_console("auto", env=ide, platform="linux") is False
    assert should_run_in_new_console("auto", env=ide, platform="darwin") is False


def test_should_run_in_new_console_explicit_modes():
    ide = {"TERM_PROGRAM": "vscode"}
    assert should_run_in_new_console("new-window", env={}, platform="win32") is True
    assert should_run_in_new_console("new-window", env={}, platform="linux") is False
    assert should_run_in_new_console("inherit", env=ide, platform="win32") is False
    assert should_run_in_new_console("INHERIT", env=ide, platform="win32") is False


def test_should_run_in_new_console_rejects_unknown_mode():
    with pytest.raises(ValueError, match="unknown console mode"):
        should_run_in_new_console("popup", env={}, platform="win32")


# --- Popen flags ---------------------------------------------------------------


def test_popen_kwargs_are_empty_off_windows():
    assert detached_console_popen_kwargs(platform="linux") == {}
    assert new_console_popen_kwargs(platform="darwin") == {}


def test_popen_kwargs_on_windows(monkeypatch):
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_CONSOLE", 0x10, raising=False)
    assert detached_console_popen_kwargs(platform="win32") == {"creationflags": 0x08000000}
    assert new_console_popen_kwargs(platform="win32") == {"creationflags": 0x10}


def test_merge_creationflags_ors_everything():
    assert merge_creationflags({}, {}) == {}
    assert merge_creationflags({"creationflags": 0x200}, {"creationflags": 0x08000000}) == {
        "creationflags": 0x200 | 0x08000000
    }
    assert merge_creationflags({"creationflags": 0x200}, {}) == {"creationflags": 0x200}


def test_verification_popen_kwargs_include_hidden_console(monkeypatch):
    from cyclopsctl import verification

    monkeypatch.setattr(verification.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x4000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    flags = verification._low_priority_popen_kwargs()["creationflags"]
    assert flags & 0x4000
    assert flags & 0x200
    assert flags & 0x08000000


# --- messages ------------------------------------------------------------------


def test_messages_mention_the_essentials():
    assert "Cursor" in format_ide_terminal_warning("Cursor")
    assert "freezes" in format_ide_terminal_warning("Cursor")
    notice = format_new_console_notice(123, "Cursor")
    assert "pid 123" in notice and "Cursor terminal" in notice
    assert "IDE terminal" in format_new_console_notice(1, None)
    assert "pid 5" in format_detached_notice(5)


# --- CLI wiring ----------------------------------------------------------------


class _FakeChild:
    def __init__(self, returncode: int = 0, *, interrupt: bool = False) -> None:
        self.pid = 4242
        self.returncode = returncode
        self._interrupt = interrupt

    def wait(self) -> int:
        if self._interrupt:
            raise KeyboardInterrupt
        return self.returncode


def test_run_in_new_console_spawns_module_entry_with_clean_env(tmp_path: Path, monkeypatch, capsys):
    from cyclopsctl.sdk_bridge import bridge_env_names

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NEW_CONSOLE", 0x10, raising=False)
    url_env, token_env, auth_env = bridge_env_names()
    parent_env = {
        "PATH": "x",
        "TERM_PROGRAM": "vscode",
        "CURSOR_TRACE_ID": "trace",
        url_env: "http://127.0.0.1:1",
        token_env: "t",
        auth_env: "a",
    }
    seen: dict[str, object] = {}

    def _popen(command, **kwargs):
        seen["command"] = command
        seen.update(kwargs)
        return _FakeChild(returncode=3)

    code = cli._run_in_new_console(
        ["run", "--cycles", "2"], project_root=tmp_path, env=parent_env, popen=_popen
    )

    assert code == 3
    assert seen["command"] == [sys.executable, "-m", "cyclopsctl", "run", "--cycles", "2"]
    assert seen["cwd"] == str(tmp_path)
    assert seen["creationflags"] == 0x10
    child_env = seen["env"]
    assert isinstance(child_env, dict)
    assert child_env[OWN_CONSOLE_ENV] == "1"
    # The child must start its own bridge instead of reusing the one that
    # lives (and dies) with the IDE terminal.
    for name in (url_env, token_env, auth_env):
        assert name not in child_env
    assert child_env["PATH"] == "x"
    assert "pid 4242" in capsys.readouterr().err


def test_run_in_new_console_ctrl_c_detaches_instead_of_killing(tmp_path: Path, capsys):
    code = cli._run_in_new_console(
        ["run"], project_root=tmp_path, env={}, popen=lambda *a, **k: _FakeChild(interrupt=True)
    )
    assert code == 0
    assert "Detached" in capsys.readouterr().err


def test_run_in_new_console_reports_spawn_failure(tmp_path: Path, capsys):
    def _popen(*_args, **_kwargs):
        raise OSError("no console")

    code = cli._run_in_new_console(["run"], project_root=tmp_path, env={}, popen=_popen)
    assert code == cli.STARTUP_EXIT_CODE
    assert "could not open a new console window" in capsys.readouterr().err


def test_pause_before_exit_only_inside_own_console(monkeypatch):
    prompts: list[str] = []
    monkeypatch.setattr("builtins.input", lambda text: prompts.append(text))
    cli._pause_before_exit(0)
    assert prompts == []

    monkeypatch.setenv(OWN_CONSOLE_ENV, "1")
    cli._pause_before_exit(7)
    assert len(prompts) == 1 and "exit code 7" in prompts[0]


def test_pause_before_exit_tolerates_closed_stdin(monkeypatch):
    def _no_stdin(_text: str) -> str:
        raise EOFError

    monkeypatch.setenv(OWN_CONSOLE_ENV, "1")
    monkeypatch.setattr("builtins.input", _no_stdin)
    cli._pause_before_exit(0)  # must not raise


def test_launch_parser_accepts_console_mode():
    parser = cli._build_parser()
    args = parser.parse_args(["launch", "--console", "new-window"])
    assert args.console == "new-window"
    assert parser.parse_args(["launch"]).console == "auto"
    with pytest.raises(SystemExit):
        parser.parse_args(["launch", "--console", "popup"])


def test_module_entry_point_runs_cli(tmp_path: Path):
    """``python -m cyclopsctl`` is what the new console window executes."""
    result = subprocess.run(
        [sys.executable, "-m", "cyclopsctl", "--version"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "cyclopsctl" in (result.stdout + result.stderr).lower()
