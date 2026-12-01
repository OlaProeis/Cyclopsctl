"""Content checks for templates/parse-prd-prompt.md (warnings and paths)."""

from __future__ import annotations

from cyclopsctl.tasks.parse_prd import load_parse_prd_template


def test_parse_prd_prompt_retains_phase_cloud_and_granularity_guidance():
    template = load_parse_prd_template()
    assert "What ONE task is" in template
    assert "would plausibly score 7 or higher" in template
    assert "{{MAX_TASKS_SUFFIX}}" in template
    assert "{{phase_rules}}" in template
    assert "{{phase_field_rule}}" in template
    assert "{{phase_output_clause}}" in template
    assert "{{cloud_task_rules}}" in template


def test_parse_prd_prompt_includes_warnings_schema_and_paths_rules():
    template = load_parse_prd_template()
    assert "`warnings` array" in template
    assert "prdExcerpt" in template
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