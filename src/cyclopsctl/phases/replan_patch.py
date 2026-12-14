"""Validate a replan patch and apply it in one locked save.

The agent returns ``{summary, ops}``. This module parses that JSON (including
a joined assistant reply), rejects the whole patch on any rule violation, and
writes ``tasks.json`` once. A snapshot taken before the agent ran is compared
under the task-store lock; external drift is restored and the patch is rejected.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cyclopsctl.agent_reply import joined_assistant_text
from cyclopsctl.config import (
    CloudConfig,
    discover_config_path,
    load_config_file,
    parse_cloud_config,
)
from cyclopsctl.phases.definitions import (
    PhasesDefinitionError,
    load_phases_definitions,
    resolve_phases_json_path,
)
from cyclopsctl.phases.predicates import ordered_phase_names
from cyclopsctl.phases.state import resolve_phase_state_path
from cyclopsctl.tasks.lock import task_store_lock
from cyclopsctl.tasks.parse_prd import ParsePrdError, extract_json_text
from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR, normalize_cloud_fields
from cyclopsctl.routing import (
    ModelTier,
    legacy_score_to_tier,
    normalize_model_tier,
)
from cyclopsctl.tasks.store import (
    CircularDependencyError,
    TaskStore,
    TaskStoreValidationError,
    load_complexity_report,
    load_tasks_document,
    resolve_tag_state_path,
    resolve_tasks_json_path,
    save_complexity_report,
    save_tasks_document,
    validate_no_circular_dependencies,
)

_OPS = frozenset({"edit", "add", "defer"})
_CLOUD_FIELDS = frozenset({"executor", "executorReason", "needsRepo", "resultPath"})
_EDIT_FIELDS = frozenset(
    {"title", "description", "details", "testStrategy", "priority", "dependencies"}
)
_ADD_TASK_FIELDS = _EDIT_FIELDS | {"complexity", "modelTier"} | _CLOUD_FIELDS


class ReplanPatchError(Exception):
    """The patch is invalid or the queue changed while the agent ran."""


@dataclass(frozen=True)
class ReplanSnapshot:
    """Byte snapshots of the files a replan must not race with."""

    tasks: bytes | None
    tag_state: bytes | None
    phases: bytes | None
    phase_state: bytes | None


@dataclass(frozen=True)
class AppliedReplan:
    """Ids touched by a patch that was written."""

    summary: str
    edited_ids: tuple[int, ...]
    added_ids: tuple[int, ...]
    deferred_ids: tuple[int, ...]


def capture_replan_snapshot(project_root: Path) -> ReplanSnapshot:
    """Read the four queue files before a replan agent runs."""
    root = project_root.resolve()
    return ReplanSnapshot(
        tasks=_read_bytes(resolve_tasks_json_path(root)),
        tag_state=_read_bytes(resolve_tag_state_path(root)),
        phases=_read_bytes(resolve_phases_json_path(root)),
        phase_state=_read_bytes(resolve_phase_state_path(root)),
    )


def parse_replan_patch(source: Any) -> dict[str, Any]:
    """Parse ``{summary, ops}`` from text or an agent run result.

    Run results are read with :func:`joined_assistant_text` so a patch split
    across assistant segments is not truncated to the last fragment.
    """
    if isinstance(source, str):
        text = source
    else:
        text = joined_assistant_text(source)
    try:
        json_text = extract_json_text(text)
    except ParsePrdError as exc:
        raise ReplanPatchError(str(exc)) from exc
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise ReplanPatchError(f"invalid JSON in replan patch: {exc}") from exc
    return _require_patch_shape(payload)


def apply_replan_patch(
    project_root: Path,
    patch: Any,
    *,
    tag: str,
    target_phase: str,
    max_new_tasks: int,
    snapshot: ReplanSnapshot | None = None,
    cloud_config: CloudConfig | None = None,
    default_tier: ModelTier | None = None,
) -> AppliedReplan:
    """Validate ``patch`` and persist it under the task-store lock.

    ``patch`` may be a parsed object, raw text, or an agent run result.
    ``max_new_tasks`` is the ``[phases] max_new_tasks`` cap. When ``snapshot``
    is set and any watched file differs, those files are restored and the
    patch is rejected without applying ops.
    """
    if max_new_tasks < 1:
        raise ReplanPatchError(
            f"max_new_tasks must be at least 1 (got: {max_new_tasks})"
        )
    parsed = patch if _is_patch_dict(patch) else parse_replan_patch(patch)
    root = project_root.resolve()
    from cyclopsctl.prd_capabilities import cloud_config_for_replan

    cloud = cloud_config_for_replan(root, tag, _resolve_cloud_config(root, cloud_config))
    tasks_path = resolve_tasks_json_path(root)
    paths = _watched_paths(root)

    with task_store_lock(tasks_path):
        if snapshot is not None:
            _reject_if_drifted(paths, snapshot)
        try:
            phases = load_phases_definitions(root, tag)
        except PhasesDefinitionError as exc:
            raise ReplanPatchError(str(exc)) from exc
        if phases is None:
            raise ReplanPatchError(f"tag {tag!r} has no phase definitions")
        names = ordered_phase_names(phases)
        if target_phase not in names:
            raise ReplanPatchError(
                f"target phase {target_phase!r} is not defined for tag {tag!r}"
            )
        target_index = names.index(target_phase)

        document = load_tasks_document(tasks_path)
        tag_data = document.get(tag)
        if not isinstance(tag_data, dict):
            raise ReplanPatchError(f"tag not found in tasks document: {tag}")
        raw_tasks = tag_data.get("tasks")
        if not isinstance(raw_tasks, list):
            raise ReplanPatchError(f"tag {tag!r} is missing a tasks array")
        tasks = [dict(task) for task in raw_tasks if isinstance(task, dict)]

        edited, added, deferred, complexity_rows = _apply_ops(
            tasks,
            parsed["ops"],
            project_root=root,
            cloud_config=cloud,
            phase_names=names,
            target_phase=target_phase,
            target_index=target_index,
            max_new_tasks=max_new_tasks,
            default_tier=default_tier,
        )
        if not parsed["ops"]:
            return AppliedReplan(
                summary=parsed["summary"],
                edited_ids=(),
                added_ids=(),
                deferred_ids=(),
            )

        try:
            validate_no_circular_dependencies(tasks)
        except CircularDependencyError as exc:
            raise ReplanPatchError(str(exc)) from exc

        tag_entry = dict(tag_data)
        tag_entry["tasks"] = tasks
        document[tag] = tag_entry
        save_tasks_document(tasks_path, document, validate_cycles=False)
        if complexity_rows:
            _write_complexity_rows(root, tag, complexity_rows)

    return AppliedReplan(
        summary=parsed["summary"],
        edited_ids=tuple(edited),
        added_ids=tuple(added),
        deferred_ids=tuple(deferred),
    )


def _is_patch_dict(value: Any) -> bool:
    return isinstance(value, dict) and "ops" in value and "summary" in value


def _require_patch_shape(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ReplanPatchError("replan patch must be a JSON object")
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ReplanPatchError("replan patch summary must be a non-empty string")
    ops = payload.get("ops")
    if not isinstance(ops, list):
        raise ReplanPatchError("replan patch ops must be a list")
    return {"summary": summary.strip(), "ops": ops}


def _watched_paths(project_root: Path) -> dict[str, Path]:
    return {
        "tasks": resolve_tasks_json_path(project_root),
        "tag_state": resolve_tag_state_path(project_root),
        "phases": resolve_phases_json_path(project_root),
        "phase_state": resolve_phase_state_path(project_root),
    }


def read_snapshot_bytes(path: Path) -> bytes | None:
    """Return file bytes, or ``None`` when ``path`` is missing."""
    return _read_bytes(path)


def restore_snapshot_bytes(path: Path, content: bytes | None) -> None:
    """Write ``content`` back, or remove ``path`` when the snapshot was absent."""
    _restore_bytes(path, content)


def _read_bytes(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def _restore_bytes(path: Path, content: bytes | None) -> None:
    if content is None:
        if path.is_file():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _reject_if_drifted(paths: dict[str, Path], snapshot: ReplanSnapshot) -> None:
    current = {
        "tasks": _read_bytes(paths["tasks"]),
        "tag_state": _read_bytes(paths["tag_state"]),
        "phases": _read_bytes(paths["phases"]),
        "phase_state": _read_bytes(paths["phase_state"]),
    }
    expected = {
        "tasks": snapshot.tasks,
        "tag_state": snapshot.tag_state,
        "phases": snapshot.phases,
        "phase_state": snapshot.phase_state,
    }
    drifted = [name for name in expected if current[name] != expected[name]]
    if not drifted:
        return
    for name in expected:
        _restore_bytes(paths[name], expected[name])
    names = ", ".join(drifted)
    raise ReplanPatchError(
        f"replan snapshot drifted ({names}); restored files and rejected the patch"
    )


def _resolve_cloud_config(
    project_root: Path, override: CloudConfig | None
) -> CloudConfig:
    if override is not None:
        return override
    config_path = discover_config_path(None, project_root)
    file_cfg = load_config_file(config_path)
    return parse_cloud_config({}, file_cfg)


def _apply_ops(
    tasks: list[dict[str, Any]],
    ops: list[Any],
    *,
    project_root: Path,
    cloud_config: CloudConfig,
    phase_names: tuple[str, ...],
    target_phase: str,
    target_index: int,
    max_new_tasks: int,
    default_tier: ModelTier | None = None,
) -> tuple[list[int], list[int], list[int], list[dict[str, Any]]]:
    add_count = sum(1 for op in ops if isinstance(op, dict) and op.get("op") == "add")
    if add_count > max_new_tasks:
        raise ReplanPatchError(
            f"patch adds {add_count} tasks; max_new_tasks is {max_new_tasks}"
        )

    by_id = _index_tasks(tasks)
    next_id = _max_task_id(tasks) + 1
    refs: dict[str, int] = {}
    edited: list[int] = []
    added: list[int] = []
    deferred: list[int] = []
    complexity_rows: list[dict[str, Any]] = []

    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ReplanPatchError(f"op {index} must be an object")
        kind = op.get("op")
        if kind not in _OPS:
            raise ReplanPatchError(
                f"op {index} has unsupported kind {kind!r}; allowed: edit, add, defer"
            )
        reason = op.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ReplanPatchError(f"op {index} ({kind}) requires a non-empty reason")

        if kind == "add":
            new_id, row = _apply_add(
                tasks,
                op,
                index=index,
                new_id=next_id,
                refs=refs,
                by_id=by_id,
                project_root=project_root,
                cloud_config=cloud_config,
                phase_names=phase_names,
                target_phase=target_phase,
                target_index=target_index,
                reason=reason.strip(),
                default_tier=default_tier,
            )
            next_id += 1
            added.append(new_id)
            if row is not None:
                complexity_rows.append(row)
            continue

        task_id = _resolve_existing_id(op.get("id"), refs=refs, by_id=by_id, index=index)
        task = by_id[task_id]
        if kind == "edit":
            _apply_edit(
                task,
                op,
                index=index,
                task_id=task_id,
                refs=refs,
                by_id=by_id,
                phase_names=phase_names,
                target_phase=target_phase,
                target_index=target_index,
            )
            edited.append(task_id)
        else:
            _apply_defer(
                task,
                index=index,
                task_id=task_id,
                phase_names=phase_names,
                target_index=target_index,
            )
            deferred.append(task_id)

    return edited, added, deferred, complexity_rows


def _apply_add(
    tasks: list[dict[str, Any]],
    op: dict[str, Any],
    *,
    index: int,
    new_id: int,
    refs: dict[str, int],
    by_id: dict[int, dict[str, Any]],
    project_root: Path,
    cloud_config: CloudConfig,
    phase_names: tuple[str, ...],
    target_phase: str,
    target_index: int,
    reason: str,
    default_tier: ModelTier | None = None,
) -> tuple[int, dict[str, Any] | None]:
    ref = op.get("ref")
    if not isinstance(ref, str) or not ref.strip():
        raise ReplanPatchError(f"op {index} (add) requires a non-empty ref")
    ref_name = ref.strip()
    if ref_name in refs or _numeric_id(ref_name) in by_id:
        raise ReplanPatchError(f"op {index} (add) ref {ref_name!r} is already used")

    body = op.get("task")
    if not isinstance(body, dict):
        raise ReplanPatchError(f"op {index} (add) task must be an object")
    unknown = set(body) - _ADD_TASK_FIELDS
    if unknown:
        names = ", ".join(sorted(str(name) for name in unknown))
        raise ReplanPatchError(
            f"op {index} (add) sets fields a replan cannot set: {names}"
        )
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ReplanPatchError(f"op {index} (add) is missing title")

    dependencies = _normalize_dependencies(
        body.get("dependencies", []),
        index=index,
        owner_id=new_id,
        refs=refs,
        by_id=by_id,
        phase_names=phase_names,
        owner_index=target_index,
    )
    record: dict[str, Any] = {
        "id": new_id,
        "title": title.strip(),
        "description": _optional_text(body.get("description")),
        "details": _optional_text(body.get("details")),
        "testStrategy": _optional_text(body.get("testStrategy")),
        "priority": _optional_text(body.get("priority")) or "medium",
        "dependencies": dependencies,
        "status": "pending",
        "phase": target_phase,
    }
    row: dict[str, Any] | None = None
    score: int | None = None
    if "complexity" in body and body.get("complexity") is not None:
        score = _complexity_score(body.get("complexity"), index=index)
        record["complexity"] = score

    model_tier: ModelTier | None = None
    if "modelTier" in body and body.get("modelTier") is not None:
        try:
            model_tier = normalize_model_tier(body.get("modelTier"))
        except ValueError as exc:
            raise ReplanPatchError(f"op {index} (add) {exc}") from exc
    elif score is not None:
        model_tier = legacy_score_to_tier(score)
    elif default_tier is not None:
        model_tier = default_tier

    if model_tier is not None:
        record["modelTier"] = model_tier

    if score is not None or model_tier is not None:
        row = {
            "taskId": new_id,
            "taskTitle": record["title"],
            "reasoning": reason,
        }
        if score is not None:
            row["complexityScore"] = score
        if model_tier is not None:
            row["modelTier"] = model_tier

    for key in _CLOUD_FIELDS:
        if key in body:
            record[key] = body[key]

    if body.get("executor") is not None:
        _reject_cloud_add_rules(
            index=index,
            body=body,
            tasks=tasks,
            cloud_config=cloud_config,
        )
        try:
            normalized = normalize_cloud_fields(record, project_root=project_root)
        except TaskStoreValidationError as exc:
            raise ReplanPatchError(f"op {index} (add) {exc}") from exc
        for key in _CLOUD_FIELDS:
            if key in normalized:
                record[key] = normalized[key]
            else:
                record.pop(key, None)
    elif any(key in body for key in _CLOUD_FIELDS):
        try:
            normalized = normalize_cloud_fields(record, project_root=project_root)
        except TaskStoreValidationError as exc:
            raise ReplanPatchError(f"op {index} (add) {exc}") from exc
        for key in _CLOUD_FIELDS:
            record.pop(key, None)

    tasks.append(record)
    by_id[new_id] = record
    refs[ref_name] = new_id
    return new_id, row


def _apply_edit(
    task: dict[str, Any],
    op: dict[str, Any],
    *,
    index: int,
    task_id: int,
    refs: dict[str, int],
    by_id: dict[int, dict[str, Any]],
    phase_names: tuple[str, ...],
    target_phase: str,
    target_index: int,
) -> None:
    _require_pending_in_phase(
        task,
        index=index,
        task_id=task_id,
        kind="edit",
        phase_names=phase_names,
        target_index=target_index,
        allow_later=False,
        target_phase=target_phase,
    )
    changes = op.get("set")
    if not isinstance(changes, dict) or not changes:
        raise ReplanPatchError(f"op {index} (edit) requires a non-empty set object")
    cloud_fields = set(changes) & _CLOUD_FIELDS
    if cloud_fields:
        names = ", ".join(sorted(str(name) for name in cloud_fields))
        raise ReplanPatchError(f"op {index} (edit) cannot change {names}")
    unknown = set(changes) - _EDIT_FIELDS
    if unknown:
        names = ", ".join(sorted(str(name) for name in unknown))
        raise ReplanPatchError(
            f"op {index} (edit) cannot change {names}"
        )
    for field, value in changes.items():
        if field == "dependencies":
            task["dependencies"] = _normalize_dependencies(
                value,
                index=index,
                owner_id=task_id,
                refs=refs,
                by_id=by_id,
                phase_names=phase_names,
                owner_index=target_index,
            )
            continue
        if not isinstance(value, str) or not value.strip():
            raise ReplanPatchError(
                f"op {index} (edit) field {field} must be a non-empty string"
            )
        task[field] = value.strip()


def _apply_defer(
    task: dict[str, Any],
    *,
    index: int,
    task_id: int,
    phase_names: tuple[str, ...],
    target_index: int,
) -> None:
    _require_pending_in_phase(
        task,
        index=index,
        task_id=task_id,
        kind="defer",
        phase_names=phase_names,
        target_index=target_index,
        allow_later=True,
        target_phase=None,
    )
    task["status"] = "deferred"


def _require_pending_in_phase(
    task: dict[str, Any],
    *,
    index: int,
    task_id: int,
    kind: str,
    phase_names: tuple[str, ...],
    target_index: int,
    allow_later: bool,
    target_phase: str | None,
) -> None:
    status = str(task.get("status", "")).strip()
    if status != "pending":
        raise ReplanPatchError(
            f"op {index} ({kind}) task {task_id} is {status or 'unknown'}; "
            "only pending tasks can change"
        )
    phase = task.get("phase")
    if not isinstance(phase, str) or phase not in phase_names:
        raise ReplanPatchError(
            f"op {index} ({kind}) task {task_id} is outside the target phase"
        )
    phase_index = phase_names.index(phase)
    if allow_later:
        if phase_index < target_index:
            raise ReplanPatchError(
                f"op {index} (defer) task {task_id} is in earlier phase {phase!r}"
            )
        return
    if phase != target_phase:
        raise ReplanPatchError(
            f"op {index} (edit) task {task_id} is in phase {phase!r}, "
            f"not target phase {target_phase!r}"
        )


def _normalize_dependencies(
    raw: Any,
    *,
    index: int,
    owner_id: int,
    refs: dict[str, int],
    by_id: dict[int, dict[str, Any]],
    phase_names: tuple[str, ...],
    owner_index: int,
) -> list[str]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ReplanPatchError(f"op {index} dependencies must be a list")
    resolved: list[str] = []
    for item in raw:
        dep_id = _resolve_dep(item, refs=refs, by_id=by_id, index=index)
        if dep_id == owner_id:
            raise ReplanPatchError(f"op {index} task {owner_id} depends on itself")
        dep_task = by_id[dep_id]
        dep_phase = dep_task.get("phase")
        if isinstance(dep_phase, str) and dep_phase in phase_names:
            if phase_names.index(dep_phase) > owner_index:
                raise ReplanPatchError(
                    f"op {index} task {owner_id} depends on task {dep_id} "
                    f"in later phase {dep_phase!r}"
                )
        resolved.append(str(dep_id))
    return resolved


def _resolve_existing_id(
    raw: Any,
    *,
    refs: dict[str, int],
    by_id: dict[int, dict[str, Any]],
    index: int,
) -> int:
    if isinstance(raw, str) and raw.strip() in refs:
        return refs[raw.strip()]
    numeric = _numeric_id(raw)
    if numeric is None or numeric not in by_id:
        raise ReplanPatchError(f"op {index} names unknown task {raw!r}")
    return numeric


def _resolve_dep(
    raw: Any,
    *,
    refs: dict[str, int],
    by_id: dict[int, dict[str, Any]],
    index: int,
) -> int:
    if isinstance(raw, str) and raw.strip() in refs:
        return refs[raw.strip()]
    numeric = _numeric_id(raw)
    if numeric is None or numeric not in by_id:
        raise ReplanPatchError(f"op {index} depends on unknown task {raw!r}")
    return numeric


def _index_tasks(tasks: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    by_id: dict[int, dict[str, Any]] = {}
    for task in tasks:
        numeric = _numeric_id(task.get("id"))
        if numeric is None:
            raise ReplanPatchError(f"task id must be an integer: {task.get('id')!r}")
        by_id[numeric] = task
    return by_id


def _max_task_id(tasks: list[dict[str, Any]]) -> int:
    highest = 0
    for task in tasks:
        numeric = _numeric_id(task.get("id"))
        if numeric is not None and numeric > highest:
            highest = numeric
    return highest


def _numeric_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            return int(stripped)
    return None


def _optional_text(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ReplanPatchError("task text fields must be strings")
    return value.strip()


def _reject_cloud_add_rules(
    *,
    index: int,
    body: dict[str, Any],
    tasks: list[dict[str, Any]],
    cloud_config: CloudConfig,
) -> None:
    if not cloud_config.mark_tasks:
        raise ReplanPatchError(
            f"op {index} (add) cloud marking rule (mark_tasks disabled): "
            "task executor is not allowed when mark_tasks is false"
        )
    reason_raw = body.get("executorReason")
    if not isinstance(reason_raw, str) or not reason_raw.strip():
        raise ReplanPatchError(
            f"op {index} (add) cloud marking rule (executorReason required): "
            "executorReason is required when executor is set"
        )
    if not _tag_has_cloud_task(tasks):
        raise ReplanPatchError(
            f"op {index} (add) cloud marking rule (existing cloud task required): "
            "replan cannot add the first cloud task for the tag"
        )
    open_count = _open_cloud_task_count(tasks)
    if open_count >= cloud_config.max_tasks:
        raise ReplanPatchError(
            f"op {index} (add) cloud marking rule (max_tasks): "
            f"at most {cloud_config.max_tasks} open cloud tasks allowed; "
            f"got {open_count} before this add"
        )


def _tag_has_cloud_task(tasks: list[dict[str, Any]]) -> bool:
    return any(t.get("executor") == CLOUD_EXECUTOR for t in tasks)


def _open_cloud_task_count(tasks: list[dict[str, Any]]) -> int:
    terminal = frozenset({"done", "cancelled"})
    count = 0
    for task in tasks:
        if task.get("executor") != CLOUD_EXECUTOR:
            continue
        status = str(task.get("status", "")).strip()
        if status not in terminal:
            count += 1
    return count


def _complexity_score(value: Any, *, index: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplanPatchError(
            f"op {index} (add) complexity must be an integer from 1 to 10"
        )
    if value < 1 or value > 10:
        raise ReplanPatchError(
            f"op {index} (add) complexity must be from 1 to 10 (got: {value})"
        )
    return value


def _write_complexity_rows(
    project_root: Path,
    tag: str,
    rows: list[dict[str, Any]],
) -> None:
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
    by_task = {}
    for item in items:
        if isinstance(item, dict) and _numeric_id(item.get("taskId")) is not None:
            by_task[_numeric_id(item.get("taskId"))] = item
    for row in rows:
        by_task[row["taskId"]] = row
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
