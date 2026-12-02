# Capability choices (`.cyclopsctl/tasks/capability-choices.json`)

Per-tag answers from pre-parse PRD capability resolution live beside the native task store. `load_capability_choice` / `save_capability_choice` in `prd_capabilities.py` read and write the file under the task-store lock (`task_store_lock`).

## Schema (version `1`)

Top level:

| Field | Type |
|-------|------|
| `version` | Must be `1` |
| `tags` | Object keyed by tag name |

Each tag entry:

| JSON key | `CapabilityChoice` field | Notes |
|----------|--------------------------|--------|
| `allowPhases` | `allow_phases` | Required boolean |
| `markCloud` | `mark_cloud` | Required boolean |
| `allowIteration` | `allow_iteration` | Always written on save; **missing on load defaults to `false`** (pre-iteration files) |
| `prdSha256` | `prd_sha256` | SHA-256 of PRD bytes when the choice was stored |

Non-boolean flags or an invalid `prdSha256` raise `PrdCapabilityError`. `refresh_capability_prd_hash` updates only `prdSha256` after a warning rewrite so phase/cloud/iteration answers are not re-prompted.

## What uses the file today

- **Phases and cloud:** `resolve_prd_capabilities` prompts when scan signals are present, then saves; matching hash reuses stored answers (see `docs/tasks/parse-prd.md`).
- **Cloud replan:** `cloud_config_for_replan` honors stored `markCloud` when `[cloud] mark_tasks` is on.
- **Iteration:** `resolve_prd_capabilities` asks, stores, and reprints `allowIteration` (see `docs/tasks/iteration-capability-prompt.md`). Scan signals are in `docs/tasks/prd-capability-scan.md`. Parser flags `--iterate` / `--no-iterate` are a later task.

## Tests

`tests/test_prd_capabilities.py` — legacy v1 entries without `allowIteration`, round-trip save, and invalid `allowIteration` type. Matrix: `docs/testing/prd-capabilities-tests.md`.