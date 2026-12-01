"""Tests for ``cyclopsctl.desk`` bootstrap and lock lifecycle."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SUBPROCESS_ENV = {**os.environ, "PYTHONPATH": str(_REPO_ROOT / "src")}

from cyclopsctl.desk import (
    PendingAction,
    adopt_runs,
    apply_outcome,
    checkout_busy,
    compute_remaining_cycles,
    describe_checkout,
    desk_json_path,
    desk_lock_anchor,
    handle_restart_request,
    ingest_operator_runs,
    pump_waiting_actions,
    refresh_running_events,
    replace_argv_for_restart,
    run_desk,
    start_all_queued,
    start_selection,
    start_supervision_thread,
    sweep_finished_run_files,
    write_desk_json,
)
from cyclopsctl.host import MemoryStatus
from cyclopsctl.desk_queue import (
    DeskQueueCorruptError,
    ManualRun,
    QueueFile,
    Row,
    load_queue,
    resolve_queue_path,
    save_queue,
)
from cyclopsctl.desk_run import run_lock_anchor, write_result_once
from cyclopsctl.tasks.lock import release_lock, try_lock


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


def test_desk_json_written_with_expected_fields(project_root: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk.stub_run_adoption", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_supervision", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_tui", MagicMock())

    stop = threading.Event()
    stop.set()
    code = run_desk(project_root, stop_event=stop)
    assert code == 0

    desk_dir = project_root / ".cyclopsctl" / "desk"
    path = desk_json_path(desk_dir)
    assert path.is_file()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["pid"] == __import__("os").getpid()
    assert data["project_root"] == str(project_root.resolve())
    assert data["started_at"].endswith("Z")


def test_stubs_called_with_queue(project_root: Path, monkeypatch) -> None:
    adoption = MagicMock()
    supervision = MagicMock()
    tui = MagicMock()
    monkeypatch.setattr("cyclopsctl.desk.stub_run_adoption", adoption)
    monkeypatch.setattr("cyclopsctl.desk.stub_run_supervision", supervision)
    monkeypatch.setattr("cyclopsctl.desk.stub_run_tui", tui)

    stop = threading.Event()
    stop.set()
    run_desk(project_root, stop_event=stop)

    desk_dir = project_root / ".cyclopsctl" / "desk"
    for mock in (adoption, supervision, tui):
        mock.assert_called_once()
        args = mock.call_args[0]
        assert args[0] == project_root.resolve()
        assert args[1] == desk_dir
        assert args[2].version == 1


def test_corrupt_queue_exits_one_and_releases_lock(
    project_root: Path,
    monkeypatch,
) -> None:
    desk_dir = project_root / ".cyclopsctl" / "desk"
    queue_path = resolve_queue_path(desk_dir)

    def _boom(_desk_dir: Path):
        raise DeskQueueCorruptError(f"invalid queue: {queue_path}")

    monkeypatch.setattr("cyclopsctl.desk.load_queue", _boom)
    code = run_desk(project_root, stop_event=threading.Event())
    assert code == 1

    anchor = desk_lock_anchor(desk_dir)
    assert try_lock(anchor) is True
    release_lock(anchor)


def test_shutdown_releases_desk_lock(project_root: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk.stub_run_adoption", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_supervision", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_tui", MagicMock())

    stop = threading.Event()

    def _release_later() -> None:
        stop.set()

    threading.Timer(0.1, _release_later).start()
    assert run_desk(project_root, stop_event=stop) == 0

    anchor = desk_lock_anchor(project_root / ".cyclopsctl" / "desk")
    assert try_lock(anchor) is True
    release_lock(anchor)


def test_second_desk_blocked_while_first_holds_lock(project_root: Path) -> None:
    hold = project_root / "hold"
    hold.write_text("1", encoding="utf-8")
    desk_dir = project_root / ".cyclopsctl" / "desk"
    desk_json = desk_json_path(desk_dir)

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "cyclopsctl.desk",
            "--project-root",
            str(project_root),
            "--shutdown-when-missing",
            str(hold),
        ],
        cwd=str(project_root),
        env=_SUBPROCESS_ENV,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not desk_json.is_file():
            if time.monotonic() >= deadline:
                pytest.fail("desk child did not become ready")
            time.sleep(0.05)
        anchor = desk_lock_anchor(desk_dir)
        assert try_lock(anchor) is False

        cap = subprocess.run(
            [
                sys.executable,
                "-m",
                "cyclopsctl.desk",
                "--project-root",
                str(project_root),
            ],
            capture_output=True,
            text=True,
            cwd=str(project_root),
            env=_SUBPROCESS_ENV,
        )
        assert cap.returncode == 1
        assert "desk already running" in cap.stderr

        hold.unlink()
        assert proc.wait(timeout=10) == 0
        assert try_lock(anchor) is True
        release_lock(anchor)
    finally:
        if proc.poll() is None:
            hold.unlink(missing_ok=True)
            proc.wait(timeout=5)


def test_creates_logs_directory(project_root: Path, monkeypatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk.stub_run_adoption", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_supervision", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk.stub_run_tui", MagicMock())

    stop = threading.Event()
    stop.set()
    logs = project_root / ".cyclopsctl" / "logs"
    assert not logs.exists()
    run_desk(project_root, stop_event=stop)
    assert logs.is_dir()


def _queue_row(
    row_id: str,
    status: str,
    run_id: str | None,
    cycles: int | str = 1,
) -> Row:
    return Row(
        id=row_id,
        kind="orchestrator",
        status=status,  # type: ignore[arg-type]
        title=row_id,
        prd="docs/archive/prd.md",
        tag="desk",
        composer_tier="standard",
        grok_tier="standard",
        fable_enabled=False,
        cycles=cycles,  # type: ignore[arg-type]
        run_id=run_id,
    )


def _write_registration(desk_dir: Path, run_id: str) -> None:
    runs = desk_dir / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    payload = {"run_id": run_id, "argv": ["run"], "cwd": str(desk_dir)}
    (runs / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")


def _hold_run_lock_thread(desk_dir: Path, run_id: str) -> tuple[threading.Event, threading.Thread]:
    """Hold the run lock in a background thread until ``stop`` is set."""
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


def _release_thread_holder(stop: threading.Event, thread: threading.Thread) -> None:
    stop.set()
    thread.join(timeout=10)
    if thread.is_alive():
        pytest.fail("background lock holder did not exit")


def _hold_run_lock(desk_dir: Path, run_id: str) -> tuple[subprocess.Popen[str], Path]:
    """Hold the run lock in another process until the sentinel file is removed."""
    hold = desk_dir / f"hold-{run_id}"
    hold.write_text("1", encoding="utf-8")
    anchor = run_lock_anchor(desk_dir, run_id)
    script = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "from cyclopsctl.tasks.lock import try_lock, release_lock\n"
        "anchor = Path(sys.argv[1])\n"
        "sentinel = Path(sys.argv[2])\n"
        "assert try_lock(anchor)\n"
        "sentinel.with_suffix('.ready').write_text('1', encoding='utf-8')\n"
        "while sentinel.exists():\n"
        "    time.sleep(0.05)\n"
        "release_lock(anchor)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(anchor), str(hold)],
        cwd=str(desk_dir),
        env=_SUBPROCESS_ENV,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ready = hold.with_suffix(".ready")
    deadline = time.monotonic() + 10
    while not ready.exists():
        if proc.poll() is not None:
            out, err = proc.communicate()
            raise AssertionError(f"lock holder exited {proc.returncode}: {err or out}")
        if time.monotonic() > deadline:
            proc.kill()
            raise AssertionError("lock holder did not acquire the run lock")
        time.sleep(0.05)
    return proc, hold


def test_adopt_runs_classifies_live_result_and_crash(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    live_id = "a" * 32
    done_id = "b" * 32
    crash_id = "c" * 32
    _write_registration(desk_dir, live_id)
    _write_registration(desk_dir, done_id)
    _write_registration(desk_dir, crash_id)
    corrupt_path = desk_dir / "runs" / "bad.json"
    corrupt_path.write_text("{", encoding="utf-8")
    write_result_once(
        desk_dir,
        done_id,
        "completed",
        0,
        1,
        1,
        "desk",
        None,
        "",
        "",
    )
    queue = QueueFile(
        pipeline=["row-setup"],
        rows=[
            _queue_row("row-live", "running", live_id),
            _queue_row("row-done", "running", done_id),
            _queue_row("row-crash", "running", crash_id),
            _queue_row("row-setup", "setup", None),
            _queue_row("row-wait", "waiting", None),
        ],
    )
    stop, holder = _hold_run_lock_thread(desk_dir, live_id)
    try:
        with caplog.at_level("WARNING", logger="cyclopsctl.desk"):
            updated, live_runs = adopt_runs(desk_dir, queue)
    finally:
        _release_thread_holder(stop, holder)

    assert live_id in live_runs
    assert done_id not in live_runs
    assert crash_id not in live_runs
    by_id = {row.id: row for row in updated.rows}
    assert by_id["row-live"].status == "running"
    assert by_id["row-done"].status == "completed"
    assert by_id["row-done"].last_event == "result completed"
    assert by_id["row-crash"].status == "crashed"
    assert "no result" in by_id["row-crash"].last_event
    assert by_id["row-setup"].status == "stopped"
    assert by_id["row-setup"].last_event == "desk restarted"
    assert by_id["row-wait"].status == "stopped"
    assert by_id["row-wait"].last_event == "desk restarted"
    assert updated.pipeline == []
    saved = load_queue(desk_dir)
    assert saved.pipeline == []
    assert {row.id: row.status for row in saved.rows}["row-crash"] == "crashed"
    assert any("skipping corrupt registration" in record.message for record in caplog.records)
    assert str(corrupt_path) in caplog.text


def test_adopt_runs_keeps_pipeline_when_live_run_is_listed(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    live_id = "d" * 32
    _write_registration(desk_dir, live_id)
    queue = QueueFile(
        pipeline=[live_id, "row-next"],
        rows=[_queue_row("row-live", "running", live_id)],
    )
    save_queue(desk_dir, queue)
    stop, holder = _hold_run_lock_thread(desk_dir, live_id)
    try:
        updated, live_runs = adopt_runs(desk_dir, queue)
    finally:
        _release_thread_holder(stop, holder)

    assert live_id in live_runs
    assert updated.pipeline == [live_id, "row-next"]
    assert load_queue(desk_dir).pipeline == [live_id, "row-next"]


def test_write_desk_json_atomic_fields(project_root: Path) -> None:
    desk_dir = project_root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    write_desk_json(desk_dir, project_root)
    data = json.loads(desk_json_path(desk_dir).read_text(encoding="utf-8"))
    assert set(data) == {"pid", "project_root", "started_at"}


class _ImmediateExitHandle:
    def poll(self) -> int:
        return 0


def _wait_for_queue_event(
    event_queue: queue.Queue[tuple[str, dict | None]],
    *,
    done: threading.Event,
    timeout: float = 3.0,
) -> tuple[str, dict | None]:
    deadline = time.monotonic() + timeout
    while True:
        try:
            item = event_queue.get_nowait()
            done.set()
            return item
        except queue.Empty:
            if time.monotonic() >= deadline:
                pytest.fail("supervision did not enqueue an outcome event in time")
            time.sleep(0.01)


def test_supervision_thread_enqueues_parsed_result(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    run_id = "e" * 32
    _write_registration(desk_dir, run_id)
    write_result_once(
        desk_dir,
        run_id,
        "completed",
        0,
        1,
        1,
        "desk",
        3,
        "",
        "",
    )
    live = {
        run_id: {
            "run_id": run_id,
            "argv": ["run", "--cycles", "1", "--project-root", str(tmp_path)],
        }
    }
    event_queue: queue.Queue[tuple[str, dict | None]] = queue.Queue()
    done = threading.Event()

    def _watcher(argv: list[str]) -> _ImmediateExitHandle:
        assert argv == live[run_id]["argv"]
        return _ImmediateExitHandle()

    start_supervision_thread(desk_dir, live, event_queue, process_watcher=_watcher)
    got_id, result = _wait_for_queue_event(event_queue, done=done)
    assert got_id == run_id
    assert result is not None
    assert result["outcome"] == "completed"
    assert result["task_id"] == 3


def test_supervision_thread_enqueues_none_without_result_file(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    run_id = "f" * 32
    _write_registration(desk_dir, run_id)
    live = {run_id: {"run_id": run_id, "argv": ["run"]}}
    event_queue: queue.Queue[tuple[str, dict | None]] = queue.Queue()
    done = threading.Event()

    start_supervision_thread(
        desk_dir,
        live,
        event_queue,
        process_watcher=lambda _argv: _ImmediateExitHandle(),
    )
    got_id, result = _wait_for_queue_event(event_queue, done=done)
    assert got_id == run_id
    assert result is None


def test_supervision_exception_on_one_run_still_watches_second(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    bad_id = "1" * 32
    good_id = "2" * 32
    _write_registration(desk_dir, bad_id)
    _write_registration(desk_dir, good_id)
    live = {
        bad_id: {"run_id": bad_id, "argv": ["run", "bad"]},
        good_id: {"run_id": good_id, "argv": ["run", "good"]},
    }
    event_queue: queue.Queue[tuple[str, dict | None]] = queue.Queue()
    done = threading.Event()

    class _FlakyHandle:
        def __init__(self) -> None:
            self._polls = 0

        def poll(self) -> int | None:
            self._polls += 1
            if self._polls == 1:
                raise RuntimeError("poll failed")
            return 0

    def _watcher(argv: list[str]) -> _ImmediateExitHandle | _FlakyHandle:
        if argv[-1] == "bad":
            return _FlakyHandle()
        return _ImmediateExitHandle()

    start_supervision_thread(desk_dir, live, event_queue, process_watcher=_watcher)
    seen: set[str] = set()
    for _ in range(2):
        got_id, _ = _wait_for_queue_event(event_queue, done=done)
        seen.add(got_id)
    assert seen == {bad_id, good_id}


def _desk_layout(tmp_path: Path) -> Path:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    return desk_dir


def _tasks(*statuses: str) -> list[dict[str, str]]:
    return [{"status": status} for status in statuses]


def _apply(
    desk_dir: Path,
    queue: QueueFile,
    run_id: str,
    result: dict | None,
    tasks: list[dict[str, str]],
    setup: MagicMock,
    run_child: MagicMock,
) -> QueueFile:
    return apply_outcome(
        desk_dir,
        queue,
        run_id,
        result,  # type: ignore[arg-type]
        lambda _tag: tasks,
        setup,
        run_child,
    )


def _log_text(tmp_path: Path) -> str:
    path = tmp_path / ".cyclopsctl" / "logs" / "desk.log"
    assert path.is_file()
    return path.read_text(encoding="utf-8")


def test_apply_outcome_completed_advances_pipeline(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "a" * 32
    queue = QueueFile(
        pipeline=["row-a", "row-b"],
        rows=[
            _queue_row("row-a", "running", run_id),
            _queue_row("row-b", "queued", None, cycles=2),
        ],
    )
    setup, run_child = MagicMock(), MagicMock(return_value="new-run")
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "cancelled"),
        setup,
        run_child,
    )
    by_id = {row.id: row for row in updated.rows}
    assert by_id["row-a"].status == "completed"
    assert by_id["row-b"].status == "running"
    assert by_id["row-b"].run_id == "new-run"
    assert updated.pipeline == ["row-b"]
    setup.assert_called_once()
    run_child.assert_called_once()
    assert run_child.call_args[0][1] == 2
    assert "outcome=completed" in _log_text(tmp_path)
    assert "row-a" in _log_text(tmp_path)


def test_apply_outcome_partial_when_parked_tasks_remain(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "b" * 32
    queue = QueueFile(
        pipeline=["row-a", "row-b"],
        rows=[
            _queue_row("row-a", "running", run_id),
            _queue_row("row-b", "queued", None),
        ],
    )
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "deferred", "blocked", "review"),
        setup,
        run_child,
    )
    row = updated.rows[0]
    assert row.status == "partial"
    assert "deferred=1" in row.last_event
    assert "blocked=1" in row.last_event
    assert "review=1" in row.last_event
    assert updated.pipeline == []
    assert updated.rows[1].status == "queued"
    setup.assert_not_called()
    run_child.assert_not_called()
    assert "outcome=completed" in _log_text(tmp_path)


def test_all_row_continuation_healthy_progress_spawns_runnable_count(tmp_path: Path) -> None:
    """All-row completed with done growth: stay running, spawn runnable count, no restart."""
    desk_dir = _desk_layout(tmp_path)
    run_id = "c" * 32
    row = _queue_row("row-a", "running", run_id, cycles="all")
    row.done_at_start = 0
    row.restarts_used = 0
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    setup, run_child = MagicMock(), MagicMock(return_value="cont-run")
    tasks = _tasks("done", "done", "pending", "pending", "in-progress")
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        tasks,
        setup,
        run_child,
    )
    assert updated.rows[0].status == "running"
    assert updated.rows[0].restarts_used == 0
    assert updated.rows[0].done_at_start == 2
    assert updated.rows[0].run_id == "cont-run"
    assert updated.pipeline == ["row-a"]
    assert not getattr(updated, "restart_requests", [])
    setup.assert_not_called()
    run_child.assert_called_once()
    assert run_child.call_args[0][1] == 3
    assert "restarts=0" in _log_text(tmp_path)


def test_all_row_stale_exit_without_done_growth_is_partial(tmp_path: Path) -> None:
    """All-row completed but done count unchanged: partial, no continuation spawn."""
    desk_dir = _desk_layout(tmp_path)
    run_id = "d" * 32
    row = _queue_row("row-a", "running", run_id, cycles="all")
    row.done_at_start = 1
    queue = QueueFile(pipeline=["row-a", "row-b"], rows=[row, _queue_row("row-b", "queued", None)])
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "pending"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "partial"
    assert "1 runnable" in updated.rows[0].last_event
    assert updated.pipeline == []
    setup.assert_not_called()
    run_child.assert_not_called()
    assert "outcome=completed" in _log_text(tmp_path)


def test_all_row_full_completion_advances_pipeline(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "f" * 32
    queue = QueueFile(
        pipeline=["row-a", "row-b"],
        rows=[
            _queue_row("row-a", "running", run_id, cycles="all"),
            _queue_row("row-b", "queued", None, cycles=2),
        ],
    )
    setup, run_child = MagicMock(), MagicMock(return_value="next-run")
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "cancelled"),
        setup,
        run_child,
    )
    by_id = {row.id: row for row in updated.rows}
    assert by_id["row-a"].status == "completed"
    assert by_id["row-b"].status == "running"
    assert by_id["row-b"].run_id == "next-run"
    assert updated.pipeline == ["row-b"]
    setup.assert_called_once()
    run_child.assert_called_once()
    assert run_child.call_args[0][1] == 2


def test_all_row_deferred_only_is_partial(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "0" * 32
    queue = QueueFile(
        pipeline=["row-a", "row-b"],
        rows=[
            _queue_row("row-a", "running", run_id, cycles="all"),
            _queue_row("row-b", "queued", None),
        ],
    )
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "deferred", "deferred"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "partial"
    assert "deferred=2" in updated.rows[0].last_event
    assert updated.pipeline == []
    setup.assert_not_called()
    run_child.assert_not_called()


def test_all_row_continuation_after_crash_restart_keeps_restarts_used(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "1" * 32
    row = _queue_row("row-a", "running", run_id, cycles="all")
    row.done_at_start = 0
    row.restarts_used = 1
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    setup, run_child = MagicMock(), MagicMock(return_value="after-crash-cont")
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "pending", "pending"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "running"
    assert updated.rows[0].restarts_used == 1
    run_child.assert_called_once()
    assert "restarts=1" in _log_text(tmp_path)


def test_all_row_continuation_then_crash_restart_increments_restarts_used(
    tmp_path: Path,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "2" * 32
    row = _queue_row("row-a", "running", run_id, cycles="all")
    row.done_at_start = 0
    row.restarts_used = 0
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    setup, run_child = MagicMock(), MagicMock(return_value="cont-then-crash")
    _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "pending"),
        setup,
        run_child,
    )
    assert row.status == "running"
    assert row.restarts_used == 0
    row.status = "waiting"
    spawn = MagicMock(return_value="restarted-run")
    _restart(desk_dir, row, _tasks("done", "pending"), spawn, [0.0])
    assert row.status == "running"
    assert row.restarts_used == 1
    spawn.assert_called_once()


def test_apply_outcome_integer_row_with_runnable_remaining_is_partial(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "e" * 32
    row = _queue_row("row-a", "running", run_id, cycles=4)
    row.done_at_start = 0
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "in-progress"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "partial"
    assert updated.pipeline == []
    run_child.assert_not_called()
    setup.assert_not_called()
    assert "outcome=completed" in _log_text(tmp_path)


def test_supervision_death_feeds_apply_outcome_advance(tmp_path: Path) -> None:
    """Run ends (poll=0) → event queue → apply_outcome advances the pipeline."""
    desk_dir = _desk_layout(tmp_path)
    run_id = "8" * 32
    next_id = "row-next"
    _write_registration(desk_dir, run_id)
    write_result_once(
        desk_dir,
        run_id,
        "completed",
        0,
        1,
        1,
        "desk",
        None,
        "",
        "",
    )
    queue_file = QueueFile(
        pipeline=["row-a", next_id],
        rows=[
            _queue_row("row-a", "running", run_id),
            _queue_row(next_id, "queued", None, cycles=2),
        ],
    )
    live = {run_id: {"run_id": run_id, "argv": ["run"]}}
    event_queue: queue.Queue[tuple[str, dict | None]] = queue.Queue()
    synced = threading.Event()

    start_supervision_thread(
        desk_dir,
        live,
        event_queue,
        process_watcher=lambda _argv: _ImmediateExitHandle(),
    )
    got_id, result = _wait_for_queue_event(event_queue, done=synced)
    assert got_id == run_id
    assert result is not None
    assert result["outcome"] == "completed"

    setup, run_child = MagicMock(), MagicMock(return_value="after-death")
    updated = _apply(
        desk_dir,
        queue_file,
        run_id,
        result,
        _tasks("done", "cancelled"),
        setup,
        run_child,
    )
    by_id = {row.id: row for row in updated.rows}
    assert by_id["row-a"].status == "completed"
    assert by_id[next_id].status == "running"
    assert updated.pipeline == [next_id]
    setup.assert_called_once()
    run_child.assert_called_once()
    assert "outcome=completed" in _log_text(tmp_path)


@pytest.mark.parametrize(
    ("outcome", "reason", "status"),
    [
        ("needs_operator", "gate G0 waiting", "needs_operator"),
        ("stopped", "operator stop", "stopped"),
        ("failed", "boom", "failed"),
    ],
)
def test_apply_outcome_terminal_stops_pipeline(
    tmp_path: Path,
    outcome: str,
    reason: str,
    status: str,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "f" * 32
    queue = QueueFile(
        pipeline=["row-a", "row-b"],
        rows=[
            _queue_row("row-a", "running", run_id),
            _queue_row("row-b", "queued", None),
        ],
    )
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": outcome, "reason": reason},
        _tasks("pending"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == status
    assert updated.rows[0].last_event == reason
    assert updated.pipeline == []
    setup.assert_not_called()
    run_child.assert_not_called()
    assert f"outcome={outcome}" in _log_text(tmp_path)


def test_apply_outcome_sharing_lock_enqueues_restart(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "a" * 32
    queue = QueueFile(
        pipeline=["row-a"],
        rows=[_queue_row("row-a", "running", run_id)],
    )
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "sharing_lock", "reason": "[WinError 5] Access is denied"},
        _tasks("pending", "in-progress"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "waiting"
    assert "Access is denied" in updated.rows[0].last_event
    assert updated.pipeline == ["row-a"]
    assert updated.restart_requests == [{"run_id": run_id}]
    setup.assert_not_called()
    run_child.assert_not_called()
    assert "outcome=sharing_lock" in _log_text(tmp_path)


def test_apply_outcome_host_pressure_enqueues_restart(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "1" * 32
    queue = QueueFile(
        pipeline=["row-a"],
        rows=[_queue_row("row-a", "running", run_id)],
    )
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "host_pressure", "reason": "low ram"},
        _tasks("pending"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "waiting"
    assert updated.rows[0].last_event == "low ram"
    assert updated.pipeline == ["row-a"]
    assert updated.restart_requests == [{"run_id": run_id}]
    setup.assert_not_called()
    run_child.assert_not_called()
    assert "outcome=host_pressure" in _log_text(tmp_path)


def test_apply_outcome_missing_result_enqueues_restart(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "2" * 32
    manual = ManualRun(
        run_id=run_id,
        argv=["run"],
        cwd=str(tmp_path),
        tag="desk",
        cycles_requested=1,
        done_at_start=0,
        restarts_used=1,
        status="running",
    )
    queue = QueueFile(manual_runs=[manual])
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(desk_dir, queue, run_id, None, [], setup, run_child)
    assert updated.manual_runs[0].status == "waiting"
    assert updated.manual_runs[0].restarts_used == 1
    assert updated.restart_requests == [{"run_id": run_id}]
    setup.assert_not_called()
    run_child.assert_not_called()
    assert "outcome=none" in _log_text(tmp_path)


def test_compute_remaining_cycles_all_and_integer() -> None:
    all_row = _queue_row("row-a", "waiting", "run-a", cycles="all")
    remaining = compute_remaining_cycles(
        all_row,
        lambda _tag: _tasks("pending", "in-progress", "pending", "done"),
    )
    assert remaining == 3

    integer = _queue_row("row-b", "waiting", "run-b", cycles=5)
    integer.done_at_start = 2
    remaining = compute_remaining_cycles(
        integer,
        lambda _tag: _tasks("done", "done", "done", "done", "pending"),
    )
    assert remaining == 3


def test_replace_argv_for_restart_strips_fresh_and_task_id() -> None:
    argv = replace_argv_for_restart(
        ["run", "--cycles", "10", "--fresh", "--task-id", "7", "--project-root", "x"],
        3,
    )
    assert argv == ["run", "--cycles", "3", "--project-root", "x", "--resume"]
    assert "--fresh" not in argv
    assert "--task-id" not in argv
    assert "7" not in argv


def _restart(
    desk_dir: Path,
    target: Row | ManualRun,
    tasks: list[dict[str, str]],
    spawn: MagicMock,
    clock: list[float],
) -> None:
    queue = QueueFile(
        pipeline=[target.id] if isinstance(target, Row) else [],
        rows=[target] if isinstance(target, Row) else [],
        manual_runs=[target] if isinstance(target, ManualRun) else [],
    )
    index = {"n": 0}

    def _clock() -> float:
        value = clock[min(index["n"], len(clock) - 1)]
        index["n"] += 1
        return value

    handle_restart_request(
        desk_dir,
        queue,
        target.run_id or "run",
        target,
        lambda _tag: tasks,
        spawn,
        clock=_clock,
    )


def test_restart_limit_marks_crashed_on_fourth_unchanged_done(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "r" * 32, cycles=5)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    tasks = _tasks("pending")
    for stamp in (0.0, 100.0, 200.0):
        _restart(desk_dir, row, tasks, spawn, [stamp])
    assert row.status == "running"
    assert row.restarts_used == 3
    assert spawn.call_count == 3
    _restart(desk_dir, row, tasks, spawn, [300.0])
    assert row.status == "crashed"
    assert spawn.call_count == 3
    assert "outcome=crashed" in _log_text(tmp_path)


def test_restart_progress_resets_counter(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "s" * 32, cycles=8)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    stalled = _tasks("pending")
    progressed = _tasks("done", "pending")
    _restart(desk_dir, row, stalled, spawn, [0.0])
    _restart(desk_dir, row, stalled, spawn, [100.0])
    assert row.restarts_used == 2
    _restart(desk_dir, row, progressed, spawn, [200.0])
    assert row.restarts_used == 1
    _restart(desk_dir, row, progressed, spawn, [300.0])
    assert row.status == "running"
    assert row.restarts_used == 2
    assert row.status != "crashed"
    assert spawn.call_count == 4


def test_immediate_death_within_15s_crashes_on_second(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "t" * 32, cycles=5)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    tasks = _tasks("pending")
    _restart(desk_dir, row, tasks, spawn, [0.0])
    _restart(desk_dir, row, tasks, spawn, [10.0])
    assert row.status == "running"
    assert spawn.call_count == 2
    _restart(desk_dir, row, tasks, spawn, [20.0])
    assert row.status == "crashed"
    assert spawn.call_count == 2


def _release_holder(proc: subprocess.Popen[str], hold: Path) -> None:
    hold.unlink(missing_ok=True)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_checkout_busy_follows_subprocess_lock(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "c" * 32
    proc, hold = _hold_run_lock(desk_dir, run_id)
    try:
        assert checkout_busy(desk_dir) is True
    finally:
        _release_holder(proc, hold)
    assert checkout_busy(desk_dir) is False


def test_start_all_queued_returns_error_when_busy(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    assert start_all_queued(desk_dir, is_busy=lambda: True) == "checkout is busy"
    assert start_selection(desk_dir, is_busy=lambda: True) == "checkout is busy"
    assert start_all_queued(desk_dir, is_busy=lambda: False) is None


def test_pending_restart_fires_when_checkout_clears(tmp_path: Path) -> None:
    """Deferred crash/supervision restarts: busy checkout blocks spawn; clear checkout spawns."""
    desk_dir = _desk_layout(tmp_path)
    run_id = "d" * 32
    row = _queue_row("row-a", "waiting", run_id, cycles=4)
    row.done_at_start = 0
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    waiting = [PendingAction("restart", run_id)]
    spawn = MagicMock(return_value="next")
    busy = {"value": True}

    def _busy(_desk_dir: Path) -> bool:
        return busy["value"]

    pump_waiting_actions(
        desk_dir,
        queue,
        waiting,
        lambda _tag: _tasks("pending"),
        spawn,
        clock=lambda: 0.0,
        sleep_fn=lambda _seconds: None,
        checkout_busy_fn=_busy,
    )
    spawn.assert_not_called()
    assert waiting and waiting[0].run_id == run_id

    busy["value"] = False
    pump_waiting_actions(
        desk_dir,
        queue,
        waiting,
        lambda _tag: _tasks("pending"),
        spawn,
        clock=lambda: 100.0,
        sleep_fn=lambda _seconds: None,
        checkout_busy_fn=_busy,
    )
    spawn.assert_called_once()
    assert waiting == []
    assert row.status == "running"


def _scripted_clock(stamps: list[float]):
    index = {"n": 0}

    def _clock() -> float:
        value = stamps[min(index["n"], len(stamps) - 1)]
        index["n"] += 1
        return value

    return _clock


def _pump_host_pressure(
    desk_dir: Path,
    row: Row,
    memory,
    clock,
    spawn: MagicMock,
) -> None:
    queue = QueueFile(pipeline=[row.id], rows=[row])
    waiting = [PendingAction("restart", row.run_id or "", host_pressure=True)]
    pump_waiting_actions(
        desk_dir,
        queue,
        waiting,
        lambda _tag: _tasks("pending"),
        spawn,
        clock=clock,
        memory_status=memory,
        sleep_fn=lambda _seconds: None,
        checkout_busy_fn=lambda _desk_dir: False,
    )


def test_host_pressure_waits_until_memory_recovers(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "e" * 32, cycles=3)
    row.done_at_start = 0
    readings = iter(
        [
            MemoryStatus(total=100, available=10),
            MemoryStatus(total=100, available=10),
            MemoryStatus(total=100, available=80),
        ]
    )
    spawn = MagicMock(return_value="next")
    seen: list[int] = []

    def _memory() -> MemoryStatus:
        status = next(readings)
        seen.append(status.available)
        return status

    _pump_host_pressure(
        desk_dir,
        row,
        _memory,
        _scripted_clock([0.0, 5.0, 10.0, 15.0]),
        spawn,
    )
    assert seen == [10, 10, 80]
    spawn.assert_called_once()
    assert row.status == "running"


def test_host_pressure_wait_crashes_after_ten_minutes(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "f" * 32, cycles=3)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    _pump_host_pressure(
        desk_dir,
        row,
        lambda: MemoryStatus(total=100, available=1),
        _scripted_clock([0.0, 601.0]),
        spawn,
    )
    spawn.assert_not_called()
    assert row.status == "crashed"
    saved = load_queue(desk_dir)
    assert saved.rows[0].status == "crashed"
    assert saved.pipeline == []


def test_remaining_zero_does_not_spawn_completed(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "u" * 32, cycles=2)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    _restart(desk_dir, row, _tasks("done", "done"), spawn, [0.0])
    assert row.status == "completed"
    spawn.assert_not_called()


def test_remaining_zero_does_not_spawn_partial(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "v" * 32, cycles=2)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    _restart(desk_dir, row, _tasks("done", "done", "pending"), spawn, [0.0])
    assert row.status == "partial"
    spawn.assert_not_called()


def _write_operator_registration(
    desk_dir: Path,
    run_id: str,
    *,
    tag: str = "phase-9",
    pid: int | None = None,
    state_file: str | None = None,
    cycles: int = 3,
) -> None:
    runs = desk_dir / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    payload = {
        "run_id": run_id,
        "argv": ["run", "--cycles", str(cycles), "--tag", tag, "--fresh"],
        "cwd": str(desk_dir),
        "project_root": str(desk_dir),
        "tag": tag,
        "cycles_requested": cycles,
        "done_at_start": 1,
        "state_file": state_file,
        "pid": pid,
    }
    (runs / f"{run_id}.json").write_text(json.dumps(payload), encoding="utf-8")


def _operator_manual(run_id: str, desk_dir: Path, *, status: str = "running") -> ManualRun:
    return ManualRun(
        run_id=run_id,
        argv=["run", "--cycles", "3"],
        cwd=str(desk_dir),
        tag="phase-9",
        cycles_requested=3,
        done_at_start=1,
        restarts_used=0,
        status=status,  # type: ignore[arg-type]
        last_event="started from launch",
    )


def test_adopt_shows_live_operator_launch(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    run_id = "e" * 32
    _write_operator_registration(desk_dir, run_id)
    stop, holder = _hold_run_lock_thread(desk_dir, run_id)
    try:
        updated, live_runs = adopt_runs(desk_dir, QueueFile())
    finally:
        _release_thread_holder(stop, holder)

    assert run_id in live_runs
    assert updated.rows == []
    assert len(updated.manual_runs) == 1
    manual = updated.manual_runs[0]
    assert manual.run_id == run_id
    assert manual.tag == "phase-9"
    assert manual.status == "running"
    assert manual.cycles_requested == 3
    assert manual.done_at_start == 1
    assert "--fresh" in manual.argv
    assert manual.last_event == "started from launch"
    assert load_queue(desk_dir).manual_runs[0].status == "running"


def test_second_operator_launch_warns_about_the_live_run(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "b" * 32
    _write_operator_registration(desk_dir, run_id)
    queue = QueueFile(manual_runs=[_operator_manual("a" * 32, desk_dir)])
    stop, holder = _hold_run_lock_thread(desk_dir, run_id)
    try:
        changed, live_ids = ingest_operator_runs(desk_dir, queue)
    finally:
        _release_thread_holder(stop, holder)

    assert changed is True
    assert live_ids == [run_id]
    assert "another run is already live" in queue.manual_runs[1].last_event


def test_refresh_running_event_reads_state_file(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "c" * 32
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "cycle_number": 2,
                "total_cycles": 5,
                "phase": "implementation",
                "task_title": "Show the launch",
                "last_event": "task selected",
                "status": "running",
                "pid": 4242,
            }
        ),
        encoding="utf-8",
    )
    _write_operator_registration(
        desk_dir,
        run_id,
        pid=4242,
        state_file=str(state_path),
    )
    manual = _operator_manual(run_id, desk_dir)
    manual.last_event = "started from launch; another run is already live"
    queue = QueueFile(manual_runs=[manual])

    assert refresh_running_events(desk_dir, queue) is True
    event = queue.manual_runs[0].last_event
    assert "cycle 2/5" in event
    assert "implementation" in event
    assert "Show the launch" in event
    assert "another run is already live" in event
    assert refresh_running_events(desk_dir, queue) is False


def test_refresh_ignores_state_from_another_process(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "d" * 32
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "cycle_number": 1,
                "total_cycles": 1,
                "phase": "implementation",
                "status": "running",
                "pid": 7,
            }
        ),
        encoding="utf-8",
    )
    _write_operator_registration(desk_dir, run_id, pid=4242, state_file=str(state_path))
    queue = QueueFile(manual_runs=[_operator_manual(run_id, desk_dir)])

    assert refresh_running_events(desk_dir, queue) is False
    assert queue.manual_runs[0].last_event == "started from launch"


def test_refresh_updates_a_running_row_from_state(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "f" * 32
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "cycle_number": 1,
                "total_cycles": 4,
                "phase": "update",
                "status": "running",
                "pid": 50,
            }
        ),
        encoding="utf-8",
    )
    _write_operator_registration(desk_dir, run_id, pid=50, state_file=str(state_path))
    queue = QueueFile(rows=[_queue_row("row-a", "running", run_id)])

    assert refresh_running_events(desk_dir, queue) is True
    assert queue.rows[0].last_event.startswith("cycle 1/4 · update")


def test_orphan_registration_is_removed_without_a_queue_entry(tmp_path: Path) -> None:
    desk_dir = tmp_path / "desk"
    desk_dir.mkdir()
    run_id = "9" * 32
    _write_operator_registration(desk_dir, run_id, pid=None)
    updated, live_runs = adopt_runs(desk_dir, QueueFile())

    assert live_runs == {}
    assert updated.manual_runs == []
    assert not (desk_dir / "runs" / f"{run_id}.json").exists()


def test_sweep_finished_keeps_result_while_process_is_alive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "8" * 32
    monkeypatch.setattr("cyclopsctl.desk._pid_is_alive", lambda pid: pid == 4242)
    _write_operator_registration(desk_dir, run_id, pid=4242)
    write_result_once(desk_dir, run_id, "completed", 0, 1, 3, "phase-9", None, "", "")
    queue = QueueFile(manual_runs=[_operator_manual(run_id, desk_dir, status="completed")])

    sweep_finished_run_files(desk_dir, queue)

    assert (desk_dir / "runs" / f"{run_id}.json").is_file()
    assert (desk_dir / "results" / f"{run_id}.json").is_file()


def test_sweep_finished_removes_files_after_the_process_exits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "7" * 32
    monkeypatch.setattr("cyclopsctl.desk._pid_is_alive", lambda _pid: False)
    _write_operator_registration(desk_dir, run_id, pid=4242)
    write_result_once(desk_dir, run_id, "completed", 0, 1, 3, "phase-9", None, "", "")
    (desk_dir / "stop").mkdir(parents=True, exist_ok=True)
    (desk_dir / "stop" / run_id).write_bytes(b"")
    queue = QueueFile(manual_runs=[_operator_manual(run_id, desk_dir, status="completed")])

    sweep_finished_run_files(desk_dir, queue)

    assert not (desk_dir / "runs" / f"{run_id}.json").exists()
    assert not (desk_dir / "runs" / f"{run_id}.lock").exists()
    assert not (desk_dir / "results" / f"{run_id}.json").exists()
    assert not (desk_dir / "stop" / run_id).exists()


def test_describe_checkout_names_the_live_launch(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "e" * 32
    queue = QueueFile(manual_runs=[_operator_manual(run_id, desk_dir)])

    assert describe_checkout(desk_dir, queue) == f"checkout is busy: phase-9 ({run_id[:8]})"
    assert describe_checkout(desk_dir, QueueFile()) is None