# Iteration objectives (`.cyclopsctl/tasks/objectives.json`)

One scored-loop objective per tag lives outside `tasks.json`. `load_objective` / `save_objective` in `iteration_objectives.py` read and write the file. Save holds `task_store_lock` on the objectives path and uses `write_atomic`. A missing file, or a tag with no entry, means there is no objective (`None`). Corrupt JSON or a schema mismatch raises `ObjectivesCorruptError`.

Parse writers and loop mutators are not in this module. Callers persist a full `IterationObjective`; save re-validates via `to_dict` / `from_dict` and keeps other tags already in the file.

## Schema (version `1`)

Top level keys are only `version` (`1`) and `tags` (object keyed by non-empty tag name). Tags are written in sorted key order.

Each tag entry (`IterationObjective`):

| JSON key | Field | Rules |
|----------|--------|--------|
| `measure` | `measure` | Required command: non-empty, at most 400 characters, no newline |
| `check` | `check` | Optional; same command rules when present |
| `direction` | `direction` | `max` or `min` |
| `target` | `target` | Optional finite number when present |
| `maxAttempts` | `max_attempts` | Integer `>= 1` |
| `plateau` | `plateau` | Integer `>= 1` |
| `maxFailures` | `max_failures` | Required integer `>= 1` (omitting it is invalid) |
| `deadline` | `deadline` | `null` or an ISO-8601 instant with a timezone (`Z` accepted) |
| `status` | `status` | `pending`, `running`, `done`, or `stopped` |
| `reason` | `reason` | Required terminal reason when status is `done` or `stopped` (`attempts`, `failures`, `target`, `plateau`, `deadline`, `planner`, `operator`); must be `null` otherwise |
| `barrenPlans` | `barren_plans` | Integer `>= 0` |
| `measurements` | `measurements` | List; index must equal `n` |
| `best` | `best` | `null` or `{n, score, tree, at}` |

Unknown keys on the document or an objective are rejected. `check` and `target` are the only optional objective keys; they are omitted from `to_dict` when unset.

### Measurements

`ok: true` requires `score` (finite number) and must not include `error`. `ok: false` requires a non-empty single-line `error` and must not include `score`. Both shapes require `n`, `ok`, `parts`, `log`, `at`, and `tree`.

- `parts`: object, at most 20 keys; values are finite numbers or strings (booleans rejected).
- `log`: `null` or a project-relative path (no absolute path, no `..`).
- `at`: timezone-aware ISO-8601 instant.
- `tree`: `null` or a commit SHA with no whitespace. `best.tree` is required (not null).

## Tests

`tests/test_iteration_objectives.py` covers round-trip, a missing file, an invalid version, a bad measurement score, and check/target validation.
