---
id: upgrade
description: Project upgrade migrations
paths: src/cyclopsctl/upgrade.py
tags: upgrade
---

`assess_project_upgrade` is read-only: valid `project.json`, legacy `tasks.json` as layout 1, or uninitialized. `MIGRATIONS` is `reference-files-sync`, then `workflow-refresh` (detect drops `current-handover-prompt.md`, foreign `ai-context.md`, and files whose rendered text already matches; apply calls `refresh_stale_workflow_files`), then `ai-context-policy-migrate` (old-form `ai-context.md` only: import `## Project Memory` before rewrite, `write_backup=True`), then `topic-index-sync` (policy-form `ai-context.md` with topic files; compare both sides through `read_topic_index` because `generate_topic_index_block` includes the HTML markers; apply calls `rewrite_topic_index_file`). Advisories (`_advisory_gitignore` catches `OSError`) do not set `needs_upgrade`. On a mid-upgrade failure, `apply_project_upgrade` records completed migration ids without bumping `layoutVersion` to `2` and raises `ProjectMetadataError`. `cyclopsctl upgrade` is a known command: `--check` exits 2 when `needs_upgrade` and writes nothing; a non-TTY apply without `--yes` exits 1; a `cyclopsctlVersion`-only stamp does not prompt. Keep `upgrade.py` free of SDK and run-loop imports. See `docs/cli/upgrade-cli.md`.