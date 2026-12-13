---
id: doctor-project-version
description: Doctor Project version check from assess_project_upgrade
paths: src/cyclopsctl/doctor.py, tests/test_doctor.py
tags: doctor, upgrade
---

`check_project_version` runs in `run_diagnostics` before brownfield readiness so `check_installed_reference_files` does not clear `reference-files-sync` before the row is built. No task store and no `.cyclopsctl/project.json` returns `None`. Corrupt metadata FAILs; a newer layout, legacy v1, pending migrations, and a `cyclopsctlVersion` mismatch are NOTEs (exit 0). See `docs/cli/doctor-project-version.md`.
