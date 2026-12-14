"""Shared pytest helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest


@pytest.fixture(scope="session", autouse=True)
def _cyclopsctl_no_desk() -> None:
    """Disable desk integration for the whole test session (existing suite isolation)."""
    os.environ["CYCLOPSCTL_NO_DESK"] = "1"

from cyclopsctl.tasks.store import save_tag_tasks
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult

DEFAULT_LOOP_TASK_IDS: tuple[int, ...] = (3, 5, 8, 9, 10, 16, 17, 21, 22)


@pytest.fixture(autouse=True)
def _neutral_console_environment(monkeypatch):
    """Make the suite behave the same inside an IDE terminal and in CI.

    ``launch`` opens ``run`` in a new console window when it detects Cursor /
    VS Code; a test suite running from that terminal must never do so (it
    would start real orchestrator windows). Tests that exercise the detection
    pass an explicit ``env`` mapping instead.
    """
    from cyclopsctl.console import IDE_ENV_VARIABLES

    for name in IDE_ENV_VARIABLES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _no_bridge_store_lookup(monkeypatch):
    """Keep fake errored runs from probing the developer's real agent stores."""
    from cyclopsctl import runner

    monkeypatch.setattr(runner, "lookup_run_error_code", lambda _run_id: None)


@pytest.fixture(autouse=True)
def session_sleeps(monkeypatch) -> list[float]:
    """Record instead of performing the session's instant-failure backoff sleeps.

    Fake agents answer instantly, so an errored fake run looks like a backend
    rejection and triggers the 30 s / 120 s / 300 s resend pauses.
    """
    from cyclopsctl import session

    recorded: list[float] = []
    monkeypatch.setattr(session, "_default_sleep", lambda s: recorded.append(s))
    return recorded


@pytest.fixture(autouse=True)
def _reset_bridge_process_globals():
    """``cyclopsctl run`` configures process-wide bridge settings; isolate tests."""
    from cyclopsctl import sdk_bridge

    sdk_bridge.configure_bridge_timeout_floor(None)
    sdk_bridge.configure_bridge_memory_cap(None)
    sdk_bridge.configure_bridge_log_path(None)
    yield
    sdk_bridge.configure_bridge_timeout_floor(None)
    sdk_bridge.configure_bridge_memory_cap(None)
    sdk_bridge.configure_bridge_log_path(None)


@dataclass
class FakeVerificationRuns:
    """Recorded calls to the (stubbed) orchestrator verification command."""

    calls: list[dict[str, object]] = field(default_factory=list)
    # Exit codes returned in order; the last one repeats.
    exit_codes: list[int] = field(default_factory=lambda: [0])

    def next_exit_code(self) -> int:
        if len(self.exit_codes) > 1:
            return self.exit_codes.pop(0)
        return self.exit_codes[0]


@pytest.fixture(autouse=True)
def fake_verification_runs(request, monkeypatch) -> FakeVerificationRuns:
    """Stub the real subprocess behind cyclopsctl-owned verification.

    Loop tests write handovers with a ``## Verification`` block (``python -m
    pytest``); running that for real inside the temp project would spawn a
    nested pytest per cycle. Tests that need the real runner use the
    ``real_verification`` marker.
    """
    from cyclopsctl import loop
    from cyclopsctl.verification import VerificationResult

    runs = FakeVerificationRuns()
    if request.node.get_closest_marker("real_verification") is not None:
        return runs

    def _fake_run(command: str, *, project_root, log_path, timeout_seconds, **kwargs):
        code = runs.next_exit_code()
        runs.calls.append(
            {
                "command": command,
                "project_root": Path(project_root),
                "log_path": Path(log_path),
                "timeout_seconds": timeout_seconds,
                **kwargs,
            }
        )
        return VerificationResult(
            command=command,
            exit_code=code,
            duration_seconds=0.01,
            log_path=Path(log_path),
            output_tail="" if code == 0 else "test_x FAILED\n1 failed",
        )

    monkeypatch.setattr(loop, "run_verification_command", _fake_run)
    return runs


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "real_verification: run the real verification subprocess"
    )
    repo_root = Path(__file__).resolve().parents[1]
    src = str(repo_root / "src")
    existing = os.environ.get("PYTHONPATH", "")
    parts = [part for part in existing.split(os.pathsep) if part]
    if src not in parts:
        os.environ["PYTHONPATH"] = os.pathsep.join([src, *parts]) if parts else src


def seed_native_tasks(
    root: Path,
    task_ids: tuple[int, ...] = DEFAULT_LOOP_TASK_IDS,
    *,
    tag: str = "master",
) -> None:
    """Seed native ``.cyclopsctl/tasks/tasks.json`` for loop integration tests."""
    tasks = [
        {
            "id": task_id,
            "title": f"Task {task_id}",
            "status": "pending",
            "dependencies": [],
            "modelTier": "low",
        }
        for task_id in task_ids
    ]
    path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(path, tasks, tag=tag, merge=False)


def scripted_next_task(*task_ids: int):
    """Fake ``get_next`` that walks ``task_ids`` and then repeats the last id.

    A successful cycle calls next once for the mismatch check and once to write
    the following handover, so a two-cycle run needs four ids.
    """
    queue = list(task_ids)

    def _next(_root: Path, tag: str | None = None, exclude_task_ids=None):
        _ = tag, exclude_task_ids
        if not queue:
            return NextTaskLookup.empty()
        task_id = queue.pop(0) if len(queue) > 1 else queue[0]
        return NextTaskLookup.from_task(
            NextTaskResult(
                task_id=str(task_id),
                title=f"Task {task_id}",
                status="pending",
                priority="high",
                complexity=8,
                tag="master",
            )
        )

    return _next


@pytest.fixture
def phased_math_queue(tmp_path: Path):
    """Math-shaped queue (orient/calibrate/discover/close, G0–G2) under a temp project root."""
    from tests.fixtures.phased_math_queue import install_phased_math_queue

    root = tmp_path / "phased-math"
    return install_phased_math_queue(root)


@pytest.fixture
def phased_math_queue_factory():
    """Callable ``(tmp_path_subdir, **install_kwargs) -> PhasedMathQueueFixture``."""
    from tests.fixtures.phased_math_queue import install_phased_math_queue

    def _factory(
        parent: Path,
        *,
        subdir: str = "phased-math",
        **kwargs: object,
    ):
        root = parent / subdir
        return install_phased_math_queue(root, **kwargs)

    return _factory
