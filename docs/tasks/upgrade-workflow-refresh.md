# Workflow-refresh upgrade migration

`workflow-refresh` is the second entry in `MIGRATIONS` in `src/cyclopsctl/upgrade.py`, after `reference-files-sync`. It refreshes cyclopsctl-owned workflow files that `refresh_stale_workflow_files` would rewrite. `apply_project_upgrade` and `cyclopsctl upgrade` are later tasks; this migration is registered so assessment can list it.

## Detect

`_WorkflowRefresh.detect` calls `detect_stale_workflow_files(project_root)`, then drops paths refresh would leave alone:

1. `current-handover-prompt.md` (refresh never writes it).
2. Paths in `FOREIGN_CHECK_RELATIVE_PATHS` (today `ai-context.md`) when `looks_cyclopsctl_generated` is false.
3. Files whose rendered template already equals the file on disk. For `ai-context.md` the comparison uses `merge_ai_context_rules`, matching `refresh_stale_workflow_files`.

Rendering uses `resolve_workflow_inputs` with `prd.md` when that file exists, and `_render_workflow_template` via `WORKFLOW_TEMPLATE_MAP`. When nothing remains, detect returns `None`. Otherwise it returns `MigrationDetection` with `migration_id` `workflow-refresh`, `target_layout_version` 2, summary `Refresh stale cyclopsctl-owned workflow files`, and `affected_paths` set to the remaining paths.

A heuristic hit that refresh would skip must not stay in `affected_paths`, or assessment would keep listing the migration after apply.

## Apply

`_WorkflowRefresh.apply` calls `refresh_stale_workflow_files(WorkflowGenConfig(project_root=project_root, prd_path=None))`. The result's `updated_paths`, `backup_paths`, and `skipped_paths` become the apply result. Each `foreign_paths` entry is a note of the form `Skipped foreign workflow file: <path>`. Refresh still writes `<file>.bak` before overwriting. A second detect after a successful apply returns `None`.

Selective regeneration behavior lives in `docs/workflow/workflow-refresh.md`.

## Tests

`tests/test_upgrade.py` (`-k workflow_refresh`) covers a stale `update-handover-prompt.md` (detect, `.bak`, updated file, second detect is `None`), a foreign `ai-context.md` that is not detected, and a file whose rendered output already matches existing content that is not detected.
