"""Tests for project fact storage and prompt selection."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.memory import (
    FactsVerificationError,
    FactQuery,
    ProjectFact,
    append_fact,
    capture_facts_snapshot,
    facts_path,
    import_project_memory_if_absent,
    load_facts,
    select_facts,
    strip_project_memory_section,
    token_overlap_score,
    verify_facts_after_update,
)
from cyclopsctl.memory_cli import (
    migrate_ai_context_file as cli_migrate_ai_context_file,
    plan_ai_context_migration as cli_plan_ai_context_migration,
    run_memory_command,
)
from cyclopsctl.memory_migrate import migrate_ai_context_file, plan_ai_context_migration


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
    facts = [
        ProjectFact(1, "a" * 20, ("always",), None, "t"),
        ProjectFact(2, "b" * 20, ("always",), None, "t"),
    ]
    selected = select_facts(facts, query=FactQuery(title="other"), max_chars=30)
    assert [fact.id for fact in selected] == [2]


def test_select_facts_five_step_rank_and_always_cap():
    facts = [
        ProjectFact(1, "always oldest", ("always",), None, "t"),
        ProjectFact(2, "always two", ("always",), None, "t"),
        ProjectFact(3, "always three", ("always",), None, "t"),
        ProjectFact(4, "always four", ("always",), None, "t"),
        ProjectFact(5, "always fifth stays out", ("always",), None, "t"),
        ProjectFact(6, "written while doing this task", ("notes",), 9, "t"),
        ProjectFact(7, "came from a dependency", ("notes",), 2, "t"),
        ProjectFact(8, "desk topic note about queues", ("desk",), None, "t"),
        ProjectFact(9, "routing uses the complexity report", ("routing",), None, "t"),
        ProjectFact(
            10,
            "routing complexity report from an old run",
            ("auto", "runtime"),
            1,
            "t",
        ),
    ]
    selected = select_facts(
        facts,
        query=FactQuery(
            task_id=9,
            title="Fix routing fallback",
            description="complexity report",
            dependency_ids=(2,),
        ),
        attached_topic_ids=["desk"],
    )
    ids = [fact.id for fact in selected]
    assert ids[0] == 5
    assert 1 not in ids
    assert ids.index(6) < ids.index(9)
    assert 10 not in ids
    assert ids.index(8) < ids.index(9)
    assert token_overlap_score("and", "and") == 0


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


def test_select_facts_excludes_superseded_even_when_best_overlap():
    old = ProjectFact(
        1,
        "routing uses the complexity report for every decision",
        ("routing",),
        None,
        "t",
    )
    replacement = ProjectFact(
        2,
        "routing fallback uses complexity report",
        ("routing",),
        None,
        "t",
        supersedes=(1,),
    )
    selected = select_facts(
        [old, replacement],
        query=FactQuery(
            title="Fix routing fallback",
            description="complexity report",
        ),
    )
    assert 1 not in {fact.id for fact in selected}
    assert [fact.id for fact in selected] == [2]
    assert [fact.id for fact in select_facts([old], query=FactQuery(
        title="Fix routing fallback",
        description="complexity report",
    ))] == [1]


def test_select_facts_keeps_non_superseded_facts():
    fact = ProjectFact(1, "desk queue loads at startup", ("desk",), None, "t")
    selected = select_facts(
        [fact],
        query=FactQuery(title="desk queue startup"),
    )
    assert [fact.id for fact in selected] == [1]


def test_memory_add_supersedes_unknown_id_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from argparse import Namespace

    path = facts_path(tmp_path)
    append_fact(path, text="existing fact")
    before = path.read_text(encoding="utf-8")

    code = run_memory_command(
        Namespace(
            memory_command="add",
            text="replacement",
            tag=[],
            task_id=None,
            supersedes=[99],
            project_root=tmp_path,
            format="plain",
        )
    )
    assert code == 1
    assert path.read_text(encoding="utf-8") == before
    err = capsys.readouterr().err
    assert "unknown fact id 99" in err


def test_memory_add_supersedes_valid_excludes_old_from_selection(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from argparse import Namespace

    path = facts_path(tmp_path)
    append_fact(path, text="old routing complexity report detail", tags=("routing",))

    code = run_memory_command(
        Namespace(
            memory_command="add",
            text="new routing detail",
            tag=["routing"],
            task_id=None,
            supersedes=[1],
            project_root=tmp_path,
            format="plain",
        )
    )
    assert code == 0
    facts = load_facts(path)
    assert len(facts) == 2
    assert facts[1].supersedes == (1,)
    selected = select_facts(
        facts,
        query=FactQuery(
            title="routing",
            description="complexity report",
        ),
    )
    assert [f.id for f in selected] == [2]
    capsys.readouterr()


def _write_routing_topic(tmp_path: Path, *, body_sentence: str) -> None:
    topics_dir = tmp_path / "ai-context" / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)
    (topics_dir / "routing.md").write_text(
        f"""---
id: routing
description: routing module
paths: src/cyclopsctl/routing.py
tags: routing
---

Background context. {body_sentence} More detail for agents.
""",
        encoding="utf-8",
    )


def test_select_facts_skips_facts_subsumed_by_attached_topic_bodies(
    tmp_path: Path,
) -> None:
    duplicate = "Routing uses the complexity report for every decision"
    _write_routing_topic(tmp_path, body_sentence=duplicate)
    facts = [
        ProjectFact(1, duplicate, ("routing",), None, "t"),
        ProjectFact(2, "Unique gardening note xyzabc only in facts", ("routing",), None, "t"),
    ]
    query = FactQuery(title="routing")

    selected = select_facts(
        facts,
        query=query,
        attached_topic_ids=["routing"],
        project_root=tmp_path,
    )
    assert [fact.id for fact in selected] == [2]

    without_topics = select_facts(
        facts,
        query=query,
        attached_topic_ids=["routing"],
    )
    assert [fact.id for fact in without_topics] == [1, 2]

    normalized_dup = ProjectFact(
        3,
        "ROUTING USES THE COMPLEXITY REPORT FOR EVERY DECISION.",
        ("routing",),
        None,
        "t",
    )
    assert select_facts(
        [normalized_dup],
        query=query,
        attached_topic_ids=["routing"],
        project_root=tmp_path,
    ) == []


def test_memory_topics_lists_valid_and_invalid_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace

    topics_dir = tmp_path / "ai-context" / "topics"
    topics_dir.mkdir(parents=True)
    (topics_dir / "routing.md").write_text(
        """---
id: routing
description: routing module
paths: src/cyclopsctl/routing.py
---

Routing background.
""",
        encoding="utf-8",
    )
    (topics_dir / "broken.md").write_text(
        """---
id: broken
description: missing paths key
---

Body without paths in frontmatter.
""",
        encoding="utf-8",
    )

    code = run_memory_command(
        Namespace(
            memory_command="topics",
            task=None,
            tag=None,
            project_root=tmp_path,
        )
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "routing" in captured.out
    assert "routing module" in captured.out
    assert "broken.md" in captured.err


def test_memory_topics_task_simulates_selection_without_store_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace

    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks

    topics_dir = tmp_path / "ai-context" / "topics"
    topics_dir.mkdir(parents=True)
    (topics_dir / "routing.md").write_text(
        """---
id: routing
description: routing module
paths: src/cyclopsctl/routing.py
---

Routing background.
""",
        encoding="utf-8",
    )
    task = {
        "id": 7,
        "title": "Work on routing",
        "description": "",
        "details": "",
        "paths": ["src/cyclopsctl/routing.py"],
        "dependencies": [],
        "status": "pending",
    }
    ensure_native_layout(tmp_path)
    tasks_path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    save_tag_tasks(tasks_path, [task], tag="master")
    before_bytes = tasks_path.read_bytes()

    code = run_memory_command(
        Namespace(
            memory_command="topics",
            task=7,
            tag=None,
            project_root=tmp_path,
        )
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "ids=routing" in captured.out
    assert tasks_path.read_bytes() == before_bytes


def test_memory_list_task_uses_stored_topics_for_ranking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace

    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks

    path = facts_path(tmp_path)
    append_fact(path, text="Unrelated gardening note only xyz", tags=("notes",))
    append_fact(path, text="desk topic note about queues", tags=("desk",))
    ensure_native_layout(tmp_path)
    task = {
        "id": 9,
        "title": "Alpha bravo",
        "description": "charlie delta",
        "details": "",
        "paths": [],
        "dependencies": [],
        "status": "pending",
        "topics": ["desk"],
    }
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", [task], tag="master")

    without_topics = select_facts(
        load_facts(path),
        query=FactQuery(
            task_id=9,
            title=task["title"],
            description=task["description"],
            details=task["details"],
        ),
    )
    assert all(fact.text != "desk topic note about queues" for fact in without_topics)

    code = run_memory_command(
        Namespace(
            memory_command="list",
            format="plain",
            task=9,
            tag=None,
            project_root=tmp_path,
        )
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "desk topic note about queues" in out


def test_memory_list_task_resolves_topics_without_store_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace

    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks

    duplicate = "Routing uses the complexity report for every decision"
    _write_routing_topic(tmp_path, body_sentence=duplicate)
    path = facts_path(tmp_path)
    append_fact(path, text=duplicate, tags=("routing",))
    append_fact(
        path,
        text="Unique gardening note xyzabc only in facts",
        tags=("routing",),
    )
    task = {
        "id": 7,
        "title": "Work on routing",
        "description": "",
        "details": "",
        "paths": ["src/cyclopsctl/routing.py"],
        "dependencies": [],
        "status": "pending",
    }
    ensure_native_layout(tmp_path)
    tasks_path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    save_tag_tasks(tasks_path, [task], tag="master")
    before_bytes = tasks_path.read_bytes()

    code = run_memory_command(
        Namespace(
            memory_command="list",
            format="plain",
            task=7,
            tag=None,
            project_root=tmp_path,
        )
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "Unique gardening note xyzabc only in facts" in out
    assert duplicate not in out
    assert tasks_path.read_bytes() == before_bytes


def test_memory_topics_task_missing_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from argparse import Namespace

    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks

    ensure_native_layout(tmp_path)
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", [], tag="master")

    code = run_memory_command(
        Namespace(
            memory_command="topics",
            task=9999,
            tag=None,
            project_root=tmp_path,
        )
    )
    assert code != 0
    assert "task not found" in capsys.readouterr().err


def test_memory_cli_reexports_migration_helpers() -> None:
    assert cli_plan_ai_context_migration is plan_ai_context_migration
    assert cli_migrate_ai_context_file is migrate_ai_context_file


def test_plan_ai_context_migration_old_form_strings() -> None:
    text = (
        "# Title\n\n"
        "## Architecture & Data Model\n"
        "See arch.\n\n"
        "## Custom Area\n"
        "Stay.\n"
    )
    arch = "## Architecture & Data Model"
    body = "\nSee arch.\n\n"
    assert plan_ai_context_migration(text) == [
        f"{arch} ({len(arch) + len(body)} characters) will be deleted",
        "## Custom Area will no longer be injected into prompts",
    ]


def test_plan_ai_context_migration_policy_form_is_empty() -> None:
    text = "# Title\n\n## Start here\n- docs\n\n## Custom Area\nStay.\n"
    assert plan_ai_context_migration(text) == []


def test_select_facts_scopes_source_task_by_tag() -> None:
    facts = [
        ProjectFact(1, "Alpha task 1 note", ("alpha",), 1, "t", source_tag="phase-a"),
        ProjectFact(2, "Beta task 1 note", ("beta",), 1, "t", source_tag="phase-b"),
        ProjectFact(3, "Legacy untagged task 1 note", ("legacy",), 1, "t"),
        ProjectFact(4, "Beta dependency task 2 note", ("beta",), 2, "t", source_tag="phase-b"),
        ProjectFact(5, "Alpha dependency task 2 note", ("alpha",), 2, "t", source_tag="phase-a"),
    ]
    selected = select_facts(
        facts,
        query=FactQuery(
            task_id=1,
            title="Unrelated xyz",
            dependency_ids=(2,),
            tag="phase-b",
        ),
    )
    assert [fact.id for fact in selected] == [2, 4]


def test_select_facts_allows_agent_runtime_tag_in_token_overlap() -> None:
    facts = [
        ProjectFact(
            1,
            "Orchestrator verification failure log for dashboard",
            ("auto", "runtime"),
            1,
            "t",
            source_tag="phase-a",
        ),
        ProjectFact(
            2,
            "RunDashboardState lock ordering prevents dashboard deadlock",
            ("runtime",),
            10,
            "t",
            source_tag="phase-a",
        ),
    ]
    selected = select_facts(
        facts,
        query=FactQuery(
            task_id=3,
            title="Update dashboard rendering",
            tag="phase-b",
        ),
    )
    assert [fact.id for fact in selected] == [2]


def test_append_fact_infers_source_tag_from_active_task_store(tmp_path: Path) -> None:
    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks, set_current_tag

    ensure_native_layout(tmp_path)
    tasks_path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    state_path = tmp_path / ".cyclopsctl" / "tasks" / "state.json"
    save_tag_tasks(tasks_path, [], tag="upgrade-phase")
    set_current_tag(state_path, "upgrade-phase")

    path = facts_path(tmp_path)
    fact = append_fact(path, text="Upgrade metadata lives in project.json", source_task=1)
    assert fact.source_tag == "upgrade-phase"
    loaded = load_facts(path)
    assert loaded[0].source_tag == "upgrade-phase"

