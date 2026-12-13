---
id: upgrade
description: Project layout version stamp and upgrade pipeline types
paths: src/cyclopsctl/upgrade.py, tests/test_upgrade.py
tags: upgrade
---

`CURRENT_LAYOUT_VERSION` and `.cyclopsctl/project.json` I/O live in `upgrade.py`; assess/apply and `cyclopsctl upgrade` are later tasks. Keep the module free of SDK and run-loop imports. See `docs/tasks/upgrade-metadata.md`.