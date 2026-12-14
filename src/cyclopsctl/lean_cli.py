"""``cyclopsctl lean`` check and measure commands (no ``CURSOR_API_KEY``)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import IO, Any

from cyclopsctl.config import resolve_project_root
from cyclopsctl.lean import (
    AxiomAuditResult,
    DeclarationAxioms,
    LakeBuildResult,
    LeanCheckReport,
    LeanWorkspaceError,
    StaticFinding,
    lean_check,
    lean_measure,
)


def add_lean_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``cyclopsctl lean``."""
    parser = subparsers.add_parser(
        "lean",
        help="Lean 4 Lake verification and progress scoring",
    )
    lean_sub = parser.add_subparsers(dest="lean_command", required=True)

    check_parser = lean_sub.add_parser(
        "check",
        help="Build, scan, and audit a Lean workspace",
    )
    _add_common_lean_arguments(check_parser)
    check_parser.add_argument(
        "--allow-sorry",
        action="store_true",
        help="Allow sorry/admit in sources and sorryAx in axiom audit",
    )
    check_parser.add_argument(
        "--format",
        choices=("plain", "json"),
        default="plain",
        help="Report format",
    )

    measure_parser = lean_sub.add_parser(
        "measure",
        help="Score Lean iteration progress (JSON on stdout)",
    )
    _add_common_lean_arguments(measure_parser)


def _add_common_lean_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )
    parser.add_argument(
        "--lean-dir",
        default=".",
        metavar="REL",
        help="Lake workspace relative to project root (default: .)",
    )
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="TARGET",
        help="lake build target (repeatable)",
    )
    parser.add_argument(
        "--theorem",
        action="append",
        default=[],
        metavar="MODULE.DECL",
        help="Target theorem qualified name (repeatable)",
    )
    parser.add_argument(
        "--statements-dir",
        default=None,
        metavar="REL",
        help="Discover target theorems under this directory",
    )
    parser.add_argument(
        "--allow-native-decide",
        action="store_true",
        help="Allow native_decide in static scans",
    )


def _finding_dict(finding: StaticFinding) -> dict[str, object]:
    return {
        "path": finding.path,
        "line": finding.line,
        "kind": finding.kind,
        "snippet": finding.snippet,
    }


def _declaration_axioms_dict(item: DeclarationAxioms) -> dict[str, object]:
    return {
        "declaration": item.declaration,
        "axioms": list(item.axioms),
        "disallowed_axioms": list(item.disallowed_axioms),
        "ok": item.ok,
    }


def _build_dict(build: LakeBuildResult) -> dict[str, object]:
    return {
        "ok": build.ok,
        "returncode": build.returncode,
        "error": build.error,
        "timed_out": build.timed_out,
        "interrupted": build.interrupted,
    }


def _axiom_audit_dict(audit: AxiomAuditResult | None) -> dict[str, object] | None:
    if audit is None:
        return None
    return {
        "ok": audit.ok,
        "declarations": [_declaration_axioms_dict(item) for item in audit.declarations],
        "missing_declarations": list(audit.missing_declarations),
        "audit_file": str(audit.audit_file),
        "returncode": audit.returncode,
        "error": audit.error,
    }


def check_report_to_dict(report: LeanCheckReport) -> dict[str, object]:
    """Serialize a ``LeanCheckReport`` for ``--format json``."""
    return {
        "ok": report.ok,
        "exit_code": report.exit_code,
        "workspace": str(report.workspace),
        "error": report.error,
        "build": _build_dict(report.build),
        "findings": [_finding_dict(item) for item in report.findings],
        "theorems": list(report.theorems),
        "axiom_audit": _axiom_audit_dict(report.axiom_audit),
    }


def format_check_plain(report: LeanCheckReport) -> str:
    """Human-readable ``lean check`` report."""
    lines: list[str] = []
    status = "ok" if report.ok else "failed"
    lines.append(f"lean check: {status} (exit {report.exit_code})")
    lines.append(f"Workspace: {report.workspace}")
    if report.theorems:
        lines.append("Theorems: " + ", ".join(report.theorems))
    build = report.build
    if build.ok:
        lines.append("Build: ok")
    else:
        detail = build.error or f"exit {build.returncode}"
        lines.append(f"Build: failed ({detail})")
    if report.findings:
        lines.append(f"Forbidden constructs: {len(report.findings)}")
        for finding in report.findings:
            lines.append(
                f"  {finding.path}:{finding.line} [{finding.kind}] {finding.snippet.strip()}"
            )
    audit = report.axiom_audit
    if audit is not None:
        if audit.ok:
            lines.append("Axiom audit: ok")
        else:
            detail = audit.error or "forbidden axioms"
            lines.append(f"Axiom audit: failed ({detail})")
            for item in audit.declarations:
                if not item.ok:
                    bad = ", ".join(item.disallowed_axioms) or "forbidden"
                    lines.append(f"  {item.declaration}: {bad}")
    if report.error and not report.ok:
        lines.append(f"Summary: {report.error}")
    return "\n".join(lines) + "\n"


def _print_check_report(
    report: LeanCheckReport,
    *,
    fmt: str,
    stdout: IO[str],
) -> None:
    if fmt == "json":
        json.dump(check_report_to_dict(report), stdout, indent=2)
        stdout.write("\n")
    else:
        stdout.write(format_check_plain(report))


def run_lean_check(args: argparse.Namespace, *, stdout: IO[str] | None = None) -> int:
    """Run ``lean check`` with ``args`` from argparse."""
    out = stdout if stdout is not None else sys.stdout
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        report = lean_check(
            root,
            lean_dir=args.lean_dir,
            targets=tuple(args.target or ()),
            theorems=tuple(args.theorem or ()),
            statements_dir=args.statements_dir,
            allow_sorry=bool(args.allow_sorry),
            allow_native_decide=bool(args.allow_native_decide),
        )
    except LeanWorkspaceError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    _print_check_report(report, fmt=args.format, stdout=out)
    return int(report.exit_code)


def run_lean_measure(args: argparse.Namespace, *, stdout: IO[str] | None = None) -> int:
    """Run ``lean measure`` with ``args`` from argparse."""
    out = stdout if stdout is not None else sys.stdout
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        payload: dict[str, Any] = lean_measure(
            root,
            lean_dir=args.lean_dir,
            targets=tuple(args.target or ()),
            theorems=tuple(args.theorem or ()),
            statements_dir=args.statements_dir,
            allow_native_decide=bool(args.allow_native_decide),
        )
    except LeanWorkspaceError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    json.dump(payload, out, indent=2)
    out.write("\n")
    return 0


def run_lean_command(args: argparse.Namespace) -> int:
    """Dispatch ``lean check`` or ``lean measure``."""
    command = args.lean_command
    if command == "check":
        return run_lean_check(args)
    if command == "measure":
        return run_lean_measure(args)
    print("cyclopsctl: error: unknown lean command", file=sys.stderr)
    return 2