"""Tests for ``cyclopsctl memory migrate``."""

from __future__ import annotations

import re
from argparse import Namespace
from pathlib import Path

import pytest

from cyclopsctl.memory_cli import (
    migrate_ai_context_file,
    plan_ai_context_migration,
    run_memory_command,
)
from cyclopsctl.phases.operator import AGENT_SESSION_ENV

_TEMPLATE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "cyclopsctl"
    / "templates"
    / "ai-context.md"
)

_WHERE_THINGS_LIVE = """
## Where Things Live
| Want to... | Look in... |
|------------|------------|
| Product requirements | `prd.md` |
| Current implementation handover | `current-handover-prompt.md` |
| Post-task update rules | `update-handover-prompt.md` |
| Tasks and complexity | `.cyclopsctl/tasks/tasks.json`, `.cyclopsctl/reports/complexity-report.json` |
"""

_EXTRA = """
## Architecture & Data Model
See `prd.md` for product architecture.

## Project Memory
- Keep the queue flat.

## Custom Area
This heading stays in the file.
"""

_DELETED = (
    "## Architecture & Data Model",
    "## Where Things Live",
    "## Project Memory",
)


def _brownfield_ai_context_stub() -> str:
    """Bundled template is policy-form; brownfield tests need legacy shape without ``## Start here``."""
    text = _TEMPLATE.read_text(encoding="utf-8")
    text = re.sub(
        r"\n<!-- cyclopsctl:topic-index -->.*?<!-- /cyclopsctl:topic-index -->\n",
        "\n",
        text,
        count=1,
        flags=re.DOTALL,
    )
    text = re.sub(
        r"^## Start here\n.*?(?=^## )",
        "",
        text,
        count=1,
        flags=re.MULTILINE | re.DOTALL,
    )
    if "## Where Things Live" not in text:
        text = text.rstrip() + "\n" + _WHERE_THINGS_LIVE
    return text


def _old_form_text() -> str:
    return _brownfield_ai_context_stub() + _EXTRA


def _namespace(root: Path, *, yes: bool = False) -> Namespace:
    return Namespace(
        memory_command="migrate",
        yes=yes,
        project_root=root,
    )


def _headings(text: str) -> list[str]:
    return [line.rstrip() for line in text.splitlines() if line.startswith("## ")]


def test_migrate_yes_rewrites_old_form(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv(AGENT_SESSION_ENV, raising=False)
    path = tmp_path / "ai-context.md"
    original = _old_form_text()
    path.write_text(original, encoding="utf-8")
    before = _headings(original)

    code = run_memory_command(_namespace(tmp_path, yes=True))
    assert code == 0
    updated = path.read_text(encoding="utf-8")
    headings = _headings(updated)

    for heading in _DELETED:
        assert heading not in headings
    assert "## Start here" in headings
    assert "<!-- cyclopsctl:topic-index -->" in updated
    assert "<!-- /cyclopsctl:topic-index -->" in updated
    assert "This heading stays in the file." in updated

    surviving = [heading for heading in before if heading not in _DELETED]
    for heading in surviving:
        assert heading in headings
    assert len(headings) == len(surviving) + 1

    output = capsys.readouterr().out
    assert "will be deleted" in output
    assert "## Custom Area will no longer be injected into prompts" in output


def test_second_migrate_is_a_noop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv(AGENT_SESSION_ENV, raising=False)
    path = tmp_path / "ai-context.md"
    path.write_text(_old_form_text(), encoding="utf-8")
    assert run_memory_command(_namespace(tmp_path, yes=True)) == 0
    rewritten = path.read_bytes()
    capsys.readouterr()

    code = run_memory_command(_namespace(tmp_path, yes=True))
    assert code == 0
    assert path.read_bytes() == rewritten
    assert "Already in policy form." in capsys.readouterr().out


def test_migrate_without_yes_on_noninteractive_stdin_writes_nothing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv(AGENT_SESSION_ENV, raising=False)
    path = tmp_path / "ai-context.md"
    original = _old_form_text()
    path.write_text(original, encoding="utf-8")
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    code = run_memory_command(_namespace(tmp_path, yes=False))
    assert code != 0
    assert path.read_text(encoding="utf-8") == original
    assert capsys.readouterr().err


def test_migrate_missing_ai_context_exits_nonzero(tmp_path: Path):
    code = run_memory_command(_namespace(tmp_path, yes=True))
    assert code != 0
    assert not (tmp_path / "ai-context.md").exists()


def test_plan_ai_context_migration_describes_old_form() -> None:
    text = _old_form_text()
    lines = plan_ai_context_migration(text)
    assert lines
    deleted = [line for line in lines if line.endswith("will be deleted")]
    assert any(line.startswith("## Architecture & Data Model (") for line in deleted)
    assert any(line.startswith("## Where Things Live (") for line in deleted)
    assert any(line.startswith("## Project Memory (") for line in deleted)
    assert all("characters)" in line for line in deleted)
    assert "## Custom Area will no longer be injected into prompts" in lines


def test_plan_ai_context_migration_empty_for_policy_form() -> None:
    text = _TEMPLATE.read_text(encoding="utf-8")
    assert "## Start here" in text
    assert plan_ai_context_migration(text) == []


def test_migrate_ai_context_file_writes_backup(tmp_path: Path) -> None:
    path = tmp_path / "ai-context.md"
    original = _old_form_text()
    path.write_text(original, encoding="utf-8")

    changed, backup = migrate_ai_context_file(tmp_path, write_backup=True)

    assert changed is True
    assert backup == path.with_name("ai-context.md.bak")
    assert backup is not None
    assert backup.read_text(encoding="utf-8") == original
    updated = path.read_text(encoding="utf-8")
    assert updated != original
    assert "## Start here" in updated
    assert "## Architecture & Data Model" not in updated


def test_migrate_ai_context_file_skips_backup(tmp_path: Path) -> None:
    path = tmp_path / "ai-context.md"
    path.write_text(_old_form_text(), encoding="utf-8")

    changed, backup = migrate_ai_context_file(tmp_path, write_backup=False)

    assert changed is True
    assert backup is None
    assert not (tmp_path / "ai-context.md.bak").exists()
    assert "## Start here" in path.read_text(encoding="utf-8")


def test_migrate_ai_context_file_policy_form_is_noop(tmp_path: Path) -> None:
    path = tmp_path / "ai-context.md"
    original = _TEMPLATE.read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")

    assert migrate_ai_context_file(tmp_path, write_backup=True) == (False, None)
    assert path.read_text(encoding="utf-8") == original
    assert not (tmp_path / "ai-context.md.bak").exists()
