---
id: maintenance
description: Maintenance runner gate
paths: src/cyclopsctl/maintenance.py
tags: maintenance
---

`run_maintenance` runs one verification-health agent between cycles; snapshot restore and `evaluate_maintenance_gate` accept or roll back edits. See `docs/runtime/maintenance-runner.md`.