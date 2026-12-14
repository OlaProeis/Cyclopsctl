"""Tests for task 4: idempotent project setup assessment."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cyclopsctl.project_setup import (
    LAST_PARSED_PRD_REL,
    PRD_CHANGED_MESSAGE,
    NewTagPipelineConfig,
    NewTagPipelineState,
    ProjectSetupError,
    backfill_last_parsed_prd_if_missing,
    format_ready_message,
    load_last_parsed_prd,
    prd_changed_with_existing_tasks,
    repo_has_existing_content,
    resolve_project_setup_config,
    run_new_tag_pipeline,
    run_project_setup,
    scaffold_project_for_desk,
    sha256_file,
    tasks_exist_in_tag,
    write_last_parsed_prd,
)
from cyclopsctl.prompt import render_synced_handover
from cyclopsctl.tasks.types import TaskShowDetail
from cyclopsctl.tasks.store import save_tag_tasks, set_current_tag
from cyclopsctl.upgrade import CURRENT_LAYOUT_VERSION, PROJECT_METADATA_REL
from cyclopsctl.workflow_gen import (
    install_cyclopsctl_cursor_rules,
    install_cyclopsctl_skill,
)


def _sample_task(task_id: int = 1) -> dict:
    return {
        "id": task_id,
        "title": "First setup task",
        "description": "Do the thing.",
        "details": "Implement setup helpers.",
        "testStrategy": "Mock SDK calls and verify setup shape.",
        "priority": "high",
        "dependencies": [],
        "status": "pending",
        "subtasks": [],
        "complexity": 5,
    }


def _mock_native_parse_analyze(
    monkeypatch: pytest.MonkeyPatch,
    *,
    parse_error: str | None = None,
) -> None:
    def fake_parse(
        project_root: Path,
        prd: Path,
        *,
        tag: str | None = None,
        append: bool = False,
        **_kwargs: object,
    ) -> None:
        if parse_error is not None:
            raise RuntimeError(parse_error)
        tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
        tasks_path.parent.mkdir(parents=True, exist_ok=True)
        save_tag_tasks(
            tasks_path,
            [_sample_task()],
            tag=tag or "master",
            merge=append,
        )

    def fake_analyze(project_root: Path, *, tag: str | None = None, **_kwargs: object) -> bool:
        report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps({"complexityAnalysis": [{"taskId": 1, "complexityScore": 5}]})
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


@pytest.fixture
def greenfield_root(tmp_path: Path) -> Path:
    root = tmp_path / "greenfield"
    root.mkdir()
    (root / "prd.md").write_text(
        "# PRD: Greenfield Project\n\n## Tech stack\n\nPython 3.10+",
        encoding="utf-8",
    )
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    return root.resolve()


def _write_native_tasks_json(root: Path, *, task_ids: tuple[int, ...] = (1, 2)) -> None:
    tasks_path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    save_tag_tasks(
        tasks_path,
        [_sample_task(task_id) for task_id in task_ids],
        tag="master",
        merge=False,
    )


def _write_synced_handover(root: Path, *, task_id: int = 1) -> None:
    task = TaskShowDetail(
        task_id=str(task_id),
        title="First setup task",
        description="Do the thing.",
        details="Implement setup helpers.",
        test_strategy="pytest",
        priority="high",
        dependencies=(),
        status="pending",
        complexity=5,
    )
    text = render_synced_handover(
        task=task,
        project_name="Greenfield Project",
        project_root=root,
        tech_stack="Python 3.10+",
        branch="master",
    )
    (root / "current-handover-prompt.md").write_text(text, encoding="utf-8")


def _write_healthy_project(root: Path) -> None:
    (root / "cyclopsctl.toml").write_text(
        'project_root = "./"\ncycles = 5\n',
        encoding="utf-8",
    )
    (root / ".gitignore").write_text(
        "cyclopsctl.toml\n.cyclopsctl/\n.env\n",
        encoding="utf-8",
    )
    _write_native_tasks_json(root)
    set_current_tag(root / ".cyclopsctl" / "tasks" / "state.json", "master")
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps({"complexityAnalysis": [{"taskId": 1, "complexityScore": 5}]}) + "\n",
        encoding="utf-8",
    )
    _write_synced_handover(root)
    (root / "ai-context.md").write_text("# AI Context\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text(
        "# Update Handover Instructions\n",
        encoding="utf-8",
    )
    (root / "prd.example.md").write_text("# Example PRD\n", encoding="utf-8")
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs" / "index.md").write_text("# Docs Index\n", encoding="utf-8")
    write_last_parsed_prd(root, root / "prd.md", tag="master")
    install_cyclopsctl_cursor_rules(root, project_root_value=str(root.resolve()))
    install_cyclopsctl_skill(root, project_root_value=str(root.resolve()))


def test_resolve_project_setup_config_requires_directory(tmp_path: Path):
    missing = tmp_path / "missing"
    with pytest.raises(ProjectSetupError, match="not a directory"):
        resolve_project_setup_config(project_root=missing)


def test_missing_prd_scaffolds_without_a_queue(greenfield_root: Path, capsys):
    (greenfield_root / "prd.md").unlink()
    config = resolve_project_setup_config(project_root=greenfield_root)

    result = run_project_setup(config)

    assert result.parsed_prd is False
    assert "parse-prd" not in result.repairs
    assert (greenfield_root / "cyclopsctl.toml").is_file()
    assert not (greenfield_root / LAST_PARSED_PRD_REL).exists()
    captured = capsys.readouterr()
    assert "No PRD" in captured.err
    assert "no tasks yet" in captured.err or "No PRD was parsed" in format_ready_message(result)


def test_missing_env_fails_without_fix(greenfield_root: Path):
    (greenfield_root / ".env").unlink()
    config = resolve_project_setup_config(project_root=greenfield_root)

    with pytest.raises(ProjectSetupError, match="CURSOR_API_KEY is not set"):
        run_project_setup(config, env={})


def test_missing_env_fix_writes_stub(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (greenfield_root / ".env").unlink()
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        fix_env=True,
        assume_yes=True,
    )
    _mock_native_parse_analyze(monkeypatch)

    result = run_project_setup(config, env={})

    assert (greenfield_root / ".env").is_file()
    env_text = (greenfield_root / ".env").read_text(encoding="utf-8")
    assert "CURSOR_API_KEY=" in env_text
    assert "parse-prd" in result.repairs


def test_native_init_does_not_require_extra_api_keys(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
    _mock_native_parse_analyze(monkeypatch)
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        assume_yes=True,
    )

    result = run_project_setup(config, env={})

    assert result.parsed_prd is True
    assert "parse-prd" in result.repairs


def test_fresh_repo_runs_full_setup_pipeline(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_native_parse_analyze(monkeypatch)
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        assume_yes=True,
    )

    result = run_project_setup(config)

    assert result.parsed_prd is True
    assert result.already_ready is False
    assert "cyclopsctl.toml" in result.repairs
    assert ".gitignore" in result.repairs
    assert "native tasks init" in result.repairs
    assert "cyclopsctl rules" in result.repairs
    assert "cyclopsctl skill" in result.repairs
    assert "parse-prd" in result.repairs
    assert "analyze-complexity" in result.repairs
    assert "handover sync" in result.repairs
    assert (greenfield_root / "cyclopsctl.toml").is_file()
    assert 'advanced_model = "neon"' in (
        greenfield_root / "cyclopsctl.toml"
    ).read_text(encoding="utf-8")
    assert (greenfield_root / "ai-context.md").is_file()
    assert (greenfield_root / "current-handover-prompt.md").is_file()
    assert "# Task ID: 1" in (
        greenfield_root / "current-handover-prompt.md"
    ).read_text(encoding="utf-8")

    last_parsed = greenfield_root / LAST_PARSED_PRD_REL
    assert last_parsed.is_file()
    state = load_last_parsed_prd(greenfield_root)
    assert state is not None
    assert state.path == "prd.md"
    assert state.tag == "master"
    assert state.sha256 == sha256_file(greenfield_root / "prd.md")
    assert state.parsed_at
    assert (greenfield_root / ".cyclopsctl" / "tasks" / "tasks.json").is_file()

    update_handover = (
        greenfield_root / "update-handover-prompt.md"
    ).read_text(encoding="utf-8")
    ai_context = (greenfield_root / "ai-context.md").read_text(encoding="utf-8")
    assert "Cyclopsctl owns status and commits" in update_handover
    assert "cyclopsctl tasks" in ai_context
    assert (
        greenfield_root / ".cursor" / "rules" / "cyclopsctl" / "agent-workflow.mdc"
    ).is_file()


def test_partially_initialized_repo_repairs_missing_pieces(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    (greenfield_root / ".cyclopsctl" / "tasks").mkdir(parents=True)
    _mock_native_parse_analyze(monkeypatch)
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        assume_yes=True,
    )

    result = run_project_setup(config)

    assert result.already_ready is False
    assert "cyclopsctl.toml" in result.repairs
    assert "parse-prd" in result.repairs
    assert "native tasks init" not in result.repairs


def test_healthy_repo_is_idempotent(greenfield_root: Path):
    _write_healthy_project(greenfield_root)
    config = resolve_project_setup_config(project_root=greenfield_root)

    result = run_project_setup(config)

    assert result.already_ready is True
    assert result.repairs == ()
    assert result.parsed_prd is False
    assert "advanced_model" not in (
        greenfield_root / "cyclopsctl.toml"
    ).read_text(encoding="utf-8")
    assert (greenfield_root / LAST_PARSED_PRD_REL).is_file()


def test_refresh_workflow_updates_only_stale_files(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _write_healthy_project(greenfield_root)
    custom_ai = "# Custom AI\n\n## Implementation Phase Rules\n## Update Phase Rules\n"
    custom_ai += "cyclopsctl tasks list pending\n"
    (greenfield_root / "ai-context.md").write_text(custom_ai, encoding="utf-8")
    (greenfield_root / "update-handover-prompt.md").write_text(
        "Mark tasks done manually.\n",
        encoding="utf-8",
    )

    config = resolve_project_setup_config(
        project_root=greenfield_root,
        refresh_workflow=True,
    )
    result = run_project_setup(config)

    assert (greenfield_root / "ai-context.md").read_text(encoding="utf-8") == custom_ai
    refreshed_update = (
        greenfield_root / "update-handover-prompt.md"
    ).read_text(encoding="utf-8")
    assert "Cyclopsctl owns status and commits" in refreshed_update
    assert any(
        repair.startswith("workflow refresh: update-handover-prompt.md")
        for repair in result.repairs
    )
    captured = capsys.readouterr()
    assert "Workflow refresh updated: update-handover-prompt.md" in captured.err
    assert "Workflow refresh skipped (not stale): ai-context.md" in captured.err


def test_mature_repo_without_last_parsed_backfills_on_init(greenfield_root: Path):
    _write_healthy_project(greenfield_root)
    (greenfield_root / LAST_PARSED_PRD_REL).unlink()
    config = resolve_project_setup_config(project_root=greenfield_root)

    result = run_project_setup(config)

    assert "last-parsed-prd" in result.repairs
    state = load_last_parsed_prd(greenfield_root)
    assert state is not None
    assert state.tag == "master"
    assert state.sha256 == sha256_file(greenfield_root / "prd.md")


def test_backfill_prefers_native_current_tag(greenfield_root: Path):
    _write_healthy_project(greenfield_root)
    (greenfield_root / LAST_PARSED_PRD_REL).unlink()
    tasks_path = greenfield_root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks_path.write_text(
        json.dumps(
            {
                "master": {"tasks": []},
                "phase-5": {
                    "tasks": [
                        {
                            "id": 1,
                            "title": "Phase task",
                            "status": "pending",
                            "priority": "high",
                            "dependencies": [],
                            "subtasks": [],
                        }
                    ]
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    set_current_tag(greenfield_root / ".cyclopsctl" / "tasks" / "state.json", "phase-5")

    assert backfill_last_parsed_prd_if_missing(
        greenfield_root,
        greenfield_root / "prd.md",
    )

    state = load_last_parsed_prd(greenfield_root)
    assert state is not None
    assert state.tag == "phase-5"


def test_changed_prd_with_existing_tasks_refuses_reparse(greenfield_root: Path):
    _write_healthy_project(greenfield_root)
    (greenfield_root / "prd.md").write_text("# PRD: Updated scope\n", encoding="utf-8")
    config = resolve_project_setup_config(project_root=greenfield_root)

    with pytest.raises(ProjectSetupError, match=PRD_CHANGED_MESSAGE):
        run_project_setup(config)

    assert prd_changed_with_existing_tasks(greenfield_root, greenfield_root / "prd.md")


def test_last_parsed_written_only_after_successful_parse(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_native_parse_analyze(monkeypatch, parse_error="parse-prd failed")
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        assume_yes=True,
    )

    with pytest.raises(ProjectSetupError, match="parse-prd failed"):
        run_project_setup(config)

    assert not (greenfield_root / LAST_PARSED_PRD_REL).exists()


def test_tasks_exist_in_tag_reads_tasks_json(greenfield_root: Path):
    assert tasks_exist_in_tag(greenfield_root) is False
    _write_native_tasks_json(greenfield_root, task_ids=(3,))
    assert tasks_exist_in_tag(greenfield_root) is True


@pytest.fixture
def brownfield_attach_root(tmp_path: Path) -> Path:
    root = tmp_path / "brownfield-attach"
    root.mkdir()
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    _write_native_tasks_json(root)
    set_current_tag(root / ".cyclopsctl" / "tasks" / "state.json", "master")
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        json.dumps({"complexityAnalysis": [{"taskId": 1, "complexityScore": 5}]}) + "\n",
        encoding="utf-8",
    )
    return root.resolve()


def test_attach_mode_uses_readme_context_source(
    brownfield_attach_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    workflow_fixtures = (
        Path(__file__).resolve().parent / "fixtures" / "workflow_gen"
    )
    shutil.copy(workflow_fixtures / "python-readme.md", brownfield_attach_root / "README.md")
    (brownfield_attach_root / "pyproject.toml").write_text(
        "[project]\nname='api'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")

    config = resolve_project_setup_config(project_root=brownfield_attach_root)
    run_project_setup(config, stdin_is_tty=True)

    ai_context = (brownfield_attach_root / "ai-context.md").read_text(encoding="utf-8")
    assert "Python API Service - AI Context" in ai_context
    assert "The full `python -m pytest` is run by cyclopsctl" in ai_context
    assert "See prd.md" not in ai_context.split("## Tech Stack", 1)[1].split("##", 1)[0]

    captured = capsys.readouterr()
    assert "Workflow context source: README.md" in captured.err


def test_attach_mode_confirm_yes_repairs_without_parse(
    brownfield_attach_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    parse_calls: list[str] = []

    def track_parse(*_args, **_kwargs) -> None:
        parse_calls.append("parse")

    monkeypatch.setattr(
        "cyclopsctl.tasks.parse_prd.parse_prd_with_cursor",
        track_parse,
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")

    config = resolve_project_setup_config(project_root=brownfield_attach_root)
    result = run_project_setup(config, stdin_is_tty=True)

    assert parse_calls == []
    assert "parse-prd" not in result.repairs
    assert "handover sync" in result.repairs
    assert "cyclopsctl.toml" in result.repairs
    assert result.attach_mode is True
    assert not (brownfield_attach_root / LAST_PARSED_PRD_REL).exists()
    handover = (brownfield_attach_root / "current-handover-prompt.md").read_text(
        encoding="utf-8"
    )
    assert "# Task ID: 1" in handover
    captured = capsys.readouterr()
    assert "Brownfield attach mode" in captured.err
    assert "PRD file not found" in captured.err
    assert "Workflow context source: repository metadata" in captured.err


def test_attach_mode_preserves_customized_ai_context(
    brownfield_attach_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    custom_ai = (
        "# Custom AI\n\n## Implementation Phase Rules\n## Update Phase Rules\n"
        "cyclopsctl tasks list pending\n"
    )
    (brownfield_attach_root / "ai-context.md").write_text(custom_ai, encoding="utf-8")
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")

    config = resolve_project_setup_config(project_root=brownfield_attach_root)
    run_project_setup(config, stdin_is_tty=True)

    assert (
        brownfield_attach_root / "ai-context.md"
    ).read_text(encoding="utf-8") == custom_ai


def test_attach_mode_non_tty_requires_attach_yes(
    brownfield_attach_root: Path,
):
    config = resolve_project_setup_config(project_root=brownfield_attach_root)

    with pytest.raises(ProjectSetupError, match="--attach --yes"):
        run_project_setup(config, stdin_is_tty=False)

    assert not (brownfield_attach_root / "cyclopsctl.toml").exists()


def test_attach_mode_attach_yes_non_tty(
    brownfield_attach_root: Path,
    capsys: pytest.CaptureFixture[str],
):
    config = resolve_project_setup_config(
        project_root=brownfield_attach_root,
        attach=True,
        assume_yes=True,
    )
    result = run_project_setup(config, stdin_is_tty=False)

    assert result.attach_mode is True
    assert "handover sync" in result.repairs
    captured = capsys.readouterr()
    assert "Brownfield attach mode" in captured.err


def test_attach_mode_skipped_when_prd_present(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _write_healthy_project(greenfield_root)

    def fail_confirm(*_args, **_kwargs) -> bool:
        raise AssertionError("attach confirm must not run when PRD exists")

    monkeypatch.setattr(
        "cyclopsctl.project_setup._confirm_attach_continue",
        fail_confirm,
    )

    config = resolve_project_setup_config(project_root=greenfield_root)
    result = run_project_setup(config)

    assert result.attach_mode is False
    assert result.already_ready is True


@pytest.fixture
def prd_continue_root(tmp_path: Path) -> Path:
    root = tmp_path / "prd-continue"
    root.mkdir()
    (root / "prd.md").write_text(
        "# PRD: Existing App\n\n## Tech stack\n\nPython 3.10+",
        encoding="utf-8",
    )
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    return root.resolve()


def test_tty_decline_skips_parse_but_keeps_prd_for_workflow(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    config = resolve_project_setup_config(project_root=greenfield_root)

    result = run_project_setup(config, stdin_is_tty=True)

    assert result.parsed_prd is False
    assert "parse-prd" not in result.repairs
    assert not (greenfield_root / LAST_PARSED_PRD_REL).exists()
    assert (greenfield_root / "ai-context.md").is_file()
    assert 'advanced_model = "neon"' in (
        greenfield_root / "cyclopsctl.toml"
    ).read_text(encoding="utf-8")


def test_repo_has_existing_content_detects_src_and_readme(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    assert repo_has_existing_content(root) is False

    (root / "src").mkdir()
    assert repo_has_existing_content(root) is True

    (root / "src").rmdir()
    (root / "README.md").write_text("# App\n", encoding="utf-8")
    assert repo_has_existing_content(root) is True

    (root / "README.md").unlink()
    (root / ".git").mkdir()
    assert repo_has_existing_content(root) is True


def test_prd_continue_mode_parses_and_preserves_custom_ai_context(
    prd_continue_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    custom_ai = (
        "# Custom AI\n\n## Implementation Phase Rules\n## Update Phase Rules\n"
        "cyclopsctl tasks list pending\n"
    )
    (prd_continue_root / "ai-context.md").write_text(custom_ai, encoding="utf-8")
    _mock_native_parse_analyze(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")

    config = resolve_project_setup_config(project_root=prd_continue_root)
    result = run_project_setup(config, stdin_is_tty=True)

    assert result.continue_mode is True
    assert result.parsed_prd is True
    assert "parse-prd" in result.repairs
    assert "handover sync" in result.repairs
    assert (
        prd_continue_root / "ai-context.md"
    ).read_text(encoding="utf-8") == custom_ai
    assert "# Task ID: 1" in (
        prd_continue_root / "current-handover-prompt.md"
    ).read_text(encoding="utf-8")
    captured = capsys.readouterr()
    assert "PRD continue mode" in captured.err
    assert "Cursor SDK" in captured.err


def test_prd_continue_mode_non_tty_skips_parse(prd_continue_root: Path, capsys):
    config = resolve_project_setup_config(project_root=prd_continue_root)

    result = run_project_setup(config, stdin_is_tty=False)

    assert result.parsed_prd is False
    assert result.continue_mode is True
    assert "parse-prd" not in result.repairs
    assert (prd_continue_root / "cyclopsctl.toml").is_file()
    assert not (prd_continue_root / LAST_PARSED_PRD_REL).exists()
    captured = capsys.readouterr()
    assert "Not parsing" in captured.err


def test_prd_continue_mode_yes_non_tty(
    prd_continue_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    _mock_native_parse_analyze(monkeypatch)
    config = resolve_project_setup_config(
        project_root=prd_continue_root,
        assume_yes=True,
    )
    result = run_project_setup(config, stdin_is_tty=False)

    assert result.continue_mode is True
    assert result.parsed_prd is True
    captured = capsys.readouterr()
    assert "PRD continue mode" in captured.err


def test_prd_continue_mode_skipped_when_tasks_exist(greenfield_root: Path):
    _write_healthy_project(greenfield_root)
    config = resolve_project_setup_config(project_root=greenfield_root)
    result = run_project_setup(config)

    assert result.continue_mode is False
    assert result.already_ready is True
    assert "parse-prd" not in result.repairs


def test_missing_prd_existing_repo_scaffolds(tmp_path: Path, capsys):
    root = tmp_path / "no-prd-existing"
    root.mkdir()
    (root / "src").mkdir()
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    config = resolve_project_setup_config(project_root=root)

    result = run_project_setup(config)

    assert result.parsed_prd is False
    assert (root / "cyclopsctl.toml").is_file()
    captured = capsys.readouterr()
    assert "No PRD" in captured.err


def test_prd_continue_from_custom_prd_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    root = tmp_path / "custom-prd"
    root.mkdir()
    (root / "src").mkdir()
    (root / "docs").mkdir()
    custom_prd = root / "docs" / "product.md"
    custom_prd.write_text("# PRD: Custom Path\n", encoding="utf-8")
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    _mock_native_parse_analyze(monkeypatch)

    config = resolve_project_setup_config(
        project_root=root,
        prd_path=Path("docs/product.md"),
        assume_yes=True,
    )
    result = run_project_setup(config, stdin_is_tty=False)

    assert result.continue_mode is True
    assert result.parsed_prd is True
    state = load_last_parsed_prd(root)
    assert state is not None
    assert state.path == "docs/product.md"


def test_run_new_tag_pipeline_calls_steps_in_order(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    root = greenfield_root
    (root / "cyclopsctl.toml").write_text("cycles = 1\n", encoding="utf-8")
    prd = root / "prd.md"
    tag = "phase-2"
    handover = root / "current-handover-prompt.md"
    report = root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    ai_context = root / "ai-context.md"
    ai_context.write_text("# AI Context\n", encoding="utf-8")
    handover.write_text("# stub\n", encoding="utf-8")

    call_log: list[str] = []

    class FakeBackend:
        def add_tag(self, project_root: Path, name: str) -> None:
            call_log.append(f"add_tag:{project_root}:{name}")

        def use_tag(self, project_root: Path, name: str) -> None:
            call_log.append(f"use_tag:{project_root}:{name}")

        def parse_prd(self, project_root: Path, path: Path, **kwargs: object) -> object:
            call_log.append(
                f"parse_prd:{path}:{kwargs.get('tag')}:{kwargs.get('parse_model')}"
            )
            return None

        def analyze_complexity(self, project_root: Path, **kwargs: object) -> bool:
            call_log.append(
                f"analyze_complexity:{kwargs.get('tag')}:{kwargs.get('analyze_model')}"
            )
            return True

    def fake_resolve_settings(**kwargs: object) -> object:
        from types import SimpleNamespace

        call_log.append("resolve_bootstrap_tasks_settings")
        return SimpleNamespace(
            parse_model=kwargs.get("parse_model") or "composer-test",
            analyze_model=kwargs.get("analyze_model") or "composer-test",
            max_tasks=None,
        )

    def fake_report(*_args: object, **_kwargs: object) -> None:
        call_log.append("report_after_successful_parse")

    def fake_workflow(*_args: object, **_kwargs: object) -> object:
        from types import SimpleNamespace

        call_log.append("generate_workflow_files")
        return SimpleNamespace(generated_paths=("update-handover-prompt.md",))

    def fake_sync(*_args: object, **_kwargs: object) -> None:
        call_log.append("sync_current_handover")

    def fake_last_parsed(project_root: Path, path: Path, *, tag: str) -> None:
        call_log.append(f"write_last_parsed_prd:{path}:{tag}")

    def fake_load_env(project_root: Path) -> None:
        call_log.append(f"load_project_env:{project_root}")

    monkeypatch.setattr(
        "cyclopsctl.tasks.bootstrap_model.resolve_bootstrap_tasks_settings",
        fake_resolve_settings,
    )
    monkeypatch.setattr(
        "cyclopsctl.bootstrap.report_after_successful_parse",
        fake_report,
    )
    monkeypatch.setattr(
        "cyclopsctl.project_setup.generate_workflow_files",
        fake_workflow,
    )
    monkeypatch.setattr(
        "cyclopsctl.project_setup.sync_current_handover",
        fake_sync,
    )
    monkeypatch.setattr(
        "cyclopsctl.project_setup.write_last_parsed_prd",
        fake_last_parsed,
    )
    monkeypatch.setattr(
        "cyclopsctl.project_setup.load_project_env",
        fake_load_env,
    )

    config = NewTagPipelineConfig(
        current_handover=handover,
        complexity_report=report,
        ai_context=ai_context,
        parse_model="parse-model",
        analyze_model="analyze-model",
        backend=FakeBackend(),
        stdin_is_tty=False,
        assume_yes=True,
    )
    state = NewTagPipelineState(create_tag=True)

    run_new_tag_pipeline(
        root,
        prd,
        tag,
        "bootstrap-x",
        config,
        state,
    )

    assert state.steps == [
        "add-tag",
        "use-tag",
        "parse-prd",
        "analyze-complexity",
        "workflow refresh",
        "handover sync",
        "last-parsed-prd",
    ]
    assert call_log[0] == "resolve_bootstrap_tasks_settings"
    assert call_log[1] == f"add_tag:{root.resolve()}:{tag}"
    assert call_log[2] == f"use_tag:{root.resolve()}:{tag}"
    assert call_log[3] == f"load_project_env:{root.resolve()}"
    assert "parse_prd:" in call_log[4] and ":phase-2:parse-model" in call_log[4]
    assert call_log[5] == "report_after_successful_parse"
    assert "analyze_complexity:phase-2:analyze-model" in call_log[6]
    assert call_log[7] == "generate_workflow_files"
    assert call_log[8] == "sync_current_handover"
    assert call_log[9] == f"write_last_parsed_prd:{prd.resolve()}:phase-2"


def test_format_ready_message_includes_status():
    from cyclopsctl.project_setup import ProjectSetupResult

    result = ProjectSetupResult(
        already_ready=True,
        repairs=(),
        parsed_prd=False,
        task_id=1,
        pending_count=2,
        next_task_id=1,
        next_task_title="First setup task",
        tag="master",
    )
    message = format_ready_message(result)
    assert "Already ready." in message
    assert "Tag: master" in message
    assert "Pending tasks: 2" in message
    assert "Next task: 1 — First setup task" in message

    fresh = ProjectSetupResult(
        already_ready=False,
        repairs=("parse-prd",),
        parsed_prd=True,
        task_id=1,
        pending_count=1,
        next_task_id=1,
        next_task_title="First setup task",
        tag="master",
    )
    assert format_ready_message(fresh).startswith("Ready.")


def test_run_project_setup_stamps_project_metadata(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _mock_native_parse_analyze(monkeypatch)
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        assume_yes=True,
    )

    run_project_setup(config, env={})

    project_json = greenfield_root / PROJECT_METADATA_REL
    assert project_json.is_file()
    payload = json.loads(project_json.read_text(encoding="utf-8"))
    assert payload["layoutVersion"] == CURRENT_LAYOUT_VERSION


def test_run_project_setup_dry_run_skips_project_metadata_stamp(greenfield_root: Path):
    config = resolve_project_setup_config(
        project_root=greenfield_root,
        dry_run=True,
    )

    run_project_setup(config, env={})

    assert not (greenfield_root / PROJECT_METADATA_REL).exists()


def test_scaffold_project_for_desk_writes_init_files_without_tasks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "prd.md").write_text("# Demo product\n", encoding="utf-8")
    queue = tmp_path / ".cyclopsctl" / "desk" / "queue.json"
    queue.parent.mkdir(parents=True)
    original = '{"rows":[{"id":"row-1"}]}\n'
    queue.write_text(original, encoding="utf-8")
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)

    def _input(prompt: str = "") -> str:
        raise AssertionError(prompt)

    monkeypatch.setattr("builtins.input", _input)

    written = scaffold_project_for_desk(tmp_path)

    assert "cyclopsctl.toml" in written
    assert (tmp_path / "cyclopsctl.toml").is_file()
    assert (tmp_path / "ai-context.md").is_file()
    assert (tmp_path / "update-handover-prompt.md").is_file()
    assert (tmp_path / "current-handover-prompt.md").is_file()
    assert (tmp_path / "prd.example.md").is_file()
    assert (tmp_path / "docs" / "index.md").is_file()
    assert (tmp_path / ".gitignore").is_file()
    assert (tmp_path / ".env").is_file()
    assert (tmp_path / ".cursor" / "rules" / "cyclopsctl" / "agent-workflow.mdc").is_file()
    assert (tmp_path / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md").is_file()
    assert (tmp_path / ".cyclopsctl" / "project.json").is_file()
    assert not (tmp_path / ".cyclopsctl" / "tasks").exists()
    assert "parse-prd" not in written
    assert queue.read_text(encoding="utf-8") == original
