"""Regression tests for task-queue hardening (next selection, status, taxonomy)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.bootstrap import (
    BootstrapError,
    _guard_destructive_reparse,
    resolve_bootstrap_config,
    write_next_handover,
)
from cyclopsctl.tasks.analyze import AnalyzeComplexityError, merge_analysis_chunks, parse_analysis_response
from cyclopsctl.tasks.cli import format_next_json, format_next_plain, get_next_task
from cyclopsctl.tasks.parse_prd import ParsePrdError, extract_json_text, parse_tasks_response
from cyclopsctl.tasks.store import TaskStore
from cyclopsctl.tasks.types import NextTaskLookup, accepts_exclude_task_ids, call_get_next_task
from tests.test_loop import (  # noqa: F401  (fixtures re-registered by import)
    _config,
    _reset_agent_counter,
    project_tree,
)


def _seed(root: Path, tasks: list[dict], *, tag: str = "master") -> None:
    store = TaskStore(root)
    store.ensure_native_layout()
    store.save_tag_tasks(tasks, tag=tag)


def _task(task_id: int, status: str = "pending", deps: list[str] | None = None) -> dict:
    return {
        "id": task_id,
        "title": f"Task {task_id}",
        "description": "",
        "details": "",
        "testStrategy": "",
        "priority": "medium",
        "dependencies": deps or [],
        "status": status,
        "paths": [f"src/task_{task_id}.py"],
    }


# --- next selection -----------------------------------------------------------


def test_next_prefers_in_progress_over_pending(tmp_path: Path):
    _seed(tmp_path, [_task(1, "done"), _task(2, "pending"), _task(3, "in-progress")])
    lookup = get_next_task(tmp_path)
    assert lookup.found and lookup.task is not None
    assert lookup.task.task_id == "3"
    assert lookup.task.status == "in-progress"


def test_cancelled_dependency_counts_as_satisfied(tmp_path: Path):
    _seed(tmp_path, [_task(1, "cancelled"), _task(2, "pending", deps=["1"])])
    lookup = get_next_task(tmp_path)
    assert lookup.found and lookup.task is not None and lookup.task.task_id == "2"


def test_next_explains_blocked_dependencies(tmp_path: Path):
    _seed(tmp_path, [_task(1, "deferred"), _task(2, "pending", deps=["1", "9"])])
    lookup = get_next_task(tmp_path)
    assert not lookup.found
    assert lookup.reason is not None
    assert "task 2 waits on 1 (deferred), 9 (missing)" in lookup.reason
    assert lookup.blocked_task_ids == (2,)
    payload = json.loads(format_next_json(lookup))
    assert payload["reason"] == lookup.reason
    assert payload["blocked_task_ids"] == [2]
    assert "Reason:" in format_next_plain(lookup)


def test_next_explains_all_done(tmp_path: Path):
    _seed(tmp_path, [_task(1, "done"), _task(2, "cancelled")])
    lookup = get_next_task(tmp_path)
    assert not lookup.found
    assert "no pending or in-progress tasks" in (lookup.reason or "")
    assert "1 cancelled, 1 done" in (lookup.reason or "")


def test_next_explains_exclusions(tmp_path: Path):
    _seed(tmp_path, [_task(1, "pending")])
    lookup = get_next_task(tmp_path, exclude_task_ids={1})
    assert not lookup.found
    assert "excluded by the caller (ids: 1)" in (lookup.reason or "")


# --- exclusion helper ---------------------------------------------------------


def test_call_get_next_task_adapts_to_legacy_signatures(tmp_path: Path):
    seen: list[dict] = []

    def legacy(_root, tag=None):
        seen.append({"tag": tag})
        return NextTaskLookup.empty(tag=tag)

    def modern(_root, tag=None, exclude_task_ids=None):
        seen.append({"tag": tag, "exclude": exclude_task_ids})
        return NextTaskLookup.empty(tag=tag)

    assert not accepts_exclude_task_ids(legacy)
    assert accepts_exclude_task_ids(modern)
    call_get_next_task(legacy, tmp_path, tag="t", exclude_task_ids={1})
    call_get_next_task(modern, tmp_path, tag="t", exclude_task_ids={1})
    assert seen == [{"tag": "t"}, {"tag": "t", "exclude": {1}}]


def test_write_next_handover_always_excludes_finished_task(tmp_path: Path):
    """Even if the agent forgot set-status, the finished task must not be re-selected."""
    _seed(tmp_path, [_task(1, "pending"), _task(2, "pending")])
    (tmp_path / ".cyclopsctl" / "reports").mkdir(parents=True, exist_ok=True)
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    handover = tmp_path / "current-handover-prompt.md"
    _text, task_id = write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag=None,
        get_next_task_fn=get_next_task,
        exclude_task_ids={1},
    )
    assert task_id == 2


# --- bootstrap replace guard --------------------------------------------------


def test_bootstrap_refuses_replace_without_flag_even_if_prd_unchanged(tmp_path: Path):
    _seed(tmp_path, [_task(1, "done")])
    (tmp_path / "prd.md").write_text("# PRD\n", encoding="utf-8")
    cfg = resolve_bootstrap_config(project_root=tmp_path)
    with pytest.raises(BootstrapError, match="--replace"):
        _guard_destructive_reparse(cfg)


def test_bootstrap_replace_flag_allows_overwrite(tmp_path: Path):
    _seed(tmp_path, [_task(1, "done")])
    (tmp_path / "prd.md").write_text("# PRD\n", encoding="utf-8")
    cfg = resolve_bootstrap_config(project_root=tmp_path, replace=True)
    _guard_destructive_reparse(cfg)  # no raise


def test_bootstrap_guard_passes_for_empty_tag(tmp_path: Path):
    (tmp_path / "prd.md").write_text("# PRD\n", encoding="utf-8")
    cfg = resolve_bootstrap_config(project_root=tmp_path)
    _guard_destructive_reparse(cfg)


def test_append_and_replace_are_exclusive(tmp_path: Path):
    with pytest.raises(BootstrapError, match="mutually exclusive"):
        resolve_bootstrap_config(project_root=tmp_path, append=True, replace=True)


# --- post-update status reconciliation -----------------------------------------


def test_loop_auto_sets_done_when_agent_forgot(project_tree: Path):
    from dataclasses import replace

    from cyclopsctl.tasks.cli import get_task_by_id

    from tests.test_auto_memory import _run_one_cycle

    cfg = replace(_config(project_tree, cycles=1), strict_handover=False)
    assert get_task_by_id(project_tree, "8").task.status == "pending"
    _run_one_cycle(project_tree, cfg)
    assert get_task_by_id(project_tree, "8").task.status == "done"


def test_loop_strict_mode_fails_when_agent_forgot_done(project_tree: Path):
    from dataclasses import replace

    from cyclopsctl.verify import HandoverVerificationError

    from tests.test_auto_memory import _run_one_cycle

    cfg = replace(_config(project_tree, cycles=1), strict_handover=True)
    with pytest.raises(HandoverVerificationError, match="instead of 'done'"):
        _run_one_cycle(project_tree, cfg)


def test_loop_strict_mode_passes_when_agent_marked_done(project_tree: Path):
    from dataclasses import replace

    from cyclopsctl.tasks.cli import get_task_by_id, set_task_status

    from tests.test_auto_memory import _run_one_cycle

    cfg = replace(_config(project_tree, cycles=1), strict_handover=True)
    _run_one_cycle(
        project_tree,
        cfg,
        on_update=lambda _p: set_task_status(project_tree, "8", "done"),
    )
    assert get_task_by_id(project_tree, "8").task.status == "done"


# --- parse/analyze error taxonomy ----------------------------------------------


def test_truncated_json_is_parse_prd_error():
    with pytest.raises(ParsePrdError, match="truncated"):
        extract_json_text('Here you go: {"tasks": [{"id": 1, "title": "x"')


def test_self_dependency_rejected():
    payload = json.dumps({"tasks": [{**_task(1), "dependencies": ["1"]}]})
    with pytest.raises(ParsePrdError, match="depends on itself"):
        parse_tasks_response(payload)


def test_unknown_dependency_rejected():
    payload = json.dumps({"tasks": [_task(1), {**_task(2), "dependencies": ["7"]}]})
    with pytest.raises(ParsePrdError, match="unknown task '7'"):
        parse_tasks_response(payload)


def test_valid_dependencies_accepted():
    payload = json.dumps({"tasks": [_task(1), {**_task(2), "dependencies": ["1"]}]})
    tasks = parse_tasks_response(payload)
    assert tasks[1]["dependencies"] == ["1"]


def test_analysis_missing_ids_raise_pipeline_error_not_traceback():
    response = json.dumps(
        {
            "complexityAnalysis": [
                {"taskId": 1, "taskTitle": "a", "complexityScore": 5, "reasoning": "r"},
            ]
        }
    )
    with pytest.raises(AnalyzeComplexityError, match="missing task ids: \\[2\\]"):
        parse_analysis_response(response, expected_task_ids={1, 2})


def test_merge_analysis_chunks_wraps_validation_error():
    dup = {"taskId": 1, "taskTitle": "a", "complexityScore": 5, "reasoning": "r"}
    with pytest.raises(AnalyzeComplexityError, match="duplicate"):
        merge_analysis_chunks([[dup], [dict(dup)]])
