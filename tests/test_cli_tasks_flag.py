"""CLI ``--tasks`` / ``--cycles`` budget, ``--no-recovery``, and completion banner."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from contextlib import nullcontext

from cyclopsctl.cli import (
    _apply_no_recovery,
    _build_parser,
    _launch_command,
    _resolve_cli_task_budget,
    _run_command,
    format_post_run_completion_message,
)
from cyclopsctl.config import CyclopsctlConfig, RecoveryConfig
from cyclopsctl.launcher import LaunchAction, LaunchDispatch
from cyclopsctl.loop import RunLoopResult


def _minimal_run_config(root: Path) -> CyclopsctlConfig:
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("{}", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# update\n", encoding="utf-8")
    return CyclopsctlConfig(
        project_root=root,
        cycles=1,
        first_prompt=root / "prompts" / "setup-ai-workflow.md",
        current_handover=root / "current-handover-prompt.md",
        update_handover=root / "update-handover-prompt.md",
        complexity_report=report,
        ai_context=root / "ai-context.md",
    )


def _run_argv(root: Path, *extra: str):
    parser = _build_parser()
    args = parser.parse_args(
        [
            "run",
            "--project-root",
            str(root),
            "--no-env",
            "--no-state",
            "--plain",
            "--dry-run",
            "--current-handover",
            "current-handover-prompt.md",
            "--update-handover",
            "update-handover-prompt.md",
            *extra,
        ]
    )
    return args, parser


@pytest.mark.parametrize(
    ("flag", "value"),
    [("--tasks", "5"), ("--cycles", "5")],
)
def test_resolve_cli_task_budget_single_flag(flag: str, value: str) -> None:
    parser = _build_parser()
    args = parser.parse_args(["run", flag, value])
    budget, code = _resolve_cli_task_budget(args)
    assert code is None
    assert budget == 5


def test_resolve_cli_task_budget_matching_tasks_and_cycles() -> None:
    parser = _build_parser()
    args = parser.parse_args(["run", "--tasks", "5", "--cycles", "5"])
    budget, code = _resolve_cli_task_budget(args)
    assert code is None
    assert budget == 5


def test_resolve_cli_task_budget_conflict_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    parser = _build_parser()
    args = parser.parse_args(["run", "--tasks", "5", "--cycles", "3"])
    budget, code = _resolve_cli_task_budget(args)
    assert budget is None
    assert code == 2
    err = capsys.readouterr().err
    assert "--tasks" in err and "--cycles" in err


@pytest.mark.parametrize(
    ("flag", "value"),
    [("--tasks", "5"), ("--cycles", "5")],
)
def test_run_command_loads_same_cycle_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    value: str,
) -> None:
    captured: list[int | None] = []

    def _load_run_config(**kwargs: object) -> CyclopsctlConfig:
        captured.append(kwargs.get("cycles"))  # type: ignore[arg-type]
        return _minimal_run_config(tmp_path)

    monkeypatch.setattr("cyclopsctl.cli.load_run_config", _load_run_config)
    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr(
        "cyclopsctl.cli.run_cycles",
        lambda *args, **kwargs: RunLoopResult(completed_cycles=0, dry_run=True),
    )

    args, parser = _run_argv(tmp_path, flag, value)
    assert _run_command(args, parser) == 0
    assert captured == [5]


def test_run_command_tasks_cycles_conflict_returns_2(tmp_path: Path) -> None:
    args, parser = _run_argv(tmp_path, "--tasks", "5", "--cycles", "3")
    assert _run_command(args, parser) == 2


def test_run_command_no_recovery_disables_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs: list[CyclopsctlConfig] = []

    def _load_run_config(**kwargs: object) -> CyclopsctlConfig:
        return _minimal_run_config(tmp_path)

    def _dispatch(_args: object, config: CyclopsctlConfig) -> int:
        configs.append(config)
        return 0

    monkeypatch.setattr("cyclopsctl.cli.load_run_config", _load_run_config)
    monkeypatch.setattr("cyclopsctl.cli._dispatch_loaded_run", _dispatch)

    args, parser = _run_argv(tmp_path, "--tasks", "1", "--no-recovery")
    assert _run_command(args, parser) == 0
    assert len(configs) == 1
    assert configs[0].recovery.enabled is False


def test_apply_no_recovery_leaves_already_disabled() -> None:
    config = replace(
        CyclopsctlConfig(
            project_root=Path("."),
            cycles=1,
            first_prompt=Path("a"),
            current_handover=Path("b"),
            update_handover=Path("c"),
            complexity_report=Path("d"),
            ai_context=Path("e"),
        ),
        recovery=RecoveryConfig(enabled=False),
    )
    assert _apply_no_recovery(config) is config


def test_launch_forwards_no_recovery_on_run_argv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatch_argv: list[str] | None = None

    def _run_launch(*_args: object, **_kwargs: object) -> LaunchDispatch:
        return LaunchDispatch(
            action=LaunchAction.RUN,
            argv=["run", "--cycles", "1", "--project-root", str(tmp_path)],
            exit_code=0,
        )

    def _dispatch(argv: list[str], _parser: object) -> int:
        nonlocal dispatch_argv
        dispatch_argv = argv
        return 0

    monkeypatch.setattr("cyclopsctl.cli.load_launch_config", lambda **_k: MagicMock(project_root=tmp_path))
    monkeypatch.setattr("cyclopsctl.cli.run_launch", _run_launch)
    monkeypatch.setattr("cyclopsctl.cli.managed_sdk_bridge", lambda *_a, **_k: nullcontext())
    monkeypatch.setattr("cyclopsctl.cli._dispatch_launch_argv", _dispatch)
    monkeypatch.setattr("cyclopsctl.cli._startup_load_env", lambda **_k: None)

    parser = _build_parser()
    args = parser.parse_args(
        [
            "launch",
            "--action",
            "run",
            "--tasks",
            "1",
            "--no-recovery",
            "--project-root",
            str(tmp_path),
            "--yes",
        ]
    )
    assert _launch_command(args, parser) == 0
    assert dispatch_argv is not None
    assert "--no-recovery" in dispatch_argv


@pytest.mark.parametrize(
    ("reopen_attempts", "recovery_attempts", "expected_suffix"),
    [
        (0, 0, ""),
        (2, 0, " (2 reopen(s), 0 recovery attempt(s))"),
        (0, 3, " (0 reopen(s), 3 recovery attempt(s))"),
        (1, 2, " (1 reopen(s), 2 recovery attempt(s))"),
    ],
)
def test_completion_banner_reopen_recovery_suffix(
    tmp_path: Path,
    reopen_attempts: int,
    recovery_attempts: int,
    expected_suffix: str,
) -> None:
    result = RunLoopResult(
        completed_cycles=2,
        completed_tasks=2,
        reopen_attempts=reopen_attempts,
        recovery_attempts=recovery_attempts,
    )
    line = format_post_run_completion_message(result, tmp_path)
    assert line == f"Completed 2 task(s) at {tmp_path}.{expected_suffix}"


def test_completion_banner_empty_queue(tmp_path: Path) -> None:
    result = RunLoopResult(
        completed_cycles=1,
        completed_tasks=1,
        empty_queue=True,
        empty_queue_tag="master",
        reopen_attempts=1,
        recovery_attempts=0,
    )
    line = format_post_run_completion_message(result, tmp_path, skipped_tasks_count=2)
    assert (
        line
        == f"Task queue empty (tag='master'). Completed 1 task(s) in this run at {tmp_path}."
        " Skipped 2 completed task(s). (1 reopen(s), 0 recovery attempt(s))"
    )


def test_run_command_prints_task_based_banner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _minimal_run_config(tmp_path)

    monkeypatch.setattr(
        "cyclopsctl.cli.load_run_config",
        lambda **_kwargs: replace(config, dry_run=False),
    )
    monkeypatch.setattr("cyclopsctl.cli.run_preflight", lambda: "test-key")
    monkeypatch.setattr(
        "cyclopsctl.cli.run_cycles",
        lambda *args, **kwargs: RunLoopResult(
            completed_cycles=3,
            completed_tasks=3,
            reopen_attempts=1,
            recovery_attempts=2,
        ),
    )

    args, parser = _run_argv(tmp_path, "--tasks", "3")
    args.dry_run = False
    assert _run_command(args, parser) == 0
    err = capsys.readouterr().err
    assert f"Completed 3 task(s) at {tmp_path}." in err
    assert "(1 reopen(s), 2 recovery attempt(s))" in err


def test_completion_banner_partial_when_runnable_tasks_remain(tmp_path: Path) -> None:
    result = RunLoopResult(
        completed_cycles=16,
        completed_tasks=16,
        remaining_runnable_task_ids=(15, 16),
    )
    line = format_post_run_completion_message(result, tmp_path)
    assert (
        line
        == f"PARTIAL: Completed 16 task(s) at {tmp_path} — "
        "2 runnable task(s) remain (#15, #16)."
    )

    many = RunLoopResult(
        completed_cycles=2,
        completed_tasks=2,
        remaining_runnable_task_ids=tuple(range(3, 15)),
    )
    many_line = format_post_run_completion_message(many, tmp_path)
    assert "PARTIAL: Completed 2 task(s)" in many_line
    assert "12 runnable task(s) remain" in many_line
    assert "+2 more" in many_line
