# Optional `phase` on task records

Task objects in `.cyclopsctl/tasks/tasks.json` may carry an optional **`phase`** string that names which pipeline phase owns the work (for example `orient` or `calibrate`). This field does not change task selection today; it is preserved through parse normalization and store validation so later phase-gate work can rely on it.

## Parse normalization

`src/cyclopsctl/tasks/parse_prd.py` — `_normalize_task_record` and `validate_parsed_tasks`:

| Input | Result |
|-------|--------|
| Non-empty string | Stripped and kept on the normalized record |
| Missing / `null` | Key omitted |
| Empty or whitespace-only | Key omitted (same convention as optional `manualVerification`) |
| Non-string | `TaskStoreValidationError` |

Unknown fields are still dropped at normalize time; only `KNOWN_OPTIONAL_FIELDS` in `parse_prd.py` (including `phase` and cloud keys — see `docs/tasks/parse-prd-cloud-fields.md`) survive.

## Store validation

`src/cyclopsctl/tasks/store.py`:

| API | Role |
|-----|------|
| `optional_task_phase_from_raw` | Shared parse/store helper: strip, reject non-string, return `None` when empty |
| `validate_stored_task_optional_fields` | Require non-empty string when `phase` key is present |
| `_validate_tasks_document` | Runs optional-field validation on every task in every tag on load and save |

Persisted queues with `"phase": ""` fail validation on `load_tasks_document` / `save_tasks_document`.

## CLI and persistence paths

- PRD parse → `parse_tasks_response` → `validate_parsed_tasks` → `persist_parsed_tasks` keeps `phase` on the written queue.
- `cyclopsctl tasks list` (Rich, `--plain-table`, and JSON summaries) surfaces `phase` when set; table/plain use `—` for unphased tasks (`format_list_table`, `format_list_plain`, `_summary_task_dict`).
- `cyclopsctl tasks show --format json` returns the stored record via `_show_task_record` (full dict, including `phase` when set); plain `show` prints `Phase: …` via `TaskShowDetail.phase` and `format_show_plain`.

## Out of scope (later tasks)

- Membership of `phase` in `phases.json`
- Cross-phase dependency rules at run startup
- Phase-aware `next` / selection

## Tests

`tests/test_parse_prd.py` — `pytest tests/test_parse_prd.py -k phase`