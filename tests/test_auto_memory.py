"""Tests for self-maintaining project memory (dedup, runtime facts, nudge)."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path

import pytest
from cursor_sdk import RunResult

from dataclasses import replace
from unittest.mock import MagicMock

from cyclopsctl.config import ConfigError, MemoryConfig, build_run_config, parse_memory_config
from cyclopsctl.loop import _maybe_nudge_for_facts, run_cycles
from cyclopsctl.memory import (
    AUTO_RUNTIME_TAGS,
    append_fact,
    append_fact_detailed,
    capture_facts_snapshot,
    facts_grew,
    facts_path,
    find_duplicate_fact,
    load_facts,
    normalize_fact_text,
    record_runtime_fact,
    render_fact_nudge_prompt,
    select_facts_for_task,
)
from cyclopsctl.memory_cli import run_memory_command
from cyclopsctl.runner import AgentRunError
from cyclopsctl.tasks.types import NextTaskResult
from tests.conftest import scripted_next_task
from tests.test_loop import (  # noqa: F401  (fixtures re-registered by import)
    _FakeAgent,
    _FakeRun,
    _config,
    _make_session_factory,
    _reset_agent_counter,
    _router,
    project_tree,
)


# --- config -----------------------------------------------------------------


def test_memory_config_defaults_and_overrides():
    assert parse_memory_config({}, {}) == MemoryConfig()
    cfg = parse_memory_config(
        {}, {"memory": {"nudge": False, "nudge_min_complexity": 7, "auto_runtime_facts": "off"}}
    )
    assert cfg.nudge is False
    assert cfg.nudge_min_complexity == 7
    assert cfg.auto_runtime_facts is False


@pytest.mark.parametrize(
    "section",
    [{"nudge": "maybe"}, {"nudge_min_complexity": 0}, {"nudge_min_complexity": "x"}, {"bogus": 1}],
)
def test_memory_config_rejects_invalid(section: dict):
    with pytest.raises(ConfigError):
        parse_memory_config({}, {"memory": section})


# --- dedup -------------------------------------------------------------------


def test_normalize_and_duplicate_detection(tmp_path: Path):
    assert normalize_fact_text("  Bridge  timeout is ONE hour. ") == "bridge timeout is one hour"
    path = facts_path(tmp_path)
    first, created = append_fact_detailed(path, text="Bridge timeout is one hour.")
    assert created
    second, created_again = append_fact_detailed(path, text="bridge   timeout is one hour")
    assert not created_again
    assert second.id == first.id
    assert len(load_facts(path)) == 1
    assert find_duplicate_fact(load_facts(path), "BRIDGE TIMEOUT IS ONE HOUR") is not None
    # explicit opt-out still appends
    third = append_fact(path, text="Bridge timeout is one hour.", dedup=False)
    assert third.id == 2


def test_memory_cli_add_reports_duplicate(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    ns = Namespace(
        memory_command="add", text="Same fact", tag=[], task_id=None, project_root=tmp_path
    )
    assert run_memory_command(ns) == 0
    assert run_memory_command(ns) == 0
    out = capsys.readouterr().out
    assert "added fact 1" in out
    assert "already exists" in out
    assert len(load_facts(facts_path(tmp_path))) == 1


# --- runtime facts -----------------------------------------------------------


def test_record_runtime_fact_tags_and_never_raises(tmp_path: Path):
    fact = record_runtime_fact(tmp_path, "Task 3: run cancelled", source_task=3, extra_tags=("budget",))
    assert fact is not None
    assert fact.tags == (*AUTO_RUNTIME_TAGS, "budget")
    assert fact.source_task == 3
    # duplicate is a no-op
    again = record_runtime_fact(tmp_path, "Task 3: run cancelled", source_task=3)
    assert again is not None and again.id == fact.id
    assert len(load_facts(facts_path(tmp_path))) == 1
    # a broken store does not raise
    facts_path(tmp_path).write_text("not json\n", encoding="utf-8")
    assert record_runtime_fact(tmp_path, "x", source_task=None) is None


def test_facts_grew_and_nudge_prompt(tmp_path: Path):
    path = facts_path(tmp_path)
    before = capture_facts_snapshot(path)
    assert not facts_grew(before)
    append_fact(path, text="new")
    assert facts_grew(before)
    prompt = render_fact_nudge_prompt(task_id=12, project_root=tmp_path)
    assert "--task-id 12" in prompt
    assert "NONE" in prompt
    assert "do not run tests" in prompt


def test_select_facts_for_task_and_cli_filter(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = facts_path(tmp_path)
    append_fact(path, text="Global rule", tags=("always",))
    append_fact(path, text="Task 4 specific", source_task=4)
    append_fact(path, text="Unrelated gardening")
    selected = select_facts_for_task(tmp_path, task_id=4)
    assert [f.text for f in selected] == ["Global rule", "Task 4 specific"]

    code = run_memory_command(
        Namespace(memory_command="list", format="plain", task=4, tag=None, project_root=tmp_path)
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "Global rule" in out and "Task 4 specific" in out
    assert "gardening" not in out


# --- tier-aware nudge threshold -----------------------------------------------


def _task_stub() -> NextTaskResult:
    return NextTaskResult(
        task_id="1",
        title="Example",
        status="pending",
        priority=None,
        complexity=5,
        tag=None,
    )


def _run_nudge_probe(
    tmp_path: Path,
    *,
    memory: MemoryConfig,
    model_tier: str | None = None,
    complexity_score: int | None = None,
) -> bool:
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True, exist_ok=True)
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    config = replace(
        build_run_config(
            {
                "project_root": root,
                "cycles": 1,
                "current_handover": root / "current-handover-prompt.md",
                "update_handover": root / "update-handover-prompt.md",
            }
        ),
        memory=memory,
    )
    path = facts_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    session = MagicMock()
    session.run_followup.return_value = MagicMock(run_id="nudge-run")
    log = MagicMock()
    _maybe_nudge_for_facts(
        config,
        session=session,
        cycle_number=1,
        task=_task_stub(),
        complexity_score=complexity_score,
        model_tier=model_tier,
        pre_facts=capture_facts_snapshot(path),
        log=log,
    )
    return session.run_followup.called


def test_nudge_fires_for_medium_tier(tmp_path: Path):
    assert _run_nudge_probe(
        tmp_path,
        memory=MemoryConfig(),
        model_tier="medium",
    )


def test_nudge_skips_low_tier(tmp_path: Path):
    assert not _run_nudge_probe(
        tmp_path,
        memory=MemoryConfig(),
        model_tier="low",
    )


def test_nudge_fires_for_high_tier(tmp_path: Path):
    assert _run_nudge_probe(
        tmp_path,
        memory=MemoryConfig(),
        model_tier="high",
    )


def test_nudge_legacy_complexity_honored_when_customized(tmp_path: Path):
    memory = MemoryConfig(nudge_min_complexity=8)
    assert _run_nudge_probe(
        tmp_path,
        memory=memory,
        complexity_score=9,
        model_tier=None,
    )
    assert not _run_nudge_probe(
        tmp_path,
        memory=memory,
        complexity_score=5,
        model_tier=None,
    )


def test_nudge_tier_wins_over_legacy_when_model_tier_set(tmp_path: Path):
    memory = MemoryConfig(nudge_min_complexity=8)
    assert _run_nudge_probe(
        tmp_path,
        memory=memory,
        complexity_score=5,
        model_tier="medium",
    )


# --- loop integration -------------------------------------------------------


def _run_one_cycle(project_tree: Path, cfg, *, on_update=None, agent_factory=None):
    def _advance(_prompt: str) -> None:
        if on_update is not None:
            on_update(_prompt)

    agents: list[_FakeAgent] = []

    def _factory() -> _FakeAgent:
        agent = (agent_factory or _FakeAgent)()
        agents.append(agent)
        return agent

    run_cycles(
        cfg,
        get_next_task_fn=scripted_next_task(8, 9),
        router=_router(),
        session_factory=_make_session_factory(project_tree, on_update=_advance, agent_factory=_factory),
    )
    return agents


def test_nudge_sent_when_no_facts_added_for_complex_task(project_tree: Path):
    cfg = _config(project_tree, cycles=1)
    agents = _run_one_cycle(project_tree, cfg)
    assert len(agents) == 1
    assert len(agents[0].sent) == 3  # implementation, update, nudge
    assert "cyclopsctl memory add" in agents[0].sent[2]
    assert "--task-id 8" in agents[0].sent[2]


def test_nudge_skipped_when_update_added_a_fact(project_tree: Path):
    cfg = _config(project_tree, cycles=1)

    def on_update(_prompt: str) -> None:
        append_fact(facts_path(project_tree), text="Learned something", source_task=8)

    agents = _run_one_cycle(project_tree, cfg, on_update=on_update)
    assert len(agents[0].sent) == 2


def test_nudge_skipped_when_disabled(project_tree: Path):
    from dataclasses import replace

    cfg = replace(_config(project_tree, cycles=1), memory=MemoryConfig(nudge=False))
    agents = _run_one_cycle(project_tree, cfg)
    assert len(agents[0].sent) == 2


def test_nudge_skipped_below_min_complexity(project_tree: Path):
    cfg = replace(
        _config(project_tree, cycles=1),
        memory=MemoryConfig(nudge_min_complexity=9, nudge_min_tier="high"),
    )
    agents = _run_one_cycle(project_tree, cfg)
    assert len(agents[0].sent) == 2


def test_nudge_failure_does_not_fail_cycle(project_tree: Path):
    class _NudgeFailsAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            if len(self.sent) == 3:
                run.wait = lambda: RunResult(
                    id=run.id, agent_id=run.agent_id, status="error", result="boom"
                )
            return run

    cfg = _config(project_tree, cycles=1)
    agents = _run_one_cycle(project_tree, cfg, agent_factory=_NudgeFailsAgent)
    assert len(agents[0].sent) == 3


def test_budget_breach_records_runtime_fact(project_tree: Path):
    class _BudgetAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            raise AgentRunError(
                "implementation run cancelled: time budget exceeded",
                kind=__import__("cyclopsctl.runner", fromlist=["RunFailureKind"]).RunFailureKind.RUN,
                exit_code=4,
                agent_id=self.agent_id,
                run_id=run.id,
                result_detail="time budget exceeded: implementation phase ran longer than 1 min",
                phase="implementation",
                budget_exceeded=True,
            )

    cfg = _config(project_tree, cycles=1, retry_on="off")
    with pytest.raises(AgentRunError) as exc_info:
        _run_one_cycle(project_tree, cfg, agent_factory=_BudgetAgent)
    assert exc_info.value.budget_exceeded
    facts = load_facts(facts_path(project_tree))
    assert len(facts) == 1
    assert facts[0].source_task == 8
    assert "budget" in facts[0].tags
    assert "time budget exceeded" in facts[0].text


def test_runtime_facts_can_be_disabled(project_tree: Path):
    from dataclasses import replace

    class _BudgetAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            from cyclopsctl.runner import RunFailureKind

            run = super().send(prompt)
            raise AgentRunError(
                "cancelled",
                kind=RunFailureKind.RUN,
                exit_code=4,
                agent_id=self.agent_id,
                run_id=run.id,
                result_detail="time budget exceeded",
                phase="implementation",
                budget_exceeded=True,
            )

    cfg = replace(
        _config(project_tree, cycles=1, retry_on="off"),
        memory=MemoryConfig(auto_runtime_facts=False),
    )
    with pytest.raises(AgentRunError):
        _run_one_cycle(project_tree, cfg, agent_factory=_BudgetAgent)
    assert not facts_path(project_tree).exists()
