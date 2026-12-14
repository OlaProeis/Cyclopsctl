# Iteration confirm-on-win

After the initial `measure` stage in `run_iteration_measure` exits 0 with a finite score, confirmation runs only when `IterationObjective.confirm_runs` is greater than 1 and `is_strict_improvement` is true for that score (`direction`, `best`, `min_delta`). `confirm_runs <= 1`, a losing or tied score, or exit 0 with no score returns the single measurement with `samples` left unset. Check and screen are not repeated.

Each extra execution is `objective.measure` only, with the same `measure_timeout_seconds`, logged at `.cyclopsctl/logs/iteration-measure-<n>-confirm-<k>.log` (`k` starts at 1). There are `confirm_runs - 1` of them.

When every confirmation scores, `measurement_record` stores `score` as `float(statistics.median(samples))`, `samples` as the score list in run order, and `cost` as the sum of reported costs (`None` when no run reported a cost). `parts` and `log` come from the last confirmation payload. The run's `log_path` stays the initial `iteration-measure-<n>.log`.

A confirmation timeout, launch error, non-zero exit, or missing score sets `error` to `confirm failed: <stage error>` and `ok: false`. `cost` is the sum from runs that already scored, including the initial measure; the failed run's cost is not included. `samples` stays unset. Interrupt during any confirmation returns `interrupted` true and writes no measurement.

Git tree commit and restore stay outside this module.
