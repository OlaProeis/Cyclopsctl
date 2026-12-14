# Iteration parse tests

`tests/test_iteration_parse.py` locks iteration-aware PRD parse behavior without the Cursor API: fake `create_agent` / `send_fn` responses, temp project roots, and direct calls to `validate_parse_objective` / `interpret_parse_response`. Maps to `docs/archive/prd-iteration.md` parse acceptance and complements `docs/tasks/parse-prd-objective-validation.md` and `docs/tasks/parse-prd-objective-persist.md`.

## Helpers

| Piece | Role |
|-------|------|
| `_FakeAgent` / `_FakeRun` / `_make_sdk_mocks` | One or two scripted model replies |
| `_sample_task` / `_objective` | Minimal valid task and objective payloads |
| `_seed_objective` | Pre-load `objectives.json` for append/replace cases |
| `_assert_parse_wrote_nothing` | No `tasks.json`, `objectives.json`, or `last-parsed-prd.json` |

## Validation (no SDK)

| Expectation | Tests |
|-------------|--------|
| Iteration off forbids `objective` | `test_iteration_off_rejects_objective_key` |
| Iteration on needs non-empty `tasks` and an `objective` object | `test_empty_tasks_invalid_when_iteration_on`, `test_iteration_on_requires_objective_object` |
| Field rules (`measure`, `check`, `target`, ints, `screen`, `confirmRuns`, `minDelta`, `maxCost`, research path/timeout/`pivotAfter`/`domain`, `deadline`, unknown keys) | `test_objective_field_constraints` |
| Task `attempt` rejected at parse time | `test_task_attempt_rejected_at_parse_time` |

## Repair then no write

`parse_prd_with_cursor` with `allow_iteration=True` retries once via `render_repair_prompt`; a second invalid reply raises `ParsePrdError` matching `repair retry` and leaves store files absent (`_assert_parse_wrote_nothing`).

| Bad reply | Test |
|-----------|------|
| Invalid `direction` | `test_invalid_objective_repairs_once_then_fails` |
| Empty `measure` | `test_empty_measure_repairs_once_then_writes_nothing` |
| `target: null` | `test_null_target_repairs_once_then_writes_nothing` |
| `screen` / numeric fields `null` | `test_null_screen_repairs_once_then_writes_nothing` |

## Persist and rollback

| Expectation | Test |
|-------------|------|
| Valid iteration parse writes tasks, `objectives.json`, and `last-parsed-prd.json`; no `objective` in `tasks.json` | `test_valid_iteration_reply_persists_tasks_and_objective_atomically` |
| Stubbed `write_atomic` failure writes neither tasks nor objective | `test_persist_failure_writes_neither` |
| Append with existing objective: no model call, `ParsePrdError` | `test_persist_append_existing_objective_skips_model` |
| Replace with iteration off deletes objective file | `test_persist_replace_no_iterate_deletes_objective` |
| Omitted `maxFailures` uses `[iteration] max_failures` only | `test_persist_omitted_max_failures_uses_iteration_config_default` |
| Omitted limits use full `[iteration]` section | `test_persist_iteration_defaults_from_config_when_all_omitted` |
| Stated `screen`, `confirmRuns`, `minDelta`, and `maxCost` persist | `test_valid_screen_confirm_runs_min_delta_max_cost_persist` |
| Omitted `confirmRuns`, `minDelta`, and `maxCost` inherit `[iteration]` | `test_omitted_confirm_min_delta_max_cost_inherit_iteration_config` |
| Stated research keys persist | `test_valid_research_objective_keys_persist` |
| Omitted research keys inherit `[iteration]` | `test_omitted_research_keys_inherit_iteration_config` |
| Null research keys repair once and write nothing | `test_null_research_keys_repair_once_then_write_nothing` |

## Command

```bash
python -m pytest tests/test_iteration_parse.py -q
```