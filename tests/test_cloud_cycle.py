"""Cloud tasks take a cloud cycle in the run loop (task 18)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.config import build_run_config
from cyclopsctl.errors import INTERRUPT_EXIT_CODE
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.cloud_executor import CloudPaths, CloudSdk, load_record
from cyclopsctl.loop import run_cycles
from cyclopsctl.phase_exit import EXIT_CLOUD_TASKS_HELD, resolve_run_exit_code
from cyclopsctl.memory import facts_path, load_facts
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.tasks.cloud_fields import default_result_path
from cyclopsctl.tasks.store import load_tag_tasks, save_tag_tasks
from cursor_sdk import ModelSelection


def _router() -> ModelRouter:
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


class _Run:
    def __init__(self, status: str, result: str = "", *, branch: str = "") -> None:
        self.id = "run-1"
        self.status = status
        self.result = result
        self.branch = branch


class _Agent:
    id = "agent-1"


class _Clock:
    def __init__(self, *, jump: float = 0.0) -> None:
        self.now = 0.0
        self.jump = jump

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += self.jump if self.jump else seconds


def _sdk(script: list[_Run]) -> CloudSdk:
    pending = list(script)

    def create_agent(**_kwargs: Any) -> _Agent:
        return _Agent()

    def send(_agent: Any, _message: Any, *_args: Any, **_kwargs: Any) -> _Run:
        return _Run("created")

    def get_run(_run_id: str, _options: Any = None) -> _Run:
        if not pending:
            raise AssertionError("get_run called with an empty script")
        return pending.pop(0)

    def cancel_run(_run_id: str, *, agent_id: str | None = None) -> None:
        return None

    def resume_agent(agent_id: str, _options: Any = None) -> _Agent:
        return _Agent()

    def list_runs(_agent_id: str, _options: Any = None) -> list[Any]:
        return []

    return CloudSdk(
        create_agent=create_agent,
        send=send,
        get_run=get_run,
        cancel_run=cancel_run,
        resume_agent=resume_agent,
        list_runs=list_runs,
    )


def _seed(root: Path, tasks: list[dict[str, Any]]) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nImplement task 1.\n", encoding="utf-8"
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        tasks,
        tag="master",
        merge=False,
    )


def _config(
    root: Path,
    *,
    cycles: int,
    sentinel: Path,
    timeout_seconds: int = 30,
    cloud_enabled: bool = True,
):
    return build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": "master",
            "verification_run_by": "orchestrator",
            "verification_command": f'python -c "open(r\'{sentinel}\', \'w\').write(\'ran\')"',
        },
        {
            "cloud": {
                "enabled": cloud_enabled,
                "timeout_seconds": timeout_seconds,
                "poll_seconds": 1,
            }
        },
    )


def _local_factory():
    def factory(**_kwargs: Any):
        raise AssertionError("local agent must not be created for a cloud task")

    return factory


def _task(
    task_id: int,
    *,
    executor: str | None,
    depends: list[int] | None = None,
    needs_repo: bool = False,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "id": task_id,
        "title": "Cloud task" if executor == "cloud" else "Local follow-up",
        "description": "Work",
        "status": "pending",
        "dependencies": depends or [],
    }
    if executor == "cloud":
        record["executor"] = "cloud"
        record["executorReason"] = "needs an isolated machine"
        record["needsRepo"] = needs_repo
    return record


def _statuses(root: Path) -> dict[int, str]:
    tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag="master")
    return {int(task["id"]): str(task["status"]) for task in tasks}


def test_finished_cloud_cycle_marks_done_without_local_work(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(root, [_task(1, executor="cloud")])
    result_rel = default_result_path("master", 1)
    sdk = _sdk([_Run("finished", "suite passed", branch="feature/cloud")])

    result = run_cycles(
        _config(root, cycles=1, sentinel=sentinel),
        router=_router(),
        session_factory=_local_factory(),
        cloud_sdk=sdk,
    )

    assert result.completed_cycles == 1
    assert _statuses(root)[1] == "done"
    assert (root / result_rel).read_text(encoding="utf-8") == "suite passed"
    assert not sentinel.exists()
    facts = load_facts(facts_path(root))
    assert any(
        fact.text
        == (
            "task 1 (Cloud task) completed by cloud agent; "
            f"result at {result_rel}; pushed branch feature/cloud"
        )
        for fact in facts
    )


def test_in_progress_cloud_task_blocks_a_dependent_local_task(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(
        root,
        [
            _task(1, executor="cloud"),
            _task(2, executor=None, depends=[1]),
        ],
    )
    sdk = _sdk([_Run("finished", "done remotely")])

    result = run_cycles(
        _config(root, cycles=2, sentinel=sentinel),
        router=_router(),
        session_factory=_session_factory_for_locals(root),
        cloud_sdk=sdk,
    )

    assert result.completed_cycles == 2
    assert [item.task_id for item in result.outcomes] == [1, 2]
    assert _statuses(root)[1] == "done"
    assert _statuses(root)[2] == "done"
    assert not sentinel.exists()


def test_failed_result_text_still_marks_the_task_done(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(root, [_task(1, executor="cloud")])
    sdk = _sdk([_Run("finished", "2 tests failed")])

    result = run_cycles(
        _config(root, cycles=1, sentinel=sentinel),
        router=_router(),
        session_factory=_local_factory(),
        cloud_sdk=sdk,
    )

    assert result.completed_cycles == 1
    assert _statuses(root)[1] == "done"
    text = (root / default_result_path("master", 1)).read_text(encoding="utf-8")
    assert text == "2 tests failed"
    assert not sentinel.exists()


def _session_factory_for_locals(root: Path):
    from tests.test_loop import _make_session_factory

    advance = {"next": 2}

    def on_update(_prompt: str) -> None:
        if advance["next"] <= 3:
            (root / "current-handover-prompt.md").write_text(
                f"# Task ID: {advance['next']}\n\n",
                encoding="utf-8",
            )
            advance["next"] += 1

    return _make_session_factory(root, on_update=on_update)


def _tracking_sdk(script: list[_Run] | None = None) -> tuple[CloudSdk, dict[str, int]]:
    calls = {"create_agent": 0}
    base = _sdk(script or [])

    def create_agent(**kwargs: Any) -> _Agent:
        calls["create_agent"] += 1
        return base.create_agent(**kwargs)

    tracked = CloudSdk(
        create_agent=create_agent,
        send=base.send,
        get_run=base.get_run,
        cancel_run=base.cancel_run,
        resume_agent=base.resume_agent,
        list_runs=base.list_runs,
    )
    return tracked, calls


def _init_git_with_origin(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "test"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    (root / "tracked.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/org/repo.git"],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_disabled_cloud_hold_allows_local_tasks_to_finish(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(
        root,
        [
            _task(1, executor="cloud"),
            _task(2, executor=None),
            _task(3, executor=None),
        ],
    )
    sdk, calls = _tracking_sdk()

    result = run_cycles(
        _config(root, cycles=3, sentinel=sentinel, cloud_enabled=False),
        router=_router(),
        session_factory=_session_factory_for_locals(root),
        cloud_sdk=sdk,
    )

    assert calls["create_agent"] == 0
    assert _statuses(root)[1] == "pending"
    assert _statuses(root)[2] == "done"
    assert _statuses(root)[3] == "done"
    assert len([item for item in result.outcomes if item.task_id == 1]) == 1
    assert result.held[1].reason == "cloud executor is not enabled"
    assert result.completed_cycles == 3
    assert len(result.outcomes) == 3


def test_remote_failure_holds_cloud_task_for_the_rest_of_the_run(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(root, [_task(1, executor="cloud")])
    sdk, _calls = _tracking_sdk([_Run("error")])

    result = run_cycles(
        _config(root, cycles=3, sentinel=sentinel),
        router=_router(),
        session_factory=_local_factory(),
        cloud_sdk=sdk,
    )

    assert _statuses(root)[1] == "pending"
    assert len([item for item in result.outcomes if item.task_id == 1]) == 1
    assert result.completed_cycles == 1
    record_path = root / CloudPaths(root, "master").record_path(1)
    record = load_record(record_path)
    assert record is not None
    assert record.last_error == "error"
    facts = load_facts(facts_path(root))
    assert any("remote failure: error" in fact.text for fact in facts)
    assert 1 in result.held


def test_only_held_cloud_task_stops_with_exit_six_and_non_complete_handover(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(root, [_task(1, executor="cloud")])
    sdk, _calls = _tracking_sdk([_Run("error")])

    result = run_cycles(
        _config(root, cycles=2, sentinel=sentinel),
        router=_router(),
        session_factory=_local_factory(),
        cloud_sdk=sdk,
    )

    captured = capsys.readouterr()
    assert resolve_run_exit_code(result) == EXIT_CLOUD_TASKS_HELD
    assert result.empty_queue is False
    assert "task 1" in captured.out
    assert "error" in captured.out
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "## Status: Task queue complete" not in handover
    assert result.phase_stop == "held"


def test_empty_queue_still_exits_zero_when_no_held_tasks(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(root, [_task(1, executor=None)])
    sdk, _calls = _tracking_sdk()

    result = run_cycles(
        _config(root, cycles=2, sentinel=sentinel, cloud_enabled=False),
        router=_router(),
        session_factory=_session_factory_for_locals(root),
        cloud_sdk=sdk,
    )

    assert resolve_run_exit_code(result) == 0
    assert result.empty_queue is True
    assert _statuses(root)[1] == "done"


def test_dirty_repo_is_committed_and_pushed_before_the_cloud_agent(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    sentinel = root / "verify-ran.txt"
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    _init_git_with_origin(root)
    subprocess.run(
        ["git", "remote", "set-url", "--push", "origin", bare.resolve().as_posix()],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "push", "-u", "origin", "HEAD"], cwd=root, check=True, capture_output=True)
    _seed(root, [_task(1, executor="cloud", needs_repo=True)])
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "seed tasks"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    (root / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    seen: dict[str, Any] = {}
    base = _sdk([_Run("finished", "checked")])

    def create_agent(**kwargs: Any) -> _Agent:
        seen.update(kwargs)
        return base.create_agent(**kwargs)

    sdk = CloudSdk(
        create_agent=create_agent,
        send=base.send,
        get_run=base.get_run,
        cancel_run=base.cancel_run,
        resume_agent=base.resume_agent,
        list_runs=base.list_runs,
    )

    result = run_cycles(
        _config(root, cycles=1, sentinel=sentinel),
        router=_router(),
        session_factory=_local_factory(),
        cloud_sdk=sdk,
    )

    assert result.held == {}
    assert _statuses(root)[1] == "done"
    assert seen["model"].id == "grok-4.7"
    log = subprocess.run(
        ["git", "log", "--name-only", "--pretty=%s"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Publish local work for the cloud agent." in log.stdout
    assert "dirty.txt" in log.stdout
    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert seen["cloud"].repos[0].starting_ref == branch.stdout.strip()
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "current-handover-prompt.md" not in status.stdout


def _interruptible_sdk() -> tuple[CloudSdk, dict[str, int]]:
    calls = {"get_run": 0, "cancel_run": 0, "create_agent": 0}
    base = _sdk([])

    def get_run(_run_id: str, _options: Any = None) -> _Run:
        calls["get_run"] += 1
        if calls["get_run"] == 1:
            return _Run("running")
        raise KeyboardInterrupt

    def cancel_run(_run_id: str, *, agent_id: str | None = None) -> None:
        calls["cancel_run"] += 1

    def create_agent(**kwargs: Any) -> _Agent:
        calls["create_agent"] += 1
        return base.create_agent(**kwargs)

    sdk = CloudSdk(
        create_agent=create_agent,
        send=base.send,
        get_run=get_run,
        cancel_run=cancel_run,
        resume_agent=base.resume_agent,
        list_runs=base.list_runs,
    )
    return sdk, calls


def test_cloud_poll_interrupt_leaves_in_progress_and_reattaches(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    sentinel = root / "verify-ran.txt"
    _seed(root, [_task(1, executor="cloud")])
    record_path = root / CloudPaths(root, "master").record_path(1)
    clock = _Clock(jump=1.0)

    sdk, calls = _interruptible_sdk()
    with pytest.raises(RunInterruptedError) as exc_info:
        run_cycles(
            _config(root, cycles=1, sentinel=sentinel),
            router=_router(),
            session_factory=_local_factory(),
            cloud_sdk=sdk,
            cloud_clock=clock,
            cloud_sleep=clock.sleep,
        )
    assert exc_info.value.exit_code == INTERRUPT_EXIT_CODE
    assert exc_info.value.phase == "cloud"
    assert exc_info.value.run_id == "run-1"
    assert _statuses(root)[1] == "in-progress"
    assert calls["cancel_run"] == 0
    assert calls["create_agent"] == 1
    record = load_record(record_path)
    assert record is not None
    assert record.run_id == "run-1"
    assert not record.completed_at
    assert not record.last_error

    (root / "between-runs.txt").write_text("edited locally\n", encoding="utf-8")
    sdk2, calls2 = _tracking_sdk([_Run("finished", "reattached ok")])

    result = run_cycles(
        _config(root, cycles=1, sentinel=sentinel),
        router=_router(),
        session_factory=_local_factory(),
        cloud_sdk=sdk2,
        cloud_clock=clock,
        cloud_sleep=clock.sleep,
    )

    assert result.completed_cycles == 1
    assert calls2["create_agent"] == 0
    assert _statuses(root)[1] == "done"
    assert (root / default_result_path("master", 1)).read_text(encoding="utf-8") == "reattached ok"
