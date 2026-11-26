"""PRD acceptance scenario 4: stuck replan cap after empty patches."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from cyclopsctl.cli import main
from cyclopsctl.config import build_run_config
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import format_phase_run_stop_line, resolve_run_exit_code
from cyclopsctl.phases.replan_log import resolve_replan_log_path
from cyclopsctl.phases.replan_stuck import run_stuck_replan
from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.store import load_tag_tasks
from cursor_sdk import ModelSelection

from tests.fixtures.phased_math_queue import (
    MATH_PHASE_COUNTS,
    GateScriptHooks,
    install_phased_math_queue,
)
from tests.test_loop import _FakeAgent, _reset_agent_counter  # noqa: F401
from tests.test_replan_stuck import _FakeRun as ReplanFakeRun

TAG = "master"
BLOCKED_CALIBRATE_ID = 50
DEFERRED_BLOCKER_ID = 116
FIRST_CALIBRATE_TASK_ID = MATH_PHASE_COUNTS["orient"] + 1


def _router() -> ModelRouter:
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def _config(root: Path, *, cycles: int) -> Any:
    return build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": TAG,
            "verification_run_by": "off",
        }
    )


def _seed_run_scaffold(root: Path) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nStuck cap acceptance run.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    tasks_state = root / ".cyclopsctl" / "tasks" / "state.json"
    tasks_state.parent.mkdir(parents=True, exist_ok=True)
    tasks_state.write_text(json.dumps({"currentTag": TAG}) + "\n", encoding="utf-8")


def _mutate_calibrate_deadlock(tasks: list[dict[str, Any]]) -> None:
    """Calibrate task 50 depends on a deferred blocker (same shape as scenario 1)."""
    by_id = {task["id"]: task for task in tasks}
    tasks.append(
        {
            "id": DEFERRED_BLOCKER_ID,
            "title": "deferred calibrate blocker",
            "status": "deferred",
            "dependencies": [],
            "phase": "calibrate",
        }
    )
    blocked = by_id[BLOCKED_CALIBRATE_ID]
    deps = list(blocked.get("dependencies") or [])
    if DEFERRED_BLOCKER_ID not in deps:
        deps.append(DEFERRED_BLOCKER_ID)
    blocked["dependencies"] = deps


def _empty_patch() -> str:
    return json.dumps({"summary": "no change", "ops": []})


class _AlwaysEmptyStuckReply:
    def create_agent(self, **_kwargs: Any):
        return _FakeAgent()

    def send_fn(self, _agent: _FakeAgent, _prompt: str) -> ReplanFakeRun:
        return ReplanFakeRun(_empty_patch())


def _mechanical_pass(calls: list[str]):
    from cyclopsctl.phases.gate_runner import GateRunResult

    def run(command: str, **kwargs: Any) -> GateRunResult:
        calls.append(kwargs["gate_id"])
        return GateRunResult(
            command=command,
            gate_id=kwargs["gate_id"],
            phase_name=kwargs["phase_name"],
            skipped_task_ids=tuple(kwargs.get("skipped_task_ids") or ()),
            exit_code=0,
            duration_seconds=0.0,
            log_path=kwargs["project_root"] / ".cyclopsctl" / "logs" / f"{kwargs['gate_id']}.log",
            output_tail="",
        )

    return run


@pytest.fixture
def stuck_cap_project(tmp_path: Path) -> Path:
    root = tmp_path / "accept-stuck-cap"
    _seed_run_scaffold(root)
    install_phased_math_queue(
        root,
        hooks=GateScriptHooks(
            g0_replan=False,
            g1_replan=False,
            g2_replan=False,
        ),
        mutate_tasks=_mutate_calibrate_deadlock,
    )
    return root


def test_stuck_cap_after_three_empty_patches_persists_counter(
    stuck_cap_project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = stuck_cap_project
    gate_calls: list[str] = []
    stuck_agent_calls = 0
    stuck_reply = _AlwaysEmptyStuckReply()

    fake_model = ModelSelection(id="composer-acceptance-stuck-cap")
    monkeypatch.setattr(
        "cyclopsctl.phases.replan_stuck.resolve_replan_model",
        lambda *args, **kwargs: fake_model,
    )
    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        _mechanical_pass(gate_calls),
    )

    real_stuck_replan = run_stuck_replan

    def _wrapped_stuck_replan(*args: Any, **kwargs: Any):
        nonlocal stuck_agent_calls
        kwargs.setdefault("create_agent", stuck_reply.create_agent)
        kwargs.setdefault("send_fn", stuck_reply.send_fn)
        result = real_stuck_replan(*args, **kwargs)
        if result.ran:
            stuck_agent_calls += 1
        return result

    monkeypatch.setattr("cyclopsctl.phases.replan_stuck.run_stuck_replan", _wrapped_stuck_replan)

    def _session_factory(**kwargs: Any) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    cfg = _config(root, cycles=200)
    first = run_cycles(cfg, router=_router(), session_factory=_session_factory)

    assert resolve_run_exit_code(first) == 5
    assert first.phase_stop == "stuck"
    assert first.empty_queue is False
    assert first.phase_run_stop is not None
    assert stuck_agent_calls == 3

    stop = first.phase_run_stop
    assert stop is not None
    assert stop.phase_name == "calibrate"
    assert stop.reason is not None
    assert "calibrate" in stop.reason
    assert str(BLOCKED_CALIBRATE_ID) in stop.reason
    stderr_line = format_phase_run_stop_line(stop)
    assert "phase 'calibrate'" in stderr_line
    assert "state stuck" in stderr_line

    phase_state = load_phase_state(resolve_phase_state_path(root), TAG)
    assert phase_state.phases["calibrate"].stuck_replans == 3

    replan_lines = [
        json.loads(line)
        for line in resolve_replan_log_path(root).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    stuck_lines = [line for line in replan_lines if line.get("kind") == "stuck"]
    assert len(stuck_lines) == 3
    assert all(line.get("outcome") == "unchanged" for line in stuck_lines)
    assert all(line.get("phase") == "calibrate" for line in stuck_lines)

    tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=TAG)
    by_id = {task["id"]: task for task in tasks}
    assert by_id[BLOCKED_CALIBRATE_ID]["status"] == "pending"
    assert by_id[DEFERRED_BLOCKER_ID]["status"] == "deferred"
    done_calibrate = [
        task
        for task in tasks
        if task.get("phase") == "calibrate" and task.get("status") == "done"
    ]
    assert len(done_calibrate) == BLOCKED_CALIBRATE_ID - FIRST_CALIBRATE_TASK_ID

    calls_before_restart = stuck_agent_calls
    second = run_cycles(cfg, router=_router(), session_factory=_session_factory)

    assert resolve_run_exit_code(second) == 5
    assert second.phase_stop == "stuck"
    assert second.completed_cycles == 0
    assert stuck_agent_calls == calls_before_restart

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")
    monkeypatch.setattr(
        "cyclopsctl.routing.ModelRouter.from_paths",
        lambda *args, **kwargs: _router(),
    )
    from contextlib import contextmanager

    from cyclopsctl.logging import CycleLogger

    @contextmanager
    def _plain_logger(**_kwargs):
        yield CycleLogger()

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.managed_cycle_display") as mock_display:
            mock_display.side_effect = _plain_logger
            code = main(
                [
                    "run",
                    "--cycles",
                    "3",
                    "--project-root",
                    str(root),
                    "--first-prompt",
                    str(root / "prompts" / "first.md"),
                    "--current-handover",
                    str(root / "current-handover-prompt.md"),
                    "--update-handover",
                    str(root / "update-handover-prompt.md"),
                    "--plain",
                    "--verification-run-by",
                    "off",
                    "--tag",
                    TAG,
                ]
            )

    err = capsys.readouterr().err
    assert code == 5
    assert "phase 'calibrate'" in err
    assert "state stuck" in err
    assert str(BLOCKED_CALIBRATE_ID) in err