# Parse-prd objective validation

`interpret_parse_response` checks the iteration objective table on a decoded parse reply before tasks are saved. Config default merge and writing `objectives.json` are not part of this check.

## Rules

`validate_parse_objective(payload, allow_iteration=)` in `tasks/parse_prd.py`:

- Iteration off: a top-level `objective` key raises `ParsePrdError` (`objective is not allowed when iteration is off`).
- Iteration on: the reply must be an object with a non-empty `tasks` array and an `objective` object.
- `measure` is required. Optional `check` and `screen` use the same command rule: non-empty, at most 400 characters, no newline. `null` is rejected.
- `direction` must be `max` or `min`.
- Optional `target` must be a finite number (booleans are rejected).
- Optional `maxAttempts`, `plateau`, `maxFailures`, and `confirmRuns` must be integers `>= 1`. `null` is rejected.
- Optional `minDelta` must be a finite number `>= 0`. Optional `maxCost` must be a finite number `> 0`. Booleans and `null` are rejected.
- Optional `protectedPaths` and `preservePaths` are lists of relative POSIX globs (at most 50). `preservePaths` must not cover `.git` or `.cyclopsctl`. When both lists are present they must not share an identical pattern. `null` and non-lists are rejected.
- Optional `checkTimeoutSeconds`, `screenTimeoutSeconds`, and `pivotAfter` are integers `>= 1`. `null` and booleans are rejected.
- Optional `domain` is `default`, `research`, or `lean`. `null` and any other value are rejected.
- Optional `deadline` is `null` or an ISO-8601 instant with a timezone.
- Unknown objective keys are rejected.
- Any task that includes `attempt` is rejected at parse time (`_reject_parse_attempt_fields`).

## Repair

`parse_prd_with_cursor` already retries once via `render_repair_prompt`. When `allow_iteration` is set, that prompt requires the objective object and a non-empty `tasks` array and forbids `attempt`. A second invalid reply raises `ParsePrdError` (`PRD parse failed after repair retry: …`) and writes nothing: no `tasks.json`, `last-parsed-prd.json`, or `objectives.json`. A valid reply is saved by `persist_scaffold_and_objective` (see `docs/tasks/parse-prd-objective-persist.md`).

`ParsePrdError` is re-exported from `cyclopsctl.errors`.

## Tests

`tests/test_iteration_parse.py` — repair-on-bad objective (direction, empty measure, null target, null `screen`, null research keys) then no store writes; iteration off rejects `objective`; empty tasks when iteration is on; field constraints including `screen`, `confirmRuns`, `minDelta`, `maxCost`, path lists, timeouts, `pivotAfter`, and `domain`; and `attempt` rejection. Matrix: `docs/testing/iteration-parse-tests.md`.

## Related docs

- Prompt rules injected when iteration is on: `docs/tasks/iteration-parse-rules.md`
- Saving tasks and the objective: `docs/tasks/parse-prd-objective-persist.md`
- Objective file schema: `docs/tasks/iteration-objectives.md`
- Parse pipeline: `docs/tasks/parse-prd.md`
