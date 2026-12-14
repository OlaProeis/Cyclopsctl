## Lean domain guidance

- **No proof shortcuts:** Do not weaken theorem statements, add custom `axiom`, leave `sorry` in completed proof targets, or rely on kernel-bypass tactics (`native_decide`, `@[extern]`, `implemented_by`, `Lean.ofReduceBool`).
- **Decompose and prove:** Break hard goals into reusable helper lemmas that compile cleanly; each round should measurably reduce remaining `sorry` count or close a named target.
- **Read diagnostics first:** Inspect Lean compiler errors, type mismatches, and `#print axioms` output before proposing the next tactic or refactor — unexpected axioms or `sorry` in dependencies invalidate the attempt.
- **Protected invariants:** Never modify paths matched by `protected_paths`.