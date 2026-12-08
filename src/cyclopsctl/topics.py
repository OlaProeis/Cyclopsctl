"""Parse and load ai-context topic files (frontmatter + body)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

TOPIC_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_KNOWN_FRONTMATTER_KEYS = frozenset({"id", "description", "paths", "tags"})

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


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