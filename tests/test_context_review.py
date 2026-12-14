"""Tests for the end-of-run mechanical context check."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyclopsctl.config import MemoryConfig
from cyclopsctl.context_review import (
    Finding,
    print_review_line,
    run_mechanical_check,
    run_review_agent,
)
from cyclopsctl.memory import append_fact, append_fact_detailed, facts_path
from cyclopsctl.topics import TOPIC_INDEX_END, TOPIC_INDEX_START, generate_topic_index_block, load_all_topics


def _config(**overrides: int) -> MemoryConfig:
    base = {"topic_max_chars": 4000, "policy_max_chars": 8000}
    base.update(overrides)
    return MemoryConfig(**base)


def _topics(root: Path) -> Path:
    path = root / "ai-context" / "topics"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_topic(topics_dir: Path, topic_id: str, body: str, *, description: str = "A topic") -> None:
    (topics_dir / f"{topic_id}.md").write_text(
        f"""---
id: {topic_id}
description: {description}
paths: src/cyclopsctl/{topic_id}.py
---

{body}
""",
        encoding="utf-8",
    )


def _write_ai_context(root: Path, topics_dir: Path, *, index: str | None = None) -> Path:
    if index is None:
        index = generate_topic_index_block(load_all_topics(topics_dir))
    path = root / "ai-context.md"
    path.write_text(
        f"# AI Context\n\n## Start here\n\nShort policy.\n\n{index}\n",
        encoding="utf-8",
    )
    return path


def test_empty_topics_and_clean_facts_are_clean(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    topics_dir = _topics(tmp_path)
    findings = run_mechanical_check(
        tmp_path,
        topics_dir,
        tmp_path / "ai-context.md",
        _config(),
        [],
    )
    assert findings == []
    assert capsys.readouterr().out.strip() == "context review: clean"


def test_topic_over_topic_max_chars_is_over_budget(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    _write_topic(topics_dir, "routing", "x" * 50)
    ai_context = _write_ai_context(tmp_path, topics_dir)
    findings = run_mechanical_check(
        tmp_path, topics_dir, ai_context, _config(topic_max_chars=40), []
    )
    assert "over-budget" in [item.kind for item in findings]


def test_allowlisted_policy_over_policy_max_chars_is_over_budget(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    ai_context = tmp_path / "ai-context.md"
    block = f"{TOPIC_INDEX_START}\n{TOPIC_INDEX_END}"
    ai_context.write_text(
        "# AI Context\n\n## Start here\n\n" + ("policy " * 40) + f"\n\n{block}\n",
        encoding="utf-8",
    )
    findings = run_mechanical_check(
        tmp_path, topics_dir, ai_context, _config(policy_max_chars=30), []
    )
    assert any(item.kind == "over-budget" for item in findings)


def test_invalid_topic_is_invalid(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    (topics_dir / "broken.md").write_text("no frontmatter\n", encoding="utf-8")
    ai_context = _write_ai_context(tmp_path, topics_dir)
    findings = run_mechanical_check(tmp_path, topics_dir, ai_context, _config(), [])
    assert any(item.kind == "invalid" for item in findings)


def test_index_mismatch_is_index(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    _write_topic(topics_dir, "routing", "Routing owns model selection.")
    ai_context = tmp_path / "ai-context.md"
    ai_context.write_text(
        f"# AI Context\n\n## Start here\n\nShort.\n\n{TOPIC_INDEX_START}\n"
        f"- `other` — stale.\n{TOPIC_INDEX_END}\n",
        encoding="utf-8",
    )
    findings = run_mechanical_check(tmp_path, topics_dir, ai_context, _config(), [])
    assert any(item.kind == "index" for item in findings)


def test_fact_duplicating_topic_body_is_duplicate(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    sentence = "Routing uses the complexity report for every decision"
    _write_topic(topics_dir, "routing", f"Background. {sentence} More detail.")
    ai_context = _write_ai_context(tmp_path, topics_dir)
    append_fact(facts_path(tmp_path), text=sentence, tags=("routing",))
    findings = run_mechanical_check(tmp_path, topics_dir, ai_context, _config(), [])
    assert any(item.kind == "duplicate" for item in findings)


def test_completed_task_without_update_step_is_no_update(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    _write_topic(topics_dir, "routing", "Routing owns model selection.")
    ai_context = _write_ai_context(tmp_path, topics_dir)
    findings = run_mechanical_check(
        tmp_path,
        topics_dir,
        ai_context,
        _config(),
        [{"task_id": 25, "topics": ["routing"], "had_update_step": False}],
    )
    assert any(item.kind == "no-update" for item in findings)


def test_more_than_four_always_facts_is_over_budget(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    ai_context = _write_ai_context(tmp_path, topics_dir)
    path = facts_path(tmp_path)
    for index in range(5):
        append_fact(path, text=f"Always note {index} stays unique", tags=("always",))
    findings = run_mechanical_check(tmp_path, topics_dir, ai_context, _config(), [])
    assert any(item.kind == "over-budget" for item in findings)


def test_superseded_fact_in_topic_body_is_not_duplicate(tmp_path: Path) -> None:
    topics_dir = _topics(tmp_path)
    sentence = "Routing uses the complexity report for every decision"
    _write_topic(topics_dir, "routing", f"Background. {sentence} More detail.")
    ai_context = _write_ai_context(tmp_path, topics_dir)
    path = facts_path(tmp_path)
    append_fact(path, text=sentence, tags=("routing",))
    append_fact_detailed(
        path,
        text="Routing selection now lives only in the routing topic",
        tags=("routing",),
        supersedes=(1,),
    )
    findings = run_mechanical_check(tmp_path, topics_dir, ai_context, _config(), [])
    assert not any(item.kind == "duplicate" for item in findings)


def test_print_review_line_clean(capsys: pytest.CaptureFixture[str]) -> None:
    print_review_line([])
    assert capsys.readouterr().out.strip() == "context review: clean"


def test_print_review_line_lists_kinds(capsys: pytest.CaptureFixture[str]) -> None:
    print_review_line(
        [
            Finding("over-budget", "topic"),
            Finding("invalid", "frontmatter"),
            Finding("no-update", "task 4"),
        ]
    )
    assert capsys.readouterr().out.strip() == "context review: over-budget, invalid, no-update"


def _review_config(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "review": "auto",
        "review_timeout_seconds": 30,
        "commit_per_task": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


def _init_repo(root: Path) -> Path:
    topics = _topics(root)
    _write_topic(topics, "routing", "Routing owns model selection.")
    _write_ai_context(root, topics)
    source = root / "src" / "app.py"
    source.parent.mkdir(parents=True)
    source.write_text("original\n", encoding="utf-8")
    _git(root, "init")
    _git(root, "config", "user.email", "review@example.com")
    _git(root, "config", "user.name", "Review Test")
    _git(root, "add", "src/app.py", "ai-context.md", "ai-context/topics/routing.md")
    _git(root, "commit", "-m", "baseline")
    return topics


def _install_fake_agent(monkeypatch: pytest.MonkeyPatch, mutate) -> list[dict]:
    created: list[dict] = []

    def create_agent(**kwargs: object) -> object:
        created.append(kwargs)
        return SimpleNamespace(agent_id="review")

    def send_prompt(agent: object, prompt: str, **kwargs: object) -> object:
        mutate(prompt)
        return SimpleNamespace(status="finished", result="ok")

    monkeypatch.setattr("cyclopsctl.context_review._create_review_agent", create_agent)
    monkeypatch.setattr("cyclopsctl.context_review._send_review_prompt", send_prompt)
    return created


def test_review_agent_not_created_when_findings_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topics = _init_repo(tmp_path)
    created = _install_fake_agent(monkeypatch, lambda _prompt: None)
    run_review_agent([], tmp_path, topics, _review_config(), True)
    assert created == []


def test_review_off_prints_findings_and_skips_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    topics = _init_repo(tmp_path)
    created = _install_fake_agent(monkeypatch, lambda _prompt: None)
    run_review_agent(
        [Finding("over-budget", "topic routing is 9 chars (limit 4)")],
        tmp_path,
        topics,
        _review_config(review="off"),
        True,
    )
    assert created == []
    assert capsys.readouterr().out.strip() == "context review: over-budget"


def test_review_agent_restores_outside_edits_and_keeps_topic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topics = _init_repo(tmp_path)
    source = tmp_path / "src" / "app.py"
    topic = topics / "routing.md"
    extra = tmp_path / "notes" / "extra.txt"
    checkout_calls: list[list[str]] = []
    real_run = subprocess.run

    def spy_run(args, **kwargs):
        if isinstance(args, list) and "checkout" in args:
            checkout_calls.append(list(args))
        return real_run(args, **kwargs)

    monkeypatch.setattr("cyclopsctl.context_review.subprocess.run", spy_run)

    def mutate(_prompt: str) -> None:
        source.write_text("hacked\n", encoding="utf-8")
        extra.parent.mkdir(parents=True)
        extra.write_text("stray\n", encoding="utf-8")
        topic.write_text(topic.read_text(encoding="utf-8") + "\nKept edit.\n", encoding="utf-8")

    _install_fake_agent(monkeypatch, mutate)
    index_calls: list[tuple[Path, Path]] = []
    real_rewrite = __import__(
        "cyclopsctl.topics", fromlist=["rewrite_topic_index_file"]
    ).rewrite_topic_index_file

    def spy_rewrite(ai_context_path: Path, topics_dir: Path) -> bool:
        index_calls.append((ai_context_path, topics_dir))
        return real_rewrite(ai_context_path, topics_dir)

    monkeypatch.setattr("cyclopsctl.context_review.rewrite_topic_index_file", spy_rewrite)

    run_review_agent(
        [Finding("over-budget", "topic routing is 80 chars (limit 4)")],
        tmp_path,
        topics,
        _review_config(),
        True,
    )

    assert source.read_text(encoding="utf-8") == "original\n"
    assert checkout_calls
    assert any("src/app.py" in arg for call in checkout_calls for arg in call)
    assert not extra.exists()
    assert "Kept edit." in topic.read_text(encoding="utf-8")
    assert index_calls


def test_send_review_prompt_calls_runner_send_and_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.context_review import _send_review_prompt
    from cyclopsctl.runner import RunBudget

    calls: list[dict[str, object]] = []

    def fake_send_and_wait(agent: object, prompt: str, **kwargs: object) -> object:
        calls.append({"agent": agent, "prompt": prompt, **kwargs})
        return SimpleNamespace(status="finished", result="NONE")

    monkeypatch.setattr("cyclopsctl.runner.send_and_wait", fake_send_and_wait)
    agent = SimpleNamespace(agent_id="review-agent")
    budget = RunBudget(phase="context-review", deadline_seconds=60.0, idle_seconds=None)

    result = _send_review_prompt(agent, "Fix findings.", budget=budget)

    assert result.result == "NONE"
    assert calls == [
        {
            "agent": agent,
            "prompt": "Fix findings.",
            "phase": "context-review",
            "budget": budget,
        }
    ]


def test_run_review_agent_forwards_activity_stop_and_agent_callbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topics = _init_repo(tmp_path)
    seen_agent_ids: list[str] = []
    send_calls: list[dict[str, object]] = []

    monkeypatch.setattr(
        "cyclopsctl.context_review._create_review_agent",
        lambda **_kwargs: SimpleNamespace(agent_id="agent-review-99"),
    )

    def fake_send_and_wait(agent: object, prompt: str, **kwargs: object) -> object:
        send_calls.append({"agent": agent, "prompt": prompt, **kwargs})
        on_activity = kwargs.get("on_activity")
        if callable(on_activity):
            on_activity("edit · ai-context/topics/routing.md")
        return SimpleNamespace(status="finished", result="ok")

    monkeypatch.setattr("cyclopsctl.runner.send_and_wait", fake_send_and_wait)

    activities: list[str] = []
    stop_fn = lambda: False
    ok = run_review_agent(
        [Finding("over-budget", "topic routing is 80 chars (limit 4)")],
        tmp_path,
        topics,
        _review_config(),
        True,
        on_activity=activities.append,
        stop_requested=stop_fn,
        on_agent_created=seen_agent_ids.append,
    )

    assert ok is True
    assert seen_agent_ids == ["agent-review-99"]
    assert activities == ["edit · ai-context/topics/routing.md"]
    assert len(send_calls) == 1
    assert send_calls[0]["stop_requested"] is stop_fn


def test_run_end_context_review_updates_dashboard_and_tracker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.loop import _run_end_context_review
    from cyclopsctl.tui import RichCycleLogger, RunDashboardState, StepStatus

    topics = _init_repo(tmp_path)
    state = RunDashboardState()
    logger = RichCycleLogger(state=state)
    persisted: list[dict[str, object]] = []

    class FakeTracker:
        enabled = True

        def persist(self, **kwargs: object) -> None:
            persisted.append(kwargs)

    config = SimpleNamespace(
        dry_run=False,
        project_root=tmp_path,
        ai_context=tmp_path / "ai-context.md",
        cycles=10,
        memory=SimpleNamespace(
            review="auto",
            review_timeout_seconds=30,
            topic_max_chars=4000,
            policy_max_chars=8000,
        ),
        git=SimpleNamespace(commit_per_task=False),
        routing=SimpleNamespace(composer_tier="standard"),
    )
    result = SimpleNamespace(completed_cycles=10)

    monkeypatch.setattr(
        "cyclopsctl.loop._completed_task_records_for_review",
        lambda _cfg, _res: [{"task_id": 1, "topics": ["routing"], "had_update_step": True}],
    )
    monkeypatch.setattr(
        "cyclopsctl.context_review.run_mechanical_check",
        lambda *_args, **_kwargs: [
            Finding("over-budget", "topic routing is 80 chars"),
            Finding("index", "topic index mismatch"),
        ],
    )

    observed_phase_during_run: list[str] = []

    def fake_run_review_agent(
        findings, project_root, topics_dir, cfg, is_wt, **kwargs
    ) -> bool:
        observed_phase_during_run.append(state.phase)
        kwargs["on_agent_created"]("agent-ctx-42")
        kwargs["on_activity"]("edit · ai-context/topics/routing.md")
        return True

    monkeypatch.setattr("cyclopsctl.context_review.run_review_agent", fake_run_review_agent)

    _run_end_context_review(config, result, log=logger, tracker=FakeTracker())

    assert observed_phase_during_run == ["context-review"]
    assert state.phase == "context-review"
    assert state.agent_id == "agent-ctx-42"
    assert state.context_review_findings == "2 finding(s): over-budget, index"
    assert state.context_review_step_status is StepStatus.DONE
    assert any("edit · ai-context/topics/routing.md" in line for line in state.activity_lines)
    assert persisted and persisted[0]["phase"] == "context-review"

