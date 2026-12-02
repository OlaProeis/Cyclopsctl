"""Optional task ``attempt`` field on native store and tasks show (task 7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.tasks.cli import format_show_plain, get_task_show_detail
from cyclopsctl.tasks.store import (
    TaskStoreValidationError,
    load_tasks_document,
    optional_task_attempt_from_raw,
    save_tag_tasks,
    save_tasks_document,
)


def _sample_task(task_id: int, **extra: object) -> dict:
    return {
        "id": task_id,
        "title": "Sample",
        "status": "pending",
        "dependencies": [],
        **extra,
    }


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def test_optional_task_attempt_accepts_positive_integers() -> None:
    assert optional_task_attempt_from_raw(1, task_id=1) == 1
    assert optional_task_attempt_from_raw(42, task_id=2) == 42


@pytest.mark.parametrize("invalid", [0, -3, True, False, "1", 2.0, None])
def test_optional_task_attempt_rejects_invalid(invalid: object) -> None:
    with pytest.raises(TaskStoreValidationError, match="attempt must be an integer"):
        optional_task_attempt_from_raw(invalid, task_id=7)


def test_tasks_document_round_trip_with_attempt(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    task = _sample_task(1, attempt=2)
    save_tag_tasks(path, [task], merge=False)
    loaded = load_tasks_document(path)
    assert loaded["master"]["tasks"][0]["attempt"] == 2


def test_tasks_document_omits_attempt_when_unset(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(3)], merge=False)
    loaded = load_tasks_document(path)
    assert "attempt" not in loaded["master"]["tasks"][0]


@pytest.mark.parametrize("invalid", [0, -1, "2", 1.5, True, False, None])
def test_tasks_document_rejects_invalid_attempt(
    project_root: Path, invalid: object
) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    payload = {"master": {"tasks": [{**_sample_task(4), "attempt": invalid}]}}
    with pytest.raises(TaskStoreValidationError, match="attempt must be an integer"):
        save_tasks_document(path, payload)


def test_show_plain_includes_attempt_line(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(5, title="Retry", attempt=3)], merge=False)
    detail = get_task_show_detail(project_root, "5")
    rendered = format_show_plain(detail)
    assert "attempt: 3" in rendered


def test_show_plain_omits_attempt_when_missing(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(6, title="First try")], merge=False)
    detail = get_task_show_detail(project_root, "6")
    rendered = format_show_plain(detail)
    assert "attempt:" not in rendered


def test_load_rejects_invalid_attempt_in_existing_file(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"master": {"tasks": [{**_sample_task(8), "attempt": 0}]}}),
        encoding="utf-8",
    )
    with pytest.raises(TaskStoreValidationError, match="attempt must be an integer"):
        load_tasks_document(path)