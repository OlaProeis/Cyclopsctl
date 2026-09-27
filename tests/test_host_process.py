"""Tests for host detection (``host.py``) and orphan sweeping (``process_tree.py``)."""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from cyclopsctl import host, process_tree
from cyclopsctl.host import GiB, MemoryStatus
from cyclopsctl.process_tree import (
    ProcessInfo,
    descendant_pids,
    format_process_names,
    kill_descendants,
    snapshot_processes,
)


def test_memory_status_fractions():
    status = MemoryStatus(total=32 * GiB, available=8 * GiB)
    assert status.available_fraction == pytest.approx(0.25)
    assert status.total_gb == pytest.approx(32.0)
    assert status.available_gb == pytest.approx(8.0)
    assert MemoryStatus(total=0, available=0).available_fraction == 0.0


def test_memory_status_reports_real_host():
    status = host.memory_status()
    # Every supported platform reports at least a total; availability may be
    # unknown only on exotic platforms.
    assert status is not None
    assert status.total > 1 * GiB
    assert 0 < status.available <= status.total
    assert host.total_memory_bytes() == status.total
    assert host.logical_cpus() >= 1
    summary = host.format_host_summary()
    assert "CPUs" in summary and "GB RAM" in summary


def test_format_host_summary_when_memory_unknown(monkeypatch):
    monkeypatch.setattr(host, "memory_status", lambda: None)
    assert host.format_host_summary().endswith("RAM unknown")


def test_descendant_pids_follows_stale_parent_pids():
    # 100 is the dead bridge; 200/300 its orphans; 400 a grandchild; 999 unrelated.
    processes = [
        ProcessInfo(pid=200, parent_pid=100, name="cursor-agent"),
        ProcessInfo(pid=300, parent_pid=100, name="cmd.exe"),
        ProcessInfo(pid=400, parent_pid=300, name="cargo.exe"),
        ProcessInfo(pid=500, parent_pid=400, name="rustc.exe"),
        ProcessInfo(pid=999, parent_pid=1, name="explorer.exe"),
    ]
    found = descendant_pids(100, processes)
    assert [p.pid for p in found] == [200, 300, 400, 500]


def test_descendant_pids_never_includes_self_or_cycles():
    me = os.getpid()
    processes = [
        ProcessInfo(pid=me, parent_pid=100, name="python"),
        ProcessInfo(pid=200, parent_pid=100, name="a"),
        ProcessInfo(pid=100, parent_pid=200, name="loop"),  # cycle back to root
    ]
    found = descendant_pids(100, processes)
    assert [p.pid for p in found] == [200]


def test_format_process_names_counts_and_truncates():
    processes = [ProcessInfo(pid=i, parent_pid=0, name="rustc.exe") for i in range(3)]
    processes.append(ProcessInfo(pid=9, parent_pid=0, name="link.exe"))
    assert format_process_names(processes) == "rustc.exe(3), link.exe(1)"
    many = [ProcessInfo(pid=i, parent_pid=0, name=f"p{i}") for i in range(10)]
    assert format_process_names(many, limit=2).endswith("…")


def test_snapshot_processes_includes_current_process():
    pids = {p.pid for p in snapshot_processes()}
    assert os.getpid() in pids


def test_kill_descendants_reaps_grandchildren_after_parent_exits(tmp_path):
    """A shell that spawns a sleeper and exits leaves an orphan we must still find."""
    marker = tmp_path / "child.pid"
    child_script = (
        "import os, sys, time, pathlib\n"
        f"pathlib.Path({str(marker)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    parent_script = (
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', {child_script!r}])\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_script])
    parent.wait(timeout=30)
    deadline = time.monotonic() + 15
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert marker.exists(), "grandchild never started"
    child_pid = int(marker.read_text())

    # Parent is gone; the grandchild still points at the dead parent pid.
    assert parent.poll() is not None
    found = [p.pid for p in descendant_pids(parent.pid)]
    assert child_pid in found

    killed = kill_descendants(parent.pid)
    assert child_pid in {p.pid for p in killed}
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if child_pid not in {p.pid for p in snapshot_processes()}:
            break
        time.sleep(0.05)
    else:
        pytest.fail("orphaned grandchild survived kill_descendants")


def test_kill_descendants_never_raises_when_snapshot_fails(monkeypatch):
    def _boom():
        raise RuntimeError("no snapshot")

    monkeypatch.setattr(process_tree, "snapshot_processes", _boom)
    assert kill_descendants(12345) == []
