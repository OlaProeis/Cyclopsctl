---
id: iteration-measure
description: Check, screen, and measure stages plus optional cost on the scored payload
paths: src/cyclopsctl/iteration_measure.py, tests/test_iteration_measure.py
tags: iteration
---

`run_iteration_measure` runs optional `screen` between `check` and `measure` on the same log and timeout. Screen timeout is `screen timed out`; a non-zero exit is `screen failed`; either skips measure. Confirm-on-win (median score, summed cost, `confirm failed:`) is in `docs/tasks/iteration-measure-confirm.md`. `parse_measure_payload` keeps a finite `cost` `>= 0` from the winning scored JSON and stores `None` for invalid cost without failing the row. `parse_measure_stdout` stays a 5-tuple (`docs/tasks/iteration-measure.md`).
