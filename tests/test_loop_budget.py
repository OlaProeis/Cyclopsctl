"""Distinct-task run budget and max total attempt cap in ``_run_cycle_loop``."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from cyclopsctl.config import build_run_config
from cyclopsctl.loop import CycleOutcome, run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import resolve_run_exit_code
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cursor_sdk import ModelSelection
from tests.conftest import scripted_next_task, seed_native_tasks


@pytest.fixture
def project_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First-run prompt\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 9\n\nImplement task 9.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text(
        "# Update\n\nMark done and advance handover.\n",
        encoding="utf-8",
    )
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 9, "complexityScore": 5}]}',
        encoding="utf-8",
    )
    seed_native_tasks(root, task_ids=(8, 9))
    return root.resolve()


def _cycle_outcome(
    *,
    task_id: int,
    verification_result: str,
    cycle_number: int = 1,
) -> CycleOutcome:
    return CycleOutcome(
        cycle_number=cycle_number,
        task_id=task_id,
        task_title=f"Task {task_id}",
        model_id=COMPOSER_MODEL_ID,
        agent_id="agent-budget",
        impl_run_id=f"impl-{cycle_number}",
        update_run_id="upd-1" if verification_result != "reopened" else "",
        verification_result=verification_result,
        duration_seconds=0.0,
    )


def _budget_config(project_tree: Path, *, cycles: int = 2):
    return build_run_config(
        {
            "cycles": cycles,
            "project_root": project_tree,
            "first_prompt": project_tree / "prompts" / "first.md",
            "current_handover": project_tree / "current-handover-prompt.md",
            "update_handover": project_tree / "update-handover-prompt.md",
            "task_source": "handover",
            "plain": True,
            "verification_run_by": "off",
        }
    )


def _budget_router() -> ModelRouter:
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={8: 5, 9: 5}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def test_two_task_budget_with_one_reopen_counts_distinct_tasks(project_tree: Path) -> None:
    """One reopen must not consume the task budget; two distinct done tasks still finish."""
    outcomes = [
        _cycle_outcome(task_id=9, verification_result="reopened"),
        _cycle_outcome(task_id=9, verification_result="passed", cycle_number=2),
        _cycle_outcome(task_id=8, verification_result="passed", cycle_number=3),
    ]

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=outcomes):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            result = run_cycles(
                _budget_config(project_tree, cycles=2),
                router=_budget_router(),
                session_factory=lambda **kwargs: CycleSession(
                    project_root=project_tree,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(9, 9, 8, 8),
            )

    assert result.completed_tasks == 2
    assert result.completed_cycles == 2
    assert result.reopen_attempts == 1


def test_repeat_completed_task_id_does_not_double_count(project_tree: Path) -> None:
    passed = _cycle_outcome(task_id=9, verification_result="passed")

    with patch("cyclopsctl.loop._run_cycle_with_retry", return_value=passed):
        with patch("cyclopsctl.loop._max_total_loop_attempts", return_value=5):
            with patch(
                "cyclopsctl.loop._task_done_checker",
                return_value=lambda _task_id: True,
            ):
                result = run_cycles(
                    _budget_config(project_tree, cycles=2),
                    router=_budget_router(),
                    session_factory=lambda **kwargs: CycleSession(
                        project_root=project_tree,
                        model=kwargs["model"],
                        create_agent=lambda **_kw: object(),
                    ),
                    sleep_fn=lambda _s: None,
                    get_next_task_fn=scripted_next_task(9, 9, 9, 9),
                )

    assert result.completed_tasks == 1
    assert result.completed_cycles == 1
    assert result.phase_stop == "attempt_limit"
    assert resolve_run_exit_code(result) == 2


def test_max_total_attempts_stops_unbounded_loop(project_tree: Path, capsys) -> None:
    reopened = _cycle_outcome(task_id=9, verification_result="reopened")

    cap = 4
    with patch("cyclopsctl.loop._run_cycle_with_retry", return_value=reopened):
        with patch("cyclopsctl.loop._max_total_loop_attempts", return_value=cap):
            result = run_cycles(
                _budget_config(project_tree, cycles=1),
                router=_budget_router(),
                session_factory=lambda **kwargs: CycleSession(
                    project_root=project_tree,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(9, 9, 9, 9, 9),
            )

    assert result.phase_stop == "attempt_limit"
    assert resolve_run_exit_code(result) == 2
    assert result.completed_tasks == 0
    assert result.reopen_attempts == cap - 1
    err = capsys.readouterr().err
    assert "safety limit" in err