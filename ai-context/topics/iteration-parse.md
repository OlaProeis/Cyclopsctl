---
id: iteration-parse
description: Iteration objective keys accepted and persisted by PRD parse
paths: src/cyclopsctl/tasks/parse_prd.py, src/cyclopsctl/templates/iteration-parse-rules.md, tests/test_iteration_parse.py
tags: iteration, tasks
---

`validate_parse_objective` accepts optional `screen`, `confirmRuns`, `minDelta`, and `maxCost` and rejects `null`. Omitted numeric fields are copied from `[iteration]` in `persist_scaffold_and_objective`; omitted `screen` stays absent. See `docs/tasks/parse-prd-objective-persist.md`.
