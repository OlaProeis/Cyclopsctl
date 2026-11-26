"""Unit tests for cyclopsctl.host memory headroom helpers."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from cyclopsctl.runner import AgentRunError, RunFailureKind


def test_host_headroom_exports_without_importing_loop():
    """host memory helpers are usable without pulling in loop."""
    root = Path(__file__).resolve().parents[1]
    script = """
import cyclopsctl.host as host
import sys
assert "cyclopsctl.loop" not in sys.modules
assert isinstance(host.MEMORY_HEADROOM_MIN_FRACTION, float)
assert 0 < host.MEMORY_HEADROOM_MIN_FRACTION < 1
from cyclopsctl.host import MEMORY_HEADROOM_MIN_FRACTION, wait_for_memory_headroom
assert callable(wait_for_memory_headroom)
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
    )


def test_host_pressure_error_marks_exception():
    from cyclopsctl.loop import _host_pressure_error

    original = AgentRunError("bridge died", kind=RunFailureKind.RUN, exit_code=1)
    wrapped = _host_pressure_error(original, deaths=2)
    assert getattr(wrapped, "is_host_pressure", False) is True