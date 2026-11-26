"""Import isolation and non-blocking ``try_lock`` API for ``tasks.lock``."""

from __future__ import annotations

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from cyclopsctl.tasks.lock import release_lock, try_lock


def test_import_lock_does_not_load_sdk_modules() -> None:
    cmd = (
        'import cyclopsctl.tasks.lock; import sys; '
        "assert 'cursor_sdk' not in sys.modules"
    )
    result = subprocess.run(
        [sys.executable, "-c", cmd],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)


def test_try_lock_acquires_and_releases(tmp_path: Path) -> None:
    target = tmp_path / "tasks.json"
    assert try_lock(target) is True
    release_lock(target)
    assert try_lock(target) is True
    release_lock(target)


def test_try_lock_false_while_other_thread_holds(tmp_path: Path) -> None:
    target = tmp_path / "tasks.json"
    entered = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        assert try_lock(target) is True
        entered.set()
        release.wait(5)
        release_lock(target)

    t = threading.Thread(target=_holder)
    t.start()
    assert entered.wait(5)
    try:
        assert try_lock(target) is False
    finally:
        release.set()
    t.join(5)
    assert try_lock(target) is True
    release_lock(target)


def test_try_lock_public_api_exports() -> None:
    import cyclopsctl.tasks.lock as lock_mod

    for name in ("try_lock", "release_lock", "try_lock_fd", "unlock_fd"):
        assert name in lock_mod.__all__
        assert hasattr(lock_mod, name)