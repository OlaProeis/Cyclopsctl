# AI-context policy upgrade migration

`ai-context-policy-migrate` is the third entry in `MIGRATIONS` in `src/cyclopsctl/upgrade.py`, after `reference-files-sync` and `workflow-refresh`. It converts an old-form `ai-context.md` to policy form. `apply_project_upgrade` and `cyclopsctl upgrade` are later tasks; this migration is registered so assessment can list it.

## Detect

`_AiContextPolicyMigrate.detect` reads `ai-context.md`. A missing file, an unreadable file, or text that `is_policy_form` already accepts (`## Start here`) returns `None`.

Otherwise it returns `MigrationDetection` with `migration_id` `ai-context-policy-migrate`, `target_layout_version` 2, and summary `Convert ai-context.md to policy form`. `affected_paths` is `ai-context.md` and `ai-context.md.bak`, plus `.cyclopsctl/memory/facts.jsonl` when that file does not exist yet. `details` is `plan_ai_context_migration(text)`: deleted headings `## Architecture & Data Model`, `## Where Things Live`, and `## Project Memory` with character counts, and any non-allowlisted headings.

## Apply

`_AiContextPolicyMigrate.apply` calls `import_project_memory_if_absent` on `ai-context.md` and `facts_path(project_root)` first, so `## Project Memory` bullets land in `facts.jsonl` before the section is deleted. It then calls `migrate_ai_context_file(project_root, write_backup=True)`. `changed_paths` is `('ai-context.md',)` when the rewrite changed the file, and `backup_paths` is the backup path string when a `.bak` was written. `notes` is empty. A second detect after a successful apply returns `None`.

The rewrite itself lives in `docs/workflow/memory-migrate.md`. `memory migrate` still imports facts itself and passes `write_backup=False`; this migration is the path that writes `ai-context.md.bak`.

## Tests

`tests/test_upgrade.py` (`-k ai_context_policy`) covers old-form detection, a policy-form skip, apply (backup, facts import, policy rewrite), and a second detect of `None`.
