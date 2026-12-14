---
id: iteration-parse
description: Iteration objective parse
paths: src/cyclopsctl/tasks/parse_prd.py
tags: iteration, tasks
---

`validate_parse_objective` accepts optional `screen`, `confirmRuns`, `minDelta`, `maxCost`, `protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, and `domain`, and rejects `null`. Omitted numeric fields and those six research keys are copied from `[iteration]` in `persist_scaffold_and_objective`; omitted `screen` stays absent. See `docs/tasks/parse-prd-objective-persist.md`.
