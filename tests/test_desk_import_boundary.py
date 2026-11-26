"""Desk modules must not pull in SDK / run-loop dependencies at import time."""

from __future__ import annotations

import subprocess
import sys

import pytest

DESK_MODULES = (
    "cyclopsctl.desk",
    "cyclopsctl.desk_run",
    "cyclopsctl.desk_queue",
    "cyclopsctl.desk_tui",
)

FORBIDDEN = (
    "cursor_sdk",
    "cyclopsctl.loop",
    "cyclopsctl.runner",
    "cyclopsctl.session",
    "cyclopsctl.sdk_bridge",
)


def _import_boundary_cmd(module: str) -> str:
    forbidden = ", ".join(repr(m) for m in FORBIDDEN)
    return (
        f"import {module}; import sys; "
        f"bad = [m for m in [{forbidden}] if m in sys.modules]; "
        "assert not bad, f'Forbidden imports: {bad}'"
    )


@pytest.mark.parametrize("module", DESK_MODULES)
def test_desk_module_import_boundary(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _import_boundary_cmd(module)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, (module, result.stdout, result.stderr)