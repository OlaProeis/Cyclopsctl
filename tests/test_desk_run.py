"""Tests for ``desk_run`` integration switch, lock, and registration."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from cyclopsctl.config import ConfigError, DeskConfig
from cyclopsctl.desk_run import (
    ENV_DESK_RUN_ID,
    ENV_NO_DESK,
    _desk_liveness_anchor,
    ensure_desk_running,
    generate_run_id,
    install_console_close_handler,
    is_desk_integration_on,
    map_run_command_result,
    registration_path,
    result_path,
    run_lock_anchor,
    run_with_result,
    start_stop_watcher,
    stop_request_path,
    take_run_lock,
    write_registration,
    write_result_once,
)
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.tasks.lock import try_lock, release_lock

_WIN_CONFIG = SimpleNamespace(desk=DeskConfig(auto_start=True))


def _baseline_windows(monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "win32")
    monkeypatch.delenv(ENV_NO_DESK, raising=False)
    monkeypatch.delenv(ENV_DESK_RUN_ID, raising=False)
    monkeypatch.setattr("cyclopsctl.desk_run.sys.stdin", MagicMock(isatty=lambda: True))
    monkeypatch.setattr("cyclopsctl.desk_run.sys.stdout", MagicMock(isatty=lambda: True))


def test_is_desk_integration_on_false_linux(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "linux")
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=False) is False


def test_is_desk_integration_on_false_dry_run(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=True) is False


def test_is_desk_integration_on_false_no_desk_env(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    monkeypatch.setenv(ENV_NO_DESK, "1")
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=False) is False


def test_is_desk_integration_on_false_auto_start_off(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    config = SimpleNamespace(desk=DeskConfig(auto_start=False))
    assert is_desk_integration_on(config, dry_run=False) is False


def test_is_desk_integration_on_false_not_a_tty(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    monkeypatch.setattr("cyclopsctl.desk_run.sys.stdin", MagicMock(isatty=lambda: False))
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=False) is False


def test_is_desk_integration_on_true_when_all_met(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=False) is True


def test_is_desk_integration_on_desk_run_id_overrides_tty_only(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    monkeypatch.setenv(ENV_DESK_RUN_ID, "abc123")
    monkeypatch.setattr("cyclopsctl.desk_run.sys.stdin", MagicMock(isatty=lambda: False))
    monkeypatch.setattr("cyclopsctl.desk_run.sys.stdout", MagicMock(isatty=lambda: False))
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=False) is True


def test_is_desk_integration_on_desk_run_id_does_not_override_platform(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "linux")
    monkeypatch.setenv(ENV_DESK_RUN_ID, "abc123")
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=False) is False


def test_is_desk_integration_on_desk_run_id_does_not_override_dry_run(monkeypatch) -> None:
    _baseline_windows(monkeypatch)
    monkeypatch.setenv(ENV_DESK_RUN_ID, "abc123")
    assert is_desk_integration_on(_WIN_CONFIG, dry_run=True) is False


def test_conftest_session_autouse_sets_cyclopsctl_no_desk(
    request: pytest.FixtureRequest,
) -> None:
    """``tests/conftest.py`` disables desk integration for the whole pytest session."""
    import os

    assert os.environ.get(ENV_NO_DESK) == "1"
    defs = request.session._fixturemanager._arg2fixturedefs.get(
        "_cyclopsctl_no_desk",
        [],
    )
    assert defs, "expected session-scoped _cyclopsctl_no_desk in tests/conftest.py"
    fixture_def = defs[0]
    assert str(fixture_def.scope) == "session"
    assert fixture_def._autouse is True


def test_open_desk_integration_skips_when_integration_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.cli import _open_desk_integration

    config = SimpleNamespace(
        project_root=tmp_path,
        dry_run=False,
        desk=DeskConfig(auto_start=True),
        tag="master",
        cycles=3,
        state_file=tmp_path / ".cyclopsctl" / "state.json",
    )
    monkeypatch.setattr(
        "cyclopsctl.desk_run.is_desk_integration_on",
        lambda *_args, **_kwargs: False,
    )
    assert _open_desk_integration(config, no_state=True) is None
    assert not (tmp_path / ".cyclopsctl" / "desk").exists()


def test_desk_done_at_start_reads_task_store(tmp_path: Path) -> None:
    from cyclopsctl.cli import _desk_done_at_start, _open_desk_integration

    tasks = [
        {"id": 1, "title": "A", "status": "done", "dependencies": []},
        {"id": 2, "title": "B", "status": "pending", "dependencies": []},
        {"id": 3, "title": "C", "status": "done", "dependencies": []},
    ]
    tasks_path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    from cyclopsctl.tasks.store import save_tag_tasks

    save_tag_tasks(tasks_path, tasks, tag="master", merge=False)

    state_file = tmp_path / ".cyclopsctl" / "state.json"
    config = SimpleNamespace(
        project_root=tmp_path,
        tag="master",
        state_file=state_file,
        cycles=2,
    )
    assert _desk_done_at_start(config, no_state=False) == 2
    assert _desk_done_at_start(config, no_state=True) == 0


def test_open_desk_integration_writes_done_at_start_from_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.cli import _open_desk_integration
    from cyclopsctl.tasks.store import save_tag_tasks

    tasks = [
        {"id": 1, "title": "A", "status": "done", "dependencies": []},
        {"id": 2, "title": "B", "status": "in_progress", "dependencies": []},
    ]
    tasks_path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(tasks_path, tasks, tag="phase-a", merge=False)

    run_id = "integration-run-001"
    config = SimpleNamespace(
        project_root=tmp_path,
        dry_run=False,
        desk=DeskConfig(auto_start=True),
        tag="phase-a",
        cycles=4,
        state_file=tmp_path / ".cyclopsctl" / "state.json",
        pinned_task_id=None,
    )
    monkeypatch.setattr("cyclopsctl.desk_run.is_desk_integration_on", lambda *_a, **_k: True)
    monkeypatch.setattr("cyclopsctl.desk_run.generate_run_id", lambda: run_id)
    monkeypatch.setattr("cyclopsctl.desk_run.ensure_desk_running", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "cyclopsctl.desk_run.start_stop_watcher",
        lambda *_a, **_k: threading.Thread(),
    )
    monkeypatch.setattr("cyclopsctl.desk_run.install_console_close_handler", lambda *_a, **_k: None)
    monkeypatch.setenv(ENV_DESK_RUN_ID, run_id)

    desk = _open_desk_integration(config, no_state=False)
    assert desk is not None
    reg_path = registration_path(desk.desk_dir, run_id)
    assert reg_path.is_file()
    payload = json.loads(reg_path.read_text(encoding="utf-8"))
    assert payload["done_at_start"] == 1
    assert payload["cycles_requested"] == 4
    assert payload["tag"] == "phase-a"
    desk.close()


def test_generate_run_id_hex32() -> None:
    run_id = generate_run_id()
    assert len(run_id) == 32
    int(run_id, 16)


def test_take_run_lock_blocks_subprocess_then_releases(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "deadbeef"
    anchor = run_lock_anchor(desk_dir, run_id)

    probe = (
        "import sys; from pathlib import Path; "
        "from cyclopsctl.tasks.lock import try_lock; "
        "sys.exit(0 if try_lock(Path(sys.argv[1])) else 1)"
    )

    with take_run_lock(desk_dir, run_id):
        blocked = subprocess.run(
            [sys.executable, "-c", probe, str(anchor)],
            capture_output=True,
            text=True,
        )
        assert blocked.returncode == 1

    ok = subprocess.run(
        [sys.executable, "-c", probe, str(anchor)],
        capture_output=True,
        text=True,
    )
    assert ok.returncode == 0
    release_lock(anchor)


def test_write_registration_fields(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = generate_run_id()
    argv = ["run", "--cycles", "5", "--project-root", "G:/DEV/app"]
    path = write_registration(
        desk_dir,
        run_id,
        argv,
        cwd="G:/DEV/app",
        project_root="G:/DEV/app",
        tag="phase-2",
        cycles_requested=5,
        done_at_start=7,
        state_file="G:/DEV/app/.cyclopsctl/state.json",
    )
    assert path == registration_path(desk_dir, run_id)
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data == {
        "run_id": run_id,
        "pid": __import__("os").getpid(),
        "argv": argv,
        "cwd": "G:/DEV/app",
        "project_root": "G:/DEV/app",
        "tag": "phase-2",
        "cycles_requested": 5,
        "done_at_start": 7,
        "state_file": "G:/DEV/app/.cyclopsctl/state.json",
        "started_at": data["started_at"],
    }
    assert data["started_at"].endswith("Z")


def test_write_registration_null_state_file(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    path = write_registration(
        desk_dir,
        "abc",
        ["run"],
        cwd="/w",
        project_root="/w",
        tag="master",
        cycles_requested=1,
        done_at_start=0,
        state_file=None,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["state_file"] is None


def test_write_result_once_first_write(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "aaa111"
    ok = write_result_once(
        desk_dir,
        run_id,
        "completed",
        0,
        2,
        5,
        "phase-2",
        14,
        "",
        "",
    )
    assert ok is True
    path = result_path(desk_dir, run_id)
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "run_id": run_id,
        "outcome": "completed",
        "exit_code": 0,
        "cycles_finished": 2,
        "cycles_requested": 5,
        "tag": "phase-2",
        "task_id": 14,
        "error_type": "",
        "reason": "",
    }


def test_write_result_once_second_write_no_op(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "bbb222"
    write_result_once(
        desk_dir,
        run_id,
        "completed",
        0,
        1,
        1,
        "t",
        None,
        "",
        "",
    )
    path = result_path(desk_dir, run_id)
    before = path.read_text(encoding="utf-8")
    ok = write_result_once(
        desk_dir,
        run_id,
        "failed",
        1,
        0,
        1,
        "t",
        None,
        "ConfigError",
        "nope",
    )
    assert ok is False
    assert path.read_text(encoding="utf-8") == before
    assert json.loads(before)["outcome"] == "completed"


def test_write_result_once_completed_then_stopped_lingering_window(tmp_path: Path) -> None:
    """After a completed run, a late stopped write must not overwrite the result."""
    desk_dir = tmp_path / "desk"
    run_id = "lingering-done"
    assert write_result_once(
        desk_dir,
        run_id,
        "completed",
        0,
        3,
        3,
        "master",
        26,
        "",
        "",
    )
    ok = write_result_once(
        desk_dir,
        run_id,
        "stopped",
        130,
        0,
        3,
        "master",
        None,
        "",
        "",
    )
    assert ok is False
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "completed"
    assert data["exit_code"] == 0
    assert data["cycles_finished"] == 3


def test_map_run_command_result_completed() -> None:
    outcome, error_type, reason = map_run_command_result(0, None)
    assert outcome == "completed"
    assert error_type == ""
    assert reason == ""


def test_map_run_command_result_needs_operator() -> None:
    exc = RuntimeError("gate G1 waiting")
    outcome, error_type, reason = map_run_command_result(3, exc)
    assert outcome == "needs_operator"
    assert reason == "gate G1 waiting"
    assert error_type == "RuntimeError"


def test_map_run_command_result_needs_operator_exit_code_5() -> None:
    exc = RuntimeError("stuck cap")
    outcome, error_type, reason = map_run_command_result(5, exc)
    assert outcome == "needs_operator"
    assert reason == "stuck cap"
    assert error_type == "RuntimeError"


def test_map_run_command_result_stopped() -> None:
    outcome, error_type, reason = map_run_command_result(
        130,
        RunInterruptedError(),
    )
    assert outcome == "stopped"
    assert error_type == ""
    assert reason == ""


def test_map_run_command_result_host_pressure() -> None:
    class Pressure(RuntimeError):
        is_host_pressure = True

    exc = Pressure("memory")
    outcome, error_type, reason = map_run_command_result(1, exc)
    assert outcome == "host_pressure"
    assert error_type == "Pressure"
    assert reason == "memory"


def test_map_run_command_result_failed_config_error() -> None:
    exc = ConfigError("bad config")
    outcome, error_type, reason = map_run_command_result(1, exc)
    assert outcome == "failed"
    assert error_type == "ConfigError"
    assert reason == "bad config"


def test_map_run_command_result_sharing_lock() -> None:
    exc = PermissionError(13, "Access is denied", None, 5)
    outcome, error_type, reason = map_run_command_result(2, exc)
    assert outcome == "sharing_lock"
    assert error_type == "PermissionError"
    assert "Access is denied" in reason


def test_map_run_command_result_generic_oserror_stays_failed() -> None:
    outcome, error_type, reason = map_run_command_result(2, OSError("replace failed"))
    assert outcome == "failed"
    assert error_type == "OSError"
    assert reason == "replace failed"


def test_run_with_result_completed(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "ccc333"

    code = run_with_result(
        desk_dir,
        run_id,
        lambda: 0,
        cycles_finished=2,
        cycles_requested=5,
        tag="master",
        task_id=7,
    )
    assert code == 0
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "completed"
    assert data["exit_code"] == 0


def test_run_with_result_stopped(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "ddd444"

    def boom() -> int:
        raise RunInterruptedError()

    code = run_with_result(desk_dir, run_id, boom)
    assert code == 130
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "stopped"


def test_run_with_result_failed(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "eee555"

    def boom() -> int:
        raise ConfigError("nope")

    with caplog.at_level(logging.ERROR, logger="cyclopsctl.desk_run"):
        code = run_with_result(desk_dir, run_id, boom)
    assert code != 0
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "failed"
    assert data["error_type"] == "ConfigError"
    assert "nope" in caplog.text
    assert any(record.exc_info for record in caplog.records)


def test_start_stop_watcher_signals_when_stop_file_exists(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "stop-1"
    path = stop_request_path(desk_dir, run_id)
    path.parent.mkdir(parents=True)
    path.write_text("stop", encoding="utf-8")
    flagged = threading.Event()
    thread = start_stop_watcher(desk_dir, run_id, interrupt_fn=flagged.set)
    assert flagged.wait(2.0) is True
    thread.join(timeout=2.0)
    assert not thread.is_alive()


def test_start_stop_watcher_quiet_without_stop_file(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    flagged = threading.Event()
    start_stop_watcher(desk_dir, "stop-quiet", interrupt_fn=flagged.set)
    assert flagged.wait(1.1) is False


def test_start_stop_watcher_ignores_stop_file_for_other_run_id(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id_a = "run-a"
    run_id_b = "run-b"
    other_stop = stop_request_path(desk_dir, run_id_a)
    other_stop.parent.mkdir(parents=True)
    other_stop.write_text("stop", encoding="utf-8")
    flagged = threading.Event()
    thread = start_stop_watcher(desk_dir, run_id_b, interrupt_fn=flagged.set)
    assert flagged.wait(1.1) is False
    thread.join(timeout=0.1)
    assert thread.is_alive()


def _capture_console_handler(monkeypatch):
    import ctypes

    captured: dict[str, object] = {}

    def grab(handler, add):
        assert add is True
        captured["handler"] = handler
        return 1

    monkeypatch.setattr(ctypes.windll.kernel32, "SetConsoleCtrlHandler", grab)
    return captured


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console control handler")
def test_console_close_writes_stopped(tmp_path: Path, monkeypatch) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "close-1"
    calls: list[tuple] = []

    def spy(*args, **kwargs):
        calls.append(args)
        return True

    monkeypatch.setattr("cyclopsctl.desk_run.write_result_once", spy)
    captured = _capture_console_handler(monkeypatch)
    install_console_close_handler(desk_dir, run_id)
    assert captured["handler"](2) == 1
    assert calls
    assert calls[0][0] == desk_dir
    assert calls[0][1] == run_id
    assert calls[0][2] == "stopped"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console control handler")
def test_console_close_leaves_completed_result(tmp_path: Path, monkeypatch) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "close-done"
    write_result_once(
        desk_dir,
        run_id,
        "completed",
        0,
        1,
        1,
        "master",
        3,
        "",
        "",
    )
    path = result_path(desk_dir, run_id)
    before = path.read_bytes()
    captured = _capture_console_handler(monkeypatch)
    install_console_close_handler(desk_dir, run_id)
    captured["handler"](2)
    assert path.read_bytes() == before


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console control handler")
def test_console_ctrl_c_does_not_write_result(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple] = []

    def spy(*args, **kwargs):
        calls.append(args)
        return True

    monkeypatch.setattr("cyclopsctl.desk_run.write_result_once", spy)
    captured = _capture_console_handler(monkeypatch)
    install_console_close_handler(tmp_path / "desk", "close-c")
    captured["handler"](0)
    assert calls == []


def test_run_with_result_no_desk_dir(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    run_id = "fff666"
    run_with_result(None, run_id, lambda: 0)
    run_with_result(desk_dir, None, lambda: 0)
    assert not (desk_dir / "results").exists()


def test_ensure_desk_running_spawns_when_lock_free(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "win32")
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    project_root = tmp_path / "proj"
    project_root.mkdir()
    calls: list[tuple] = []

    def fake_popen(*args, **kwargs):
        calls.append((args, kwargs))
        return MagicMock()

    ensure_desk_running(project_root, desk_dir, popen=fake_popen)
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[0] == [
        sys.executable,
        "-m",
        "cyclopsctl.desk",
        "--project-root",
        str(project_root),
    ]
    assert kwargs["cwd"] == str(project_root)
    assert kwargs.get("startupinfo") is not None
    flags = kwargs.get("creationflags", 0)
    assert flags & getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    assert flags & getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def test_ensure_desk_running_skips_when_desk_lock_held(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "win32")
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    anchor = _desk_liveness_anchor(desk_dir)
    held = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        assert try_lock(anchor) is True
        held.set()
        release.wait(5.0)
        release_lock(anchor)

    thread = threading.Thread(target=_holder, name="desk-lock-holder")
    thread.start()
    assert held.wait(2.0) is True
    try:
        popen = MagicMock()
        ensure_desk_running(tmp_path, desk_dir, popen=popen)
        popen.assert_not_called()
    finally:
        release.set()
        thread.join(timeout=2.0)


def test_ensure_desk_running_swallows_popen_oserror(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "win32")
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()

    def boom(*args, **kwargs):
        raise OSError("spawn failed")

    ensure_desk_running(tmp_path, desk_dir, popen=boom)


def test_ensure_desk_running_noop_off_windows(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk_run.sys.platform", "linux")
    popen = MagicMock()
    ensure_desk_running(tmp_path, tmp_path / "desk", popen=popen)
    popen.assert_not_called()


def _minimal_cli_config(tmp_path: Path):
    from cyclopsctl.config import CyclopsctlConfig

    return CyclopsctlConfig(
        project_root=tmp_path,
        cycles=3,
        first_prompt=tmp_path / "prompts" / "setup-ai-workflow.md",
        current_handover=tmp_path / "current-handover-prompt.md",
        update_handover=tmp_path / "update-handover-prompt.md",
        complexity_report=tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json",
        ai_context=tmp_path / "ai-context.md",
        dry_run=True,
        tag="phase-a",
    )


def test_run_with_result_captures_host_pressure_from_execute_loaded_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.desk_run import RunOutcomeReport
    from cyclopsctl.runner import AgentRunError, RunFailureKind

    def _boom(*_args, **_kwargs):
        err = AgentRunError(
            "bridge died twice under memory pressure",
            kind=RunFailureKind.RUN,
            exit_code=2,
        )
        err.is_host_pressure = True
        raise err

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr("cyclopsctl.cli.run_cycles", _boom)

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    run_id = "a" * 32
    code = run_with_result(
        desk_dir,
        run_id,
        _execute_loaded_run,
        args=argparse.Namespace(no_env=True),
        config=_minimal_cli_config(tmp_path),
        outcome_report=RunOutcomeReport(),
        cycles_finished=0,
        cycles_requested=3,
        tag="phase-a",
        task_id=None,
    )
    assert code == 2
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "host_pressure"
    assert data["failure_class"] == "infra_transient"
    assert data["error_type"] == "AgentRunError"
    assert "memory pressure" in data["reason"]
    assert len(data["failure_fingerprint"]) == 16


def test_run_with_result_captures_path_breach_and_task_id_from_execute_loaded_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.desk_run import RunOutcomeReport
    from cyclopsctl.task_commit import PathBreachError

    def _boom(*_args, **_kwargs):
        raise PathBreachError(3, ("src/other.py",))

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr("cyclopsctl.cli.run_cycles", _boom)

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    run_id = "b" * 32
    code = run_with_result(
        desk_dir,
        run_id,
        _execute_loaded_run,
        args=argparse.Namespace(no_env=True),
        config=_minimal_cli_config(tmp_path),
        outcome_report=RunOutcomeReport(),
        cycles_finished=0,
        cycles_requested=3,
        tag="phase-a",
        task_id=None,
    )
    assert code == 1
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "failed"
    assert data["failure_class"] == "task_execution"
    assert data["error_type"] == "PathBreachError"
    assert data["task_id"] == 3
    assert "Task 3: path breach:" in data["reason"]
    assert len(data["failure_fingerprint"]) == 16


def test_run_with_result_reuses_single_internal_error_bundle_from_execute_loaded_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.desk_run import RunOutcomeReport

    def _boom(*_args, **_kwargs):
        raise RuntimeError("orchestrator blew up")

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr("cyclopsctl.cli.run_cycles", _boom)

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    run_id = "c" * 32
    code = run_with_result(
        desk_dir,
        run_id,
        _execute_loaded_run,
        args=argparse.Namespace(no_env=True),
        config=_minimal_cli_config(tmp_path),
        outcome_report=RunOutcomeReport(),
        cycles_finished=0,
        cycles_requested=3,
        tag="phase-a",
        task_id=None,
    )
    assert code == 2
    bundles = list((tmp_path / ".cyclopsctl" / "logs").glob("internal-error-*.txt"))
    assert len(bundles) == 1
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "failed"
    assert data["failure_class"] == "orchestrator_internal"
    assert data["internal_error_bundle"] == bundles[0].name
    assert bundles[0].name in data["reason"]
    assert len(data["failure_fingerprint"]) == 16


def test_run_with_result_captures_cycles_finished_on_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.desk_run import RunOutcomeReport
    from cyclopsctl.loop import RunLoopResult

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr(
        "cyclopsctl.cli.run_cycles",
        lambda *_a, **_kw: RunLoopResult(completed_cycles=2, dry_run=True),
    )

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    run_id = "d" * 32
    code = run_with_result(
        desk_dir,
        run_id,
        _execute_loaded_run,
        args=argparse.Namespace(no_env=True),
        config=_minimal_cli_config(tmp_path),
        outcome_report=RunOutcomeReport(),
        cycles_finished=0,
        cycles_requested=3,
        tag="phase-a",
        task_id=None,
    )
    assert code == 0
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "completed"
    assert data["cycles_finished"] == 2
    assert "tasks_added" not in data


def test_run_with_result_records_expanded_cycles_and_tasks_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse
    from cyclopsctl.cli import _execute_loaded_run
    from cyclopsctl.desk_run import RunOutcomeReport
    from cyclopsctl.loop import RunLoopResult

    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr(
        "cyclopsctl.cli.run_cycles",
        lambda *_a, **_kw: RunLoopResult(
            completed_cycles=5,
            completed_tasks=5,
            added_tasks=2,
            dry_run=True,
        ),
    )

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    run_id = "e" * 32
    code = run_with_result(
        desk_dir,
        run_id,
        _execute_loaded_run,
        args=argparse.Namespace(no_env=True),
        config=_minimal_cli_config(tmp_path),
        outcome_report=RunOutcomeReport(),
        cycles_finished=0,
        cycles_requested=3,
        tag="phase-a",
        task_id=None,
    )
    assert code == 0
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "completed"
    assert data["cycles_finished"] == 5
    assert data["cycles_requested"] == 5
    assert data["tasks_added"] == 2