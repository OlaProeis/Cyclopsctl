"""PRD acceptance scenario 2: failed G1 brake, immediate re-run, reopen recovery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.cli import main
from cyclopsctl.config import build_run_config
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import resolve_run_exit_code
from cyclopsctl.phases.gate_runner import GateRunResult
from cyclopsctl.phases.replan_gate import run_pending_gate_replan
from cyclopsctl.phases.state import load_phase_state, resolve_phase_state_path
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.store import load_tag_tasks
from cursor_sdk import ModelSelection

from tests.fixtures.phased_math_queue import (
    MATH_PHASE_COUNTS,
    GateScriptHooks,
    install_phased_math_queue,
    phase_name_for_task_id,
)
from tests.test_loop import _FakeAgent, _reset_agent_counter  # noqa: F401
from tests.test_replan_stuck import _FakeRun as ReplanFakeRun

TAG = "master"
FIRST_DISCOVER_TASK_ID = MATH_PHASE_COUNTS["orient"] + MATH_PHASE_COUNTS["calibrate"] + 1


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
        "# Task ID: 1\n\nNegative acceptance run.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    tasks_state = root / ".cyclopsctl" / "tasks" / "state.json"
    tasks_state.parent.mkdir(parents=True, exist_ok=True)
    tasks_state.write_text(json.dumps({"currentTag": TAG}) + "\n", encoding="utf-8")


def _empty_patch() -> str:
    return json.dumps({"summary": "no change", "ops": []})


class _ScriptedReplanReply:
    def __init__(self, replies: list[str]) -> None:
        self._remaining = list(replies)
        self.prompts: list[str] = []

    def create_agent(self, **_kwargs: Any):
        return _FakeAgent()

    def send_fn(self, _agent: _FakeAgent, prompt: str) -> ReplanFakeRun:
        self.prompts.append(prompt)
        if not self._remaining:
            return ReplanFakeRun(_empty_patch(), run_id=f"run-{len(self.prompts)}")
        return ReplanFakeRun(self._remaining.pop(0), run_id=f"run-{len(self.prompts)}")


class _StatefulGateMechanical:
    """Pass every gate except G1 while ``g1_should_fail`` is set."""

    def __init__(self, calls: list[str]) -> None:
        self.calls = calls
        self.g1_should_fail = True

    def __call__(self, command: str, **kwargs: Any) -> GateRunResult:
        gate_id = kwargs["gate_id"]
        self.calls.append(gate_id)
        exit_code = 1 if gate_id == "G1" and self.g1_should_fail else 0
        return GateRunResult(
            command=command,
            gate_id=gate_id,
            phase_name=kwargs["phase_name"],
            skipped_task_ids=tuple(kwargs.get("skipped_task_ids") or ()),
            exit_code=exit_code,
            duration_seconds=0.0,
            log_path=kwargs["project_root"] / ".cyclopsctl" / "logs" / f"{gate_id}.log",
            output_tail="",
        )


@pytest.fixture
def negative_acceptance_project(tmp_path: Path) -> Path:
    root = tmp_path / "accept-negative"
    _seed_run_scaffold(root)
    install_phased_math_queue(
        root,
        hooks=GateScriptHooks(g1_exit_code=1),
    )
    return root


def test_failed_g1_brake_reopen_and_recovery(
    negative_acceptance_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = negative_acceptance_project
    gate_calls: list[str] = []
    mechanical = _StatefulGateMechanical(gate_calls)
    gate_replan = _ScriptedReplanReply([_empty_patch(), _empty_patch(), _empty_patch()])
    gate_replan_gate_ids: list[str] = []

    fake_model = ModelSelection(id="composer-acceptance-negative")
    monkeypatch.setattr(
        "cyclopsctl.phases.replan_gate.resolve_replan_model",
        lambda *args, **kwargs: fake_model,
    )
    monkeypatch.setattr(
        "cyclopsctl.phases.evaluate.run_gate_mechanical_command",
        mechanical,
    )

    real_gate_replan = run_pending_gate_replan

    def _wrapped_gate_replan(project_root: Path, *, tag: str, **_kwargs: Any):
        from cyclopsctl.phases.definitions import load_phases_definitions

        config = load_phases_definitions(project_root, tag=tag)
        phase_state = load_phase_state(resolve_phase_state_path(project_root), tag)
        for phase in config.phases:
            gate = phase.gate
            if gate is None:
                continue
            runtime = phase_state.gate_state(gate.id)
            if runtime.replan == "pending":
                gate_replan_gate_ids.append(gate.id)
                break
        _kwargs.setdefault("create_agent", gate_replan.create_agent)
        _kwargs.setdefault("send_fn", gate_replan.send_fn)
        return real_gate_replan(project_root, tag=tag, **_kwargs)

    monkeypatch.setattr("cyclopsctl.phases.replan_gate.run_pending_gate_replan", _wrapped_gate_replan)

    def _session_factory(**kwargs: Any) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    cfg_long = _config(root, cycles=200)

    first = run_cycles(cfg_long, router=_router(), session_factory=_session_factory)

    assert resolve_run_exit_code(first) == 4
    assert first.phase_stop == "failed"
    assert first.completed_cycles == FIRST_DISCOVER_TASK_ID - 1
    assert first.empty_queue is False
    assert gate_calls == ["G0", "G1"]

    phase_state = load_phase_state(resolve_phase_state_path(root), TAG)
    g1 = phase_state.gate_state("G1")
    assert g1.state == "failed"
    assert g1.replan is None
    assert "G1" not in gate_replan_gate_ids

    tasks_path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks = load_tag_tasks(tasks_path, tag=TAG)
    deferred_later = [
        task
        for task in tasks
        if task.get("phase") in {"discover", "close"} and task.get("status") == "deferred"
    ]
    pending_later = [
        task
        for task in tasks
        if task.get("phase") in {"discover", "close"} and task.get("status") == "pending"
    ]
    assert len(deferred_later) == MATH_PHASE_COUNTS["discover"] + MATH_PHASE_COUNTS["close"]
    assert pending_later == []

    second = run_cycles(cfg_long, router=_router(), session_factory=_session_factory)

    assert resolve_run_exit_code(second) == 4
    assert second.phase_stop == "failed"
    assert second.completed_cycles == 0
    assert gate_calls == ["G0", "G1"]

    reopen_code = main(["phases", "reopen", "--id", "G1", "--project-root", str(root)])
    assert reopen_code == 0
    g1 = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G1")
    assert g1.state == "pending"

    restored = [
        task
        for task in load_tag_tasks(tasks_path, tag=TAG)
        if task.get("phase") in {"discover", "close"} and task.get("status") == "pending"
    ]
    assert len(restored) == MATH_PHASE_COUNTS["discover"] + MATH_PHASE_COUNTS["close"]

    mechanical.g1_should_fail = False
    third = run_cycles(_config(root, cycles=1), router=_router(), session_factory=_session_factory)

    assert resolve_run_exit_code(third) == 0
    assert third.completed_cycles == 1
    assert third.outcomes[0].task_id == FIRST_DISCOVER_TASK_ID
    assert phase_name_for_task_id(third.outcomes[0].task_id) == "discover"
    assert "G1" in gate_calls
    g1 = load_phase_state(resolve_phase_state_path(root), TAG).gate_state("G1")
    assert g1.state == "passed"