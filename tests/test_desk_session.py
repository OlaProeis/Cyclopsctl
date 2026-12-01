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


def _row(row_id: str, status: str = "queued", *, cycles: int | str = 1, run_id: str | None = None) -> Row:
    return Row(
        id=row_id,
        kind="orchestrator",
        status=status,  # type: ignore[arg-type]
        title=row_id,
        prd="docs/prd.md",
        tag="phase",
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
