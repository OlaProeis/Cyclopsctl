---
id: iteration-measure
description: Iteration measure stage
paths: src/cyclopsctl/iteration_measure.py
tags: iteration
---

`run_iteration_measure` runs optional `screen` between `check` and `measure` on the same log. Check and screen use their own timeouts (objective, then config, then measure); measure uses `measure_timeout_seconds`. Every stage records `stage_durations` and structured `failure_kind` (`check_timeout` / `check_nonzero` / `check_launch_error`, same for `screen` and `measure`, plus `protected_path`, `no_score`, `confirm_failed`), `exit_code`, and `timeout_seconds`. Check timeout is now `check timed out` (distinct from `check failed`). On Attempt 0, a `check` or `screen` timeout below `measure_timeout_seconds` probes once at `min(ceiling, max(3×, +60s))` and auto-calibrates the stage timeout to `ceil(T_base * 1.5)` if it passes, or sets `baseline_timed_out=True` if it still times out. Protected-path pre-check and `valid` / `constraints`: `docs/tasks/iteration-measure-stages.md`. Confirm-on-win (median score, summed cost, `confirm failed:`) is in `docs/tasks/iteration-measure-confirm.md`. `parse_measure_payload` keeps a finite `cost` `>= 0` from the winning scored JSON and stores `None` for invalid cost without failing the row. `parse_measure_stdout` still unpacks as five values (`docs/tasks/iteration-measure.md`).
