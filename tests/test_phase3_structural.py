"""Tests for Phase 3 structural items: per-tag reports, job object cap,
safe workflow refresh, tasks.json advisory lock."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from cyclopsctl import job_object, sdk_bridge
from cyclopsctl.config import build_run_config, resolve_default_complexity_report_path
from cyclopsctl.resources import ResourcesConfig, ResourcesConfigError, parse_resources_config
from cyclopsctl.tasks.analyze import should_skip_analyze
from cyclopsctl.tasks.cli import get_task_by_id, set_task_status
from cyclopsctl.tasks.lock import TaskStoreLockTimeout, lock_path_for, task_store_lock
from cyclopsctl.tasks.store import (
    TaskStore,
    resolve_complexity_report_path,
    tag_complexity_report_path,
    tag_has_unscored_tasks,
)
from cyclopsctl.workflow_gen import (
    WorkflowGenConfig,
    generate_workflow_files,
    refresh_stale_workflow_files,
    workflow_backup_path,
)


def _task(task_id: int, status: str = "pending", **extra) -> dict:
    return {"id": task_id, "title": f"T{task_id}", "status": status, "dependencies": [], **extra}


# --- per-tag complexity report --------------------------------------------------


def test_tag_report_path_is_sanitized(tmp_path: Path):
    path = tag_complexity_report_path(tmp_path, "phase/2: alpha")
    assert path.parent.name == "phase_2__alpha"
    assert path.name == "complexity-report.json"


def test_resolve_report_path_prefers_per_tag_when_present(tmp_path: Path):
    global_path = resolve_complexity_report_path(tmp_path)
    assert resolve_complexity_report_path(tmp_path, tag="p2") == global_path
    per_tag = tag_complexity_report_path(tmp_path, "p2")
    per_tag.parent.mkdir(parents=True)
    per_tag.write_text("{}", encoding="utf-8")
    assert resolve_complexity_report_path(tmp_path, tag="p2") == per_tag


def test_store_save_report_writes_per_tag_and_global(tmp_path: Path):
    store = TaskStore(tmp_path)
    store.ensure_native_layout()
    store.save_complexity_report({"complexityAnalysis": [{"taskId": 1, "complexityScore": 4}]}, tag="p2")
    assert store.tag_complexity_report_path("p2").is_file()
    assert store.complexity_report_path().is_file()


def test_tag_has_unscored_tasks():
    assert tag_has_unscored_tasks([_task(1), _task(2, complexity=3)])
    assert not tag_has_unscored_tasks([_task(1, complexity=5), _task(2, "done")])


def test_should_skip_analyze_respects_unscored_tasks(tmp_path: Path):
    report = tmp_path / "r.json"
    report.write_text("{}", encoding="utf-8")
    assert should_skip_analyze(report, tasks=[_task(1, complexity=2)])
    assert not should_skip_analyze(report, tasks=[_task(1)])
    assert should_skip_analyze(report, skip_analyze=True, tasks=[_task(1)])
    assert not should_skip_analyze(report, skip_if_exists=False, tasks=[_task(1, complexity=2)])


def test_run_config_uses_per_tag_report_for_active_tag(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / "prompts" / "first.md").write_text("# f\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n\nx\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# u\n", encoding="utf-8")
    store = TaskStore(root)
    store.ensure_native_layout()
    store.save_tag_tasks([_task(1)], tag="p2")
    store.set_current_tag("p2")
    store.save_complexity_report({"complexityAnalysis": []}, tag="p2")

    assert resolve_default_complexity_report_path(root) == tag_complexity_report_path(root, "p2")
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "tag": "p2",
        }
    )
    assert cfg.complexity_report == tag_complexity_report_path(root, "p2")


# --- job object memory cap -------------------------------------------------------


def test_resources_max_memory_gb_parsing():
    cfg = parse_resources_config({}, {"resources": {"max_memory_gb": 20}})
    assert cfg.max_memory_gb == 20
    assert cfg.max_memory_bytes == 20 * 1024**3
    assert parse_resources_config({}, {"resources": {"max_memory_gb": 0}}).max_memory_gb is None
    assert parse_resources_config({"max_memory_gb": 8.5}, {}).max_memory_gb == 8.5
    with pytest.raises(ResourcesConfigError):
        parse_resources_config({}, {"resources": {"max_memory_gb": -1}})
    with pytest.raises(ResourcesConfigError):
        parse_resources_config({}, {"resources": {"max_memory_gb": 0.1}})
    with pytest.raises(ResourcesConfigError):
        parse_resources_config({}, {"resources": {"max_memory_gb": "lots"}})
    assert ResourcesConfig(enabled=False, max_memory_gb=4).max_memory_bytes is None


def test_configure_bridge_memory_cap_roundtrip():
    try:
        sdk_bridge.configure_bridge_memory_cap(1024)
        assert sdk_bridge.bridge_memory_cap_bytes() == 1024
        sdk_bridge.configure_bridge_memory_cap(0)
        assert sdk_bridge.bridge_memory_cap_bytes() is None
        sdk_bridge.configure_bridge_memory_cap(None)
        assert sdk_bridge.bridge_memory_cap_bytes() is None
    finally:
        sdk_bridge.configure_bridge_memory_cap(None)


def test_assign_job_returns_none_for_zero_cap():
    assert job_object.assign_memory_capped_job(12345, 0) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_job_object_kills_tree_on_close():
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        job = job_object.assign_memory_capped_job(proc.pid, 2 * 1024**3)
        assert job is not None
        assert proc.poll() is None
        job.close()  # KILL_ON_JOB_CLOSE
        for _ in range(100):
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_job_object_enforces_memory_limit():
    """A child that allocates past the cap is killed by the OS."""
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time\nb = bytearray(600 * 1024 * 1024)\ntime.sleep(30)",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    job = None
    try:
        # Assign before the child gets to allocate (interpreter startup takes a moment).
        job = job_object.assign_memory_capped_job(proc.pid, 256 * 1024**2)
        assert job is not None
        proc.wait(timeout=20)
        assert proc.returncode != 0
    finally:
        if proc.poll() is None:
            proc.kill()
        if job is not None:
            job.close()


def test_managed_bridge_close_closes_job():
    class _Job:
        closed = False
        terminated = False

        def close(self) -> None:
            self.closed = True

        def terminate(self, exit_code: int = 1) -> None:
            self.terminated = True

    class _Proc:
        pid = 1
        returncode = 0

        def poll(self):
            return 0

    job = _Job()
    bridge = sdk_bridge.ManagedBridge(process=_Proc(), url="http://x", auth_token="t", job=job)  # type: ignore[arg-type]
    bridge.close()
    assert job.closed


# --- safe refresh-workflow ---------------------------------------------------------


@pytest.fixture
def python_project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (root / "prd.md").write_text("# PRD: X\n\nBuild it.\n", encoding="utf-8")
    return root


def test_refresh_writes_backup_before_overwrite(python_project: Path):
    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    update = python_project / "update-handover-prompt.md"
    stale = "Old handover prompt. Mark tasks done manually.\n"
    update.write_text(stale, encoding="utf-8")

    result = refresh_stale_workflow_files(WorkflowGenConfig(project_root=python_project))

    assert result.updated_paths == ("update-handover-prompt.md",)
    assert result.backup_paths == ("update-handover-prompt.md.bak",)
    assert workflow_backup_path(update).read_text(encoding="utf-8") == stale
    assert "cyclopsctl tasks set-status" in update.read_text(encoding="utf-8")


def test_refresh_skips_foreign_ai_context_unless_forced(python_project: Path):
    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    ai = python_project / "ai-context.md"
    foreign = "# My own context for another tool\n\nNo phase rules here.\n"
    ai.write_text(foreign, encoding="utf-8")

    result = refresh_stale_workflow_files(WorkflowGenConfig(project_root=python_project))
    assert "ai-context.md" in result.foreign_paths
    assert ai.read_text(encoding="utf-8") == foreign
    assert not workflow_backup_path(ai).exists()

    forced = refresh_stale_workflow_files(
        WorkflowGenConfig(project_root=python_project, force_workflow=True)
    )
    assert "ai-context.md" in forced.updated_paths
    assert workflow_backup_path(ai).read_text(encoding="utf-8") == foreign


def test_refresh_skips_when_content_already_matches_template(python_project: Path):
    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    result = refresh_stale_workflow_files(WorkflowGenConfig(project_root=python_project))
    assert result.updated_paths == ()
    assert result.backup_paths == ()


# --- tasks.json advisory lock --------------------------------------------------------


def test_lock_is_reentrant_and_creates_sidecar(tmp_path: Path):
    target = tmp_path / "tasks.json"
    with task_store_lock(target):
        with task_store_lock(target):
            pass
    assert lock_path_for(target).exists()


def test_lock_blocks_other_thread_until_released(tmp_path: Path):
    """Another *process* would block on the OS lock; simulate with a thread
    holding a separate fd (the re-entrancy map is thread-local)."""
    target = tmp_path / "tasks.json"
    entered = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def _holder() -> None:
        with task_store_lock(target):
            entered.set()
            release.wait(5)
            order.append("holder-done")

    t = threading.Thread(target=_holder)
    t.start()
    assert entered.wait(5)
    with pytest.raises(TaskStoreLockTimeout):
        with task_store_lock(target, timeout=0.3):
            pass
    release.set()
    t.join(5)
    with task_store_lock(target, timeout=1):
        order.append("main-acquired")
    assert order == ["holder-done", "main-acquired"]


def test_concurrent_set_status_from_threads_keeps_both_updates(tmp_path: Path):
    store = TaskStore(tmp_path)
    store.ensure_native_layout()
    store.save_tag_tasks([_task(1), _task(2)], tag="master")

    errors: list[BaseException] = []

    def _set(task_id: str) -> None:
        try:
            for _ in range(5):
                set_task_status(tmp_path, task_id, "in-progress")
                set_task_status(tmp_path, task_id, "done")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_set, args=("1",)), threading.Thread(target=_set, args=("2",))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    assert get_task_by_id(tmp_path, "1").task.status == "done"
    assert get_task_by_id(tmp_path, "2").task.status == "done"
    payload = json.loads((tmp_path / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8"))
    assert len(payload["master"]["tasks"]) == 2
