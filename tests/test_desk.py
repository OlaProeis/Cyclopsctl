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
from cyclopsctl.desk_run import (
    failure_fingerprint,
    result_path,
    run_lock_anchor,
    run_with_result,
    write_result_once,
)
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


def _open_objective(project_root: Path, tag: str = "desk") -> None:
    from cyclopsctl.iteration_objectives import IterationObjective, resolve_objectives_path, save_objective

    save_objective(
        resolve_objectives_path(project_root),
        tag,
        IterationObjective(
            measure="python score.py",
            direction="max",
            max_attempts=3,
            plateau=2,
            max_failures=2,
            deadline=None,
            status="pending",
            reason=None,
            barren_plans=0,
        ),
    )


def test_remaining_zero_restarts_while_objective_is_open(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    _open_objective(tmp_path)
    row = _queue_row("row-a", "waiting", "u" * 32, cycles=2)
    row.done_at_start = 0
    spawn = MagicMock(return_value="next")
    _restart(desk_dir, row, _tasks("done", "done"), spawn, [0.0])
    assert row.status == "running"
    spawn.assert_called_once()
    argv = spawn.call_args.args[1]
    assert "--cycles" in argv
    assert argv[argv.index("--cycles") + 1] == "1"


def test_completed_outcome_does_not_finish_open_objective(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    _open_objective(tmp_path)
    run_id = "w" * 32
    row = _queue_row("row-a", "running", run_id, cycles=10)
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    setup, run_child = MagicMock(), MagicMock()
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done", "done"),
        setup,
        run_child,
    )
    assert updated.rows[0].status == "waiting"
    assert updated.rows[0].last_event == "scored loop still running"
    assert updated.pipeline == ["row-a"]
    run_child.assert_not_called()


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


def test_update_phase_injects_topic_ids_without_bodies(
    tmp_path: Path,
    fake_verification_runs,
) -> None:
    """Update prompt names topic ids only; verify-fix and fact nudge omit the block."""
    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import run_cycles
    from cyclopsctl.tasks.store import assign_task_topics
    from tests.conftest import scripted_next_task
    from tests.test_loop import _make_session_factory, _router
    from tests.test_retry import _FakeAgent

    fake_verification_runs.exit_codes = [1, 1, 0]

    root = tmp_path / "repo"
    root.mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "ai-context.md").write_text(
        "# AI Context\n\n"
        "## Rules (DO NOT UPDATE)\n\nRules.\n\n"
        "## Implementation Phase Rules\n\nImpl rules.\n\n"
        "## Update Phase Rules\n\nUpdate rules.\n",
        encoding="utf-8",
    )
    topics = root / "ai-context" / "topics"
    topics.mkdir(parents=True)
    desk_body = "ONLY_IN_DESK_TOPIC_BODY_FOR_UPDATE_TEST\n"
    phases_body = "ONLY_IN_PHASES_TOPIC_BODY_FOR_UPDATE_TEST\n"
    topics.joinpath("desk.md").write_text(
        "---\nid: desk\ndescription: Desk\npaths: src/cyclopsctl/desk.py\n---\n"
        + desk_body,
        encoding="utf-8",
    )
    topics.joinpath("phases.md").write_text(
        "---\nid: phases\ndescription: Phases\npaths: src/phases.py\n---\n"
        + phases_body,
        encoding="utf-8",
    )
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\nImplement task 8.\n\n## Verification\n\n```bash\ncargo test\n```\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text(
        "# Update\n\nMark done and advance.\n",
        encoding="utf-8",
    )
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 8, "complexityScore": 8}]}',
        encoding="utf-8",
    )
    from tests.conftest import seed_native_tasks
    from cyclopsctl.tasks.store import TaskStore

    seed_native_tasks(root, task_ids=(8, 9))
    store = TaskStore(root)
    tasks = store.load_tag_tasks("master")
    for task in tasks:
        if task.get("id") == 8:
            task["paths"] = ["src/cyclopsctl/desk.py", "src/phases.py"]
    store.save_tag_tasks(tasks, tag="master")
    assign_task_topics(root, 8, ["desk", "phases"], tag="master")

    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "ai_context": root / "ai-context.md",
            "task_source": "handover",
            "tag": "master",
        }
    )

    sent: list[str] = []

    class _RecordingAgent(_FakeAgent):
        def send(self, prompt: str):
            run = super().send(prompt)
            sent.append(prompt)
            return run

    run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 8, 9),
        router=_router(),
        session_factory=_make_session_factory(root, agent_factory=_RecordingAgent),
        sleep_fn=lambda _s: None,
    )

    update_prompts = [p for p in sent if "## Topics for this task" in p]
    assert len(update_prompts) == 1
    update_prompt = update_prompts[0]
    assert "desk, phases" in update_prompt
    assert desk_body.strip() not in update_prompt
    assert phases_body.strip() not in update_prompt

    fix_prompts = [p for p in sent if p.startswith("# Verification failed")]
    assert fix_prompts
    for prompt in fix_prompts:
        assert "## Topics for this task" not in prompt

    nudge_prompts = [p for p in sent if "cyclopsctl memory add" in p and "NONE" in p]
    assert nudge_prompts
    for prompt in nudge_prompts:
        assert "## Topics for this task" not in prompt


def test_end_of_run_context_review_after_desk_scenario_run(
    tmp_path: Path,
    fake_verification_runs,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.config import build_run_config
    from cyclopsctl.loop import run_cycles
    from tests.conftest import scripted_next_task
    from tests.test_loop import _make_session_factory, _router

    root = tmp_path / "repo"
    root.mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\nImplement task 8.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 8, "complexityScore": 5}]}',
        encoding="utf-8",
    )
    from tests.conftest import seed_native_tasks

    seed_native_tasks(root, task_ids=(8, 9))

    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "ai_context": root / "ai-context.md",
            "task_source": "handover",
            "tag": "master",
        }
    )

    run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 9),
        router=_router(),
        session_factory=_make_session_factory(
            root,
            on_update=lambda _p: (root / "current-handover-prompt.md").write_text(
                "# Task ID: 9\n\nDone.\n",
                encoding="utf-8",
            ),
        ),
        sleep_fn=lambda _s: None,
    )

    assert "context review: clean" in capsys.readouterr().out


def test_restart_progress_resets_counter_across_queue_reload(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run = ManualRun(
        run_id="r" * 32,
        argv=["run", "--cycles", "40"],
        cwd=str(tmp_path),
        tag="phase-1",
        cycles_requested=40,
        done_at_start=10,
        restarts_used=0,
        status="waiting",
    )
    save_queue(desk_dir, QueueFile(manual_runs=[run]))
    spawned_ids = iter(["a" * 32, "b" * 32, "c" * 32, "d" * 32])
    spawn = MagicMock(side_effect=lambda *_a: next(spawned_ids))

    # Three crashes at done=10 fill restarts_used to 3, reloading queue.json each time.
    for stamp in (0.0, 100.0, 200.0):
        queue = load_queue(desk_dir)
        target = queue.manual_runs[0]
        handle_restart_request(
            desk_dir,
            queue,
            target.run_id,
            target,
            lambda _tag: _tasks(*(["done"] * 10), "pending"),
            spawn,
            clock=lambda s=stamp: s,
        )
    reloaded = load_queue(desk_dir)
    assert reloaded.manual_runs[0].restarts_used == 3
    assert reloaded.manual_runs[0].restart_done_seen == 10

    # After progress (done=15), another crash after a queue reload resets restarts_used.
    target = reloaded.manual_runs[0]
    handle_restart_request(
        desk_dir,
        reloaded,
        target.run_id,
        target,
        lambda _tag: _tasks(*(["done"] * 15), "pending"),
        spawn,
        clock=lambda: 300.0,
    )
    after = load_queue(desk_dir)
    assert after.manual_runs[0].status == "running"
    assert after.manual_runs[0].restarts_used == 1
    assert after.manual_runs[0].restart_done_seen == 15
    assert spawn.call_count == 4


def test_restart_timing_dict_preserves_immediate_death_guard_across_reload(
    tmp_path: Path,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    run = ManualRun(
        run_id="1" * 32,
        argv=["run", "--cycles", "10"],
        cwd=str(tmp_path),
        tag="phase-1",
        cycles_requested=10,
        done_at_start=0,
        restarts_used=0,
        status="waiting",
    )
    save_queue(desk_dir, QueueFile(manual_runs=[run]))
    spawned_ids = iter(["2" * 32, "3" * 32, "4" * 32])
    spawn = MagicMock(side_effect=lambda *_a: next(spawned_ids))
    timing: dict[str, tuple[float, int]] = {}

    for stamp in (0.0, 5.0, 10.0):
        queue = load_queue(desk_dir)
        target = queue.manual_runs[0]
        handle_restart_request(
            desk_dir,
            queue,
            target.run_id,
            target,
            lambda _tag: _tasks("pending"),
            spawn,
            clock=lambda s=stamp: s,
            restart_timing=timing,
        )
    after = load_queue(desk_dir)
    assert after.manual_runs[0].status == "crashed"
    assert after.manual_runs[0].last_event == "replacement died within 15s of spawn"
    assert spawn.call_count == 2


def _desk_result_root(tmp_path: Path) -> Path:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    return desk_dir


def test_run_result_oserror_is_infra_transient_with_stable_fingerprint(tmp_path: Path) -> None:
    desk_dir = _desk_result_root(tmp_path)
    run_a = "a" * 32
    run_b = "b" * 32

    def boom() -> int:
        raise OSError("disk full")

    assert run_with_result(desk_dir, run_a, boom, task_id=16, tag="phase") == 2
    assert run_with_result(desk_dir, run_b, boom, task_id=16, tag="phase") == 2
    first = json.loads(result_path(desk_dir, run_a).read_text(encoding="utf-8"))
    second = json.loads(result_path(desk_dir, run_b).read_text(encoding="utf-8"))
    assert first["outcome"] == "failed"
    assert first["failure_class"] == "infra_transient"
    assert first["failure_fingerprint"] == failure_fingerprint("OSError", 16, "disk full")
    assert first["failure_fingerprint"] == second["failure_fingerprint"]
    assert len(first["failure_fingerprint"]) == 16
    assert "internal_error_bundle" not in first


def test_run_result_sharing_lock_skips_failure_class(tmp_path: Path) -> None:
    desk_dir = _desk_result_root(tmp_path)
    run_id = "c" * 32

    def boom() -> int:
        raise PermissionError(13, "Access is denied", None, 5)

    run_with_result(desk_dir, run_id, boom, task_id=4)
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "sharing_lock"
    assert data["failure_class"] == ""
    assert data["failure_fingerprint"] == failure_fingerprint(
        "PermissionError",
        4,
        data["reason"],
    )


def test_run_result_orchestrator_internal_writes_bundle(tmp_path: Path) -> None:
    desk_dir = _desk_result_root(tmp_path)
    run_id = "d" * 32

    def boom() -> int:
        raise RuntimeError("planner blew up")

    code = run_with_result(desk_dir, run_id, boom, task_id=9, tag="master")
    assert code == 2
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["failure_class"] == "orchestrator_internal"
    bundle_name = data["internal_error_bundle"]
    assert bundle_name.startswith("internal-error-")
    assert bundle_name.endswith(".txt")
    bundle_path = tmp_path / ".cyclopsctl" / "logs" / bundle_name
    assert bundle_path.is_file()
    assert data["reason"] == (
        f"internal error (RuntimeError); see .cyclopsctl/logs/{bundle_name}"
    )
    assert data["failure_fingerprint"] == failure_fingerprint(
        "RuntimeError",
        9,
        "planner blew up",
    )
    again = _desk_result_root(tmp_path / "other")
    run_with_result(again, run_id, boom, task_id=9, tag="master")
    other = json.loads(result_path(again, run_id).read_text(encoding="utf-8"))
    assert other["failure_fingerprint"] == data["failure_fingerprint"]


def test_run_result_stopped_has_no_failure_class(tmp_path: Path) -> None:
    from cyclopsctl.interrupt import RunInterruptedError

    desk_dir = _desk_result_root(tmp_path)
    run_id = "e" * 32

    def boom() -> int:
        raise RunInterruptedError()

    assert run_with_result(desk_dir, run_id, boom, task_id=1) == 130
    data = json.loads(result_path(desk_dir, run_id).read_text(encoding="utf-8"))
    assert data["outcome"] == "stopped"
    assert "failure_class" not in data
    assert "failure_fingerprint" not in data


def test_format_exit_code_formats_windows_ntstatus_hex() -> None:
    from cyclopsctl.desk import _format_exit_code

    assert _format_exit_code(-1073741819) == "-1073741819 (0xC0000005)"
    assert _format_exit_code(0) == "0 (0x00000000)"
    assert _format_exit_code(None) == "unknown"


def test_setup_outcome_deferred_and_failed_in_pipeline_advance(tmp_path: Path) -> None:
    from cyclopsctl.desk import SetupOutcome

    desk_dir = _desk_layout(tmp_path)
    run_id = "f" * 32
    row_a = _queue_row("row-a", "running", run_id, cycles=1)
    row_b = _queue_row("row-b", "queued", None, cycles=1)
    queue = QueueFile(pipeline=["row-a", "row-b"], rows=[row_a, row_b])
    run_child = MagicMock(return_value="next-run")

    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {"outcome": "completed"},
        _tasks("done"),
        lambda _row: SetupOutcome(status="deferred", error="waiting for checkout"),
        run_child,
    )
    assert updated.rows[1].status == "waiting"
    assert updated.rows[1].last_event == "waiting for checkout"
    assert updated.pipeline == ["row-b"]
    run_child.assert_not_called()

    # Now test SetupOutcome(status="failed")
    row_a2 = _queue_row("row-a", "running", run_id, cycles=1)
    row_b2 = _queue_row("row-b", "queued", None, cycles=1)
    queue2 = QueueFile(pipeline=["row-a", "row-b"], rows=[row_a2, row_b2])
    updated2 = _apply(
        desk_dir,
        queue2,
        run_id,
        {"outcome": "completed"},
        _tasks("done"),
        lambda _row: SetupOutcome(status="failed", error="setup failed (2)"),
        run_child,
    )
    assert updated2.rows[1].status == "failed"
    assert updated2.rows[1].last_event == "setup failed (2)"
    assert updated2.pipeline == []
    run_child.assert_not_called()


def test_apply_outcome_orchestrator_internal_stops_and_surfaces_bundle(
    tmp_path: Path,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "1" * 32
    queue = QueueFile(
        pipeline=["row-a"],
        rows=[_queue_row("row-a", "running", run_id)],
    )
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {
            "outcome": "failed",
            "failure_class": "orchestrator_internal",
            "reason": "KeyError: 'foo'",
            "internal_error_bundle": "crash-20261213-140000.txt",
        },
        _tasks("pending"),
        MagicMock(),
        MagicMock(),
    )
    assert updated.rows[0].status == "failed"
    assert "crash-20261213-140000.txt" in updated.rows[0].last_event
    assert updated.pipeline == []
    assert not getattr(updated, "restart_requests", [])


def test_apply_outcome_operator_required_stops_as_needs_operator(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    run_id = "2" * 32
    queue = QueueFile(
        pipeline=["row-a"],
        rows=[_queue_row("row-a", "running", run_id)],
    )
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        {
            "outcome": "failed",
            "failure_class": "operator_required",
            "reason": "invalid API key",
        },
        _tasks("pending"),
        MagicMock(),
        MagicMock(),
    )
    assert updated.rows[0].status == "needs_operator"
    assert updated.rows[0].last_event == "invalid API key"
    assert updated.pipeline == []
    assert not getattr(updated, "restart_requests", [])


def test_apply_outcome_infra_transient_restarts_with_configured_backoff(
    tmp_path: Path,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    (tmp_path / "cyclopsctl.toml").write_text(
        "[desk]\nrestart_backoff_seconds = [5, 15, 45]\n",
        encoding="utf-8",
    )
    run_id = "3" * 32
    row = _queue_row("row-a", "running", run_id, cycles=5)
    row.done_at_start = 0
    queue = QueueFile(pipeline=["row-a"], rows=[row])
    result = {
        "outcome": "failed",
        "failure_class": "infra_transient",
        "failure_fingerprint": "a1b2c3d4e5f60001",
        "reason": "connection reset",
        "error_type": "ConnectionError",
        "task_id": 7,
    }
    updated = _apply(
        desk_dir,
        queue,
        run_id,
        result,
        _tasks("pending"),
        MagicMock(),
        MagicMock(),
    )
    assert updated.rows[0].status == "waiting"
    assert updated.restart_requests == [{"run_id": run_id}]

    sleeps: list[float] = []
    spawn = MagicMock(return_value="next-run-1")
    handle_restart_request(
        desk_dir,
        updated,
        run_id,
        updated.rows[0],
        lambda _tag: _tasks("pending"),
        spawn,
        clock=lambda: 100.0,
        result=result,  # type: ignore[arg-type]
        sleep_fn=sleeps.append,
    )
    assert sleeps == [5]
    assert updated.rows[0].status == "running"
    assert updated.rows[0].restarts_used == 1


def test_persisted_immediate_deaths_halt_across_queue_reload_without_timing_dict(
    tmp_path: Path,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "4" * 32, cycles=5)
    row.done_at_start = 0
    save_queue(desk_dir, QueueFile(pipeline=["row-a"], rows=[row]))
    spawned_ids = iter(["5" * 32, "6" * 32, "7" * 32])
    spawn = MagicMock(side_effect=lambda *_a: next(spawned_ids))

    for stamp in (1000.0, 1005.0, 1010.0):
        queue = load_queue(desk_dir)
        target = queue.rows[0]
        handle_restart_request(
            desk_dir,
            queue,
            target.run_id or "",
            target,
            lambda _tag: _tasks("pending"),
            spawn,
            clock=lambda s=stamp: s,
        )

    reloaded = load_queue(desk_dir)
    assert reloaded.rows[0].status == "crashed"
    assert reloaded.rows[0].last_event == "replacement died within 15s of spawn"
    assert reloaded.rows[0].immediate_deaths == 2
    assert reloaded.pipeline == []
    assert spawn.call_count == 2


def test_persisted_fingerprint_circuit_breaker_halts_and_resets_on_done_growth(
    tmp_path: Path,
) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "8" * 32, cycles=5)
    row.done_at_start = 0
    save_queue(desk_dir, QueueFile(pipeline=["row-a"], rows=[row]))
    spawn = MagicMock(side_effect=["9" * 32, "a" * 32, "b" * 32])
    fp_result = {
        "outcome": "failed",
        "failure_class": "infra_transient",
        "failure_fingerprint": "deadbeef01234567",
        "reason": "timeout",
    }

    # First restart records fingerprint
    q1 = load_queue(desk_dir)
    handle_restart_request(
        desk_dir,
        q1,
        q1.rows[0].run_id or "",
        q1.rows[0],
        lambda _tag: _tasks("pending"),
        spawn,
        clock=lambda: 100.0,
        result=fp_result,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    assert load_queue(desk_dir).rows[0].last_failure_fingerprint == "deadbeef01234567"

    # Second consecutive identical fingerprint without done growth halts as failed
    q2 = load_queue(desk_dir)
    handle_restart_request(
        desk_dir,
        q2,
        q2.rows[0].run_id or "",
        q2.rows[0],
        lambda _tag: _tasks("pending"),
        spawn,
        clock=lambda: 200.0,
        result=fp_result,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    halted = load_queue(desk_dir)
    assert halted.rows[0].status == "failed"
    assert "deadbeef01234567" in halted.rows[0].last_event
    assert halted.pipeline == []
    assert spawn.call_count == 1

    # Done growth resets fingerprint so the same fingerprint is allowed again
    halted.rows[0].status = "waiting"
    save_queue(desk_dir, halted)
    q3 = load_queue(desk_dir)
    handle_restart_request(
        desk_dir,
        q3,
        q3.rows[0].run_id or "",
        q3.rows[0],
        lambda _tag: _tasks("done", "pending"),
        spawn,
        clock=lambda: 300.0,
        result=fp_result,  # type: ignore[arg-type]
        sleep_fn=lambda _s: None,
    )
    resumed = load_queue(desk_dir)
    assert resumed.rows[0].status == "running"
    assert resumed.rows[0].restarts_used == 1
    assert spawn.call_count == 2


def test_max_restarts_without_progress_respects_toml_config(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    (tmp_path / "cyclopsctl.toml").write_text(
        "[desk]\nmax_restarts_without_progress = 2\n",
        encoding="utf-8",
    )
    row = _queue_row("row-a", "waiting", "c" * 32, cycles=5)
    row.done_at_start = 0
    save_queue(desk_dir, QueueFile(pipeline=["row-a"], rows=[row]))
    spawn = MagicMock(side_effect=["d" * 32, "e" * 32, "f" * 32])

    for stamp in (100.0, 200.0, 300.0):
        q = load_queue(desk_dir)
        handle_restart_request(
            desk_dir,
            q,
            q.rows[0].run_id or "",
            q.rows[0],
            lambda _tag: _tasks("pending"),
            spawn,
            clock=lambda s=stamp: s,
        )

    reloaded = load_queue(desk_dir)
    assert reloaded.rows[0].status == "crashed"
    assert reloaded.rows[0].last_event == "restart limit without progress"
    assert spawn.call_count == 2


@pytest.mark.parametrize("exit_code", [0xC0000005, -1073741819, 0xC0000409, -1073740791])
def test_native_crash_exit_code_appends_plain_when_enabled(
    tmp_path: Path, exit_code: int
) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "1" * 32, cycles=5)
    row.done_at_start = 0
    queue = QueueFile(rows=[row])
    captured_argv: list[list[str]] = []

    def _spawn(_target, argv: list[str]) -> str:
        captured_argv.append(list(argv))
        return "2" * 32

    handle_restart_request(
        desk_dir,
        queue,
        row.run_id or "",
        row,
        lambda _tag: _tasks("pending"),
        _spawn,
        clock=lambda: 100.0,
        result=None,
        exit_code=exit_code,
    )
    assert "--plain" in captured_argv[0]


def test_native_crash_omits_plain_when_disabled_in_config(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    (tmp_path / "cyclopsctl.toml").write_text(
        "[desk]\nplain_on_native_crash = false\n",
        encoding="utf-8",
    )
    row = _queue_row("row-a", "waiting", "1" * 32, cycles=5)
    row.done_at_start = 0
    queue = QueueFile(rows=[row])
    captured_argv: list[list[str]] = []

    def _spawn(_target, argv: list[str]) -> str:
        captured_argv.append(list(argv))
        return "2" * 32

    handle_restart_request(
        desk_dir,
        queue,
        row.run_id or "",
        row,
        lambda _tag: _tasks("pending"),
        _spawn,
        clock=lambda: 100.0,
        result=None,
        exit_code=0xC0000005,
    )
    assert "--plain" not in captured_argv[0]


def test_crash_log_modified_after_last_spawn_at_triggers_plain(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    logs_dir = tmp_path / ".cyclopsctl" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    crash_log = logs_dir / "crash.log"
    crash_log.write_text("segfault\n", encoding="utf-8")
    os.utime(crash_log, (200.0, 200.0))

    row = _queue_row("row-a", "waiting", "1" * 32, cycles=5)
    row.done_at_start = 0
    row.last_spawn_at = "1970-01-01T00:01:40Z"  # epoch 100.0
    queue = QueueFile(rows=[row])
    captured_argv: list[list[str]] = []

    def _spawn(_target, argv: list[str]) -> str:
        captured_argv.append(list(argv))
        return "2" * 32

    handle_restart_request(
        desk_dir,
        queue,
        row.run_id or "",
        row,
        lambda _tag: _tasks("pending"),
        _spawn,
        clock=lambda: 250.0,
        result=None,
    )
    assert "--plain" in captured_argv[0]


def test_restart_context_json_written_before_spawn(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "prev1234", cycles=5)
    row.done_at_start = 0
    queue = QueueFile(rows=[row])
    seen_before_spawn: dict[str, object] = {}

    def _spawn(_target, _argv: list[str]) -> str:
        ctx_file = desk_dir / "restart-context" / "new5678.json"
        assert ctx_file.is_file()
        seen_before_spawn.update(json.loads(ctx_file.read_text(encoding="utf-8")))
        return "new5678"

    handle_restart_request(
        desk_dir,
        queue,
        "prev1234",
        row,
        lambda _tag: _tasks("pending"),
        _spawn,
        clock=lambda: 100.0,
        result={
            "outcome": "failed",
            "failure_class": "infra_transient",
            "reason": "socket closed",
            "error_type": "OSError",
            "task_id": 12,
        },
        sleep_fn=lambda _s: None,
        new_run_id="new5678",
    )
    assert seen_before_spawn == {
        "previous_run_id": "prev1234",
        "attempt": 1,
        "reason": "socket closed",
        "error_type": "OSError",
        "failure_class": "infra_transient",
        "task_id": 12,
        "native_crash": False,
    }


def test_row_restart_argv_preserves_row_routing_tiers_and_no_fable(tmp_path: Path) -> None:
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "waiting", "prev1234", cycles=5)
    row.composer_tier = "fast"
    row.grok_tier = "fast"
    row.fable_enabled = False
    queue = QueueFile(rows=[row])
    captured: list[list[str]] = []

    def _spawn(_target, argv: list[str]) -> str:
        captured.append(list(argv))
        return "next5678"

    handle_restart_request(
        desk_dir,
        queue,
        "prev1234",
        row,
        lambda _tag: _tasks("pending"),
        _spawn,
        clock=lambda: 100.0,
        result={"outcome": "host_pressure", "reason": "oom"},
    )
    assert len(captured) == 1
    argv = captured[0]
    assert "--composer-tier" in argv and argv[argv.index("--composer-tier") + 1] == "fast"
    assert "--grok-tier" in argv and argv[argv.index("--grok-tier") + 1] == "fast"
    assert "--no-fable" in argv


def test_apply_outcome_grows_integer_cycles_by_tasks_added_for_restart(tmp_path: Path) -> None:
    """When a run added tasks before crashing, Desk grows the integer row budget for restarts."""
    desk_dir = _desk_layout(tmp_path)
    row = _queue_row("row-a", "running", "run1", cycles=16)
    row.done_at_start = 0
    all_row = _queue_row("row-all", "running", "run2", cycles="all")
    all_row.done_at_start = 0
    queue = QueueFile(rows=[row, all_row])

    # 4 tasks completed before host_pressure, and gate replan inserted 2 more (18 total, 14 left).
    tasks_after = _tasks(*(["done"] * 4 + ["pending"] * 14))
    apply_outcome(
        desk_dir,
        queue,
        "run1",
        {
            "run_id": "run1",
            "outcome": "host_pressure",
            "exit_code": 2,
            "cycles_finished": 4,
            "cycles_requested": 18,
            "tasks_added": 2,
            "tag": row.tag,
        },
        lambda _tag: tasks_after,
        lambda _row: None,
        lambda _target, _cycles: None,
    )
    assert row.cycles == 18
    assert compute_remaining_cycles(row, lambda _tag: tasks_after) == 14

    # An "all" row keeps its symbolic "all" budget untouched.
    apply_outcome(
        desk_dir,
        queue,
        "run2",
        {
            "run_id": "run2",
            "outcome": "host_pressure",
            "exit_code": 2,
            "cycles_finished": 4,
            "cycles_requested": 18,
            "tasks_added": 2,
            "tag": all_row.tag,
        },
        lambda _tag: tasks_after,
        lambda _row: None,
        lambda _target, _cycles: None,
    )
    assert all_row.cycles == "all"