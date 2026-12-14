# Parse measure stdout into a measurement record

After `run_iteration_measure` completes with measure exit 0, `parse_measure_payload`, `parse_measure_stdout`, and `IterationMeasureRun.measurement_record` turn captured stdout into a `Measurement` the objectives store can persist.

## Score

The score is read from stdout only, not from files the measure command may have written. Every `{` in the output is tried with `json.JSONDecoder.raw_decode`; among dict payloads, the **last** object whose `score` is a finite number (not bool, not NaN/inf) wins. Trailing noise and earlier JSON objects are ignored.

| Condition | Result |
|-----------|--------|
| Measure exit 0 and a usable score | `ok: true`, `score` set |
| Measure exit 0, no usable score | `ok: false`, `error` `no score` (`NO_SCORE`) |
| Measure exit non-zero, timeout, check failed, etc. | `ok: false`, runner `error` string, **no** score parsed even if stdout had JSON |
| Interrupt | `measurement_record` returns `None` (no row) |

Booleans and strings in `score` do not count. A trailing `{"score": true}` after valid scores does not override an earlier numeric object unless that object is later in the scan order with a valid numeric `score`.

## Cost

From the same winning object, optional `cost` is a finite `int` or `float` `>= 0` (booleans rejected). Missing, `null`, negative, boolean, non-numeric, or non-finite `cost` becomes `None` and does not fail an otherwise scored measurement. `measurement_record` stores that value on `Measurement.cost` only for `ok: true` rows.

## Parts and log

From the winning JSON object:

- **`parts`**: kept when it is an object with at most 20 keys and each value is a finite number or string; otherwise stored as `{}`.
- **`log`**: kept when it is a non-empty relative path without `..`, without a drive letter, and not absolute; otherwise `null` on the record.

Failed subprocess outcomes always set `log` to `iteration_measure_log_rel(n)` (the cyclopsctl measure log). Successful parses use the parsed `log` from stdout when valid, else `null`.

## API

- `parse_measure_payload(stdout) -> (ok, score, parts, log, error, cost)` — parser including optional cost.
- `parse_measure_stdout(stdout) -> (ok, score, parts, log, error)` — same parse without `cost`, for existing five-tuple callers.
- `IterationMeasureRun.measurement_record(at=...)` — full record after a run (interrupt, errors, or parse).
- `failure_record(at=...)` — unchanged: only explicit runner `error` values; clean measure exit still returns `None` until the caller uses `measurement_record`.

Stop rules, `best` updates, and ref moves are not implemented here. See `docs/archive/prd-iteration.md` for loop behavior.

Tests: `tests/test_iteration_measure.py`.