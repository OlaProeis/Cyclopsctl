---
id: upgrade
description: Project layout stamp, upgrade assessment, and registered migrations
paths: src/cyclopsctl/upgrade.py, tests/test_upgrade.py
tags: upgrade
---

`assess_project_upgrade` is read-only: valid `project.json`, legacy `tasks.json` as layout 1, or uninitialized. `MIGRATIONS` is `reference-files-sync`, then `workflow-refresh` (detect drops `current-handover-prompt.md`, foreign `ai-context.md`, and files whose rendered text already matches; apply calls `refresh_stale_workflow_files`), then `ai-context-policy-migrate` (old-form `ai-context.md` only: import `## Project Memory` before rewrite, `write_backup=True`), then `topic-index-sync` (policy-form `ai-context.md` with topic files; compare both sides through `read_topic_index` because `generate_topic_index_block` includes the HTML markers; apply calls `rewrite_topic_index_file`). Advisories do not set `needs_upgrade`. Apply and `cyclopsctl upgrade` are later tasks. Keep the module free of SDK and run-loop imports. See `docs/tasks/upgrade-topic-index-sync.md`.