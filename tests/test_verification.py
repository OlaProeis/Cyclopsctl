"""Tests for orchestrator-owned verification (``verification.py`` + loop wiring)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from cyclopsctl.budget import BudgetConfig
from cyclopsctl.config import ConfigError, build_run_config, load_run_config
from cyclopsctl.verification import (
    VerificationConfig,
    VerificationConfigError,
    VerificationResult,
    build_verification_fix_prompt,
    format_verification_summary,
    parse_verification_config,
    run_verification_command,
    verification_log_path,
)


# --- config ------------------------------------------------------------------


def test_defaults_orchestrator_owns_verification_every_cycle():
    cfg = parse_verification_config({}, {})
    assert cfg.run_by == "orchestrator"
    assert cfg.orchestrator_runs and not cfg.agent_runs
    assert cfg.command is None
    assert cfg.every_n_cycles == 1
    assert cfg.timeout_minutes == 30
    assert cfg.timeout_seconds == 1800.0
    assert cfg.max_fix_attempts == 1
    assert cfg.on_failure == "continue"
    assert cfg.due(1) and cfg.due(7)


def test_every_n_cycles_and_off_modes():
    cfg = parse_verification_config({}, {"verification": {"every_n_cycles": 3}})
    assert not cfg.due(1) and not cfg.due(2) and cfg.due(3) and cfg.due(6)
    off = parse_verification_config({}, {"verification": {"run_by": "off"}})
    assert not off.due(3)
    agent = parse_verification_config({}, {"verification": {"run_by": "agent"}})
    assert agent.agent_runs and not agent.due(1)


def test_cli_overrides_and_zero_timeout_disables():
    cfg = parse_verification_config(
        {"verification_timeout_minutes": 0, "verification_command": "cargo test --lib"},
        {"verification": {"timeout_minutes": 15, "command": "cargo test", "max_fix_attempts": 2}},
    )
    assert cfg.timeout_minutes is None
    assert cfg.command == "cargo test --lib"
    assert cfg.max_fix_attempts == 2


@pytest.mark.parametrize(
    "section",
    [
        {"run_by": "nobody"},
        {"on_failure": "explode"},
        {"every_n_cycles": 0},
        {"max_fix_attempts": -1},
        {"timeout_minutes": "soon"},
        {"unknown_key": 1},
    ],
)
def test_invalid_values_rejected(section: dict):
    with pytest.raises(VerificationConfigError):
        parse_verification_config({}, {"verification": section})


def test_run_config_carries_verification_and_reports_errors(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}', encoding="utf-8"
    )
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        f"""
project_root = "{root.as_posix()}"
cycles = 1
current_handover = "current-handover-prompt.md"
update_handover = "update-handover-prompt.md"

[verification]
run_by = "orchestrator"
command = "cargo test --workspace"
every_n_cycles = 2
on_failure = "stop"
""",
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path, project_root=root)
    assert cfg.verification.command == "cargo test --workspace"
    assert cfg.verification.every_n_cycles == 2
    assert cfg.verification.stop_on_failure

    toml_path.write_text(
        f"""
project_root = "{root.as_posix()}"
cycles = 1
current_handover = "current-handover-prompt.md"
update_handover = "update-handover-prompt.md"

[verification]
run_by = "maybe"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="verification.run_by"):
        load_run_config(config_path=toml_path, project_root=root)


def test_format_summary_variants():
    assert "off" in format_verification_summary(VerificationConfig(run_by="off"))
    assert "agent runs" in format_verification_summary(VerificationConfig(run_by="agent"))
    text = format_verification_summary(
        VerificationConfig(command="cargo test", every_n_cycles=2, timeout_minutes=None)
    )
    assert "`cargo test`" in text and "every 2 cycles" in text and "no timeout" in text


def test_verify_fix_phase_uses_implementation_budget():
    budget = BudgetConfig(implementation_timeout_minutes=90, update_timeout_minutes=10)
    assert budget.phase_timeout_minutes("verify-fix") == 90
    assert budget.phase_timeout_minutes("update") == 10
    assert budget.for_phase("verify-fix").deadline_seconds == 90 * 60


# --- runner ------------------------------------------------------------------


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


@pytest.mark.real_verification
def test_run_verification_command_passes_and_logs(tmp_path: Path):
    log_path = tmp_path / "logs" / "verify.log"
    result = run_verification_command(
        _py("print('ok 1 passed')"),
        project_root=tmp_path,
        log_path=log_path,
        timeout_seconds=60,
    )
    assert result.passed
    assert result.exit_code == 0
    assert result.log_path == log_path
    text = log_path.read_text(encoding="utf-8")
    assert "ok 1 passed" in text
    assert "exit code: 0" in text
    assert "ok 1 passed" in result.output_tail


@pytest.mark.real_verification
def test_run_verification_command_failure_has_tail(tmp_path: Path):
    result = run_verification_command(
        _py("import sys; print('test_x FAILED'); sys.exit(3)"),
        project_root=tmp_path,
        log_path=tmp_path / "verify.log",
        timeout_seconds=60,
    )
    assert not result.passed
    assert result.exit_code == 3
    assert "test_x FAILED" in result.output_tail
    assert "exited with code 3" in result.describe()


@pytest.mark.real_verification
def test_run_verification_command_timeout_kills_tree(tmp_path: Path):
    result = run_verification_command(
        _py("import time; print('start', flush=True); time.sleep(30)"),
        project_root=tmp_path,
        log_path=tmp_path / "verify.log",
        timeout_seconds=1,
        poll_seconds=0.2,
    )
    assert not result.passed
    assert result.timed_out
    assert result.exit_code is None
    assert "timed out" in result.describe()
    assert result.duration_seconds < 20


@pytest.mark.real_verification
def test_run_verification_command_stop_requested(tmp_path: Path):
    polls = {"n": 0}

    def _stop() -> bool:
        polls["n"] += 1
        return polls["n"] >= 2

    result = run_verification_command(
        _py("import time; time.sleep(30)"),
        project_root=tmp_path,
        log_path=tmp_path / "verify.log",
        timeout_seconds=None,
        stop_requested=_stop,
        poll_seconds=0.2,
    )
    assert result.interrupted and not result.passed
    assert "interrupted" in result.describe()


@pytest.mark.real_verification
def test_run_verification_command_missing_cwd_reports_launch_error(tmp_path: Path):
    result = run_verification_command(
        "echo hi",
        project_root=tmp_path / "does-not-exist",
        log_path=tmp_path / "verify.log",
        timeout_seconds=10,
    )
    assert not result.passed
    assert result.launch_error


def test_log_path_and_fix_prompt(tmp_path: Path):
    assert verification_log_path(tmp_path, 4) == tmp_path / ".cyclopsctl" / "logs" / "verify-cycle-4.log"
    assert verification_log_path(tmp_path, 4, attempt=2).name == "verify-cycle-4-fix2.log"
    result = VerificationResult(
        command="cargo test",
        exit_code=101,
        duration_seconds=12.0,
        log_path=tmp_path / "v.log",
        output_tail="thread 'x' panicked",
    )
    prompt = build_verification_fix_prompt(result, task_id=13, attempt=1, max_attempts=2)
    assert "Task 13" in prompt
    assert "1/2" in prompt
    assert "Do NOT run the full suite" in prompt
    assert "thread 'x' panicked" in prompt
    assert str(tmp_path / "v.log") in prompt


# --- loop wiring ---------------------------------------------------------------


@pytest.fixture
def project_tree(tmp_path: Path) -> Path:
    from tests.conftest import seed_native_tasks

    root = tmp_path / "repo"
    root.mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\nImplement task 8.\n\n## Verification\n\n```bash\ncargo test\n```\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n\nBookkeeping.\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 8, "complexityScore": 8}]}',
        encoding="utf-8",
    )
    seed_native_tasks(root)
    return root.resolve()


def _config(project_tree: Path, **extra):
    return build_run_config(
        {
            "cycles": 1,
            "project_root": project_tree,
            "first_prompt": project_tree / "first.md",
            "current_handover": project_tree / "current-handover-prompt.md",
            "update_handover": project_tree / "update-handover-prompt.md",
            "task_source": "handover",
            **extra,
        }
    )


def _run_one_cycle(project_tree: Path, cfg, *, agent_cls=None):
    from tests.conftest import scripted_next_task
    from tests.test_retry import _FakeAgent, _make_session_factory, _router
    from cyclopsctl.loop import run_cycles

    sent: list[tuple[str, str]] = []

    class _Recording(_FakeAgent):
        def send(self, prompt: str):
            run = super().send(prompt)
            sent.append((self.agent_id, prompt))
            return run

    result = run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 8, 9),
        router=_router(),
        session_factory=_make_session_factory(project_tree, agent_factory=agent_cls or _Recording),
        sleep_fn=lambda _s: None,
    )
    return result, sent


def _fix_prompts(sent: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(agent, p) for agent, p in sent if p.startswith("# Verification failed")]


def test_loop_runs_verification_once_between_phases(project_tree: Path, fake_verification_runs):
    cfg = _config(project_tree)
    result, sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1
    assert len(fake_verification_runs.calls) == 1
    call = fake_verification_runs.calls[0]
    assert call["command"] == "cargo test"
    assert call["project_root"] == project_tree
    assert call["log_path"] == project_tree / ".cyclopsctl" / "logs" / "verify-cycle-1.log"
    assert call["timeout_seconds"] == 30 * 60
    assert call["max_memory_bytes"] == cfg.resources.max_memory_bytes
    # No fix follow-up on green; the update prompt follows the implementation.
    assert _fix_prompts(sent) == []
    assert sent[1][1].startswith("# Update")


def test_loop_sends_bounded_fix_followup_then_continues(project_tree: Path, fake_verification_runs):
    fake_verification_runs.exit_codes = [1, 1]  # initial run red, re-run red
    cfg = _config(project_tree)
    result, sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1  # on_failure = continue
    assert len(fake_verification_runs.calls) == 2
    assert fake_verification_runs.calls[1]["log_path"].name == "verify-cycle-1-fix1.log"
    fixes = _fix_prompts(sent)
    assert len(fixes) == 1  # max_fix_attempts = 1
    assert "test_x FAILED" in fixes[0][1]
    # Order: implementation, verify-fix, update — all on the same agent.
    assert sent[1][1].startswith("# Verification failed")
    assert sent[2][1].startswith("# Update")
    assert sent[0][0] == sent[1][0] == sent[2][0]
    facts = (project_tree / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "still failing" in facts


def test_loop_fix_followup_that_passes_records_fact(project_tree: Path, fake_verification_runs):
    fake_verification_runs.exit_codes = [1, 0]
    cfg = _config(project_tree)
    result, sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1
    assert len(fake_verification_runs.calls) == 2
    assert len(_fix_prompts(sent)) == 1
    facts = (project_tree / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "passed after 1 fix attempt" in facts


def test_loop_stops_when_on_failure_stop(project_tree: Path, fake_verification_runs):
    from cyclopsctl.verification import VerificationFailedError

    fake_verification_runs.exit_codes = [1]
    cfg = _config(project_tree, verification_on_failure="stop", verification_max_fix_attempts=0)
    with pytest.raises(VerificationFailedError) as exc_info:
        _run_one_cycle(project_tree, cfg)
    assert exc_info.value.task_id == 8
    assert exc_info.value.cycle_number == 1
    assert len(fake_verification_runs.calls) == 1


def test_loop_skips_when_agent_owns_verification(project_tree: Path, fake_verification_runs):
    cfg = _config(project_tree, verification_run_by="agent")
    result, sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1
    assert fake_verification_runs.calls == []
    assert _fix_prompts(sent) == []


def test_loop_uses_configured_command_over_handover(project_tree: Path, fake_verification_runs):
    cfg = _config(project_tree, verification_command="cargo test --lib")
    _run_one_cycle(project_tree, cfg)
    assert fake_verification_runs.calls[0]["command"] == "cargo test --lib"


def test_loop_skips_without_any_command(project_tree: Path, fake_verification_runs):
    (project_tree / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\nNo verification block.\n", encoding="utf-8"
    )
    cfg = _config(project_tree)
    result, _sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1
    assert fake_verification_runs.calls == []


def test_next_handover_tells_agent_not_to_run_full_suite(project_tree: Path):
    cfg = _config(project_tree)
    _run_one_cycle(project_tree, cfg)
    handover = (project_tree / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "**Do not run the full `cargo test`**" in handover
    assert "cyclopsctl runs it once after your implementation" in handover
