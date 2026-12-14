"""Lean 4 static cheat scanner and kernel axiom auditor."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.subprocess_util import run_text

STANDARD_AXIOMS: frozenset[str] = frozenset(
    {
        "propext",
        "Classical.choice",
        "Quot.sound",
    }
)

_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".lake",
        ".git",
        ".cyclopsctl",
    }
)

_RE_AXIOM = re.compile(r"\baxiom\s+")
_RE_EXTERN = re.compile(r"@\[[^\]]*\bextern\b")
_RE_IMPLEMENTED_BY = re.compile(r"\bimplemented_by\b")
_RE_UNSAFE_DECL = re.compile(
    r"\bunsafe\s+(?:(?:private|protected|noncomputable|partial)\s+)*(?:def|theorem)\b"
)
_RE_OPAQUE = re.compile(r"\bopaque\s+")
_RE_NATIVE_DECIDE = re.compile(r"\bnative_decide\b")
_RE_SORRY = re.compile(r"\bsorry\b")
_RE_ADMIT = re.compile(r"\badmit\b")

_RE_DEPENDS_ON_AXIOMS = re.compile(
    r"'([^']+)'\s+depends\s+on\s+axioms:\s*\[([^\]]*)\]",
    re.MULTILINE,
)
_RE_NO_AXIOMS = re.compile(
    r"'([^']+)'\s+does\s+not\s+depend\s+on\s+any\s+axioms",
    re.MULTILINE,
)

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class StaticFinding:
    """A single forbidden construct flagged by the static Lean 4 scanner."""

    path: str
    line: int
    kind: str
    snippet: str


@dataclass(frozen=True)
class DeclarationAxioms:
    """Axiom audit result for a single Lean declaration."""

    declaration: str
    axioms: tuple[str, ...]
    disallowed_axioms: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.disallowed_axioms


@dataclass(frozen=True)
class AxiomAuditResult:
    """Result of running `#print axioms` via `lake env lean`."""

    ok: bool
    declarations: tuple[DeclarationAxioms, ...]
    missing_declarations: tuple[str, ...]
    audit_file: Path
    returncode: int
    stdout: str
    stderr: str
    error: str | None = None


def strip_lean_comments_and_strings(source: str) -> str:
    """Strip Lean 4 line comments, nested block comments, and string literals.

    Replaces stripped characters with spaces while preserving newlines so line
    numbers and column offsets remain intact.
    """
    out: list[str] = []
    n = len(source)
    i = 0
    block_depth = 0
    in_line_comment = False
    in_string = False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                out.append("  ")
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                out.append("  ")
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if in_string:
            if ch == "\\" and i + 1 < n:
                out.append(" ")
                out.append("\n" if nxt == "\n" else " ")
                i += 2
            elif ch == '"':
                in_string = False
                out.append(" ")
                i += 1
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if ch == "-" and nxt == "-":
            in_line_comment = True
            out.append("  ")
            i += 2
            continue

        if ch == "/" and nxt == "-":
            block_depth = 1
            out.append("  ")
            i += 2
            continue

        if ch == '"':
            in_string = True
            out.append(" ")
            i += 1
            continue

        out.append(ch)
        i += 1

    return "".join(out)


def scan_lean_source(
    source: str,
    *,
    path: str = "<memory>",
    allow_sorry: bool = False,
    allow_native_decide: bool = False,
    allow_opaque: bool = False,
) -> list[StaticFinding]:
    """Scan a single Lean 4 source string for forbidden constructs."""
    stripped = strip_lean_comments_and_strings(source)
    raw_lines = source.splitlines()
    stripped_lines = stripped.splitlines()

    rules: list[tuple[str, re.Pattern[str]]] = [
        ("axiom", _RE_AXIOM),
        ("extern", _RE_EXTERN),
        ("implemented_by", _RE_IMPLEMENTED_BY),
        ("unsafe", _RE_UNSAFE_DECL),
    ]
    if not allow_opaque:
        rules.append(("opaque", _RE_OPAQUE))
    if not allow_native_decide:
        rules.append(("native_decide", _RE_NATIVE_DECIDE))
    if not allow_sorry:
        rules.append(("sorry", _RE_SORRY))
        rules.append(("admit", _RE_ADMIT))

    findings: list[StaticFinding] = []
    for idx, clean_line in enumerate(stripped_lines):
        line_no = idx + 1
        snippet = raw_lines[idx].strip() if idx < len(raw_lines) else ""
        for kind, pattern in rules:
            if pattern.search(clean_line):
                findings.append(
                    StaticFinding(
                        path=path,
                        line=line_no,
                        kind=kind,
                        snippet=snippet,
                    )
                )
    return findings


def scan_lean_workspace(
    workspace: Path,
    *,
    allow_sorry: bool = False,
    allow_native_decide: bool = False,
    allow_opaque: bool = False,
) -> list[StaticFinding]:
    """Walk a Lean 4 workspace (excluding `.lake/`) and scan all `.lean` files."""
    root = workspace.resolve()
    lean_files: list[tuple[str, Path]] = []

    for dir_path, dirnames, filenames in os.walk(root, followlinks=False):
        if os.path.islink(dir_path):
            dirnames.clear()
            continue

        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_DIR_NAMES
            and not os.path.islink(os.path.join(dir_path, d))
        )

        for name in sorted(filenames):
            if not name.endswith(".lean"):
                continue
            file_path = Path(dir_path) / name
            if file_path.is_symlink():
                continue
            rel = file_path.relative_to(root).as_posix()
            lean_files.append((rel, file_path))

    lean_files.sort(key=lambda item: item[0])

    findings: list[StaticFinding] = []
    for rel, file_path in lean_files:
        text = file_path.read_text(encoding="utf-8", errors="replace")
        findings.extend(
            scan_lean_source(
                text,
                path=rel,
                allow_sorry=allow_sorry,
                allow_native_decide=allow_native_decide,
                allow_opaque=allow_opaque,
            )
        )
    return findings


def validate_axioms(
    axioms: Iterable[str],
    *,
    allow_sorry: bool = False,
) -> tuple[str, ...]:
    """Return sorted tuple of axioms not in the allowed Lean 4 kernel set."""
    allowed = STANDARD_AXIOMS | ({"sorryAx"} if allow_sorry else set())
    disallowed = sorted({ax for ax in axioms if ax not in allowed})
    return tuple(disallowed)


def parse_print_axioms_output(output: str) -> dict[str, tuple[str, ...]]:
    """Parse Lean 4 `#print axioms` output into `{declaration: (axioms...)}`."""
    parsed: dict[str, tuple[str, ...]] = {}

    for match in _RE_DEPENDS_ON_AXIOMS.finditer(output):
        decl = match.group(1).strip()
        raw_list = match.group(2)
        axioms = tuple(
            item.strip() for item in raw_list.split(",") if item.strip()
        )
        parsed[decl] = axioms

    for match in _RE_NO_AXIOMS.finditer(output):
        decl = match.group(1).strip()
        parsed[decl] = ()

    return parsed


def build_audit_source(
    modules: Sequence[str],
    declarations: Sequence[str],
) -> str:
    """Build the `.lean` audit file contents importing modules and printing axioms."""
    lines: list[str] = [f"import {mod.strip()}" for mod in modules if mod.strip()]
    if lines and declarations:
        lines.append("")
    lines.extend(
        f"#print axioms {decl.strip()}" for decl in declarations if decl.strip()
    )
    return "\n".join(lines) + ("\n" if lines else "")


def audit_lean_axioms(
    workspace: Path,
    *,
    modules: Sequence[str],
    declarations: Sequence[str],
    allow_sorry: bool = False,
    timeout: float | None = 300.0,
    run_fn: SubprocessRunner | None = None,
) -> AxiomAuditResult:
    """Generate `.cyclopsctl/tmp/lean-audit.lean`, run `lake env lean`, and validate axioms."""
    root = workspace.resolve()
    audit_file = root / ".cyclopsctl" / "tmp" / "lean-audit.lean"
    audit_file.parent.mkdir(parents=True, exist_ok=True)

    target_decls = [d.strip() for d in declarations if d.strip()]
    source = build_audit_source(modules, target_decls)
    audit_file.write_text(source, encoding="utf-8")

    cmd = ["lake", "env", "lean", str(audit_file)]
    runner = run_fn or run_text
    completed = runner(cmd, cwd=str(root), timeout=timeout)

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    combined = f"{stdout}\n{stderr}" if stderr else stdout
    parsed = parse_print_axioms_output(combined)

    decl_results: list[DeclarationAxioms] = []
    missing: list[str] = []

    if target_decls:
        for decl in target_decls:
            if decl not in parsed:
                missing.append(decl)
                continue
            axioms = parsed[decl]
            disallowed = validate_axioms(axioms, allow_sorry=allow_sorry)
            decl_results.append(
                DeclarationAxioms(
                    declaration=decl,
                    axioms=axioms,
                    disallowed_axioms=disallowed,
                )
            )
    else:
        for decl, axioms in parsed.items():
            disallowed = validate_axioms(axioms, allow_sorry=allow_sorry)
            decl_results.append(
                DeclarationAxioms(
                    declaration=decl,
                    axioms=axioms,
                    disallowed_axioms=disallowed,
                )
            )

    error: str | None = None
    if completed.returncode != 0:
        error = f"lake env lean exited with code {completed.returncode}"
    elif missing:
        error = f"Missing #print axioms output for: {', '.join(missing)}"

    all_decls_ok = all(d.ok for d in decl_results)
    ok = completed.returncode == 0 and not missing and all_decls_ok

    return AxiomAuditResult(
        ok=ok,
        declarations=tuple(decl_results),
        missing_declarations=tuple(missing),
        audit_file=audit_file,
        returncode=completed.returncode,
        stdout=stdout,
        stderr=stderr,
        error=error,
    )
