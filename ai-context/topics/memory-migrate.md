---
id: memory-migrate
description: Policy-form migrate helper
paths: src/cyclopsctl/memory_migrate.py
tags: memory
---

`plan_ai_context_migration` and `migrate_ai_context_file` live in `memory_migrate.py` and are re-exported from `memory_cli.py`. The file helper does not call `import_project_memory_if_absent`, and `write_backup` defaults to false so `memory migrate` still writes no `.bak`. See `docs/workflow/memory-migrate.md`.
