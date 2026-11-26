"""Phase stop exit codes and stderr line formatting (task 28)."""

from __future__ import annotations

import re
import sys

from cyclopsctl.loop import RunLoopResult
from cyclopsctl.phase_exit import (
    EXIT_CLOUD_TASKS_HELD,
    PHASE_EXIT_ERROR,
    PHASE_EXIT_FAILED,
    PHASE_EXIT_STUCK,
    PHASE_EXIT_WAITING,
    PhaseRunStop,
    format_held_cloud_task_line,
    format_phase_run_stop_line,
    print_held_cloud_tasks,
    phase_run_stop_from_gate_hold,
    resolve_run_exit_code,
)
from cyclopsctl.phases.evaluate import GateEvaluation


def test_resolve_run_exit_code_uses_phase_stop_exit() -> None:
    assert resolve_run_exit_code(RunLoopResult(completed_cycles=0)) == 0
    assert (
        resolve_run_exit_code(
            RunLoopResult(completed_cycles=0, phase_stop_exit=PHASE_EXIT_WAITING)
        )
        == 3
    )
    assert (
        resolve_run_exit_code(
            RunLoopResult(completed_cycles=1, phase_stop_exit=EXIT_CLOUD_TASKS_HELD)
        )
        == 6
    )


def test_print_held_cloud_tasks_repeats_the_reason(capsys) -> None:
    item = type(
        "Held",
        (),
        {
            "task_id": 3,
            "reason": "cloud executor is not enabled",
            "advice": "set [cloud] enabled = true in cyclopsctl.toml",
        },
    )()
    print_held_cloud_tasks({3: item}, stream=sys.stderr)
    err = capsys.readouterr().err
    assert "task 3 cloud executor is not enabled" in err
    assert "cyclopsctl.toml" in err


def test_format_held_cloud_task_line_includes_reason_and_advice() -> None:
    line = format_held_cloud_task_line(
        task_id=30,
        reason="needs the repository in the cloud: 12 uncommitted changes",
        advice="commit and push, then run again",
    )
    assert line.startswith("task 30 ")
    assert "uncommitted changes" in line
    assert "commit and push" in line


def test_cli_run_passes_cloud_held_exit_six(monkeypatch) -> None:
    from unittest.mock import MagicMock, patch

    from cyclopsctl.cli import main
    from cyclopsctl.loop import RunLoopResult
    from cyclopsctl.logging import CycleLogger

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")
    monkeypatch.setattr(
        "cyclopsctl.routing.ModelRouter.from_paths",
        lambda *args, **kwargs: MagicMock(),
    )

    held_result = RunLoopResult(
        completed_cycles=1,
        phase_stop="held",
        phase_stop_exit=EXIT_CLOUD_TASKS_HELD,
    )

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.managed_cycle_display") as mock_display:
            from contextlib import contextmanager

            @contextmanager
            def _plain_logger(**_kwargs):
                yield CycleLogger()

            mock_display.side_effect = _plain_logger
            with patch("cyclopsctl.cli.run_cycles", return_value=held_result):
                code = main(["run", "--cycles", "1", "--plain", "--project-root", "."])
    assert code == 6


def test_format_stop_line_includes_gate_state_reason_and_remediation() -> None:
    line = format_phase_run_stop_line(
        phase_run_stop_from_gate_hold(
            gate_id="G0",
            phase_name="orient",
            gate_state="waiting",
            exit_code=PHASE_EXIT_WAITING,
            reason="human gate awaiting decision",
            waiting_for="decision",
        )
    )
    assert re.search(r"\bgate G0\b", line)
    assert "state waiting" in line
    assert "human gate awaiting decision" in line
    assert "cyclopsctl phases decide --id G0" in line


def test_failed_gate_remediation_is_reopen() -> None:
    line = format_phase_run_stop_line(
        PhaseRunStop(
            outcome="failed",
            exit_code=PHASE_EXIT_FAILED,
            gate_id="G1",
            phase_name="calibrate",
            reason="mechanical check failed",
        )
    )
    assert "gate G1" in line
    assert "state failed" in line
    assert "cyclopsctl phases reopen --id G1" in line


def test_stuck_stop_line_names_phase() -> None:
    line = format_phase_run_stop_line(
        PhaseRunStop(
            outcome="stuck",
            exit_code=PHASE_EXIT_STUCK,
            phase_name="ship",
            reason="stuck in phase 'ship' on task 2 (stuckReplans 3/3)",
        )
    )
    assert "state stuck" in line
    assert "phase 'ship'" in line
    assert PHASE_EXIT_STUCK == 5


def test_evaluation_error_maps_to_exit_two() -> None:
    from cyclopsctl.phase_exit import phase_run_stop_from_evaluation

    stop = phase_run_stop_from_evaluation(
        GateEvaluation(
            outcome="error",
            process_exit=PHASE_EXIT_ERROR,
            gate_id="G0",
            phase_name="orient",
            reason="gate timed out",
        )
    )
    assert stop is not None
    assert stop.exit_code == 2
    line = format_phase_run_stop_line(stop)
    assert "gate G0" in line
    assert "run cyclopsctl run again" in line