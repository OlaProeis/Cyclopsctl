"""Tests for native task storage layout and atomic JSON persistence (task 2)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.tasks.cli import format_show_plain, get_task_show_detail
from cyclopsctl.tasks.models import KNOWN_OPTIONAL_FIELDS
from cyclopsctl.tasks.types import NextTaskResult
from cyclopsctl.tasks.store import (
    CircularDependencyError,
    TagState,
    TaskStore,
    TaskStoreCorruptError,
    TaskStoreNotFoundError,
    TaskStoreValidationError,
    construct_task_from_llm_response,
    ensure_native_layout,
    load_complexity_report,
    load_tag_state,
    load_tag_tasks,
    load_tasks_document,
    merge_complexity_rows,
    tag_has_unscored_tasks,
    resolve_complexity_report_path,
    resolve_tag_state_path,
    resolve_tasks_json_path,
    save_complexity_report,
    save_tag_state,
    save_tag_tasks,
    save_tasks_document,
    set_current_tag,
    validate_no_circular_dependencies,
    validate_stored_task_paths,
    validate_stored_task_topics,
)


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root.resolve()


def _sample_task(
    task_id: int,
    *,
    title: str = "Sample",
    dependencies: list[int | str] | None = None,
    status: str = "pending",
) -> dict:
    return {
        "id": task_id,
        "title": title,
        "description": "desc",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "high",
        "dependencies": dependencies or [],
        "status": status,
        "subtasks": [],
        "complexity": 5,
    }


def test_path_resolution_native_backend(project_root: Path):
    assert resolve_tasks_json_path(project_root, backend="native") == (
        project_root / ".cyclopsctl/tasks/tasks.json"
    ).resolve()

    assert resolve_tag_state_path(project_root, backend="native") == (
        project_root / ".cyclopsctl/tasks/state.json"
    ).resolve()

    assert resolve_complexity_report_path(project_root, backend="native") == (
        project_root / ".cyclopsctl/reports/complexity-report.json"
    ).resolve()


def test_path_resolution_complexity_report_override(project_root: Path):
    custom = resolve_complexity_report_path(
        project_root,
        backend="native",
        override=Path("custom/report.json"),
    )
    assert custom == (project_root / "custom/report.json").resolve()


def test_ensure_native_layout_creates_directories(project_root: Path):
    ensure_native_layout(project_root)
    assert (project_root / ".cyclopsctl/tasks").is_dir()
    assert (project_root / ".cyclopsctl/reports").is_dir()


def test_tasks_document_round_trip(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    payload = {
        "master": {
            "tasks": [
                _sample_task(1),
                _sample_task(2, dependencies=[1]),
            ]
        }
    }
    save_tasks_document(path, payload)
    loaded = load_tasks_document(path)
    assert loaded == payload


def test_cloud_fields_round_trip_in_tasks_document(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    cloud_task = _sample_task(
        3,
        title="Browser check",
    )
    cloud_task.update(
        {
            "executor": "cloud",
            "executorReason": "Requires a desktop browser",
            "needsRepo": True,
            "resultPath": "reports/cloud-3.md",
        }
    )
    payload = {"master": {"tasks": [cloud_task]}}
    save_tasks_document(path, payload)
    loaded = load_tasks_document(path)
    task = loaded["master"]["tasks"][0]
    assert task["executor"] == "cloud"
    assert task["executorReason"] == "Requires a desktop browser"
    assert task["needsRepo"] is True
    assert task["resultPath"] == "reports/cloud-3.md"


def test_tag_tasks_round_trip_merge(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(1)], tag="master")
    save_tag_tasks(path, [_sample_task(10)], tag="phase-5", merge=True)

    document = load_tasks_document(path)
    assert len(document["master"]["tasks"]) == 1
    assert document["phase-5"]["tasks"][0]["id"] == 10


def test_tag_state_round_trip_and_default(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/state.json"
    assert load_tag_state(path).current_tag == "master"

    save_tag_state(path, TagState(current_tag="phase-5", last_switched="2026-06-05T00:00:00+00:00"))
    loaded = load_tag_state(path)
    assert loaded.current_tag == "phase-5"
    assert loaded.last_switched == "2026-06-05T00:00:00+00:00"


def test_set_current_tag_persists_timestamp(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/state.json"
    state = set_current_tag(path, "release")
    assert state.current_tag == "release"
    assert state.last_switched is not None
    assert load_tag_state(path).current_tag == "release"


def test_complexity_report_round_trip(project_root: Path):
    path = project_root / ".cyclopsctl/reports/complexity-report.json"
    payload = {
        "meta": {"generatedAt": "2026-06-05T00:00:00+00:00", "tasksAnalyzed": 1},
        "complexityAnalysis": [
            {
                "taskId": 1,
                "taskTitle": "One",
                "complexityScore": 5,
                "recommendedSubtasks": 0,
                "expansionPrompt": "expand",
                "reasoning": "because",
            }
        ],
    }
    save_complexity_report(path, payload)
    assert load_complexity_report(path) == payload


def test_atomic_write_uses_temp_file(project_root: Path, monkeypatch: pytest.MonkeyPatch):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    observed_tmp: list[Path] = []
    original_replace = Path.replace

    def track_replace(self: Path, target: Path) -> Path:
        if self.suffix == ".tmp":
            observed_tmp.append(self)
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", track_replace)
    save_tag_tasks(path, [_sample_task(1)])
    assert path.is_file()
    assert observed_tmp
    assert not observed_tmp[0].exists()


def test_load_tag_tasks_missing_tag_raises(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    save_tag_tasks(path, [_sample_task(1)], tag="master")
    with pytest.raises(TaskStoreNotFoundError, match="tag not found"):
        load_tag_tasks(path, tag="missing")


def test_missing_tasks_document_raises(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    with pytest.raises(TaskStoreNotFoundError, match="not found"):
        load_tasks_document(path)


def test_corrupt_tasks_document_raises(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(TaskStoreCorruptError, match="invalid JSON"):
        load_tasks_document(path)


def test_load_migrates_legacy_flat_document(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"tasks": [_sample_task(1)], "metadata": {"v": 1}}),
        encoding="utf-8",
    )
    document = load_tasks_document(path)
    assert set(document) == {"master"}
    assert document["master"]["tasks"][0]["id"] == 1
    assert document["master"]["metadata"] == {"v": 1}


def test_save_tag_tasks_recovers_from_legacy_flat_document(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"tasks": [_sample_task(99, title="agent-written")]}),
        encoding="utf-8",
    )
    save_tag_tasks(path, [_sample_task(1), _sample_task(2)], tag="master", merge=True)
    tasks = load_tag_tasks(path, tag="master")
    assert [task["id"] for task in tasks] == [1, 2]


def test_corrupt_tag_state_raises(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/state.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"currentTag": 1}', encoding="utf-8")
    with pytest.raises(TaskStoreCorruptError, match="currentTag"):
        load_tag_state(path)


def test_corrupt_complexity_report_raises(project_root: Path):
    path = project_root / ".cyclopsctl/reports/complexity-report.json"
    path.parent.mkdir(parents=True)
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(TaskStoreCorruptError, match="JSON object"):
        load_complexity_report(path)


def test_validate_no_circular_dependencies_accepts_dag():
    tasks = [
        _sample_task(1),
        _sample_task(2, dependencies=[1]),
        _sample_task(3, dependencies=[2]),
    ]
    validate_no_circular_dependencies(tasks)


def test_validate_no_circular_dependencies_rejects_cycle():
    tasks = [
        _sample_task(1, dependencies=[2]),
        _sample_task(2, dependencies=[1]),
    ]
    with pytest.raises(CircularDependencyError, match="circular dependency"):
        validate_no_circular_dependencies(tasks)


def test_save_tasks_document_rejects_circular_dependencies(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    payload = {
        "master": {
            "tasks": [
                _sample_task(1, dependencies=[2]),
                _sample_task(2, dependencies=[1]),
            ]
        }
    }
    with pytest.raises(CircularDependencyError):
        save_tasks_document(path, payload)


def test_task_store_backend_paths_and_round_trip(project_root: Path):
    native = TaskStore(project_root, backend="native")
    native.ensure_native_layout()
    native.save_tag_tasks([_sample_task(1)])
    assert native.load_tag_tasks() == [_sample_task(1)]
    assert native.tasks_path.name == "tasks.json"

    assert native.complexity_report_path().name == "complexity-report.json"


def test_task_store_set_current_tag(project_root: Path):
    store = TaskStore(project_root, backend="native")
    store.ensure_native_layout()
    store.set_current_tag("phase-5")
    assert store.current_tag() == "phase-5"
    assert store.load_tag_state().current_tag == "phase-5"


def test_tasks_document_round_trip_with_paths(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    task = _sample_task(1)
    task["paths"] = ["src/foo.py", "tests/test_foo.py"]
    payload = {"master": {"tasks": [task]}}
    save_tasks_document(path, payload)
    loaded = load_tasks_document(path)
    assert loaded["master"]["tasks"][0]["paths"] == [
        "src/foo.py",
        "tests/test_foo.py",
    ]


def test_tasks_document_round_trip_without_paths(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    payload = {"master": {"tasks": [_sample_task(1)]}}
    save_tasks_document(path, payload)
    loaded = load_tasks_document(path)
    assert "paths" not in loaded["master"]["tasks"][0]


def test_validate_stored_task_paths_rejects_non_list() -> None:
    with pytest.raises(TaskStoreValidationError, match="paths must be a list"):
        validate_stored_task_paths("src/foo.py", task_id=1)


def test_validate_stored_task_paths_rejects_non_string_entries() -> None:
    with pytest.raises(TaskStoreValidationError, match=r"paths\[1\] must be a string"):
        validate_stored_task_paths(["src/a.py", 2], task_id=3)


def test_tasks_document_rejects_invalid_paths(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    payload = {"master": {"tasks": [{**_sample_task(1), "paths": 42}]}}
    with pytest.raises(TaskStoreValidationError, match="paths must be a list"):
        save_tasks_document(path, payload)


def test_show_plain_includes_paths_when_non_empty(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    task = _sample_task(5, title="With paths")
    task["paths"] = ["src/a.py", "src/b.py"]
    save_tag_tasks(path, [task], merge=False)
    detail = get_task_show_detail(project_root, "5")
    rendered = format_show_plain(detail)
    assert "Paths: src/a.py, src/b.py" in rendered


def test_show_plain_omits_paths_when_missing(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(6, title="No paths")], merge=False)
    detail = get_task_show_detail(project_root, "6")
    rendered = format_show_plain(detail)
    assert "Paths:" not in rendered


def test_saved_json_is_pretty_printed(project_root: Path):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(1)])
    raw = path.read_text(encoding="utf-8")
    parsed = json.loads(raw)
    assert raw.endswith("\n")
    assert parsed["master"]["tasks"][0]["title"] == "Sample"


def test_construct_task_from_llm_response_strips_topics(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    parse_task = _sample_task(1)
    parse_task["topics"] = ["desk", "phases"]
    saved = construct_task_from_llm_response(parse_task)
    save_tag_tasks(path, [saved], merge=False)
    loaded = load_tag_tasks(path, tag="master")[0]
    assert "topics" not in loaded


def test_tasks_document_round_trip_with_topics(project_root: Path) -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    task = _sample_task(1)
    task["topics"] = ["desk", "runtime"]
    payload = {"master": {"tasks": [task]}}
    save_tasks_document(path, payload)
    loaded = load_tasks_document(path)
    assert loaded["master"]["tasks"][0]["topics"] == ["desk", "runtime"]


def test_validate_stored_task_topics_rejects_non_list() -> None:
    with pytest.raises(TaskStoreValidationError, match="topics must be a list"):
        validate_stored_task_topics("desk", task_id=1)


def test_validate_stored_task_topics_rejects_non_string_entries() -> None:
    with pytest.raises(TaskStoreValidationError, match=r"topics\[1\] must be a string"):
        validate_stored_task_topics(["desk", 2], task_id=3)


def test_known_optional_fields_has_tier_fields() -> None:
    assert "modelTier" in KNOWN_OPTIONAL_FIELDS
    assert "tierReason" in KNOWN_OPTIONAL_FIELDS
    assert "oversized" in KNOWN_OPTIONAL_FIELDS


def test_tag_has_unscored_tasks_tier_classified() -> None:
    tasks = [
        {**_sample_task(1, status="pending"), "modelTier": "medium", "complexity": None},
        {**_sample_task(2, status="in-progress"), "modelTier": "medium", "complexity": None},
    ]
    assert tag_has_unscored_tasks(tasks) is False


def test_tag_has_unscored_tasks_legacy_scored() -> None:
    tasks = [
        {**_sample_task(1), "complexity": 5},
        {**_sample_task(2, status="done"), "complexity": None},
    ]
    assert tag_has_unscored_tasks(tasks) is False


def test_tag_has_unscored_tasks_unclassified() -> None:
    tasks = [
        {**_sample_task(1), "complexity": None},
        {**_sample_task(2, status="done"), "complexity": None},
        {**_sample_task(3), "complexity": None},
    ]
    assert tag_has_unscored_tasks(tasks) is True


def test_merge_complexity_rows_modelTier() -> None:
    task = {**_sample_task(1), "complexity": None}
    task.pop("modelTier", None)
    merged = merge_complexity_rows(
        [task],
        [{"taskId": 1, "modelTier": "high", "oversized": True}],
    )
    assert merged[0]["modelTier"] == "high"
    assert merged[0]["oversized"] is True


def test_merge_complexity_rows_clears_oversized() -> None:
    task = {**_sample_task(1), "oversized": True}
    merged = merge_complexity_rows(
        [task],
        [{"taskId": 1, "modelTier": "low", "oversized": False}],
    )
    assert "oversized" not in merged[0]


def test_next_task_result_new_fields() -> None:
    result = NextTaskResult(
        task_id="1",
        title="T",
        status="pending",
        priority="high",
        complexity=None,
        tag="master",
        model_tier="medium",
        oversized=True,
    )
    assert result.model_tier == "medium"
    assert result.oversized is True
