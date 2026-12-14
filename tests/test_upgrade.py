"""Tests for project metadata and upgrade data types in upgrade.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from cyclopsctl.memory import load_facts
from cyclopsctl.memory_cli import plan_ai_context_migration
from cyclopsctl.prompt import is_policy_form
from cyclopsctl.state import DEFAULT_STATE_FILE, RunState, RunStateStatus, write_state
from cyclopsctl.status import OperatorCommandRefused
from cyclopsctl.upgrade import (
    CURRENT_LAYOUT_VERSION,
    MIGRATIONS,
    PROJECT_METADATA_REL,
    ProjectMetadata,
    ProjectMetadataError,
    apply_project_upgrade,
    assess_project_upgrade,
    load_project_metadata,
    save_project_metadata,
    stamp_project_metadata,
)
from cyclopsctl.workflow_gen import (
    _render_workflow_template,
    detect_outdated_reference_files,
    install_cyclopsctl_cursor_rules,
    install_cyclopsctl_skill,
    render_installed_reference,
    resolve_workflow_inputs,
)


def _write_raw_metadata(project_root: Path, payload: object) -> None:
    path = project_root / PROJECT_METADATA_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_metadata_round_trip_preserves_fields_and_unknown_keys(tmp_path: Path) -> None:
    meta = ProjectMetadata(
        version=1,
        layout_version=2,
        cyclopsctl_version="1.2.3",
        updated_at="2026-01-01T00:00:00Z",
        applied_migrations=("ref-sync", "workflow-refresh"),
        _extra={"customFlag": True, "notes": "keep me"},
    )
    save_project_metadata(tmp_path, meta)
    loaded = load_project_metadata(tmp_path)
    assert loaded == meta


def test_metadata_save_dedupes_applied_migrations_in_order(tmp_path: Path) -> None:
    meta = ProjectMetadata(
        version=1,
        layout_version=2,
        cyclopsctl_version="0.1.12",
        updated_at="2026-01-01T00:00:00Z",
        applied_migrations=("a", "b", "a", "c", "b"),
    )
    save_project_metadata(tmp_path, meta)
    on_disk = json.loads((tmp_path / PROJECT_METADATA_REL).read_text(encoding="utf-8"))
    assert on_disk["appliedMigrations"] == ["a", "b", "c"]
    loaded = load_project_metadata(tmp_path)
    assert loaded is not None
    assert loaded.applied_migrations == ("a", "b", "c")


def test_metadata_load_corrupt_json_raises(tmp_path: Path) -> None:
    path = tmp_path / PROJECT_METADATA_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ProjectMetadataError, match="valid JSON"):
        load_project_metadata(tmp_path)


def test_metadata_load_boolean_version_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": True,
            "layoutVersion": 2,
            "cyclopsctlVersion": "0.1.12",
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": [],
        },
    )
    with pytest.raises(ProjectMetadataError, match="version"):
        load_project_metadata(tmp_path)


def test_metadata_load_boolean_layout_version_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": 1,
            "layoutVersion": True,
            "cyclopsctlVersion": "0.1.12",
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": [],
        },
    )
    with pytest.raises(ProjectMetadataError, match="layoutVersion"):
        load_project_metadata(tmp_path)


def test_metadata_load_missing_cyclopsctl_version_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": 1,
            "layoutVersion": 2,
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": [],
        },
    )
    with pytest.raises(ProjectMetadataError, match="cyclopsctlVersion"):
        load_project_metadata(tmp_path)


def test_metadata_load_applied_migrations_non_string_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": 1,
            "layoutVersion": 2,
            "cyclopsctlVersion": "0.1.12",
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": ["ok", 42],
        },
    )
    with pytest.raises(ProjectMetadataError, match="appliedMigrations"):
        load_project_metadata(tmp_path)


def test_metadata_load_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_project_metadata(tmp_path) is None


def _write_topic(project_root: Path, name: str, paths: str) -> None:
    topics = project_root / "ai-context" / "topics"
    topics.mkdir(parents=True, exist_ok=True)
    (topics / f"{name}.md").write_text(
        "\n".join(
            [
                "---",
                f"id: {name}",
                "description: Topic used by upgrade advisory tests",
                f"paths: {paths}",
                "tags: upgrade",
                "---",
                "",
                "body",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_assess_greenfield_dir_not_initialized(tmp_path: Path) -> None:
    plan = assess_project_upgrade(tmp_path)
    assert plan.initialized is False
    assert plan.recorded_layout_version is None
    assert plan.recorded_cyclopsctl_version is None
    assert plan.metadata_present is False
    assert plan.newer_than_installed is False
    assert len(plan.pending) == 1
    assert plan.pending[0].migration_id == "reference-files-sync"
    assert plan.needs_upgrade is False


def test_assess_legacy_tasks_json_without_project_metadata(tmp_path: Path) -> None:
    tasks = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks.parent.mkdir(parents=True)
    tasks.write_text("{}", encoding="utf-8")
    plan = assess_project_upgrade(tmp_path)
    assert plan.initialized is True
    assert plan.recorded_layout_version == 1
    assert plan.recorded_cyclopsctl_version is None
    assert plan.metadata_present is False
    assert plan.newer_than_installed is False
    assert plan.needs_upgrade is True


def test_assess_layout_version_newer_than_installed(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path)
    raw = json.loads((tmp_path / PROJECT_METADATA_REL).read_text(encoding="utf-8"))
    raw["layoutVersion"] = 99
    (tmp_path / PROJECT_METADATA_REL).write_text(json.dumps(raw), encoding="utf-8")
    plan = assess_project_upgrade(tmp_path)
    assert plan.initialized is True
    assert plan.metadata_present is True
    assert plan.recorded_layout_version == 99
    assert plan.newer_than_installed is True
    assert plan.needs_upgrade is False
    assert plan.current_layout_version == CURRENT_LAYOUT_VERSION


def test_advisory_dead_topic_paths_for_missing_file(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path)
    present = tmp_path / "src" / "present.py"
    present.parent.mkdir(parents=True)
    present.write_text("x", encoding="utf-8")
    _write_topic(tmp_path, "sample", "src/present.py, src/missing.py")
    plan = assess_project_upgrade(tmp_path)
    dead = [item for item in plan.advisories if item.kind == "dead-topic-paths"]
    assert len(dead) == 1
    assert "src/missing.py" in dead[0].detail
    assert "src/present.py" not in dead[0].detail
    assert dead[0].remediation == "Update paths: frontmatter in ai-context/topics/sample.md"


def test_advisory_glob_paths_do_not_false_positive(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path)
    _write_topic(tmp_path, "globs", "src/*.py, tests/test_?.py, docs/[ab].md")
    plan = assess_project_upgrade(tmp_path)
    assert [item for item in plan.advisories if item.kind == "dead-topic-paths"] == []


def test_advisory_gitignore_missing_cyclopsctl(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text("# .cyclopsctl\n*.pyc\n", encoding="utf-8")
    plan = assess_project_upgrade(tmp_path)
    kinds = [item.kind for item in plan.advisories]
    assert "gitignore-missing-cyclopsctl" in kinds

    (tmp_path / ".gitignore").write_text(".cyclopsctl/\n", encoding="utf-8")
    plan = assess_project_upgrade(tmp_path)
    assert all(item.kind != "gitignore-missing-cyclopsctl" for item in plan.advisories)


def test_advisories_alone_do_not_need_upgrade(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path)
    _sync_all_reference_copies(tmp_path)
    (tmp_path / ".git").mkdir()
    _write_topic(tmp_path, "gone", "does/not/exist.py")
    plan = assess_project_upgrade(tmp_path)
    assert plan.pending == ()
    assert plan.metadata_present is True
    assert plan.recorded_layout_version == CURRENT_LAYOUT_VERSION
    assert any(item.kind == "dead-topic-paths" for item in plan.advisories)
    assert any(item.kind == "gitignore-missing-cyclopsctl" for item in plan.advisories)
    assert plan.needs_upgrade is False


def test_stamp_project_metadata_writes_layout_version_two(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path, applied_migrations=("seed",))
    assert (tmp_path / PROJECT_METADATA_REL).is_file()
    loaded = load_project_metadata(tmp_path)
    assert loaded is not None
    assert loaded.layout_version == CURRENT_LAYOUT_VERSION
    assert loaded.layout_version == 2
    assert loaded.applied_migrations == ("seed",)


def _write_reference_copy(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _sync_all_reference_copies(project_root: Path) -> None:
    root = project_root
    install_cyclopsctl_cursor_rules(root, project_root_value=str(root.resolve()))
    install_cyclopsctl_skill(root, project_root_value=str(root.resolve()))
    _write_reference_copy(
        root / "prd.example.md",
        render_installed_reference("prd.example.md", root),
    )
    _write_reference_copy(
        root / ".cursor/rules/cyclopsctl/agent-workflow.mdc",
        render_installed_reference("cursor-rules/cyclopsctl/agent-workflow.mdc", root),
    )
    _write_reference_copy(
        root / ".cursor/skills/cyclopsctl/SKILL.md",
        render_installed_reference("skills/cyclopsctl/SKILL.md", root),
    )


def test_reference_files_sync_detects_outdated_prd_example(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    migration = MIGRATIONS[0]
    (root / "prd.example.md").write_text("# outdated\n", encoding="utf-8")

    detected = migration.detect(root)

    assert detected is not None
    assert detected.migration_id == "reference-files-sync"
    assert "prd.example.md" in detected.affected_paths
    assert detected.target_layout_version == 2


def test_reference_files_sync_detect_none_when_current(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    _sync_all_reference_copies(root)
    migration = MIGRATIONS[0]

    assert migration.detect(root) is None
    assert detect_outdated_reference_files(root) == ()


def test_reference_files_sync_apply_updates_and_second_detect_is_clean(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    migration = MIGRATIONS[0]
    (root / "prd.example.md").write_text("# outdated\n", encoding="utf-8")

    applied = migration.apply(root)

    assert "prd.example.md" in applied.changed_paths
    assert applied.migration_id == "reference-files-sync"
    assert (root / "prd.example.md").read_text(encoding="utf-8") == render_installed_reference(
        "prd.example.md", root
    )
    assert migration.detect(root) is None


def _workflow_refresh_migration():
    for migration in MIGRATIONS:
        if type(migration).__name__ == "_WorkflowRefresh":
            return migration
    raise AssertionError("workflow-refresh migration is not registered")


def test_workflow_refresh_detects_stale_update_handover_and_apply_is_idempotent(
    tmp_path: Path,
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    stale = "# Update\nDo the work.\n"
    handover = root / "update-handover-prompt.md"
    handover.write_text(stale, encoding="utf-8", newline="\n")
    migration = _workflow_refresh_migration()

    detected = migration.detect(root)

    assert detected is not None
    assert detected.migration_id == "workflow-refresh"
    assert detected.target_layout_version == 2
    assert detected.affected_paths == ("update-handover-prompt.md",)
    assert detected.summary == "Refresh stale cyclopsctl-owned workflow files"

    applied = migration.apply(root)

    assert applied.migration_id == "workflow-refresh"
    assert applied.changed_paths == ("update-handover-prompt.md",)
    assert "update-handover-prompt.md.bak" in applied.backup_paths
    backup = root / "update-handover-prompt.md.bak"
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == stale
    assert handover.read_text(encoding="utf-8") != stale
    assert migration.detect(root) is None


def test_workflow_refresh_excludes_foreign_ai_context(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(
        "Personal notes for another tool.\n",
        encoding="utf-8",
        newline="\n",
    )
    migration = _workflow_refresh_migration()

    assert migration.detect(root) is None


def test_workflow_refresh_excludes_file_matching_rendered_output(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    inputs = resolve_workflow_inputs(project_root=root.resolve(), prd_path=None)
    rendered = _render_workflow_template("workflow-ai-context.md", inputs)
    # Stale by the "lowest numeric" heuristic, but outside the rules span that
    # refresh rewrites, so the rendered result equals the file on disk.
    existing = rendered + "\nSelect the lowest numeric task id.\n"
    (root / "ai-context.md").write_text(existing, encoding="utf-8", newline="\n")
    migration = _workflow_refresh_migration()

    assert migration.detect(root) is None


_OLD_AI_CONTEXT = (
    "# Title\n\n"
    "## Conventions\n\n"
    "Follow the rules.\n\n"
    "## Architecture & Data Model\n\n"
    "See arch.\n\n"
    "## Where Things Live\n\n"
    "| Want | Look |\n\n"
    "## Project Memory\n\n"
    "- Keep the queue flat.\n\n"
    "## Custom Area\n\n"
    "This heading stays.\n"
)


def _ai_context_policy_migration():
    for migration in MIGRATIONS:
        if type(migration).__name__ == "_AiContextPolicyMigrate":
            return migration
    raise AssertionError("ai-context-policy-migrate is not registered")


def test_ai_context_policy_detects_old_form(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(_OLD_AI_CONTEXT, encoding="utf-8")
    migration = _ai_context_policy_migration()

    detected = migration.detect(root)

    assert detected is not None
    assert detected.migration_id == "ai-context-policy-migrate"
    assert detected.target_layout_version == 2
    assert detected.summary == "Convert ai-context.md to policy form"
    assert detected.affected_paths == (
        "ai-context.md",
        "ai-context.md.bak",
        ".cyclopsctl/memory/facts.jsonl",
    )
    assert detected.details == tuple(plan_ai_context_migration(_OLD_AI_CONTEXT))
    assert any(line.startswith("## Architecture & Data Model (") for line in detected.details)
    assert any(line.startswith("## Where Things Live (") for line in detected.details)
    assert any(line.startswith("## Project Memory (") for line in detected.details)


def test_ai_context_policy_skips_policy_form(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(
        "# Title\n\n## Start here\n- docs\n",
        encoding="utf-8",
    )
    migration = _ai_context_policy_migration()

    assert migration.detect(root) is None


def test_ai_context_policy_apply_backs_up_imports_and_rewrites(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    path = root / "ai-context.md"
    path.write_text(_OLD_AI_CONTEXT, encoding="utf-8")
    migration = _ai_context_policy_migration()

    applied = migration.apply(root)

    assert applied.migration_id == "ai-context-policy-migrate"
    assert applied.changed_paths == ("ai-context.md",)
    assert applied.notes == ()
    backup = root / "ai-context.md.bak"
    assert backup.is_file()
    assert str(backup) in applied.backup_paths
    assert backup.read_text(encoding="utf-8") == _OLD_AI_CONTEXT
    facts = load_facts(root / ".cyclopsctl" / "memory" / "facts.jsonl")
    assert [fact.text for fact in facts] == ["Keep the queue flat."]
    rewritten = path.read_text(encoding="utf-8")
    assert is_policy_form(rewritten)
    assert "## Architecture & Data Model" not in rewritten
    assert "## Project Memory" not in rewritten
    assert "## Custom Area" in rewritten


def test_ai_context_policy_second_detect_after_apply_is_none(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(_OLD_AI_CONTEXT, encoding="utf-8")
    migration = _ai_context_policy_migration()

    migration.apply(root)

    assert migration.detect(root) is None


_POLICY_AI_CONTEXT = "# Title\n\n## Start here\n\n## Conventions\n\nFollow the rules.\n"

_TOPIC_UPGRADE = (
    "---\n"
    "id: upgrade\n"
    "description: Project upgrade migrations\n"
    "paths: src/cyclopsctl/upgrade.py\n"
    "---\n\n"
    "Body.\n"
)


def _topic_index_sync_migration():
    for migration in MIGRATIONS:
        if type(migration).__name__ == "_TopicIndexSync":
            return migration
    raise AssertionError("topic-index-sync is not registered")


def _write_upgrade_topic(root: Path) -> None:
    topics = root / "ai-context" / "topics"
    topics.mkdir(parents=True)
    (topics / "upgrade.md").write_text(_TOPIC_UPGRADE, encoding="utf-8")


def test_topic_index_sync_detects_missing_block(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(_POLICY_AI_CONTEXT, encoding="utf-8")
    _write_upgrade_topic(root)
    migration = _topic_index_sync_migration()

    detected = migration.detect(root)

    assert detected is not None
    assert detected.migration_id == "topic-index-sync"
    assert detected.target_layout_version == 2
    assert detected.summary == "Sync topic index block in ai-context.md"
    assert detected.affected_paths == ("ai-context.md",)


def test_topic_index_sync_skips_when_index_matches(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(
        _POLICY_AI_CONTEXT
        + "\n<!-- cyclopsctl:topic-index -->\n"
        + "- `upgrade` — Project upgrade migrations. Paths: `src/cyclopsctl/upgrade.py`\n"
        + "<!-- /cyclopsctl:topic-index -->\n",
        encoding="utf-8",
    )
    _write_upgrade_topic(root)
    migration = _topic_index_sync_migration()

    assert migration.detect(root) is None


def test_topic_index_sync_apply_rewrites_and_second_detect_is_none(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    path = root / "ai-context.md"
    path.write_text(_POLICY_AI_CONTEXT, encoding="utf-8")
    _write_upgrade_topic(root)
    migration = _topic_index_sync_migration()

    applied = migration.apply(root)

    assert applied.migration_id == "topic-index-sync"
    assert applied.changed_paths == ("ai-context.md",)
    rewritten = path.read_text(encoding="utf-8")
    assert "<!-- cyclopsctl:topic-index -->" in rewritten
    assert "`upgrade`" in rewritten
    assert migration.detect(root) is None

    again = migration.apply(root)
    assert again.changed_paths == ()


def test_topic_index_sync_ignores_non_policy_form(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "ai-context.md").write_text(_OLD_AI_CONTEXT, encoding="utf-8")
    _write_upgrade_topic(root)
    migration = _topic_index_sync_migration()

    assert migration.detect(root) is None


def _setup_legacy_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    tasks = root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks.parent.mkdir(parents=True, exist_ok=True)
    tasks.write_text("{}", encoding="utf-8")
    inputs = resolve_workflow_inputs(project_root=root.resolve(), prd_path=None)
    base_ai_context = _render_workflow_template("workflow-ai-context.md", inputs)
    # Strip the policy-form heading so the fixture represents a pre-policy legacy file.
    base_ai_context = base_ai_context.replace("## Start here", "## Overview")
    legacy_ai_context = (
        base_ai_context.rstrip()
        + "\n\n## Architecture & Data Model\n\nSee arch.\n\n"
        + "## Where Things Live\n\n| Want | Look |\n\n"
        + "## Project Memory\n\n- Keep the queue flat.\n"
    )
    (root / "ai-context.md").write_text(legacy_ai_context, encoding="utf-8", newline="\n")
    (root / "update-handover-prompt.md").write_text(
        "# Update\nDo the work.\n", encoding="utf-8", newline="\n"
    )
    (root / "prd.example.md").write_text("# outdated\n", encoding="utf-8", newline="\n")
    _write_upgrade_topic(root)


def test_apply_project_upgrade_full_legacy_repo_and_idempotency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "legacy"
    _setup_legacy_repo(root)

    plan = assess_project_upgrade(root)
    assert [m.migration_id for m in plan.pending] == [
        "reference-files-sync",
        "workflow-refresh",
        "ai-context-policy-migrate",
    ]
    assert plan.needs_upgrade is True

    result = apply_project_upgrade(root)

    assert [m.migration_id for m in result.applied] == [
        "reference-files-sync",
        "workflow-refresh",
        "ai-context-policy-migrate",
    ]
    assert result.metadata_written is True
    assert result.layout_version_after == CURRENT_LAYOUT_VERSION
    assert (root / "update-handover-prompt.md.bak").is_file()
    assert (root / "ai-context.md.bak").is_file()

    facts = load_facts(root / ".cyclopsctl" / "memory" / "facts.jsonl")
    assert [fact.text for fact in facts] == ["Keep the queue flat."]

    rewritten = (root / "ai-context.md").read_text(encoding="utf-8")
    assert is_policy_form(rewritten)
    assert "<!-- cyclopsctl:topic-index -->" in rewritten
    assert "`upgrade`" in rewritten

    loaded = load_project_metadata(root)
    assert loaded is not None
    assert loaded.layout_version == 2
    assert loaded.applied_migrations == (
        "reference-files-sync",
        "workflow-refresh",
        "ai-context-policy-migrate",
    )

    second_plan = assess_project_upgrade(root)
    assert second_plan.pending == ()
    assert second_plan.needs_upgrade is False

    second_result = apply_project_upgrade(root)
    assert second_result.applied == ()
    assert second_result.metadata_written is False


def test_apply_project_upgrade_version_only_bump_preserves_extra_and_migrations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    _sync_all_reference_copies(root)
    save_project_metadata(
        root,
        ProjectMetadata(
            version=1,
            layout_version=CURRENT_LAYOUT_VERSION,
            cyclopsctl_version="0.0.1-old",
            updated_at="2026-01-01T00:00:00Z",
            applied_migrations=("reference-files-sync",),
            _extra={"customFlag": True},
        ),
    )

    result = apply_project_upgrade(root)

    assert result.applied == ()
    assert result.metadata_written is True
    loaded = load_project_metadata(root)
    assert loaded is not None
    assert loaded.layout_version == CURRENT_LAYOUT_VERSION
    assert loaded.applied_migrations == ("reference-files-sync",)
    assert loaded._extra == {"customFlag": True}
    assert loaded.cyclopsctl_version == result.cyclopsctl_version_after


def test_apply_project_upgrade_newer_than_installed_raises_without_writing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    stamp_project_metadata(root)
    meta_path = root / PROJECT_METADATA_REL
    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    raw["layoutVersion"] = 99
    before = json.dumps(raw)
    meta_path.write_text(before, encoding="utf-8")

    with pytest.raises(ProjectMetadataError, match="newer layout version"):
        apply_project_upgrade(root)

    assert meta_path.read_text(encoding="utf-8") == before


def test_apply_project_upgrade_refuses_in_agent_session_before_writes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CYCLOPSCTL_AGENT_SESSION", "1")
    root = tmp_path / "legacy"
    _setup_legacy_repo(root)

    with pytest.raises(OperatorCommandRefused):
        apply_project_upgrade(root)

    assert not (root / PROJECT_METADATA_REL).exists()
    assert not (root / "ai-context.md.bak").exists()
    assert (root / "prd.example.md").read_text(encoding="utf-8") == "# outdated\n"


def test_apply_project_upgrade_refuses_when_live_run_active(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "legacy"
    _setup_legacy_repo(root)
    write_state(
        root / DEFAULT_STATE_FILE,
        RunState(
            cycle_number=1,
            total_cycles=1,
            phase="implement",
            task_id=8,
            task_title="Upgrade",
            agent_id="a1",
            run_id="r1",
            last_event="running",
            status=RunStateStatus.RUNNING,
            updated_at="2026-01-01T00:00:00Z",
            project_root=str(root),
            pid=os.getpid(),
        ),
    )

    with pytest.raises(OperatorCommandRefused):
        apply_project_upgrade(root)

    assert not (root / PROJECT_METADATA_REL).exists()
    assert not (root / "ai-context.md.bak").exists()


def test_upgrade_import_boundary() -> None:
    forbidden = (
        "cursor_sdk",
        "cyclopsctl.loop",
        "cyclopsctl.runner",
        "cyclopsctl.session",
        "cyclopsctl.sdk_bridge",
    )
    code = (
        "import sys, cyclopsctl.upgrade; "
        f"loaded = [m for m in {forbidden!r} if m in sys.modules]; "
        "assert not loaded, f'Forbidden modules imported: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_apply_project_upgrade_partial_failure_does_not_stamp_v2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl import upgrade as upgrade_mod
    from cyclopsctl.upgrade import (
        MigrationApplyResult,
        MigrationDetection,
        ProjectMetadataError,
        load_project_metadata,
    )

    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "legacy"
    _setup_legacy_repo(root)

    class _FirstOk:
        migration_id = "first-ok"

        def detect(self, _r: Path) -> MigrationDetection:
            return MigrationDetection("first-ok", 2, "ok", ("a",))

        def apply(self, _r: Path) -> MigrationApplyResult:
            return MigrationApplyResult("first-ok", ("a",), ())

    class _SecondFail:
        migration_id = "second-fail"

        def detect(self, _r: Path) -> MigrationDetection:
            return MigrationDetection("second-fail", 2, "boom", ("b",))

        def apply(self, _r: Path) -> MigrationApplyResult:
            raise OSError("disk full")

    monkeypatch.setattr(upgrade_mod, "MIGRATIONS", (_FirstOk(), _SecondFail()))

    with pytest.raises(ProjectMetadataError, match="second-fail"):
        apply_project_upgrade(root)

    meta = load_project_metadata(root)
    assert meta is not None
    assert meta.layout_version == 1
    assert meta.applied_migrations == ("first-ok",)