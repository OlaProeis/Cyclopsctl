"""Native task storage layout, atomic JSON persistence, and validation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from collections.abc import Iterable
from pathlib import Path
from typing import Any, overload

from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.backend import TaskBackendKind
from cyclopsctl.tasks.lock import task_store_lock

DEFAULT_TAG = "master"

NATIVE_TASKS_JSON_REL = Path(".cyclopsctl/tasks/tasks.json")
NATIVE_TAG_STATE_REL = Path(".cyclopsctl/tasks/state.json")
NATIVE_COMPLEXITY_REPORT_REL = Path(".cyclopsctl/reports/complexity-report.json")


def native_tasks_storage_exists(project_root: Path) -> bool:
    """Return True when native ``tasks.json`` is present."""
    return (project_root / NATIVE_TASKS_JSON_REL).is_file()


class TaskStoreError(Exception):
    """Base error for task storage operations."""


class TaskStoreNotFoundError(TaskStoreError):
    """Raised when a required storage file is missing."""


class TaskStoreCorruptError(TaskStoreError):
    """Raised when a storage file contains invalid JSON or schema."""


class TaskStoreValidationError(TaskStoreError):
    """Raised when task data fails validation before persistence."""


class CircularDependencyError(TaskStoreValidationError):
    """Raised when task dependencies contain a cycle."""


@dataclass(frozen=True)
class TagState:
    """Current tag pointer stored separately from the task queue."""

    current_tag: str
    last_switched: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"currentTag": self.current_tag}
        if self.last_switched is not None:
            payload["lastSwitched"] = self.last_switched
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TagState:
        current = data.get("currentTag")
        if not isinstance(current, str) or not current.strip():
            raise TaskStoreCorruptError("tag state missing currentTag")
        last_switched = data.get("lastSwitched")
        if last_switched is not None and not isinstance(last_switched, str):
            raise TaskStoreCorruptError("tag state lastSwitched must be a string")
        return cls(current_tag=current.strip(), last_switched=last_switched)


def resolve_tasks_json_path(
    project_root: Path,
    *,
    backend: TaskBackendKind = "native",
) -> Path:
    """Return the tasks.json path for the selected backend."""
    _ = backend
    return (project_root / NATIVE_TASKS_JSON_REL).resolve()


def resolve_tag_state_path(
    project_root: Path,
    *,
    backend: TaskBackendKind = "native",
) -> Path:
    """Return the tag state file path for the selected backend."""
    _ = backend
    return (project_root / NATIVE_TAG_STATE_REL).resolve()


def _tag_dir_name(tag: str) -> str:
    """Filesystem-safe directory name for a tag."""
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in tag.strip())
    return cleaned or DEFAULT_TAG


def tag_complexity_report_path(project_root: Path, tag: str) -> Path:
    """Per-tag complexity report: ``.cyclopsctl/reports/<tag>/complexity-report.json``.

    Task ids restart at 1 in every tag, so a single project-global report
    silently mixes scores across phases. Each tag gets its own file; the
    global path is kept as a mirror of the most recently analyzed tag.
    """
    return (project_root / ".cyclopsctl" / "reports" / _tag_dir_name(tag) / "complexity-report.json").resolve()


def resolve_complexity_report_path(
    project_root: Path,
    *,
    backend: TaskBackendKind = "native",
    override: Path | None = None,
    tag: str | None = None,
) -> Path:
    """Return the complexity report path for the selected backend or override.

    With ``tag`` the per-tag report is returned when it exists (falling back to
    the global path otherwise, so pre-existing projects keep working).
    """
    if override is not None:
        candidate = override.expanduser()
        if not candidate.is_absolute():
            candidate = (project_root / candidate).resolve()
        else:
            candidate = candidate.resolve()
        return candidate
    _ = backend
    if tag:
        per_tag = tag_complexity_report_path(project_root, tag)
        if per_tag.is_file():
            return per_tag
    return (project_root / NATIVE_COMPLEXITY_REPORT_REL).resolve()


_TIER_CLASSIFIED = frozenset({"low", "medium", "high"})


def _task_is_tier_classified(task: dict[str, Any]) -> bool:
    tier = task.get("modelTier")
    if isinstance(tier, str) and tier.strip().lower() in _TIER_CLASSIFIED:
        return True
    return task.get("complexity") is not None


def tag_has_unscored_tasks(tasks: Iterable[dict[str, Any]]) -> bool:
    """True when any non-done task lacks tier or legacy complexity classification."""
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if str(task.get("status", "")).strip() == "done":
            continue
        if not _task_is_tier_classified(task):
            return True
    return False


def ensure_native_layout(project_root: Path) -> None:
    """Create native storage directories when missing."""
    (project_root / ".cyclopsctl" / "tasks").mkdir(parents=True, exist_ok=True)
    (project_root / ".cyclopsctl" / "reports").mkdir(parents=True, exist_ok=True)


def _read_json_file(path: Path) -> Any:
    if not path.is_file():
        raise TaskStoreNotFoundError(f"storage file not found: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise TaskStoreCorruptError(f"unable to read storage file: {path}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TaskStoreCorruptError(
            f"storage file contains invalid JSON: {path}: {exc}"
        ) from exc


def _write_json_file(path: Path, data: Any) -> None:
    content = json.dumps(data, indent=2, sort_keys=True) + "\n"
    write_atomic(path, content)


def _normalize_legacy_tasks_document(data: Any) -> Any:
    """
    Migrate a flat ``{"tasks": [...]}`` document into the tag-keyed shape.

    Older flat task JSON written directly by an agent uses a single top-level
    ``tasks`` array instead of the ``{tag: {"tasks": [...]}}``
    layout. A genuine tag-keyed document never has a list under ``tasks`` (every
    top-level value is a tag object), so detecting a list is an unambiguous
    legacy signal. The flat content is wrapped under the default tag.
    """
    if not isinstance(data, dict):
        return data
    flat_tasks = data.get("tasks")
    if not isinstance(flat_tasks, list):
        return data

    tag_entry: dict[str, Any] = {"tasks": flat_tasks}
    metadata = data.get("metadata")
    if isinstance(metadata, dict):
        tag_entry["metadata"] = metadata
    return {DEFAULT_TAG: tag_entry}


def _project_root_from_tasks_path(path: Path) -> Path:
    """Infer project root from ``<root>/.cyclopsctl/tasks/tasks.json``."""
    resolved = path.resolve()
    return resolved.parents[2]


def _validate_tasks_document(
    data: Any,
    *,
    project_root: Path | None = None,
) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise TaskStoreCorruptError("tasks document must be a JSON object")
    for tag_name, tag_data in data.items():
        if not isinstance(tag_name, str) or not tag_name.strip():
            raise TaskStoreCorruptError("tasks document tag keys must be non-empty strings")
        if not isinstance(tag_data, dict):
            raise TaskStoreCorruptError(
                f"tasks document entry for tag {tag_name!r} must be an object"
            )
        tasks = tag_data.get("tasks")
        if not isinstance(tasks, list):
            raise TaskStoreCorruptError(
                f"tasks document entry for tag {tag_name!r} must include a tasks array"
            )
        for task in tasks:
            if not isinstance(task, dict):
                raise TaskStoreCorruptError(
                    f"tasks document entry for tag {tag_name!r} contains a non-object task"
                )
            try:
                validate_stored_task_optional_fields(task, project_root=project_root)
            except TaskStoreValidationError as exc:
                raise TaskStoreValidationError(
                    f"tag {tag_name!r}: {exc}"
                ) from exc
    return data


def validate_stored_task_paths(
    raw: Any,
    *,
    task_id: int | str,
) -> None:
    """Reject invalid ``paths`` values on a persisted task record."""
    if not isinstance(raw, list):
        raise TaskStoreValidationError(f"task {task_id} paths must be a list")
    for index, entry in enumerate(raw):
        if not isinstance(entry, str):
            raise TaskStoreValidationError(
                f"task {task_id} paths[{index}] must be a string"
            )


def validate_stored_task_topics(
    raw: Any,
    *,
    task_id: int | str,
) -> None:
    """Reject invalid ``topics`` values on a persisted task record."""
    if not isinstance(raw, list):
        raise TaskStoreValidationError(f"task {task_id} topics must be a list")
    for index, entry in enumerate(raw):
        if not isinstance(entry, str):
            raise TaskStoreValidationError(
                f"task {task_id} topics[{index}] must be a string"
            )


def assign_task_topics(
    project_root: Path,
    task_id: int | str,
    topics: list[str],
    *,
    tag: str | None = None,
) -> bool:
    """Persist ``topics`` on one task. Return False when that task is absent."""
    validate_stored_task_topics(topics, task_id=task_id)
    store = TaskStore(project_root)
    active = tag or store.current_tag()
    try:
        tasks = store.load_tag_tasks(active)
    except TaskStoreError:
        return False
    found = False
    for task in tasks:
        if str(task.get("id")) == str(task_id):
            task["topics"] = list(topics)
            found = True
            break
    if not found:
        return False
    store.save_tag_tasks(tasks, tag=active)
    return True


def strip_llm_authored_task_fields(task: dict[str, Any]) -> dict[str, Any]:
    """Drop fields only cyclopsctl may write after parse/replan model output."""
    sanitized = dict(task)
    sanitized.pop("topics", None)
    return sanitized


def construct_task_from_llm_response(task: dict[str, Any]) -> dict[str, Any]:
    """Normalize a single task dict from parse/replan JSON before persistence."""
    return strip_llm_authored_task_fields(task)


def optional_task_attempt_from_raw(
    raw: Any,
    *,
    task_id: int | str,
) -> int:
    """Validate ``attempt`` when present on a persisted task (must be int >= 1)."""
    if isinstance(raw, bool) or isinstance(raw, float):
        raise TaskStoreValidationError(
            f"task {task_id} attempt must be an integer >= 1"
        )
    if not isinstance(raw, int):
        raise TaskStoreValidationError(
            f"task {task_id} attempt must be an integer >= 1"
        )
    if raw < 1:
        raise TaskStoreValidationError(
            f"task {task_id} attempt must be an integer >= 1"
        )
    return raw


def optional_task_phase_from_raw(
    raw: Any,
    *,
    task_id: int | str,
) -> str | None:
    """Return a stripped non-empty phase string, or ``None`` when absent."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TaskStoreValidationError(f"task {task_id} phase must be a string")
    stripped = raw.strip()
    return stripped or None


def validate_stored_task_optional_fields(
    task: dict[str, Any],
    *,
    project_root: Path | None = None,
) -> None:
    """Validate optional fields on a task record persisted in ``tasks.json``."""
    label = _task_id_str(task)
    if "attempt" in task:
        optional_task_attempt_from_raw(task.get("attempt"), task_id=label)
    if "phase" in task:
        phase = optional_task_phase_from_raw(task.get("phase"), task_id=label)
        if phase is None:
            raise TaskStoreValidationError(
                f"task {label} phase must be a non-empty string"
            )
    if "paths" in task:
        validate_stored_task_paths(task.get("paths"), task_id=label)
    if "topics" in task:
        validate_stored_task_topics(task.get("topics"), task_id=label)
    if project_root is not None:
        from cyclopsctl.tasks.cloud_fields import apply_cloud_fields_in_place

        apply_cloud_fields_in_place(task, project_root=project_root)


def _task_id_str(task: dict[str, Any]) -> str:
    task_id = task.get("id")
    if task_id is None:
        raise TaskStoreValidationError("task missing id")
    return str(task_id)


def validate_no_circular_dependencies(tasks: list[dict[str, Any]]) -> None:
    """Reject task queues that contain dependency cycles."""
    graph: dict[str, list[str]] = {}
    for task in tasks:
        if not isinstance(task, dict):
            raise TaskStoreValidationError("each task must be a JSON object")
        task_id = _task_id_str(task)
        dependencies = task.get("dependencies", [])
        if dependencies is None:
            dependencies = []
        if not isinstance(dependencies, list):
            raise TaskStoreValidationError(
                f"task {task_id} dependencies must be a list"
            )
        graph[task_id] = [str(dep) for dep in dependencies]

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            raise CircularDependencyError(
                f"circular dependency detected involving task {node}"
            )
        if node in visited:
            return
        visiting.add(node)
        for dep in graph.get(node, []):
            visit(dep)
        visiting.remove(node)
        visited.add(node)

    for task_id in graph:
        visit(task_id)


def load_tasks_document(path: Path) -> dict[str, Any]:
    """Load the full tag-keyed tasks document from disk."""
    data = _read_json_file(path)
    data = _normalize_legacy_tasks_document(data)
    project_root = _project_root_from_tasks_path(path)
    return _validate_tasks_document(data, project_root=project_root)


def save_tasks_document(
    path: Path,
    data: dict[str, Any],
    *,
    validate_cycles: bool = True,
) -> None:
    """Persist the tag-keyed tasks document with atomic write and validation."""
    project_root = _project_root_from_tasks_path(path)
    document = _validate_tasks_document(data, project_root=project_root)
    if validate_cycles:
        for tag_data in document.values():
            tasks = tag_data.get("tasks", [])
            if isinstance(tasks, list):
                validate_no_circular_dependencies(tasks)
    _write_json_file(path, document)


def load_tag_tasks(
    path: Path,
    tag: str = DEFAULT_TAG,
) -> list[dict[str, Any]]:
    """Load the task queue for a single tag."""
    document = load_tasks_document(path)
    tag_data = document.get(tag)
    if not isinstance(tag_data, dict):
        raise TaskStoreNotFoundError(f"tag not found in tasks document: {tag}")
    tasks = tag_data.get("tasks")
    if not isinstance(tasks, list):
        raise TaskStoreCorruptError(f"tag {tag!r} is missing a tasks array")
    return tasks


def save_tag_tasks(
    path: Path,
    tasks: list[dict[str, Any]],
    *,
    tag: str = DEFAULT_TAG,
    merge: bool = True,
    validate_cycles: bool = True,
) -> None:
    """Persist tasks for one tag, optionally merging with existing tags.

    The merge is a read-modify-write, so it runs under the advisory
    ``tasks.json.lock`` (see ``tasks/lock.py``).
    """
    with task_store_lock(path):
        if merge and path.is_file():
            try:
                document = load_tasks_document(path)
            except TaskStoreNotFoundError:
                document = {}
            except TaskStoreCorruptError:
                raise
        else:
            document = {}

        if validate_cycles:
            validate_no_circular_dependencies(tasks)

        document[tag] = {"tasks": tasks}
        save_tasks_document(path, document, validate_cycles=False)


def load_tag_state(path: Path) -> TagState:
    """Load current tag state, defaulting to ``master`` when the file is missing."""
    if not path.is_file():
        return TagState(current_tag=DEFAULT_TAG)
    data = _read_json_file(path)
    if not isinstance(data, dict):
        raise TaskStoreCorruptError("tag state must be a JSON object")
    return TagState.from_dict(data)


def save_tag_state(path: Path, state: TagState) -> None:
    """Persist tag state with an atomic write."""
    _write_json_file(path, state.to_dict())


def set_current_tag(path: Path, tag: str) -> TagState:
    """Update and persist the active tag pointer."""
    normalized = tag.strip()
    if not normalized:
        raise TaskStoreValidationError("tag name must be non-empty")
    state = TagState(
        current_tag=normalized,
        last_switched=datetime.now(timezone.utc).isoformat(),
    )
    save_tag_state(path, state)
    return state


def load_complexity_report(path: Path) -> dict[str, Any]:
    """Load a complexity report JSON document."""
    data = _read_json_file(path)
    if not isinstance(data, dict):
        raise TaskStoreCorruptError("complexity report must be a JSON object")
    return data


def save_complexity_report(path: Path, data: dict[str, Any]) -> None:
    """Persist a complexity report with an atomic write."""
    if not isinstance(data, dict):
        raise TaskStoreValidationError("complexity report must be a JSON object")
    _write_json_file(path, data)


def _merge_complexity_rows_into_tasks(
    existing_tasks: list[dict[str, Any]],
    report_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Apply complexity report row fields onto matching task records."""
    by_task_id: dict[int, dict[str, Any]] = {}
    for row in report_rows:
        if not isinstance(row, dict):
            continue
        task_id = _complexity_task_id(row.get("taskId"))
        if task_id is not None:
            by_task_id[task_id] = row

    updated: list[dict[str, Any]] = []
    for task in existing_tasks:
        copy = dict(task)
        if not isinstance(task, dict):
            updated.append(copy)
            continue
        task_id = _complexity_task_id(copy.get("id"))
        if task_id is None or task_id not in by_task_id:
            updated.append(copy)
            continue
        row = by_task_id[task_id]
        if "modelTier" in row:
            copy["modelTier"] = row["modelTier"]
        if row.get("oversized") is True:
            copy["oversized"] = True
        else:
            copy.pop("oversized", None)
        if "complexityScore" in row:
            copy["complexity"] = row["complexityScore"]
        updated.append(copy)
    return updated


@overload
def merge_complexity_rows(
    project_root: Path,
    tag: str,
    rows: list[dict[str, Any]],
) -> None: ...


@overload
def merge_complexity_rows(
    existing_tasks: list[dict[str, Any]],
    report_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]: ...


def merge_complexity_rows(
    first: Path | list[dict[str, Any]],
    second: str | list[dict[str, Any]],
    rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]] | None:
    """Merge complexity rows into tasks, or persist rows into the tag report."""
    if isinstance(first, Path):
        if not isinstance(second, str) or rows is None:
            raise TypeError(
                "merge_complexity_rows(project_root, tag, rows) requires "
                "a tag string and a rows list"
            )
        _persist_complexity_rows(first, second, rows)
        return None
    if not isinstance(first, list) or not isinstance(second, list):
        raise TypeError(
            "merge_complexity_rows(tasks, report_rows) requires two lists"
        )
    return _merge_complexity_rows_into_tasks(first, second)


def _persist_complexity_rows(
    project_root: Path,
    tag: str,
    rows: list[dict[str, Any]],
) -> None:
    """Merge ``rows`` into the per-tag complexity report and the global mirror.

    Each row uses the replan ``add`` shape: ``taskId``, ``taskTitle``,
    ``complexityScore``, and ``reasoning``. Rows for other tasks are kept.
    A later row for the same ``taskId`` replaces the earlier one.
    """
    if not rows:
        return
    store = TaskStore(project_root)
    per_tag = store.tag_complexity_report_path(tag)
    if per_tag.is_file():
        report = load_complexity_report(per_tag)
    else:
        global_path = store.complexity_report_path()
        if global_path.is_file():
            report = load_complexity_report(global_path)
        else:
            report = {
                "meta": {
                    "generatedAt": datetime.now(timezone.utc).isoformat(),
                    "tasksAnalyzed": 0,
                    "usedResearch": False,
                },
                "complexityAnalysis": [],
            }
    items = report.get("complexityAnalysis")
    if not isinstance(items, list):
        items = []
    by_task: dict[int, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        task_id = _complexity_task_id(item.get("taskId"))
        if task_id is not None:
            by_task[task_id] = item
    for row in rows:
        task_id = _complexity_task_id(row.get("taskId"))
        if task_id is None:
            raise TaskStoreValidationError(
                f"complexity row taskId must be an integer: {row.get('taskId')!r}"
            )
        by_task[task_id] = row
    merged = [by_task[key] for key in sorted(by_task)]
    meta = report.get("meta")
    if not isinstance(meta, dict):
        meta = {}
    meta = dict(meta)
    meta["tasksAnalyzed"] = len(merged)
    meta.setdefault("generatedAt", datetime.now(timezone.utc).isoformat())
    meta.setdefault("usedResearch", False)
    updated = {"meta": meta, "complexityAnalysis": merged}
    save_complexity_report(per_tag, updated)
    save_complexity_report(store.complexity_report_path(), updated)


def _complexity_task_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


@dataclass
class TaskStore:
    """Backend-aware helpers for task queue, tag state, and report persistence."""

    project_root: Path
    backend: TaskBackendKind = "native"

    @property
    def tasks_path(self) -> Path:
        return resolve_tasks_json_path(self.project_root, backend=self.backend)

    @property
    def tag_state_path(self) -> Path:
        return resolve_tag_state_path(self.project_root, backend=self.backend)

    def complexity_report_path(
        self, override: Path | None = None, *, tag: str | None = None
    ) -> Path:
        return resolve_complexity_report_path(
            self.project_root,
            backend=self.backend,
            override=override,
            tag=tag,
        )

    def tag_complexity_report_path(self, tag: str) -> Path:
        return tag_complexity_report_path(self.project_root, tag)

    def ensure_native_layout(self) -> None:
        if self.backend != "native":
            raise TaskStoreError("native layout is only available for the native backend")
        ensure_native_layout(self.project_root)

    def load_tasks_document(self) -> dict[str, Any]:
        return load_tasks_document(self.tasks_path)

    def save_tasks_document(
        self,
        data: dict[str, Any],
        *,
        validate_cycles: bool = True,
    ) -> None:
        save_tasks_document(
            self.tasks_path,
            data,
            validate_cycles=validate_cycles,
        )

    def load_tag_tasks(self, tag: str | None = None) -> list[dict[str, Any]]:
        return load_tag_tasks(self.tasks_path, tag=tag or self.current_tag())

    def get_tasks_for_tag(self, tag: str) -> list[dict[str, Any]]:
        """Return tasks for ``tag``, or an empty list when the tag is absent or empty."""
        normalized = tag.strip()
        if not normalized:
            return []
        if not self.tasks_path.is_file():
            return []
        try:
            document = load_tasks_document(self.tasks_path)
        except TaskStoreError:
            return []
        tag_data = document.get(normalized)
        if not isinstance(tag_data, dict):
            return []
        tasks = tag_data.get("tasks")
        if not isinstance(tasks, list):
            return []
        return [task for task in tasks if isinstance(task, dict)]

    def save_tag_tasks(
        self,
        tasks: list[dict[str, Any]],
        *,
        tag: str | None = None,
        merge: bool = True,
        validate_cycles: bool = True,
    ) -> None:
        save_tag_tasks(
            self.tasks_path,
            tasks,
            tag=tag or self.current_tag(),
            merge=merge,
            validate_cycles=validate_cycles,
        )

    def current_tag(self) -> str:
        return load_tag_state(self.tag_state_path).current_tag

    def load_tag_state(self) -> TagState:
        return load_tag_state(self.tag_state_path)

    def save_tag_state(self, state: TagState) -> None:
        save_tag_state(self.tag_state_path, state)

    def set_current_tag(self, tag: str) -> TagState:
        return set_current_tag(self.tag_state_path, tag)

    def load_complexity_report(self, override: Path | None = None) -> dict[str, Any]:
        return load_complexity_report(self.complexity_report_path(override))

    def save_complexity_report(
        self,
        data: dict[str, Any],
        override: Path | None = None,
        *,
        tag: str | None = None,
    ) -> None:
        """Persist a report. With ``tag`` also write the per-tag file.

        The global file mirrors the most recently analyzed tag so callers that
        only know the default path keep reading current scores.
        """
        if tag:
            save_complexity_report(self.tag_complexity_report_path(tag), data)
        save_complexity_report(self.complexity_report_path(override), data)
