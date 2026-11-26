"""Unit tests for scripts/cloud_probe.py (no network)."""

from __future__ import annotations

import sys
from pathlib import Path

from cursor_sdk import CursorAgentError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import cloud_probe  # noqa: E402


_SHA = "a" * 40


class _FakeRun:
    def __init__(
        self,
        run_id: str = "run-1",
        *,
        status: str = "running",
        result: str = "",
    ) -> None:
        self.id = run_id
        self.status = status
        self.result = result


class _FakeAgent:
    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id


def _capture_lines() -> tuple[list[str], cloud_probe.PrintFn]:
    lines: list[str] = []

    def emit(line: str) -> None:
        lines.append(line)

    return lines, emit


def test_run_probe_passing_sha_same_idempotency_and_empty_repos_error():
    lines, emit = _capture_lines()
    sleeps: list[float] = []

    def create(**kwargs):
        if kwargs.get("idempotency_key") == "idem-1":
            return _FakeAgent("agent-idem-same")

        name = kwargs.get("name") or ""
        if "empty_repos" in name:
            err = CursorAgentError("empty machine disabled")
            err.request_id = "req-empty"
            raise err

        return _FakeAgent("agent-sha")

    def send(agent: _FakeAgent, prompt: str) -> _FakeRun:
        assert "git rev-parse HEAD" in prompt
        return _FakeRun(status="running", result="")

    poll_state = {"n": 0}

    def get_run(run_id: str) -> _FakeRun:
        poll_state["n"] += 1
        if poll_state["n"] >= 1:
            return _FakeRun(run_id=run_id, status="finished", result=_SHA)
        return _FakeRun(run_id=run_id, status="running")

    cancel_calls: list[tuple[str, dict]] = []

    def cancel_run(run_id: str, *, agent_id: str | None = None, **_: object) -> None:
        cancel_calls.append((run_id, {"agent_id": agent_id}))

    ok1, ok2, ok3 = cloud_probe.run_probe(
        repo_url="https://github.com/o/r",
        commit=_SHA,
        idempotency_key="idem-1",
        empty_machine=True,
        api_key="test-key",
        create=create,
        send=send,
        get_run=get_run,
        cancel_run=cancel_run,
        sleep=lambda s: sleeps.append(s),
        emit=emit,
    )

    assert ok1 is True
    assert ok2 is True
    assert ok3 is False
    assert any("CHECK 1" in line and "PASS" in line for line in lines)
    assert any("CHECK 2" in line and "PASS" in line and "same agent id" in line for line in lines)
    assert any("CHECK 3" in line and "FAIL" in line for line in lines)
    assert cancel_calls == []


def test_cancel_run_when_run_stays_running_past_timeout():
    lines, emit = _capture_lines()
    monotonic = {"t": 0.0}

    def fake_sleep(seconds: float) -> None:
        monotonic["t"] += seconds

    def create(**kwargs) -> _FakeAgent:
        return _FakeAgent("agent-sha")

    def send(_agent: _FakeAgent, _prompt: str) -> _FakeRun:
        return _FakeRun(status="running")

    def get_run(run_id: str) -> _FakeRun:
        return _FakeRun(run_id=run_id, status="running")

    cancel_calls: list[str] = []

    def cancel_run(run_id: str, **_: object) -> None:
        cancel_calls.append(run_id)

    import cloud_probe as cp

    original_monotonic = cp.time.monotonic

    def fake_monotonic() -> float:
        return monotonic["t"]

    cp.time.monotonic = fake_monotonic
    try:
        ok1, _, _ = cp.run_probe(
            repo_url="https://github.com/o/r",
            commit=_SHA,
            idempotency_key="idem-x",
            api_key="test-key",
            create=create,
            send=send,
            get_run=get_run,
            cancel_run=cancel_run,
            poll_seconds=1.0,
            timeout_seconds=2.0,
            sleep=fake_sleep,
            emit=emit,
        )
    finally:
        cp.time.monotonic = original_monotonic

    assert ok1 is False
    assert cancel_calls == ["run-1"]
    assert any("CHECK 1" in line and "FAIL" in line for line in lines)