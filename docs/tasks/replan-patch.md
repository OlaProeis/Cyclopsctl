# Replan patch validation and apply

Validates a replan agent's `{summary, ops}` reply and writes it in one locked save. Does not run the agent or decide when a gate or stuck replan starts.

## Module

`src/cyclopsctl/phases/replan_patch.py`

| API | Role |
|-----|------|
| `parse_replan_patch` | Parse text or an agent run via `joined_assistant_text` and `extract_json_text` |
| `capture_replan_snapshot` | Byte snapshot of `tasks.json`, tag state, `phases.json`, and `phase-state.json` |
| `apply_replan_patch` | Validate and persist, or reject the whole patch; optional `default_tier` for add ops with neither tier nor complexity (stuck replan passes `medium`) |
| `ReplanPatchError` | Invalid ops, over cap, or snapshot drift |
| `AppliedReplan` | Summary plus edited, added, and deferred ids |

`max_new_tasks` is the caller's `[phases] max_new_tasks` value. `target_phase` must be a name in that tag's `phases.json`.

## Ops

- `edit`: `title`, `description`, `details`, `testStrategy`, `priority`, and `dependencies` on a `pending` task in the target phase. `status` and `phase` cannot be set.
- `add`: a task in the target phase. The id is the current maximum plus one, in op order. `status` is `pending` and `phase` is the target. `ref` is how later ops in the same patch name the new task. Optional `modelTier` (`low` / `medium` / `high`, validated via `normalize_model_tier`) and optional legacy `complexity` (integer 1–10) set `record["modelTier"]` and merge a complexity-report row (tier alone, score alone, or both). When only `complexity` is set, `modelTier` is derived with `legacy_score_to_tier`. `edit` and `defer` never set tiers. Optional cloud fields (`executor`, `executorReason`, `needsRepo`, `resultPath`) follow the rules below.
- `defer`: a `pending` task in the target phase or a later phase becomes `deferred`.

An empty `ops` list is valid and does not write `tasks.json`. Every op needs a non-empty `reason`.

The whole patch is rejected when any op touches a non-`pending` task, names an unknown dependency, depends on itself, points at a later phase, creates a cycle, or adds more tasks than `max_new_tasks`. Rejection does not write `tasks.json`.

## Snapshot

Pass the pre-agent `ReplanSnapshot` into `apply_replan_patch`. Under `task_store_lock`, if any of the four files differs, they are restored from the snapshot and the patch is rejected.

A valid patch updates the tag's task list with one `save_tasks_document` call, keeping other keys on that tag entry.

## Cloud fields on `add` and `edit`

`apply_replan_patch` loads `[cloud]` from project-root `cyclopsctl.toml` when the caller does not pass `cloud_config` (same discovery path as replan prompts).

| Op | Cloud fields |
|----|--------------|
| `add` | May set the four optional cloud fields. Values pass through `normalize_cloud_fields` from `tasks/cloud_fields.py`. |
| `edit` | Must not set `executor`, `executorReason`, `needsRepo`, or `resultPath`; rejection uses `op N (edit) cannot change <field>`. |

An `add` whose task body includes `executor` is rejected when:

- `[cloud] mark_tasks` is false — `cloud marking rule (mark_tasks disabled)`
- `executorReason` is missing or empty — `cloud marking rule (executorReason required)`
- the tag has no task with `executor: "cloud"` in any status — `cloud marking rule (existing cloud task required)` (replan cannot introduce the first cloud task)
- open cloud tasks (`status` not `done` or `cancelled`) are already at `[cloud] max_tasks` — `cloud marking rule (max_tasks)`

Rejections are `ReplanPatchError` strings so gate/stuck replan logs record them like other patch failures.

Model-facing rules for replan patches live in `cloud-task-rules.md` and `replan-context.md` (`{{cloud_task_rules}}`).

## Tests

`tests/test_replan_patch.py` — one save for edit+add+defer, rejection cases leave `tasks.json` byte-identical, `max_new_tasks`, snapshot restore, split assistant reply, cloud add/edit guards (`mark_tasks`, reason, first-cloud, open cap, edit forbidden fields), and `modelTier` / legacy complexity / `default_tier` on add.

## Call paths and `default_tier`

| Caller | `default_tier` |
|--------|----------------|
| Gate replan (`replan_gate.py`) | omitted — adds without tier or complexity get no `modelTier` and no report row |
| Stuck replan (`replan_stuck.py`) | `"medium"` — new tasks missing both fields default to medium tier and a report row |

See `docs/runtime/model-tier.md` for tier helpers and score bands.
