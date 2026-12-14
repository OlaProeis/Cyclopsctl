"""Path-breach reopen baseline, uncommitted-owner guard, and reopen-note injection."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from cyclopsctl.task_commit import (
    ReopenUncommittedOwnerError,
    commit_baseline_path,
    reopen_note_path,
)


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit_repo(tmp_path: Path) -> Path:
    from cyclopsctl.tasks.store import save_tag_tasks

    root = tmp_path / "repo"
    root.mkdir()
    _git_init(root)
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 4\n\nImplement task 4.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 3,
                "title": "Assemble tracks",
                "status": "done",
                "dependencies": [],
                "paths": ["shared/radar-types/src/assemble.rs"],
            },
            {
                "id": 4,
                "title": "Publish tracks",
                "status": "pending",
                "dependencies": ["3"],
                "paths": ["services/radar-collector/src/lib.rs"],
            },
            {
                "id": 13,
                "title": "Next task",
                "status": "pending",
                "dependencies": [],
                "paths": ["src/next.py"],
            },
        ],
        tag="master",
        merge=False,
    )
    subprocess.run(["git", "add", "--", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    return root.resolve()


def _commit_config(root: Path, **extra):
    from cyclopsctl.config import build_run_config

    return build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "tag": "master",
            "plain": True,
            "commit_per_task": True,
            **extra,
        }
    )


def _run_commit_cycle(root: Path, cfg, *, on_send=None, sent: list[str] | None = None):
    from cursor_sdk import ModelSelection, RunResult

    from cyclopsctl.loop import run_cycles
    from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
    from cyclopsctl.routing import ComplexityReport, ModelRouter
    from cyclopsctl.session import CycleSession

    class _FakeRun:
        def __init__(self, run_id: str, agent_id: str) -> None:
            self.id = run_id
            self.agent_id = agent_id

        def wait(self) -> RunResult:
            return RunResult(id=self.id, agent_id=self.agent_id, status="finished")

    class _WritingAgent:
        def __init__(self) -> None:
            self.agent_id = "agent-reopen"
            self.sent: list[str] = []

        def send(self, prompt: str) -> _FakeRun:
            if sent is not None:
                sent.append(prompt)
            if on_send is not None:
                on_send(prompt, len(self.sent))
            self.sent.append(prompt)
            return _FakeRun(f"run-{len(self.sent)}", self.agent_id)

        def close(self) -> None:
            pass

    def session_factory(**kwargs) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _WritingAgent(),
        )

    router = ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={3: 3, 4: 3, 13: 3}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )

    return run_cycles(
        cfg,
        router=router,
        session_factory=session_factory,
        sleep_fn=lambda _s: None,
    )


def _task_status(root: Path, task_id: int) -> str:
    document = json.loads(
        (root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    for task in document["master"]["tasks"]:
        if task["id"] == task_id:
            return task["status"]
    raise AssertionError(f"missing task {task_id}")


def test_reopen_deletes_caller_baseline_and_injects_reopen_context(tmp_path: Path) -> None:
    root = _commit_repo(tmp_path)
    prompts: list[str] = []

    caller_breach = {"once": False}

    def on_send(prompt: str, index: int) -> None:
        if "# Task ID: 4" in prompt:
            lib = root / "services/radar-collector/src/lib.rs"
            lib.parent.mkdir(parents=True, exist_ok=True)
            lib.write_text("lib\n", encoding="utf-8")
            if not caller_breach["once"]:
                caller_breach["once"] = True
                assemble = root / "shared/radar-types/src/assemble.rs"
                assemble.parent.mkdir(parents=True, exist_ok=True)
                assemble.write_text("epoch\n", encoding="utf-8")
        elif "# Task ID: 3" in prompt:
            assemble = root / "shared/radar-types/src/assemble.rs"
            assemble.write_text("epoch fixed\n", encoding="utf-8")

    result = _run_commit_cycle(
        root,
        _commit_config(root, cycles=2, verification_run_by="off"),
        on_send=on_send,
        sent=prompts,
    )
    assert result.completed_cycles == 2
    assert result.completed_tasks == 2
    assert result.reopen_attempts == 1
    assert result.outcomes[0].verification_result == "reopened"
    assert any(
        outcome.task_id == 4 and outcome.verification_result != "reopened"
        for outcome in result.outcomes
    )
    assert _task_status(root, 4) == "done"
    repair = json.loads(
        (root / ".cyclopsctl" / "logs" / "path-repair.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[0]
    )
    assert repair["action"] == "reopened"
    assert repair["reopened_task_ids"] == [3]

    owner_prompt = next(p for p in prompts if "# Task ID: 3" in p and "## Reopen context" in p)
    assert "Task **4** (Publish tracks)" in owner_prompt
    assert "shared/radar-types/src/assemble.rs" in owner_prompt
    assert "assemble.rs" in owner_prompt or "epoch" in owner_prompt

    assert not reopen_note_path(root, "master", 3).exists()
    assert _task_status(root, 3) == "done"


def test_uncommitted_owner_escalates_without_reopen(
    tmp_path: Path,
    fake_verification_runs,
) -> None:
    root = _commit_repo(tmp_path)
    assemble = root / "shared/radar-types/src/assemble.rs"
    assemble.parent.mkdir(parents=True, exist_ok=True)
    assemble.write_text("committed\n", encoding="utf-8")
    subprocess.run(["git", "add", "--", "shared/radar-types/src/assemble.rs"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-m", "add assemble"], cwd=root, check=True, capture_output=True)

    reopen_count = {"n": 0}

    def on_send(prompt: str, index: int) -> None:
        if "# Task ID: 4" in prompt and index == 0:
            lib = root / "services/radar-collector/src/lib.rs"
            lib.parent.mkdir(parents=True, exist_ok=True)
            lib.write_text("lib\n", encoding="utf-8")
            assemble.write_text("caller edit\n", encoding="utf-8")
            reopen_count["n"] += 1
        elif "# Task ID: 3" in prompt and index == 0:
            if reopen_count["n"] == 0:
                assemble.write_text("caller edit\n", encoding="utf-8")
            else:
                assemble.unlink(missing_ok=True)

    # Verification runs for the reopened owner (twice), not for reopen cycles.
    fake_verification_runs.exit_codes = [1, 1]

    with pytest.raises(ReopenUncommittedOwnerError) as caught:
        _run_commit_cycle(
            root,
            _commit_config(
                root,
                cycles=3,
                verification_run_by="orchestrator",
                verification_command="python -m pytest",
                verification_max_fix_attempts=0,
                verification_on_failure="continue",
            ),
            on_send=on_send,
        )
    assert caught.value.incident_key == "reopen_uncommitted_owner"
    assert caught.value.owner_task_ids == (3,)
    assert _task_status(root, 3) == "done"
    assert _task_status(root, 4) == "in-progress"
    assert not reopen_note_path(root, "master", 3).exists()


def test_loop_reopen_triggers_escalation(tmp_path: Path) -> None:
    from cursor_sdk import ModelSelection, RunResult

    from cyclopsctl.loop import run_cycles
    from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
    from cyclopsctl.routing import ComplexityReport, ModelRouter
    from cyclopsctl.session import CycleSession

    root = _commit_repo(tmp_path)

    class _RouteRecordingRouter(ModelRouter):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.calls: list[tuple[int, str | None]] = []

        def route(self, task_id: int, *, min_tier=None):
            self.calls.append((task_id, min_tier))
            return super().route(task_id, min_tier=min_tier)

    router = _RouteRecordingRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={3: 3, 4: 3, 13: 3}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )

    caller_breach = {"once": False}

    def on_send(prompt: str, index: int) -> None:
        if "# Task ID: 4" in prompt:
            lib = root / "services/radar-collector/src/lib.rs"
            lib.parent.mkdir(parents=True, exist_ok=True)
            lib.write_text("lib\n", encoding="utf-8")
            if not caller_breach["once"]:
                caller_breach["once"] = True
                assemble = root / "shared/radar-types/src/assemble.rs"
                assemble.parent.mkdir(parents=True, exist_ok=True)
                assemble.write_text("epoch\n", encoding="utf-8")
        elif "# Task ID: 3" in prompt:
            assemble = root / "shared/radar-types/src/assemble.rs"
            assemble.write_text("epoch fixed\n", encoding="utf-8")

    class _WritingAgent:
        def __init__(self) -> None:
            self.agent_id = "agent-reopen"
            self.sent: list[str] = []

        def send(self, prompt: str):
            on_send(prompt, len(self.sent))
            self.sent.append(prompt)

            class _Run:
                id = f"run-{len(self.sent)}"
                agent_id = self.agent_id

                def wait(self) -> RunResult:
                    return RunResult(id=self.id, agent_id=self.agent_id, status="finished")

            return _Run()

        def close(self) -> None:
            pass

    result = run_cycles(
        _commit_config(root, cycles=2, verification_run_by="off"),
        router=router,
        session_factory=lambda **kwargs: CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _WritingAgent(),
        ),
        sleep_fn=lambda _s: None,
    )
    assert result.reopen_attempts == 1
    owner_mins = [min_tier for task_id, min_tier in router.calls if task_id == 3]
    assert "medium" in owner_mins