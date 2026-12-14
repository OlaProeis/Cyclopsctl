# Iteration domain prompt addenda

Optional planner guidance for research and Lean scored-loop objectives. Text lives in bundled templates under `src/cyclopsctl/templates/`; cyclopsctl injects them when `[iteration] domain` (copied onto the objective as `domain`) is `"research"` or `"lean"`.

## Templates

| File | When used |
|------|-----------|
| `iteration-domain-research.md` | `domain == "research"` |
| `iteration-domain-lean.md` | `domain == "lean"` |

`domain == "default"` omits both addenda.

### Research (`iteration-domain-research.md`)

- Prefer exact arithmetic (`fractions.Fraction`, `int`, symbolic checks) for algebraic or number-theoretic claims; for numerical physics, check dimensions, conservation, and convergence before trusting scores.
- Run adversarial edge-case and counterexample tests before treating a higher score as progress.
- Record findings and dead ends in configured `preserve_paths` artifacts so restores do not erase hypothesis history.
- Never modify paths matched by `protected_paths`.

### Lean (`iteration-domain-lean.md`)

- Do not weaken theorems, add custom `axiom`, ship `sorry` in completed targets, or use kernel-bypass tactics (`native_decide`, `@[extern]`, `implemented_by`, `Lean.ofReduceBool`).
- Decompose goals into proved helper lemmas; each round should reduce remaining `sorry` or close a named target.
- Use compiler errors and `#print axioms` before proposing the next change.
- Never modify paths matched by `protected_paths`.

## Planner assembly

`iterate-prompt.md` includes a `{{DOMAIN_GUIDANCE}}` slot (after the task-queue summary). `iteration_plan.py` substitutes the full text of the matching domain template, or an empty string for `default`. See `docs/tasks/iteration-plan-hypothesis.md`.

The same domain files are intended for attempt implementation prompts in `prompt.py` (see `iteration-implementation-prompt.md`).

## Related

- Objective `domain` and config keys: `docs/setup/iteration-config.md`, `docs/tasks/iteration-objectives.md`.
- Planner patch shape and other placeholders: `docs/tasks/iteration-planner-prompt.md`.