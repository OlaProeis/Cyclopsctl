"""Cross-invocation run history and resume-aware startup (task 13)."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cyclopsctl.prompt import HandoverSnapshot, snapshot_handover
from cyclopsctl.state import write_atomic

DEFAULT_HISTORY_FILE = Path(".cyclopsctl/run-history.json")
HISTORY_VERSION = 1


class HistoryMismatchError(RuntimeError):
    """Current handover Task ID disagrees with persisted run history."""


@dataclass(frozen=True)
class RunHistory:
    """Persisted cyclopsctl history across CLI invocations."""

    completed_cycle_task_ids: list[int]
    last_handover_task_id: int | None
    last_handover_content_hash: str | None
    last_run_at: str
    bootstrap_complete: bool
    project_root: str
    version: int = HISTORY_VERSION
    # Phase tag these ids belong to. Missing on older files; those stay global.
    tag: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunHistory:
        raw_ids = data.get("completed_cycle_task_ids", [])
        if not isinstance(raw_ids, list):
            raise ValueError("completed_cycle_task_ids must be a list")
        completed_cycle_task_ids = [int(item) for item in raw_ids]
        return cls(
            completed_cycle_task_ids=completed_cycle_task_ids,
            last_handover_task_id=_optional_int(data.get("last_handover_task_id")),
            last_handover_content_hash=_optional_str(data.get("last_handover_content_hash")),
            last_run_at=str(data.get("last_run_at", "")),
            bootstrap_complete=bool(data.get("bootstrap_complete", False)),
            project_root=str(data.get("project_root", "")),
            version=int(data.get("version", HISTORY_VERSION)),
            tag=_optional_str(data.get("tag")),
        )


@dataclass(frozen=True)
class HistoryReadResult:
    """Outcome of reading a run history file."""

    kind: str
    path: Path
    history: RunHistory | None = None
    message: str | None = None


@dataclass(frozen=True)
class HistoryValidationResult:
    """Outcome of comparing current handover to persisted history."""

    checked: bool
    aligned: bool | None
    handover_task_id: int | None
    expected_handover_task_id: int | None
    handover_path: Path
    history_path: Path
    skipped_reason: str | None = None


@dataclass(frozen=True)
class StartupResolution:
    """Whether cycle 1 should use first-prompt or current handover."""

    use_first_prompt_for_cycle_one: bool
    resumed: bool
    history: RunHistory | None
    history_path: Path | None
    validation: HistoryValidationResult | None = None


def default_history_path(project_root: Path) -> Path:
    """Default history file location under ``project_root``."""
    return (project_root / DEFAULT_HISTORY_FILE).resolve()


def resolve_history_path(value: Path | None, project_root: Path) -> Path | None:
    """Resolve configured history path; ``None`` disables persistence."""
    if value is None:
        return default_history_path(project_root)
    candidate = value.expanduser()
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    return candidate


def serialize_history(history: RunHistory) -> str:
    return json.dumps(history.to_dict(), indent=2, sort_keys=True)


def write_history(path: Path, history: RunHistory) -> None:
    write_atomic(path, serialize_history(history))


def clear_history(path: Path) -> None:
    """Remove the history file if present."""
    if path.is_file():
        path.unlink()


def read_history(path: Path) -> HistoryReadResult:
    """Read run history from disk, reporting missing or corrupt files."""
    if not path.is_file():
        return HistoryReadResult(
            kind="missing",
            path=path,
            message="No cyclopsctl run history file found.",
        )
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return HistoryReadResult(
            kind="corrupt",
            path=path,
            message=f"History file contains invalid JSON: {exc}",
        )
    except OSError as exc:
        return HistoryReadResult(
            kind="corrupt",
            path=path,
            message=f"Could not read history file: {exc}",
        )
    if not isinstance(data, dict):
        return HistoryReadResult(
            kind="corrupt",
            path=path,
            message="History file must contain a JSON object.",
        )
    try:
        history = RunHistory.from_dict(data)
    except (KeyError, TypeError, ValueError) as exc:
        return HistoryReadResult(
            kind="corrupt",
            path=path,
            message=f"History file has invalid schema: {exc}",
        )
    return HistoryReadResult(kind="ok", path=path, history=history)


def format_history_mismatch_message(result: HistoryValidationResult) -> str:
    """Build a warning message for history vs handover mismatch."""
    return (
        f"Handover was updated since the last run (handover Task ID "
        f"{result.handover_task_id}, history recorded "
        f"{result.expected_handover_task_id}). Proceeding with the handover "
        f"(handover: {result.handover_path}; history: {result.history_path})"
    )


def validate_handover_against_history(
    handover_path: Path,
    history: RunHistory,
    *,
    history_path: Path,
    strict: bool = False,
) -> HistoryValidationResult:
    """
    Compare current handover Task ID to the last recorded handover task id.

    When the handover file is missing or lacks a Task ID marker, the check is
    skipped (startup should not treat the run as resumed in this case).

    Mismatches are always non-fatal: the handover file is the operator's source
    of truth (including manual or agent updates between runs). ``strict`` is
    accepted for API compatibility but does not raise here — use per-cycle
    handover alignment (``verify_handover_alignment``) for fail-fast behavior.
    """
    del strict  # history mismatch never fails the run; handover wins
    # ``allow_missing=True``: a history file with no handover on disk is a
    # legitimate state (e.g. ``run --fresh`` / ``launch`` after cleanup) and
    # must not raise ``PromptError`` here.
    snap = snapshot_handover(handover_path, allow_missing=True)

    if snap.missing:
        return HistoryValidationResult(
            checked=False,
            aligned=None,
            handover_task_id=None,
            expected_handover_task_id=history.last_handover_task_id,
            handover_path=handover_path,
            history_path=history_path,
            skipped_reason="handover file missing",
        )

    handover_task_id = snap.task_id
    if handover_task_id is None:
        return HistoryValidationResult(
            checked=False,
            aligned=None,
            handover_task_id=None,
            expected_handover_task_id=history.last_handover_task_id,
            handover_path=handover_path,
            history_path=history_path,
            skipped_reason="handover missing Task ID marker",
        )

    expected = history.last_handover_task_id
    if expected is None:
        return HistoryValidationResult(
            checked=False,
            aligned=None,
            handover_task_id=handover_task_id,
            expected_handover_task_id=None,
            handover_path=handover_path,
            history_path=history_path,
            skipped_reason="history has no recorded handover task id",
        )

    if handover_task_id == expected:
        return HistoryValidationResult(
            checked=True,
            aligned=True,
            handover_task_id=handover_task_id,
            expected_handover_task_id=expected,
            handover_path=handover_path,
            history_path=history_path,
        )

    return HistoryValidationResult(
        checked=True,
        aligned=False,
        handover_task_id=handover_task_id,
        expected_handover_task_id=expected,
        handover_path=handover_path,
        history_path=history_path,
    )


def handover_ready_for_implementation(handover_path: Path) -> bool:
    """Return True when ``current-handover-prompt.md`` can drive cycle 1."""
    snap = snapshot_handover(handover_path, allow_missing=True)
    return not snap.missing and snap.task_id is not None and snap.task_id > 0


def _project_has_saved_tasks(project_root: Path) -> bool:
    """True when ``tasks.json`` already holds at least one task."""
    path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    for value in data.values():
        if not isinstance(value, dict):
            continue
        tasks = value.get("tasks")
        if isinstance(tasks, list) and tasks:
            return True
    return False


def handover_is_idle_queue(project_root: Path, handover_path: Path) -> bool:
    """True when Task ID 0 is a finished queue, not the greenfield template.

    The template and a completed queue both use ``# Task ID: 0``. A task
    store that already has tasks means this handover is an idle queue.
    """
    snap = snapshot_handover(handover_path, allow_missing=True)
    if snap.missing or snap.task_id != 0:
        return False
    return _project_has_saved_tasks(project_root)


def resolve_startup(
    *,
    project_root: Path,
    handover_path: Path,
    history_path: Path | None,
    fresh: bool = False,
    strict: bool = False,
) -> StartupResolution:
    """
    Decide whether cycle 1 uses ``first-prompt`` or ``current-handover``.

    ``first-prompt`` (e.g. ``prompts/setup-ai-workflow.md``) is for explicit
    greenfield bootstrap only. When a usable ``current-handover-prompt.md``
    exists, cycle 1 always uses it unless ``--fresh`` forces bootstrap.

    Run history affects resume warnings only; it no longer selects the prompt.
    """
    history: RunHistory | None = None
    validation: HistoryValidationResult | None = None

    if history_path is not None:
        read_result = read_history(history_path)
        if read_result.kind == "ok" and read_result.history is not None:
            history = read_result.history

    if fresh:
        # ``--fresh`` forces bootstrap: the handover (possibly missing) is not
        # compared against history, so no validation warning is emitted.
        return StartupResolution(
            use_first_prompt_for_cycle_one=True,
            resumed=False,
            history=history,
            history_path=history_path,
            validation=validation,
        )

    if history is not None and history_path is not None:
        validation = validate_handover_against_history(
            handover_path,
            history,
            history_path=history_path,
            strict=strict,
        )

    if handover_ready_for_implementation(handover_path) or handover_is_idle_queue(
        project_root, handover_path
    ):
        resumed = (
            history is not None
            and history.bootstrap_complete
            and validation is not None
            and validation.checked
            and validation.aligned is True
        )
        return StartupResolution(
            use_first_prompt_for_cycle_one=False,
            resumed=resumed,
            history=history,
            history_path=history_path,
            validation=validation,
        )

    return StartupResolution(
        use_first_prompt_for_cycle_one=True,
        resumed=False,
        history=history,
        history_path=history_path,
        validation=validation,
    )


def history_applies_to_tag(history: RunHistory, tag: str | None) -> bool:
    """Return whether this history record may skip tasks on ``tag``.

    Records written before tags existed have no ``tag`` and stay global.
    A tagged record belongs to one phase: task ids restart at 1 on the next PRD.
    """
    if not history.tag or not tag:
        return True
    return history.tag == tag


def load_completed_task_ids(
    history_path: Path | None,
    *,
    tag: str | None = None,
) -> frozenset[int]:
    """Return verified completed parent task ids from run history, if any."""
    if history_path is None:
        return frozenset()
    read_result = read_history(history_path)
    if read_result.kind != "ok" or read_result.history is None:
        return frozenset()
    if not history_applies_to_tag(read_result.history, tag):
        return frozenset()
    return frozenset(read_result.history.completed_cycle_task_ids)


@dataclass(frozen=True)
class HistoryReconciliation:
    """Outcome of checking ``completed_cycle_task_ids`` against the task queue."""

    kept_ids: tuple[int, ...]
    dropped_ids: tuple[int, ...]
    rewritten: bool
    # ``None`` when the queue could not be read (no task store); the history
    # is left untouched in that case.
    tag: str | None = None

    @property
    def changed(self) -> bool:
        return bool(self.dropped_ids) or self.rewritten


TaskIsDoneFn = Callable[[int], bool | None]


def reconcile_history_with_queue(
    history_path: Path | None,
    *,
    tag: str | None,
    task_is_done: TaskIsDoneFn,
) -> HistoryReconciliation | None:
    """Make the persisted skip list agree with the task queue for ``tag``.

    The queue is authoritative. Every id in ``completed_cycle_task_ids`` is
    checked with ``task_is_done(id)``:

    - ``True``  → the id stays.
    - ``False`` → the task is pending / in-progress / unknown on this tag; the
      id is dropped so ``--resume`` cannot skip it.
    - ``None``  → the queue could not be answered (no task store, corrupt
      file). Reconciliation is skipped and nothing is written.

    Records tagged for another phase are cleared for this tag (ids restart at
    1 on every PRD); untagged legacy records are intersected the same way and
    then stamped with ``tag`` so the poison from an earlier phase cannot be
    merged into later writes. Returns ``None`` when there is no history file
    or the queue was unavailable.
    """
    if history_path is None:
        return None
    read_result = read_history(history_path)
    if read_result.kind != "ok" or read_result.history is None:
        return None
    history = read_result.history

    if not history_applies_to_tag(history, tag):
        # Foreign-phase record: nothing in it may skip work on this tag.
        kept: list[int] = []
        dropped = list(history.completed_cycle_task_ids)
        rewritten = bool(dropped) or history.tag != tag
        if rewritten:
            write_history(
                history_path,
                _replace_ids(history, kept, tag=tag),
            )
        return HistoryReconciliation(
            kept_ids=(),
            dropped_ids=tuple(sorted(dropped)),
            rewritten=rewritten,
            tag=tag,
        )

    kept = []
    dropped = []
    for task_id in history.completed_cycle_task_ids:
        verdict = task_is_done(task_id)
        if verdict is None:
            return None
        (kept if verdict else dropped).append(task_id)

    stamp_tag = tag if tag else history.tag
    rewritten = bool(dropped) or (stamp_tag is not None and history.tag != stamp_tag)
    if rewritten:
        write_history(history_path, _replace_ids(history, kept, tag=stamp_tag))
    return HistoryReconciliation(
        kept_ids=tuple(sorted(kept)),
        dropped_ids=tuple(sorted(dropped)),
        rewritten=rewritten,
        tag=stamp_tag,
    )


def drop_completed_task_id(history_path: Path | None, task_id: int) -> bool:
    """Remove one stale id from the persisted skip list. Returns whether it was there."""
    if history_path is None:
        return False
    read_result = read_history(history_path)
    if read_result.kind != "ok" or read_result.history is None:
        return False
    history = read_result.history
    if task_id not in history.completed_cycle_task_ids:
        return False
    remaining = [item for item in history.completed_cycle_task_ids if item != task_id]
    write_history(history_path, _replace_ids(history, remaining, tag=history.tag))
    return True


def _replace_ids(history: RunHistory, ids: list[int], *, tag: str | None) -> RunHistory:
    return RunHistory(
        completed_cycle_task_ids=sorted(set(ids)),
        last_handover_task_id=history.last_handover_task_id,
        last_handover_content_hash=history.last_handover_content_hash,
        last_run_at=history.last_run_at,
        bootstrap_complete=history.bootstrap_complete,
        project_root=history.project_root,
        version=history.version,
        tag=tag,
    )


def merge_completed_task_ids(
    prior_ids: list[int] | frozenset[int],
    new_ids: list[int],
) -> list[int]:
    """Union prior and newly verified task ids for resume persistence."""
    return sorted(set(prior_ids) | set(new_ids))


def build_history_from_run(
    *,
    project_root: Path,
    completed_task_ids: list[int],
    final_handover: HandoverSnapshot,
    tag: str | None = None,
) -> RunHistory:
    """Create a history record after a successful cyclopsctl run."""
    return RunHistory(
        completed_cycle_task_ids=list(completed_task_ids),
        last_handover_task_id=final_handover.task_id,
        last_handover_content_hash=final_handover.content_hash,
        last_run_at=_utc_now_iso(),
        bootstrap_complete=True,
        project_root=str(project_root.resolve()),
        tag=tag,
    )


def format_history_summary(result: HistoryReadResult) -> str:
    """Human-readable summary for ``cyclopsctl status``."""
    if result.kind == "missing":
        return result.message or "No cyclopsctl run history file found."
    if result.kind == "corrupt":
        lines = [
            result.message or "History file is corrupt.",
            f"Path: {result.path}",
        ]
        return "\n".join(lines)

    assert result.history is not None
    history = result.history
    lines = [
        "Cyclopsctl run history",
        f"Path: {result.path}",
        f"Bootstrap complete: {history.bootstrap_complete}",
        f"Project: {history.project_root or '—'}",
    ]
    if history.tag:
        lines.append(f"Tag: {history.tag}")
    if history.completed_cycle_task_ids:
        ids = ", ".join(str(task_id) for task_id in history.completed_cycle_task_ids)
        lines.append(f"Last completed task IDs: {ids}")
    if history.last_handover_task_id is not None:
        lines.append(f"Last handover task ID: {history.last_handover_task_id}")
    if history.last_handover_content_hash:
        lines.append(f"Last handover hash: {history.last_handover_content_hash[:12]}…")
    if history.last_run_at:
        lines.append(f"Last run: {history.last_run_at}")
    return "\n".join(lines)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    return int(value)


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "DEFAULT_HISTORY_FILE",
    "HistoryMismatchError",
    "HistoryReadResult",
    "HistoryReconciliation",
    "HistoryValidationResult",
    "RunHistory",
    "StartupResolution",
    "build_history_from_run",
    "clear_history",
    "default_history_path",
    "drop_completed_task_id",
    "format_history_mismatch_message",
    "format_history_summary",
    "history_applies_to_tag",
    "load_completed_task_ids",
    "merge_completed_task_ids",
    "read_history",
    "reconcile_history_with_queue",
    "resolve_history_path",
    "resolve_startup",
    "serialize_history",
    "validate_handover_against_history",
    "write_history",
]
