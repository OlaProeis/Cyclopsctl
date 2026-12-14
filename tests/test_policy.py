"""Tests for policy-form ai-context detection and extraction."""

from __future__ import annotations

from pathlib import Path

from cyclopsctl.memory import facts_path, import_project_memory_if_absent, strip_project_memory_section
from cyclopsctl.prompt import extract_policy, is_policy_form


def test_is_policy_form_detects_start_here_marker():
    assert is_policy_form("# AI Context\n\n## Start here\n\ntopic one\n") is True
    assert is_policy_form("## Start here   \n") is True
    assert is_policy_form("# AI Context\n\n## Rules\n\nno marker\n") is False
    assert is_policy_form("") is False


def _sample_policy_form_text(*, start_here_body_lines: int = 2) -> str:
    start_lines = "\n".join(f"topic line {index}" for index in range(1, start_here_body_lines + 1))
    return "\n".join(
        [
            "# AI Context",
            "",
            "Intro before first heading.",
            "",
            "## Rules (DO NOT UPDATE)",
            "",
            "- rule one",
            "",
            "## Cyclopsctl prompt selection (read this first)",
            "",
            "prompt table intro",
            "",
            "## Implementation Phase Rules",
            "",
            "- implement only",
            "",
            "## Update Phase Rules",
            "",
            "- update docs",
            "",
            "## Handover Files",
            "",
            "handover table",
            "",
            "## Tech Stack",
            "",
            "Python",
            "",
            "## Conventions",
            "",
            "modularity",
            "",
            "## Architecture & Data Model",
            "",
            "SECRET ARCH",
            "",
            "<!-- cyclopsctl:topic-index -->",
            "- topic-a",
            "<!-- /cyclopsctl:topic-index -->",
            "",
            "## Where Things Live",
            "",
            "SECRET WHERE",
            "",
            "## Project Memory",
            "",
            "- old fact",
            "",
            "## Unknown Heading",
            "",
            "SECRET UNKNOWN",
            "",
            "## Start here",
            "",
            start_lines,
            "",
        ]
    )


def test_extract_policy_form_keeps_allowlist_and_drops_other_headings():
    text = _sample_policy_form_text()
    out = extract_policy(text, 1_000_000)

    for heading in (
        "## Rules (DO NOT UPDATE)",
        "## Cyclopsctl prompt selection (read this first)",
        "## Implementation Phase Rules",
        "## Update Phase Rules",
        "## Handover Files",
        "## Tech Stack",
        "## Conventions",
        "## Start here",
    ):
        assert heading in out

    assert "Intro before first heading." in out
    assert "<!-- cyclopsctl:topic-index -->" in out
    assert "topic-a" in out

    for forbidden in (
        "## Architecture & Data Model",
        "## Where Things Live",
        "## Project Memory",
        "## Unknown Heading",
        "SECRET ARCH",
        "SECRET WHERE",
        "SECRET UNKNOWN",
        "old fact",
    ):
        assert forbidden not in out


def test_extract_policy_form_truncates_start_here_body_to_thirty_lines():
    text = _sample_policy_form_text(start_here_body_lines=35)
    out = extract_policy(text, 1_000_000)

    start_idx = out.index("## Start here")
    body = out[start_idx + len("## Start here") :].lstrip("\n")
    assert len(body.splitlines()) == 30
    assert "topic line 30" in out
    assert "topic line 31" not in out


def test_extract_policy_legacy_form_strips_only_project_memory():
    text = (
        "# AI Context\n\n"
        "## Rules\n\n"
        "stay\n\n"
        "## Project Memory\n\n"
        "- drop me\n\n"
        "## Architecture & Data Model\n\n"
        "also stay\n"
    )
    assert not is_policy_form(text)
    expected = strip_project_memory_section(text)
    assert extract_policy(text, 1_000_000) == expected


def test_extract_policy_empty_string():
    assert extract_policy("", 100) == ""


def test_extract_policy_legacy_imports_memory_when_facts_missing(tmp_path: Path):
    ai_context = tmp_path / "ai-context.md"
    text = "# Rules\n\n## Project Memory\n\n- One durable fact.\n\n## Tech\n\nRust\n"
    ai_context.write_text(text, encoding="utf-8")
    facts = facts_path(tmp_path)

    out = extract_policy(
        text,
        1_000_000,
        ai_context_path=ai_context,
        project_facts_path=facts,
    )

    assert out == strip_project_memory_section(text)
    assert import_project_memory_if_absent(ai_context, facts) == 0
    assert facts.is_file()