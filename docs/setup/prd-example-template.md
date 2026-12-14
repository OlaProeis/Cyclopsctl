# Bundled `prd.example.md` template

`cyclopsctl init` copies `src/cyclopsctl/templates/prd.example.md` to the project root as `prd.example.md`. The repo keeps a **published copy** at the repository root with the same bytes as the template so authors and CI can diff or link without running init.

`cyclopsctl doctor`, `launch`, and `run` later rewrite that project copy when its text differs from the template in the cyclopsctl package that is running. A copy that already matches is left untouched. See `docs/workflow/reference-file-sync.md`.

## Capabilities appendix

The Shorty sample PRD is intentionally **plain**: pre-parse scan sees no phase list, cloud-shaped check, or scored-loop signal while the trigger wording stays inside fenced `markdown` blocks.

The closing section **Asking for phase gates, cloud checks, or a scored loop** documents all three capability families in one place:

| Capability | Fenced examples | Override flags |
|------------|-----------------|----------------|
| Phase gates | `## Phases`, numbered phase headings/items | `--phases` / `--no-phases` |
| Cloud checks | Browser walk-through, clean Ubuntu install | `--mark-cloud` / `--no-mark-cloud` |
| Scored loop | `## Score loop` / `### Iteration`, `leaderboard`, `best score`, until the metric, maximize/minimize the score | `--iterate` / `--no-iterate` |

Under **`### Iteration (scored loop)`**, fenced examples also show iteration v2 and research/Lean knobs: PRD wording with `screen`, `confirm_runs`, `min_delta`, and `max_cost`; matching `[iteration]` TOML (`protected_paths`, `preserve_paths`, `pivot_after`, `domain`); and `cyclopsctl lean check` / `lean measure` without a `--project-root` flag (defaults to cwd). All trigger phrases stay inside fences so the published file still scans plain.

**Reference sync:** do not put `--project-root .` in `prd.example.md`. `workflow_gen._canonicalize_reference` folds that spelling to `{{PROJECT_ROOT}}`, which no longer matches the bundled template, so doctor/launch/run would rewrite the copy every time.

Shared rules match `resolve_prd_capabilities`:

- Interactive prompts default to **no**; stored answers live in `.cyclopsctl/tasks/capability-choices.json`.
- **`--yes`** on `init` / `bootstrap` / `launch` does **not** answer capability questions.
- Non-interactive runs must pass the explicit flag or parse stops and names it.

The sample `cyclopsctl init` line shows the three-clause stderr form: `PRD capabilities: phases off, cloud marking off, iteration off`.

## Scan wiring

Pattern detail for iteration (and phases/cloud) is in `docs/tasks/prd-capability-scan.md`. Operator questions and flags: `docs/tasks/iteration-capability-prompt.md`, `docs/cli/iteration-capability-flags.md`.

## Tests

`tests/test_init_scaffold.py`:

- `test_prd_example_template_matches_published_copy_and_stays_a_plain_prd` — byte parity between template and root copy; `scan_prd_text` reports `phases`, `cloud`, and `iteration` all false; fenced `domain = "research"` / `"lean"` examples present.
- `test_prd_example_template_is_bundled_reference` — smoke strings for the capabilities appendix, `--iterate` / `--no-iterate`, `protected_paths`, and `cyclopsctl lean check`.
- `test_operator_skill_iteration_examples_match_template` — iteration section body matches between committed and template SKILL (project-root placeholder normalized).