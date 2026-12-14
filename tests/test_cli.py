"""Targeted coverage for desk integration inside ``cli._run_command``."""

from __future__ import annotations

import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]

from cyclopsctl.cli import (
    _build_parser,
    _dispatch_bare_argv_desk,
    _log_and_exit,
    _log_and_exit_agent_run,
    _run_command,
    main,
)
from cyclopsctl.loop import RunLoopResult
from cyclopsctl.runner import AgentRunError, RunFailureKind


def _run_args(root: Path):
    report = root / ".cyclopsctl" / "reports"
    report.mkdir(parents=True)
    (report / "complexity-report.json").write_text("{}", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# update\n", encoding="utf-8")
    parser = _build_parser()
    args = parser.parse_args(
        [
            "run",
            "--project-root",
            str(root),
            "--no-env",
            "--no-state",
            "--cycles",
            "1",
            "--plain",
            "--dry-run",
            "--current-handover",
            "current-handover-prompt.md",
            "--update-handover",
            "update-handover-prompt.md",
        ]
    )
    return args, parser


def _patch_loaded_body(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr(
        "cyclopsctl.cli.run_cycles",
        lambda *args, **kwargs: RunLoopResult(completed_cycles=0, empty_queue=True),
    )


def test_log_and_exit_prints_recovery_diagnosis_halt(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cyclopsctl.cli.log_error", lambda *_a, **_k: None)
    exc = RuntimeError("boom")
    setattr(exc, "recovery_diagnosis", "halt reason")
    setattr(exc, "recovery_action", "halt")
    _log_and_exit(exc, message="failed")
    err = capsys.readouterr().err
    assert "  recovery diagnosis (halt): halt reason" in err
    assert "cyclopsctl: error: boom" in err


def test_log_and_exit_prints_recovery_diagnosis_capped(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cyclopsctl.cli.log_error", lambda *_a, **_k: None)
    exc = RuntimeError("boom")
    setattr(exc, "recovery_diagnosis", "attempt budget exhausted")
    setattr(exc, "recovery_action", "capped")
    _log_and_exit(exc, message="failed")
    err = capsys.readouterr().err
    assert "  recovery diagnosis (capped): attempt budget exhausted" in err


def test_log_and_exit_omits_recovery_diagnosis_when_absent(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cyclopsctl.cli.log_error", lambda *_a, **_k: None)
    _log_and_exit(RuntimeError("boom"), message="failed")
    assert "recovery diagnosis" not in capsys.readouterr().err


def test_log_and_exit_agent_run_prints_recovery_diagnosis_halt(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cyclopsctl.cli.log_error", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "cyclopsctl.failure_report.format_failure_report",
        lambda *_a, **_k: "",
    )
    exc = AgentRunError("run failed", kind=RunFailureKind.RUN, exit_code=2)
    setattr(exc, "recovery_diagnosis", "manual halt from recovery agent")
    setattr(exc, "recovery_action", "halt")
    _log_and_exit_agent_run(exc, project_root=tmp_path)
    err = capsys.readouterr().err
    assert "  recovery diagnosis (halt): manual halt from recovery agent" in err


def test_log_and_exit_agent_run_prints_recovery_diagnosis_capped(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cyclopsctl.cli.log_error", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "cyclopsctl.failure_report.format_failure_report",
        lambda *_a, **_k: "",
    )
    exc = AgentRunError("run failed", kind=RunFailureKind.RUN, exit_code=2)
    setattr(exc, "recovery_diagnosis", "recovery capped diagnosis")
    setattr(exc, "recovery_action", "capped")
    _log_and_exit_agent_run(exc, project_root=tmp_path)
    err = capsys.readouterr().err
    assert "  recovery diagnosis (capped): recovery capped diagnosis" in err


def test_log_and_exit_agent_run_omits_recovery_diagnosis_when_absent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("cyclopsctl.cli.log_error", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "cyclopsctl.failure_report.format_failure_report",
        lambda *_a, **_k: "",
    )
    _log_and_exit_agent_run(
        AgentRunError("run failed", kind=RunFailureKind.RUN, exit_code=2),
        project_root=tmp_path,
    )
    assert "recovery diagnosis" not in capsys.readouterr().err


def test_run_command_desk_integration_call_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cyclopsctl.desk_run import ENV_DESK_RUN_ID

    monkeypatch.delenv(ENV_DESK_RUN_ID, raising=False)
    order: list[str] = []
    monkeypatch.setattr(sys, "platform", "win32")

    def _mark(name: str):
        def _inner(*_args, **_kwargs):
            order.append(name)
            return None

        return _inner

    @contextmanager
    def _lock(*_args, **_kwargs):
        order.append("take_run_lock")
        yield

    def _run_with_result(*_args, **_kwargs):
        order.append("run_with_result")
        return 0

    monkeypatch.setattr(
        "cyclopsctl.desk_run.is_desk_integration_on",
        lambda *_args, **_kwargs: order.append("is_desk_integration_on") or True,
    )
    monkeypatch.setattr(
        "cyclopsctl.desk_run.generate_run_id",
        lambda: order.append("generate_run_id") or "abc123",
    )
    monkeypatch.setattr("cyclopsctl.desk_run.take_run_lock", _lock)
    monkeypatch.setattr("cyclopsctl.desk_run.write_registration", _mark("write_registration"))
    monkeypatch.setattr("cyclopsctl.desk_run.ensure_desk_running", _mark("ensure_desk_running"))
    monkeypatch.setattr("cyclopsctl.desk_run.start_stop_watcher", _mark("start_stop_watcher"))
    monkeypatch.setattr(
        "cyclopsctl.desk_run.install_console_close_handler",
        _mark("install_console_close_handler"),
    )
    monkeypatch.setattr("cyclopsctl.desk_run.run_with_result", _run_with_result)
    monkeypatch.setattr(
        "cyclopsctl.interrupt.set_desk_run_result_context",
        _mark("set_desk_run_result_context"),
    )

    args, parser = _run_args(tmp_path)
    assert _run_command(args, parser) == 0
    assert order == [
        "is_desk_integration_on",
        "generate_run_id",
        "take_run_lock",
        "write_registration",
        "ensure_desk_running",
        "start_stop_watcher",
        "install_console_close_handler",
        "set_desk_run_result_context",
        "run_with_result",
    ]
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    assert (desk_dir / "runs").is_dir()
    assert (desk_dir / "results").is_dir()
    assert (desk_dir / "stop").is_dir()


def test_run_command_skips_desk_when_integration_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    def _forbid(name: str):
        def _inner(*_args, **_kwargs):
            called.append(name)
            raise AssertionError(name)

        return _inner

    monkeypatch.setattr(
        "cyclopsctl.desk_run.is_desk_integration_on",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr("cyclopsctl.desk_run.take_run_lock", _forbid("take_run_lock"))
    monkeypatch.setattr("cyclopsctl.desk_run.write_registration", _forbid("write_registration"))
    monkeypatch.setattr("cyclopsctl.desk_run.ensure_desk_running", _forbid("ensure_desk_running"))
    monkeypatch.setattr("cyclopsctl.desk_run.run_with_result", _forbid("run_with_result"))
    _patch_loaded_body(monkeypatch)

    args, parser = _run_args(tmp_path)
    assert _run_command(args, parser) == 0
    assert called == []
    assert not (tmp_path / ".cyclopsctl" / "desk").exists()


def test_run_command_continues_when_desk_lock_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[str] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        "cyclopsctl.desk_run.is_desk_integration_on",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr("cyclopsctl.desk_run.generate_run_id", lambda: "abc123")

    def _boom(*_args, **_kwargs):
        raise OSError("lock busy")

    monkeypatch.setattr("cyclopsctl.desk_run.take_run_lock", _boom)
    monkeypatch.setattr(
        "cyclopsctl.desk_run.ensure_desk_running",
        lambda *_args, **_kwargs: spawned.append("ensure"),
    )
    monkeypatch.setattr(
        "cyclopsctl.desk_run.write_registration",
        lambda *_args, **_kwargs: spawned.append("write"),
    )
    _patch_loaded_body(monkeypatch)

    args, parser = _run_args(tmp_path)
    assert _run_command(args, parser) == 0
    assert spawned == []


def _write_launch_ready_project(root: Path) -> None:
    from cyclopsctl.tasks.store import save_tag_tasks, set_current_tag

    (root / "cyclopsctl.toml").write_text("cycles = 1\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# update\n", encoding="utf-8")
    (root / "ai-context.md").write_text("# AI context\n", encoding="utf-8")
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        '{"complexityAnalysis": [{"taskId": 1, "complexityScore": 4}]}',
        encoding="utf-8",
    )
    tasks_path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(
        tasks_path,
        [
            {
                "id": 1,
                "title": "Desk entry test",
                "status": "pending",
                "priority": "high",
                "dependencies": [],
                "subtasks": [],
            }
        ],
        tag="master",
        merge=False,
    )
    set_current_tag(tasks_path.parent / "state.json", "master")


def test_bare_cyclopsctl_subprocess_no_tty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_launch_ready_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO_ROOT / "src")
    env["CYCLOPSCTL_NO_DESK"] = "1"
    # PIPE (not DEVNULL): on Windows both handles still report TTY with DEVNULL.
    result = subprocess.run(
        [sys.executable, "-m", "cyclopsctl"],
        input="",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env=env,
        timeout=30,
    )
    if sys.platform == "win32":
        assert result.returncode == 2
        assert "requires a terminal" in (result.stderr or "")
    else:
        assert result.returncode != 2


def test_dispatch_bare_argv_ignores_non_empty() -> None:
    assert _dispatch_bare_argv_desk(["launch"]) is None


def test_dispatch_bare_argv_non_windows_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert _dispatch_bare_argv_desk([]) is None


def test_dispatch_bare_argv_requires_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    assert _dispatch_bare_argv_desk([]) == 2
    assert "requires a terminal" in capsys.readouterr().err


def _patch_bare_desk_start(monkeypatch: pytest.MonkeyPatch, ran: list[Path]) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.try_lock", lambda *_a, **_k: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.release_lock", lambda *_a, **_k: None)
    monkeypatch.setattr("cyclopsctl.cli.ide_terminal_name", lambda: None)

    def _run_desk(root: Path, **_kwargs: object) -> int:
        ran.append(root)
        return 0

    monkeypatch.setattr("cyclopsctl.desk.run_desk", _run_desk)


def test_dispatch_bare_argv_uninitialized_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    prompts: list[str] = []

    def _input(prompt: str = "") -> str:
        prompts.append(prompt)
        return ""

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", _input)
    monkeypatch.setattr(
        "cyclopsctl.desk.run_desk",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("desk")),
    )
    assert _dispatch_bare_argv_desk([]) == 1
    err = capsys.readouterr().err
    assert "Desk not started." in err
    assert prompts and "initialize this folder" in prompts[0]
    assert not (tmp_path / "cyclopsctl.toml").exists()


def test_dispatch_bare_argv_new_folder_yes_initializes_and_starts_desk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "prd.md").write_text("# Demo\n", encoding="utf-8")
    queue = tmp_path / ".cyclopsctl" / "desk" / "queue.json"
    queue.parent.mkdir(parents=True)
    original = '{"rows":[{"id":"row-1"}]}\n'
    queue.write_text(original, encoding="utf-8")
    prompts: list[str] = []

    def _input(prompt: str = "") -> str:
        prompts.append(prompt)
        return "y"

    ran: list[Path] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", _input)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    _patch_bare_desk_start(monkeypatch, ran)

    assert _dispatch_bare_argv_desk([]) == 0
    assert len(prompts) == 1
    assert ran == [tmp_path.resolve()]
    assert (tmp_path / "cyclopsctl.toml").is_file()
    assert not (tmp_path / ".cyclopsctl" / "tasks").exists()
    assert queue.read_text(encoding="utf-8") == original
    assert "Initialized:" in capsys.readouterr().err


def test_dispatch_bare_argv_empty_queue_starts_desk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cyclopsctl.toml").write_text("cycles = 1\n", encoding="utf-8")

    def _input(prompt: str = "") -> str:
        raise AssertionError(prompt)

    ran: list[Path] = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.input", _input)
    _patch_bare_desk_start(monkeypatch, ran)

    assert _dispatch_bare_argv_desk([]) == 0
    assert ran == [tmp_path.resolve()]


def test_dispatch_bare_argv_desk_already_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_launch_ready_project(tmp_path)
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    (desk_dir / "desk.json").write_text('{"pid": 4242}', encoding="utf-8")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.try_lock", lambda *_a, **_k: False)
    assert _dispatch_bare_argv_desk([]) == 0
    assert "desk running (pid 4242)" in capsys.readouterr().out


def test_dispatch_bare_argv_ide_terminal_spawns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_launch_ready_project(tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.try_lock", lambda *_a, **_k: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.release_lock", lambda *_a, **_k: None)
    monkeypatch.setattr("cyclopsctl.cli.ide_terminal_name", lambda: "Cursor")

    def _ensure(project_root, desk_dir, popen=None):
        calls.append("ensure")
        if popen is not None:
            popen(
                [sys.executable, "-m", "cyclopsctl.desk", "--project-root", str(project_root)],
                cwd=str(project_root),
            )

    monkeypatch.setattr("cyclopsctl.desk_run.ensure_desk_running", _ensure)
    monkeypatch.setattr(
        "cyclopsctl.cli.subprocess.Popen",
        lambda *_a, **_k: MagicMock(pid=9999),
    )

    assert _dispatch_bare_argv_desk([]) == 0
    assert calls == ["ensure"]
    assert "desk spawned (pid 9999)" in capsys.readouterr().out


def test_dispatch_bare_argv_standalone_runs_in_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_launch_ready_project(tmp_path)
    ran: list[Path] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.try_lock", lambda *_a, **_k: True)
    monkeypatch.setattr("cyclopsctl.tasks.lock.release_lock", lambda *_a, **_k: None)
    monkeypatch.setattr("cyclopsctl.cli.ide_terminal_name", lambda: None)

    def _run_desk(root: Path, **_kwargs):
        ran.append(root)
        return 0

    monkeypatch.setattr("cyclopsctl.desk.run_desk", _run_desk)
    assert _dispatch_bare_argv_desk([]) == 0
    assert ran == [tmp_path.resolve()]


def test_main_bare_argv_skips_launch_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_launch_ready_project(tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.setattr("cyclopsctl.cli._dispatch_bare_argv_desk", lambda _argv: 0)
    monkeypatch.setattr("cyclopsctl.cli._main", lambda _argv: (_ for _ in ()).throw(AssertionError("launch")))
    monkeypatch.setattr("cyclopsctl.cli._pause_before_exit", lambda _code: None)
    assert main([]) == 0


def _minimal_run_config_dict(project_root: Path, **extra: object) -> dict[str, object]:
    (project_root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (project_root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (project_root / "ai-context.md").write_text("# Context\n", encoding="utf-8")
    global_report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
    if not global_report.is_file():
        global_report.parent.mkdir(parents=True, exist_ok=True)
        global_report.write_text('{"complexityAnalysis": []}\n', encoding="utf-8")
    base: dict[str, object] = {
        "project_root": project_root,
        "cycles": 1,
        "current_handover": project_root / "current-handover-prompt.md",
        "update_handover": project_root / "update-handover-prompt.md",
        "ai_context": project_root / "ai-context.md",
    }
    base.update(extra)
    return base


def test_validate_complexity_at_startup_refuses_unscored_tasks(tmp_path: Path) -> None:
    from cyclopsctl.cli import _validate_complexity_at_startup
    from cyclopsctl.config import ConfigError, build_run_config
    from cyclopsctl.tasks.store import TaskStore

    store = TaskStore(tmp_path)
    store.save_tag_tasks(
        [{"id": 1, "title": "Unscored", "status": "pending", "dependencies": []}],
        tag="master",
        merge=False,
    )
    store.set_current_tag("master")
    config = build_run_config(_minimal_run_config_dict(tmp_path))

    with pytest.raises(ConfigError, match="has 1 unscored task"):
        _validate_complexity_at_startup(config)


def test_validate_complexity_at_startup_hydrates_from_task_model_tier(tmp_path: Path) -> None:
    from cyclopsctl.cli import _validate_complexity_at_startup
    from cyclopsctl.config import build_run_config
    from cyclopsctl.tasks.store import TaskStore, tag_complexity_report_path

    store = TaskStore(tmp_path)
    store.save_tag_tasks(
        [
            {
                "id": 1,
                "title": "Tiered task",
                "status": "pending",
                "dependencies": [],
                "modelTier": "high",
                "tierReason": "Tricky concurrency",
            }
        ],
        tag="master",
        merge=False,
    )
    store.set_current_tag("master")
    config = build_run_config(_minimal_run_config_dict(tmp_path))

    updated = _validate_complexity_at_startup(config)
    per_tag = tag_complexity_report_path(tmp_path, "master")
    assert per_tag.is_file()
    assert updated.complexity_report == per_tag


def test_validate_complexity_at_startup_refuses_corrupt_report(tmp_path: Path) -> None:
    from cyclopsctl.cli import _validate_complexity_at_startup
    from cyclopsctl.config import ConfigError, build_run_config
    from cyclopsctl.tasks.store import TaskStore

    store = TaskStore(tmp_path)
    store.save_tag_tasks(
        [{"id": 1, "title": "Scored", "status": "pending", "dependencies": [], "modelTier": "low"}],
        tag="master",
        merge=False,
    )
    store.set_current_tag("master")
    report = store.tag_complexity_report_path("master")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("{not valid json", encoding="utf-8")

    config = build_run_config(_minimal_run_config_dict(tmp_path, complexity_report=report))
    with pytest.raises(ConfigError, match="invalid JSON"):
        _validate_complexity_at_startup(config)
