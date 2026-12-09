"""Tests for TaskBackend protocol and factory (native only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from cyclopsctl.tasks import (
    NextTaskLookup,
    NextTaskResult,
    TaskBackend,
    TaskBackendConfig,
    TaskShowDetail,
    get_task_backend,
    normalize_task_backend,
    resolve_task_backend,
)
from cyclopsctl.tasks.backend import (
    DEFAULT_TASK_BACKEND,
    TASK_BACKEND_PROTOCOL_METHODS,
    TaskBackendError,
    backend_satisfies_protocol,
    detect_task_backend_from_storage,
    task_backend_explicitly_configured,
    task_backend_fallback_notice,
)
from cyclopsctl.tasks.native_backend import NativeTaskBackend
from cyclopsctl.tasks.types import (
    NextTaskLookup as TypesNextTaskLookup,
    NextTaskResult as TypesNextTaskResult,
    TaskShowDetail as TypesTaskShowDetail,
)


def test_shared_dataclasses_import_from_tasks_package():
    assert NextTaskResult is TypesNextTaskResult
    assert TaskShowDetail is TypesTaskShowDetail
    assert NextTaskLookup is TypesNextTaskLookup


def test_normalize_task_backend_accepts_native():
    assert normalize_task_backend("native") == "native"
    assert normalize_task_backend("Native") == "native"


def test_normalize_task_backend_rejects_unknown_value():
    with pytest.raises(TaskBackendError, match="task-backend"):
        normalize_task_backend("external")
    with pytest.raises(TaskBackendError, match="task-backend"):
        normalize_task_backend("sqlite")


def test_resolve_task_backend_defaults_to_native_and_validates_explicit_values():
    from cyclopsctl.tasks.backend import TaskBackendError

    assert resolve_task_backend({}, {}) == DEFAULT_TASK_BACKEND
    assert resolve_task_backend({"task_backend": "native"}, {}) == "native"
    assert resolve_task_backend({}, {"tasks": {"backend": "NATIVE"}}) == "native"
    # Unknown values fail loudly instead of being silently coerced.
    with pytest.raises(TaskBackendError, match="task-backend must be one of"):
        resolve_task_backend({"task_backend": "legacy"}, {})
    with pytest.raises(TaskBackendError):
        resolve_task_backend({}, {"tasks": {"backend": "legacy"}})


def test_get_task_backend_returns_native_implementation():
    backend = get_task_backend(TaskBackendConfig())
    assert isinstance(backend, NativeTaskBackend)


def test_backend_contract_exposes_required_methods():
    backend = get_task_backend(TaskBackendConfig())
    assert backend_satisfies_protocol(backend)
    for method_name in TASK_BACKEND_PROTOCOL_METHODS:
        assert hasattr(backend, method_name)
        assert callable(getattr(backend, method_name))


def test_backend_satisfies_runtime_protocol():
    backend = get_task_backend(TaskBackendConfig())
    assert isinstance(backend, TaskBackend)


def test_native_backend_init_installs_orchestrator_rules(tmp_path):
    root = tmp_path / "project"
    root.mkdir()

    NativeTaskBackend().init_project(root, rules=("cursor",))

    orchestrator_rule = (
        root / ".cursor" / "rules" / "cyclopsctl" / "agent-workflow.mdc"
    )
    assert orchestrator_rule.is_file()
    rule_text = orchestrator_rule.read_text(encoding="utf-8")
    assert "cyclopsctl tasks set-status" in rule_text


def test_native_backend_complexity_report_path(tmp_path):
    backend = NativeTaskBackend()
    report = backend.complexity_report_path(tmp_path)
    assert report == (tmp_path / ".cyclopsctl/reports/complexity-report.json").resolve()


def test_task_backend_explicitly_configured_detects_cli_and_file_keys():
    assert task_backend_explicitly_configured({"task_backend": "native"}, {}) is True
    assert task_backend_explicitly_configured(
        {},
        {"tasks": {"backend": "legacy"}},
    ) is True
    assert task_backend_explicitly_configured({}, {"task_backend": "native"}) is True
    assert task_backend_explicitly_configured({}, {}) is False


def test_detect_task_backend_from_storage_always_native(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    assert detect_task_backend_from_storage(root) == DEFAULT_TASK_BACKEND


def test_task_backend_fallback_notice_always_none(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    assert (
        task_backend_fallback_notice(root, "native", explicitly_configured=False)
        is None
    )


_TOPIC_BODY_MARKER = "CLOUD_TOPIC_BODY_UNIQUE_MARKER_XYZ"
_DO_NOT_OPEN = (
    "Do not open `ai-context.md` or the topic files; they are already included above."
)


def _write_cloud_topic(tmp_path: Path, topic_id: str, body: str) -> None:
    topics = tmp_path / "ai-context" / "topics"
    topics.mkdir(parents=True, exist_ok=True)
    topics.joinpath(f"{topic_id}.md").write_text(
        "---\n"
        f"id: {topic_id}\n"
        f"description: {topic_id} topic\n"
        "paths: src/cyclopsctl/desk.py\n"
        "---\n"
        f"{body}",
        encoding="utf-8",
    )


def test_cloud_brief_prepends_policy_topics_and_facts(tmp_path: Path) -> None:
    from cyclopsctl.cloud_executor import CloudPaths, build_brief
    from cyclopsctl.prompt import AI_CONTEXT_SECTION_HEADER, ATTACHED_TOPICS_SECTION_HEADER
    from cyclopsctl.tasks.backend import CLOUD_BRIEF_DO_NOT_OPEN_FILES, CloudBriefInjection
    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks

    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    ai_path = root / "ai-context.md"
    ai_path.write_text(
        "## Rules (DO NOT UPDATE)\n\n"
        "Follow conventions.\n",
        encoding="utf-8",
    )
    _write_cloud_topic(tmp_path / "repo", "desk", _TOPIC_BODY_MARKER)
    task: dict[str, Any] = {
        "id": 12,
        "title": "Cloud inject",
        "description": "Desc",
        "details": "Details",
        "paths": ["src/cyclopsctl/desk.py"],
        "testStrategy": "Report outcome",
        "dependencies": [],
        "status": "pending",
    }
    ensure_native_layout(root)
    save_tag_tasks(root / ".cyclopsctl/tasks/tasks.json", [task], tag=tag)
    from cyclopsctl.tasks.store import TaskStore

    store = TaskStore(root)
    paths = CloudPaths(project_root=root, tag=tag)
    injection = CloudBriefInjection(ai_context_path=ai_path)
    brief = build_brief(task, store, paths, brief_injection=injection)

    assert brief.startswith(f"{AI_CONTEXT_SECTION_HEADER}\n")
    assert ATTACHED_TOPICS_SECTION_HEADER in brief
    assert _TOPIC_BODY_MARKER in brief
    assert CLOUD_BRIEF_DO_NOT_OPEN_FILES == _DO_NOT_OPEN
    assert _DO_NOT_OPEN in brief
    assert "# Cloud inject" in brief
    assert brief.count(_TOPIC_BODY_MARKER) == 1
    reloaded = store.load_tag_tasks(tag)
    assert reloaded[0].get("topics") == ["desk"]


def test_cloud_brief_resolve_topics_mock_stores_ids(tmp_path: Path) -> None:
    from cyclopsctl.cloud_executor import CloudPaths, build_brief
    from cyclopsctl.tasks.backend import CloudBriefInjection
    from cyclopsctl.tasks.store import ensure_native_layout, save_tag_tasks, TaskStore

    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    ai_path = root / "ai-context.md"
    ai_path.write_text("# Rules\n\nPolicy line.\n", encoding="utf-8")
    task: dict[str, Any] = {
        "id": 3,
        "title": "T",
        "description": "",
        "details": "",
        "paths": ["src/foo.py"],
        "dependencies": [],
        "status": "pending",
    }
    ensure_native_layout(root)
    save_tag_tasks(root / ".cyclopsctl/tasks/tasks.json", [task], tag=tag)
    store = TaskStore(root)
    paths = CloudPaths(project_root=root, tag=tag)
    injection = CloudBriefInjection(ai_context_path=ai_path)
    with patch(
        "cyclopsctl.topics.resolve_topics",
        return_value=(["mocked"], []),
    ) as resolve_mock:
        brief = build_brief(task, store, paths, brief_injection=injection)
        resolve_mock.assert_called_once()
    assert brief.startswith("# AI Context")
    assert _DO_NOT_OPEN in brief
    assert store.load_tag_tasks(tag)[0].get("topics") == ["mocked"]


def test_parse_replan_and_iteration_planner_prompts_exclude_topic_body() -> None:
    from cyclopsctl.iteration_plan import build_iteration_planner_prompt
    from cyclopsctl.phases.replan_context import render_replan_gate_prompt
    from cyclopsctl.tasks.parse_prd import render_parse_prd_prompt

    marker = _TOPIC_BODY_MARKER
    parse_prompt = render_parse_prd_prompt(prd_content="# PRD\n\nBody.\n")
    replan_prompt = render_replan_gate_prompt(
        gate_id="G0",
        verdict="pass",
        gate_log_tail="",
        operator_note=None,
        evidence_paths=(),
        finished_phase_name="phase-0",
        finished_phase_tasks="[]",
        target_phase_name="phase-1",
        target_phase_tasks="[]",
        later_phase_tasks="[]",
    )
    iteration_prompt = build_iteration_planner_prompt(
        objective_json="{}",
        measure_command="echo",
        best_json="null",
        latest_measurement_json="{}",
        score_series_json="[]",
        pre_restore_diffstat="",
        measure_log_tail="",
        task_summaries_json="[]",
        max_new_tasks=1,
    )
    for label, prompt in (
        ("parse", parse_prompt),
        ("replan", replan_prompt),
        ("iteration", iteration_prompt),
    ):
        assert marker not in prompt, f"{label} prompt must not inline topic bodies"


def test_cloud_build_create_kwargs_sets_empty_setting_sources() -> None:
    from cyclopsctl.cloud_executor import CloudConfig, CloudTaskRecord, RepoInfo, build_create_kwargs

    record = CloudTaskRecord(idempotency_key="k")
    kwargs = build_create_kwargs(
        {"id": 1, "needsRepo": False},
        "tag",
        CloudConfig(),
        record,
        None,
    )
    assert kwargs["setting_sources"] == []
