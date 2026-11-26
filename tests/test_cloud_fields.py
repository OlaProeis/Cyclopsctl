"""Tests for optional cloud-executor fields on task records (task 3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.tasks.cloud_fields import (
    default_result_path,
    normalize_cloud_fields,
)
from cyclopsctl.tasks.store import TaskStoreValidationError


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def _base_task(**overrides) -> dict:
    record = {
        "id": 1,
        "title": "Cloud check",
        "status": "pending",
    }
    record.update(overrides)
    return record


def test_cloud_executor_with_reason_and_needs_repo_survives(project_root: Path) -> None:
    record = _base_task(
        executor="cloud",
        executorReason="  Needs a real browser  ",
        needsRepo=True,
    )
    out = normalize_cloud_fields(record, project_root=project_root)
    assert out["executor"] == "cloud"
    assert out["executorReason"] == "Needs a real browser"
    assert out["needsRepo"] is True


def test_invalid_executor_raises(project_root: Path) -> None:
    with pytest.raises(TaskStoreValidationError, match="invalid executor"):
        normalize_cloud_fields(_base_task(executor="grok"), project_root=project_root)


def test_missing_executor_reason_raises(project_root: Path) -> None:
    with pytest.raises(TaskStoreValidationError, match="executorReason"):
        normalize_cloud_fields(_base_task(executor="cloud"), project_root=project_root)


def test_cloud_fields_dropped_when_executor_absent(project_root: Path) -> None:
    record = _base_task(
        needsRepo=True,
        executorReason="orphan",
        resultPath="reports/x.md",
    )
    out = normalize_cloud_fields(record, project_root=project_root)
    assert "executor" not in out
    assert "executorReason" not in out
    assert "needsRepo" not in out
    assert "resultPath" not in out


@pytest.mark.parametrize(
    ("result_path", "pattern"),
    [
        ("/tmp/x.md", "relative"),
        ("../x.md", "outside"),
    ],
)
def test_result_path_rejected(
    project_root: Path, result_path: str, pattern: str
) -> None:
    record = _base_task(
        executor="cloud",
        executorReason="because",
        resultPath=result_path,
    )
    with pytest.raises(TaskStoreValidationError, match=pattern):
        normalize_cloud_fields(record, project_root=project_root)


def test_result_path_relative_inside_root_passes(project_root: Path) -> None:
    record = _base_task(
        executor="cloud",
        executorReason="because",
        resultPath="reports/x.md",
    )
    out = normalize_cloud_fields(record, project_root=project_root)
    assert out["resultPath"] == "reports/x.md"


def test_default_result_path() -> None:
    assert default_result_path("v1", 7) == ".cyclopsctl/cloud/results/v1/7.md"