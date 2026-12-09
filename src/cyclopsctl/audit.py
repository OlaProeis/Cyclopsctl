"""Read-only project audit helpers (source file walking for factory phases)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".cyclopsctl",
        ".cursor",
        "node_modules",
        "dist",
        "build",
        "target",
        "vendor",
        ".venv",
        "venv",
        "__pycache__",
        ".next",
        "coverage",
    }
)

_SKIP_FILE_NAMES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "Cargo.lock",
        "poetry.lock",
        "go.sum",
    }
)


def _should_skip_file_name(name: str) -> bool:
    if name in _SKIP_FILE_NAMES:
        return True
    if name == ".env" or name.startswith(".env."):
        return True
    if name.endswith(".min.js"):
        return True
    if name.endswith(".pem") or name.endswith(".key"):
        return True
    return False


def _is_utf8_text(file_path: str) -> bool:
    try:
        with open(file_path, "rb") as fh:
            fh.read().decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def walk_source_files(root: Path, *, max_file_bytes: int) -> Iterator[str]:
    """Yield POSIX-relative paths of walkable UTF-8 source files under root."""
    root = root.resolve()
    for dir_path, dirnames, filenames in os.walk(root, followlinks=False):
        if os.path.islink(dir_path):
            dirnames.clear()
            continue

        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES]

        for child_name in list(dirnames):
            child_path = os.path.join(dir_path, child_name)
            if os.path.islink(child_path):
                dirnames.remove(child_name)

        for name in filenames:
            if _should_skip_file_name(name):
                continue
            file_path = os.path.join(dir_path, name)
            if os.path.islink(file_path):
                continue
            try:
                if os.path.getsize(file_path) > max_file_bytes:
                    continue
            except OSError:
                continue
            if not _is_utf8_text(file_path):
                continue
            yield Path(file_path).relative_to(root).as_posix()