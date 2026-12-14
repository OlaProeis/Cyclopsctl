"""Helpers for assembling multi-part assistant replies from agent runs."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any


# SDK text chunks sometimes repeat the token that straddles the split
# (`72","` at the end of one segment and the start of the next). A shorter
# punctuation-only overlap is left alone so a real `","` boundary stays doubled
# only when both sides actually wrote it.
_MIN_BOUNDARY_OVERLAP = 4


def joined_assistant_text(run_result: Any) -> str:
    """Return every assistant text segment for a run, joined in order.

    When the run exposes conversation or stream text, those segments are used.
    Otherwise falls back to ``run_result.result`` (typical for test doubles that
    only supply a final ``RunResult``, and the only text left when
    ``conversation_json`` fails). Overlapping chunk boundaries are joined once.

    Callers must read this before ``agent.close()``. ``conversation_json`` is
    ``GetRunConversation``; after ``CloseAgent`` that call fails and the
    exception is discarded here, leaving ``Run.result``, which is only the
    last assistant segment.
    """
    parts = _collect_assistant_text_parts(run_result)
    if parts:
        return _join_text_parts(parts)
    result = getattr(run_result, "result", None)
    if isinstance(result, str):
        return result
    return ""


def _join_text_parts(parts: list[str]) -> str:
    joined = ""
    for part in parts:
        if not part:
            continue
        if not joined:
            joined = part
            continue
        overlap = _boundary_overlap(joined, part)
        joined += part[overlap:]
    return joined


def _boundary_overlap(left: str, right: str) -> int:
    """Return how many leading characters of ``right`` repeat a suffix of ``left``."""
    if not left or not right:
        return 0
    limit = min(len(left), len(right) - 1)
    if limit < _MIN_BOUNDARY_OVERLAP:
        return 0
    tail = left[-1]
    for size in range(limit, _MIN_BOUNDARY_OVERLAP - 1, -1):
        if right[size - 1] != tail:
            continue
        piece = right[:size]
        if left.endswith(piece) and any(char.isalnum() for char in piece):
            return size
    return 0


def _collect_assistant_text_parts(run_result: Any) -> list[str]:
    conversation_json = getattr(run_result, "conversation_json", None)
    if callable(conversation_json):
        try:
            raw = conversation_json()
        except Exception:
            raw = ""
        if raw:
            parts = _assistant_text_from_conversation_json(str(raw))
            if parts:
                return parts

    iter_text = getattr(run_result, "iter_text", None)
    if callable(iter_text):
        try:
            streamed = list(_call_iter_text(iter_text))
        except Exception:
            streamed = []
        if streamed:
            return streamed

    return []


def _call_iter_text(iter_text: Callable[[], Iterator[str]]) -> Iterator[str]:
    yield from iter_text()


def _assistant_text_from_conversation_json(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    parts: list[str] = []
    _walk_conversation(parsed, parts)
    return parts


def _walk_conversation(node: Any, parts: list[str]) -> None:
    if isinstance(node, Mapping):
        role = str(node.get("role", "")).lower()
        if role == "assistant":
            message = node.get("message")
            if isinstance(message, Mapping):
                _append_assistant_content(message.get("content"), parts)
        for value in node.values():
            _walk_conversation(value, parts)
    elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        for item in node:
            _walk_conversation(item, parts)


def _append_assistant_content(content: Any, parts: list[str]) -> None:
    if not isinstance(content, Sequence) or isinstance(content, (str, bytes)):
        return
    for block in content:
        text: str | None = None
        if isinstance(block, Mapping):
            block_type = str(block.get("type", "")).lower()
            if block_type in {"", "text"} or "text" in block:
                value = block.get("text")
                if isinstance(value, str) and value:
                    text = value
        elif isinstance(block, str) and block:
            text = block
        if text:
            parts.append(text)