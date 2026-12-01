"""Tests for task 14: two local agents on one SDK bridge."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest
from cursor_sdk import CursorAgentError, ModelSelection

from cyclopsctl.git_summary import capture_worktree_fingerprint
from cyclopsctl.parallel_spike import (
    CannotHostSecondAgentError,
    ParallelSpikeError,
    run_parallel_agent_spike,
)


class _FakeRun:
    def __init__(self, run_id: str, agent_id: str) -> None:
        self.id = run_id
        self.agent_id = agent_id

    def wait(self):
        from cursor_sdk import RunResult

        return RunResult(id=self.id, agent_id=self.agent_id, status="finished")


class _FakeAgent:
    _counter = 0

    def __init__(self) -> None:
        _FakeAgent._counter += 1
        self.agent_id = f"spike-agent-{_FakeAgent._counter}"

    def send(self, prompt: str) -> _FakeRun:
        return _FakeRun(f"{self.agent_id}-run", self.agent_id)

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _reset_fake_agent_counter():
    _FakeAgent._counter = 0
    yield
    _FakeAgent._counter = 0


def _outside_dirs(tmp_path: Path) -> tuple[Path, Path]:
    """Sibling dirs outside the main checkout (tmp_path acts as checkout root)."""
    parent = tmp_path.parent
    a = parent / f"{tmp_path.name}-spike-a"
    b = parent / f"{tmp_path.name}-spike-b"
    a.mkdir(parents=True, exist_ok=True)
    b.mkdir(parents=True, exist_ok=True)
    return a, b


def _noop_bridge_manager():
    @contextmanager
    def _manager(_workspace: Path):
        yield None

    return _manager


def _cwd_from_kwargs(kwargs: dict) -> Path:
    local = kwargs.get("local")
    assert local is not None
    return Path(str(local.cwd)).resolve()


def test_spike_runs_two_agents_outside_checkout(tmp_path: Path):
    checkout = tmp_path / "repo"
    checkout.mkdir()
    work_a, work_b = _outside_dirs(checkout)
    calls: list[dict] = []

    def factory(**kwargs):
        calls.append(kwargs)
        return _FakeAgent()

    before = capture_worktree_fingerprint(checkout)
    result = run_parallel_agent_spike(
        checkout,
        workdir_a=work_a,
        workdir_b=work_b,
        model=ModelSelection(id="composer-2.5"),
        create_agent=factory,
        bridge_manager=_noop_bridge_manager(),
    )

    assert len(calls) == 2
    cwd_one = _cwd_from_kwargs(calls[0])
    cwd_two = _cwd_from_kwargs(calls[1])
    assert cwd_one == work_a.resolve()
    assert cwd_two == work_b.resolve()
    assert cwd_one != checkout.resolve()
    assert cwd_two != checkout.resolve()
    assert cwd_one != cwd_two
    assert result.cwd_a == cwd_one
    assert result.cwd_b == cwd_two
    assert result.agent_ids[0] != result.agent_ids[1]
    assert capture_worktree_fingerprint(checkout) == before


def test_spike_rejects_workdir_inside_checkout(tmp_path: Path):
    checkout = tmp_path / "repo"
    checkout.mkdir()
    inner = checkout / "inner"
    inner.mkdir()
    work_b, _ = _outside_dirs(checkout)

    with pytest.raises(ParallelSpikeError, match="outside the main checkout"):
        run_parallel_agent_spike(
            checkout,
            workdir_a=inner,
            workdir_b=work_b,
            model=ModelSelection(id="composer-2.5"),
            create_agent=lambda **_kwargs: _FakeAgent(),
            bridge_manager=_noop_bridge_manager(),
        )


def test_spike_second_agent_failure_does_not_start_second_bridge(tmp_path: Path):
    checkout = tmp_path / "repo"
    checkout.mkdir()
    work_a, work_b = _outside_dirs(checkout)
    bridge_starts = 0

    @contextmanager
    def counting_bridge(_workspace: Path):
        nonlocal bridge_starts
        bridge_starts += 1
        yield None

    calls: list[int] = []

    def counting_factory(**_kwargs):
        calls.append(1)
        if len(calls) > 1:
            raise CursorAgentError("bridge cannot host a second agent")
        return _FakeAgent()

    with pytest.raises(CannotHostSecondAgentError, match="second local agent"):
        run_parallel_agent_spike(
            checkout,
            workdir_a=work_a,
            workdir_b=work_b,
            model=ModelSelection(id="composer-2.5"),
            create_agent=counting_factory,
            bridge_manager=counting_bridge,
        )

    assert bridge_starts == 1
    assert len(calls) == 2