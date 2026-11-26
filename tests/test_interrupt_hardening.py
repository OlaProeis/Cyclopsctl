"""Tests for interrupt hardening: cancel-before-close, second SIGINT, retry path."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest
from cursor_sdk import ModelSelection, RunResult

from cyclopsctl import sdk_bridge
from cyclopsctl.interrupt import (
    RunInterruptController,
    RunInterruptedError,
    clear_desk_run_result_context,
    set_desk_run_result_context,
)
from cyclopsctl.loop import run_cycles
from cyclopsctl.runner import AgentRunError, RunFailureKind
from cyclopsctl.sdk_bridge import bridge_spawn_kwargs
from cyclopsctl.session import CycleSession
from tests.test_interrupt import (  # noqa: F401  (fixtures re-registered by import)
    _FakeAgent,
    _FakeRun,
    _config,
    _next_tasks,
    _reset_agent_counter,
    _router,
    project_tree,
)


class _CancellableRun:
    def __init__(self) -> None:
        self.id = "run-1"
        self.agent_id = "agent-1"
        self.cancelled = False
        self.release = threading.Event()

    def wait(self) -> RunResult:
        self.release.wait(timeout=5)
        return RunResult(
            id=self.id,
            agent_id=self.agent_id,
            status="error" if self.cancelled else "finished",
        )

    def cancel(self) -> None:
        self.cancelled = True
        self.release.set()


def test_first_stop_writes_desk_stopped_before_cleanup(tmp_path: Path, monkeypatch):
    calls: list[str] = []
    desk_dir = tmp_path / "desk"
    run_id = "abc123"

    def _write_once(*_args, **kwargs):
        calls.append("write_result_once")
        outcome = _args[2] if len(_args) > 2 else kwargs.get("outcome")
        assert outcome == "stopped"
        return True

    def _cancel_active_run(self) -> None:
        calls.append("cancel")

    monkeypatch.setattr(
        "cyclopsctl.desk_run.write_result_once",
        _write_once,
    )
    monkeypatch.setattr(
        CycleSession,
        "cancel_active_run",
        _cancel_active_run,
    )
    set_desk_run_result_context(desk_dir=desk_dir, run_id=run_id, tag="main", cycles_requested=3)
    try:
        controller = RunInterruptController(hard_exit_on_second_signal=False)
        controller.set_active_session(CycleSession(project_root=tmp_path, model=ModelSelection(id="x")))
        controller._on_sigint(2, None)
        assert calls == ["write_result_once", "cancel"]
    finally:
        clear_desk_run_result_context()


def test_second_sigint_does_not_write_desk_result_again(tmp_path: Path, monkeypatch):
    write_calls: list[tuple[str, str]] = []

    def _write_once(desk_dir, run_id, outcome, *_rest):
        write_calls.append((str(desk_dir), outcome))
        return len(write_calls) == 1

    monkeypatch.setattr("cyclopsctl.desk_run.write_result_once", _write_once)
    set_desk_run_result_context(desk_dir=tmp_path / "desk", run_id="run1")
    try:
        controller = RunInterruptController(
            hard_exit_on_second_signal=False,
            hard_exit_fn=lambda: None,
        )
        controller._on_sigint(2, None)
        controller._on_sigint(2, None)
        assert write_calls == [(str(tmp_path / "desk"), "stopped")]
    finally:
        clear_desk_run_result_context()


def test_request_stop_cancels_run_before_closing_agent(tmp_path: Path):
    run = _CancellableRun()
    order: list[str] = []

    class _Agent:
        agent_id = "agent-1"

        def send(self, _prompt: str):
            return run

        def close(self) -> None:
            order.append("close")

    original_cancel = run.cancel

    def _cancel() -> None:
        order.append("cancel")
        original_cancel()

    run.cancel = _cancel  # type: ignore[method-assign]
    session = CycleSession(
        project_root=tmp_path,
        model=ModelSelection(id="composer-2.5"),
        create_agent=lambda **_kw: _Agent(),
    )
    controller = RunInterruptController(hard_exit_on_second_signal=False)
    controller.set_active_session(session)

    result_box: dict[str, object] = {}

    def _worker() -> None:
        try:
            result_box["result"] = session.start_implementation("go")
        except BaseException as exc:  # noqa: BLE001
            result_box["error"] = exc

    thread = threading.Thread(target=_worker)
    thread.start()
    # wait until the run is registered as active
    for _ in range(200):
        if session._active_run is not None:
            break
        threading.Event().wait(0.01)
    controller.request_stop()
    thread.join(timeout=5)
    # cancel happens before close (close itself re-cancels idempotently)
    assert order[0] == "cancel"
    assert order[-1] == "close"
    assert run.cancelled
    assert controller.stop_requested


def test_second_sigint_invokes_hard_exit():
    calls: list[str] = []
    controller = RunInterruptController(hard_exit_fn=lambda: calls.append("hard"))
    controller._on_sigint(2, None)
    assert controller.stop_requested
    assert calls == []
    controller._on_sigint(2, None)
    assert calls == ["hard"]
    assert controller.signal_count == 2


def test_second_sigint_can_be_disabled():
    calls: list[str] = []
    controller = RunInterruptController(
        hard_exit_on_second_signal=False, hard_exit_fn=lambda: calls.append("hard")
    )
    controller._on_sigint(2, None)
    controller._on_sigint(2, None)
    assert calls == []


def test_bridge_spawn_kwargs_isolate_process_group(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sdk_bridge.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    # Own process group (Ctrl+C isolation) and own hidden console (an IDE
    # terminal freeze must not stall the agent tree).
    assert bridge_spawn_kwargs() == {"creationflags": 0x200 | 0x08000000}
    monkeypatch.setattr(sdk_bridge.sys, "platform", "linux")
    assert bridge_spawn_kwargs() == {"start_new_session": True}


def test_agent_error_after_stop_becomes_interrupted_not_retry(project_tree: Path):
    """An empty-detail drop caused by Ctrl+C must not spawn a fresh agent."""
    controller = RunInterruptController(hard_exit_on_second_signal=False)
    agents: list[_FakeAgent] = []

    class _StopMidRunAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)

            def _wait() -> RunResult:
                controller.request_stop()  # simulate Ctrl+C during the run
                return RunResult(id=run.id, agent_id=run.agent_id, status="error")

            run.wait = _wait
            return run

    def _factory(**kwargs) -> CycleSession:
        def _create(**_kw) -> _FakeAgent:
            agent = _StopMidRunAgent()
            agents.append(agent)
            return agent

        return CycleSession(project_root=project_tree, model=kwargs["model"], create_agent=_create)

    cfg = _config(project_tree, cycles=1)
    with pytest.raises(RunInterruptedError) as exc_info:
        run_cycles(
            cfg,
            get_next_task_fn=lambda _root, tag=None: _next_tasks(7)[0],
            router=_router(),
            session_factory=_factory,
            interrupt=controller,
        )
    assert exc_info.value.phase == "implementation"
    assert len(agents) == 1


def test_stop_requested_before_cycle_start_raises(project_tree: Path):
    controller = RunInterruptController(hard_exit_on_second_signal=False)
    controller.request_stop()
    cfg = _config(project_tree, cycles=1)
    agents: list[_FakeAgent] = []

    def _factory(**kwargs) -> CycleSession:
        def _create(**_kw) -> _FakeAgent:
            agent = _FakeAgent()
            agents.append(agent)
            return agent

        return CycleSession(project_root=project_tree, model=kwargs["model"], create_agent=_create)

    with pytest.raises(RunInterruptedError):
        run_cycles(
            cfg,
            get_next_task_fn=lambda _root, tag=None: _next_tasks(7)[0],
            router=_router(),
            session_factory=_factory,
            interrupt=controller,
        )
    assert agents == []


def test_interrupted_agent_error_is_not_transient():
    from cyclopsctl.runner import is_transient_agent_failure, should_continue_same_agent

    exc = AgentRunError(
        "cancelled", kind=RunFailureKind.RUN, exit_code=4, result_detail="interrupted", interrupted=True
    )
    assert not is_transient_agent_failure(exc)
    assert not should_continue_same_agent(exc)
    assert sys.platform  # silence unused import on non-win32
