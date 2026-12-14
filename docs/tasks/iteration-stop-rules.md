# Iteration stop rules after a saved measurement

`apply_iteration_measurement` appends the record, updates `best` on a strict improvement, then applies the first matching stop rule. `record_iteration_measurement` in `iteration_measure.py` is the same step and returns `(best_updated, stop_reason)`. Neither path calls the planner or restores a worktree.

## Streaks

| Helper | Count |
|--------|--------|
| `plateau_streak` | `ok: true` records with `n` greater than `best.n`. With no `best`, every success counts. Failures are skipped and do not reset the count. |
| `failure_streak` | Trailing `ok: false` records. A success ends the streak. |

## First matching reason

`matching_stop_reason` / `apply_iteration_stop` set `status=done` and `reason` in this order:

1. **attempts** — `len(measurements) >= maxAttempts`. Wins when the same record also matches a later rule.
2. **failures** — trailing failure streak `>= maxFailures`.
3. **target** — this measurement strictly improved `best` and the updated `best` meets `target` (`max`: `best.score >= target`, `min`: `best.score <= target`). A regression that is still past `target` does not match.
4. **budget** — `maxCost` is set and `total_cost(measurements) >= maxCost` (summing `cost` across both `ok: true` and `ok: false` measurements).
5. **plateau** — plateau streak `>= plateau`.
6. **deadline** — aware `now` is at or past the objective deadline.

`clock` (or `now`) supplies the deadline instant. A deadline of `null` skips the clock. An objective that is already `done` or `stopped` is left unchanged. Saving a measurement does not by itself move `pending` to `running`; `begin_iteration_measurement` still does that when a measure run starts.

## Tests

`tests/test_iteration_measure.py` covers attempt-over-plateau/failures/target priority, streak helpers, two trailing failures, plateau ignoring failures, target only after a strict improvement (including worse score past target), and a deadline with a fake clock. Matrix: `docs/testing/iteration-measure-tests.md`.

See also `docs/tasks/iteration-measure-best.md`.
