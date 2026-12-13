---
id: upgrade
description: Project layout stamp and read-only upgrade assessment
paths: src/cyclopsctl/upgrade.py, tests/test_upgrade.py
tags: upgrade
---

`assess_project_upgrade` is read-only: valid `project.json`, legacy `tasks.json` as layout 1, or uninitialized. `MIGRATIONS` is `reference-files-sync`, then `workflow-refresh` (detect drops `current-handover-prompt.md`, foreign `ai-context.md`, and files whose rendered text already matches; apply calls `refresh_stale_workflow_files`), then `ai-context-policy-migrate` (old-form `ai-context.md` only: import `## Project Memory` before rewrite, `write_backup=True`). Advisories do not set `needs_upgrade`. Apply and `cyclopsctl upgrade` are later tasks. Keep the module free of SDK and run-loop imports. See `docs/tasks/upgrade-ai-context-policy.md`.