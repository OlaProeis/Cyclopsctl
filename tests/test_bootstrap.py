"""Tests for task 19: PRD bootstrap pipeline."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from cyclopsctl.bootstrap import (
    BootstrapConfig,
    BootstrapError,
    _hydrate_model_tier_from_report,
    _tech_stack_from_existing_handover,
    copy_workflow_templates,
    resolve_bootstrap_config,
    resolve_prd_path,
    run_bootstrap,
    sync_current_handover,
    write_next_handover,
)
from cyclopsctl.routing import ComplexityReport, load_complexity_report
from cyclopsctl.cli import main
from cyclopsctl.doctor import check_handover_task_id
from cyclopsctl.prompt import (
    EXTERNAL_AGENT_RESULTS_HEADING,
    EXTERNAL_AGENT_RESULTS_INTRO,
    ExternalAgentDependencyResult,
    format_model_selection,
    parse_task_id,
    render_synced_handover,
)
from cyclopsctl.tasks.cli import get_next_task, get_task_show_detail
from cyclopsctl.tasks.cloud_fields import default_result_path
from cyclopsctl.tasks.store import TaskStore, save_tag_tasks
from cyclopsctl.tasks.types import TaskShowDetail


def _sample_show_json(task_id: str = "3") -> dict:
    return {
        "task": {
            "id": task_id,
            "title": "Example bootstrap task",
            "description": "Do the thing.",
            "details": "Implement bootstrap helpers.",
            "testStrategy": "Mock subprocess calls and verify handover shape.",
            "priority": "high",
            "dependencies": ["1", "2"],
            "status": "pending",
            "complexity": 5,
        },
        "found": True,
        "storageType": "file",
    }


def _sample_next_json(task_id: str = "3") -> dict:
    return {
        "task": {
            "id": task_id,
            "title": "Example bootstrap task",
            "description": "Do the thing.",
            "status": "pending",
            "priority": "high",
            "complexity": 5,
        },
        "found": True,
        "tag": "master",
        "hasAnyTasks": True,
    }


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prd.md").write_text("# PRD: Sample Project\n\nOverview.", encoding="utf-8")
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    return root


def _sample_native_task(task_id: int = 3) -> dict:
    return {
        "id": task_id,
        "title": "Example bootstrap task",
        "description": "Do the thing.",
        "details": "Implement bootstrap helpers.",
        "testStrategy": "Mock SDK calls and verify handover shape.",
        "priority": "high",
        "dependencies": [],
        "status": "pending",
        "subtasks": [],
        "complexity": 5,
    }


def _seed_native_tasks(project_root: Path, *, task_id: int = 3) -> None:
    tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(
        tasks_path,
        [_sample_native_task(task_id)],
        tag="master",
        merge=False,
    )


def _mock_native_parse_analyze(
    monkeypatch: pytest.MonkeyPatch,
    *,
    parse_error: str | None = None,
    track_append: list[bool] | None = None,
) -> None:
    def fake_parse(
        project_root: Path,
        prd: Path,
        *,
        tag: str | None = None,
        append: bool = False,
        **_kwargs: object,
    ) -> None:
        if track_append is not None:
            track_append.append(append)
        if parse_error is not None:
            raise RuntimeError(parse_error)
        _seed_native_tasks(project_root)

    def fake_analyze(project_root: Path, *, tag: str | None = None, **_kwargs: object) -> bool:
        report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps({"complexityAnalysis": [{"taskId": 3, "complexityScore": 5}]})
            + "\n",
            encoding="utf-8",
        )
        return True

    monkeypatch.setattr(
        "cyclopsctl.tasks.parse_prd.parse_prd_with_cursor",
        fake_parse,
    )
    monkeypatch.setattr(
        "cyclopsctl.tasks.analyze.analyze_complexity_with_cursor",
        fake_analyze,
    )


def test_resolve_bootstrap_config_carries_allow_iteration(project_root: Path) -> None:
    assert (
        resolve_bootstrap_config(project_root=project_root, allow_iteration=True).allow_iteration
        is True
    )
    assert (
        resolve_bootstrap_config(project_root=project_root, allow_iteration=False).allow_iteration
        is False
    )


def test_run_bootstrap_passes_allow_iteration_to_resolver(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[bool | None] = []

    def fake_resolve(*_args: object, **kwargs: object) -> object:
        from types import SimpleNamespace

        captured.append(kwargs.get("allow_iteration"))  # type: ignore[arg-type]
        return SimpleNamespace(allow_phases=False, mark_cloud=False, allow_iteration=False)

    _mock_native_parse_analyze(monkeypatch)
    monkeypatch.setattr(
        "cyclopsctl.prd_capabilities.resolve_prd_capabilities",
        fake_resolve,
    )
    run_bootstrap(resolve_bootstrap_config(project_root=project_root, allow_iteration=True))
    assert captured == [True]


def test_run_bootstrap_passes_allow_iteration_into_parse(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    seen: dict[str, bool] = {}

    def fake_parse(*_args: object, **kwargs: object) -> None:
        config = kwargs["config"]
        seen["allow"] = bool(getattr(config, "allow_iteration", False))
        _seed_native_tasks(project_root)

    def fake_resolve(*_args: object, **_kwargs: object) -> object:
        return SimpleNamespace(allow_phases=False, mark_cloud=False, allow_iteration=True)

    _mock_native_parse_analyze(monkeypatch)
    monkeypatch.setattr("cyclopsctl.tasks.parse_prd.parse_prd_with_cursor", fake_parse)
    monkeypatch.setattr("cyclopsctl.prd_capabilities.resolve_prd_capabilities", fake_resolve)
    run_bootstrap(resolve_bootstrap_config(project_root=project_root, allow_iteration=True))
    assert seen["allow"] is True


def test_resolve_prd_path_missing_raises(project_root: Path):
    config = resolve_bootstrap_config(project_root=project_root, from_prd=Path("missing.md"))
    with pytest.raises(BootstrapError, match="PRD file not found"):
        resolve_prd_path(config)


def test_tech_stack_label_stays_stable_across_rewrites(tmp_path: Path):
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text(
        "- **Tech stack:** ** ** See prd.md and ai-context.md\n",
        encoding="utf-8",
    )
    value = _tech_stack_from_existing_handover(handover)
    assert value == "See prd.md and ai-context.md"
    handover.write_text(f"- **Tech stack:** {value}\n", encoding="utf-8")
    assert _tech_stack_from_existing_handover(handover) == value

    handover.write_text("- **Tech stack:** Python 3.11\n", encoding="utf-8")
    assert _tech_stack_from_existing_handover(handover) == "Python 3.11"


def _handover_task_kwargs(**overrides):
    base = dict(
        task_id="7",
        title="Sample task",
        description="Desc.",
        details="Details.",
        test_strategy="pytest",
        priority="medium",
        dependencies=("1",),
        status="pending",
        complexity=None,
    )
    base.update(overrides)
    return TaskShowDetail(**base)


def test_format_model_selection_high_tier():
    text = format_model_selection(None, model_tier="high")
    assert "high" in text
    assert "advanced" in text


def test_format_model_selection_legacy_complexity():
    expected = (
        "Complexity **5** → **Composer 2.5** (`composer-2.5`). "
        "Informational only; the cyclopsctl selects the runtime model from "
        "the complexity report when using automated runs."
    )
    assert format_model_selection(5, model_tier=None) == expected


def test_render_handover_shows_model_tier():
    task = _handover_task_kwargs(model_tier="medium", oversized=False, complexity=5)
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
    )
    assert "Model Tier" in text
    assert "medium" in text
    assert "| Complexity |" not in text


def test_render_handover_oversized_suffix():
    task = _handover_task_kwargs(model_tier="high", oversized=True)
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
    )
    assert "(oversized)" in text
    assert "| Model Tier | high (oversized) |" in text


def test_render_handover_legacy_score_only():
    task = _handover_task_kwargs(model_tier=None, complexity=7)
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
    )
    assert "| Complexity | 7 |" in text
    assert "| Model Tier |" not in text


def test_render_synced_handover_contains_required_sections():
    task = TaskShowDetail(
        task_id="7",
        title="Bootstrap wiring",
        description="Wire CLI.",
        details="Add subcommand.",
        test_strategy="pytest",
        priority="high",
        dependencies=("6",),
        status="pending",
        complexity=4,
    )
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
    )
    assert text.startswith("# Session Handover")
    assert "# Task ID: 7" in text
    assert "## Environment" in text
    assert "## Core Handover Rules" in text
    assert "## Implementation Phase — Do Only This" in text
    assert "## Current Task: 7 — Bootstrap wiring" in text
    assert "### Description" in text
    assert "### Implementation Details" in text
    assert "### Test Strategy" in text
    assert "## Verification" in text
    assert "## Model Selection" in text
    assert "Composer 2.5" in text
    assert "Context7 MCP" in text
    assert "cyclopsctl tasks" in text
    assert "### Paths" not in text


def test_render_synced_handover_lists_task_paths():
    task = TaskShowDetail(
        task_id="4",
        title="Publish tracks",
        description="Collector HTTP.",
        details="Add the service.",
        test_strategy="cargo test -p radar-collector",
        priority="high",
        dependencies=("3",),
        status="pending",
        complexity=7,
        paths=("services/radar-collector/src/lib.rs",),
    )
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Rust",
        branch="main",
    )
    assert "### Paths" in text
    assert "`services/radar-collector/src/lib.rs`" in text
    assert "sent back to that task" in text


def test_render_synced_handover_empty_queue_uses_task_id_zero():
    text = render_synced_handover(
        task=None,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
    )
    assert "# Task ID: 0" in text
    assert "## Status: Task queue complete" in text
    assert "## Current Task:" not in text


def test_render_synced_handover_includes_done_cloud_dependency_results():
    task = TaskShowDetail(
        task_id="8",
        title="Consume cloud output",
        description="Wire handover.",
        details=None,
        test_strategy="pytest",
        priority="medium",
        dependencies=("3",),
        status="pending",
        complexity=4,
    )
    done_cloud = (
        ExternalAgentDependencyResult(
            task_id=3,
            title="Cloud scout",
            result_path=".cyclopsctl/cloud/results/master/3.md",
        ),
    )
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
        done_cloud_dependencies=done_cloud,
    )
    assert EXTERNAL_AGENT_RESULTS_HEADING in text
    assert EXTERNAL_AGENT_RESULTS_INTRO in text
    assert "- task 3: Cloud scout - .cyclopsctl/cloud/results/master/3.md" in text
    assert parse_task_id(text, required=True) == 8


def test_render_synced_handover_omits_external_agents_without_cloud_done_dep():
    task = TaskShowDetail(
        task_id="7",
        title="Bootstrap wiring",
        description="Wire CLI.",
        details="Add subcommand.",
        test_strategy="pytest",
        priority="high",
        dependencies=("6",),
        status="pending",
        complexity=4,
    )
    text = render_synced_handover(
        task=task,
        project_name="Sample Project",
        project_root=Path("G:/repo"),
        tech_stack="Python 3.10+",
        branch="main",
    )
    assert EXTERNAL_AGENT_RESULTS_HEADING not in text
    assert "## Test & Resource Budget" in text


def _seed_handover_queue(root: Path, tasks: list[dict], *, tag: str = "master") -> None:
    store = TaskStore(root)
    store.ensure_native_layout()
    store.save_tag_tasks(tasks, tag=tag)


def test_write_next_handover_renders_external_agent_dependency_results(tmp_path: Path):
    custom_path = ".cyclopsctl/cloud/results/master/3-custom.md"
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": 3,
                "title": "Cloud scout",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": [],
                "status": "done",
                "executor": "cloud",
                "executorReason": "needs cloud",
                "resultPath": custom_path,
            },
            {
                "id": 8,
                "title": "Local consumer",
                "description": "Use scout output.",
                "details": "",
                "testStrategy": "pytest",
                "priority": "medium",
                "dependencies": ["3"],
                "status": "pending",
            },
        ],
    )
    (tmp_path / ".cyclopsctl" / "reports").mkdir(parents=True, exist_ok=True)
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text("# Task ID: 1\n", encoding="utf-8")

    text, task_id = write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag="master",
        get_next_task_fn=get_next_task,
        show_task_fn=get_task_show_detail,
    )
    assert task_id == 8
    assert EXTERNAL_AGENT_RESULTS_HEADING in text
    assert f"- task 3: Cloud scout - {custom_path}" in text
    handover.write_text(text, encoding="utf-8")
    assert check_handover_task_id(handover).passed is True


def test_write_next_handover_omits_external_agents_for_pending_cloud_dep(tmp_path: Path):
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": 1,
                "title": "Local prep",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": [],
                "status": "done",
            },
            {
                "id": 2,
                "title": "Local next",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": ["1"],
                "status": "pending",
            },
            {
                "id": 3,
                "title": "Cloud scout",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": [],
                "status": "pending",
                "executor": "cloud",
                "executorReason": "needs cloud",
            },
            {
                "id": 4,
                "title": "After cloud",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": ["2", "3"],
                "status": "pending",
            },
        ],
    )
    (tmp_path / ".cyclopsctl" / "reports").mkdir(parents=True, exist_ok=True)
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text("# Task ID: 1\n", encoding="utf-8")

    text, task_id = write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag="master",
        get_next_task_fn=get_next_task,
        show_task_fn=get_task_show_detail,
    )
    assert task_id == 2
    assert EXTERNAL_AGENT_RESULTS_HEADING not in text


def test_write_next_handover_default_result_path_for_done_cloud_dep(tmp_path: Path):
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": 5,
                "title": "Cloud only",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": [],
                "status": "done",
                "executor": "cloud",
                "executorReason": "needs cloud",
            },
            {
                "id": 6,
                "title": "Follow-up",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": ["5"],
                "status": "pending",
            },
        ],
    )
    (tmp_path / ".cyclopsctl" / "reports").mkdir(parents=True, exist_ok=True)
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text("# Task ID: 1\n", encoding="utf-8")
    expected = default_result_path("master", 5)

    text, task_id = write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag="master",
        get_next_task_fn=get_next_task,
        show_task_fn=get_task_show_detail,
    )
    assert task_id == 6
    assert f"- task 5: Cloud only - {expected}" in text


def test_run_bootstrap_full_pipeline_native_backend(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_native_parse_analyze(monkeypatch)
    config = resolve_bootstrap_config(project_root=project_root)
    result = run_bootstrap(config)

    assert result.task_id == 3
    handover = result.handover_path.read_text(encoding="utf-8")
    assert parse_task_id(handover) == 3
    assert "# Task ID: 3" in handover
    assert "Example bootstrap task" in handover
    assert (project_root / ".cyclopsctl" / "tasks" / "tasks.json").is_file()


def test_run_bootstrap_skip_analyze(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    analyzed: list[bool] = []

    def fake_analyze(project_root: Path, *, tag: str | None = None, **_kwargs: object) -> bool:
        analyzed.append(True)
        return True

    _mock_native_parse_analyze(monkeypatch)
    monkeypatch.setattr(
        "cyclopsctl.tasks.analyze.analyze_complexity_with_cursor",
        fake_analyze,
    )
    config = resolve_bootstrap_config(project_root=project_root, skip_analyze=True)
    run_bootstrap(config)

    assert analyzed == []


def test_run_bootstrap_sync_handover_only_skips_parse_and_analyze(project_root: Path):
    _seed_native_tasks(project_root)
    config = resolve_bootstrap_config(project_root=project_root, sync_handover_only=True)
    result = run_bootstrap(config)

    assert result.task_id == 3


def test_run_bootstrap_runs_native_init_when_storage_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    root = tmp_path / "greenfield"
    root.mkdir()
    (root / "prd.md").write_text("# PRD: Greenfield\n", encoding="utf-8")
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    _mock_native_parse_analyze(monkeypatch)

    config = resolve_bootstrap_config(project_root=root)
    assert not (root / ".cyclopsctl" / "tasks").exists()
    run_bootstrap(config)
    assert (root / ".cyclopsctl" / "tasks" / "tasks.json").is_file()


def test_run_bootstrap_parse_failure_surfaces_clear_error(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_native_parse_analyze(monkeypatch, parse_error="parse-prd failed: invalid PRD")
    config = resolve_bootstrap_config(project_root=project_root)
    with pytest.raises(BootstrapError, match="parse-prd failed"):
        run_bootstrap(config)


def test_run_bootstrap_append_flag_propagates(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    append_flags: list[bool] = []
    _mock_native_parse_analyze(monkeypatch, track_append=append_flags)
    config = resolve_bootstrap_config(project_root=project_root, append=True)
    run_bootstrap(config)

    assert append_flags == [True]


def test_run_bootstrap_with_workflow_copies_missing_templates(project_root: Path):
    _seed_native_tasks(project_root)
    config = resolve_bootstrap_config(
        project_root=project_root,
        sync_handover_only=True,
        with_workflow=True,
    )
    result = run_bootstrap(config)

    ai_context = (project_root / "ai-context.md").read_text(encoding="utf-8")
    assert (project_root / "update-handover-prompt.md").is_file()
    assert (project_root / "docs" / "index.md").is_file()
    assert "Sample Project - AI Context" in ai_context
    assert "python -m pytest" in ai_context
    assert result.copied_templates == (
        "ai-context.md",
        "update-handover-prompt.md",
        "docs/index.md",
    )


def test_copy_workflow_templates_is_idempotent(project_root: Path):
    first = copy_workflow_templates(project_root)
    second = copy_workflow_templates(project_root)
    assert first == (
        "ai-context.md",
        "update-handover-prompt.md",
        "docs/index.md",
    )
    assert second == ()


def test_cli_bootstrap_missing_prd_exits_nonzero(project_root: Path, capsys):
    (project_root / "prd.md").unlink()
    code = main(
        [
            "bootstrap",
            "--project-root",
            str(project_root),
        ]
    )
    assert code != 0
    err = capsys.readouterr().err
    assert "PRD file not found" in err


def test_cli_bootstrap_help_exits_zero():
    assert main(["bootstrap", "--help"]) == 0


def _capture_handover_task(monkeypatch: pytest.MonkeyPatch) -> list[TaskShowDetail | None]:
    captured: list[TaskShowDetail | None] = []
    original = render_synced_handover

    def _recording_render(*, task, **kwargs):
        captured.append(task)
        return original(task=task, **kwargs)

    monkeypatch.setattr("cyclopsctl.bootstrap.render_synced_handover", _recording_render)
    return captured


def test_bootstrap_hydrates_model_tier_from_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = 9
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": task_id,
                "title": "Hydrate tier",
                "description": "Desc.",
                "details": "",
                "testStrategy": "pytest",
                "priority": "medium",
                "dependencies": [],
                "status": "pending",
            },
        ],
    )
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps(
            {
                "complexityAnalysis": [
                    {"taskId": task_id, "modelTier": "high", "complexityScore": 5},
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text("# Task ID: 1\n", encoding="utf-8")
    captured = _capture_handover_task(monkeypatch)

    write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag="master",
        get_next_task_fn=get_next_task,
        show_task_fn=get_task_show_detail,
    )
    assert captured
    assert captured[0] is not None
    assert captured[0].model_tier == "high"


def test_bootstrap_respects_existing_model_tier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = 10
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": task_id,
                "title": "Keep tier",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": [],
                "status": "pending",
                "modelTier": "low",
            },
        ],
    )
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps(
            {"complexityAnalysis": [{"taskId": task_id, "modelTier": "high"}]},
        )
        + "\n",
        encoding="utf-8",
    )
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text("# Task ID: 1\n", encoding="utf-8")
    captured = _capture_handover_task(monkeypatch)

    write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag="master",
        get_next_task_fn=get_next_task,
        show_task_fn=get_task_show_detail,
    )
    assert captured[0] is not None
    assert captured[0].model_tier == "low"


def test_bootstrap_no_report_graceful(tmp_path: Path) -> None:
    task_id = 11
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": task_id,
                "title": "No report",
                "description": "",
                "details": "",
                "testStrategy": "",
                "priority": "medium",
                "dependencies": [],
                "status": "pending",
            },
        ],
    )
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text("# Task ID: 1\n", encoding="utf-8")

    detail = get_task_show_detail(tmp_path, str(task_id), tag="master")
    empty_report = load_complexity_report(report)
    hydrated = _hydrate_model_tier_from_report(detail, empty_report)
    assert hydrated.model_tier is None

    _, synced_id = sync_current_handover(
        resolve_bootstrap_config(
            project_root=tmp_path,
            sync_handover_only=True,
            complexity_report=report,
        ),
    )
    assert synced_id == task_id


def test_hydrate_model_tier_sets_oversized_from_report() -> None:
    task = _handover_task_kwargs(model_tier=None, oversized=False)
    report = ComplexityReport(
        scores={7: 5},
        tiers={7: "high"},
        oversized={7: True},
    )
    hydrated = _hydrate_model_tier_from_report(task, report)
    assert hydrated.model_tier == "high"
    assert hydrated.oversized is True


def test_sync_current_handover_detects_rust_cargo_test_command(tmp_path: Path) -> None:
    _seed_handover_queue(
        tmp_path,
        [
            {
                "id": 1,
                "title": "Scaffold Cargo crate",
                "description": "Create Cargo.toml",
                "details": "",
                "testStrategy": "Run cargo test",
                "priority": "high",
                "dependencies": [],
                "status": "pending",
                "modelTier": "low",
            },
        ],
    )
    (tmp_path / "prd.md").write_text(
        "# PrintManager\n\n## Testing\n\nRun `cargo test` for all unit tests.\n",
        encoding="utf-8",
    )
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"

    handover_text, synced_id = sync_current_handover(
        resolve_bootstrap_config(
            project_root=tmp_path,
            sync_handover_only=True,
            complexity_report=report,
        ),
    )
    assert synced_id == 1
    assert "```bash\ncargo test\n```" in handover_text
    assert "python -m pytest" not in handover_text
