"""Shared ai-context policy-form migration used by ``memory migrate`` and later upgrades."""

from __future__ import annotations

from pathlib import Path

from cyclopsctl.prompt import (
    _POLICY_ALLOWED_HEADINGS,
    _split_h2_sections,
    is_policy_form,
)
from cyclopsctl.state import write_atomic
from cyclopsctl.topics import load_all_topics, write_topic_index
from cyclopsctl.workflow_gen import workflow_backup_path

_DELETED_HEADINGS = (
    "## Architecture & Data Model",
    "## Where Things Live",
    "## Project Memory",
)
_START_HERE_HEADING = "## Start here"
_FALLBACK_START_HERE = (
    "## Start here\n"
    "- Current implementation handover: `current-handover-prompt.md`\n"
    "- Documentation map: `docs/index.md`\n"
    "- Topic files: `ai-context/topics/`\n"
    "- Project facts: `.cyclopsctl/memory/facts.jsonl`\n"
    "- **Memory system:** Orchestrated runs attach matching topic files and project facts automatically. In ad-hoc chats, read relevant `ai-context/topics/<id>.md` files from the topic index above and check `cyclopsctl memory list` (or `cyclopsctl memory topics`) before editing; record new durable facts with `cyclopsctl memory add` rather than editing `ai-context.md`.\n"
)


def _workflow_ai_context_template() -> Path:
    return Path(__file__).resolve().parent / "templates" / "workflow-ai-context.md"


def _join_h2_sections(parts: list[tuple[str | None, str]]) -> str:
    chunks: list[str] = []
    for heading, body in parts:
        if heading is None:
            chunks.append(body)
        else:
            chunks.append(heading)
            chunks.append(body)
    return "".join(chunks)


def _section_char_count(heading: str, body: str) -> int:
    return len(heading) + len(body)


def _start_here_section() -> tuple[str, str]:
    """Heading and body of ``## Start here`` from the bundled workflow template."""
    template_path = _workflow_ai_context_template()
    if template_path.is_file():
        for heading, body in _split_h2_sections(template_path.read_text(encoding="utf-8")):
            if heading == _START_HERE_HEADING:
                return heading, body if body.endswith("\n") else body + "\n"
    parts = _split_h2_sections(_FALLBACK_START_HERE)
    for heading, body in parts:
        if heading == _START_HERE_HEADING:
            return heading, body if body.endswith("\n") else body + "\n"
    return _START_HERE_HEADING, "\n"


def _insert_start_here(
    parts: list[tuple[str | None, str]],
    section: tuple[str, str],
) -> list[tuple[str | None, str]]:
    inserted = list(parts)
    for index, (heading, _body) in enumerate(inserted):
        if heading == "## Conventions":
            inserted.insert(index + 1, section)
            return inserted
    inserted.append(section)
    return inserted


def _topics_dir(project_root: Path) -> Path:
    return project_root / "ai-context" / "topics"


def _migrate_ai_context(text: str, topics_dir: Path) -> str:
    parts = [
        (heading, body)
        for heading, body in _split_h2_sections(text)
        if heading not in _DELETED_HEADINGS
    ]
    parts = _insert_start_here(parts, _start_here_section())
    rewritten = _join_h2_sections(parts)
    topics = load_all_topics(topics_dir)
    return write_topic_index(rewritten, topics)


def plan_ai_context_migration(text: str) -> list[str]:
    """Describe heading deletions and non-allowlisted sections. No I/O.

    Already-policy-form text (``## Start here``) yields an empty plan.
    Headings come from ``prompt._H2_HEADING_RE``; allowlisting uses
    ``prompt._POLICY_ALLOWED_HEADINGS``.
    """
    if is_policy_form(text):
        return []
    parts = _split_h2_sections(text)
    by_heading = {heading: body for heading, body in parts if heading is not None}
    lines: list[str] = []
    for heading in _DELETED_HEADINGS:
        body = by_heading.get(heading)
        if body is None:
            continue
        count = _section_char_count(heading, body)
        lines.append(f"{heading} ({count} characters) will be deleted")
    for heading, _body in parts:
        if heading is None or heading in _DELETED_HEADINGS:
            continue
        if heading not in _POLICY_ALLOWED_HEADINGS:
            lines.append(f"{heading} will no longer be injected into prompts")
    return lines


def migrate_ai_context_file(
    project_root: Path,
    *,
    write_backup: bool = False,
) -> tuple[bool, Path | None]:
    """Rewrite ``ai-context.md`` into policy form.

    Does not import project-memory bullets; callers do that themselves.
    Returns ``(changed, backup_path)``. Policy-form files return ``(False, None)``.
    """
    path = project_root / "ai-context.md"
    original = path.read_text(encoding="utf-8")
    if is_policy_form(original):
        return False, None
    updated = _migrate_ai_context(original, _topics_dir(project_root))
    backup_path: Path | None = None
    if write_backup:
        backup_path = workflow_backup_path(path)
        write_atomic(backup_path, original, newline="")
    write_atomic(path, updated, newline="")
    return True, backup_path
