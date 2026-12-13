---
id: failure-taxonomy
description: FailureClass and classify_exception in errors.py
paths: src/cyclopsctl/errors.py, src/cyclopsctl/failure_report.py, tests/test_failure_taxonomy.py
tags: runtime
---

`classify_exception` maps exceptions to `FailureClass` (`infra_transient`, `task_execution`, `orchestrator_internal`, `operator_required`). `RunInterruptedError` is `"stopped"` and must not be passed in. Auth on `AgentRunError` is classified before the transient-drop check. See `docs/runtime/failure-taxonomy.md`.
