"""Tests for the interactive pipeline desk session."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cyclopsctl.desk import run_desk
from cyclopsctl.desk_queue import QueueFile, Row, load_queue, save_queue
from cyclopsctl.desk_run import run_lock_anchor, stop_request_path, write_result_once
from cyclopsctl.desk_session import DeskSession, run_interactive_desk
from cyclopsctl.desk_tui import DeskTUI
from cyclopsctl.tasks.lock import release_lock, try_lock


def _row(
    row_id: str,
    status: str = "queued",
    *,
    cycles: int | str = 1,
    run_id: str | None = None,
    tag: str = "phase",
) -> Row:
    return Row(
        id=row_id,
        kind="orchestrator",
        status=status,  # type: ignore[arg-type]
        title=row_id,
        prd="docs/prd.md",
        tag=tag,
        composer_tier="standard",
        grok_tier="fast",
        fable_enabled=False,
        cycles=cycles,  # type: ignore[arg-type]
        run_id=run_id,
    )


class _Proc:
    def __init__(self, code: int | None) -> None:
        self._code = code
        self.pid = 42

    def poll(self) -> int | None:
        return self._code


def _session(root: Path, popen) -> DeskSession:
    desk_dir = root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True, exist_ok=True)
    return DeskSession(
        root,
        desk_dir,
        popen=popen,
        task_reader=lambda _tag: [],
        sleep_fn=lambda _seconds: None,
    )


def test_add_and_delete_round_trip(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    session.enqueue_add(_row("row-a"))
    session.tick()
    queue = load_queue(session.desk_dir)
    assert [row.id for row in queue.rows] == ["row-a"]

    session.enqueue_delete("row-a")
    session.tick()
    assert load_queue(session.desk_dir).rows == []


def test_delete_refuses_running_row(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(session.desk_dir, QueueFile(rows=[_row("row-a", "running", run_id="run-1")]))
    session.enqueue_delete("row-a")
    session.tick()
    assert [row.id for row in load_queue(session.desk_dir).rows] == ["row-a"]


def test_start_spawns_setup_then_run(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def popen(command, **_kwargs):
        calls.append(list(command))
        setup = "cyclopsctl.desk_setup" in command
        return _Proc(0 if setup else None)

    session = _session(tmp_path, popen)
    save_queue(session.desk_dir, QueueFile(rows=[_row("row-a")]))
    session.enqueue_start_all()
    session.tick()

    queue = load_queue(session.desk_dir)
    assert queue.pipeline == ["row-a"]
    assert queue.rows[0].status == "running"
    assert queue.rows[0].run_id
    assert queue.rows[0].last_event == "run started; 1 cycles"
    assert len(calls) == 2
    assert "cyclopsctl.desk_setup" in calls[0]
    assert calls[0][calls[0].index("--row-id") + 1] == "row-a"
    assert calls[1][1:4] == ["-m", "cyclopsctl", "run"]
    assert "--no-fable" in calls[1]
    assert "--resume" in calls[1]


def test_setup_failure_marks_row_failed(tmp_path: Path) -> None:
    def popen(command, **_kwargs):
        return _Proc(1)

    session = _session(tmp_path, popen)
    save_queue(session.desk_dir, QueueFile(rows=[_row("row-a")]))
    session.enqueue_start_all()
    session.tick()
    queue = load_queue(session.desk_dir)
    assert queue.rows[0].status == "failed"
    assert queue.rows[0].last_event == "setup failed (1)"
    assert queue.pipeline == []


def test_stop_writes_stop_file_and_clears_pipeline(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(
        session.desk_dir,
        QueueFile(pipeline=["row-a"], rows=[_row("row-a", "running", run_id="run-9")]),
    )
    session.enqueue_stop("run-9")
    session.tick()
    queue = load_queue(session.desk_dir)
    assert queue.pipeline == []
    assert stop_request_path(session.desk_dir, "run-9").is_file()


def test_start_all_continues_failed_rows_in_order(tmp_path: Path) -> None:
    def popen(command, **_kwargs):
        setup = "cyclopsctl.desk_setup" in command
        return _Proc(0 if setup else None)

    session = _session(tmp_path, popen)
    rows = [
        _row("row-a", "failed"),
        _row("row-b"),
        _row("row-c", "failed", run_id="run-kept"),
    ]
    for row in rows:
        row.fable_enabled = True
    save_queue(session.desk_dir, QueueFile(rows=rows))
    session.set_batch_advanced_model("grok")
    session.enqueue_start_all()
    session.tick()
    queue = load_queue(session.desk_dir)
    assert queue.pipeline == ["row-a", "row-b", "row-c"]
    by_id = {row.id: row for row in queue.rows}
    assert by_id["row-a"].fable_enabled is False
    assert by_id["row-b"].fable_enabled is False
    assert by_id["row-c"].fable_enabled is False
    assert by_id["row-c"].restarts_used == 0
    text = (tmp_path / "cyclopsctl.toml").read_text(encoding="utf-8")
    assert 'advanced_model = "grok"' in text


def test_second_start_while_running_is_ignored(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(
        session.desk_dir,
        QueueFile(
            pipeline=["row-a"],
            rows=[_row("row-a", "running", run_id="run-1"), _row("row-b")],
        ),
    )
    session.enqueue_start_all()
    session.tick()
    queue = load_queue(session.desk_dir)
    assert queue.pipeline == ["row-a"]
    assert queue.rows[1].status == "queued"


def test_run_desk_without_stop_opens_interactive_tui(tmp_path: Path, monkeypatch) -> None:
    opened: list[Path] = []

    def _open(project_root: Path, desk_dir: Path) -> None:
        opened.append(project_root)

    monkeypatch.setattr("cyclopsctl.desk_session.run_interactive_desk", _open)
    monkeypatch.setattr("cyclopsctl.desk.stub_run_adoption", MagicMock())
    code = run_desk(tmp_path)
    assert code == 0
    assert opened == [tmp_path.resolve()]


def test_run_desk_with_stop_does_not_open_interactive_tui(tmp_path: Path, monkeypatch) -> None:
    opened: list[Path] = []
    monkeypatch.setattr(
        "cyclopsctl.desk_session.run_interactive_desk",
        lambda *_args, **_kwargs: opened.append(tmp_path),
    )
    monkeypatch.setattr("cyclopsctl.desk.stub_run_adoption", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_supervision", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_tui", MagicMock())
    stop = threading.Event()
    stop.set()
    assert run_desk(tmp_path, stop_event=stop) == 0
    assert opened == []


def _hold_run_lock(desk_dir: Path, run_id: str) -> tuple[threading.Event, threading.Thread]:
    anchor = run_lock_anchor(desk_dir, run_id)
    ready = threading.Event()
    stop = threading.Event()

    def _holder() -> None:
        if not try_lock(anchor):
            return
        ready.set()
        stop.wait()
        release_lock(anchor)

    thread = threading.Thread(target=_holder, name=f"hold-{run_id[:8]}")
    thread.start()
    if not ready.wait(timeout=10):
        pytest.fail("background thread did not acquire the run lock")
    return stop, thread


def _release_holder(stop: threading.Event, thread: threading.Thread) -> None:
    stop.set()
    thread.join(timeout=10)
    if thread.is_alive():
        pytest.fail("background lock holder did not exit")


def _write_launch(desk_dir: Path, run_id: str) -> None:
    runs = desk_dir / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "argv": ["run", "--cycles", "3", "--tag", "phase-9", "--fresh", "--task-id", "3"],
        "cwd": str(desk_dir),
        "tag": "phase-9",
        "cycles_requested": 3,
        "done_at_start": 0,
    }
    (runs / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")


def test_tick_picks_up_a_launch_started_after_the_desk(tmp_path: Path) -> None:
    popen = MagicMock()
    session = _session(tmp_path, popen)
    run_id = "a" * 32
    _write_launch(session.desk_dir, run_id)
    stop, holder = _hold_run_lock(session.desk_dir, run_id)
    try:
        session.tick()
        queue = load_queue(session.desk_dir)
        assert [run.run_id for run in queue.manual_runs] == [run_id]
        assert queue.manual_runs[0].status == "running"
        assert queue.manual_runs[0].tag == "phase-9"
        assert run_id in session._lock_watches
        assert session.busy_message() == f"checkout is busy: phase-9 ({run_id[:8]})"
    finally:
        _release_holder(stop, holder)

    write_result_once(
        session.desk_dir,
        run_id,
        "completed",
        0,
        1,
        3,
        "phase-9",
        4,
        "",
        "",
    )
    session.tick()
    finished = load_queue(session.desk_dir).manual_runs[0]
    assert finished.status == "completed"
    popen.assert_not_called()


def test_tick_restarts_a_launch_that_dies_without_a_result(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def popen(command, **_kwargs):
        calls.append(list(command))
        return _Proc(None)

    session = _session(tmp_path, popen)
    run_id = "b" * 32
    _write_launch(session.desk_dir, run_id)
    stop, holder = _hold_run_lock(session.desk_dir, run_id)
    try:
        session.tick()
    finally:
        _release_holder(stop, holder)

    session.tick()
    assert calls
    spawned = calls[0]
    assert "--resume" in spawned
    assert "--fresh" not in spawned
    assert "--task-id" not in spawned
    assert load_queue(session.desk_dir).manual_runs[0].status == "running"
    assert load_queue(session.desk_dir).manual_runs[0].run_id != run_id


def test_compose_update_phase_message_lists_topic_ids() -> None:
    from cyclopsctl.loop import compose_update_phase_message

    message = compose_update_phase_message(
        "# Update\n\nBookkeeping.\n",
        ["desk", "phases"],
    )
    assert "## Topics for this task" in message
    assert "desk, phases" in message
    assert "Bookkeeping." in message


def test_compose_update_phase_message_when_no_topics_attached() -> None:
    from cyclopsctl.loop import compose_update_phase_message

    message = compose_update_phase_message("# Update\n", None)
    assert "No topic was attached. You may create at most one new topic." in message


def test_interactive_desk_draws_in_normal_buffer(tmp_path: Path, monkeypatch) -> None:
    seen: dict[str, object] = {}

    def fake_run_live(self: DeskTUI, stop_event=None, *, screen: bool = True) -> None:
        seen["screen"] = screen
        seen["callbacks"] = self._callbacks

    monkeypatch.setattr("cyclopsctl.desk_session._prepare_console", lambda _root: None)
    monkeypatch.setattr(DeskTUI, "run_live", fake_run_live)
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    run_interactive_desk(tmp_path, desk_dir)
    assert seen["screen"] is False
    assert seen["callbacks"].start_all_queued is not None


def test_default_task_reader_falls_back_to_current_tag_when_tag_blank(
    tmp_path: Path,
) -> None:
    from cyclopsctl.desk_session import _default_task_reader
    from cyclopsctl.tasks.store import TaskStore, save_tag_tasks

    tasks_path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(
        tasks_path,
        [{"id": 1, "title": "A", "status": "done", "dependencies": []}],
        tag="active-phase",
        merge=False,
    )
    TaskStore(tmp_path).set_current_tag("active-phase")

    reader = _default_task_reader(tmp_path)
    assert len(reader("")) == 1
    assert reader("")[0]["status"] == "done"
    assert len(reader("active-phase")) == 1


def test_reap_logs_child_exit_code_when_no_result_written(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    run_id = "e" * 32
    save_queue(
        session.desk_dir,
        QueueFile(rows=[_row("row-a", "running", cycles=5, run_id=run_id)]),
    )
    session._runs[run_id] = _Proc(-1073741819)
    session._reap()

    log_text = (tmp_path / ".cyclopsctl" / "logs" / "desk.log").read_text(encoding="utf-8")
    assert f"run {run_id} exited without result" in log_text
    assert "-1073741819 (0xC0000005)" in log_text


def test_start_all_stops_at_leading_stopped_row(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(
        session.desk_dir,
        QueueFile(
            rows=[
                _row("row-a", "completed", tag="done-tag"),
                _row("row-b", "stopped", tag="hold-tag"),
                _row("row-c", "queued", tag="later-tag"),
            ]
        ),
    )
    session.enqueue_start_all()
    session.tick()
    queue = load_queue(session.desk_dir)
    assert queue.pipeline == []
    assert [row.status for row in queue.rows] == ["completed", "stopped", "queued"]
    assert session.last_notice == (
        "Row #2 (hold-tag) is stopped; press g on it to resume, or k to skip it."
    )


def test_start_all_refuses_needs_operator_without_skipping(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(
        session.desk_dir,
        QueueFile(rows=[_row("row-a", "needs_operator", tag="ops"), _row("row-b", tag="next")]),
    )
    session.enqueue_start_all()
    session.tick()
    assert load_queue(session.desk_dir).pipeline == []
    assert session.last_notice == (
        "Row #1 (ops) is needs_operator; press g on it to resume, or k to skip it."
    )


def test_start_all_when_every_row_is_finished(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(
        session.desk_dir,
        QueueFile(
            rows=[
                _row("row-a", "completed", tag="a"),
                _row("row-b", "skipped", tag="b"),
            ]
        ),
    )
    session.enqueue_start_all()
    session.tick()
    assert load_queue(session.desk_dir).pipeline == []
    assert session.last_notice == "All queued phases are completed or skipped."


def test_start_all_begins_at_first_open_row_and_resets_restart_fields(tmp_path: Path) -> None:
    def popen(command, **_kwargs):
        setup = "cyclopsctl.desk_setup" in command
        return _Proc(0 if setup else None)

    session = _session(tmp_path, popen)
    leading = _row("row-a", "completed", tag="done")
    failed = _row("row-b", "failed", tag="fix")
    skipped = _row("row-c", "skipped", tag="skip")
    partial = _row("row-d", "partial", tag="part")
    for row in (failed, partial):
        row.restarts_used = 4
        row.restart_done_seen = 2
        row.immediate_deaths = 1
        row.last_failure_fingerprint = "abc"
    save_queue(session.desk_dir, QueueFile(rows=[leading, failed, skipped, partial]))
    session.enqueue_start_all()
    session.tick()
    queue = load_queue(session.desk_dir)
    assert queue.pipeline == ["row-b", "row-d"]
    by_id = {row.id: row for row in queue.rows}
    assert by_id["row-b"].status == "running"
    assert by_id["row-d"].status == "partial"
    assert by_id["row-b"].restarts_used == 0
    assert by_id["row-b"].restart_done_seen is None
    assert by_id["row-b"].immediate_deaths == 0
    assert by_id["row-b"].last_failure_fingerprint == ""
    assert by_id["row-d"].restarts_used == 0
    assert by_id["row-d"].immediate_deaths == 0
    assert by_id["row-c"].status == "skipped"
    assert session.last_notice is None


def test_toggle_skip_and_restore(tmp_path: Path) -> None:
    session = _session(tmp_path, MagicMock())
    save_queue(
        session.desk_dir,
        QueueFile(
            rows=[
                _row("row-a", "failed", tag="a"),
                _row("row-b", "running", run_id="run-1", tag="b"),
                _row("row-c", "completed", tag="c"),
            ]
        ),
    )
    session.enqueue_toggle_skip("row-b")
    session.tick()
    assert load_queue(session.desk_dir).rows[1].status == "running"
    assert session.last_notice == "cannot skip row while running"

    session.enqueue_toggle_skip("row-c")
    session.tick()
    assert load_queue(session.desk_dir).rows[2].status == "completed"
    assert session.last_notice == "cannot skip row while completed"

    session.enqueue_toggle_skip("row-a")
    session.tick()
    skipped = load_queue(session.desk_dir).rows[0]
    assert skipped.status == "skipped"
    assert skipped.last_event == "skipped by operator"
    assert session.last_notice is None

    session.enqueue_toggle_skip("row-a")
    session.tick()
    restored = load_queue(session.desk_dir).rows[0]
    assert restored.status == "queued"
    assert restored.last_event == "restored to queue"


def test_code_changed_on_disk_throttles_stat(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "desk.py"
    source.write_text("v1", encoding="utf-8")
    monkeypatch.setattr(
        "cyclopsctl.desk_session._desk_source_paths",
        lambda: [source],
    )
    clock = {"now": 100.0}
    monkeypatch.setattr("cyclopsctl.desk_session.time.monotonic", lambda: clock["now"])
    session = _session(tmp_path, MagicMock())
    assert session.code_changed_on_disk() is False

    source.write_text("v2-changed", encoding="utf-8")
    clock["now"] = 104.0
    assert session.code_changed_on_disk() is False
    clock["now"] = 105.0
    assert session.code_changed_on_disk() is True


def test_reload_if_idle_refuses_while_busy(tmp_path: Path) -> None:
    called: list[str] = []
    session = _session(tmp_path, MagicMock())
    session._reload_fn = lambda: called.append("reload")
    save_queue(
        session.desk_dir,
        QueueFile(pipeline=["row-a"], rows=[_row("row-a", "running", run_id="run-1")]),
    )
    assert session.reload_if_idle() == "checkout is busy"
    assert called == []


def test_reload_if_idle_invokes_hook_when_idle(tmp_path: Path) -> None:
    called: list[str] = []
    session = _session(tmp_path, MagicMock())
    session._reload_fn = lambda: called.append("reload")
    save_queue(session.desk_dir, QueueFile(rows=[_row("row-a", "queued")]))
    assert session.reload_if_idle() is None
    assert called == ["reload"]


def test_session_reap_native_crash_passes_exit_code_and_plain_on_restart(
    tmp_path: Path,
) -> None:
    spawned: list[tuple[list[str], dict[str, str]]] = []

    def _fake_popen(argv, **kwargs):
        spawned.append((list(argv), dict(kwargs.get("env") or {})))
        proc = MagicMock()
        proc.poll.return_value = None
        return proc

    session = _session(tmp_path, _fake_popen)
    session._task_reader = lambda _tag: [{"id": 1, "status": "pending"}]
    save_queue(
        session.desk_dir,
        QueueFile(
            pipeline=["row-a"],
            rows=[_row("row-a", "running", run_id="dead-run", cycles=2)],
        ),
    )
    crashed_proc = MagicMock()
    crashed_proc.poll.return_value = 0xC0000005
    session._runs["dead-run"] = crashed_proc

    session._reap()
    assert load_queue(session.desk_dir).rows[0].last_exit_code == 0xC0000005

    session._pump_waiting()
    assert len(spawned) == 1
    argv, env = spawned[0]
    assert "--plain" in argv
    new_run_id = env["CYCLOPSCTL_DESK_RUN_ID"]
    ctx = json.loads(
        (session.desk_dir / "restart-context" / f"{new_run_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert ctx["native_crash"] is True


def test_session_restart_writes_context_before_spawn_and_preserves_fingerprint_breaker(
    tmp_path: Path,
) -> None:
    observed_context_at_spawn: list[dict] = []

    def _fake_popen(argv, **kwargs):
        env = dict(kwargs.get("env") or {})
        run_id = env["CYCLOPSCTL_DESK_RUN_ID"]
        ctx_path = session.desk_dir / "restart-context" / f"{run_id}.json"
        assert ctx_path.is_file(), "restart-context must exist before child process spawns"
        observed_context_at_spawn.append(json.loads(ctx_path.read_text(encoding="utf-8")))
        proc = MagicMock()
        proc.poll.return_value = None
        return proc

    session = _session(tmp_path, _fake_popen)
    session._task_reader = lambda _tag: [{"id": 7, "status": "pending"}]
    session._sleep = lambda _s: None
    results_dir = session.desk_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    first_run_id = "1" * 32
    save_queue(
        session.desk_dir,
        QueueFile(
            pipeline=["row-a"],
            rows=[_row("row-a", "running", run_id=first_run_id, cycles=2)],
        ),
    )
    (results_dir / f"{first_run_id}.json").write_text(
        json.dumps(
            {
                "run_id": first_run_id,
                "outcome": "failed",
                "exit_code": 2,
                "cycles_finished": 0,
                "cycles_requested": 2,
                "tag": "t1",
                "task_id": 7,
                "error_type": "SdkBridgeError",
                "reason": "bridge exited",
                "failure_class": "infra_transient",
                "failure_fingerprint": "abcd1234ef567890",
            }
        ),
        encoding="utf-8",
    )
    proc1 = MagicMock()
    proc1.poll.return_value = 2
    session._runs[first_run_id] = proc1

    session._reap()
    session._pump_waiting()

    assert len(observed_context_at_spawn) == 1
    assert observed_context_at_spawn[0]["task_id"] == 7
    assert observed_context_at_spawn[0]["failure_class"] == "infra_transient"

    # Second identical failure must trip the persisted identical-fingerprint breaker.
    reloaded = load_queue(session.desk_dir)
    second_run_id = reloaded.rows[0].run_id
    assert second_run_id is not None and second_run_id != first_run_id
    (results_dir / f"{second_run_id}.json").write_text(
        json.dumps(
            {
                "run_id": second_run_id,
                "outcome": "failed",
                "exit_code": 2,
                "cycles_finished": 0,
                "cycles_requested": 2,
                "tag": "t1",
                "task_id": 7,
                "error_type": "SdkBridgeError",
                "reason": "bridge exited",
                "failure_class": "infra_transient",
                "failure_fingerprint": "abcd1234ef567890",
            }
        ),
        encoding="utf-8",
    )
    proc2 = MagicMock()
    proc2.poll.return_value = 2
    session._runs[second_run_id] = proc2

    session._reap()
    session._pump_waiting()

    final_row = load_queue(session.desk_dir).rows[0]
    assert final_row.status == "failed"
    assert "repeated failure fingerprint" in final_row.last_event
    assert len(observed_context_at_spawn) == 1


def test_spawn_run_for_row_records_last_spawn_at(tmp_path: Path) -> None:
    proc = MagicMock()
    proc.poll.return_value = None
    session = _session(tmp_path, lambda *_a, **_kw: proc)
    session._task_reader = lambda _tag: [{"id": 1, "status": "pending"}]
    row = _row("row-a", "queued", cycles=1)
    queue = QueueFile(rows=[row])

    run_id = session._spawn_run_for_row(queue, row, cycles=1)
    assert run_id is not None
    assert row.last_spawn_at is not None and row.last_spawn_at.endswith("Z")
