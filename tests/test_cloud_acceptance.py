"""PRD cloud acceptance: enabled run, disabled run, dirty tree then push."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cyclopsctl.capabilities import (
    check_queue_capabilities,
    format_parse_outcome_lines,
)
from cyclopsctl.config import build_run_config
from cyclopsctl.loop import run_cycles
from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import EXIT_CLOUD_TASKS_HELD, resolve_run_exit_code
from cyclopsctl.prompt import EXTERNAL_AGENT_RESULTS_HEADING
from cyclopsctl.routing import ComplexityReport, ModelRouter
from cyclopsctl.session import CycleSession
from cyclopsctl.tasks.cloud_fields import default_result_path
from cyclopsctl.tasks.store import TaskStore, load_tag_tasks
from cursor_sdk import ModelSelection

from tests.test_loop import _FakeAgent

TAG = "master"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "cloud_acceptance_queue" / "tasks.json"
TASK3_RESULT = default_result_path(TAG, 3)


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
    def __init__(self, status: str, result: str = "") -> None:
        self.id = "run-cloud"
        self.status = status
        self.result = result
        self.branch = ""


class _Agent:
    id = "cloud-agent"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Git:
    """Answers origin, dirty, and contains checks without a real repository."""

    def __init__(self, *, dirty: bool) -> None:
        self.dirty = dirty

    def __call__(self, args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        command = args[1] if len(args) > 1 else ""
        stdout = ""
        if command == "remote":
            stdout = "https://github.com/example/cloud-acceptance.git\n"
        elif command == "status":
            stdout = " M README.md\n" if self.dirty else ""
        elif command == "commit":
            self.dirty = False
        elif command == "branch":
            stdout = "  origin/master\n"
        elif command == "rev-parse":
            stdout = "abc123def456\n"
        return subprocess.CompletedProcess(args, 0, stdout, "")


def _install_git(monkeypatch: pytest.MonkeyPatch, git: _Git) -> None:
    import cyclopsctl.capabilities as capabilities
    import cyclopsctl.cloud_executor as cloud_executor

    real_execute = cloud_executor.execute_cloud_task
    real_caps = capabilities.check_queue_capabilities

    def execute(*args: Any, **kwargs: Any):
        kwargs.setdefault("run_git", git)
        return real_execute(*args, **kwargs)

    def caps(*args: Any, **kwargs: Any):
        kwargs.setdefault("run_git", git)
        return real_caps(*args, **kwargs)

    monkeypatch.setattr(cloud_executor, "execute_cloud_task", execute)
    monkeypatch.setattr(capabilities, "check_queue_capabilities", caps)


def _sdk(script: list[_Run]) -> tuple[Any, dict[str, int]]:
    from cyclopsctl.cloud_executor import CloudSdk

    pending = list(script)
    calls = {"create_agent": 0}

    def create_agent(**_kwargs: Any) -> _Agent:
        calls["create_agent"] += 1
        return _Agent()

    def send(_agent: Any, _message: Any, *_args: Any, **_kwargs: Any) -> _Run:
        return _Run("created")

    def get_run(_run_id: str, _options: Any = None) -> _Run:
        if not pending:
            raise AssertionError("get_run called with an empty script")
        return pending.pop(0)

    def cancel_run(_run_id: str, *, agent_id: str | None = None) -> None:
        return None

    def resume_agent(_agent_id: str, _options: Any = None) -> _Agent:
        return _Agent()

    def list_runs(_agent_id: str, _options: Any = None) -> list[Any]:
        return []

    sdk = CloudSdk(
        create_agent=create_agent,
        send=send,
        get_run=get_run,
        cancel_run=cancel_run,
        resume_agent=resume_agent,
        list_runs=list_runs,
    )
    return sdk, calls


def _install_queue(root: Path) -> None:
    (root / "prompts").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 1\n\nCloud acceptance.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    reports = root / ".cyclopsctl" / "reports"
    reports.mkdir(parents=True)
    (reports / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    tasks_path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True)
    tasks_path.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    (tasks_path.parent / "state.json").write_text(
        json.dumps({"currentTag": TAG}) + "\n", encoding="utf-8"
    )


def _config(root: Path, *, cycles: int, enabled: bool):
    return build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "sequential",
            "tag": TAG,
            "verification_run_by": "off",
        },
        {"cloud": {"enabled": enabled, "timeout_seconds": 30, "poll_seconds": 1}},
    )


def _statuses(root: Path) -> dict[int, str]:
    tasks = load_tag_tasks(root / ".cyclopsctl" / "tasks" / "tasks.json", tag=TAG)
    return {int(task["id"]): str(task["status"]) for task in tasks}


def _local_session_factory(root: Path, captured: dict[str, str]):
    class _Session(CycleSession):
        def start_implementation(self, prompt: str):
            if "# Task ID: 4" in prompt:
                captured["task4"] = prompt
            return super().start_implementation(prompt)

    def factory(**kwargs: Any) -> CycleSession:
        return _Session(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _FakeAgent(),
        )

    return factory


def _parse_report(root: Path, config, git: _Git) -> str:
    store = TaskStore(root)
    caps = check_queue_capabilities(store, TAG, config, root, run_git=git)
    tasks = store.load_tag_tasks(TAG)
    return "\n".join(format_parse_outcome_lines(caps, None, tasks))


def test_enabled_clean_run_completes_all_six(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    _install_queue(root)
    git = _Git(dirty=False)
    _install_git(monkeypatch, git)
    sdk, calls = _sdk([_Run("finished", "page rendered"), _Run("finished", "install ok")])
    captured: dict[str, str] = {}

    result = run_cycles(
        _config(root, cycles=6, enabled=True),
        router=_router(),
        session_factory=_local_session_factory(root, captured),
        cloud_sdk=sdk,
        cloud_clock=_Clock(),
        cloud_sleep=_Clock().sleep,
    )

    assert resolve_run_exit_code(result) == 0
    assert _statuses(root) == {1: "done", 2: "done", 3: "done", 4: "done", 5: "done", 6: "done"}
    assert calls["create_agent"] == 2
    assert "task4" in captured
    assert EXTERNAL_AGENT_RESULTS_HEADING in captured["task4"]
    assert TASK3_RESULT in captured["task4"]


def test_disabled_cloud_completes_locals_and_exits_six(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _install_queue(root)
    git = _Git(dirty=False)
    _install_git(monkeypatch, git)
    config = _config(root, cycles=6, enabled=False)
    report = _parse_report(root, config, git)
    assert "2 tasks" in report
    assert "cloud agent" in report
    assert "[cloud] is not enabled" in report

    sdk, calls = _sdk([])
    result = run_cycles(
        config,
        router=_router(),
        session_factory=_local_session_factory(root, {}),
        cloud_sdk=sdk,
        cloud_clock=_Clock(),
        cloud_sleep=_Clock().sleep,
    )

    captured = capsys.readouterr()
    assert resolve_run_exit_code(result) == EXIT_CLOUD_TASKS_HELD
    assert _statuses(root) == {
        1: "done",
        2: "done",
        3: "pending",
        4: "pending",
        5: "done",
        6: "pending",
    }
    assert calls["create_agent"] == 0
    assert "task 3" in captured.out
    assert "task 6" in captured.out
    assert "not enabled" in captured.out


def test_dirty_tree_is_published_before_the_clean_machine_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    _install_queue(root)
    git = _Git(dirty=True)
    _install_git(monkeypatch, git)
    sdk, calls = _sdk([_Run("finished", "page rendered"), _Run("finished", "clean machine ok")])
    clock = _Clock()

    result = run_cycles(
        _config(root, cycles=6, enabled=True),
        router=_router(),
        session_factory=_local_session_factory(root, {}),
        cloud_sdk=sdk,
        cloud_clock=clock,
        cloud_sleep=clock.sleep,
    )
    captured = capsys.readouterr()

    assert resolve_run_exit_code(result) == 0
    assert _statuses(root) == {task_id: "done" for task_id in range(1, 7)}
    assert calls["create_agent"] == 2
    assert git.dirty is False
    assert "commits and pushes" in captured.err
