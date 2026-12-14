"""Queue-over-history resume, unclean-exit recovery, blocked-frontier stop,
tool-aware idle budget, and budget-derived bridge timeout."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest
from cursor_sdk import RunResult

from cyclopsctl.config import build_run_config
from cyclopsctl.history import (
    RunHistory,
    drop_completed_task_id,
    read_history,
    reconcile_history_with_queue,
    write_history,
)
from cyclopsctl.loop import _resolve_runnable_task, run_cycles
from cyclopsctl.logging import CycleLogger
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.runner import (
    AgentRunError,
    RunFailureKind,
    SendRunResult,
    _ActivityClock,
    classify_tool_call_event,
    send_and_wait,
)
from cyclopsctl.budget import RunBudget
from cyclopsctl.session import CycleSession
from cyclopsctl.state import (
    RunState,
    RunStateStatus,
    RunStateTracker,
    process_is_alive,
    read_state,
    recover_stale_running_state,
    write_state,
)
from cyclopsctl.task_selection import (
    TaskQueueBlockedError,
    handover_selection_fallback_reason,
    task_status_is_runnable,
)
from cyclopsctl.tasks.cli import get_task_by_id
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult
from tests.conftest import seed_native_tasks


# --- fixtures ----------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\nImplement task 8.\n", encoding="utf-8"
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 8, "complexityScore": 5}]}', encoding="utf-8"
    )
    seed_native_tasks(root, task_ids=(8, 9, 10))
    return root.resolve()


def _config(root: Path, **extra):
    return build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            **extra,
        }
    )


def _router() -> ModelRouter:
    from cursor_sdk import ModelSelection

    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={8: 5}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def _task(task_id: int, status: str = "pending") -> NextTaskResult:
    return NextTaskResult(
        task_id=str(task_id),
        title=f"Task {task_id}",
        status=status,
        priority="high",
        complexity=5,
        tag="master",
    )


def _next_from_ids(task_ids: list[int]):
    def get_next(_root: Path, tag: str | None = None, exclude_task_ids=None):
        excluded = set(exclude_task_ids or ())
        for task_id in task_ids:
            if task_id not in excluded:
                return NextTaskLookup.from_task(_task(task_id))
        return NextTaskLookup.empty(tag="master")

    return get_next


class _FakeAgent:
    def __init__(self) -> None:
        self.agent_id = "agent-1"

    def close(self) -> None:
        pass


def _session_factory(
    root: Path,
    *,
    impl_error: AgentRunError | None = None,
    update_error: AgentRunError | None = None,
    on_implementation=None,
):
    class _Session(CycleSession):
        def start_implementation(self, prompt: str) -> SendRunResult:
            self._agent = _FakeAgent()
            if on_implementation is not None:
                on_implementation()
            if impl_error is not None:
                raise impl_error
            self.implementation = SendRunResult(
                agent_id="agent-1", run_id="run-1", status="finished"
            )
            return self.implementation

        def run_update(self, prompt: str) -> SendRunResult:
            if update_error is not None:
                raise update_error
            self.update = SendRunResult(agent_id="agent-1", run_id="run-2", status="finished")
            return self.update

        def run_followup(self, prompt: str, *, phase: str = "followup") -> SendRunResult:
            return SendRunResult(agent_id="agent-1", run_id="run-3", status="finished")

    return lambda **kwargs: _Session(project_root=root, model=kwargs["model"])


def _history(ids: list[int], *, tag: str | None) -> RunHistory:
    return RunHistory(
        completed_cycle_task_ids=ids,
        last_handover_task_id=None,
        last_handover_content_hash=None,
        last_run_at="",
        bootstrap_complete=True,
        project_root="",
        tag=tag,
    )


def _status(root: Path, task_id: int) -> str | None:
    lookup = get_task_by_id(root, str(task_id), tag="master")
    assert lookup.task is not None
    return lookup.task.status


# --- history reconciliation ----------------------------------------------------


def test_reconcile_intersects_with_done_ids_and_stamps_tag(tmp_path: Path):
    path = tmp_path / "run-history.json"
    write_history(path, _history([1, 2, 3, 12, 13], tag=None))

    result = reconcile_history_with_queue(
        path, tag="prd-15", task_is_done=lambda task_id: task_id in {1, 2, 3}
    )

    assert result is not None
    assert result.kept_ids == (1, 2, 3)
    assert result.dropped_ids == (12, 13)
    assert result.rewritten is True
    stored = read_history(path).history
    assert stored is not None
    assert stored.completed_cycle_task_ids == [1, 2, 3]
    assert stored.tag == "prd-15"


def test_reconcile_clears_record_from_another_phase(tmp_path: Path):
    path = tmp_path / "run-history.json"
    write_history(path, _history([1, 2, 27], tag="prd-12"))

    result = reconcile_history_with_queue(path, tag="prd-15", task_is_done=lambda _id: True)

    assert result is not None
    assert result.kept_ids == ()
    assert result.dropped_ids == (1, 2, 27)
    stored = read_history(path).history
    assert stored is not None
    assert stored.completed_cycle_task_ids == []
    assert stored.tag == "prd-15"


def test_reconcile_leaves_file_alone_when_queue_unavailable(tmp_path: Path):
    path = tmp_path / "run-history.json"
    write_history(path, _history([1, 2], tag="prd-15"))
    before = path.read_text(encoding="utf-8")

    result = reconcile_history_with_queue(path, tag="prd-15", task_is_done=lambda _id: None)

    assert result is None
    assert path.read_text(encoding="utf-8") == before


def test_reconcile_no_rewrite_when_already_consistent(tmp_path: Path):
    path = tmp_path / "run-history.json"
    write_history(path, _history([1, 2], tag="prd-15"))
    before = path.stat().st_mtime_ns
    payload_before = path.read_text(encoding="utf-8")

    result = reconcile_history_with_queue(path, tag="prd-15", task_is_done=lambda _id: True)

    assert result is not None and result.changed is False
    assert path.read_text(encoding="utf-8") == payload_before
    assert path.stat().st_mtime_ns == before


def test_reconcile_missing_file_returns_none(tmp_path: Path):
    assert (
        reconcile_history_with_queue(tmp_path / "nope.json", tag="x", task_is_done=lambda _: True)
        is None
    )
    assert reconcile_history_with_queue(None, tag="x", task_is_done=lambda _: True) is None


def test_drop_completed_task_id(tmp_path: Path):
    path = tmp_path / "run-history.json"
    write_history(path, _history([5, 6, 7], tag="t"))

    assert drop_completed_task_id(path, 6) is True
    assert drop_completed_task_id(path, 6) is False
    stored = read_history(path).history
    assert stored is not None
    assert stored.completed_cycle_task_ids == [5, 7]
    assert stored.tag == "t"


# --- resume skip trusts the store ------------------------------------------------


def test_resolve_runnable_task_runs_when_store_disagrees_and_drops_id(repo: Path, caplog):
    history_path = repo / ".cyclopsctl" / "run-history.json"
    write_history(history_path, _history([8, 9], tag="master"))
    cfg = _config(repo, resume=True, history_file=history_path)
    completed = {8, 9}

    with caplog.at_level("WARNING"):
        lookup, skipped, dropped = _resolve_runnable_task(
            cfg,
            resolve_selected=_next_from_ids([8, 9, 10]),
            completed_task_ids=completed,
            resume_exclude=set(),
            task_is_done=lambda task_id: task_id == 8,
            log=CycleLogger(),
            cycle_number=1,
        )

    assert [item.task_id for item in skipped] == [8]
    assert dropped == [9]
    assert lookup.task is not None and lookup.task.numeric_id == 9
    assert completed == {8}
    stored = read_history(history_path).history
    assert stored is not None and stored.completed_cycle_task_ids == [8]
    assert "dropping the stale id" in caplog.text


def test_resolve_runnable_task_never_skips_when_store_unreadable(repo: Path):
    cfg = _config(repo, resume=True)

    lookup, skipped, dropped = _resolve_runnable_task(
        cfg,
        resolve_selected=_next_from_ids([8]),
        completed_task_ids={8},
        resume_exclude=set(),
        task_is_done=lambda _id: None,
        log=CycleLogger(),
        cycle_number=1,
    )

    assert skipped == []
    assert dropped == [8]
    assert lookup.task is not None and lookup.task.numeric_id == 8


# --- in-progress marking and crash continuation -----------------------------------


def test_cycle_marks_task_in_progress_then_done(repo: Path):
    cfg = _config(repo)
    seen: list[str | None] = []

    result = run_cycles(
        cfg,
        get_next_task_fn=_next_from_ids([8, 9]),
        list_pending_tasks_fn=lambda _root, tag=None: [],
        router=_router(),
        session_factory=_session_factory(
            repo, on_implementation=lambda: seen.append(_status(repo, 8))
        ),
    )

    assert result.completed_cycles == 1
    assert seen == ["in-progress"]
    assert _status(repo, 8) == "done"


def test_failed_implementation_leaves_task_in_progress_for_next_launch(repo: Path):
    cfg = _config(repo, retry_on="off")
    failure = AgentRunError(
        "boom",
        kind=RunFailureKind.RUN,
        exit_code=2,
        result_detail="agent reported a failure",
        phase="implementation",
    )

    with pytest.raises(AgentRunError):
        run_cycles(
            cfg,
            get_next_task_fn=_next_from_ids([8, 9]),
            list_pending_tasks_fn=lambda _root, tag=None: [],
            router=_router(),
            session_factory=_session_factory(repo, impl_error=failure),
        )

    assert _status(repo, 8) == "in-progress"
    # The handover still names task 8 and the store says in-progress: the
    # next launch continues it with the real handover, not the fallback prompt.
    assert (
        handover_selection_fallback_reason(
            _config(repo, task_source="handover"),
            tag="master",
            allow_missing_handover=False,
            get_task_by_id_fn=get_task_by_id,
        )
        is None
    )
    # ``tasks next`` prefers the in-progress task.
    from cyclopsctl.tasks.cli import get_next_task

    lookup = get_next_task(repo, tag="master")
    assert lookup.task is not None and lookup.task.numeric_id == 8


def test_task_status_is_runnable():
    assert task_status_is_runnable("pending")
    assert task_status_is_runnable("in-progress")
    assert not task_status_is_runnable("done")
    assert not task_status_is_runnable("blocked")
    assert not task_status_is_runnable(None)


# --- unclean exit recovery -----------------------------------------------------


def _running_state(pid: int | None, *, tag: str | None = "master") -> RunState:
    return RunState(
        cycle_number=3,
        total_cycles=10,
        phase="implementation",
        task_id=12,
        task_title="Task 12",
        agent_id="agent-x",
        run_id="run-x",
        last_event="cycle started",
        status=RunStateStatus.RUNNING,
        updated_at="2026-09-01T00:00:00+00:00",
        project_root="/repo",
        pid=pid,
        tag=tag,
    )


def test_run_state_round_trips_pid_and_tag():
    state = _running_state(4242)
    parsed = RunState.from_dict(json.loads(json.dumps(state.to_dict())))
    assert parsed.pid == 4242
    assert parsed.tag == "master"
    # Older files without the fields still parse.
    legacy = {k: v for k, v in state.to_dict().items() if k not in {"pid", "tag"}}
    assert RunState.from_dict(legacy).pid is None


def test_recover_stale_running_state_marks_interrupted(tmp_path: Path):
    path = tmp_path / "state.json"
    write_state(path, _running_state(4242))

    recovery = recover_stale_running_state(path, is_alive=lambda _pid: False)

    assert recovery is not None
    assert recovery.previous.status is RunStateStatus.RUNNING
    stored = read_state(path).state
    assert stored is not None
    assert stored.status is RunStateStatus.INTERRUPTED
    assert stored.task_id == 12
    assert "process 4242 is gone" in stored.last_event
    assert "implementation" in stored.last_event


def test_recover_stale_running_state_leaves_live_process_alone(tmp_path: Path):
    path = tmp_path / "state.json"
    write_state(path, _running_state(4242))

    assert recover_stale_running_state(path, is_alive=lambda _pid: True) is None
    stored = read_state(path).state
    assert stored is not None and stored.status is RunStateStatus.RUNNING


def test_recover_stale_running_state_treats_missing_pid_as_stale(tmp_path: Path):
    path = tmp_path / "state.json"
    write_state(path, _running_state(None))

    recovery = recover_stale_running_state(path, is_alive=lambda _pid: True)

    assert recovery is not None
    assert "no process id recorded" in recovery.recovered.last_event


def test_recover_stale_running_state_ignores_non_running(tmp_path: Path):
    path = tmp_path / "state.json"
    tracker = RunStateTracker(path, project_root=tmp_path, tag="master")
    tracker.persist(cycle_number=1, total_cycles=1, phase="idle", last_event="x")
    tracker.mark_interrupted(cycle_number=1, phase="idle")

    assert recover_stale_running_state(path, is_alive=lambda _pid: False) is None
    assert recover_stale_running_state(tmp_path / "missing.json") is None


def test_tracker_records_pid_and_tag(tmp_path: Path):
    path = tmp_path / "state.json"
    tracker = RunStateTracker(path, project_root=tmp_path, tag="prd-15")
    tracker.persist(cycle_number=1, total_cycles=2, phase="idle", last_event="x")

    stored = read_state(path).state
    assert stored is not None
    assert stored.pid == os.getpid()
    assert stored.tag == "prd-15"


def test_process_is_alive_current_process_and_bogus_pid():
    assert process_is_alive(os.getpid()) is True
    assert process_is_alive(0) is False
    assert process_is_alive(-1) is False


def test_run_cycles_recovers_running_state_from_dead_process(repo: Path, caplog):
    cfg = _config(repo)
    state_path = cfg.state_file
    assert state_path is not None
    write_state(state_path, _running_state(None))

    with caplog.at_level("WARNING"):
        result = run_cycles(
            cfg,
            get_next_task_fn=lambda _root, tag=None, exclude_task_ids=None: NextTaskLookup.empty(
                tag="master"
            ),
            list_pending_tasks_fn=lambda _root, tag=None: [],
            router=_router(),
            session_factory=_session_factory(repo),
        )

    assert result.empty_queue is True
    assert "recorded as interrupted" in caplog.text
    assert "previous_task_id=12" in caplog.text


# --- blocked frontier is not "complete" ---------------------------------------------


def test_blocked_dependencies_without_resume_stop_with_error(repo: Path):
    cfg = _config(repo)
    empty = NextTaskLookup.empty(
        tag="master",
        reason="2 blocked by unsatisfied dependencies (task 9 waits on 8)",
        blocked_task_ids=(9, 10),
    )
    state_path = cfg.state_file
    assert state_path is not None

    with pytest.raises(TaskQueueBlockedError) as exc_info:
        run_cycles(
            cfg,
            get_next_task_fn=lambda _root, tag=None, exclude_task_ids=None: empty,
            list_pending_tasks_fn=lambda _root, tag=None: [_task(9), _task(10)],
            router=_router(),
            session_factory=_session_factory(repo),
        )

    err = exc_info.value
    assert err.pending_ids == (9, 10)
    assert err.blocked_ids == (9, 10)
    assert err.excluded_ids == ()
    assert "waits on 8" in str(err)
    assert state_path.is_file()  # not cleared as a completed run


def test_parked_statuses_do_not_count_as_pending_work(repo: Path):
    cfg = _config(repo)

    result = run_cycles(
        cfg,
        get_next_task_fn=lambda _root, tag=None, exclude_task_ids=None: NextTaskLookup.empty(
            tag="master"
        ),
        list_pending_tasks_fn=lambda _root, tag=None: [_task(9, "deferred"), _task(10, "blocked")],
        router=_router(),
        session_factory=_session_factory(repo),
    )

    assert result.empty_queue is True


def test_next_handover_never_reports_queue_complete_while_work_remains(repo: Path):
    """After a cycle, ``# Task ID: 0`` is refused when runnable tasks remain."""
    cfg = _config(repo)
    calls = {"n": 0}

    def get_next(_root: Path, tag: str | None = None, exclude_task_ids=None):
        calls["n"] += 1
        excluded = set(exclude_task_ids or ())
        if 8 not in excluded:
            return NextTaskLookup.from_task(_task(8))
        return NextTaskLookup.empty(tag="master", blocked_task_ids=(9,))

    with pytest.raises(TaskQueueBlockedError) as exc_info:
        run_cycles(
            cfg,
            get_next_task_fn=get_next,
            list_pending_tasks_fn=lambda _root, tag=None: [_task(9)],
            router=_router(),
            session_factory=_session_factory(repo),
        )

    assert exc_info.value.pending_ids == (9,)
    assert _status(repo, 8) == "done"  # the finished task was still recorded
    handover = (repo / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 0" in handover  # written, but not accepted as completion


# --- update-phase budget breach degrades to bookkeeping -------------------------------


def test_update_budget_breach_finishes_bookkeeping(repo: Path, caplog):
    cfg = _config(repo)
    breach = AgentRunError(
        "update run cancelled",
        kind=RunFailureKind.RUN,
        exit_code=2,
        agent_id="agent-1",
        run_id="run-2",
        result_detail="time budget exceeded: update phase ran longer than 20 min",
        phase="update",
        budget_exceeded=True,
    )

    with caplog.at_level("WARNING"):
        result = run_cycles(
            cfg,
            get_next_task_fn=_next_from_ids([8, 9]),
            list_pending_tasks_fn=lambda _root, tag=None: [],
            router=_router(),
            session_factory=_session_factory(repo, update_error=breach),
        )

    assert result.completed_cycles == 1
    assert result.outcomes[0].task_id == 8
    assert _status(repo, 8) == "done"
    assert "# Task ID: 9" in (repo / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "finishing the bookkeeping itself" in caplog.text
    facts = (repo / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "update phase was cancelled" in facts


def test_update_infrastructure_run_error_finishes_bookkeeping(repo: Path, caplog):
    """The Sep 30 failure: the backend refused the update run ("Authentication error")
    after a finished implementation. Bookkeeping is done by cyclopsctl, the run continues."""
    cfg = _config(repo)
    refused = AgentRunError(
        "update run failed: agent=agent-1 run=run-2 (bridge: Authentication error ...)",
        kind=RunFailureKind.RUN,
        exit_code=2,
        agent_id="agent-1",
        run_id="run-2",
        phase="update",
        same_agent_continued=True,
        bridge_error_code="Authentication error If you are logged in, try logging out and back in.",
        run_duration_seconds=0.5,
        activity_seen=False,
    )
    refused.instant_retries = 3

    with caplog.at_level("WARNING"):
        result = run_cycles(
            cfg,
            get_next_task_fn=_next_from_ids([8, 9]),
            list_pending_tasks_fn=lambda _root, tag=None: [],
            router=_router(),
            session_factory=_session_factory(repo, update_error=refused),
        )

    assert result.completed_cycles == 1
    assert _status(repo, 8) == "done"
    assert "# Task ID: 9" in (repo / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "Update phase run failed before finishing" in caplog.text
    assert "Authentication error" in caplog.text
    facts = (repo / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "update-phase agent run failed" in facts
    assert "Authentication error" in facts


def test_update_run_error_with_sdk_detail_is_not_degraded(repo: Path):
    """A failure the SDK explains is a real agent failure, not bookkeeping to absorb."""
    cfg = _config(repo, retry_on="off")
    explained = AgentRunError(
        "update run failed: billing",
        kind=RunFailureKind.RUN,
        exit_code=2,
        result_detail="Your credits are exhausted",
        phase="update",
    )
    with pytest.raises(AgentRunError):
        run_cycles(
            cfg,
            get_next_task_fn=_next_from_ids([8, 9]),
            list_pending_tasks_fn=lambda _root, tag=None: [],
            router=_router(),
            session_factory=_session_factory(repo, update_error=explained),
        )
    assert _status(repo, 8) == "in-progress"


def test_update_interrupt_is_not_degraded(repo: Path):
    cfg = _config(repo, retry_on="off")
    interrupted = AgentRunError(
        "update run cancelled",
        kind=RunFailureKind.RUN,
        exit_code=2,
        result_detail="interrupted by operator during the update phase",
        phase="update",
        budget_exceeded=False,
        interrupted=True,
    )
    from cyclopsctl.interrupt import RunInterruptedError

    with pytest.raises(RunInterruptedError):
        run_cycles(
            cfg,
            get_next_task_fn=_next_from_ids([8, 9]),
            list_pending_tasks_fn=lambda _root, tag=None: [],
            router=_router(),
            session_factory=_session_factory(repo, update_error=interrupted),
        )

    assert _status(repo, 8) == "in-progress"


# --- tool-aware idle budget -------------------------------------------------------------


def test_classify_tool_call_event():
    assert classify_tool_call_event({"type": "tool_call", "name": "Shell", "status": "running"}) == (
        "started"
    )
    assert classify_tool_call_event({"type": "tool_call", "name": "Shell", "status": "completed"}) == (
        "completed"
    )
    assert classify_tool_call_event({"type": "tool_call", "name": "Shell"}) == "started"
    assert classify_tool_call_event({"type": "assistant", "message": {}}) is None

    class _Update:
        def __init__(self, kind: str) -> None:
            self.type = kind
            self.tool_call = {"name": "Shell"}

    class _Event:
        def __init__(self, kind: str) -> None:
            self.interaction_update = _Update(kind)

    assert classify_tool_call_event(_Event("tool-call-started")) == "started"
    assert classify_tool_call_event(_Event("partial-tool-call")) == "started"
    assert classify_tool_call_event(_Event("tool-call-completed")) == "completed"
    assert classify_tool_call_event(_Event("text-delta")) is None


def test_activity_clock_suspends_idle_while_tool_call_open():
    clock = _ActivityClock()
    clock.observe({"type": "tool_call", "name": "Shell", "status": "running"})
    assert clock.tool_in_flight is True
    time.sleep(0.02)
    assert clock.idle_seconds() == 0.0

    clock.observe({"type": "tool_call", "name": "Shell", "status": "completed"})
    assert clock.tool_in_flight is False
    time.sleep(0.02)
    assert clock.idle_seconds() > 0.0

    clock.observe({"type": "tool_call", "name": "Shell", "status": "running"})
    clock.observe({"type": "thinking", "text": "..."})
    assert clock.tool_in_flight is False


class _BlockingRun:
    def __init__(self, events: list[dict]) -> None:
        self.id = "run-1"
        self.cancelled = threading.Event()
        self._events = events

    def stream(self):
        yield from self._events

    def wait(self) -> RunResult:
        while not self.cancelled.is_set():
            time.sleep(0.01)
        return RunResult(id=self.id, agent_id="agent-1", status="error", result="")

    def cancel(self) -> None:
        self.cancelled.set()


class _Agent:
    agent_id = "agent-1"

    def __init__(self, run) -> None:
        self._run = run

    def send(self, _prompt: str):
        return self._run

    def close(self) -> None:
        pass


def test_watchdog_idle_does_not_fire_during_long_tool_call(monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _BlockingRun([{"type": "tool_call", "name": "Shell", "status": "running", "command": "cargo test"}])
    budget = RunBudget(phase="implementation", deadline_seconds=0.3, idle_seconds=0.05)

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(_Agent(run), "go", phase="implementation", budget=budget)

    detail = exc_info.value.result_detail or ""
    assert "time budget exceeded" in detail
    assert "idle" not in detail


def test_watchdog_idle_fires_after_tool_call_completes(monkeypatch):
    monkeypatch.setattr("cyclopsctl.runner.BUDGET_POLL_SECONDS", 0.02)
    run = _BlockingRun(
        [
            {"type": "tool_call", "name": "Shell", "status": "running"},
            {"type": "tool_call", "name": "Shell", "status": "completed"},
        ]
    )
    budget = RunBudget(phase="implementation", deadline_seconds=5.0, idle_seconds=0.05)

    with pytest.raises(AgentRunError) as exc_info:
        send_and_wait(_Agent(run), "go", phase="implementation", budget=budget)

    assert "idle budget exceeded" in (exc_info.value.result_detail or "")


# --- bridge timeout floor ----------------------------------------------------------------


def test_bridge_timeout_floor_from_budget():
    from cyclopsctl import sdk_bridge

    assert sdk_bridge.bridge_timeout_floor_from_budget((None, None)) is None
    assert sdk_bridge.bridge_timeout_floor_from_budget((120, 20), margin_seconds=900) == 120 * 60 + 900
    assert sdk_bridge.bridge_timeout_floor_from_budget((None, 20), margin_seconds=0) == 1200.0


def test_resolve_bridge_client_timeout_honors_floor_and_env():
    from cyclopsctl import sdk_bridge

    sdk_bridge.configure_bridge_timeout_floor(10_000.0)
    assert sdk_bridge.resolve_bridge_client_timeout(env={}) == 10_000.0
    # Explicit env still wins, including disabling.
    assert sdk_bridge.resolve_bridge_client_timeout(env={"CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS": "60"}) == 60.0
    assert sdk_bridge.resolve_bridge_client_timeout(env={"CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS": "0"}) is None
    # A floor below the default does not lower the default.
    sdk_bridge.configure_bridge_timeout_floor(100.0)
    assert sdk_bridge.resolve_bridge_client_timeout(env={}) == sdk_bridge.DEFAULT_BRIDGE_TIMEOUT_SECONDS


# --- launch resume inference ----------------------------------------------------------------


def test_history_resume_applies_requires_matching_tag():
    from cyclopsctl.history import StartupResolution
    from cyclopsctl.launcher import history_resume_applies

    def startup(tag: str | None, resumed: bool = True) -> StartupResolution:
        return StartupResolution(
            use_first_prompt_for_cycle_one=False,
            resumed=resumed,
            history=_history([1, 2], tag=tag),
            history_path=None,
        )

    assert history_resume_applies(startup("prd-15"), "prd-15") is True
    assert history_resume_applies(startup("prd-12"), "prd-15") is False
    assert history_resume_applies(startup(None), "prd-15") is False  # untagged legacy
    assert history_resume_applies(startup("prd-15"), None) is True
    assert history_resume_applies(startup("prd-15", resumed=False), "prd-15") is False


# --- stale update prompt that runs tests ------------------------------------------------------


def test_update_prompt_runs_tests_detects_checklist_item():
    from cyclopsctl.workflow_gen import update_prompt_runs_tests, workflow_file_staleness_reasons

    stale = (
        "# Update\n\n```bash\ncyclopsctl tasks set-status --id=1 --status=done\n```\n\n"
        "## Final checks\n- [ ] `cargo test` passes\n"
    )
    assert update_prompt_runs_tests(stale) is True
    reasons = workflow_file_staleness_reasons(stale, "update-handover-prompt.md")
    assert any("update phase" in reason for reason in reasons)

    fresh = (
        "# Update\n\n## Cyclopsctl owns status and commits\n"
        "- **Do not** run `cyclopsctl tasks set-status`.\n"
        "- **Do not** run `git commit`.\n\n"
        "**Do not re-run the test suite in this phase**\n\n"
        "Edit `ai-context/topics/<id>.md` when the handover says to.\n"
        "Append one entry to `CHANGELOG.md`.\n"
        "Update `README.md` only when user-facing behavior changed.\n"
        "- [ ] `cargo test` was **not** re-run in this phase\n"
    )
    assert update_prompt_runs_tests(fresh) is False
    assert workflow_file_staleness_reasons(fresh, "update-handover-prompt.md") == ()
