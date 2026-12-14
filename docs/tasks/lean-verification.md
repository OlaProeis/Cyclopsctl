# Lean 4 Static Cheat Scanner and Kernel Axiom Auditor

Module: `src/cyclopsctl/lean.py`  
Tests: `tests/test_lean.py`

## Overview

`cyclopsctl.lean` provides two offline-testable verification primitives for Lean 4 workspaces:

1. **Static `.lean` source scanner** — strips Lean 4 line comments (`-- ...`), nested block/doc comments (`/- ... -/`), and string literals while preserving line numbers, then flags forbidden constructs across a workspace (excluding `.lake/`, `.git/`, and `.cyclopsctl/`).
2. **Kernel axiom auditor** — generates `.cyclopsctl/tmp/lean-audit.lean` with `import` and `#print axioms <decl>` statements, executes `lake env lean <audit_file>` via an injectable subprocess runner (defaulting to `cyclopsctl.subprocess_util.run_text`), parses the output, and validates axioms against the allowed kernel set.

## Static Scanner

- `strip_lean_comments_and_strings(source: str) -> str`: replaces comment and string characters with spaces while preserving `\n` so line numbers remain exact.
- `scan_lean_source(source, *, path="<memory>", allow_sorry=False, allow_native_decide=False, allow_opaque=False) -> list[StaticFinding]`: flags:
  - `axiom ` declarations (`kind="axiom"`)
  - `@[extern` attributes (`kind="extern"`)
  - `implemented_by` (`kind="implemented_by"`)
  - `unsafe def` / `unsafe theorem` (`kind="unsafe"`)
  - `opaque ` (`kind="opaque"`, unless `allow_opaque=True`)
  - `native_decide` (`kind="native_decide"`, unless `allow_native_decide=True`)
  - `sorry` and `admit` (`kind="sorry"` / `"admit"`, unless `allow_sorry=True`)
- `scan_lean_workspace(workspace, ...) -> list[StaticFinding]`: walks `*.lean` files in deterministic POSIX-relative order, skipping `.lake/`, `.git/`, `.cyclopsctl/`, and symlinks.

## Kernel Axiom Auditor

- `STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})`
- `validate_axioms(axioms, *, allow_sorry=False) -> tuple[str, ...]`: returns sorted disallowed axioms. Rejects `sorryAx` (unless `allow_sorry=True`), `Lean.ofReduceBool`, `Lean.trustCompiler`, and any custom/unrecognized axiom.
- `parse_print_axioms_output(output: str) -> dict[str, tuple[str, ...]]`: parses both `'<decl>' depends on axioms: [...]` and `'<decl>' does not depend on any axioms`.
- `build_audit_source(modules, declarations) -> str`: renders `import <mod>` and `#print axioms <decl>` lines.
- `audit_lean_axioms(workspace, *, modules, declarations, allow_sorry=False, timeout=300.0, run_fn=None) -> AxiomAuditResult`: writes `.cyclopsctl/tmp/lean-audit.lean`, invokes `["lake", "env", "lean", str(audit_file)]`, and returns `AxiomAuditResult` with per-declaration `DeclarationAxioms`, `missing_declarations`, and `ok`.

`lean_check` and `lean_measure` call these helpers after `lake build`. See `docs/tasks/lean-check-measure.md`.
