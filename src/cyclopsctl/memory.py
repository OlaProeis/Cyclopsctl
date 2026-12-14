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
from cyclopsctl.topics import TOPIC_STOPWORDS

logger = logging.getLogger(__name__)

FACTS_REL = Path(".cyclopsctl/memory/facts.jsonl")
MAX_SELECTED_FACTS = 12
MAX_SELECTED_FACT_CHARS = 6000
MAX_ALWAYS_FACTS = 4
# Same frozenset task 2 uses for topic fallback scoring.
FACT_STOPWORDS = TOPIC_STOPWORDS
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
    supersedes: tuple[int, ...] = ()
    source_tag: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "text": self.text,
            "tags": list(self.tags),
            "created": self.created,
        }
        if self.source_task is not None:
            payload["source_task"] = self.source_task
        if self.source_tag is not None:
            payload["source_tag"] = self.source_tag
        if self.supersedes:
            payload["supersedes"] = list(self.supersedes)
        return payload


@dataclass(frozen=True)
class FactQuery:
    """Task text used to choose which facts to inject."""

    task_id: int | None = None
    title: str = ""
    description: str = ""
    details: str = ""
    dependency_ids: tuple[int, ...] = ()
    tag: str | None = None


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
    supersedes: tuple[int, ...] = (),
    source_tag: str | None = None,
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
    resolved_source_tag: str | None
    if source_tag is not None:
        resolved_source_tag = source_tag.strip() or None
    elif source_task is not None:
        inferred_root = _project_root_from_facts_path(path)
        resolved_source_tag = (
            _current_task_tag(inferred_root) if inferred_root is not None else None
        )
    else:
        resolved_source_tag = None
    next_id = max((fact.id for fact in existing), default=0) + 1
    fact = ProjectFact(
        id=next_id,
        text=cleaned,
        tags=tuple(tag.strip() for tag in tags if tag.strip()),
        source_task=source_task,
        created=_now(),
        supersedes=tuple(supersedes),
        source_tag=resolved_source_tag,
    )
    _write_facts(path, [*existing, fact])
    return fact, True


def append_fact(
    path: Path,
    *,
    text: str,
    tags: tuple[str, ...] = (),
    source_task: int | None = None,
    source_tag: str | None = None,
    dedup: bool = True,
) -> ProjectFact:
    """Append one fact and rewrite the file atomically (no-op on duplicate text)."""
    fact, _created = append_fact_detailed(
        path,
        text=text,
        tags=tags,
        source_task=source_task,
        source_tag=source_tag,
        dedup=dedup,
    )
    return fact


def record_runtime_fact(
    project_root: Path,
    text: str,
    *,
    source_task: int | None,
    source_tag: str | None = None,
    extra_tags: tuple[str, ...] = (),
) -> ProjectFact | None:
    """Append an orchestrator-observed fact; never raises.

    Used for budget/idle timeouts, productive-run drops, premium-model
    fallbacks, and handover-restore violations so the next attempt at the same
    task is warned without any agent or human involvement.
    """
    resolved_tag = (
        source_tag
        if source_tag is not None
        else (_current_task_tag(project_root) if source_task is not None else None)
    )
    try:
        fact, created = append_fact_detailed(
            facts_path(project_root),
            text=text,
            tags=(*AUTO_RUNTIME_TAGS, *extra_tags),
            source_task=source_task,
            source_tag=resolved_tag,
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


_TOPICS_UNSET = object()


def _memory_selection_config(project_root: Path):
    from cyclopsctl.config import (
        discover_config_path,
        load_effective_config,
        parse_memory_config,
    )

    config_path = discover_config_path(None, project_root)
    file_cfg = load_effective_config(config_path, profile=None)
    return parse_memory_config({}, file_cfg)


def _find_task_record(
    project_root: Path,
    task_id: int,
    tag: str | None,
) -> dict[str, Any] | None:
    from cyclopsctl.tasks.store import TaskStore

    store = TaskStore(project_root.resolve())
    active_tag = tag if tag is not None else store.current_tag()
    try:
        records = store.get_tasks_for_tag(active_tag)
    except TaskStoreError:
        return None
    for record in records:
        raw_id = record.get("id")
        if raw_id is None or str(raw_id) != str(task_id):
            continue
        return record
    return None


def _persisted_task_topics(
    project_root: Path,
    task_id: int,
    tag: str | None,
) -> list[str] | None | object:
    """Return topic ids, ``None`` when unset, or ``_TOPICS_UNSET`` when absent."""
    record = _find_task_record(project_root, task_id, tag)
    if record is None or "topics" not in record:
        return _TOPICS_UNSET
    from cyclopsctl.tasks.models import load_task_record

    try:
        return load_task_record(record).topics
    except ValueError:
        logger.warning(
            "task %s has an invalid topics field; resolving topics for fact selection",
            task_id,
        )
        return _TOPICS_UNSET


def _resolve_topic_ids_for_detail(
    project_root: Path,
    task_id: int,
    detail: TaskShowDetail,
) -> list[str]:
    from cyclopsctl.topics import resolve_topics

    memory = _memory_selection_config(project_root)
    topics_dir = project_root / "ai-context" / "topics"
    selected, _dropped = resolve_topics(
        list(detail.paths or []),
        detail.title or "",
        detail.description or "",
        detail.details or "",
        topics_dir,
        memory.topics_per_task,
        memory.topic_max_chars,
        memory.topics_max_chars,
        task_id=str(task_id),
    )
    return selected


def _attached_topic_ids_for_task(
    project_root: Path,
    task_id: int,
    tag: str | None,
    detail: TaskShowDetail | None,
) -> list[str]:
    if detail is None:
        return []
    stored = _persisted_task_topics(project_root, task_id, tag)
    if stored is not _TOPICS_UNSET:
        return list(stored or [])
    return _resolve_topic_ids_for_detail(project_root, task_id, detail)


def _project_root_from_facts_path(path: Path) -> Path | None:
    resolved = path.resolve()
    if (
        resolved.name == "facts.jsonl"
        and resolved.parent.name == "memory"
        and resolved.parent.parent.name == ".cyclopsctl"
    ):
        return resolved.parent.parent.parent
    return None


def _current_task_tag(project_root: Path) -> str | None:
    from cyclopsctl.tasks.store import TaskStore

    root = project_root.resolve()
    if not (root / ".cyclopsctl" / "tasks" / "tasks.json").is_file():
        return None
    try:
        current = TaskStore(root).current_tag()
    except (TaskStoreError, OSError):
        return None
    return current.strip() or None if isinstance(current, str) else None


def _resolve_query_tag(project_root: Path, tag: str | None) -> str | None:
    if tag is not None:
        cleaned = tag.strip()
        return cleaned or None
    return _current_task_tag(project_root)


def select_facts_for_task(
    project_root: Path,
    *,
    task_id: int,
    tag: str | None = None,
    show_task_fn: Callable[..., TaskShowDetail] | None = None,
    attached_topic_ids: list[str] | None = None,
) -> list[ProjectFact]:
    """Facts the implementation prompt for ``task_id`` would receive."""
    facts = load_facts(facts_path(project_root))
    if not facts:
        return []
    resolved_tag = _resolve_query_tag(project_root, tag)
    query = FactQuery(task_id=task_id, tag=resolved_tag)
    detail: TaskShowDetail | None = None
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
                tag=resolved_tag,
            )
    topic_ids = (
        list(attached_topic_ids)
        if attached_topic_ids is not None
        else _attached_topic_ids_for_task(project_root, task_id, tag, detail)
    )
    return select_facts(
        facts,
        query=query,
        attached_topic_ids=topic_ids,
        project_root=project_root,
    )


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


def token_overlap_score(fact_text: str, *task_parts: str) -> int:
    """Shared non-stopword tokens between a fact and task text. Digits do not count."""
    return len(_content_tokens(fact_text) & _content_tokens(*task_parts))


def select_facts(
    facts: list[ProjectFact],
    *,
    query: FactQuery,
    attached_topic_ids: list[str] | None = None,
    project_root: Path | None = None,
    max_facts: int = MAX_SELECTED_FACTS,
    max_chars: int = MAX_SELECTED_FACT_CHARS,
) -> list[ProjectFact]:
    """Rank facts in five steps, then apply the fact and character caps.

    1. Tag ``always``, newest id first, at most four.
    2. ``source_task`` is the current task (scoped by ``query.tag`` when set).
    3. ``source_task`` is a dependency of the current task (scoped by ``query.tag`` when set).
    4. A tag equals an attached topic id.
    5. Token overlap with title, description, and details.

    Orchestrator-generated facts (tagged ``auto``) compete only in steps 2 and 3.

    Facts whose id appears in any ``supersedes`` list on disk are never selected.
    """
    superseded_ids = _superseded_fact_ids(facts)
    facts = [fact for fact in facts if fact.id not in superseded_ids]
    topic_ids = {topic_id.lower() for topic_id in (attached_topic_ids or []) if topic_id}
    task_tokens = _content_tokens(query.title, query.description, query.details)
    dependency_ids = set(query.dependency_ids)

    always = [fact for fact in facts if _has_tag(fact, "always")]
    always.sort(key=lambda fact: fact.id, reverse=True)
    chosen: list[ProjectFact] = list(always[:MAX_ALWAYS_FACTS])
    used = {fact.id for fact in chosen}

    same_task: list[ProjectFact] = []
    dependencies: list[ProjectFact] = []
    by_topic: list[ProjectFact] = []
    scored: list[tuple[int, int, ProjectFact]] = []
    for fact in facts:
        if fact.id in used:
            continue
        task_tag_matches = _source_task_matches_tag(fact, query.tag)
        if task_tag_matches and query.task_id is not None and fact.source_task == query.task_id:
            same_task.append(fact)
            used.add(fact.id)
            continue
        if task_tag_matches and fact.source_task is not None and fact.source_task in dependency_ids:
            dependencies.append(fact)
            used.add(fact.id)
            continue
        if _is_auto_or_runtime(fact):
            continue
        if topic_ids and (_tag_set(fact) & topic_ids):
            by_topic.append(fact)
            used.add(fact.id)
            continue
        score = len(_content_tokens(fact.text) & task_tokens)
        if score > 0:
            scored.append((score, fact.id, fact))
    scored.sort(key=lambda item: (-item[0], item[1]))
    ordered = [
        *chosen,
        *same_task,
        *dependencies,
        *by_topic,
        *[item[2] for item in scored],
    ]
    capped = _cap_facts(ordered, max_facts=max_facts, max_chars=max_chars)
    return _drop_facts_subsumed_by_attached_topics(
        capped,
        project_root=project_root,
        attached_topic_ids=attached_topic_ids or [],
    )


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
    attached_topic_ids: list[str] | None = None,
) -> str:
    """Load facts and render the ones relevant to ``task``."""
    facts = load_facts(facts_path(project_root))
    if not facts or task is None:
        return ""
    resolved_tag = _resolve_query_tag(project_root, tag or task.tag)
    query = FactQuery(
        task_id=task.numeric_id,
        title=task.title,
        description=task.description or "",
        tag=resolved_tag,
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
                tag=resolved_tag,
            )
    return render_facts_section(
        select_facts(
            facts,
            query=query,
            attached_topic_ids=list(attached_topic_ids or []),
            project_root=project_root,
        )
    )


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
    raw_source_tag = payload.get("source_tag")
    source_tag: str | None
    if raw_source_tag is None:
        source_tag = None
    elif isinstance(raw_source_tag, str) and raw_source_tag.strip():
        source_tag = raw_source_tag.strip()
    else:
        raise MemoryStoreError(
            f"fact on line {line_number} has an invalid source_tag: {path}"
        )
    created = payload.get("created")
    if not isinstance(created, str) or not created.strip():
        raise MemoryStoreError(f"fact on line {line_number} is missing created: {path}")
    raw_supersedes = payload.get("supersedes", [])
    supersedes: tuple[int, ...] = ()
    if raw_supersedes != []:
        if not isinstance(raw_supersedes, list):
            raise MemoryStoreError(
                f"fact on line {line_number} supersedes must be a list: {path}"
            )
        parsed: list[int] = []
        for item in raw_supersedes:
            try:
                parsed.append(int(item))
            except (TypeError, ValueError) as exc:
                raise MemoryStoreError(
                    f"fact on line {line_number} supersedes must be integers: {path}"
                ) from exc
        supersedes = tuple(parsed)
    return ProjectFact(
        id=fact_id,
        text=text.strip(),
        tags=tuple(raw_tags),
        source_task=source_task,
        created=created,
        supersedes=supersedes,
        source_tag=source_tag,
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


def _content_tokens(*parts: str) -> set[str]:
    return {
        token
        for token in _tokens(*parts)
        if token not in FACT_STOPWORDS and not token.isdigit()
    }


def _tag_set(fact: ProjectFact) -> set[str]:
    return {tag.lower() for tag in fact.tags}


def _has_tag(fact: ProjectFact, tag: str) -> bool:
    return tag in _tag_set(fact)


def _source_task_matches_tag(fact: ProjectFact, query_tag: str | None) -> bool:
    if query_tag is None:
        return True
    return fact.source_tag == query_tag


def _is_auto_or_runtime(fact: ProjectFact) -> bool:
    tags = _tag_set(fact)
    return "auto" in tags


def _superseded_fact_ids(facts: list[ProjectFact]) -> set[int]:
    """Ids listed in any fact's ``supersedes`` field."""
    out: set[int] = set()
    for fact in facts:
        out.update(fact.supersedes)
    return out


def _drop_facts_subsumed_by_attached_topics(
    facts: list[ProjectFact],
    *,
    project_root: Path | None,
    attached_topic_ids: list[str],
) -> list[ProjectFact]:
    """Remove facts whose normalized text is already in an attached topic body."""
    if not facts or not attached_topic_ids or project_root is None:
        return facts
    bodies = _normalized_attached_topic_bodies(project_root, attached_topic_ids)
    if not bodies:
        return facts
    kept: list[ProjectFact] = []
    for fact in facts:
        key = normalize_fact_text(fact.text)
        if key and any(key in body for body in bodies):
            continue
        kept.append(fact)
    return kept


def _normalized_attached_topic_bodies(
    project_root: Path,
    attached_topic_ids: list[str],
) -> list[str]:
    from cyclopsctl.topics import load_topic

    topics_dir = project_root / "ai-context" / "topics"
    bodies: list[str] = []
    seen: set[str] = set()
    for topic_id in attached_topic_ids:
        if topic_id in seen:
            continue
        seen.add(topic_id)
        path = topics_dir / f"{topic_id}.md"
        if not path.is_file():
            continue
        normalized = normalize_fact_text(load_topic(path).body)
        if normalized:
            bodies.append(normalized)
    return bodies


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
