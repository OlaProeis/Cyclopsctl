---
id: failure-taxonomy
description: FailureClass mapping
paths: src/cyclopsctl/errors.py
tags: runtime
---

`classify_exception` maps exceptions to `FailureClass` (`infra_transient`, `task_execution`, `orchestrator_internal`, `operator_required`). `SdkBridgeError` maps to `infra_transient`; `EnvLoadError` and `TaskSelectionError` map to `operator_required`. `RunInterruptedError` is `"stopped"` and must not be passed in. Auth on `AgentRunError` is classified before the transient-drop check. See `docs/runtime/failure-taxonomy.md`.
