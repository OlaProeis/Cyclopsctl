---
id: upgrade
description: Project layout stamp and read-only upgrade assessment
paths: src/cyclopsctl/upgrade.py, tests/test_upgrade.py
tags: upgrade
---

`assess_project_upgrade` is read-only: valid `project.json`, legacy `tasks.json` as layout 1, or uninitialized; `MIGRATIONS` is empty so `pending` is `()`. Advisories do not set `needs_upgrade`. Apply and `cyclopsctl upgrade` are later tasks. Keep the module free of SDK and run-loop imports. See `docs/tasks/upgrade-assess.md`.