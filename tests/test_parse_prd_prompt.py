"""Content checks for templates/parse-prd-prompt.md (warnings and paths)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.tasks.parse_prd import (
    load_parse_prd_template,
    render_parse_prd_prompt,
)

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
_AGENT_WORKFLOW_TEMPLATE = (
    _PACKAGE_ROOT
    / "src"
    / "cyclopsctl"
    / "templates"
    / "cursor-rules"
    / "cyclopsctl"
    / "agent-workflow.mdc"
)
_PARSE_PROMPT_BASELINE_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "parse_prd_prompt_baseline.txt"
)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prd.md").write_text("# Sample PRD\n\nBuild a widget.\n", encoding="utf-8")
    return root.resolve()


def test_parse_prd_prompt_retains_phase_cloud_and_granularity_guidance():
    template = load_parse_prd_template()
    assert "What ONE task is" in template
    assert "`modelTier`" in template
    assert "`tierReason`" in template
    assert "score about 3" not in template
    assert "{{MAX_TASKS_SUFFIX}}" in template
    assert "{{phase_rules}}" in template
    assert "{{phase_field_rule}}" in template
    assert "{{phase_output_clause}}" in template
    assert "{{cloud_task_rules}}" in template
    assert "{{iteration_rules}}" in template


def test_parse_prd_prompt_includes_warnings_schema_and_paths_rules():
    template = load_parse_prd_template()
    assert "`warnings` array" in template
    assert "prdExcerpt" in template
    assert "`prdExcerpt` is a JSON string" in template
    assert "`details` is a JSON string" in template
    assert "do not emit a markdown escape" in template
    assert "`warnings` may appear before or after `tasks`" in template
    assert "`reason`" in template
    assert "`paths`" in template
    assert "create, change, or delete" in template
    assert "globs" in template
    assert "Cargo.lock" in template
    assert "not a `Cargo.lock` next to the member" in template
    assert "Pipfile.lock" in template
    assert '"warnings"' in template
    assert '"paths"' in template


def test_parse_prd_prompt_includes_warn_and_do_not_warn_cases():
    template = load_parse_prd_template()
    assert "TBD" in template
    assert "decide later" in template
    assert "contradict" in template
    assert "out of scope" in template
    assert "already resolved" in template
    assert "more than one" in template
    assert "Do not stop" in template
    assert "drop" in template.lower()
    assert "`choices`" in template
    assert "taskIds" in template
    assert "Leave it as written" in template


def test_render_parse_prd_prompt_iteration_rules_when_enabled():
    prompt = render_parse_prd_prompt(
        prd_content="# PRD\n\nBuild it.",
        allow_iteration=True,
    )
    assert "## Iteration objective (scored loop)" in prompt
    assert "`objective` object beside `tasks`" in prompt
    assert "Do not set `attempt`" in prompt
    assert "{{iteration_rules}}" not in prompt


def test_render_parse_prd_prompt_omits_iteration_rules_when_disabled():
    prompt = render_parse_prd_prompt(
        prd_content="# PRD\n\nBuild it.",
        allow_iteration=False,
    )
    assert "Iteration objective (scored loop)" not in prompt
    assert "`objective` object beside `tasks`" not in prompt
    assert "{{iteration_rules}}" not in prompt


def test_render_parse_prd_prompt_mark_tasks_false_matches_baseline(project_root: Path):
    prd = project_root / "prd.md"
    prompt = render_parse_prd_prompt(
        prd_content=prd.read_text(encoding="utf-8"),
        mark_tasks=False,
    )
    assert "score about 3" not in prompt
    baseline = _PARSE_PROMPT_BASELINE_FIXTURE.read_text(encoding="utf-8")
    assert prompt == baseline


def test_bundled_agent_workflow_no_additive_ai_context_update_instruction():
    text = _AGENT_WORKFLOW_TEMPLATE.read_text(encoding="utf-8")
    assert "edit `ai-context.md` additively" not in text.lower()
    assert "architecture/conventions change (additive)" not in text
    assert "--status=done" not in text