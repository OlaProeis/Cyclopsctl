"""Tests for ``cyclopsctl lean check`` and ``cyclopsctl lean measure``."""

from __future__ import annotations

import json
from argparse import Namespace
from io import StringIO
from pathlib import Path

import pytest

from cyclopsctl.cli import _KNOWN_COMMANDS, _normalize_argv, main
from cyclopsctl.lean import LakeBuildResult, LeanCheckReport
from cyclopsctl.lean_cli import (
    check_report_to_dict,
    format_check_plain,
    run_lean_check,
    run_lean_measure,
)


def _ok_build() -> LakeBuildResult:
    return LakeBuildResult(
        ok=True,
        returncode=0,
        stdout="",
        stderr="",
        error=None,
    )


def _failed_build() -> LakeBuildResult:
    return LakeBuildResult(
        ok=False,
        returncode=1,
        stdout="",
        stderr="err",
        error="lake build exited with code 1",
    )


def _ok_report(workspace: Path) -> LeanCheckReport:
    return LeanCheckReport(
        ok=True,
        exit_code=0,
        workspace=workspace,
        build=_ok_build(),
        findings=(),
        theorems=("Foo.thm",),
        axiom_audit=None,
        error=None,
    )


def _failed_report(workspace: Path) -> LeanCheckReport:
    return LeanCheckReport(
        ok=False,
        exit_code=1,
        workspace=workspace,
        build=_failed_build(),
        findings=(),
        theorems=(),
        axiom_audit=None,
        error="lake build exited with code 1",
    )


def _check_args(tmp_path: Path, **overrides: object) -> Namespace:
    data: dict[str, object] = {
        "project_root": tmp_path,
        "lean_dir": ".",
        "target": [],
        "theorem": [],
        "statements_dir": None,
        "allow_sorry": False,
        "allow_native_decide": False,
        "format": "plain",
    }
    data.update(overrides)
    return Namespace(**data)


def _measure_args(tmp_path: Path, **overrides: object) -> Namespace:
    data: dict[str, object] = {
        "project_root": tmp_path,
        "lean_dir": "lean",
        "target": ["Main"],
        "theorem": [],
        "statements_dir": "Statements",
        "allow_native_decide": True,
    }
    data.update(overrides)
    return Namespace(**data)


@pytest.mark.parametrize(
    "argv",
    [
        ["lean", "check"],
        ["lean", "measure"],
        ["lean", "check", "--format", "json"],
    ],
)
def test_lean_argv_not_rewritten_to_launch(argv: list[str]) -> None:
    assert "lean" in _KNOWN_COMMANDS
    assert _normalize_argv(argv) == argv


def test_check_plain_ok_exit_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "lake"
    monkeypatch.setattr(
        "cyclopsctl.lean_cli.lean_check",
        lambda *_a, **_k: _ok_report(workspace),
    )
    out = StringIO()
    code = run_lean_check(_check_args(tmp_path), stdout=out)
    text = out.getvalue()
    assert code == 0
    assert "lean check: ok" in text
    assert "Foo.thm" in text


def test_check_plain_failure_non_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "lake"
    monkeypatch.setattr(
        "cyclopsctl.lean_cli.lean_check",
        lambda *_a, **_k: _failed_report(workspace),
    )
    out = StringIO()
    code = run_lean_check(_check_args(tmp_path), stdout=out)
    assert code == 1
    assert "lean check: failed" in out.getvalue()


def test_check_json_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "lake"
    report = _ok_report(workspace)
    monkeypatch.setattr(
        "cyclopsctl.lean_cli.lean_check",
        lambda *_a, **_k: report,
    )
    out = StringIO()
    code = run_lean_check(_check_args(tmp_path, format="json"), stdout=out)
    payload = json.loads(out.getvalue())
    assert code == 0
    assert payload == check_report_to_dict(report)
    assert payload["ok"] is True


def test_measure_prints_single_json_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = {
        "score": 115.0,
        "valid": True,
        "constraints": {
            "build_ok": True,
            "no_cheat_axioms": True,
            "no_forbidden_syntax": True,
        },
        "parts": {
            "targets_total": 5,
            "targets_proved": 1,
            "lemmas_proved": 4,
            "sorry_count": 2,
            "cheat_violations": 0,
        },
    }
    calls: list[tuple[Path, str]] = []

    def _fake_measure(
        project_root: Path,
        *,
        lean_dir: str = ".",
        targets: tuple[str, ...] = (),
        theorems: tuple[str, ...] = (),
        statements_dir: str | None = None,
        allow_native_decide: bool = False,
        **_: object,
    ) -> dict[str, object]:
        calls.append((project_root, lean_dir))
        assert targets == ("Main",)
        assert statements_dir == "Statements"
        assert allow_native_decide is True
        return sample

    monkeypatch.setattr("cyclopsctl.lean_cli.lean_measure", _fake_measure)
    out = StringIO()
    code = run_lean_measure(_measure_args(tmp_path), stdout=out)
    assert code == 0
    assert json.loads(out.getvalue()) == sample
    assert calls[0][0] == tmp_path.resolve()
    assert calls[0][1] == "lean"


def test_workspace_error_returns_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from cyclopsctl.lean import LeanWorkspaceError

    monkeypatch.setattr(
        "cyclopsctl.lean_cli.lean_check",
        lambda *_a, **_k: (_ for _ in ()).throw(LeanWorkspaceError("no lakefile")),
    )
    code = run_lean_check(_check_args(tmp_path))
    captured = capsys.readouterr()
    assert code == 1
    assert "no lakefile" in captured.err


def test_main_runs_without_cursor_api_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    workspace = tmp_path / "lake"
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    monkeypatch.setattr(
        "cyclopsctl.lean_cli.lean_measure",
        lambda *_a, **_k: {"score": 0.0, "valid": True, "constraints": {}, "parts": {}},
    )
    code = main(["lean", "measure", "--project-root", str(tmp_path)])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["score"] == 0.0


def test_format_check_plain_includes_build_failure() -> None:
    workspace = Path("/ws")
    text = format_check_plain(_failed_report(workspace))
    assert "Build: failed" in text
    assert "Summary:" in text