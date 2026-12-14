"""Unit tests for Lean 4 static cheat scanner and kernel axiom auditor."""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

from cyclopsctl.lean import (
    STANDARD_AXIOMS,
    audit_lean_axioms,
    build_audit_source,
    parse_print_axioms_output,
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
