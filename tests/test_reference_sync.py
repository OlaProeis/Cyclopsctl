"""Reference copies stay aligned with the cyclopsctl package that is running."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.doctor import check_installed_reference_files
from cyclopsctl.workflow_gen import (
    TEMPLATES_DIR,
    WorkflowGenError,
    install_cyclopsctl_cursor_rules,
    install_cyclopsctl_skill,
    render_installed_reference,
    sync_installed_reference_files,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def test_sync_rewrites_only_copies_that_differ_from_this_install(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    install_cyclopsctl_cursor_rules(root, project_root_value=str(root.resolve()))
    install_cyclopsctl_skill(root, project_root_value=str(root.resolve()))
    _write(root / "prd.example.md", "# old example\n")
    _write(root / "prd.md", "# the real PRD\n")

    updated = sync_installed_reference_files(root)

    assert updated == ("prd.example.md",)
    assert (root / "prd.example.md").read_text(encoding="utf-8") == render_installed_reference(
        "prd.example.md", root
    )
    assert (root / "prd.md").read_text(encoding="utf-8") == "# the real PRD\n"
    assert sync_installed_reference_files(root) == ()


def test_sync_creates_missing_copies_and_substitutes_project_root(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()

    updated = sync_installed_reference_files(root)

    assert updated == (
        "prd.example.md",
        ".cursor/rules/cyclopsctl/agent-workflow.mdc",
        ".cursor/skills/cyclopsctl/SKILL.md",
    )
    skill = (root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md").read_text(encoding="utf-8")
    assert str(root.resolve()) in skill
    assert "{{PROJECT_ROOT}}" not in skill
    assert sync_installed_reference_files(root) == ()


def test_sync_treats_dot_project_root_as_already_current(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    rendered = render_installed_reference("skills/cyclopsctl/SKILL.md", root)
    dotted = rendered.replace(str(root.resolve()), ".")
    _write(root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md", dotted)
    _write(root / "prd.example.md", render_installed_reference("prd.example.md", root))
    _write(
        root / ".cursor" / "rules" / "cyclopsctl" / "agent-workflow.mdc",
        render_installed_reference("cursor-rules/cyclopsctl/agent-workflow.mdc", root),
    )

    assert sync_installed_reference_files(root) == ()
    assert (root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == dotted


def test_sync_keeps_dot_project_root_when_the_text_changes(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    rendered = render_installed_reference("skills/cyclopsctl/SKILL.md", root)
    dotted = rendered.replace(str(root.resolve()), ".")
    stale = dotted.replace("Cyclopsctl (ad-hoc operator)", "Cyclopsctl (old operator)", 1)
    _write(root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md", stale)
    _write(root / "prd.example.md", render_installed_reference("prd.example.md", root))
    _write(
        root / ".cursor" / "rules" / "cyclopsctl" / "agent-workflow.mdc",
        render_installed_reference("cursor-rules/cyclopsctl/agent-workflow.mdc", root),
    )

    updated = sync_installed_reference_files(root)

    assert updated == (".cursor/skills/cyclopsctl/SKILL.md",)
    written = (root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert written == dotted
    assert str(root.resolve()) not in written
    assert "old operator" not in written


def test_sync_ignores_crlf_when_text_matches(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    rendered = render_installed_reference("prd.example.md", root)
    crlf = rendered.replace("\n", "\r\n")
    target = root / "prd.example.md"
    target.write_bytes(crlf.encode("utf-8"))
    install_cyclopsctl_cursor_rules(root, project_root_value=str(root.resolve()))
    install_cyclopsctl_skill(root, project_root_value=str(root.resolve()))

    assert sync_installed_reference_files(root) == ()
    assert target.read_bytes() == crlf.encode("utf-8")


def test_sync_uses_the_running_package_templates_not_a_newer_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    package = tmp_path / "installed-package" / "templates"
    package.mkdir(parents=True)
    _write(package / "prd.example.md", "# installed example\n")
    _write(
        package / "cursor-rules" / "cyclopsctl" / "agent-workflow.mdc",
        "rule for {{PROJECT_ROOT}}\n",
    )
    _write(
        package / "skills" / "cyclopsctl" / "SKILL.md",
        "skill for {{PROJECT_ROOT}}\n",
    )
    monkeypatch.setattr("cyclopsctl.workflow_gen.TEMPLATES_DIR", package)

    root = tmp_path / "proj"
    root.mkdir()
    _write(root / "prd.example.md", "# newer example the project already has\n")
    _write(root / ".cursor" / "rules" / "cyclopsctl" / "agent-workflow.mdc", "newer rule\n")
    _write(root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md", "newer skill\n")

    updated = sync_installed_reference_files(root)

    assert set(updated) == {
        "prd.example.md",
        ".cursor/rules/cyclopsctl/agent-workflow.mdc",
        ".cursor/skills/cyclopsctl/SKILL.md",
    }
    assert (root / "prd.example.md").read_text(encoding="utf-8") == "# installed example\n"
    assert (root / ".cursor" / "skills" / "cyclopsctl" / "SKILL.md").read_text(
        encoding="utf-8"
    ) == f"skill for {root.resolve()}\n"
    assert "newer" not in (root / "prd.example.md").read_text(encoding="utf-8")


def test_sync_reports_a_missing_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    empty = tmp_path / "empty-templates"
    empty.mkdir()
    monkeypatch.setattr("cyclopsctl.workflow_gen.TEMPLATES_DIR", empty)
    root = tmp_path / "proj"
    root.mkdir()

    with pytest.raises(WorkflowGenError, match="Bundled reference template missing"):
        sync_installed_reference_files(root)


def test_doctor_notes_an_update_then_passes_when_copies_match(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    _write(root / "prd.example.md", "# stale\n")

    first = check_installed_reference_files(root)
    second = check_installed_reference_files(root)

    assert first.passed is True
    assert first.informational is True
    assert first.name == "Reference files"
    assert first.detail.startswith("Updated from installed cyclopsctl ")
    assert "prd.example.md" in first.detail
    assert second.passed is True
    assert second.informational is False
    assert second.detail.startswith("Match installed cyclopsctl ")


def test_doctor_fails_when_the_install_has_no_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    empty = tmp_path / "empty-templates"
    empty.mkdir()
    monkeypatch.setattr("cyclopsctl.workflow_gen.TEMPLATES_DIR", empty)
    root = tmp_path / "proj"
    root.mkdir()

    result = check_installed_reference_files(root)

    assert result.passed is False
    assert result.name == "Reference files"
    assert "Bundled reference template missing" in result.detail


def test_run_sync_prints_only_when_a_file_changes(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    from cyclopsctl.cli import _sync_reference_files_at_run
    from cyclopsctl.tasks.store import native_tasks_storage_exists

    root = tmp_path / "proj"
    tasks = root / ".cyclopsctl" / "tasks" / "tasks.json"
    _write(tasks, '{"master": {"tasks": []}}\n')
    assert native_tasks_storage_exists(root)

    _sync_reference_files_at_run(root)
    first = capsys.readouterr().err
    _sync_reference_files_at_run(root)
    second = capsys.readouterr().err

    assert "Updated from installed cyclopsctl " in first
    assert "prd.example.md" in first
    assert second == ""


def test_run_sync_skips_a_directory_that_is_not_a_task_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from cyclopsctl.cli import _sync_reference_files_at_run

    root = tmp_path / "plain"
    root.mkdir()

    _sync_reference_files_at_run(root)

    assert capsys.readouterr().err == ""
    assert not (root / "prd.example.md").exists()


def test_real_package_templates_are_the_default_source():
    assert (TEMPLATES_DIR / "prd.example.md").is_file()
    assert (TEMPLATES_DIR / "skills" / "cyclopsctl" / "SKILL.md").is_file()
    assert (TEMPLATES_DIR / "cursor-rules" / "cyclopsctl" / "agent-workflow.mdc").is_file()


def test_bundled_prd_example_matches_repo_copy_byte_for_byte():
    repo_root = Path(__file__).resolve().parents[1]
    published = (repo_root / "prd.example.md").read_bytes()
    bundled = (TEMPLATES_DIR / "prd.example.md").read_bytes()
    assert published == bundled


def test_rendered_skill_template_matches_committed_iteration_section(tmp_path: Path):
    root = tmp_path / "proj"
    root.mkdir()
    rendered = render_installed_reference("skills/cyclopsctl/SKILL.md", root)
    committed = (
        Path(__file__).resolve().parents[1]
        / ".cursor"
        / "skills"
        / "cyclopsctl"
        / "SKILL.md"
    ).read_text(encoding="utf-8")
    heading = "## Iteration mode (scored loop)"

    def _section(text: str) -> str:
        start = text.index(heading) + len(heading)
        rest = text[start:]
        end = rest.find("\n## ")
        body = rest[:end].strip() if end != -1 else rest.strip()
        return body.replace(str(root.resolve()), ".")

    assert _section(rendered) == _section(committed)
