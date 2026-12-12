"""One immediate rerun of an ordinary orchestrator verification failure."""

from __future__ import annotations

import subprocess
from pathlib import Path

from cyclopsctl.config import build_run_config
from cyclopsctl.logging import CycleLogger
from cyclopsctl.loop import _run_orchestrator_verification
from cyclopsctl.memory import load_facts, facts_path
from cyclopsctl.runner import SendRunResult
from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.tui import RichCycleLogger, RunDashboardState, format_suite_step_label
from cyclopsctl.verification import VerificationResult


class _Session:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def run_verify_fix(self, prompt: str) -> SendRunResult:
        self.prompts.append(prompt)
        return SendRunResult(agent_id="agent-1", run_id="fix-1", status="finished")


class _Runner:
    """Scripted stand-in for ``run_verification_command``. The last spec repeats."""

    def __init__(self, specs: list[dict]) -> None:
        self.specs = list(specs)
        self.calls: list[dict] = []
        self.on_call = None

    def __call__(self, command: str, *, project_root, log_path, timeout_seconds, **kwargs):
        spec = self.specs.pop(0) if len(self.specs) > 1 else self.specs[0]
        self.calls.append(
            {
                "command": command,
                "project_root": Path(project_root),
                "log_path": Path(log_path),
                "timeout_seconds": timeout_seconds,
                **kwargs,
            }
        )
        if self.on_call is not None:
            self.on_call(len(self.calls))
        return VerificationResult(
            command=command,
            exit_code=spec.get("exit_code", 1),
            duration_seconds=0.2,
            log_path=Path(log_path),
            output_tail=spec.get("tail", "test_x FAILED"),
            timed_out=spec.get("timed_out", False),
            interrupted=spec.get("interrupted", False),
            launch_error=spec.get("launch_error"),
        )


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\n## Verification\n\n```bash\npython -m pytest\n```\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True)
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    return root.resolve()


def _config(root: Path, **extra):
    return build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "verification_command": "python -m pytest",
            **extra,
        }
    )


def _task() -> NextTaskResult:
    return NextTaskResult(
        task_id="8",
        title="Flake retry",
        status="in-progress",
        priority="high",
        complexity=6,
        tag="master",
    )


def _impl() -> SendRunResult:
    return SendRunResult(agent_id="agent-1", run_id="impl-1", status="finished")


def _run(root: Path, runner: _Runner, *, config=None, logger=None):
    session = _Session()
    result = _run_orchestrator_verification(
        config or _config(root),
        session=session,
        task=_task(),
        cycle_number=1,
        impl=_impl(),
        log=logger or CycleLogger(),
        interrupt=None,
        state_tracker=None,
    )
    return result, session


def test_exit_1_then_0_skips_fix_agent_and_records_flaky_fact(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    runner = _Runner([{"exit_code": 1, "tail": "flake"}, {"exit_code": 0, "tail": ""}])
    state = RunDashboardState()
    logger = RichCycleLogger(state=state, _monotonic=lambda: 10.0)
    seen: list[str] = []

    def _on_call(count: int) -> None:
        if count == 2:
            seen.append(format_suite_step_label(state, now=10.0))

    runner.on_call = _on_call
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)

    result, session = _run(root, runner, logger=logger)
    assert result is not None and result.passed
    assert session.prompts == []
    assert [call["log_path"].name for call in runner.calls] == [
        "verify-cycle-1.log",
        "verify-cycle-1-flake.log",
    ]
    assert seen and "flake re-run" in seen[0]
    assert "verify-cycle-1-flake.log" in seen[0]
    assert "fix" not in seen[0]
    facts = load_facts(facts_path(root))
    assert len(facts) == 1
    assert facts[0].text == (
        "Task 8: verification failed once and passed on an immediate rerun with no agent fix."
    )
    assert "verification" in facts[0].tags
    assert "flaky" in facts[0].tags
    assert facts[0].source_task == 8


def test_exit_1_twice_calls_fix_agent_and_does_not_flake_retry_the_rerun(
    tmp_path: Path, monkeypatch
):
    root = _tree(tmp_path)
    runner = _Runner(
        [
            {"exit_code": 1, "tail": "first"},
            {"exit_code": 1, "tail": "repeat-still-red"},
            {"exit_code": 1, "tail": "after-fix"},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    _result, session = _run(root, runner)
    assert len(session.prompts) == 1
    assert "repeat-still-red" in session.prompts[0]
    assert "verify-cycle-1-flake.log" in session.prompts[0]
    assert [call["log_path"].name for call in runner.calls] == [
        "verify-cycle-1.log",
        "verify-cycle-1-flake.log",
        "verify-cycle-1-fix1.log",
    ]


def test_existing_flake_log_uses_r2_suffix(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    stale = root / ".cyclopsctl" / "logs" / "verify-cycle-1-flake.log"
    stale.parent.mkdir(parents=True)
    stale.write_text("previous repeat\n", encoding="utf-8")
    runner = _Runner([{"exit_code": 1}, {"exit_code": 0}])
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    _run(root, runner)
    assert runner.calls[1]["log_path"].name == "verify-cycle-1-flake-r2.log"
    assert stale.read_text(encoding="utf-8") == "previous repeat\n"


def test_timeout_interrupt_and_launch_failure_do_not_repeat(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    cfg = _config(root, verification_max_fix_attempts=0)
    cases = [
        {"exit_code": 1, "timed_out": True},
        {"exit_code": 1, "interrupted": True},
        {"exit_code": None, "launch_error": "missing cwd"},
    ]
    for spec in cases:
        runner = _Runner([spec])
        monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
        result, session = _run(root, runner, config=cfg)
        assert len(runner.calls) == 1
        assert session.prompts == []
        assert result is not None and not result.passed


def test_agent_and_off_modes_do_not_retry(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    for run_by in ("agent", "off"):
        runner = _Runner([{"exit_code": 1}, {"exit_code": 0}])
        monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
        result, session = _run(root, runner, config=_config(root, verification_run_by=run_by))
        assert result is None
        assert runner.calls == []
        assert session.prompts == []


def _init_git(root: Path) -> None:
    env = {
        **__import__("os").environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True, env=env)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "commit", "-q", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
        env=env,
    )


def test_verify_fix_with_zero_edits_skips_post_fix_rerun(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    try:
        _init_git(root)
    except (OSError, subprocess.CalledProcessError):
        import pytest

        pytest.skip("git not available")
    runner = _Runner([{"exit_code": 1, "tail": "a"}, {"exit_code": 1, "tail": "b"}])
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    result, session = _run(root, runner)
    assert result is not None and not result.passed
    assert len(session.prompts) == 1
    assert [call["log_path"].name for call in runner.calls] == [
        "verify-cycle-1.log",
        "verify-cycle-1-flake.log",
    ]


def test_verify_fix_editing_dirty_file_triggers_post_fix_rerun(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    try:
        _init_git(root)
    except (OSError, subprocess.CalledProcessError):
        import pytest

        pytest.skip("git not available")
    dirty = root / "dirty.txt"
    dirty.write_text("before fix\n", encoding="utf-8")

    class _EditingSession(_Session):
        def run_verify_fix(self, prompt: str) -> SendRunResult:
            dirty.write_text("after fix\n", encoding="utf-8")
            return super().run_verify_fix(prompt)

    runner = _Runner(
        [
            {"exit_code": 1, "tail": "first"},
            {"exit_code": 1, "tail": "flake"},
            {"exit_code": 0, "tail": ""},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    session = _EditingSession()
    result = _run_orchestrator_verification(
        _config(root),
        session=session,
        task=_task(),
        cycle_number=1,
        impl=_impl(),
        log=CycleLogger(),
        interrupt=None,
        state_tracker=None,
    )
    assert result is not None and result.passed
    assert [call["log_path"].name for call in runner.calls] == [
        "verify-cycle-1.log",
        "verify-cycle-1-flake.log",
        "verify-cycle-1-fix1.log",
    ]


def test_flake_retry_disabled_skips_flake_run(tmp_path: Path, monkeypatch):
    root = _tree(tmp_path)
    runner = _Runner(
        [
            {"exit_code": 1, "tail": "only"},
            {"exit_code": 0, "tail": ""},
        ]
    )
    monkeypatch.setattr("cyclopsctl.loop.run_verification_command", runner)
    result, session = _run(
        root,
        runner,
        config=_config(root, verification_flake_retry=False),
    )
    assert result is not None and result.passed
    assert len(session.prompts) == 1
    assert [call["log_path"].name for call in runner.calls] == [
        "verify-cycle-1.log",
        "verify-cycle-1-fix1.log",
    ]
