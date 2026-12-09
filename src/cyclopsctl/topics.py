"""Parse and load ai-context topic files (frontmatter + body)."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.prompt import is_policy_form
from cyclopsctl.tasks.paths import paths_overlap

TOPIC_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

TOPIC_INDEX_START = "<!-- cyclopsctl:topic-index -->"
TOPIC_INDEX_END = "<!-- /cyclopsctl:topic-index -->"
_TOPIC_INDEX_BLOCK_RE = re.compile(
    rf"{re.escape(TOPIC_INDEX_START)}.*?{re.escape(TOPIC_INDEX_END)}",
    re.DOTALL,
)
_TOPIC_INDEX_READ_RE = re.compile(
    rf"{re.escape(TOPIC_INDEX_START)}\n?(.*?){re.escape(TOPIC_INDEX_END)}",
    re.DOTALL,
)
_CONVENTIONS_HEADING_RE = re.compile(r"^## Conventions\s*$", re.MULTILINE)

_KNOWN_FRONTMATTER_KEYS = frozenset({"id", "description", "paths", "tags"})

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")

TOPIC_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "from",
        "into",
        "when",
        "only",
        "not",
        "are",
        "was",
        "were",
        "you",
        "your",
        "have",
        "has",
        "had",
        "will",
        "can",
        "all",
        "any",
        "its",
        "per",
        "via",
        "than",
        "then",
        "also",
        "such",
        "each",
        "other",
        "but",
        "about",
    }
)

_NON_WORD_RE = re.compile(r"[^\w\s-]+", re.UNICODE)


@dataclass(frozen=True)
class TopicFile:
    id: str
    description: str
    paths: list[str]
    tags: list[str]
    body: str
    char_count: int
    error: str | None


def parse_topic_frontmatter(text: str, filename_stem: str) -> TopicFile:
    """Parse a topic markdown file and validate frontmatter."""
    char_count = len(text)
    stub_id = filename_stem if TOPIC_ID_PATTERN.match(filename_stem) else ""

    frontmatter, body, split_error = _split_frontmatter(text)
    if split_error is not None:
        return TopicFile(
            id=stub_id,
            description="",
            paths=[],
            tags=[],
            body=body,
            char_count=char_count,
            error=split_error,
        )

    assert frontmatter is not None
    raw: dict[str, str] = {}
    for line in frontmatter.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if ":" not in stripped:
            return _error_stub(
                stub_id,
                body,
                char_count,
                f"invalid frontmatter line: {stripped!r}",
            )
        key, _, value = stripped.partition(":")
        raw[key.strip()] = value.strip()

    for key in raw:
        if key not in _KNOWN_FRONTMATTER_KEYS:
            return _error_stub(
                stub_id,
                body,
                char_count,
                f"unknown frontmatter key: {key!r}",
            )

    if "id" not in raw:
        return _error_stub(stub_id, body, char_count, "missing required frontmatter key: id")
    if "description" not in raw:
        return _error_stub(
            stub_id,
            body,
            char_count,
            "missing required frontmatter key: description",
        )
    if "paths" not in raw:
        return _error_stub(
            stub_id,
            body,
            char_count,
            "missing required frontmatter key: paths",
        )

    topic_id = raw["id"]
    if not TOPIC_ID_PATTERN.match(topic_id):
        return _error_stub(
            stub_id,
            body,
            char_count,
            f"id does not match topic id pattern: {topic_id!r}",
        )
    if topic_id != filename_stem:
        return _error_stub(
            stub_id,
            body,
            char_count,
            f"id {topic_id!r} does not match filename stem {filename_stem!r}",
        )

    description = raw["description"]
    if len(description) > 160:
        return _error_stub(
            stub_id,
            body,
            char_count,
            "description exceeds 160 characters",
        )

    paths, paths_error = _parse_paths(raw["paths"])
    if paths_error is not None:
        return _error_stub(stub_id, body, char_count, paths_error)

    tags: list[str] = []
    if "tags" in raw:
        tags, tags_error = _parse_tags(raw["tags"])
        if tags_error is not None:
            return _error_stub(stub_id, body, char_count, tags_error)

    return TopicFile(
        id=topic_id,
        description=description,
        paths=paths,
        tags=tags,
        body=body,
        char_count=char_count,
        error=None,
    )


def load_topic(path: Path) -> TopicFile:
    """Load one topic file from disk."""
    text = path.read_text(encoding="utf-8")
    return parse_topic_frontmatter(text, path.stem)


def load_all_topics(topics_dir: Path) -> list[TopicFile]:
    """Load every ``*.md`` topic under ``topics_dir`` (including invalid files)."""
    if not topics_dir.is_dir():
        return []
    results: list[TopicFile] = []
    for path in sorted(topics_dir.glob("*.md")):
        results.append(load_topic(path))
    return results


def read_topic_index(text: str) -> str | None:
    """Return inner lines between topic-index markers, or ``None`` when absent."""
    match = _TOPIC_INDEX_READ_RE.search(text)
    if match is None:
        return None
    inner = match.group(1)
    if inner.endswith("\n"):
        inner = inner[:-1]
    return inner


def _format_topic_index_line(topic: TopicFile) -> str:
    paths_part = ", ".join(f"`{path}`" for path in topic.paths)
    return f"- `{topic.id}` — {topic.description}. Paths: {paths_part}"


def generate_topic_index_block(topics: list[TopicFile]) -> str:
    """Build the full topic-index HTML comment block from topic frontmatter."""
    valid = sorted(
        (topic for topic in topics if topic.error is None),
        key=lambda topic: topic.id,
    )
    inner_lines = [_format_topic_index_line(topic) for topic in valid]
    if inner_lines:
        inner = "\n".join(inner_lines)
        return f"{TOPIC_INDEX_START}\n{inner}\n{TOPIC_INDEX_END}"
    return f"{TOPIC_INDEX_START}\n{TOPIC_INDEX_END}"


def write_topic_index(text: str, valid_topics: list[TopicFile]) -> str:
    """Replace or insert the topic-index block in ``ai-context`` markdown text."""
    block = generate_topic_index_block(valid_topics)
    if _TOPIC_INDEX_BLOCK_RE.search(text):
        return _TOPIC_INDEX_BLOCK_RE.sub(block, text, count=1)
    if not is_policy_form(text):
        return text
    return _insert_topic_index_after_conventions(text, block)


def rewrite_topic_index_file(ai_context_path: Path, topics_dir: Path) -> bool:
    """Regenerate the topic-index block on disk when content would change."""
    if not ai_context_path.is_file():
        return False
    original = ai_context_path.read_text(encoding="utf-8")
    topics = load_all_topics(topics_dir)
    updated = write_topic_index(original, topics)
    if updated == original:
        return False
    ai_context_path.write_text(updated, encoding="utf-8")
    return True


def _insert_topic_index_after_conventions(text: str, block: str) -> str:
    match = _CONVENTIONS_HEADING_RE.search(text)
    if match is None:
        stripped = text.rstrip("\n")
        suffix = "\n" if stripped else ""
        return f"{stripped}{suffix}\n\n{block}\n"
    section_start = match.end()
    rest = text[section_start:]
    next_heading = re.search(r"^## .+$", rest, re.MULTILINE)
    if next_heading is None:
        stripped = text.rstrip("\n")
        return f"{stripped}\n\n{block}\n"
    insert_at = section_start + next_heading.start()
    before = text[:insert_at].rstrip("\n")
    after = text[insert_at:]
    return f"{before}\n\n{block}\n\n{after}"


def resolve_topics(
    task_paths: list[str],
    task_title: str,
    task_description: str,
    task_details: str,
    topics_dir: Path,
    topics_per_task: int,
    topic_max_chars: int,
    topics_max_chars: int,
    *,
    task_id: str | None = None,
) -> tuple[list[str], list[str]]:
    """Return topic ids to attach and ids that matched but did not fit."""
    all_topics = load_all_topics(topics_dir)
    dropped: list[str] = []
    ranked: list[tuple[int, str, TopicFile]] = []

    text_tokens = set(
        _text_tokens(" ".join((task_title, task_description, task_details)))
    )

    for topic in all_topics:
        if topic.error is not None:
            if topic.id:
                dropped.append(topic.id)
            continue
        if task_paths:
            overlap_count = sum(
                1 for path in task_paths if paths_overlap(path, topic.paths)
            )
            if overlap_count == 0:
                continue
            ranked.append((overlap_count, topic.id, topic))
        else:
            if not _fallback_topic_matches(topic, text_tokens):
                continue
            score = _fallback_token_score(topic, text_tokens)
            ranked.append((score, topic.id, topic))

    ranked.sort(key=lambda item: (-item[0], item[1]))

    selected: list[str] = []
    selected_char_counts: list[int] = []
    chars_used = 0

    for _score, topic_id, topic in ranked:
        if topic.char_count > topic_max_chars:
            dropped.append(topic_id)
            continue
        if len(selected) >= topics_per_task:
            dropped.append(topic_id)
            continue
        if chars_used + topic.char_count > topics_max_chars:
            dropped.append(topic_id)
            continue
        selected.append(topic_id)
        selected_char_counts.append(topic.char_count)
        chars_used += topic.char_count

    matched_or_dropped = bool(ranked) or bool(dropped)
    if matched_or_dropped:
        task_label = task_id if task_id is not None else "?"
        chars_part = "+".join(str(n) for n in selected_char_counts) or "0"
        dropped_part = ",".join(dropped)
        logging.info(
            "Attached topics task=%s ids=%s chars=%s dropped=%s",
            task_label,
            ",".join(selected),
            chars_part,
            dropped_part,
        )

    return selected, dropped


def _is_stopword(token: str) -> bool:
    return token in TOPIC_STOPWORDS or token.isdigit()


def _text_tokens(text: str) -> list[str]:
    lowered = text.lower()
    cleaned = _NON_WORD_RE.sub(" ", lowered)
    return [part for part in cleaned.split() if part]


def _description_overlap_count(topic: TopicFile, text_tokens: set[str]) -> int:
    desc_tokens = [
        token for token in _text_tokens(topic.description) if not _is_stopword(token)
    ]
    return sum(1 for token in desc_tokens if token in text_tokens)


def _fallback_topic_matches(topic: TopicFile, text_tokens: set[str]) -> bool:
    for tag in topic.tags:
        if tag in text_tokens:
            return True
    return _description_overlap_count(topic, text_tokens) >= 2


def _fallback_token_score(topic: TopicFile, text_tokens: set[str]) -> int:
    score = _description_overlap_count(topic, text_tokens)
    for tag in topic.tags:
        if tag in text_tokens and not _is_stopword(tag):
            score += 1
    return score


def _error_stub(
    stub_id: str,
    body: str,
    char_count: int,
    message: str,
) -> TopicFile:
    return TopicFile(
        id=stub_id,
        description="",
        paths=[],
        tags=[],
        body=body,
        char_count=char_count,
        error=message,
    )


def _split_frontmatter(text: str) -> tuple[str | None, str, str | None]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    delimiter_indexes = [i for i, line in enumerate(lines) if line.strip() == "---"]
    if len(delimiter_indexes) < 2:
        return None, normalized, "frontmatter must be delimited by two --- lines"
    start, end = delimiter_indexes[0], delimiter_indexes[1]
    if start != 0:
        return None, normalized, "frontmatter must start at the beginning of the file"
    frontmatter = "\n".join(lines[start + 1 : end])
    body = "\n".join(lines[end + 1 :])
    return frontmatter, body, None


def _parse_paths(raw: str) -> tuple[list[str], str | None]:
    parts = [part.strip() for part in raw.split(",")]
    paths = [part for part in parts if part]
    if not paths:
        return [], "paths must list at least one relative path"
    for path in paths:
        err = _validate_topic_path(path)
        if err is not None:
            return [], err
    return paths, None


def _parse_tags(raw: str) -> tuple[list[str], str | None]:
    if not raw.strip():
        return [], None
    parts = [part.strip() for part in raw.split(",")]
    tags = [part for part in parts if part]
    for tag in tags:
        if not TOPIC_ID_PATTERN.match(tag):
            return [], f"tag does not match topic id pattern: {tag!r}"
    return tags, None


def _validate_topic_path(path: str) -> str | None:
    if "\\" in path:
        return f"path must use forward slashes: {path!r}"
    if path.startswith("/"):
        return f"path must be relative: {path!r}"
    if _DRIVE_LETTER_RE.match(path):
        return f"path must be relative: {path!r}"
    candidate = Path(path)
    if candidate.is_absolute():
        return f"path must be relative: {path!r}"
    posix = path.replace("\\", "/")
    if any(part == ".." for part in posix.split("/")):
        return f"path must not contain '..': {path!r}"
    return None