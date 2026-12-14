"""Best-effort reads from the cursor-sdk bridge's local agent store.

The Python SDK's ``RunResult`` has no error field: an errored run comes back
as ``status == "error"`` with an empty ``result``. The bridge, however,
records *why* in its SQLite store (``<stateRoot>/index.db``, table ``runs``,
column ``error_code`` - e.g. ``"Authentication error If you are logged in,
try logging out and back in."`` or ``"[resource_exhausted] Error"``).

Reading that column turns "(SDK returned no detail)" into an actionable line
and lets the retry logic tell an infrastructure rejection from agent work.
Everything here is best effort: the store is an implementation detail of the
vendored bridge, so a missing file, schema change or locked database simply
yields ``None``.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

_INDEX_DB_NAME = "index.db"
# How many candidate stores the home-directory fallback may open.
_MAX_FALLBACK_STORES = 8

_state_root: Path | None = None


def configure_bridge_state_root(path: str | os.PathLike[str] | None) -> None:
    """Remember the bridge's ``stateRoot`` (from its discovery line) for lookups."""
    global _state_root
    _state_root = Path(path) if path else None


def bridge_state_root() -> Path | None:
    return _state_root


def _candidate_index_paths(
    state_root: Path | None, *, home: Path | None
) -> list[Path]:
    candidates: list[Path] = []
    if state_root is not None:
        candidates.append(state_root / _INDEX_DB_NAME)
        # The bridge may nest the store one level below the configured root.
        try:
            candidates.extend(
                sorted(
                    state_root.glob(f"*/{_INDEX_DB_NAME}"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
            )
        except OSError:
            pass
    base = home if home is not None else Path.home()
    projects = base / ".cursor" / "projects"
    try:
        fallback = sorted(
            projects.glob(f"*/sdk-agent-store/*/{_INDEX_DB_NAME}"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        fallback = []
    candidates.extend(fallback[:_MAX_FALLBACK_STORES])
    seen: set[Path] = set()
    unique: list[Path] = []
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        if path.is_file():
            unique.append(path)
    return unique


def _query_error_code(index_db: Path, run_id: str) -> str | None:
    uri = f"file:{index_db.as_posix()}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
    except sqlite3.Error:
        return None
    try:
        row = con.execute(
            "SELECT error_code, status FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        con.close()
    if row is None:
        return None
    code = (row[0] or "").strip() if isinstance(row[0], str) else ""
    return code or None


def lookup_run_error_code(
    run_id: str | None,
    *,
    state_root: str | os.PathLike[str] | None = None,
    home: Path | None = None,
) -> str | None:
    """Return the bridge's recorded ``error_code`` for ``run_id``, if any.

    Looks in the configured/passed ``stateRoot`` first, then in the most
    recently modified ``~/.cursor/projects/*/sdk-agent-store/*/index.db``.
    Never raises.
    """
    if not run_id:
        return None
    root = Path(state_root) if state_root else _state_root
    try:
        for index_db in _candidate_index_paths(root, home=home):
            code = _query_error_code(index_db, run_id)
            if code:
                return code
    except Exception:  # pragma: no cover - defensive: never break a failure path
        logger.debug("Bridge store lookup failed for run %s", run_id, exc_info=True)
    return None


# Codes the backend returns *before* the model does any work: the request was
# refused outright. Transport drops mid-run ("Connection stalled", "Stream
# closed ...") are deliberately not listed - after those the agent may be
# mid-work and the same-agent continue is the right recovery.
_BACKEND_REJECTION_HINTS: tuple[str, ...] = (
    "authentication error",
    "unauthenticated",
    "not logged in",
    "resource_exhausted",
    "rate limit",
    "too many requests",
    "permission_denied",
)


def is_backend_rejection_code(code: str | None) -> bool:
    """Whether a bridge ``error_code`` is an up-front backend refusal.

    Such runs never reached the model; resending the same prompt after a pause
    is the recovery. Unknown codes yield ``False``.
    """
    if not code:
        return False
    lowered = code.lower()
    return any(hint in lowered for hint in _BACKEND_REJECTION_HINTS)


_PROVIDER_CONTENT_REFUSAL_HINTS: tuple[str, ...] = (
    "refused to serve this request",
    "based on the content",
    "content policy",
    "content filter",
    "safety policy",
    "safety filter",
    "blocked by safety",
)


def is_provider_content_refusal_code(code: str | None) -> bool:
    """Whether text names an upstream provider content or safety refusal.

    Such failures need a different model/provider, not the same-agent continue
    path. Unknown or empty input yields ``False``.
    """
    if not code:
        return False
    lowered = code.lower()
    return any(hint in lowered for hint in _PROVIDER_CONTENT_REFUSAL_HINTS)


__all__ = [
    "bridge_state_root",
    "configure_bridge_state_root",
    "is_backend_rejection_code",
    "is_provider_content_refusal_code",
    "lookup_run_error_code",
]
