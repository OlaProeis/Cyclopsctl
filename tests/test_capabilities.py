"""Tests for queue capability inspection (task 8)."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyclopsctl.capabilities import (
    check_queue_capabilities,
    format_capabilities,
)
from cyclopsctl.config import CloudConfig
from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.tasks.store import TaskStore, ensure_native_layout, save_tag_tasks

TAG = "master"


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


@dataclass
class _Config:
    cloud: CloudConfig


def _cloud_task(
    task_id: int,
    *,
    status: str = "pending",
    needs_repo: bool = False,
) -> dict:
    record = {
        "id": task_id,
        "title": f"Cloud {task_id}",
        "description": "d",
        "details": "d",
        "testStrategy": "t",
        "priority": "high",
        "dependencies": [],
        "status": status,
        "subtasks": [],
        "complexity": 5,
        "executor": "cloud",
        "executorReason": "needs cloud",
    }
    if needs_repo:
        record["needsRepo"] = True
    return record


def _write_phases(project_root: Path, payload: dict) -> None:
    path = resolve_phases_json_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def test_cloud_counts_and_format_when_not_enabled(project_root: Path) -> None:
    ensure_native_layout(project_root)
    save_tag_tasks(
        project_root / ".cyclopsctl/tasks/tasks.json",
        [
            _cloud_task(1, status="done"),
            _cloud_task(2, needs_repo=True),
            _cloud_task(3),
        ],
        tag=TAG,
    )
    store = TaskStore(project_root=project_root)
    config = _Config(cloud=CloudConfig(enabled=False))

    caps = check_queue_capabilities(store, TAG, config, project_root)
    assert caps.cloud_tasks == 2
    assert caps.cloud_tasks_needing_repo == 1
    assert caps.cloud_configured is False

    line = format_capabilities(caps)
    assert "2 tasks" in line
    assert "1 need the repository" in line
    assert "not enabled" in line


def test_empty_queue_formats_to_blank_line(project_root: Path) -> None:
    ensure_native_layout(project_root)
    save_tag_tasks(
        project_root / ".cyclopsctl/tasks/tasks.json",
        [
            {
                "id": 1,
                "title": "Local",
                "description": "d",
                "details": "d",
                "testStrategy": "t",
                "priority": "high",
                "dependencies": [],
                "status": "pending",
                "subtasks": [],
                "complexity": 3,
            }
        ],
        tag=TAG,
    )
    store = TaskStore(project_root=project_root)
    caps = check_queue_capabilities(
        store, TAG, _Config(cloud=CloudConfig()), project_root
    )
    assert caps.cloud_tasks == 0
    assert caps.phase_count == 0
    assert format_capabilities(caps) == ""


def test_origin_remote_checked_only_when_needs_repo(project_root: Path) -> None:
    ensure_native_layout(project_root)
    save_tag_tasks(
        project_root / ".cyclopsctl/tasks/tasks.json",
        [_cloud_task(1), _cloud_task(2, needs_repo=True)],
        tag=TAG,
    )
    store = TaskStore(project_root=project_root)
    calls: list[list[str]] = []

    def fake_git(argv, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(argv))
        return SimpleNamespace(returncode=1)

    caps = check_queue_capabilities(
        store,
        TAG,
        _Config(cloud=CloudConfig(enabled=True)),
        project_root,
        run_git=fake_git,
    )
    assert len(calls) == 1
    assert calls[0][:3] == ["git", "remote", "get-url"]
    assert caps.has_origin_remote is False
    assert "origin" in format_capabilities(caps)


def test_run_git_not_called_without_needs_repo(project_root: Path) -> None:
    ensure_native_layout(project_root)
    save_tag_tasks(
        project_root / ".cyclopsctl/tasks/tasks.json",
        [_cloud_task(1), _cloud_task(2)],
        tag=TAG,
    )
    store = TaskStore(project_root=project_root)

    def fail_git(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("git must not run when no task needs the repository")

    caps = check_queue_capabilities(
        store,
        TAG,
        _Config(cloud=CloudConfig()),
        project_root,
        run_git=fail_git,
    )
    assert caps.has_origin_remote is None
    assert caps.cloud_tasks_needing_repo == 0


def test_phase_gate_counts_from_definitions(project_root: Path) -> None:
    _write_phases(
        project_root,
        {
            TAG: {
                "phases": [
                    {
                        "name": "orient",
                        "gate": {
                            "id": "G0",
                            "mechanical": "python scripts/gate_g0.py",
                        },
                    },
                    {"name": "calibrate", "gate": {"id": "G1"}},
                    {"name": "close", "gate": {"id": "G2", "replan": True}},
                    {"name": "wrap"},
                ]
            }
        },
    )
    ensure_native_layout(project_root)
    save_tag_tasks(
        project_root / ".cyclopsctl/tasks/tasks.json",
        [],
        tag=TAG,
    )
    store = TaskStore(project_root=project_root)
    caps = check_queue_capabilities(
        store, TAG, _Config(cloud=CloudConfig()), project_root
    )
    assert caps.phase_count == 4
    assert caps.gate_count == 3
    assert caps.gates_without_mechanical == 2
    line = format_capabilities(caps)
    assert "Phases (4, 3 gates, 2 without a check)" in line


def test_missing_tag_in_empty_task_store_returns_empty_capabilities(
    project_root: Path,
) -> None:
    """Fresh `cyclopsctl init` with no PRD leaves tasks.json as `{}` without the active tag."""
    ensure_native_layout(project_root)
    store = TaskStore(project_root=project_root)
    caps = check_queue_capabilities(
        store, "master", _Config(cloud=CloudConfig()), project_root
    )
    assert caps.cloud_tasks == 0
    assert caps.cloud_tasks_needing_repo == 0
    assert caps.phase_count == 0
    assert format_capabilities(caps) == ""


def test_capabilities_import_guard_subprocess() -> None:
    script = """
import sys
import cyclopsctl.capabilities
forbidden = (
    "cursor_sdk",
    "cyclopsctl.loop",
    "cyclopsctl.runner",
    "cyclopsctl.session",
    "cyclopsctl.sdk_bridge",
)
bad = [name for name in forbidden if name in sys.modules]
assert not bad, bad
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )