---
id: iteration-measure
description: Iteration measure stage
paths: src/cyclopsctl/iteration_measure.py
tags: iteration
---

`run_iteration_measure` runs optional `screen` between `check` and `measure` on the same log. Check and screen use their own timeouts (objective, then config, then measure); measure uses `measure_timeout_seconds`. Screen timeout is `screen timed out`; a non-zero exit is `screen failed`; either skips measure. Protected-path pre-check and `valid` / `constraints`: `docs/tasks/iteration-measure-stages.md`. Confirm-on-win (median score, summed cost, `confirm failed:`) is in `docs/tasks/iteration-measure-confirm.md`. `parse_measure_payload` keeps a finite `cost` `>= 0` from the winning scored JSON and stores `None` for invalid cost without failing the row. `parse_measure_stdout` still unpacks as five values (`docs/tasks/iteration-measure.md`).
