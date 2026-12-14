# Measure stage timeouts, protected-path pre-check, and validity

`run_iteration_measure` in `iteration_measure.py` still runs optional `check`, optional `screen`, then `measure` into `.cyclopsctl/logs/iteration-measure-<n>.log`. This page covers the pre-check, the per-stage deadlines, and `valid` / `constraints` on the scored JSON. Stage outcomes and confirm-on-win stay in `docs/tasks/iteration-measure.md` and `docs/tasks/iteration-measure-confirm.md`.

## Protected-path pre-check

Before any command, when `attempt_index >= 1` and both a protected-path list and a reference tree are set, the runner calls `verify_protected_paths`. Paths come from the `protected_paths` argument when passed, otherwise `objective.protected_paths`. The tree comes from `reference_tree` when passed, otherwise `objective.baseline_tree`.

| Condition | Result |
|-----------|--------|
| `attempt_index` is 0, paths are empty, or the tree is blank | No pre-check; commands run |
| Pre-check returns no paths | Commands run |
| Pre-check returns one or more paths | No `check`, `screen`, or `measure`. `error` is `protected path modified: ` plus the first five paths, then ` (+N more)` when the list is longer. The log file lists every path. `failure_record` stores that error. |

Loop wiring that passes `attempt_index` is outside this module.

## Stage timeouts

Each command is invoked with its own `timeout_seconds`:

| Stage | Timeout |
|-------|---------|
| `check` | `objective.check_timeout_seconds`, else `config.check_timeout_seconds`, else `config.measure_timeout_seconds` |
| `screen` | `objective.screen_timeout_seconds`, else `config.screen_timeout_seconds`, else `config.measure_timeout_seconds` |
| `measure` and confirm-on-win reruns | `config.measure_timeout_seconds` |

A missing stage timeout is `None` and falls through.

## Failure taxonomy, timing telemetry, and baseline calibration

Every stage records rounded wall-clock duration in `stage_durations` (`check`, `screen`, `measure`, and `confirm` when confirm-on-win runs) on both passing and failing `Measurement` records.

Stage failures record a structured `failure_kind` alongside `error`, `exit_code`, and `timeout_seconds`:

| Stage | Timeout | Launch error | Non-zero exit |
|-------|---------|--------------|---------------|
| `check` | `check timed out` (`check_timeout`) | `<launch_error>` (`check_launch_error`) | `check failed` (`check_nonzero`) |
| `screen` | `screen timed out` (`screen_timeout`) | `<launch_error>` (`screen_launch_error`) | `screen failed` (`screen_nonzero`) |
| `measure` | `timed out` (`measure_timeout`) | `<launch_error>` (`measure_launch_error`) | `exit <code>` (`measure_nonzero`) |

Protected-path rejections use `protected_path`, unparseable exit-0 measure output uses `no_score`, and confirmation-run failures use `confirm_failed`.

On **Attempt 0** (`attempt_index == 0`), when `check` or `screen` times out below the ceiling (`max(config.measure_timeout_seconds, stage_timeout)`), `run_iteration_measure` re-runs that stage once with a probe timeout of `min(ceiling, max(ceil(stage_timeout * 3), ceil(stage_timeout) + 60))`:

- **Probe passes** in `T_base` seconds: `objective.check_timeout_seconds` (or `screen_timeout_seconds`) is calibrated to `min(ceiling, max(prev + 1, ceil(T_base * 1.5)))`, a `TimeoutCalibration` is attached to `IterationMeasureRun.timeout_calibrations`, and measurement continues directly to the next stage with zero failures consumed.
- **Probe still times out** (or the stage timeout was already at the ceiling): `IterationMeasureRun.baseline_timed_out` is set to `True` so `advance_iteration` stops with `status="stopped"`, `reason="baseline_timeout"` instead of burning `maxFailures`.

## `valid` and `constraints`

`parse_measure_payload` and `parse_measure_stdout` still unpack as six and five values. Both return a `MeasureParse` whose `valid` and `constraints` attributes come from the same winning scored object as `score`, `parts`, `log`, and `cost`.

- `constraints` is kept only when it is an object. Keys must be non-empty strings and values must be `bool` (`isinstance`). Other entries are dropped. A missing or non-object field is `None`.
- `valid` is read only when it is a `bool`. Any other value is ignored.
- Stored `valid` is `(parsed valid is not False) and all(kept constraints)`. A `False` constraint forces `valid` false and does not drop `score`, `parts`, or `log`.
- `measurement_record` copies those fields onto the `ok: true` `Measurement`. Invalid cost is still `None` and does not fail the row.

Tests: `tests/test_iteration_measure.py`.
