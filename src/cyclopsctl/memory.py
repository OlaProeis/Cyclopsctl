"""Append-only project facts and task-relevant prompt selection."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.cli import TasksCliError
from cyclopsctl.tasks.store import TaskStoreError
from cyclopsctl.tasks.types import NextTaskResult, TaskShowDetail

logger = logging.getLogger(__name__)

FACTS_REL = Path(".cyclopsctl/memory/facts.jsonl")
MAX_SELECTED_FACTS = 12
MAX_SELECTED_FACT_CHARS = 6000
PROJECT_MEMORY_HEADING = "## Project Memory"
# Tags for facts cyclopsctl writes itself from runtime observations. They are
# injected like any other fact; ``source_task`` ties them to the task that was
# running so the next attempt at that task sees them first.
AUTO_RUNTIME_TAGS: tuple[str, ...] = ("auto", "runtime")
_NO_NEW_MEMORY = "no new project memory"
_PROJECT_MEMORY_HEADING_RE = re.compile(r"^##\s+Project Memory\s*$", re.MULTILINE)
_NEXT_HEADING_RE = re.compile(r"^##\s+", re.MULTILINE)
_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")
_TASK_PREFIX_RE = re.compile(r"^Task\s+(\d+)\s*:", re.IGNORECASE)
_WHITESPACE_RE = re.compile(r"\s+")


class MemoryStoreError(ValueError):
    """Facts file is missing required fields or is not valid JSONL."""


class FactsVerificationError(RuntimeError):
    """Update phase removed project facts."""


@dataclass(frozen=True)
class ProjectFact:
    """One durable project fact."""

    id: int
    text: str
    tags: tuple[str, ...]
    source_task: int | None
    created: str

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "text": self.text,
            "tags": list(self.tags),
            "created": self.created,
        }
        if self.source_task is not None:
            payload["source_task"] = self.source_task
        return payload


@dataclass(frozen=True)
class FactQuery:
    """Task text used to choose which facts to inject."""

    task_id: int | None = None
    title: str = ""
    description: str = ""
    details: str = ""
    dependency_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class FactsSnapshot:
    """Line count of the facts file before the update phase."""

    path: Path
    missing: bool
    line_count: int


def facts_path(project_root: Path) -> Path:
    """Return the facts JSONL path for a project."""
    return (project_root / FACTS_REL).resolve()


def load_facts(path: Path) -> list[ProjectFact]:
    """Load facts from JSONL. Missing file returns an empty list."""
    if not path.is_file():
        return []
    facts: list[ProjectFact] = []
    raw = path.read_text(encoding="utf-8")
    for line_number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise MemoryStoreError(
                f"facts file has invalid JSON on line {line_number}: {path}"
            ) from exc
        facts.append(_fact_from_payload(payload, path=path, line_number=line_number))
    return facts


def normalize_fact_text(text: str) -> str:
    """Case/whitespace/punctuation-insensitive key used for duplicate detection."""
    collapsed = _WHITESPACE_RE.sub(" ", text.strip().lower())
    return collapsed.rstrip(" .;:!")


def find_duplicate_fact(facts: list[ProjectFact], text: str) -> ProjectFact | None:
    """Return an existing fact whose normalized text equals ``text``'s."""
    key = normalize_fact_text(text)
    if not key:
        return None
    for fact in facts:
        if normalize_fact_text(fact.text) == key:
            return fact
    return None


def append_fact_detailed(
    path: Path,
    *,
    text: str,
    tags: tuple[str, ...] = (),
    source_task: int | None = None,
    dedup: bool = True,
) -> tuple[ProjectFact, bool]:
    """Append one fact; return ``(fact, created)``.

    With ``dedup`` (default) a fact whose normalized text already exists is
    not appended again and the existing fact is returned with ``created=False``.
    """
    cleaned = text.strip()
    if not cleaned:
        raise MemoryStoreError("fact text must be non-empty")
    existing = load_facts(path)
    if dedup:
        duplicate = find_duplicate_fact(existing, cleaned)
        if duplicate is not None:
            return duplicate, False
    next_id = max((fact.id for fact in existing), default=0) + 1
    fact = ProjectFact(
        id=next_id,
        text=cleaned,
        tags=tuple(tag.strip() for tag in tags if tag.strip()),
        source_task=source_task,
        created=_now(),
    )
    _write_facts(path, [*existing, fact])
    return fact, True


def append_fact(
    path: Path,
    *,
    text: str,
    tags: tuple[str, ...] = (),
    source_task: int | None = None,
    dedup: bool = True,
) -> ProjectFact:
    """Append one fact and rewrite the file atomically (no-op on duplicate text)."""
    fact, _created = append_fact_detailed(
        path,
        text=text,
        tags=tags,
        source_task=source_task,
        dedup=dedup,
    )
    return fact


def record_runtime_fact(
    project_root: Path,
    text: str,
    *,
    source_task: int | None,
    extra_tags: tuple[str, ...] = (),
) -> ProjectFact | None:
    """Append an orchestrator-observed fact; never raises.

    Used for budget/idle timeouts, productive-run drops, premium-model
    fallbacks, and handover-restore violations so the next attempt at the same
    task is warned without any agent or human involvement.
    """
    try:
        fact, created = append_fact_detailed(
            facts_path(project_root),
            text=text,
            tags=(*AUTO_RUNTIME_TAGS, *extra_tags),
            source_task=source_task,
        )
    except (MemoryStoreError, OSError) as exc:
        logger.warning("Could not record runtime fact: %s", exc)
        return None
    if created:
        logger.info("Recorded runtime fact %s for task %s", fact.id, source_task)
    return fact


def facts_grew(before: FactsSnapshot) -> bool:
    """True when the facts file has more non-empty lines than ``before``."""
    return capture_facts_snapshot(before.path).line_count > before.line_count


def render_fact_nudge_prompt(*, task_id: int, project_root: Path) -> str:
    """Short same-agent follow-up asking for durable facts after the update phase."""
    return (
        "You finished the update phase without appending any project facts. "
        "If this task taught something durable that a future task would need "
        "(a new module, a pattern, a gotcha, how things connect, a slow or "
        "resource-hungry test), append 1-3 facts now with\n\n"
        f"cyclopsctl memory add --text \"<fact>\" --tag <area> --task-id {task_id} "
        f"--project-root {project_root}\n\n"
        "Do not edit any files and do not run tests. If there is genuinely "
        "nothing worth remembering, reply with exactly: NONE"
    )


def select_facts_for_task(
    project_root: Path,
    *,
    task_id: int,
    tag: str | None = None,
    show_task_fn: Callable[..., TaskShowDetail] | None = None,
) -> list[ProjectFact]:
    """Facts the implementation prompt for ``task_id`` would receive."""
    facts = load_facts(facts_path(project_root))
    if not facts:
        return []
    query = FactQuery(task_id=task_id)
    if show_task_fn is not None:
        try:
            detail = show_task_fn(project_root, str(task_id), tag=tag)
        except (TasksCliError, TaskStoreError):
            detail = None
        if detail is not None:
            query = FactQuery(
                task_id=task_id,
                title=detail.title,
                description=detail.description or "",
                details=detail.details or "",
                dependency_ids=tuple(
                    int(dep) for dep in detail.dependencies if str(dep).isdigit()
                ),
            )
    return select_facts(facts, query=query)


def import_project_memory_if_absent(ai_context: Path, path: Path) -> int:
    """Copy ``## Project Memory`` bullets into facts when the store does not exist.

    Does not edit ``ai-context.md``. Skips filler "no new project memory" lines.
    """
    if path.is_file() or not ai_context.is_file():
        return 0
    bullets = project_memory_bullets(ai_context.read_text(encoding="utf-8"))
    if not bullets:
        return 0
    created = _now()
    facts = [
        ProjectFact(
            id=index,
            text=text,
            tags=("imported",),
            source_task=_source_task_from_text(text),
            created=created,
        )
        for index, text in enumerate(bullets, start=1)
    ]
    _write_facts(path, facts)
    return len(facts)


def project_memory_bullets(content: str) -> list[str]:
    """Return bullet texts from the Project Memory section."""
    section = _project_memory_section(content)
    if section is None:
        return []
    bullets: list[str] = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        text = stripped[2:].strip()
        if not text or _NO_NEW_MEMORY in text.lower():
            continue
        bullets.append(text)
    return bullets


def strip_project_memory_section(content: str) -> str:
    """Return ai-context text without any ``## Project Memory`` section.

    Long-running projects end up with more than one such section (an agent
    appended a second one at the end of the file); every occurrence is
    removed so the prompt carries rules and architecture, not the log.
    """
    trailing_newline = content.endswith("\n")
    trimmed = content
    for _ in range(50):  # bounded: one iteration per section
        match = _PROJECT_MEMORY_HEADING_RE.search(trimmed)
        if match is None:
            break
        rest = trimmed[match.end() :]
        next_heading = _NEXT_HEADING_RE.search(rest)
        if next_heading is None:
            trimmed = trimmed[: match.start()].rstrip()
        else:
            trimmed = (trimmed[: match.start()] + rest[next_heading.start() :]).rstrip()
    if trimmed == content:
        return content
    if trailing_newline:
        return trimmed + "\n"
    return trimmed


def select_facts(
    facts: list[ProjectFact],
    *,
    query: FactQuery,
    max_facts: int = MAX_SELECTED_FACTS,
    max_chars: int = MAX_SELECTED_FACT_CHARS,
) -> list[ProjectFact]:
    """Pick always-on, related, then token-overlapping facts within a budget."""
    task_tokens = _tokens(query.title, query.description, query.details)
    related_ids: set[int] = set(query.dependency_ids)
    if query.task_id is not None:
        related_ids.add(query.task_id)

    always: list[ProjectFact] = []
    related: list[ProjectFact] = []
    scored: list[tuple[int, int, ProjectFact]] = []
    for fact in facts:
        tags = {tag.lower() for tag in fact.tags}
        if "always" in tags:
            always.append(fact)
            continue
        if fact.source_task is not None and fact.source_task in related_ids:
            related.append(fact)
            continue
        score = len(_tokens(fact.text, " ".join(fact.tags)) & task_tokens)
        if score > 0:
            scored.append((score, fact.id, fact))
    scored.sort(key=lambda item: (-item[0], item[1]))
    ordered = [*always, *related, *[item[2] for item in scored]]
    unique: list[ProjectFact] = []
    seen: set[int] = set()
    for fact in ordered:
        if fact.id in seen:
            continue
        seen.add(fact.id)
        unique.append(fact)
    return _cap_facts(unique, max_facts=max_facts, max_chars=max_chars)


def render_facts_section(facts: list[ProjectFact]) -> str:
    """Render selected facts as a prompt section."""
    if not facts:
        return ""
    lines = ["# Project Facts", ""]
    for fact in facts:
        tag_label = ", ".join(fact.tags) if fact.tags else "untagged"
        lines.append(f"- ({tag_label}) {fact.text}")
    lines.append("")
    return "\n".join(lines)


def facts_section_for_task(
    project_root: Path,
    *,
    tag: str | None,
    task: NextTaskResult | None,
    show_task_fn: Callable[..., TaskShowDetail] | None = None,
) -> str:
    """Load facts and render the ones relevant to ``task``."""
    facts = load_facts(facts_path(project_root))
    if not facts or task is None:
        return ""
    query = FactQuery(
        task_id=task.numeric_id,
        title=task.title,
        description=task.description or "",
    )
    if show_task_fn is not None:
        try:
            detail = show_task_fn(project_root, str(task.numeric_id), tag=tag)
        except (TasksCliError, TaskStoreError):
            detail = None
        if detail is not None:
            dependency_ids = tuple(
                int(dep) for dep in detail.dependencies if str(dep).isdigit()
            )
            query = FactQuery(
                task_id=task.numeric_id,
                title=detail.title,
                description=detail.description or "",
                details=detail.details or "",
                dependency_ids=dependency_ids,
            )
    return render_facts_section(select_facts(facts, query=query))


def capture_facts_snapshot(path: Path) -> FactsSnapshot:
    """Count non-empty fact lines before the update phase."""
    if not path.is_file():
        return FactsSnapshot(path=path, missing=True, line_count=0)
    raw = path.read_text(encoding="utf-8")
    line_count = len([line for line in raw.splitlines() if line.strip()])
    return FactsSnapshot(path=path, missing=False, line_count=line_count)


def verify_facts_after_update(before: FactsSnapshot) -> None:
    """Fail when the update phase deletes fact lines."""
    path = before.path
    if before.missing and not path.is_file():
        return
    if not path.is_file():
        raise FactsVerificationError(f"facts file removed during update: {path}")
    after = capture_facts_snapshot(path)
    if after.line_count < before.line_count:
        raise FactsVerificationError(
            "facts file shrank during update "
            f"(before={before.line_count} lines, after={after.line_count} lines, "
            f"path={path})"
        )


def _write_facts(path: Path, facts: list[ProjectFact]) -> None:
    lines = [json.dumps(fact.to_dict(), sort_keys=True) for fact in facts]
    write_atomic(path, "\n".join(lines) + ("\n" if lines else ""))


def _fact_from_payload(payload: Any, *, path: Path, line_number: int) -> ProjectFact:
    if not isinstance(payload, dict):
        raise MemoryStoreError(f"fact on line {line_number} must be an object: {path}")
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise MemoryStoreError(f"fact on line {line_number} is missing text: {path}")
    raw_id = payload.get("id")
    try:
        fact_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise MemoryStoreError(f"fact on line {line_number} has an invalid id: {path}") from exc
    raw_tags = payload.get("tags", [])
    if not isinstance(raw_tags, list) or not all(isinstance(tag, str) for tag in raw_tags):
        raise MemoryStoreError(f"fact on line {line_number} tags must be strings: {path}")
    source = payload.get("source_task")
    source_task: int | None
    if source is None:
        source_task = None
    else:
        try:
            source_task = int(source)
        except (TypeError, ValueError) as exc:
            raise MemoryStoreError(
                f"fact on line {line_number} has an invalid source_task: {path}"
            ) from exc
    created = payload.get("created")
    if not isinstance(created, str) or not created.strip():
        raise MemoryStoreError(f"fact on line {line_number} is missing created: {path}")
    return ProjectFact(
        id=fact_id,
        text=text.strip(),
        tags=tuple(raw_tags),
        source_task=source_task,
        created=created,
    )


def _project_memory_section(content: str) -> str | None:
    match = _PROJECT_MEMORY_HEADING_RE.search(content)
    if match is None:
        return None
    rest = content[match.end() :]
    next_heading = _NEXT_HEADING_RE.search(rest)
    if next_heading is None:
        return rest
    return rest[: next_heading.start()]


def _source_task_from_text(text: str) -> int | None:
    match = _TASK_PREFIX_RE.match(text.strip())
    if match is None:
        return None
    return int(match.group(1))


def _tokens(*parts: str) -> set[str]:
    return set(_TOKEN_RE.findall(" ".join(parts).lower()))


def _cap_facts(
    facts: list[ProjectFact],
    *,
    max_facts: int,
    max_chars: int,
) -> list[ProjectFact]:
    chosen: list[ProjectFact] = []
    total = 0
    for fact in facts:
        if len(chosen) >= max_facts:
            break
        extra = len(_bullet(fact))
        if chosen and total + extra > max_chars:
            break
        chosen.append(fact)
        total += extra
    return chosen


def _bullet(fact: ProjectFact) -> str:
    tag_label = ", ".join(fact.tags) if fact.tags else "untagged"
    return f"- ({tag_label}) {fact.text}\n"


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()
