# Iteration check and measure runners

`run_iteration_measure` in `iteration_measure.py` runs one attempt's optional `check`, then optional `screen`, then `measure`. Score and optional `cost` parsing live in the same module (`docs/tasks/iteration-measure-parse.md`). Strict-improvement `best` updates and `pending`→`running` are in `docs/tasks/iteration-measure-best.md`. Stop rules and git ref updates are still caller responsibilities. Confirm-on-win is in `docs/tasks/iteration-measure-confirm.md`.

At entry, `run_iteration_measure` calls `begin_iteration_measurement`, so the objective moves to `running` before check, screen, or measure runs.

Each stage uses `run_verification_command`: `shell=True`, cwd at the project root, stdin closed, stdout and stderr merged. `check` and `screen` use their own timeouts (objective, then config, then `measure_timeout_seconds`); `measure` uses `config.measure_timeout_seconds`. Protected-path pre-check and `valid` / `constraints` parsing are in `docs/tasks/iteration-measure-stages.md`. This path does not call `run_verify_fix` and does not read `[verification]`.

The log file is `.cyclopsctl/logs/iteration-measure-<n>.log` (`iteration_measure_log_path`). The project-relative form stored on a record is `iteration_measure_log_rel`.

## Outcomes

| Result | `IterationMeasureRun` |
|--------|------------------------|
| Check does not exit 0 (including timeout or launch error) | `error` is `check failed`, `screen_ran` and `measure_ran` are false. Check output stays in the log. |
| Check interrupted | `interrupted` is true, `error` is null; screen and measure do not run |
| `screen` set, after a passing check or when check is omitted | Screen runs into the same log path |
| Screen timeout | `error` is `screen timed out`, `timed_out` is true, measure does not run |
| Screen exit non-zero | `error` is `screen failed`, measure does not run |
| Screen launch error | `error` is the launch message, measure does not run |
| Screen interrupted | `interrupted` is true, `error` is null, measure does not run |
| Screen exit 0, or no `screen` | Measure runs into the same log path |
| Measure interrupted | `interrupted` is true, `error` is null |
| Measure timeout | `error` is `timed out` |
| Measure launch error | `error` is the launch message |
| Measure exit non-zero | `error` is `exit <code>` |
| Measure exit 0 | `error` is null; `output_tail` is parsed by `parse_measure_stdout` / `measurement_record` |

`failure_record(at=...)` returns an `ok: false` `Measurement` only when `error` is set. Interrupt and a zero measure exit return `None` from `failure_record`; use `measurement_record(at=...)` for a full success or `no score` failure after exit 0. Ctrl+C still writes no measurement (caller exits 130).

Tests inject a runner with the `run_verification_command` signature (`tests/test_iteration_measure.py`).

## Measure JSON: score and cost

On exit 0, `parse_measure_stdout` / `parse_measure_payload` read the last scored JSON object from merged output. Besides **score** and optional **parts** / **log**, an optional **cost** field may be present: it must be a finite number ≥ 0 to persist; booleans, negatives, NaN, or non-numeric values are treated as absent (`None`) and do not fail the measure. Both `ok: true` and `ok: false` records may store `cost` when set.

## Confirm-on-win (median score)

When `confirm_runs > 1` and the initial measure scores a strict improvement (`is_strict_improvement` with the objective's `min_delta`), `run_iteration_measure` reruns **only** the measure command `confirm_runs - 1` times. Each rerun logs to `iteration-measure-<n>-confirm-<k>.log` and shares `measure_timeout_seconds`.

| Outcome | Record |
|---------|--------|
| All runs score | `ok: true`, **score** = median of all samples, **samples** lists scores in order, **cost** = sum of reported costs (`None` if none) |
| Any confirmation fails | `ok: false`, `error` prefixed with `confirm failed:`; **cost** sums scored runs only; **samples** omitted |
| Interrupt during confirmation | No measurement written (`interrupted` on the run result) |

With `confirm_runs <= 1`, or when the initial score is not a strict improvement, a single measurement is saved with no **samples** field. Full stage matrix: `docs/tasks/iteration-measure-confirm.md`.
