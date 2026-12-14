---
id: iteration-loop
description: Iteration advance loop wiring
paths: src/cyclopsctl/iteration.py
tags: iteration
---

`advance_iteration` snapshots `baseline_tree` at `n == 0`, persists Attempt 0 `check`/`screen` timeout calibrations (with runtime fact + ledger `notes`), and stops with `status="stopped"`, `reason="baseline_timeout"` without burning `maxFailures` when baseline still times out after escalation. It checks protected paths only on later attempts, passes `preserve_paths` into commit and restore, and writes `failure_kind`, `stage_durations`, `exit_code`, and `timeout_seconds` to objectives, `iteration.jsonl`, and `iteration-ledger.jsonl`. Planner `hypothesis` and `strategy` wait in `.cyclopsctl/iteration-planner-meta.json` until the next measurement. Detail: `docs/tasks/iteration-advance.md`.
