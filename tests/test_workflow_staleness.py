"""Staleness heuristics for old-policy ``ai-context.md`` files and rules-only refresh."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from cyclopsctl.workflow_gen import (
    WorkflowGenConfig,
    ai_context_rules_run_full_tests,
    ai_context_rules_span,
    generate_workflow_files,
    merge_ai_context_rules,
    refresh_stale_workflow_files,
    update_prompt_missing_topics_guidance,
    update_prompt_tells_edit_ai_context_additively,
    workflow_file_staleness_reasons,
)

FIXTURES = Path(__file__).parent / "fixtures" / "workflow_gen"

# The shape of feermsim's ai-context.md before this change: old rules, then a
# large project memory that must survive a refresh.
LEGACY_AI_CONTEXT = """# Farm Sim - AI Context

Whole-project memory.

## Rules (DO NOT UPDATE)
- **Implementation sessions:** follow **Implementation Phase Rules** below only.
- Only do the task specified; do not start the next task or go over scope.
- Run `cargo test` after code changes to verify tests pass.
- Use Context7 MCP. Task operations use **`cyclopsctl tasks` CLI only**.

## Implementation Phase Rules
- **DO:** Implement and test only the current parent task described in the handover.
- **DO:** Run `cargo test` before finishing; meet the task test strategy.
- **DO NOT:** Mark tasks done or change task status.

## Update Phase Rules
- **DO:** Use `cyclopsctl tasks list pending --project-root X` and pick the **lowest numeric parent id** for the next handover.
- **DO:** Rewrite `current-handover-prompt.md` for the **next** task (this is the only time that file may change).
- **DO:** Use `cyclopsctl tasks` with `--project-root X` for all task commands.

## Conventions
- **Art:** Generators live under `tools/art/`; commit the PNGs they write.

## Architecture & Data Model
Huge paragraph about Bevy systems that must be preserved verbatim.

## Project Memory
- Fact one.
- Fact two.
"""


@pytest.fixture
def python_project(tmp_path: Path) -> Path:
    root = tmp_path / "python-api"
    root.mkdir()
    shutil.copy(FIXTURES / "python-api-prd.md", root / "prd.md")
    (root / "pyproject.toml").write_text("[project]\nname='api'\n", encoding="utf-8")
    return root.resolve()


def _minimal_non_stale_update_body() -> str:
    return (
        "# Custom Update\n\n## Cyclopsctl owns status and commits\n"
        "- **Do not** run `cyclopsctl tasks set-status`.\n"
        "- **Do not** run `git commit`.\n\n"
        "Use cyclopsctl tasks list when needed.\n"
        "Append one entry to `CHANGELOG.md`.\n"
        "Update `README.md` only when user-facing behavior changed.\n"
        "Edit `ai-context/topics/<id>.md` when needed.\n"
    )


def test_update_handover_stale_when_edit_ai_context_additively_phrase_present():
    content = _minimal_non_stale_update_body() + "\n- Edit `ai-context.md` additively when conventions change.\n"
    reasons = workflow_file_staleness_reasons(content, "update-handover-prompt.md")
    assert update_prompt_tells_edit_ai_context_additively(content)
    assert any("edit `ai-context.md` additively" in reason for reason in reasons)


def test_update_handover_stale_when_topics_path_missing():
    content = _minimal_non_stale_update_body().replace("Edit `ai-context/topics/<id>.md` when needed.\n", "")
    reasons = workflow_file_staleness_reasons(content, "update-handover-prompt.md")
    assert update_prompt_missing_topics_guidance(content)
    assert any("ai-context/topics/" in reason for reason in reasons)


def test_current_update_template_not_stale_for_topics_or_additive_reasons(
    python_project: Path,
):
    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    content = (python_project / "update-handover-prompt.md").read_text(encoding="utf-8")
    reasons = workflow_file_staleness_reasons(content, "update-handover-prompt.md")
    joined = " | ".join(reasons)
    assert "edit `ai-context.md` additively" not in joined
    assert "does not mention ai-context/topics/" not in joined


def test_refresh_stale_update_handover_for_additive_phrase_writes_backup(
    python_project: Path,
):
    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    update = python_project / "update-handover-prompt.md"
    stale = update.read_text(encoding="utf-8") + "\n- Edit `ai-context.md` additively.\n"
    update.write_text(stale, encoding="utf-8")

    result = refresh_stale_workflow_files(WorkflowGenConfig(project_root=python_project))

    assert "update-handover-prompt.md" in result.updated_paths
    assert "update-handover-prompt.md.bak" in result.backup_paths
    assert (python_project / "update-handover-prompt.md.bak").read_text(encoding="utf-8") == stale
    refreshed = update.read_text(encoding="utf-8")
    assert "ai-context/topics/" in refreshed
    assert "edit `ai-context.md` additively" not in refreshed.lower()


def test_ai_context_staleness_has_no_new_update_handover_topic_rules():
    reasons = workflow_file_staleness_reasons(LEGACY_AI_CONTEXT, "ai-context.md")
    joined = " | ".join(reasons)
    assert "does not mention ai-context/topics/" not in joined
    assert "edit `ai-context.md` additively" not in joined


def test_legacy_ai_context_is_stale_for_the_right_reasons():
    reasons = workflow_file_staleness_reasons(LEGACY_AI_CONTEXT, "ai-context.md")
    joined = " | ".join(reasons)
    assert "lowest numeric" in joined
    assert "rewrite current-handover-prompt.md" in joined
    assert "run the full test command itself" in joined
    # The structural markers are present, so those reasons must not fire.
    assert "missing Implementation Phase Rules" not in reasons
    assert "missing cyclopsctl tasks CLI references" not in reasons


def test_current_template_is_not_stale(python_project: Path):
    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    content = (python_project / "ai-context.md").read_text(encoding="utf-8")
    assert workflow_file_staleness_reasons(content, "ai-context.md") == ()
    assert ai_context_rules_run_full_tests(content) is False


@pytest.mark.parametrize(
    "line, expected",
    [
        ("- Run `cargo test` after code changes to verify tests pass.", True),
        ("- **DO:** Run `pytest` before finishing.", True),
        ("- Run **only targeted tests**; the full `cargo test` is run by cyclopsctl.", False),
        ("- the full `npm test` **at most once** per cycle", False),
        ("- **DO NOT:** Re-run `cargo test` in the update phase.", False),
        ("- Run `go test ./...` for the package you changed (targeted).", False),
        ("- The linter runs before pytest-cov uploads.", False),  # glued token
    ],
)
def test_rules_run_full_tests_heuristic(line: str, expected: bool):
    content = f"## Rules (DO NOT UPDATE)\n{line}\n\n## Conventions\n- x\n"
    assert ai_context_rules_run_full_tests(content) is expected


def test_rules_heuristic_ignores_text_outside_rules_span():
    content = (
        "## Rules (DO NOT UPDATE)\n- Only do the task.\n\n## Conventions\n"
        "- Run `cargo test` after code changes.\n"
    )
    assert ai_context_rules_run_full_tests(content) is False


def test_rules_span_requires_both_markers():
    assert ai_context_rules_span("## Rules (DO NOT UPDATE)\nx\n## Conventions\n") is not None
    assert ai_context_rules_span("## Rules (DO NOT UPDATE)\nx\n") is None
    assert ai_context_rules_span("## Conventions\n## Rules (DO NOT UPDATE)\n") is None


def test_merge_ai_context_rules_keeps_project_memory():
    rendered = (
        "# X - AI Context\n\nintro\n\n## Rules (DO NOT UPDATE)\n- NEW RULE\n\n"
        "## Implementation Phase Rules\n- new impl\n\n## Update Phase Rules\n- new update\n\n"
        "## Conventions\n- template convention\n\n## Where Things Live\n| a | b |\n"
    )
    merged = merge_ai_context_rules(LEGACY_AI_CONTEXT, rendered)
    assert merged.startswith("# Farm Sim - AI Context\n\nWhole-project memory.\n")
    assert "- NEW RULE" in merged and "- new update" in merged
    assert "lowest numeric" not in merged
    assert "Run `cargo test` after code changes" not in merged
    # Everything from ## Conventions on is the project's own.
    assert "- **Art:** Generators live under `tools/art/`" in merged
    assert "Huge paragraph about Bevy systems that must be preserved verbatim." in merged
    assert "- Fact two." in merged
    assert "template convention" not in merged


def test_merge_falls_back_to_full_template_without_markers():
    rendered = "## Rules (DO NOT UPDATE)\n- r\n## Conventions\n- c\n"
    assert merge_ai_context_rules("# no markers\n", rendered) == rendered


def test_refresh_replaces_only_rules_and_writes_backup(python_project: Path):
    target = python_project / "ai-context.md"
    target.write_text(LEGACY_AI_CONTEXT, encoding="utf-8")

    result = refresh_stale_workflow_files(WorkflowGenConfig(project_root=python_project))

    assert "ai-context.md" in result.updated_paths
    assert "ai-context.md.bak" in result.backup_paths
    assert (python_project / "ai-context.md.bak").read_text(encoding="utf-8") == LEGACY_AI_CONTEXT
    refreshed = target.read_text(encoding="utf-8")
    assert refreshed.startswith("# Farm Sim - AI Context")
    assert "- Fact two." in refreshed
    assert "Huge paragraph about Bevy systems" in refreshed
    assert "lowest numeric" not in refreshed
    assert "run by cyclopsctl" in refreshed
    assert workflow_file_staleness_reasons(refreshed, "ai-context.md") == ()


def test_launch_refreshes_stale_workflow_files(python_project: Path):
    from cyclopsctl.config import LaunchConfig
    from cyclopsctl.launcher import refresh_stale_workflow_at_launch

    generate_workflow_files(WorkflowGenConfig(project_root=python_project))
    update = python_project / "update-handover-prompt.md"
    update.write_text(
        "# Update Handover\n\n1. cyclopsctl tasks set-status --id=1 --status=done\n"
        "2. Pick the lowest numeric task id.\n\n- [ ] `python -m pytest` passes\n",
        encoding="utf-8",
    )
    (python_project / "ai-context.md").write_text(LEGACY_AI_CONTEXT, encoding="utf-8")

    config = LaunchConfig(
        project_root=python_project,
        first_prompt=python_project / "first.md",
        current_handover=python_project / "current-handover-prompt.md",
        update_handover=update,
        complexity_report=python_project / ".cyclopsctl" / "reports" / "complexity-report.json",
        ai_context=python_project / "ai-context.md",
        config_path=None,
    )
    lines = refresh_stale_workflow_at_launch(config)

    assert lines and lines[0].startswith("Stale workflow file(s) detected")
    assert any("Refreshed from current templates" in line for line in lines)
    assert (python_project / "update-handover-prompt.md.bak").is_file()
    refreshed_update = update.read_text(encoding="utf-8")
    assert "lowest numeric" not in refreshed_update
    assert "cyclopsctl tasks set-status" in refreshed_update
    assert "- Fact two." in (python_project / "ai-context.md").read_text(encoding="utf-8")
    # Second launch: nothing to do.
    assert refresh_stale_workflow_at_launch(config) == []


def test_launch_refresh_leaves_foreign_ai_context_alone(python_project: Path):
    from cyclopsctl.config import LaunchConfig
    from cyclopsctl.launcher import refresh_stale_workflow_at_launch

    foreign = "# My notes\n\nNothing about the orchestrator here.\n"
    (python_project / "ai-context.md").write_text(foreign, encoding="utf-8")
    config = LaunchConfig(
        project_root=python_project,
        first_prompt=python_project / "first.md",
        current_handover=python_project / "current-handover-prompt.md",
        update_handover=python_project / "update-handover-prompt.md",
        complexity_report=python_project / "complexity-report.json",
        ai_context=python_project / "ai-context.md",
        config_path=None,
    )
    lines = refresh_stale_workflow_at_launch(config)
    assert any("Left alone" in line for line in lines)
    assert (python_project / "ai-context.md").read_text(encoding="utf-8") == foreign
