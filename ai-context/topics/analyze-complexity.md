---
id: analyze-complexity
description: Standalone complexity analyzer metadata, tiers, and oversized backfill
paths: src/cyclopsctl/tasks/analyze.py, tests/test_analyze.py, tests/test_cli_analyze_complexity.py
tags: tasks
---

`compute_downstream_counts` runs once on the active tag and is passed into every chunk. `testStrategy` is stripped and cut at 600 characters with `...` appended. Score-only replies keep `complexityScore` and derive `modelTier`. Backfill sets `oversized` only when true and drops a stale key otherwise. See `docs/tasks/analyze-complexity-enrichment.md`.
