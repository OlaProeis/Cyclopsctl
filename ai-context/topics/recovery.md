---
id: recovery
description: Bounded run recovery
paths: src/cyclopsctl/recovery.py
tags: recovery
---

`run_recovery` runs one local recovery agent and restores guarded task/phase files; `cycle_recovery` wires reopen, exit-code, and gate-failure paths in the loop. See `docs/tasks/recovery-loop-wiring.md`.