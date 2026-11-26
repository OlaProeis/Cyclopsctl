"""Tests for ``phases.gate_runner``."""

from __future__ import annotations

import sys
from pathlib import Path

from cyclopsctl.phases.gate_runner import (
    ENV_GATE_ID,
    ENV_PHASE,
    ENV_SKIPPED_TASK_IDS,
    GateMechanicalOutcome,
    GateRunResult,
    build_gate_mechanical_env,
    gate_log_path,
    run_gate_mechanical_command,
)
from cyclopsctl.verification import VerificationResult


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def test_gate_log_path_under_cyclopsctl_logs(tmp_path: Path):
    assert gate_log_path(tmp_path, "G0", 3) == (
        tmp_path / ".cyclopsctl" / "logs" / "gate-G0-3.log"
    )


def test_build_gate_mechanical_env_comma_separated_skipped():
    env = build_gate_mechanical_env(
        gate_id="G1",
        phase_name="build",
        skipped_task_ids=[4, 9],
        base={"HOME": "x"},
    )
    assert env["HOME"] == "x"
    assert env[ENV_GATE_ID] == "G1"
    assert env[ENV_PHASE] == "build"
    assert env[ENV_SKIPPED_TASK_IDS] == "4,9"


def test_build_gate_mechanical_env_empty_skipped_list():
    env = build_gate_mechanical_env(gate_id="G0", phase_name="p", skipped_task_ids=[])
    assert env[ENV_SKIPPED_TASK_IDS] == ""


def test_run_gate_mechanical_exit_zero_pass(tmp_path: Path):
    log_path = tmp_path / "gate.log"
    code = (
        "import os; "
        "print(os.environ.get('CYCLOPSCTL_GATE_ID')); "
        "print(os.environ.get('CYCLOPSCTL_PHASE')); "
        "print(os.environ.get('CYCLOPSCTL_SKIPPED_TASK_IDS'))"
    )
    result = run_gate_mechanical_command(
        _py(code),
        project_root=tmp_path,
        gate_id="G0",
        phase_name="orient",
        skipped_task_ids=(7, 8),
        log_path=log_path,
        timeout_seconds=60,
    )
    assert result.passed
    assert result.outcome == GateMechanicalOutcome.PASS
    assert result.exit_code == 0
    assert result.log_path == log_path
    assert not result.is_error
    assert not result.is_fail_verdict
    text = log_path.read_text(encoding="utf-8")
    assert "G0" in text
    assert "orient" in text
    assert "7,8" in text


def test_run_gate_mechanical_exit_two_fail_verdict(tmp_path: Path):
    result = run_gate_mechanical_command(
        _py("import sys; print('gate red'); sys.exit(2)"),
        project_root=tmp_path,
        gate_id="G2",
        phase_name="ship",
        log_path=tmp_path / "gate-fail.log",
        timeout_seconds=60,
    )
    assert result.outcome == GateMechanicalOutcome.FAIL
    assert result.exit_code == 2
    assert result.is_fail_verdict
    assert not result.passed
    assert not result.is_error
    assert "exit 2" in result.describe() or "failed" in result.describe()


def test_run_gate_mechanical_timeout_is_error_not_fail(tmp_path: Path):
    result = run_gate_mechanical_command(
        _py("import time; print('slow', flush=True); time.sleep(30)"),
        project_root=tmp_path,
        gate_id="G0",
        phase_name="p",
        log_path=tmp_path / "gate-timeout.log",
        timeout_seconds=1,
        poll_seconds=0.2,
    )
    assert result.outcome == GateMechanicalOutcome.ERROR
    assert result.is_error
    assert result.timed_out
    assert not result.is_fail_verdict
    assert not result.passed
    assert "timed out" in result.describe()


def test_run_gate_mechanical_injected_runner_no_subprocess(tmp_path: Path):
    captured: dict[str, object] = {}

    def _fake_runner(command: str, **kwargs) -> VerificationResult:
        captured["command"] = command
        captured["kwargs"] = kwargs
        log_path = kwargs["log_path"]
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("injected\n", encoding="utf-8")
        return VerificationResult(
            command=command,
            exit_code=0,
            duration_seconds=0.1,
            log_path=log_path,
            output_tail="injected",
        )

    result = run_gate_mechanical_command(
        "echo hi",
        project_root=tmp_path,
        gate_id="GX",
        phase_name="alpha",
        skipped_task_ids=[1],
        log_path=tmp_path / "inj.log",
        runner=_fake_runner,
    )
    assert isinstance(result, GateRunResult)
    assert result.passed
    env = captured["kwargs"]["env"]
    assert env[ENV_GATE_ID] == "GX"
    assert env[ENV_PHASE] == "alpha"
    assert env[ENV_SKIPPED_TASK_IDS] == "1"


def test_run_gate_mechanical_launch_error_via_injected_runner(tmp_path: Path):
    def _fail_launch(command: str, **kwargs) -> VerificationResult:
        return VerificationResult(
            command=command,
            exit_code=None,
            duration_seconds=0.0,
            log_path=kwargs["log_path"],
            output_tail="",
            launch_error="ENOENT",
        )

    result = run_gate_mechanical_command(
        "nope",
        project_root=tmp_path,
        gate_id="G0",
        phase_name="p",
        log_path=tmp_path / "launch.log",
        runner=_fail_launch,
    )
    assert result.outcome == GateMechanicalOutcome.ERROR
    assert result.launch_error == "ENOENT"
    assert result.is_error
    assert not result.is_fail_verdict