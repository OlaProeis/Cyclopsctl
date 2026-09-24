"""Regression tests for config parsing and history persistence fixes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.config import ConfigError, build_run_config
from cyclopsctl.history import (
    RunHistory,
    read_history,
    resolve_startup,
    validate_handover_against_history,
    write_history,
)
from cyclopsctl.loop import _persist_run_history
from cyclopsctl.tasks.backend import TaskBackendError, resolve_task_backend


@pytest.fixture
def root(tmp_path: Path) -> Path:
    project = tmp_path / "repo"
    project.mkdir()
    (project / "prompts").mkdir()
    (project / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (project / "current-handover-prompt.md").write_text("# Task ID: 3\n\nBody.\n", encoding="utf-8")
    (project / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (project / ".cyclopsctl" / "reports").mkdir(parents=True)
    (project / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 3, "complexityScore": 5}]}', encoding="utf-8"
    )
    return project.resolve()


def _history(*, completed: list[int] | None = None, last_task: int | None = None) -> RunHistory:
    return RunHistory(
        completed_cycle_task_ids=list(completed or []),
        last_handover_task_id=last_task,
        last_handover_content_hash=None,
        last_run_at=None,
        bootstrap_complete=True,
        project_root=None,
    )


def _cli(root: Path, **extra):
    base = {
        "cycles": 1,
        "project_root": root,
        "first_prompt": root / "prompts" / "first.md",
        "current_handover": root / "current-handover-prompt.md",
        "update_handover": root / "update-handover-prompt.md",
        "task_source": "handover",
    }
    base.update(extra)
    return base


# --- routing.rules_file -----------------------------------------------------


def test_routing_rules_file_is_usable(root: Path):
    rules_path = root / "routing.json"
    rules_path.write_text(
        json.dumps(
            {
                "rules": [
                    {"min_score": 1, "max_score": 5, "model": "composer"},
                    {"min_score": 6, "max_score": 10, "model": "fable"},
                ],
                "fallback": {"model": "composer"},
            }
        ),
        encoding="utf-8",
    )
    cfg = build_run_config(_cli(root), file_cfg={"routing": {"rules_file": "routing.json"}})
    assert cfg.routing is not None
    assert len(cfg.routing.rules) == 2
    assert cfg.routing.rules[0].max_score == 5
    assert cfg.routing.fallback is not None and cfg.routing.fallback.model


# --- strict booleans --------------------------------------------------------


@pytest.mark.parametrize("key", ["plain", "strict_handover", "dry_run", "git_summary", "fresh"])
def test_string_false_is_false(root: Path, key: str):
    cfg = build_run_config(_cli(root), file_cfg={key: "false"})
    assert getattr(cfg, key) is False


def test_zero_string_is_false(root: Path):
    cfg = build_run_config(_cli(root), file_cfg={"dry_run": "0"})
    assert cfg.dry_run is False


def test_invalid_bool_is_rejected(root: Path):
    with pytest.raises(ConfigError, match="must be a boolean"):
        build_run_config(_cli(root), file_cfg={"dry_run": "maybe"})


def test_resume_toml_string_false_does_not_conflict_with_fresh(root: Path):
    # Previously bool("false") was True and this raised the mutual-exclusion error.
    cfg = build_run_config(_cli(root), file_cfg={"resume": "false", "fresh": True})
    assert cfg.fresh is True and cfg.resume is False


# --- task_backend validation ------------------------------------------------


def test_unknown_task_backend_rejected():
    with pytest.raises(TaskBackendError):
        resolve_task_backend({"task_backend": "taskmaster"}, {})
    with pytest.raises(TaskBackendError):
        resolve_task_backend({}, {"tasks": {"backend": "bogus"}})
    assert resolve_task_backend({}, {"tasks": {"backend": "Native"}}) == "native"


def test_unknown_task_backend_becomes_config_error(root: Path):
    with pytest.raises(ConfigError, match="task-backend"):
        build_run_config(_cli(root), file_cfg={"task_backend": "taskmaster"})


# --- history ----------------------------------------------------------------


def test_validate_handover_history_tolerates_missing_handover(tmp_path: Path):
    history = _history(last_task=4)
    result = validate_handover_against_history(
        tmp_path / "missing.md", history, history_path=tmp_path / "h.json"
    )
    assert result.checked is False
    assert result.skipped_reason == "handover file missing"


def test_resolve_startup_fresh_with_history_and_no_handover(tmp_path: Path):
    history_path = tmp_path / "history.json"
    write_history(history_path, _history(last_task=4))
    startup = resolve_startup(
        project_root=tmp_path,
        handover_path=tmp_path / "current-handover-prompt.md",
        history_path=history_path,
        fresh=True,
    )
    assert startup.use_first_prompt_for_cycle_one is True
    assert startup.history is not None
    assert startup.validation is None  # fresh skips history-vs-handover validation


def test_resolve_startup_no_fresh_still_validates(tmp_path: Path):
    history_path = tmp_path / "history.json"
    write_history(history_path, _history(last_task=4))
    (tmp_path / "current-handover-prompt.md").write_text("# Task ID: 4\n\nx\n", encoding="utf-8")
    startup = resolve_startup(
        project_root=tmp_path,
        handover_path=tmp_path / "current-handover-prompt.md",
        history_path=history_path,
    )
    assert startup.validation is not None and startup.validation.aligned is True
    assert startup.resumed is True


def test_persist_run_history_merges_prior_ids_without_resume(root: Path):
    history_path = root / ".cyclopsctl" / "history.json"
    history_path.parent.mkdir(parents=True, exist_ok=True)
    write_history(history_path, _history(completed=[1, 2], last_task=3))
    cfg = build_run_config(_cli(root, history_file=history_path))
    assert cfg.resume is False
    _persist_run_history(cfg, completed_task_ids=[3], prior_completed_task_ids=[1, 2])
    stored = read_history(history_path)
    assert stored.history is not None
    assert stored.history.completed_cycle_task_ids == [1, 2, 3]


def test_persist_run_history_survives_missing_handover(root: Path):
    history_path = root / ".cyclopsctl" / "history.json"
    history_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = build_run_config(_cli(root, history_file=history_path))
    (root / "current-handover-prompt.md").unlink()
    _persist_run_history(cfg, completed_task_ids=[3])
    stored = read_history(history_path)
    assert stored.history is not None
    assert stored.history.completed_cycle_task_ids == [3]
    assert stored.history.last_handover_task_id is None
