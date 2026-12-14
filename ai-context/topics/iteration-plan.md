---
id: iteration-plan
description: Iteration planner hypothesis, pivot, and domain prompt
paths: src/cyclopsctl/iteration_plan.py
tags: iteration
---

Planner replies may carry `hypothesis` and `strategy`; the ledger and score series can store `valid`, `constraints`, `hypothesis`, `strategy`, `failure_kind`, `stage_durations`, `exit_code`, `timeout_seconds`, and `notes`. The planner prompt adds `{{TIMEOUT_DIAGNOSTIC_SECTION}}` when the latest attempt timed out, a stagnation pivot at `pivot_after`, and a research or lean domain addendum. `capture_pre_planner_diffstat` accepts `preserve_paths`, but `advance_iteration`'s default wrapper still drops them. Detail: `docs/tasks/iteration-plan-hypothesis.md`, `docs/tasks/iteration-planner-prompt.md`.
