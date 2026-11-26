"""Agent session env and phase JSON restore during cyclopsctl cycles (task 22)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cyclopsctl.loop import run_cycles
from cyclopsctl.phases.agent_guard import (
    capture_phase_files_snapshot,
    guard_phase_files_after_agent_activity,
)
from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.phases.operator import AGENT_SESSION_ENV
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    load_phase_state,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.resources import apply_agent_session_env, clear_agent_session_env
from cyclopsctl.runner import SendRunResult
from cyclopsctl.session import CycleSession
from tests.conftest import scripted_next_task
from tests.test_loop import (
    _FakeAgent,
    _config,
    _router,
    project_tree,
)


def _seed_phase_state(project_root: Path) -> bytes:
    save_phase_state(
        resolve_phase_state_path(project_root),
        PhaseTagState(
            tag="master",
            gates={
                "G0": GateRuntimeState(state="pending"),
            },
        ),
        merge=True,
    )
    return resolve_phase_state_path(project_root).read_bytes()


def _seed_phases_json(project_root: Path) -> None:
    path = resolve_phases_json_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "master": {
            "phases": [
                {"name": "build", "gate": {"id": "G0"}},
            ]
        }
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def test_apply_agent_session_env_sets_flag() -> None:
    env: dict[str, str] = {}
    assert apply_agent_session_env(env) is True
    assert env[AGENT_SESSION_ENV] == "1"
    assert apply_agent_session_env(env) is False
    assert clear_agent_session_env(env) is True
    assert AGENT_SESSION_ENV not in env
    assert clear_agent_session_env(env) is False


def test_managed_sdk_bridge_clears_agent_session(project_root: Path) -> None:
    from cyclopsctl.sdk_bridge import managed_sdk_bridge

    assert os.environ.get(AGENT_SESSION_ENV) != "1"
    with managed_sdk_bridge(project_root):
        assert os.environ.get(AGENT_SESSION_ENV) == "1"
    assert os.environ.get(AGENT_SESSION_ENV) != "1"


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def test_guard_restores_mutated_phase_state_bytes(project_root: Path) -> None:
    original = _seed_phase_state(project_root)
    snapshot = capture_phase_files_snapshot(project_root)
    assert snapshot.phase_state == original

    path = resolve_phase_state_path(project_root)
    path.write_text('{"master": {"gates": {"G0": {"state": "hacked"}}}}\n', encoding="utf-8")

    result = guard_phase_files_after_agent_activity(project_root, snapshot)
    assert result.phase_state_modified is True
    assert result.phase_state_restored is True
    assert path.read_bytes() == original


def test_run_cycles_restores_phase_state_when_impl_mutates(
    project_tree: Path,
) -> None:
    _seed_phases_json(project_tree)
    expected_after_cycle = _seed_phase_state(project_tree)
    cfg = _config(project_tree, cycles=1)

    class _ImplMutatingSession(CycleSession):
        def start_implementation(self, prompt: str):
            result = super().start_implementation(prompt)
            path = resolve_phase_state_path(project_tree)
            path.write_text(
                '{"master": {"gates": {"G0": {"state": "agent-edit"}}}}\n',
                encoding="utf-8",
            )
            return result

        def run_update(self, prompt: str):
            path = resolve_phase_state_path(project_tree)
            path.write_text(
                '{"master": {"gates": {"G0": {"state": "update-edit"}}}}\n',
                encoding="utf-8",
            )
            self.update = SendRunResult(
                agent_id=self.agent_id or "fake",
                run_id="update-run",
                status="finished",
            )
            return self.update

    result = run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 9),
        router=_router(),
        session_factory=lambda **kwargs: _ImplMutatingSession(
            project_root=project_tree,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        ),
    )

    assert result.completed_cycles == 1
    assert resolve_phase_state_path(project_tree).read_bytes() == expected_after_cycle
    runtime = load_phase_state(resolve_phase_state_path(project_tree), "master").gates["G0"]
    assert runtime.state == "pending"


def test_phases_decide_subprocess_refused_with_agent_session(
    project_root: Path,
) -> None:
    from tests.test_phases_cli import _seed_math_phases, _seed_phase_state, _seed_tasks

    _seed_math_phases(project_root)
    _seed_tasks(project_root)
    _seed_phase_state(project_root)
    env = {**os.environ, AGENT_SESSION_ENV: "1"}
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclopsctl",
            "phases",
            "decide",
            "--id",
            "G0",
            "--decision",
            "stop",
            "--project-root",
            str(project_root),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert AGENT_SESSION_ENV in proc.stderr

    proc_reopen = subprocess.run(
        [
            sys.executable,
            "-m",
            "cyclopsctl",
            "phases",
            "reopen",
            "--id",
            "G0",
            "--project-root",
            str(project_root),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_reopen.returncode == 1
    assert AGENT_SESSION_ENV in proc_reopen.stderr