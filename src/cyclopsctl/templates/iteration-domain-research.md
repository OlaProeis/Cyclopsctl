## Research domain guidance

- **Exact vs numerical claims:** For number theory, algebra, and combinatorics, prefer exact arithmetic (`fractions.Fraction`, `int`, symbolic or rational checks) over floating-point approximations. For numerical physics or simulation, verify dimensional consistency, conservation laws, and convergence as step size or tolerance shrinks before trusting a score.
- **Falsify before you optimize:** Add adversarial edge-case and counterexample tests (boundaries, degenerate inputs, known hard cases) and run them before treating a higher score as progress.
- **Preserve institutional memory:** Record concise findings, counterexamples, and dead ends in configured `preserve_paths` artifacts so failed hypotheses stay visible across winning-tree restores.
- **Protected invariants:** Never modify paths matched by `protected_paths`; treat them as fixed reference material for the iteration objective.