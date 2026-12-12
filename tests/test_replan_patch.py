"""Replan patch validation and atomic apply."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.config import CloudConfig
from cyclopsctl.routing import ModelTier
from cyclopsctl.phases.replan_patch import (
    ReplanPatchError,
    apply_replan_patch,
    capture_replan_snapshot,
    parse_replan_patch,
)
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tasks_document

TAG = "master"


def _task(
    task_id: int,
    *,
    phase: str,
    status: str = "pending",
    dependencies: list[str] | None = None,
    title: str | None = None,
    executor: str | None = None,
    executor_reason: str | None = None,
    needs_repo: bool | None = None,
) -> dict:
    record = {
        "id": task_id,
        "title": title or f"task {task_id}",
        "description": "d",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "medium",
        "dependencies": list(dependencies or []),
        "status": status,
        "phase": phase,
    }
    if executor is not None:
        record["executor"] = executor
    if executor_reason is not None:
        record["executorReason"] = executor_reason
    if needs_repo is not None:
        record["needsRepo"] = needs_repo
    return record


def _write_phases(root: Path) -> None:
    path = root / ".cyclopsctl" / "tasks" / "phases.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        TAG: {
            "phases": [
                {"name": "orient", "gate": {"id": "G0", "replan": True}},
                {"name": "build", "gate": {"id": "G1", "replan": True}},
                {"name": "ship"},
            ]
        }
    }
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    state = root / ".cyclopsctl" / "tasks" / "state.json"
    state.write_text(
        json.dumps({"currentTag": TAG}, indent=2) + "\n",
        encoding="utf-8",
    )
    phase_state = root / ".cyclopsctl" / "tasks" / "phase-state.json"
    phase_state.write_text("{}\n", encoding="utf-8")


def _seed(root: Path, tasks: list[dict]) -> Path:
    _write_phases(root)
    path = resolve_tasks_json_path(root)
    save_tasks_document(path, {TAG: {"tasks": tasks}})
    return path


def _apply(
    root: Path,
    patch: dict,
    *,
    max_new_tasks: int = 10,
    cloud_config: CloudConfig | None = None,
    default_tier: ModelTier | None = None,
):
    return apply_replan_patch(
        root,
        patch,
        tag=TAG,
        target_phase="build",
        max_new_tasks=max_new_tasks,
        cloud_config=cloud_config,
        default_tier=default_tier,
    )


def _cloud_add_patch(**task_fields: object) -> dict:
    body = {"title": "cloud follow-up", "dependencies": []}
    body.update(task_fields)
    return {
        "summary": "add cloud check",
        "ops": [
            {
                "op": "add",
                "ref": "cloud-add",
                "task": body,
                "reason": "needs ubuntu",
            }
        ],
    }


def test_valid_edit_add_defer_is_one_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "repo"
    path = _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", dependencies=["1"]),
            _task(3, phase="ship"),
        ],
    )
    saves: list[int] = []
    real = save_tasks_document

    def _counting(target: Path, data: dict, *, validate_cycles: bool = True) -> None:
        saves.append(1)
        real(target, data, validate_cycles=validate_cycles)

    monkeypatch.setattr(
        "cyclopsctl.phases.replan_patch.save_tasks_document",
        _counting,
    )
    result = _apply(
        root,
        {
            "summary": "adjust build",
            "ops": [
                {
                    "op": "edit",
                    "id": "2",
                    "set": {"dependencies": ["1"], "title": "revised"},
                    "reason": "narrow the dependency",
                },
                {
                    "op": "add",
                    "ref": "new-1",
                    "task": {
                        "title": "follow-up",
                        "description": "more",
                        "details": "d",
                        "testStrategy": "pytest",
                        "priority": "high",
                        "dependencies": ["2"],
                        "complexity": 5,
                    },
                    "reason": "cover the gap",
                },
                {"op": "defer", "id": "3", "reason": "later phase waits"},
            ],
        },
    )
    assert saves == [1]
    assert result.edited_ids == (2,)
    assert result.added_ids == (4,)
    assert result.deferred_ids == (3,)
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    by_id = {task["id"]: task for task in stored}
    assert by_id[2]["title"] == "revised"
    assert by_id[2]["status"] == "pending"
    assert by_id[4]["status"] == "pending"
    assert by_id[4]["phase"] == "build"
    assert by_id[4]["complexity"] == 5
    assert by_id[4]["modelTier"] == "low"
    assert by_id[4]["dependencies"] == ["2"]
    assert by_id[3]["status"] == "deferred"
    report = json.loads(
        (root / ".cyclopsctl" / "reports" / TAG / "complexity-report.json").read_text(
            encoding="utf-8"
        )
    )
    assert report["complexityAnalysis"][0]["taskId"] == 4
    assert report["complexityAnalysis"][0]["complexityScore"] == 5
    assert report["complexityAnalysis"][0]["modelTier"] == "low"


def _minimal_add_patch(**task_fields: object) -> dict:
    body = {"title": "new task", "dependencies": []}
    body.update(task_fields)
    return {
        "summary": "add one",
        "ops": [
            {
                "op": "add",
                "ref": "new-task",
                "task": body,
                "reason": "fill gap",
            }
        ],
    }


def test_add_task_with_model_tier(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    result = _apply(root, _minimal_add_patch(modelTier="high"))
    assert result.added_ids == (2,)
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    added = next(t for t in stored if t["id"] == 2)
    assert added["modelTier"] == "high"
    assert "complexity" not in added
    report = json.loads(
        (root / ".cyclopsctl" / "reports" / TAG / "complexity-report.json").read_text(
            encoding="utf-8"
        )
    )
    row = report["complexityAnalysis"][0]
    assert row["taskId"] == 2
    assert row["modelTier"] == "high"
    assert "complexityScore" not in row


def test_add_task_legacy_complexity_derives_tier(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    _apply(root, _minimal_add_patch(complexity=7))
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    added = next(t for t in stored if t["id"] == 2)
    assert added["complexity"] == 7
    assert added["modelTier"] == "medium"
    report = json.loads(
        (root / ".cyclopsctl" / "reports" / TAG / "complexity-report.json").read_text(
            encoding="utf-8"
        )
    )
    row = report["complexityAnalysis"][0]
    assert row["complexityScore"] == 7
    assert row["modelTier"] == "medium"


def test_add_task_invalid_tier_raises(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    before = path.read_bytes()
    with pytest.raises(ReplanPatchError, match="modelTier"):
        _apply(root, _minimal_add_patch(modelTier="critical"))
    assert path.read_bytes() == before


def test_stuck_replan_default_tier_medium(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    _apply(root, _minimal_add_patch(), default_tier="medium")
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    added = next(t for t in stored if t["id"] == 2)
    assert added["modelTier"] == "medium"
    report = json.loads(
        (root / ".cyclopsctl" / "reports" / TAG / "complexity-report.json").read_text(
            encoding="utf-8"
        )
    )
    assert report["complexityAnalysis"][0]["modelTier"] == "medium"


def test_gate_replan_no_default_tier(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    _apply(root, _minimal_add_patch())
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    added = next(t for t in stored if t["id"] == 2)
    assert "modelTier" not in added
    report_path = root / ".cyclopsctl" / "reports" / TAG / "complexity-report.json"
    assert not report_path.is_file()


def test_modify_reorder_unaffected(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(
        root,
        [
            _task(1, phase="orient", status="done"),
            _task(2, phase="build", dependencies=["1"]),
            _task(3, phase="ship"),
        ],
    )
    _apply(
        root,
        {
            "summary": "edit and defer only",
            "ops": [
                {
                    "op": "edit",
                    "id": "2",
                    "set": {"title": "renamed"},
                    "reason": "clarify",
                },
                {"op": "defer", "id": "3", "reason": "wait"},
            ],
        },
        default_tier="medium",
    )
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    by_id = {task["id"]: task for task in stored}
    assert by_id[2]["title"] == "renamed"
    assert "modelTier" not in by_id[2]
    assert by_id[3]["status"] == "deferred"
    assert "modelTier" not in by_id[3]


@pytest.mark.parametrize(
    ("tasks", "ops"),
    [
        (
            [_task(2, phase="build", status="done")],
            [{"op": "edit", "id": "2", "set": {"title": "nope"}, "reason": "rewrite done"}],
        ),
        (
            [_task(2, phase="build")],
            [{"op": "edit", "id": "2", "set": {"status": "cancelled"}, "reason": "cancel"}],
        ),
        (
            [_task(2, phase="build", status="deferred")],
            [{"op": "edit", "id": "2", "set": {"title": "back"}, "reason": "undefer"}],
        ),
        (
            [_task(1, phase="orient"), _task(2, phase="build")],
            [{"op": "edit", "id": "1", "set": {"title": "earlier"}, "reason": "wrong phase"}],
        ),
        (
            [_task(2, phase="build"), _task(3, phase="ship")],
            [
                {
                    "op": "edit",
                    "id": "2",
                    "set": {"dependencies": ["3"]},
                    "reason": "later phase dep",
                }
            ],
        ),
        (
            [
                _task(2, phase="build", dependencies=["3"]),
                _task(3, phase="build", dependencies=[]),
            ],
            [
                {
                    "op": "edit",
                    "id": "3",
                    "set": {"dependencies": ["2"]},
                    "reason": "cycle",
                }
            ],
        ),
    ],
)
def test_invalid_ops_leave_tasks_byte_identical(
    tmp_path: Path,
    tasks: list[dict],
    ops: list[dict],
) -> None:
    root = tmp_path / "repo"
    path = _seed(root, tasks)
    before = path.read_bytes()
    with pytest.raises(ReplanPatchError):
        _apply(root, {"summary": "bad", "ops": ops})
    assert path.read_bytes() == before


def test_exceeds_max_new_tasks_rejected(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    before = path.read_bytes()
    ops = [
        {
            "op": "add",
            "ref": f"new-{index}",
            "task": {"title": f"extra {index}", "dependencies": []},
            "reason": "too many",
        }
        for index in range(2)
    ]
    with pytest.raises(ReplanPatchError, match="max_new_tasks"):
        _apply(root, {"summary": "too many", "ops": ops}, max_new_tasks=1)
    assert path.read_bytes() == before


def test_drift_restores_snapshot_and_rejects(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(2, phase="build")])
    snapshot = capture_replan_snapshot(root)
    path.write_text('{"tampered": true}\n', encoding="utf-8")
    with pytest.raises(ReplanPatchError, match="drifted"):
        apply_replan_patch(
            root,
            {
                "summary": "edit",
                "ops": [
                    {
                        "op": "edit",
                        "id": "2",
                        "set": {"title": "from agent"},
                        "reason": "should not apply",
                    }
                ],
            },
            tag=TAG,
            target_phase="build",
            max_new_tasks=10,
            snapshot=snapshot,
        )
    assert path.read_bytes() == snapshot.tasks


def test_cloud_add_accepted_when_tag_already_has_cloud_task(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(
        root,
        [
            _task(
                1,
                phase="build",
                executor="cloud",
                executor_reason="smoke on linux",
            ),
        ],
    )
    cloud = CloudConfig(mark_tasks=True, max_tasks=5)
    result = _apply(
        root,
        _cloud_add_patch(
            executor="cloud",
            executorReason="more coverage",
            needsRepo=True,
        ),
        cloud_config=cloud,
    )
    assert result.added_ids == (2,)
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"]
    added = next(t for t in stored if t["id"] == 2)
    assert added["executor"] == "cloud"
    assert added["executorReason"] == "more coverage"
    assert added["needsRepo"] is True


@pytest.mark.parametrize(
    ("cloud", "task_fields", "pattern"),
    [
        (
            CloudConfig(mark_tasks=False),
            {"executor": "cloud", "executorReason": "r"},
            "mark_tasks",
        ),
        (
            CloudConfig(mark_tasks=True, max_tasks=5),
            {"executor": "cloud"},
            "executorReason",
        ),
        (
            CloudConfig(mark_tasks=True, max_tasks=5),
            {"executor": "cloud", "executorReason": "r"},
            "existing cloud task required",
        ),
    ],
)
def test_cloud_add_rejected_by_marking_rules(
    tmp_path: Path,
    cloud: CloudConfig,
    task_fields: dict,
    pattern: str,
) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(1, phase="build")])
    before = path.read_bytes()
    with pytest.raises(ReplanPatchError, match=pattern):
        _apply(root, _cloud_add_patch(**task_fields), cloud_config=cloud)
    assert path.read_bytes() == before


def test_cloud_add_rejected_when_open_cloud_tasks_at_max(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    path = _seed(
        root,
        [
            _task(
                index,
                phase="build",
                executor="cloud",
                executor_reason=f"task {index}",
            )
            for index in range(1, 6)
        ],
    )
    before = path.read_bytes()
    cloud = CloudConfig(mark_tasks=True, max_tasks=5)
    with pytest.raises(ReplanPatchError, match="max_tasks"):
        _apply(
            root,
            _cloud_add_patch(executor="cloud", executorReason="one more"),
            cloud_config=cloud,
        )
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "field",
    ["needsRepo", "executor"],
)
def test_edit_cannot_set_cloud_fields(tmp_path: Path, field: str) -> None:
    root = tmp_path / "repo"
    path = _seed(root, [_task(2, phase="build")])
    before = path.read_bytes()
    value = True if field == "needsRepo" else "cloud"
    with pytest.raises(ReplanPatchError, match=field):
        _apply(
            root,
            {
                "summary": "bad edit",
                "ops": [
                    {
                        "op": "edit",
                        "id": "2",
                        "set": {field: value},
                        "reason": "try cloud",
                    }
                ],
            },
        )
    assert path.read_bytes() == before
    stored = json.loads(path.read_text(encoding="utf-8"))[TAG]["tasks"][0]
    assert field not in stored or stored.get(field) != value


def test_parse_uses_joined_assistant_text() -> None:
    first = '{"summary": "split", "ops": ['
    second = '{"op": "defer", "id": "9", "reason": "later"}]}'

    class _Run:
        def conversation_json(self) -> str:
            return json.dumps(
                [
                    {"role": "assistant", "message": {"content": [{"text": first}]}},
                    {"role": "assistant", "message": {"content": [{"text": second}]}},
                ]
            )

        result = "not the patch"

    parsed = parse_replan_patch(_Run())
    assert parsed["summary"] == "split"
    assert parsed["ops"][0]["op"] == "defer"
