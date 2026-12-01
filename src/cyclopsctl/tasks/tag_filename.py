"""Safe single-segment filenames derived from task tags."""

from __future__ import annotations


def sanitize_tag_filename(tag: str) -> str:
    """Strip path separators and ``..`` so ``tag`` is one file name.

    The stored tag string is unchanged; only the on-disk name is sanitized.
    An empty result becomes ``_``.
    """
    cleaned = tag
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "")
    cleaned = cleaned.replace("/", "").replace("\\", "")
    cleaned = cleaned.strip()
    return cleaned or "_"
