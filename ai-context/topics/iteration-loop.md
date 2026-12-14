---
id: iteration-loop
description: Iteration advance loop wiring
paths: src/cyclopsctl/iteration.py
tags: iteration
---

`advance_iteration` snapshots `baseline_tree` at `n == 0`, checks protected paths only on later attempts, and passes `preserve_paths` into commit and restore. Planner `hypothesis` and `strategy` wait in `.cyclopsctl/iteration-planner-meta.json` until the next measurement. Detail: `docs/tasks/iteration-advance.md`.
