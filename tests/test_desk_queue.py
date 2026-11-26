"""Tests for ``desk_queue`` load/save and helpers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.desk_queue import (
    DeskQueueCorruptError,
    ManualRun,
    QueueFile,
    Row,
    clear_pipeline,
    get_row,
    is_in_pipeline,
    load_queue,
    resolve_queue_path,
    save_queue,
    set_row_run_id,
    set_row_status,
)


@pytest.fixture
def desk_dir(tmp_path: Path) -> Path:
    root = tmp_path / ".cyclopsctl" / "desk"
    root.mkdir(parents=True)
    return root


def _sample_row(*, cycles: int | str = "all") -> Row:
    return Row(
        id="01HZXsample",
        kind="orchestrator",
        status="queued",
        title="phase-2",
        prd="docs/prd-phase-2.md",
        prd_sha256="deadbeef",
        tag="phase-2",
        composer_tier="standard",
        grok_tier="fast",
        fable_enabled=True,
        cycles=cycles,  # type: ignore[arg-type]
        run_id="run-abc",
        done_at_start=7,
        restarts_used=2,
        last_event="registered",
    )


def _sample_manual_run(*, cycles: int | str = 5) -> ManualRun:
    return ManualRun(
        run_id="run-manual",
        argv=["run", "--cycles", "5"],
        cwd="G:/DEV/app",
        tag="phase-2",
        cycles_requested=cycles,  # type: ignore[arg-type]
        done_at_start=3,
        restarts_used=1,
        status="running",
        last_event="spawned",
    )


def test_row_round_trip_json() -> None:
    row = _sample_row()
    restored = Row.from_dict(row.to_dict())
    assert restored == row


def test_row_optional_null_fields_round_trip() -> None:
    row = Row(
        id="01HZXnulls",
        kind="orchestrator",
        status="queued",
        title="minimal",
        prd="prd.md",
        prd_sha256=None,
        tag="default",
        composer_tier="standard",
        grok_tier="standard",
        fable_enabled=False,
        cycles=3,
        run_id=None,
        done_at_start=None,
        restarts_used=0,
        last_event="",
    )
    payload = row.to_dict()
    assert payload["prd_sha256"] is None
    assert payload["run_id"] is None
    assert payload["done_at_start"] is None
    assert Row.from_dict(payload) == row


def test_row_cycles_int_and_all_round_trip() -> None:
    for cycles in (42, "all"):
        row = _sample_row(cycles=cycles)
        payload = row.to_dict()
        assert payload["cycles"] == cycles
        assert Row.from_dict(payload).cycles == cycles


def test_queue_file_round_trip_json() -> None:
    queue = QueueFile(
        pipeline=["01HZXsample", "01HZXother"],
        rows=[_sample_row()],
        manual_runs=[_sample_manual_run()],
    )
    restored = QueueFile.from_dict(queue.to_dict())
    assert restored == queue


def test_load_queue_missing_returns_empty_v1(desk_dir: Path) -> None:
    empty_parent = desk_dir.parent.parent / "other"
    loaded = load_queue(empty_parent / "desk")
    assert loaded.version == 1
    assert loaded.pipeline == []
    assert loaded.rows == []
    assert loaded.manual_runs == []


def test_load_queue_corrupt_json_includes_path(desk_dir: Path) -> None:
    path = resolve_queue_path(desk_dir)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DeskQueueCorruptError, match="invalid JSON in queue file") as exc_info:
        load_queue(desk_dir)
    assert str(path) in str(exc_info.value)


def test_save_queue_then_load_equal(desk_dir: Path) -> None:
    queue = QueueFile(
        pipeline=["01HZXsample"],
        rows=[_sample_row(cycles=10), _sample_row(cycles="all")],
        manual_runs=[_sample_manual_run()],
    )
    save_queue(desk_dir, queue)
    loaded = load_queue(desk_dir)
    assert loaded == queue

    on_disk = json.loads(resolve_queue_path(desk_dir).read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["manual_runs"][0]["argv"] == ["run", "--cycles", "5"]


def test_set_row_status_updates_fields() -> None:
    row = _sample_row()
    queue = QueueFile(rows=[row])
    set_row_status(queue, row.id, "running", "start acknowledged")
    assert row.status == "running"
    assert row.last_event == "start acknowledged"


def test_set_row_run_id() -> None:
    row = _sample_row()
    queue = QueueFile(rows=[row])
    set_row_run_id(queue, row.id, "new-run")
    assert row.run_id == "new-run"
    assert get_row(queue, row.id) is row


def test_clear_pipeline() -> None:
    row = _sample_row()
    queue = QueueFile(pipeline=["a", "b"], rows=[row])
    rows_before = list(queue.rows)
    clear_pipeline(queue)
    assert queue.pipeline == []
    assert queue.rows == rows_before
    assert queue.rows[0] is row


def test_is_in_pipeline() -> None:
    queue = QueueFile(pipeline=["row-1", "row-2"])
    assert is_in_pipeline(queue, "row-1") is True
    assert is_in_pipeline(queue, "row-3") is False


def test_manual_run_round_trip_json() -> None:
    run = _sample_manual_run()
    restored = ManualRun.from_dict(run.to_dict())
    assert restored == run
    run_all = _sample_manual_run(cycles="all")
    assert ManualRun.from_dict(run_all.to_dict()) == run_all