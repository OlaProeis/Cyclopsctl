"""Lean 4 Lake runner, static cheat scanner, kernel axiom auditor, and scorer."""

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

_LEAN_NAME = r"(?:[A-Za-z_][\w']*|«[^»]+»)"
_RE_NAMESPACE = re.compile(rf"^[ \t]*namespace\s+({_LEAN_NAME})\s*$")
_RE_NAMESPACE_END = re.compile(rf"^[ \t]*end(?:\s+({_LEAN_NAME}))?\s*$")
_RE_THEOREM_OR_LEMMA = re.compile(
    rf"^[ \t]*(?:(?:private|protected|noncomputable|partial|unsafe)\s+)*"
    rf"(theorem|lemma)\s+({_LEAN_NAME})\b"
)
_RE_OF_REDUCE_BOOL = re.compile(r"\bLean\.ofReduceBool\b")
_RE_TRUST_COMPILER = re.compile(r"\bLean\.trustCompiler\b")

_CHEAT_FINDING_KINDS: frozenset[str] = frozenset(
    {
        "axiom",
        "extern",
        "implemented_by",
        "unsafe",
        "opaque",
        "native_decide",
    }
)

InterruptCheck = Callable[[], bool]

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


class LeanWorkspaceError(Exception):
    """Raised when a Lake workspace cannot be resolved."""


@dataclass(frozen=True)
class LakeBuildResult:
    """Result of one ``lake build`` invocation."""

    ok: bool
    returncode: int
    stdout: str
    stderr: str
    error: str | None = None
    timed_out: bool = False
    interrupted: bool = False


@dataclass(frozen=True)
class LeanDecl:
    """A ``theorem`` or ``lemma`` found in a Lean source file."""

    kind: str
    name: str
    module: str
    path: str
    line: int
    body: str

    @property
    def qualified_name(self) -> str:
        if self.module:
            return f"{self.module}.{self.name}"
        return self.name


@dataclass(frozen=True)
class LeanCheckReport:
    """Structured ``lean_check`` report, including a process-style exit status."""

    ok: bool
    exit_code: int
    workspace: Path
    build: LakeBuildResult
    findings: tuple[StaticFinding, ...]
    theorems: tuple[str, ...]
    axiom_audit: AxiomAuditResult | None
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


def resolve_lake_workspace(project_root: Path, lean_dir: str = ".") -> Path:
    """Resolve ``project_root / lean_dir`` and require a Lake manifest."""
    root = (Path(project_root) / lean_dir).resolve()
    if not root.is_dir():
        raise LeanWorkspaceError(f"Lean directory does not exist: {root}")
    has_manifest = (root / "lakefile.lean").is_file() or (root / "lakefile.toml").is_file()
    if not has_manifest:
        raise LeanWorkspaceError(
            f"No lakefile.lean or lakefile.toml in Lake workspace: {root}"
        )
    return root


def _module_name_for_file(workspace: Path, file_path: Path) -> str:
    rel = file_path.resolve().relative_to(workspace.resolve()).as_posix()
    if rel.endswith(".lean"):
        rel = rel[: -len(".lean")]
    return rel.replace("/", ".")


def _iter_theorem_lemma_decls(source: str) -> list[tuple[str, str, int, str]]:
    """Return ``(kind, namespace-qualified name, line, body)`` for theorems and lemmas."""
    stripped = strip_lean_comments_and_strings(source)
    lines = stripped.splitlines()
    ns_stack: list[str] = []
    decls: list[tuple[str, str, int, str]] = []
    current: tuple[str, str, int, list[str]] | None = None

    def close_current() -> None:
        nonlocal current
        if current is None:
            return
        kind, name, line_no, body_lines = current
        decls.append((kind, name, line_no, "\n".join(body_lines)))
        current = None

    for idx, line in enumerate(lines):
        ns_match = _RE_NAMESPACE.match(line)
        end_match = _RE_NAMESPACE_END.match(line)
        decl_match = _RE_THEOREM_OR_LEMMA.match(line)
        if ns_match or end_match or decl_match:
            close_current()
        if ns_match:
            ns_stack.append(ns_match.group(1))
            continue
        if end_match:
            ended = end_match.group(1)
            if ended and ended in ns_stack:
                while ns_stack and ns_stack[-1] != ended:
                    ns_stack.pop()
                if ns_stack:
                    ns_stack.pop()
            elif ns_stack:
                ns_stack.pop()
            continue
        if decl_match:
            kind = decl_match.group(1)
            local_name = decl_match.group(2)
            qualified = ".".join([*ns_stack, local_name])
            current = (kind, qualified, idx + 1, [line])
            continue
        if current is not None:
            current[3].append(line)
    close_current()
    return decls


def iter_lean_declarations(workspace: Path) -> list[LeanDecl]:
    """Collect theorem and lemma declarations under a Lake workspace."""
    root = workspace.resolve()
    decls: list[LeanDecl] = []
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
            module = _module_name_for_file(root, file_path)
            text = file_path.read_text(encoding="utf-8", errors="replace")
            for kind, qual_name, line_no, body in _iter_theorem_lemma_decls(text):
                decls.append(
                    LeanDecl(
                        kind=kind,
                        name=qual_name,
                        module=module,
                        path=rel,
                        line=line_no,
                        body=body,
                    )
                )
    decls.sort(key=lambda item: (item.path, item.line, item.qualified_name))
    return decls


def discover_target_theorems(
    workspace: Path,
    *,
    theorems: Sequence[str] = (),
    statements_dir: str | None = None,
) -> tuple[str, ...]:
    """Resolve target theorems from explicit names and/or a statements directory."""
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in theorems:
        name = raw.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        ordered.append(name)

    if statements_dir is not None and str(statements_dir).strip():
        root = workspace.resolve()
        statements_root = (root / statements_dir).resolve()
        try:
            statements_root.relative_to(root)
        except ValueError as exc:
            raise LeanWorkspaceError(
                f"statements dir escapes the Lake workspace: {statements_dir}"
            ) from exc
        if not statements_root.is_dir():
            raise LeanWorkspaceError(
                f"statements dir does not exist: {statements_root}"
            )
        prefix = statements_root.relative_to(root).as_posix()
        for decl in iter_lean_declarations(root):
            if decl.kind != "theorem":
                continue
            if not _path_under_statements(decl.path, prefix):
                continue
            if decl.qualified_name in seen:
                continue
            seen.add(decl.qualified_name)
            ordered.append(decl.qualified_name)
    return tuple(ordered)


def _path_under_statements(rel_path: str, prefix: str) -> bool:
    if prefix in ("", "."):
        return True
    if prefix.endswith(".lean"):
        return rel_path == prefix
    folder = prefix.rstrip("/")
    return rel_path == folder or rel_path.startswith(folder + "/")


def _modules_for_theorems(theorems: Sequence[str]) -> list[str]:
    modules: list[str] = []
    for name in theorems:
        if "." not in name:
            continue
        module = name.rsplit(".", 1)[0]
        if module not in modules:
            modules.append(module)
    return modules


def _decode_output(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def run_lake_build(
    workspace: Path,
    *,
    targets: Sequence[str] = (),
    timeout: float | None = 300.0,
    run_fn: SubprocessRunner | None = None,
    interrupt: InterruptCheck | None = None,
) -> LakeBuildResult:
    """Run ``lake build`` in ``workspace`` via ``subprocess_util`` (or ``run_fn``)."""
    if interrupt is not None and interrupt():
        return LakeBuildResult(
            ok=False,
            returncode=130,
            stdout="",
            stderr="",
            error="interrupted",
            interrupted=True,
        )

    cmd = ["lake", "build", *[t for t in targets if t]]
    runner = run_fn or run_text
    try:
        completed = runner(cmd, cwd=str(workspace), timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return LakeBuildResult(
            ok=False,
            returncode=124,
            stdout=_decode_output(getattr(exc, "stdout", None)),
            stderr=_decode_output(getattr(exc, "stderr", None)),
            error=f"lake build timed out after {timeout}s",
            timed_out=True,
        )
    except OSError as exc:
        return LakeBuildResult(
            ok=False,
            returncode=1,
            stdout="",
            stderr="",
            error=str(exc),
        )

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    ok = completed.returncode == 0
    error = None if ok else f"lake build exited with code {completed.returncode}"
    return LakeBuildResult(
        ok=ok,
        returncode=completed.returncode,
        stdout=stdout,
        stderr=stderr,
        error=error,
    )


def lean_check(
    project_root: Path,
    *,
    lean_dir: str = ".",
    targets: Sequence[str] = (),
    theorems: Sequence[str] = (),
    statements_dir: str | None = None,
    allow_sorry: bool = False,
    allow_native_decide: bool = False,
    allow_opaque: bool = False,
    timeout: float | None = 300.0,
    run_fn: SubprocessRunner | None = None,
    interrupt: InterruptCheck | None = None,
) -> LeanCheckReport:
    """Build, scan for forbidden syntax, then audit kernel axioms for target theorems."""
    workspace = resolve_lake_workspace(project_root, lean_dir)
    target_theorems = discover_target_theorems(
        workspace,
        theorems=theorems,
        statements_dir=statements_dir,
    )
    build = run_lake_build(
        workspace,
        targets=targets,
        timeout=timeout,
        run_fn=run_fn,
        interrupt=interrupt,
    )

    findings: tuple[StaticFinding, ...] = ()
    audit: AxiomAuditResult | None = None
    if not build.interrupted and not build.timed_out:
        findings = tuple(
            scan_lean_workspace(
                workspace,
                allow_sorry=allow_sorry,
                allow_native_decide=allow_native_decide,
                allow_opaque=allow_opaque,
            )
        )
        if build.ok and target_theorems:
            if interrupt is not None and interrupt():
                build = LakeBuildResult(
                    ok=False,
                    returncode=130,
                    stdout=build.stdout,
                    stderr=build.stderr,
                    error="interrupted",
                    interrupted=True,
                )
            else:
                audit = audit_lean_axioms(
                    workspace,
                    modules=_modules_for_theorems(target_theorems),
                    declarations=target_theorems,
                    allow_sorry=allow_sorry,
                    timeout=timeout,
                    run_fn=run_fn,
                )

    errors: list[str] = []
    if build.error:
        errors.append(build.error)
    if findings:
        errors.append(f"{len(findings)} forbidden construct(s)")
    if audit is not None and not audit.ok:
        errors.append(audit.error or "forbidden axioms")

    ok = build.ok and not findings and (audit is None or audit.ok)
    if build.interrupted:
        exit_code = 130
    elif build.timed_out:
        exit_code = 124
    elif ok:
        exit_code = 0
    else:
        exit_code = 1

    return LeanCheckReport(
        ok=ok,
        exit_code=exit_code,
        workspace=workspace,
        build=build,
        findings=findings,
        theorems=target_theorems,
        axiom_audit=audit,
        error="; ".join(errors) if errors else None,
    )


def _body_has_sorry(body: str) -> bool:
    stripped = strip_lean_comments_and_strings(body)
    return bool(_RE_SORRY.search(stripped) or _RE_ADMIT.search(stripped))


def _body_passes_static_scan(
    body: str,
    *,
    allow_native_decide: bool,
    allow_opaque: bool,
) -> bool:
    findings = scan_lean_source(
        body,
        allow_sorry=True,
        allow_native_decide=allow_native_decide,
        allow_opaque=allow_opaque,
    )
    return not findings


def _count_token(pattern: re.Pattern[str], text: str) -> int:
    return len(pattern.findall(text))


def lean_measure(
    project_root: Path,
    *,
    lean_dir: str = ".",
    targets: Sequence[str] = (),
    theorems: Sequence[str] = (),
    statements_dir: str | None = None,
    allow_native_decide: bool = False,
    allow_opaque: bool = False,
    timeout: float | None = 300.0,
    run_fn: SubprocessRunner | None = None,
    interrupt: InterruptCheck | None = None,
) -> dict[str, object]:
    """Score Lean progress after ``lake build``.

    ``score = 100.0 * targets_proved + 5.0 * lemmas_proved - 2.0 * sorry_count``.
    ``valid`` is false when cheat violations or forbidden axioms are present.
    """
    workspace = resolve_lake_workspace(project_root, lean_dir)
    target_names = discover_target_theorems(
        workspace,
        theorems=theorems,
        statements_dir=statements_dir,
    )
    target_set = set(target_names)
    build = run_lake_build(
        workspace,
        targets=targets,
        timeout=timeout,
        run_fn=run_fn,
        interrupt=interrupt,
    )

    decls = iter_lean_declarations(workspace)
    sorry_count = 0
    cheat_violations = 0
    lemmas_proved = 0
    proved_names: set[str] = set()

    root = workspace.resolve()
    lean_files: list[Path] = []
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
            if name.endswith(".lean"):
                file_path = Path(dir_path) / name
                if not file_path.is_symlink():
                    lean_files.append(file_path)

    for file_path in lean_files:
        text = file_path.read_text(encoding="utf-8", errors="replace")
        stripped = strip_lean_comments_and_strings(text)
        rel = file_path.relative_to(root).as_posix()
        findings = scan_lean_source(
            text,
            path=rel,
            allow_sorry=True,
            allow_native_decide=allow_native_decide,
            allow_opaque=allow_opaque,
        )
        cheat_violations += sum(1 for f in findings if f.kind in _CHEAT_FINDING_KINDS)
        sorry_count += _count_token(_RE_SORRY, stripped) + _count_token(_RE_ADMIT, stripped)
        cheat_violations += _count_token(_RE_OF_REDUCE_BOOL, stripped)
        cheat_violations += _count_token(_RE_TRUST_COMPILER, stripped)

    for decl in decls:
        if decl.kind == "lemma" or (
            decl.kind == "theorem" and decl.qualified_name not in target_set
        ):
            if _body_has_sorry(decl.body):
                continue
            if not _body_passes_static_scan(
                decl.body,
                allow_native_decide=allow_native_decide,
                allow_opaque=allow_opaque,
            ):
                continue
            lemmas_proved += 1
        elif decl.kind == "theorem" and not _body_has_sorry(decl.body):
            proved_names.add(decl.qualified_name)

    forbidden_axioms = False
    audited_ok: set[str] = set()
    if build.ok and target_names and not build.interrupted:
        audit = audit_lean_axioms(
            workspace,
            modules=_modules_for_theorems(target_names),
            declarations=target_names,
            allow_sorry=False,
            timeout=timeout,
            run_fn=run_fn,
        )
        forbidden_axioms = any(not item.ok for item in audit.declarations)
        for item in audit.declarations:
            if item.ok:
                audited_ok.add(item.declaration)

    source_theorems = {decl.qualified_name for decl in decls if decl.kind == "theorem"}
    if build.ok:
        targets_proved = 0
        for name in target_names:
            if name not in audited_ok:
                continue
            if name in source_theorems and name not in proved_names:
                continue
            targets_proved += 1
    else:
        targets_proved = 0

    no_forbidden_syntax = cheat_violations == 0
    no_cheat_axioms = not forbidden_axioms
    valid = no_forbidden_syntax and no_cheat_axioms
    score = 100.0 * targets_proved + 5.0 * lemmas_proved - 2.0 * sorry_count

    return {
        "score": score,
        "valid": valid,
        "constraints": {
            "build_ok": build.ok,
            "no_cheat_axioms": no_cheat_axioms,
            "no_forbidden_syntax": no_forbidden_syntax,
        },
        "parts": {
            "targets_total": len(target_names),
            "targets_proved": targets_proved,
            "lemmas_proved": lemmas_proved,
            "sorry_count": sorry_count,
            "cheat_violations": cheat_violations,
        },
    }
