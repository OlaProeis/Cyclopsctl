"""Tests for ``cyclopsctl upgrade`` CLI exit codes."""

from __future__ import annotations

import json
from io import StringIO
from pathlib import Path

import pytest

from cyclopsctl.cli import _KNOWN_COMMANDS, _normalize_argv
from cyclopsctl.upgrade import PROJECT_METADATA_REL, stamp_project_metadata
from cyclopsctl.upgrade_cli import run_upgrade_command
from cyclopsctl.workflow_gen import sync_installed_reference_files


class _Stdin:
    def __init__(self, text: str, *, tty: bool) -> None:
        self._buffer = StringIO(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        return self._buffer.readline()


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _run(
    root: Path,
    *flags: str,
    stdin: object | None = None,
) -> tuple[int, str, str]:
    from argparse import Namespace

    args = Namespace(
        check="--check" in flags,
        yes="--yes" in flags,
        plain="--plain" in flags,
        project_root=root,
    )
    out = StringIO()
    err = StringIO()
    code = run_upgrade_command(
        args,
        stdin=stdin if stdin is not None else StringIO(""),
        stdout=out,
        stderr=err,
    )
    return code, out.getvalue(), err.getvalue()


def _write_tasks(root: Path) -> None:
    tasks = root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks.parent.mkdir(parents=True, exist_ok=True)
    tasks.write_text("{}", encoding="utf-8")


def _up_to_date(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    sync_installed_reference_files(root)
    stamp_project_metadata(root)


def test_upgrade_is_a_known_command() -> None:
    assert "upgrade" in _KNOWN_COMMANDS
    argv = ["upgrade", "--check"]
    assert _normalize_argv(argv) == argv


def test_check_up_to_date_returns_zero_and_writes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    _up_to_date(root)
    before = _snapshot(root)
    code, out, err = _run(root, "--check")
    assert code == 0
    assert "up to date" in out
    assert err == ""
    assert _snapshot(root) == before


def test_check_pending_returns_two_and_writes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    _write_tasks(root)
    before = _snapshot(root)
    code, out, _err = _run(root, "--check")
    assert code == 2
    assert "reference-files-sync" in out or "Pending" in out
    assert _snapshot(root) == before


def test_corrupt_project_json_returns_one(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    path = root / PROJECT_METADATA_REL
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    before = _snapshot(root)
    code, _out, err = _run(root, "--check")
    assert code == 1
    assert "project.json" in err
    assert _snapshot(root) == before


def test_newer_than_installed_returns_one(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    _up_to_date(root)
    meta = root / PROJECT_METADATA_REL
    raw = json.loads(meta.read_text(encoding="utf-8"))
    raw["layoutVersion"] = 99
    meta.write_text(json.dumps(raw), encoding="utf-8")
    before = _snapshot(root)
    code, _out, err = _run(root, "--yes")
    assert code == 1
    assert "newer than installed" in err
    assert _snapshot(root) == before


def test_non_tty_without_yes_returns_one_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    _write_tasks(root)
    before = _snapshot(root)
    code, _out, err = _run(root, stdin=StringIO(""))
    assert code == 1
    assert "requires --yes" in err
    assert _snapshot(root) == before


def test_yes_applies_pending_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    _write_tasks(root)
    code, out, err = _run(root, "--yes", "--plain")
    assert code == 0, err
    assert "reference-files-sync" in out or "Applied" in out
    assert (root / PROJECT_METADATA_REL).is_file()


def test_interactive_decline_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    _write_tasks(root)
    before = _snapshot(root)
    code, out, _err = _run(root, stdin=_Stdin("n\n", tty=True))
    assert code == 1
    assert "Upgrade cancelled." in out
    assert "Apply " in out
    assert _snapshot(root) == before


def test_interactive_yes_applies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    _write_tasks(root)
    code, out, err = _run(root, "--plain", stdin=_Stdin("y\n", tty=True))
    assert code == 0, err
    assert "Applied" in out
    assert (root / PROJECT_METADATA_REL).is_file()


def test_second_upgrade_is_up_to_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CYCLOPSCTL_AGENT_SESSION", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    _write_tasks(root)
    first, _out, err = _run(root, "--yes")
    assert first == 0, err
    before = _snapshot(root)
    code, out, err = _run(root, "--yes")
    assert code == 0, err
    assert "up to date" in out
    assert _snapshot(root) == before
