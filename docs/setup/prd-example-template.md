# Bundled `prd.example.md` template

`cyclopsctl init` copies `src/cyclopsctl/templates/prd.example.md` to the project root as `prd.example.md`. The repo keeps a **published copy** at the repository root with the same bytes as the template so authors and CI can diff or link without running init.

## Capabilities appendix

The Shorty sample PRD is intentionally **plain**: pre-parse scan sees no phase list, cloud-shaped check, or scored-loop signal while the trigger wording stays inside fenced `markdown` blocks.

The closing section **Asking for phase gates, cloud checks, or a scored loop** documents all three capability families in one place:

| Capability | Fenced examples | Override flags |
|------------|-----------------|----------------|
| Phase gates | `## Phases`, numbered phase headings/items | `--phases` / `--no-phases` |
| Cloud checks | Browser walk-through, clean Ubuntu install | `--mark-cloud` / `--no-mark-cloud` |
| Scored loop | `## Score loop` / `### Iteration`, `leaderboard`, `best score`, until the metric, maximize/minimize the score | `--iterate` / `--no-iterate` |

Shared rules match `resolve_prd_capabilities`:

- Interactive prompts default to **no**; stored answers live in `.cyclopsctl/tasks/capability-choices.json`.
- **`--yes`** on `init` / `bootstrap` / `launch` does **not** answer capability questions.
- Non-interactive runs must pass the explicit flag or parse stops and names it.

The sample `cyclopsctl init` line shows the three-clause stderr form: `PRD capabilities: phases off, cloud marking off, iteration off`.

## Scan wiring

Pattern detail for iteration (and phases/cloud) is in `docs/tasks/prd-capability-scan.md`. Operator questions and flags: `docs/tasks/iteration-capability-prompt.md`, `docs/cli/iteration-capability-flags.md`.

## Tests

`tests/test_init_scaffold.py`:

- `test_prd_example_template_matches_published_copy_and_stays_a_plain_prd` — byte parity between template and root copy; `scan_prd_text` reports `phases`, `cloud`, and `iteration` all false.
- `test_prd_example_template_is_bundled_reference` — smoke strings for the capabilities appendix and `--iterate` / `--no-iterate`.