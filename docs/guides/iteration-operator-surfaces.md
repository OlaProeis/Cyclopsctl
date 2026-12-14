# Iteration operator surfaces

User-facing entry points for scored-loop tags (`allowIteration` on parse). Loop behavior lives under `docs/tasks/iteration.md` and the `docs/tasks/iteration-*.md` modules; this page maps **where operators and IDE agents read** without digging into implementation.

## Three layers (keep in sync)

| Surface | What operators learn |
|---------|----------------------|
| `README.md` | Command table rows **`cyclopsctl iterate status`**, **`cyclopsctl lean check`** / **`lean measure`** (linked to `docs/cli/lean-cli.md`); scored-loop section notes research/`[iteration]` keys; `iterate stop` restores the winning tree without moving `HEAD`; [Phase gates and cloud checks](#phase-gates-and-cloud-checks) covers `--iterate` / `--no-iterate` |
| `docs/tasks/iteration.md` | Operator hub: capability question, objectives file, scaffold vs attempt tasks, measure/plan loop, research/Lean fields (`protected_paths`, validity, hypothesis/pivot/domain), stop reasons, winning-tree restore, iterate and lean CLI |
| `.cursor/skills/cyclopsctl/SKILL.md` | Identical **Iteration mode (scored loop)** section in repo and `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` (`protected_paths`, `preserve_paths`, `pivot_after`, `domain`, measure `valid`/`constraints`, plus `lean check` / `lean measure` without API key) |
| `prd.example.md` | Fenced v2 and research/Lean iteration examples under `### Iteration (scored loop)`; see `docs/setup/prd-example-template.md` |

`cyclopsctl.toml.example` documents `[iteration]` keys; `docs/setup/cli-configuration.md` covers TOML and capability flags.

## Operator playbook (skill summary)

| Situation | Action |
|-----------|--------|
| Inspect score, caps, winning ref | `cyclopsctl iterate status [--format json] --project-root <root>` |
| Halt loop and restore winner | `cyclopsctl iterate stop [--yes]` (no `CURSOR_API_KEY`; refuses during agent session or active run) |
| Lean workspace check / score JSON | `cyclopsctl lean check` / `lean measure` (no `CURSOR_API_KEY`; iteration scored-loop SKILL table) |
| Enable loop at parse | Answer yes to the scored-loop question, or pass `--iterate` on `init` / `bootstrap` / `launch` (`--yes` does not answer) |
| Plain PRD / no loop | Default no; `--no-iterate` on non-interactive parse |

Scaffold tasks use the normal implement → verify → update cycle. Planner **attempt** tasks skip per-task verify/update; a worse or tying score may restore the worktree from `best.tree` without moving **HEAD**.

## Content tests

`tests/test_readme_docs.py` — README command table (`iterate status`, `lean check` / `lean measure`, link to `docs/cli/lean-cli.md`); `test_docs_index_links_iteration_overview` links `docs/tasks/iteration.md` and `cli/lean-cli.md`.

`tests/test_init_scaffold.py` and `tests/test_reference_sync.py` — `prd.example.md` byte parity, plain-PRD scan, SKILL iteration section parity, and `render_installed_reference` for the skill.

Keep both SKILL copies aligned when editing iteration operator text (template uses `{{PROJECT_ROOT}}`, committed copy uses `.`).

## Related hubs

- `docs/guides/user-documentation.md` — README and skill layout
- `docs/tasks/iteration-cli.md` — `status` / `stop` flags and guards
- `docs/archive/prd-iteration.md` — product PRD