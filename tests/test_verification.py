"""Tests for orchestrator-owned verification (``verification.py`` + loop wiring)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from cyclopsctl.budget import BudgetConfig
from cyclopsctl.config import ConfigError, build_run_config, load_run_config
from cyclopsctl.verification import (
    FAILURE_SIGNATURE_LOG_TAIL_BYTES,
    VerificationConfig,
    VerificationConfigError,
    VerificationResult,
    build_verification_fix_prompt,
    extract_failure_signature,
    extract_failing_test_files,
    format_verification_summary,
    parse_verification_config,
    run_verification_command,
    unique_verification_log_path,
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
    assert cfg.flake_retry is True
    assert cfg.escalate_new_regressions is True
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


def test_flake_and_escalation_flags_parse_and_override():
    cfg = parse_verification_config(
        {"verification_flake_retry": False},
        {
            "verification": {
                "flake_retry": True,
                "escalate_new_regressions": False,
            }
        },
    )
    assert cfg.flake_retry is False
    assert cfg.escalate_new_regressions is False


@pytest.mark.parametrize(
    "section",
    [
        {"run_by": "nobody"},
        {"on_failure": "explode"},
        {"every_n_cycles": 0},
        {"max_fix_attempts": -1},
        {"timeout_minutes": "soon"},
        {"unknown_key": 1},
        {"flake_retry": 1},
        {"flake_retry": "true"},
        {"escalate_new_regressions": 0},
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


# --- failure signatures ------------------------------------------------------


def test_extract_failure_signature_pytest():
    output = "FAILED tests/test_loop.py::test_cli_run_empty_queue_exits_zero\n"
    sig, ids = extract_failure_signature(output)
    assert ids == ("tests/test_loop.py::test_cli_run_empty_queue_exits_zero",)
    assert sig is not None and len(sig) == 64


def test_extract_failure_signature_multi_runner_and_stable_hash():
    output = """
test module::case ... FAILED
--- FAIL: TestFoo (0.01s)
FAIL src/foo.test.ts
   × suite › case
FAILED tests/test_a.py::test_one
FAILED tests/test_b.py::test_two
"""
    sig, ids = extract_failure_signature(output)
    assert ids == (
        "TestFoo",
        "module::case",
        "src/foo.test.ts",
        "suite › case",
        "tests/test_a.py::test_one",
        "tests/test_b.py::test_two",
    )
    again_sig, again_ids = extract_failure_signature(output)
    assert again_sig == sig
    assert again_ids == ids


def test_extract_failure_signature_unknown_format_is_conservative():
    assert extract_failure_signature("test_x FAILED\n1 failed") == (None, ())
    assert extract_failure_signature("") == (None, ())


def test_extract_failure_signature_prefers_log_file_with_tail_cap(tmp_path: Path):
    log_path = tmp_path / "verify.log"
    filler = "x" * (FAILURE_SIGNATURE_LOG_TAIL_BYTES + 100)
    log_path.write_bytes(
        (filler + "\nFAILED tests/only_in_log.py::test_tail\n").encode("utf-8")
    )
    sig, ids = extract_failure_signature("no structured ids here", log_path=log_path)
    assert ids == ("tests/only_in_log.py::test_tail",)
    assert sig is not None


def test_extract_failure_signature_missing_log_falls_back_to_tail(tmp_path: Path):
    log_path = tmp_path / "missing.log"
    sig, ids = extract_failure_signature(
        "FAILED tests/fallback.py::test_ok",
        log_path=log_path,
    )
    assert ids == ("tests/fallback.py::test_ok",)
    assert sig is not None


def test_extract_failing_test_files_normalizes_paths():
    failed = (
        r"tests\test_e2e.py::test_foo[param]",
        "src/foo.test.ts",
        "module::case",
        "src/nested/bar.spec.js",
    )
    assert extract_failing_test_files(failed) == (
        "src/foo.test.ts",
        "src/nested/bar.spec.js",
        "tests/test_e2e.py",
    )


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


def test_unique_log_path_never_overwrites_a_previous_attempt(tmp_path: Path):
    """A retried cycle keeps the first attempt's log (that log explains the retry)."""
    first = unique_verification_log_path(tmp_path, 2)
    assert first == verification_log_path(tmp_path, 2)
    first.parent.mkdir(parents=True)
    first.write_text("attempt one\n", encoding="utf-8")
    second = unique_verification_log_path(tmp_path, 2)
    assert second.name == "verify-cycle-2-r2.log"
    second.write_text("attempt two\n", encoding="utf-8")
    assert unique_verification_log_path(tmp_path, 2).name == "verify-cycle-2-r3.log"
    # Fix-attempt logs get the same treatment, independently.
    fix = unique_verification_log_path(tmp_path, 2, attempt=1)
    assert fix.name == "verify-cycle-2-fix1.log"
    fix.write_text("", encoding="utf-8")
    assert unique_verification_log_path(tmp_path, 2, attempt=1).name == "verify-cycle-2-fix1-r2.log"
    assert first.read_text(encoding="utf-8") == "attempt one\n"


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
    assert "New failures introduced by this task" not in prompt
    assert "Pre-existing baseline failures" not in prompt


def test_build_verification_fix_prompt_new_failures_only(tmp_path: Path):
    result = VerificationResult(
        command="python -m pytest",
        exit_code=1,
        duration_seconds=5.0,
        log_path=tmp_path / "v.log",
        output_tail="FAILED tests/test_foo.py::test_bar",
    )
    prompt = build_verification_fix_prompt(
        result,
        task_id=4,
        attempt=1,
        max_attempts=1,
        new_failures=("tests/test_foo.py::test_bar",),
    )
    assert "**New failures introduced by this task (fix these)**" in prompt
    assert "- tests/test_foo.py::test_bar" in prompt
    assert "allowed during verify-fix" in prompt
    assert "tests/`" in prompt
    assert "Pre-existing baseline failures" not in prompt
    tail_idx = prompt.index("Tail of the output:")
    new_idx = prompt.index("New failures introduced")
    assert new_idx < tail_idx


def test_build_verification_fix_prompt_new_and_preexisting_failures(tmp_path: Path):
    result = VerificationResult(
        command="python -m pytest",
        exit_code=1,
        duration_seconds=5.0,
        log_path=tmp_path / "v.log",
        output_tail="mixed failures",
    )
    prompt = build_verification_fix_prompt(
        result,
        task_id=4,
        attempt=2,
        max_attempts=2,
        new_failures=("tests/test_new.py::test_one",),
        preexisting_failures=("tests/test_old.py::test_legacy",),
    )
    assert "- tests/test_new.py::test_one" in prompt
    assert "**Pre-existing baseline failures (leave alone)**" in prompt
    assert "- tests/test_old.py::test_legacy" in prompt
    pre_idx = prompt.index("Pre-existing baseline failures")
    tail_idx = prompt.index("Tail of the output:")
    assert pre_idx < tail_idx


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


def test_loop_emits_suite_events_and_keeps_previous_attempt_log(
    project_tree: Path, fake_verification_runs, tmp_path: Path
):
    """The dashboard/JSONL get explicit suite events; a retried cycle never overwrites the old log."""
    import json

    from tests.conftest import scripted_next_task
    from tests.test_retry import _FakeAgent, _make_session_factory, _router
    from cyclopsctl.logging import CycleLogger
    from cyclopsctl.loop import run_cycles

    stale_log = project_tree / ".cyclopsctl" / "logs" / "verify-cycle-1.log"
    stale_log.parent.mkdir(parents=True, exist_ok=True)
    stale_log.write_text("output of the attempt that was interrupted\n", encoding="utf-8")
    jsonl = tmp_path / "cycles.jsonl"

    run_cycles(
        _config(project_tree),
        get_next_task_fn=scripted_next_task(8, 8, 9),
        router=_router(),
        session_factory=_make_session_factory(project_tree, agent_factory=_FakeAgent),
        sleep_fn=lambda _s: None,
        cycle_logger=CycleLogger(jsonl_path=jsonl),
    )

    assert fake_verification_runs.calls[0]["log_path"].name == "verify-cycle-1-r2.log"
    assert stale_log.read_text(encoding="utf-8").startswith("output of the attempt")
    events = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines()]
    suite_events = [e for e in events if e["event"].startswith("suite_")]
    assert [e["event"] for e in suite_events] == ["suite_start", "suite_result"]
    assert suite_events[0]["command"] == "cargo test"
    assert suite_events[0]["log_path"].endswith("verify-cycle-1-r2.log")
    assert suite_events[1]["passed"] is True
    assert suite_events[1]["elapsed_seconds"] >= 0


def test_loop_sends_bounded_fix_followup_then_continues(project_tree: Path, fake_verification_runs):
    # Initial red, flake repeat red, post-fix re-run red. The flake is not a fix.
    fake_verification_runs.exit_codes = [1, 1, 1]
    cfg = _config(project_tree)
    result, sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1  # on_failure = continue
    assert len(fake_verification_runs.calls) == 3
    assert fake_verification_runs.calls[1]["log_path"].name == "verify-cycle-1-flake.log"
    assert fake_verification_runs.calls[2]["log_path"].name == "verify-cycle-1-fix1.log"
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
    # Flake repeat stays red so the fix agent runs; the post-fix re-run passes.
    fake_verification_runs.exit_codes = [1, 1, 0]
    cfg = _config(project_tree)
    result, sent = _run_one_cycle(project_tree, cfg)
    assert result.completed_cycles == 1
    assert len(fake_verification_runs.calls) == 3
    assert len(_fix_prompts(sent)) == 1
    facts = (project_tree / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "passed after 1 fix attempt" in facts


class _FixAgentDropsAgent:
    """Implementation and update finish; every verify-fix send drops mid-work.

    Mirrors the overnight failure: the fix run errors with no SDK detail after
    a long time (``WritableIterable is closed``), and the same-agent continue
    drops too.
    """

    _counter = 0
    # (agent_id, prompt) across all instances; reset by the tests that use it.
    sent_all: list[tuple[str, str]] = []

    def __init__(self) -> None:
        from tests.test_retry import _FakeRun

        _FixAgentDropsAgent._counter += 1
        self.agent_id = f"agent-{_FixAgentDropsAgent._counter}"
        self.sent: list[str] = []
        self.closed = False
        self._run_cls = _FakeRun

    def send(self, prompt: str):
        from cursor_sdk import RunResult

        self.sent.append(prompt)
        _FixAgentDropsAgent.sent_all.append((self.agent_id, prompt))
        run = self._run_cls(f"{self.agent_id}-run-{len(self.sent)}", self.agent_id)
        is_fix_round = prompt.startswith("# Verification failed") or (
            "verification-fix run ended with status=error" in prompt
        )
        if is_fix_round:
            run.wait = lambda: RunResult(
                id=run.id,
                agent_id=run.agent_id,
                status="error",
                duration_ms=2_657_000,
            )
        return run

    def close(self) -> None:
        self.closed = True


def test_loop_survives_verify_fix_agent_drop_and_continues(
    project_tree: Path, fake_verification_runs
):
    """Regression for the overnight exit-code-2: a dead fix agent is not fatal.

    ``on_failure = "continue"`` promised that a red suite never stops the run,
    yet an ``AgentRunError`` from the fix follow-up ended it. The cycle must
    re-run the suite, record the drop, and move on to the update phase.
    """
    fake_verification_runs.exit_codes = [1, 1, 1]
    _FixAgentDropsAgent.sent_all = []
    cfg = _config(project_tree)
    result, _sent = _run_one_cycle(project_tree, cfg, agent_cls=_FixAgentDropsAgent)

    assert result.completed_cycles == 1
    # Initial run, flake repeat, then the re-run after the (failed) fix round.
    assert len(fake_verification_runs.calls) == 3
    agents = {agent for agent, _p in _FixAgentDropsAgent.sent_all}
    assert len(agents) == 1  # no fresh agent redid the task
    prompts = [p for _agent, p in _FixAgentDropsAgent.sent_all]
    assert "Implement task 8" in prompts[0]
    assert prompts[1].startswith("# Verification failed")
    # Same-agent continue was attempted before giving up on the fix round.
    assert "verification-fix run ended with status=error" in prompts[2]
    assert prompts[3].startswith("# Update")
    facts = (project_tree / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "verification-fix agent run failed" in facts
    assert "still failing" in facts


def test_loop_verify_fix_agent_drop_then_green_rerun_counts_as_fixed(
    project_tree: Path, fake_verification_runs
):
    """The agent may have landed the fix before the stream died; the re-run decides."""
    fake_verification_runs.exit_codes = [1, 1, 0]
    _FixAgentDropsAgent.sent_all = []
    cfg = _config(project_tree)
    result, _sent = _run_one_cycle(project_tree, cfg, agent_cls=_FixAgentDropsAgent)

    assert result.completed_cycles == 1
    assert len(fake_verification_runs.calls) == 3
    update_prompts = [p for _a, p in _FixAgentDropsAgent.sent_all if p.startswith("# Update")]
    assert len(update_prompts) == 1
    facts = (project_tree / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "passed after 1 fix attempt" in facts


def test_loop_verify_fix_agent_drop_respects_on_failure_stop(
    project_tree: Path, fake_verification_runs
):
    """With ``on_failure = "stop"`` the run still ends, but as a verification
    failure (exit path the operator configured), not as an agent crash."""
    from cyclopsctl.verification import VerificationFailedError

    fake_verification_runs.exit_codes = [1, 1, 1]
    cfg = _config(project_tree, verification_on_failure="stop")
    with pytest.raises(VerificationFailedError):
        _run_one_cycle(project_tree, cfg, agent_cls=_FixAgentDropsAgent)
    assert len(fake_verification_runs.calls) == 3


def test_describe_verify_fix_failure_reasons():
    from cyclopsctl.loop import _describe_verify_fix_failure
    from cyclopsctl.runner import AgentRunError, RunFailureKind

    drop = AgentRunError("x", kind=RunFailureKind.RUN, exit_code=2, phase="verify-fix")
    assert "infrastructure drop" in _describe_verify_fix_failure(drop)
    drop.bridge_error_code = "WritableIterable is closed"
    assert _describe_verify_fix_failure(drop) == "run error: WritableIterable is closed"
    budget = AgentRunError(
        "x",
        kind=RunFailureKind.RUN,
        exit_code=2,
        phase="verify-fix",
        budget_exceeded=True,
        result_detail="budget exceeded after 120m",
    )
    assert _describe_verify_fix_failure(budget) == "budget exceeded after 120m"


def test_loop_stops_when_on_failure_stop(project_tree: Path, fake_verification_runs):
    from cyclopsctl.verification import VerificationFailedError

    fake_verification_runs.exit_codes = [1, 1]
    cfg = _config(project_tree, verification_on_failure="stop", verification_max_fix_attempts=0)
    with pytest.raises(VerificationFailedError) as exc_info:
        _run_one_cycle(project_tree, cfg)
    assert exc_info.value.task_id == 8
    assert exc_info.value.cycle_number == 1
    # Ordinary failure is flake-retried once even when no fix attempts remain.
    assert len(fake_verification_runs.calls) == 2
    assert fake_verification_runs.calls[1]["log_path"].name == "verify-cycle-1-flake.log"
    assert exc_info.value.log_path == fake_verification_runs.calls[1]["log_path"]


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


def _install_verification_specs(monkeypatch, specs: list[dict]) -> list[dict]:
    from cyclopsctl import loop

    calls: list[dict] = []
    pending = list(specs)

    def _run(command: str, *, project_root, log_path, timeout_seconds, **kwargs):
        spec = pending.pop(0) if len(pending) > 1 else pending[0]
        code = spec.get("exit_code", 1)
        calls.append(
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
            output_tail=spec.get("tail", "" if code == 0 else "test_x FAILED\n"),
        )

    monkeypatch.setattr(loop, "run_verification_command", _run)
    return calls


def test_loop_cycle_two_skips_flake_on_identical_failure_signature(
    project_tree: Path, monkeypatch
):
    fail_a = "FAILED tests/test_a.py::test_one\n"
    calls = _install_verification_specs(
        monkeypatch,
        [
            {"exit_code": 1, "tail": fail_a},
            {"exit_code": 1, "tail": fail_a},
            {"exit_code": 1, "tail": fail_a},
        ],
    )
    from tests.conftest import scripted_next_task

    cfg = _config(
        project_tree,
        cycles=2,
        verification_max_fix_attempts=0,
    )
    from cyclopsctl.loop import run_cycles
    from tests.test_retry import _FakeAgent, _make_session_factory, _router

    run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 8, 9, 9),
        router=_router(),
        session_factory=_make_session_factory(project_tree, agent_factory=_FakeAgent),
        sleep_fn=lambda _s: None,
    )
    assert len(calls) == 3
    assert [call["log_path"].name for call in calls] == [
        "verify-cycle-1.log",
        "verify-cycle-1-flake.log",
        "verify-cycle-2.log",
    ]


def test_loop_cycle_two_reruns_flake_when_failure_signature_changes(
    project_tree: Path, monkeypatch
):
    fail_a = "FAILED tests/test_a.py::test_one\n"
    fail_b = "FAILED tests/test_b.py::test_two\n"
    calls = _install_verification_specs(
        monkeypatch,
        [
            {"exit_code": 1, "tail": fail_a},
            {"exit_code": 1, "tail": fail_a},
            {"exit_code": 1, "tail": fail_b},
            {"exit_code": 1, "tail": fail_b},
        ],
    )
    from tests.conftest import scripted_next_task
    from cyclopsctl.loop import run_cycles
    from tests.test_retry import _FakeAgent, _make_session_factory, _router

    cfg = _config(
        project_tree,
        cycles=2,
        verification_max_fix_attempts=0,
    )
    run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 8, 9, 9),
        router=_router(),
        session_factory=_make_session_factory(project_tree, agent_factory=_FakeAgent),
        sleep_fn=lambda _s: None,
    )
    assert len(calls) == 4
    assert calls[3]["log_path"].name == "verify-cycle-2-flake.log"


def test_loop_flake_retry_false_skips_immediate_repeat(project_tree: Path, monkeypatch):
    calls = _install_verification_specs(
        monkeypatch,
        [
            {"exit_code": 1, "tail": "FAILED tests/test_a.py::test_one\n"},
            {"exit_code": 0, "tail": ""},
        ],
    )
    from tests.conftest import scripted_next_task
    from cyclopsctl.loop import run_cycles
    from tests.test_retry import _FakeAgent, _make_session_factory, _router

    cfg = _config(project_tree, verification_flake_retry=False)
    run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 8, 9),
        router=_router(),
        session_factory=_make_session_factory(project_tree, agent_factory=_FakeAgent),
        sleep_fn=lambda _s: None,
    )
    assert len(calls) == 2
    assert calls[1]["log_path"].name == "verify-cycle-1-fix1.log"
    assert all("flake" not in call["log_path"].name for call in calls)
