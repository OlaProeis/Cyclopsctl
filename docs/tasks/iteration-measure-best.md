# Strict-improvement best updates after measurement

After a successful measure, callers append records and optionally advance `best` using `iteration_objectives.py`. Git ref updates stay with the caller. Stop rules run after the record is saved; see `docs/tasks/iteration-stop-rules.md`.

## Status on first start

`begin_iteration_measurement` sets objective `status` from `pending` to `running` when a measurement attempt starts. `run_iteration_measure` calls it at entry, so a run that only executes `check` still transitions status.

## Strict improvement

`is_strict_improvement(direction, score, best)` returns true when `best` is null (first success), when `direction` is `max` and `score > best.score`, or when `direction` is `min` and `score < best.score`. Equal or worse scores are not improvements.

## Applying a record

`apply_iteration_measurement(objective, measurement, *, tree=None)` appends the measurement to `objective.measurements`. For `ok: true` with a score, it updates `objective.best` only on strict improvement:

| Outcome | `best` |
|---------|--------|
| First strict success | New `BestRecord` (`n`, `score`, `at`) |
| Higher (`max`) or lower (`min`) than prior | Replaced |
| Tie or regression | Unchanged |

When `tree` is passed on an improvement, it is stored on both the measurement and `best`. Otherwise the function reuses `measurement.tree` or the previous `best.tree`. A first improvement with no tree available raises `ObjectivesError`. Failed measurements (`ok: false`) are appended only; they do not touch `best`.

The function returns whether `best` was updated.

## Tests

`tests/test_iteration_measure.py` covers max/min comparisons, ties and regressions leaving `best` unchanged, first success setting `best`, and `pending`→`running` when a check starts.

See also `docs/tasks/iteration-measure.md` and `docs/tasks/iteration-objectives.md`.