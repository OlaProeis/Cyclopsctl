"""Unit tests for Lean 4 static cheat scanner and kernel axiom auditor."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

from cyclopsctl.lean import (
    STANDARD_AXIOMS,
    LeanWorkspaceError,
    audit_lean_axioms,
    build_audit_source,
    lean_check,
    lean_measure,
    parse_print_axioms_output,
    resolve_lake_workspace,
    run_lake_build,
    scan_lean_source,
    scan_lean_workspace,
    strip_lean_comments_and_strings,
    validate_axioms,
)


def test_strip_comments_and_strings_preserves_line_numbers():
    source = textwrap.dedent(
        """\
        -- line comment with sorry and axiom foo
        def ok1 : Nat := 1
        /- outer block comment
           /- nested block comment with sorry -/
           still inside outer block comment: axiom bar : False
        -/
        def ok2 : String := "string with \\"sorry\\" and -- not a comment"
        theorem real_sorry : True := by
          sorry
        """
    )
    stripped = strip_lean_comments_and_strings(source)
    assert len(stripped.splitlines()) == len(source.splitlines())
    findings = scan_lean_source(source, path="Demo.lean")
    assert len(findings) == 1
    assert findings[0].kind == "sorry"
    assert findings[0].line == 9
    assert findings[0].path == "Demo.lean"
    assert findings[0].snippet == "sorry"


def test_scan_lean_source_flags_all_forbidden_constructs():
    source = textwrap.dedent(
        """\
        axiom cheat : False
        @[extern "c_cheat"]
        def extFn : Nat := 0
        @[implemented_by extFn]
        def implFn : Nat := 0
        unsafe def badDef : Nat := 0
        unsafe theorem badThm : True := trivial
        opaque hiddenVal : Nat
        theorem natDec : 1 + 1 = 2 := by native_decide
        theorem t1 : True := by sorry
        theorem t2 : True := by admit
        """
    )
    findings = scan_lean_source(source, path="Cheats.lean")
    by_kind = {f.kind for f in findings}
    assert by_kind == {
        "axiom",
        "extern",
        "implemented_by",
        "unsafe",
        "opaque",
        "native_decide",
        "sorry",
        "admit",
    }
    unsafe_lines = [f.line for f in findings if f.kind == "unsafe"]
    assert unsafe_lines == [6, 7]


def test_scan_lean_source_ignores_safe_identifiers_and_print_axioms():
    source = textwrap.dedent(
        """\
        def my_axiom_helper : Nat := 42
        #print axioms my_axiom_helper
        /-- Doc comment mentioning sorry, admit, native_decide, axiom foo -/
        theorem clean : 1 = 1 := rfl
        """
    )
    assert scan_lean_source(source) == []


def test_scan_lean_source_toggles():
    source = textwrap.dedent(
        """\
        opaque secret : Nat
        theorem t1 : 1 = 1 := by native_decide
        theorem t2 : True := by sorry
        theorem t3 : True := by admit
        """
    )
    assert {f.kind for f in scan_lean_source(source)} == {
        "opaque",
        "native_decide",
        "sorry",
        "admit",
    }
    assert {
        f.kind for f in scan_lean_source(source, allow_sorry=True)
    } == {"opaque", "native_decide"}
    assert {
        f.kind for f in scan_lean_source(source, allow_native_decide=True)
    } == {"opaque", "sorry", "admit"}
    assert {
        f.kind for f in scan_lean_source(source, allow_opaque=True)
    } == {"native_decide", "sorry", "admit"}
    assert (
        scan_lean_source(
            source,
            allow_sorry=True,
            allow_native_decide=True,
            allow_opaque=True,
        )
        == []
    )


def test_scan_lean_workspace_excludes_dot_lake(tmp_path: Path):
    (tmp_path / "Main.lean").write_text("theorem ok : True := trivial\n", encoding="utf-8")
    src_dir = tmp_path / "MyPkg"
    src_dir.mkdir()
    (src_dir / "Bad.lean").write_text("theorem bad : True := by sorry\n", encoding="utf-8")

    lake_dir = tmp_path / ".lake" / "packages" / "mathlib"
    lake_dir.mkdir(parents=True)
    (lake_dir / "Dep.lean").write_text("axiom depAxiom : False\n", encoding="utf-8")

    findings = scan_lean_workspace(tmp_path)
    assert len(findings) == 1
    assert findings[0].path == "MyPkg/Bad.lean"
    assert findings[0].kind == "sorry"


def test_parse_print_axioms_output_and_validation():
    output = textwrap.dedent(
        """\
        'Pkg.clean' depends on axioms: [propext, Classical.choice, Quot.sound]
        'Pkg.pure' does not depend on any axioms
        'Pkg.withSorry' depends on axioms: [propext, sorryAx]
        'Pkg.withNative' depends on axioms: [Lean.ofReduceBool, Lean.trustCompiler]
        'Pkg.withCustom' depends on axioms: [Pkg.myCustomAxiom, propext]
        """
    )
    parsed = parse_print_axioms_output(output)
    assert parsed["Pkg.clean"] == ("propext", "Classical.choice", "Quot.sound")
    assert parsed["Pkg.pure"] == ()
    assert parsed["Pkg.withSorry"] == ("propext", "sorryAx")
    assert parsed["Pkg.withNative"] == ("Lean.ofReduceBool", "Lean.trustCompiler")
    assert parsed["Pkg.withCustom"] == ("Pkg.myCustomAxiom", "propext")

    assert validate_axioms(STANDARD_AXIOMS) == ()
    assert validate_axioms(()) == ()
    assert validate_axioms(parsed["Pkg.withSorry"]) == ("sorryAx",)
    assert validate_axioms(parsed["Pkg.withSorry"], allow_sorry=True) == ()
    assert validate_axioms(parsed["Pkg.withNative"]) == (
        "Lean.ofReduceBool",
        "Lean.trustCompiler",
    )
    assert validate_axioms(parsed["Pkg.withCustom"]) == ("Pkg.myCustomAxiom",)


def test_build_audit_source():
    src = build_audit_source(["Pkg.A", "Pkg.B"], ["Pkg.A.thm1", "Pkg.B.thm2"])
    assert src == (
        "import Pkg.A\n"
        "import Pkg.B\n"
        "\n"
        "#print axioms Pkg.A.thm1\n"
        "#print axioms Pkg.B.thm2\n"
    )


def test_audit_lean_axioms_clean_and_disallowed(tmp_path: Path):
    calls: list[tuple[list[str], str | None]] = []

    def fake_run(cmd, *, cwd=None, timeout=None):
        calls.append((list(cmd), cwd))
        stdout = (
            "'Pkg.thm1' depends on axioms: [propext, Classical.choice, Quot.sound]\n"
            "'Pkg.thm2' does not depend on any axioms\n"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    res = audit_lean_axioms(
        tmp_path,
        modules=["Pkg"],
        declarations=["Pkg.thm1", "Pkg.thm2"],
        run_fn=fake_run,
    )
    assert res.ok is True
    assert res.error is None
    assert res.missing_declarations == ()
    assert res.audit_file == tmp_path.resolve() / ".cyclopsctl" / "tmp" / "lean-audit.lean"
    assert res.audit_file.is_file()
    assert "#print axioms Pkg.thm1" in res.audit_file.read_text(encoding="utf-8")
    assert len(calls) == 1
    assert calls[0][0] == ["lake", "env", "lean", str(res.audit_file)]
    assert calls[0][1] == str(tmp_path.resolve())


def test_audit_lean_axioms_rejects_sorry_and_compiler_axioms(tmp_path: Path):
    def fake_run(cmd, *, cwd=None, timeout=None):
        stdout = (
            "'Pkg.t1' depends on axioms: [propext, sorryAx]\n"
            "'Pkg.t2' depends on axioms: [Lean.ofReduceBool, Lean.trustCompiler]\n"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    res = audit_lean_axioms(
        tmp_path,
        modules=["Pkg"],
        declarations=["Pkg.t1", "Pkg.t2"],
        allow_sorry=False,
        run_fn=fake_run,
    )
    assert res.ok is False
    assert res.declarations[0].disallowed_axioms == ("sorryAx",)
    assert res.declarations[1].disallowed_axioms == (
        "Lean.ofReduceBool",
        "Lean.trustCompiler",
    )

    res_allow_sorry = audit_lean_axioms(
        tmp_path,
        modules=["Pkg"],
        declarations=["Pkg.t1"],
        allow_sorry=True,
        run_fn=fake_run,
    )
    assert res_allow_sorry.ok is True
    assert res_allow_sorry.declarations[0].disallowed_axioms == ()


def test_audit_lean_axioms_handles_nonzero_exit_and_missing_decl(tmp_path: Path):
    def fake_fail(cmd, *, cwd=None, timeout=None):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unknown identifier")

    res_fail = audit_lean_axioms(
        tmp_path,
        modules=["Pkg"],
        declarations=["Pkg.missing"],
        run_fn=fake_fail,
    )
    assert res_fail.ok is False
    assert res_fail.returncode == 1
    assert res_fail.error is not None
    assert res_fail.missing_declarations == ("Pkg.missing",)


def _write_workspace(root: Path, *, with_sorry: bool) -> None:
    (root / "lakefile.lean").write_text("package demo\n", encoding="utf-8")
    statements = root / "Statements"
    statements.mkdir()
    (statements / "Goal.lean").write_text(
        textwrap.dedent(
            """\
            namespace Statements
            theorem goal : True := trivial
            end Statements
            """
        ),
        encoding="utf-8",
    )
    proofs = "theorem helper : True := trivial\nlemma step : True := trivial\n"
    if with_sorry:
        proofs += "theorem leftover : True := by\n  sorry\n"
    (root / "Proofs.lean").write_text(proofs, encoding="utf-8")


def _runner(axiom_stdout: str, *, build_code: int = 0):
    calls: list[list[str]] = []

    def fake_run(cmd, *, cwd=None, timeout=None):
        calls.append(list(cmd))
        if list(cmd)[:2] == ["lake", "build"]:
            return subprocess.CompletedProcess(
                cmd, build_code, stdout="built\n", stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=axiom_stdout, stderr="")

    return fake_run, calls


def test_resolve_lake_workspace_requires_lakefile(tmp_path: Path):
    project = tmp_path / "proj"
    project.mkdir()
    try:
        resolve_lake_workspace(project, ".")
        raised = False
    except LeanWorkspaceError:
        raised = True
    assert raised
    (project / "lean" ).mkdir()
    (project / "lean" / "lakefile.toml").write_text("", encoding="utf-8")
    assert resolve_lake_workspace(project, "lean") == (project / "lean").resolve()


def test_run_lake_build_timeout_and_interrupt(tmp_path: Path):
    (tmp_path / "lakefile.lean").write_text("package demo\n", encoding="utf-8")

    def boom(cmd, *, cwd=None, timeout=None):
        raise subprocess.TimeoutExpired(cmd, timeout or 1)

    timed = run_lake_build(tmp_path, targets=["Demo"], timeout=5, run_fn=boom)
    assert timed.ok is False
    assert timed.timed_out is True
    assert timed.returncode == 124

    stopped = run_lake_build(tmp_path, run_fn=boom, interrupt=lambda: True)
    assert stopped.interrupted is True
    assert stopped.returncode == 130


def test_lean_check_clean_build_and_axioms(tmp_path: Path):
    _write_workspace(tmp_path, with_sorry=False)
    fake_run, calls = _runner(
        "'Statements.Goal.Statements.goal' does not depend on any axioms\n"
    )
    report = lean_check(
        tmp_path,
        statements_dir="Statements",
        run_fn=fake_run,
    )
    assert report.ok is True
    assert report.exit_code == 0
    assert report.findings == ()
    assert report.theorems == ("Statements.Goal.Statements.goal",)
    assert report.axiom_audit is not None
    assert report.axiom_audit.ok is True
    assert calls[0] == ["lake", "build"]
    assert calls[1][:3] == ["lake", "env", "lean"]


def test_lean_check_fails_on_build_error(tmp_path: Path):
    _write_workspace(tmp_path, with_sorry=False)
    fake_run, calls = _runner("", build_code=1)
    report = lean_check(
        tmp_path,
        theorems=["Statements.Goal.Statements.goal"],
        run_fn=fake_run,
    )
    assert report.ok is False
    assert report.exit_code == 1
    assert report.build.ok is False
    assert report.axiom_audit is None
    assert len(calls) == 1


def test_lean_check_fails_on_cheat_axioms(tmp_path: Path):
    _write_workspace(tmp_path, with_sorry=False)
    fake_run, _calls = _runner(
        "'Statements.Goal.Statements.goal' depends on axioms: [propext, sorryAx]\n"
    )
    report = lean_check(
        tmp_path,
        theorems=["Statements.Goal.Statements.goal"],
        run_fn=fake_run,
    )
    assert report.ok is False
    assert report.exit_code == 1
    assert report.axiom_audit is not None
    assert report.axiom_audit.declarations[0].disallowed_axioms == ("sorryAx",)


def test_lean_measure_score_parts_and_cheat_invalid(tmp_path: Path):
    _write_workspace(tmp_path, with_sorry=True)
    fake_run, _calls = _runner(
        "'Statements.Goal.Statements.goal' depends on axioms: [Classical.choice]\n"
    )
    payload = lean_measure(
        tmp_path,
        statements_dir="Statements",
        run_fn=fake_run,
    )
    assert payload["score"] == 108.0
    assert payload["valid"] is True
    assert payload["constraints"] == {
        "build_ok": True,
        "no_cheat_axioms": True,
        "no_forbidden_syntax": True,
    }
    assert payload["parts"] == {
        "targets_total": 1,
        "targets_proved": 1,
        "lemmas_proved": 2,
        "sorry_count": 1,
        "cheat_violations": 0,
    }

    (tmp_path / "Cheat.lean").write_text("axiom planted : False\n", encoding="utf-8")
    cheated = lean_measure(
        tmp_path,
        statements_dir="Statements",
        run_fn=fake_run,
    )
    assert cheated["valid"] is False
    assert cheated["constraints"]["no_forbidden_syntax"] is False
    assert cheated["parts"]["cheat_violations"] >= 1
    assert cheated["parts"]["targets_proved"] == 1
    assert cheated["score"] == payload["score"]
