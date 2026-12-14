"""Repository tests for task 4: cyclopsctl.toml.example and configuration docs."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_CONFIG = REPO_ROOT / "cyclopsctl.toml.example"
CLI_CONFIGURATION_DOC = REPO_ROOT / "docs" / "setup" / "cli-configuration.md"
DOCS_INDEX = REPO_ROOT / "docs" / "index.md"
GITIGNORE = REPO_ROOT / ".gitignore"

REQUIRED_TOML_KEYS = (
    "project_root",
    "cycles",
    "first_prompt",
    "current_handover",
    "update_handover",
    "complexity_report",
    "tag",
    "default_model",
    "plain",
)


def test_orchestrator_toml_example_exists():
    assert EXAMPLE_CONFIG.is_file(), "cyclopsctl.toml.example must exist at repo root"


def test_orchestrator_toml_example_parses_as_toml():
    tomllib.loads(EXAMPLE_CONFIG.read_text(encoding="utf-8"))


def _strip_hash_comments(text: str) -> str:
    """Drop comment lines and inline ``#`` suffixes for example TOML smoke tests."""
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            continue
        if "#" in line:
            line = line.split("#", 1)[0].rstrip()
        if line.strip():
            kept.append(line)
    return "\n".join(kept)


TIER_ROUTING_EXAMPLE_KEYS = (
    "escalate_on_failure",
    "missing_tier",
    "nudge_min_tier",
)


ITERATION_V2_EXAMPLE_KEYS = (
    "confirm_runs",
    "min_delta",
    "max_cost",
)

ITERATION_RESEARCH_EXAMPLE_KEYS = (
    "protected_paths",
    "preserve_paths",
    "check_timeout_seconds",
    "screen_timeout_seconds",
    "pivot_after",
    "domain",
)


def test_orchestrator_toml_example_documents_iteration_scored_loop_keys():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "# [iteration]" in text
    for key in ITERATION_V2_EXAMPLE_KEYS:
        assert key in text
        assert re.search(rf"#\s*{re.escape(key)}\s*=", text)


def test_orchestrator_toml_example_documents_iteration_research_keys():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "# [iteration]" in text
    for key in ITERATION_RESEARCH_EXAMPLE_KEYS:
        assert key in text
        assert re.search(rf"#\s*{re.escape(key)}\s*=", text)


def test_orchestrator_toml_example_documents_tier_routing_keys():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "escalate_on_failure" in text
    assert "[routing.tiers]" in text or "routing.tiers" in text
    assert re.search(r'#\s*low\s*=\s*"composer"', text)
    assert re.search(r'#\s*medium\s*=\s*"grok"', text)
    assert re.search(r'#\s*high\s*=\s*"neon"', text)
    assert re.search(r"missing_tier\s*=", text)
    for key in TIER_ROUTING_EXAMPLE_KEYS:
        assert key in text
    stripped = _strip_hash_comments(text)
    tomllib.loads(stripped)


def test_orchestrator_toml_example_has_cloud_section():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "[cloud]" in text
    assert re.search(r"^\s*enabled\s*=\s*false\s*$", text, re.MULTILINE)


def test_orchestrator_toml_example_contains_required_keys():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    for key in REQUIRED_TOML_KEYS:
        assert re.search(rf"^\s*{re.escape(key)}\s*=", text, re.MULTILINE), (
            f"cyclopsctl.toml.example must define {key!r}"
        )


def test_orchestrator_toml_example_has_explanatory_comments():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert text.count("#") >= len(REQUIRED_TOML_KEYS)
    assert "CLI flags always override" in text or "CLI flags override" in text


def test_orchestrator_toml_example_uses_generic_placeholders():
    text = EXAMPLE_CONFIG.read_text(encoding="utf-8")
    assert "/path/to/your/project" in text
    assert "G:/DEV" not in text
    assert "C:/Users" not in text
    assert "CURSOR_API_KEY" not in text


def test_cli_configuration_doc_describes_copy_and_run_workflow():
    text = CLI_CONFIGURATION_DOC.read_text(encoding="utf-8")
    assert "cyclopsctl.toml.example" in text
    assert "cyclopsctl.toml" in text
    # The project-root file is picked up without --config; --config is for other paths.
    assert "<project-root>/cyclopsctl.toml" in text
    assert "--config FILE" in text
    assert "cp cyclopsctl.toml.example cyclopsctl.toml" in text


def test_gitignore_ignores_local_orchestrator_toml():
    text = GITIGNORE.read_text(encoding="utf-8")
    assert re.search(r"^cyclopsctl\.toml\s*$", text, re.MULTILINE)


def test_gitignore_ignores_local_dev_folders_at_repo_root():
    text = GITIGNORE.read_text(encoding="utf-8")
    assert re.search(r"^/\.taskmaster/\s*$", text, re.MULTILINE)
    assert re.search(r"^/\.cursor/mcp\.json\s*$", text, re.MULTILINE)
    assert re.search(r"^/\.cursor/commands/\s*$", text, re.MULTILINE)
    assert re.search(r"^/\.cursor/rules/\s*$", text, re.MULTILINE)


@pytest.mark.parametrize("key", REQUIRED_TOML_KEYS)
def test_cli_configuration_doc_mentions_toml_key(key: str):
    text = CLI_CONFIGURATION_DOC.read_text(encoding="utf-8")
    assert f"`{key}`" in text


def test_docs_index_references_cloud_executor_runtime_doc():
    text = DOCS_INDEX.read_text(encoding="utf-8")
    assert "runtime/cloud-executor.md" in text


def test_cli_configuration_doc_documents_cloud_and_exit_six():
    text = CLI_CONFIGURATION_DOC.read_text(encoding="utf-8")
    assert "`[cloud]`" in text
    assert "| 6 |" in text or "| **6** |" in text


SKILL_COMMITTED = REPO_ROOT / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md"
SKILL_TEMPLATE = (
    REPO_ROOT / "src" / "cyclopsctl" / "templates" / "skills" / "cyclopsctl" / "SKILL.md"
)
PARSE_PRD_DOC = REPO_ROOT / "docs" / "tasks" / "parse-prd.md"
README = REPO_ROOT / "README.md"

_CLOUD_SECTION_HEADING = "## Cloud tasks (held run, exit code 6)"


def _extract_skill_cloud_section(text: str) -> str:
    start = text.index(_CLOUD_SECTION_HEADING)
    rest = text[start + len(_CLOUD_SECTION_HEADING) :]
    end = rest.find("\n## ")
    body = rest[:end] if end != -1 else rest
    return body.strip()


def test_operator_skill_copies_share_identical_cloud_section():
    committed = SKILL_COMMITTED.read_text(encoding="utf-8")
    template = SKILL_TEMPLATE.read_text(encoding="utf-8")
    assert _extract_skill_cloud_section(committed) == _extract_skill_cloud_section(template)


def test_operator_skill_copies_document_cloud_exit_and_set_status():
    for path in (SKILL_COMMITTED, SKILL_TEMPLATE):
        text = path.read_text(encoding="utf-8").lower()
        assert "exit code 6" in text
        assert "set-status" in text
        assert _CLOUD_SECTION_HEADING.lower() in text


def test_parse_prd_doc_mentions_cloud_assessment():
    text = PARSE_PRD_DOC.read_text(encoding="utf-8")
    assert "cloudAssessment" in text


def test_readme_cloud_tasks_section():
    text = README.read_text(encoding="utf-8")
    assert "### Cloud tasks" in text
    assert "[cloud]" in text
    assert "exit" in text and "6" in text
    assert "usage" in text.lower()


def test_operator_skill_copies_document_per_task_commits():
    for path in (SKILL_COMMITTED, SKILL_TEMPLATE):
        text = path.read_text(encoding="utf-8").lower()
        assert "commit_per_task" in text
        assert "is the committer" in text
        assert "git commit" in text
        assert "missing identity" in text or "user.name" in text
