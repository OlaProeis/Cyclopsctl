"""CLI integration tests for native ``cyclopsctl tasks`` CRUD (task 3)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.cli import main
from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.phases.state import (
    GateRuntimeState,
    PhaseTagState,
    resolve_phase_state_path,
    save_phase_state,
)
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult, TaskShowDetail
from cyclopsctl.tasks.cloud_fields import default_result_path
from cyclopsctl.tasks.cli import (
    format_list_plain,
    format_next_json,
    format_show_text,
    get_next_task,
    list_pending_tasks,
    list_tasks,
    set_task_status,
    task_to_next_result,
)
from cyclopsctl.tasks.store import save_tag_tasks, set_current_tag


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
    complexity: int = 5,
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
        "complexity": complexity,
    }


def _seed_tasks(project_root: Path, tasks: list[dict], *, tag: str = "master") -> None:
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(path, tasks, tag=tag, merge=False)


def _write_two_phase_defs(project_root: Path, *, tag: str = "master") -> None:
    path = resolve_phases_json_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        tag: {
            "phases": [
                {"name": "phase-0", "gate": {"id": "G0", "replan": True}},
                {"name": "phase-1", "gate": {"id": "G1"}},
            ]
        }
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _write_phase_gates(
    project_root: Path,
    gates: dict[str, GateRuntimeState],
    *,
    tag: str = "master",
) -> None:
    state_path = resolve_phase_state_path(project_root)
    save_phase_state(state_path, PhaseTagState(tag=tag, gates=gates), merge=True)


def _sample_phased_task(
    task_id: int,
    *,
    phase: str,
    status: str = "pending",
    dependencies: list[int | str] | None = None,
    title: str = "Sample",
) -> dict:
    task = _sample_task(task_id, title=title, dependencies=dependencies, status=status)
    task["phase"] = phase
    return task


def test_list_tasks_all_includes_done_and_sorts(project_root: Path):
    _seed_tasks(
        project_root,
        [
            _sample_task(3, title="Three", status="pending"),
            _sample_task(1, title="One", status="in-progress"),
            _sample_task(2, title="Two", status="done"),
            _sample_task(4, title="Four", status="deferred"),
        ],
    )

    tag, tasks = list_tasks(project_root)
    assert tag == "master"
    assert [task["id"] for task in tasks] == [1, 2, 3, 4]


def test_list_tasks_done_filter(project_root: Path):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="One", status="done"),
            _sample_task(2, title="Two", status="pending"),
            _sample_task(3, title="Three", status="done"),
        ],
    )

    tag, tasks = list_tasks(project_root, status_filter="done")
    assert tag == "master"
    assert [task["id"] for task in tasks] == [1, 3]


def test_list_pending_filters_non_done_and_sorts(project_root: Path):
    _seed_tasks(
        project_root,
        [
            _sample_task(3, title="Three", status="pending"),
            _sample_task(1, title="One", status="in-progress"),
            _sample_task(2, title="Two", status="done"),
            _sample_task(4, title="Four", status="deferred"),
        ],
    )

    tag, tasks = list_pending_tasks(project_root)
    assert tag == "master"
    assert [task["id"] for task in tasks] == [1, 3, 4]


def test_get_next_prefers_phase_0_while_g0_pending(project_root: Path):
    _write_two_phase_defs(project_root)
    _write_phase_gates(project_root, {"G0": GateRuntimeState(state="pending")})
    _seed_tasks(
        project_root,
        [
            _sample_phased_task(10, phase="phase-0", title="P0"),
            _sample_phased_task(20, phase="phase-1", title="P1"),
        ],
    )

    lookup = get_next_task(project_root)
    assert lookup.found is True
    assert lookup.task is not None
    assert lookup.task.numeric_id == 10


def test_get_next_phase_1_blocked_when_g0_waiting(project_root: Path, capsys):
    _write_two_phase_defs(project_root)
    _write_phase_gates(project_root, {"G0": GateRuntimeState(state="waiting")})
    _seed_tasks(
        project_root,
        [
            _sample_phased_task(10, phase="phase-0", title="P0", status="done"),
            _sample_phased_task(20, phase="phase-1", title="P1", dependencies=[10]),
        ],
    )

    lookup = get_next_task(project_root)
    assert not lookup.found
    assert lookup.reason is not None
    assert "G0" in lookup.reason
    assert "waiting" in lookup.reason

    code = main(
        [
            "tasks",
            "next",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "G0" in captured.out
    assert "waiting" in captured.out


@pytest.mark.parametrize("g0_state", ["waiting", "failed"])
def test_get_next_phase_1_blocked_reason_names_g0(project_root: Path, g0_state: str):
    _write_two_phase_defs(project_root)
    _write_phase_gates(project_root, {"G0": GateRuntimeState(state=g0_state)})
    _seed_tasks(
        project_root,
        [
            _sample_phased_task(10, phase="phase-0", title="P0", status="done"),
            _sample_phased_task(20, phase="phase-1", title="P1", dependencies=[10]),
        ],
    )

    lookup = get_next_task(project_root)
    assert not lookup.found
    assert lookup.reason is not None
    assert "G0" in lookup.reason
    assert g0_state in lookup.reason


def test_get_next_returns_phase_1_after_g0_passed_replan_settled(project_root: Path):
    _write_two_phase_defs(project_root)
    _write_phase_gates(
        project_root,
        {"G0": GateRuntimeState(state="passed", replan="applied")},
    )
    _seed_tasks(
        project_root,
        [
            _sample_phased_task(10, phase="phase-0", title="P0", status="done"),
            _sample_phased_task(20, phase="phase-1", title="P1", dependencies=[10]),
        ],
    )

    lookup = get_next_task(project_root)
    assert lookup.found is True
    assert lookup.task is not None
    assert lookup.task.numeric_id == 20


def test_get_next_respects_dependencies(project_root: Path):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="One", status="done"),
            _sample_task(2, title="Two", status="pending", dependencies=[1]),
            _sample_task(3, title="Three", status="pending", dependencies=[99]),
            _sample_task(4, title="Four", status="pending"),
        ],
    )

    lookup = get_next_task(project_root)
    assert lookup.found is True
    assert lookup.task is not None
    assert lookup.task.numeric_id == 2


def test_get_next_honors_exclude_task_ids(project_root: Path):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="One", status="done"),
            _sample_task(2, title="Two", status="pending", dependencies=[1]),
            _sample_task(4, title="Four", status="pending"),
        ],
    )

    lookup = get_next_task(project_root, exclude_task_ids={2})
    assert lookup.found is True
    assert lookup.task is not None
    assert lookup.task.numeric_id == 4


def test_get_next_returns_empty_when_no_eligible_tasks(project_root: Path):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="One", status="pending", dependencies=[99]),
            _sample_task(2, title="Two", status="pending", dependencies=[1]),
        ],
    )

    lookup = get_next_task(project_root)
    assert lookup.found is False
    assert lookup.task is None


def test_set_status_updates_record_and_timestamp(project_root: Path):
    _seed_tasks(project_root, [_sample_task(1, status="pending")])

    set_task_status(project_root, "1", "done")

    path = project_root / ".cyclopsctl/tasks/tasks.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    task = data["master"]["tasks"][0]
    assert task["status"] == "done"
    assert isinstance(task["updatedAt"], str)
    assert task["updatedAt"].endswith("Z")


def test_set_status_rejects_invalid_status(project_root: Path):
    _seed_tasks(project_root, [_sample_task(1, status="pending")])

    with pytest.raises(Exception, match="invalid status"):
        set_task_status(project_root, "1", "not-a-status")


def test_cli_list_pending_json_parser_compatible(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_task(2, title="Two", status="pending"),
            _sample_task(7, title="Seven", status="in-progress"),
        ],
    )

    code = main(
        [
            "tasks",
            "list",
            "pending",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0

    payload = json.loads(captured.out)
    tasks = payload["tasks"]
    assert [task["id"] for task in tasks] == ["2", "7"]
    assert tasks[0]["title"] == "Two"


def test_cli_list_shows_phase_in_table_and_json(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_phased_task(7, phase="phase-0", title="Phased list"),
            _sample_task(8, title="Unphased"),
        ],
    )

    code = main(
        [
            "tasks",
            "list",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Phase" in captured.out
    assert "phase-0" in captured.out

    code = main(
        [
            "tasks",
            "list",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    by_id = {task["id"]: task for task in payload["tasks"]}
    assert by_id["7"]["phase"] == "phase-0"
    assert "phase" not in by_id["8"]


def test_cli_show_includes_topics_when_set(project_root: Path, capsys):
    task = _sample_task(12, title="Topics show")
    task["topics"] = ["desk", "phases"]
    _seed_tasks(project_root, [task])

    code = main(
        [
            "tasks",
            "show",
            "12",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "topics: desk, phases" in captured.out
    assert captured.out.count("topics:") == 1

    code = main(
        [
            "tasks",
            "show",
            "12",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["task"]["topics"] == ["desk", "phases"]


def test_cli_show_omits_topics_line_when_unset(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(13, title="No topics")])

    code = main(
        [
            "tasks",
            "show",
            "13",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "topics:" not in captured.out


def test_cli_show_includes_phase_when_set(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [_sample_phased_task(11, phase="phase-1", title="Phased show")],
    )

    code = main(
        [
            "tasks",
            "show",
            "11",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Phase: phase-1" in captured.out

    code = main(
        [
            "tasks",
            "show",
            "11",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["task"]["phase"] == "phase-1"


def test_cli_show_json_parser_compatible(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(16, title="Sixteen", status="pending")])

    code = main(
        [
            "tasks",
            "show",
            "16",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0

    payload = json.loads(captured.out)
    task = payload["task"]
    assert int(task["id"]) == 16
    assert task["title"] == "Sixteen"
    assert task["testStrategy"] == "pytest"
    assert payload["found"] is True


def test_cli_next_json_parser_compatible(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="One", status="done"),
            _sample_task(2, title="Two", status="pending", dependencies=[1]),
        ],
    )

    code = main(
        [
            "tasks",
            "next",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0

    payload = json.loads(captured.out)
    assert payload["found"] is True
    assert int(payload["task"]["id"]) == 2


def test_cli_set_status_json(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(3, status="pending")])

    code = main(
        [
            "tasks",
            "set-status",
            "--id=3",
            "--status=done",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["updated"] is True
    assert payload["id"] == "3"
    assert payload["status"] == "done"


def test_cli_show_missing_task_exits_non_zero(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(1)])

    code = main(
        [
            "tasks",
            "show",
            "99",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "task not found" in captured.err.lower()


def test_cli_set_status_missing_task_exits_non_zero(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(1)])

    code = main(
        [
            "tasks",
            "set-status",
            "--id=99",
            "--status=done",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "task not found" in captured.err.lower()


def test_cli_corrupt_tasks_file_exits_non_zero(project_root: Path, capsys):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    path.write_text("{broken", encoding="utf-8")

    code = main(
        [
            "tasks",
            "list",
            "pending",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "invalid json" in captured.err.lower()


def test_cli_list_all_default_shows_table(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="Alpha", status="done", complexity=3),
            _sample_task(2, title="Beta", status="pending", complexity=7, dependencies=[1]),
        ],
    )

    code = main(
        [
            "tasks",
            "list",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Alpha" in captured.out
    assert "Beta" in captured.out
    assert "done" in captured.out
    assert "pending" in captured.out
    assert "Tier" in captured.out
    assert "1" in captured.out


def test_cli_list_displays_model_tier_and_oversized(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            {**_sample_task(1, title="Low task", status="done"), "modelTier": "low"},
            {**_sample_task(2, title="Medium task", status="pending"), "modelTier": "medium"},
            {
                **_sample_task(3, title="Big task", status="pending"),
                "modelTier": "high",
                "oversized": True,
            },
            _sample_task(4, title="Legacy score", status="pending", complexity=7),
            _sample_task(5, title="Unscored", status="pending"),
        ],
    )

    code = main(["tasks", "list", "--project-root", str(project_root)])
    captured = capsys.readouterr()
    assert code == 0
    assert "Tier" in captured.out
    assert "low" in captured.out
    assert "medium" in captured.out
    assert "high (oversized)" in captured.out
    assert "7" in captured.out

    code = main(["tasks", "list", "--plain-table", "--project-root", str(project_root)])
    plain = capsys.readouterr().out
    assert code == 0
    assert "Tier" in plain
    assert "low" in plain
    assert "medium" in plain
    assert "high (oversized)" in plain


def test_cli_list_done_filter(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="Finished", status="done"),
            _sample_task(2, title="Open", status="pending"),
        ],
    )

    code = main(
        [
            "tasks",
            "list",
            "done",
            "--format",
            "json",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["filter"] == "done"
    assert [task["id"] for task in payload["tasks"]] == ["1"]


def _sample_cloud_task(
    task_id: int,
    *,
    executor_reason: str = "Needs cloud runtime",
    needs_repo: bool = False,
    result_path: str | None = None,
    **kwargs,
) -> dict:
    task = _sample_task(task_id, **kwargs)
    task["executor"] = "cloud"
    task["executorReason"] = executor_reason
    if needs_repo:
        task["needsRepo"] = True
    if result_path is not None:
        task["resultPath"] = result_path
    return task


def test_cli_list_cloud_executor_on_cloud_row_only(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="Local only", status="pending"),
            _sample_cloud_task(2, title="Remote job", executor_reason="VM soak"),
        ],
    )

    code = main(
        [
            "tasks",
            "list",
            "--plain-table",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Executor" in captured.out
    local_line = next(line for line in captured.out.splitlines() if "Local only" in line)
    cloud_line = next(line for line in captured.out.splitlines() if "Remote job" in line)
    assert local_line.rstrip().endswith("—")
    assert cloud_line.rstrip().endswith("cloud")


def test_cli_list_plain_unchanged_without_cloud_tasks(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [
            _sample_task(1, title="Alpha", status="pending"),
            _sample_task(2, title="Beta", status="done"),
        ],
    )
    tag, tasks = list_tasks(project_root)
    expected = format_list_plain(tasks, tag=tag, status_filter=None)

    code = main(
        [
            "tasks",
            "list",
            "--plain-table",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.rstrip("\n") == expected


def test_cli_show_cloud_task_executor_fields(project_root: Path, capsys):
    _seed_tasks(
        project_root,
        [_sample_cloud_task(7, title="Cloud show", executor_reason="E2E in cloud", needs_repo=True)],
    )

    code = main(
        [
            "tasks",
            "show",
            "7",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    out = captured.out
    assert "Executor: cloud" in out
    assert "Executor reason: E2E in cloud" in out
    assert "Needs repo: yes" in out
    assert f"Result path: {default_result_path('master', 7)}" in out


def test_cli_show_local_task_omits_executor(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(1, title="Local show")])

    code = main(
        [
            "tasks",
            "show",
            "1",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Executor:" not in captured.out
    assert "Executor reason:" not in captured.out


def test_cli_list_pending_plain_table_output(project_root: Path, capsys):
    _seed_tasks(project_root, [_sample_task(5, title="Plain task", status="pending")])

    code = main(
        [
            "tasks",
            "list",
            "pending",
            "--plain-table",
            "--project-root",
            str(project_root),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Plain task" in captured.out
    assert "pending" in captured.out
    assert "ID" in captured.out


def test_cli_respects_tag_flag(project_root: Path, capsys):
    path = project_root / ".cyclopsctl/tasks/tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(path, [_sample_task(1, title="Master task")], tag="master", merge=False)
    save_tag_tasks(path, [_sample_task(9, title="Phase task")], tag="phase-5", merge=True)
    set_current_tag(project_root / ".cyclopsctl/tasks/state.json", "phase-5")

    code = main(
        [
            "tasks",
            "list",
            "pending",
            "--format",
            "json",
            "--project-root",
            str(project_root),
            "--tag",
            "phase-5",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["tag"] == "phase-5"
    assert payload["tasks"][0]["id"] == "9"


def test_native_backend_list_and_next(tmp_path: Path):
    from cyclopsctl.tasks.native_backend import NativeTaskBackend

    root = tmp_path / "repo"
    root.mkdir()
    _seed_tasks(
        root,
        [
            _sample_task(1, status="done"),
            _sample_task(2, status="pending", dependencies=[1]),
        ],
    )

    backend = NativeTaskBackend()
    pending = backend.list_pending(root)
    assert [task.numeric_id for task in pending] == [2]

    lookup = backend.get_next(root)
    assert lookup.found is True
    assert lookup.task is not None
    assert lookup.task.numeric_id == 2

    detail = backend.show(root, "2")
    assert detail.numeric_id == 2

    backend.set_status(root, "2", "done")
    lookup_after = backend.get_next(root)
    assert lookup_after.found is False


def _minimal_show_detail(**overrides) -> TaskShowDetail:
    base = dict(
        task_id="1",
        title="T",
        description=None,
        details=None,
        test_strategy=None,
        priority="medium",
        dependencies=(),
        status="pending",
        complexity=None,
    )
    base.update(overrides)
    return TaskShowDetail(**base)


def test_format_show_text_with_model_tier():
    detail = _minimal_show_detail(model_tier="high", oversized=False)
    output = format_show_text(detail)
    assert "Model Tier: high" in output
    assert "(oversized)" not in output


def test_format_show_text_oversized():
    detail = _minimal_show_detail(model_tier="medium", oversized=True)
    output = format_show_text(detail)
    assert "Model Tier: medium (oversized)" in output


def test_format_show_text_legacy_fallback():
    detail = _minimal_show_detail(model_tier=None, complexity=7)
    output = format_show_text(detail)
    assert "Complexity: 7" in output


def test_format_next_json_includes_tier():
    result = NextTaskResult(
        task_id="1",
        title="T",
        status="pending",
        priority="medium",
        complexity=None,
        tag="master",
        description=None,
        model_tier="low",
        oversized=False,
    )
    raw = format_next_json(NextTaskLookup.from_task(result, tag="master"))
    payload = json.loads(raw)
    assert payload["task"]["model_tier"] == "low"
    assert payload["task"]["oversized"] is False


def test_task_to_next_result_populates_tier():
    task = _sample_task(9, title="Tier task", complexity=4)
    task["modelTier"] = "high"
    task["oversized"] = True
    result = task_to_next_result(task, tag="master")
    assert result.model_tier == "high"
    assert result.oversized is True
