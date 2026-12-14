# Parse-prd objective persistence

After a valid parse, `persist_scaffold_and_objective` in `tasks/parse_prd.py` writes scaffold tasks and the tag objective together. `tasks.json` does not gain a copy of the objective.

`bootstrap`, `project_setup`, and the native task backend pass `capability.allow_iteration` into `parse_prd`. A stored yes that never reaches the parser writes scaffold tasks only and leaves `objectives.json` absent.

## Lock and rollback

The write holds `task_store_lock` on `tasks.json`. Nested `save_tag_tasks` re-enters that lock. `save_objective` / `delete_objective` then update `.cyclopsctl/tasks/objectives.json`.

If either write raises, both files are restored to the bytes captured before the write (a file that did not exist is removed). `last-parsed-prd.json` is written only after this succeeds. A failure after the model reply therefore leaves both store files unchanged.

## Defaults

Omitted `maxAttempts`, `plateau`, `maxFailures`, `confirmRuns`, `minDelta`, `maxCost`, `protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, and `domain` are filled from `[iteration]` via `parse_iteration_config` (`IterationConfig` defaults 3, 2, 2, 1, 0.0, no `max_cost`, empty path lists, no timeouts, no `pivot_after`, and `domain` `default` when `cyclopsctl.toml` has no section). Omitted `check`, `target`, and `screen` stay absent. Empty path lists, a `default` domain, and unset timeouts are omitted from the JSON by `to_dict`. A new objective is stored as `status: pending`, `reason: null`, `barrenPlans: 0`, empty `measurements`, and `best: null`. `deadline` is stored as `null` when the reply omits it. Default `confirmRuns` (1) and `minDelta` (0.0) are omitted from the JSON by `to_dict`; a non-default copied value is stored so a later TOML edit does not change the objective.

## Replace and append

Before the model call, append mode with iteration on and an existing objective for the tag raises `ParsePrdError`: `Tag <tag> already has an iteration objective. Use a new tag, or --replace.`

Replace mode (`append=False`) overwrites that tag's objective when iteration is on. Replace with iteration off calls `delete_objective` for the tag. Other tags in the file are kept. When the tag was the only entry, the objectives file is removed. Append with iteration off does not delete an existing objective.

## Tests

`tests/test_iteration_parse.py` (`-k persist`): atomic success path, crash stub writes neither file, append guard skips the model, replace with iteration off deletes the objective, omitted `maxFailures` / full `[iteration]` defaults, stated `screen` / `confirmRuns` / `minDelta` / `maxCost` and the six research keys, omitted numeric and research fields inheriting `[iteration]`, and `tasks.json` has no `objective` key. Matrix: `docs/testing/iteration-parse-tests.md`.

## Related docs

- Reply validation (no defaults, no write): `docs/tasks/parse-prd-objective-validation.md`
- Objective file schema: `docs/tasks/iteration-objectives.md`
- `[iteration]` defaults: `docs/setup/iteration-config.md`
