"""Tests for project fact storage and prompt selection."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.memory import (
    FactsVerificationError,
    append_fact,
    capture_facts_snapshot,
    facts_path,
    import_project_memory_if_absent,
    load_facts,
    select_facts,
    strip_project_memory_section,
    verify_facts_after_update,
    FactQuery,
)
from cyclopsctl.memory_cli import run_memory_command


def test_import_skips_filler_and_does_not_edit_ai_context(tmp_path: Path):
    ai_context = tmp_path / "ai-context.md"
    original = (
        "# Rules\n\n## Project Memory\n\n"
        "- Keep the queue flat.\n"
        "- Task 4: no new project memory — docs only.\n"
        "- Task 9: bridge timeout is one hour.\n"
    )
    ai_context.write_text(original, encoding="utf-8")
    path = facts_path(tmp_path)

    imported = import_project_memory_if_absent(ai_context, path)

    assert imported == 2
    assert ai_context.read_text(encoding="utf-8") == original
    facts = load_facts(path)
    assert [fact.text for fact in facts] == [
        "Keep the queue flat.",
        "Task 9: bridge timeout is one hour.",
    ]
    assert facts[1].source_task == 9
    assert import_project_memory_if_absent(ai_context, path) == 0
    assert len(load_facts(path)) == 2


def test_strip_project_memory_section_keeps_following_heading():
    content = "# Rules\n\n## Project Memory\n\n- old\n\n## Tech Stack\n\nPython\n"
    stripped = strip_project_memory_section(content)
    assert "old" not in stripped
    assert "## Tech Stack" in stripped
    assert stripped.endswith("\n")


def test_strip_project_memory_section_removes_every_occurrence():
    content = (
        "# Rules\n\n## Project Memory\n\n- old\n\n## Where Things Live\n\n| a | b |\n\n"
        "## Project Memory\n\n- appended later\n"
    )
    stripped = strip_project_memory_section(content)
    assert "old" not in stripped and "appended later" not in stripped
    assert "## Where Things Live" in stripped and "| a | b |" in stripped
    assert stripped.count("## Project Memory") == 0


def test_select_facts_prefers_always_related_then_overlap():
    path = Path("unused")
    _ = path
    from cyclopsctl.memory import ProjectFact

    facts = [
        ProjectFact(1, "Unrelated gardening note", (), None, "t"),
        ProjectFact(2, "Always keep tests green", ("always",), None, "t"),
        ProjectFact(3, "Routing uses the complexity report", ("routing",), 8, "t"),
        ProjectFact(4, "Windows bridge kills the process tree", ("windows",), 2, "t"),
    ]
    selected = select_facts(
        facts,
        query=FactQuery(
            task_id=9,
            title="Fix routing fallback",
            description="complexity report",
            dependency_ids=(2,),
        ),
    )
    assert [fact.id for fact in selected] == [2, 4, 3]


def test_select_facts_respects_char_budget():
    from cyclopsctl.memory import ProjectFact

    facts = [
        ProjectFact(1, "a" * 20, ("always",), None, "t"),
        ProjectFact(2, "b" * 20, ("always",), None, "t"),
    ]
    selected = select_facts(facts, query=FactQuery(title="other"), max_chars=30)
    assert [fact.id for fact in selected] == [1]


def test_verify_facts_fails_when_lines_disappear(tmp_path: Path):
    path = facts_path(tmp_path)
    append_fact(path, text="one", tags=("always",))
    append_fact(path, text="two")
    before = capture_facts_snapshot(path)
    path.write_text(load_facts(path)[0].text and "", encoding="utf-8")
    path.write_text(
        '{"id": 1, "text": "one", "tags": ["always"], "created": "t"}\n',
        encoding="utf-8",
    )
    with pytest.raises(FactsVerificationError, match="shrank"):
        verify_facts_after_update(before)


def test_memory_cli_add_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    from argparse import Namespace

    code = run_memory_command(
        Namespace(
            memory_command="add",
            text="Atomic replace keeps the old file",
            tag=["storage"],
            task_id=3,
            project_root=tmp_path,
            format="plain",
        )
    )
    assert code == 0
    code = run_memory_command(
        Namespace(
            memory_command="list",
            text="",
            tag=[],
            task_id=None,
            project_root=tmp_path,
            format="plain",
        )
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "added fact 1" in output
    assert "Atomic replace keeps the old file" in output
