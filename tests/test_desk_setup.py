"""Tests for ``cyclopsctl.desk_setup``."""

from __future__ import annotations

import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cyclopsctl.config import TasksConfig
from cyclopsctl.desk_setup import (
    DeskSetupConfig,
    desk_setup_log_path,
    main,
    redirect_stdio,
    run_desk_setup,
)


def _desk_config(root: Path) -> DeskSetupConfig:
    return DeskSetupConfig(
        project_root=root,
        current_handover=root / "current-handover-prompt.md",
        complexity_report=root / ".cyclopsctl/reports/complexity-report.json",
        ai_context=root / "ai-context.md",
        tasks=TasksConfig(),
        bootstrap_model="composer",
    )


def test_full_setup_calls_run_new_tag_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path
    prd = root / "prd.md"
    prd.write_text("# PRD\n", encoding="utf-8")
    pipeline = MagicMock()
    monkeypatch.setattr("cyclopsctl.desk_setup.run_new_tag_pipeline", pipeline)
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.get_tasks_for_tag",
        lambda _store, _tag: [],
    )
    monkeypatch.setattr("cyclopsctl.desk_setup.use_tag", MagicMock())
    monkeypatch.setattr("cyclopsctl.desk_setup.analyze_complexity", MagicMock())
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.tag_has_unscored_tasks",
        MagicMock(return_value=True),
    )

    cfg = _desk_config(root)
    run_desk_setup(root, prd, "phase-a", config=cfg)

    pipeline.assert_called_once()
    call_args = pipeline.call_args.args
    assert call_args[0] == cfg.project_root
    assert call_args[1] == prd.resolve()
    assert call_args[2] == "phase-a"
    assert call_args[3] == "composer"


def test_tag_switch_unscored_runs_analyze_not_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path
    prd = root / "prd.md"
    prd.write_text("# PRD\n", encoding="utf-8")
    pipeline = MagicMock()
    use_tag = MagicMock()
    analyze = MagicMock()
    sync = MagicMock()
    monkeypatch.setattr("cyclopsctl.desk_setup.run_new_tag_pipeline", pipeline)
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.get_tasks_for_tag",
        lambda _store, _tag: [{"id": 1, "status": "pending"}],
    )
    monkeypatch.setattr("cyclopsctl.desk_setup.use_tag", use_tag)
    monkeypatch.setattr("cyclopsctl.desk_setup.analyze_complexity", analyze)
    monkeypatch.setattr("cyclopsctl.desk_setup.sync_handover", sync)
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.tag_has_unscored_tasks",
        MagicMock(return_value=True),
    )

    run_desk_setup(root, prd, "phase-b", config=_desk_config(root))

    pipeline.assert_not_called()
    use_tag.assert_called_once()
    analyze.assert_called_once()
    sync.assert_called_once()


def test_tag_switch_all_scored_skips_analyze(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path
    prd = root / "prd.md"
    prd.write_text("# PRD\n", encoding="utf-8")
    pipeline = MagicMock()
    use_tag = MagicMock()
    analyze = MagicMock()
    sync = MagicMock()
    monkeypatch.setattr("cyclopsctl.desk_setup.run_new_tag_pipeline", pipeline)
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.get_tasks_for_tag",
        lambda _store, _tag: [{"id": 1, "status": "pending", "complexity": 3}],
    )
    monkeypatch.setattr("cyclopsctl.desk_setup.use_tag", use_tag)
    monkeypatch.setattr("cyclopsctl.desk_setup.analyze_complexity", analyze)
    monkeypatch.setattr("cyclopsctl.desk_setup.sync_handover", sync)
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.tag_has_unscored_tasks",
        MagicMock(return_value=False),
    )

    run_desk_setup(root, prd, "phase-c", config=_desk_config(root))

    pipeline.assert_not_called()
    analyze.assert_not_called()
    use_tag.assert_called_once()
    sync.assert_called_once()


def test_main_returns_one_when_pipeline_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path
    prd = root / "prd.md"
    prd.write_text("# PRD\n", encoding="utf-8")

    def _pipeline_boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("pipeline broke")

    monkeypatch.setattr("cyclopsctl.desk_setup.run_new_tag_pipeline", _pipeline_boom)
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.get_tasks_for_tag",
        lambda _store, _tag: [],
    )
    monkeypatch.setattr(
        "cyclopsctl.desk_setup.load_desk_setup_config",
        lambda _root: _desk_config(root),
    )
    monkeypatch.setattr(
        "cyclopsctl.sdk_bridge.managed_sdk_bridge",
        lambda *_args, **_kwargs: nullcontext(),
    )

    log_path = desk_setup_log_path(root, "row-99")
    if log_path.is_file():
        log_path.unlink()

    argv = [
        "--project-root",
        str(root),
        "--prd",
        str(prd),
        "--tag",
        "t",
        "--row-id",
        "row-99",
    ]
    assert main(argv) == 1
    assert log_path == root / ".cyclopsctl" / "logs" / "desk-setup-row-99.log"
    assert log_path.is_file()
    text = log_path.read_text(encoding="utf-8")
    assert "pipeline broke" in text


def test_main_redirects_stdout_stderr_to_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path
    prd = root / "prd.md"
    prd.write_text("# PRD\n", encoding="utf-8")

    def _noop_setup(*_args: object, **_kwargs: object) -> None:
        print("desk setup ok")
        print("desk setup detail", file=sys.stderr)

    monkeypatch.setattr("cyclopsctl.desk_setup.run_desk_setup", _noop_setup)
    monkeypatch.setattr(
        "cyclopsctl.sdk_bridge.managed_sdk_bridge",
        lambda *_args, **_kwargs: nullcontext(),
    )

    log_path = desk_setup_log_path(root, "log-row")
    if log_path.is_file():
        log_path.unlink()

    argv = [
        "--project-root",
        str(root),
        "--prd",
        str(prd),
        "--tag",
        "phase-x",
        "--row-id",
        "log-row",
    ]
    assert main(argv) == 0
    assert log_path.is_file()
    text = log_path.read_text(encoding="utf-8")
    assert "desk setup ok" in text
    assert "desk setup detail" in text


def test_log_file_append_mode(tmp_path: Path) -> None:
    root = tmp_path
    log_path = desk_setup_log_path(root, "append-row")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text("existing\n", encoding="utf-8")

    with redirect_stdio(log_path):
        print("added")

    assert log_path.read_text(encoding="utf-8") == "existing\nadded\n"


def test_get_tasks_for_tag_on_store(tmp_path: Path) -> None:
    from cyclopsctl.tasks.store import TaskStore, save_tag_tasks

    root = tmp_path
    store = TaskStore(root)
    store.ensure_native_layout()
    save_tag_tasks(store.tasks_path, [], tag="empty-tag")
    assert store.get_tasks_for_tag("empty-tag") == []
    assert store.get_tasks_for_tag("missing-tag") == []