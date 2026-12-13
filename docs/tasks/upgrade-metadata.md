# Project metadata and upgrade data types

Foundational `src/cyclopsctl/upgrade.py` types for the project-upgrade phase: layout version stamp I/O and frozen structs. Read-only assessment is in `docs/tasks/upgrade-assess.md`. `apply_project_upgrade` is a later task.

## Constants and paths

| Symbol | Value / role |
|--------|----------------|
| `CURRENT_LAYOUT_VERSION` | `2` — single source for the installed layout generation |
| `PROJECT_METADATA_REL` | `.cyclopsctl/project.json` relative to the project root |

## `project.json` schema (version 1)

On disk, keys use **camelCase**. Python uses snake_case on `ProjectMetadata`.

| JSON key | Field | Rules |
|----------|--------|--------|
| `version` | `version` | Must be integer `1` (bools rejected) |
| `layoutVersion` | `layout_version` | Integer `>= 1` (bools rejected) |
| `cyclopsctlVersion` | `cyclopsctl_version` | Non-empty string |
| `updatedAt` | `updated_at` | Non-empty string (UTC ISO-8601 `Z` from `stamp_project_metadata`) |
| `appliedMigrations` | `applied_migrations` | JSON array of non-empty strings; order preserved |

Unknown top-level keys are stored on `ProjectMetadata._extra` and round-trip through load/save. On save, `_extra` is spread first so known keys always win.

`save_project_metadata` deduplicates `applied_migrations` while preserving first-seen order, creates `.cyclopsctl/` if needed, and writes via `state.write_atomic` with `newline='\n'`.

## I/O API

| Function | Behavior |
|----------|----------|
| `load_project_metadata(project_root)` | Returns `None` if the file is missing; corrupt JSON or validation failure raises `ProjectMetadataError` |
| `save_project_metadata(project_root, metadata)` | Atomic write of validated metadata |
| `stamp_project_metadata(project_root, applied_migrations=())` | Builds metadata with `version=1`, `layout_version=CURRENT_LAYOUT_VERSION`, `cyclopsctl_version=get_package_version()`, `updated_at=utc_now_iso()`, then saves |

`utc_now_iso()` returns UTC time as an ISO-8601 string with a `Z` suffix.

## Pipeline datatypes (no assess/apply yet)

Frozen dataclasses used by later upgrade tasks:

- `MigrationDetection` — pending work from a migration `detect()` hook
- `MigrationApplyResult` — paths changed, backups, skips, notes
- `UpgradeAdvisory` — read-only hints (not migrations)
- `UpgradePlan` — readonly assessment snapshot; properties `needs_upgrade` and `has_file_changes`
- `UpgradeResult` — outcome after apply plus final layout/package versions

## Import boundary

`upgrade.py` must **not** import `cursor_sdk`, `cyclopsctl.loop`, `cyclopsctl.runner`, `cyclopsctl.session`, or `cyclopsctl.sdk_bridge` so desk and doctor surfaces can import assessment helpers. Allowed cyclopsctl imports: `cyclopsctl.state.write_atomic`, `cyclopsctl.version.get_package_version`, `cyclopsctl.topics.load_topic` (assessment) plus `load_all_topics`, `read_topic_index`, `generate_topic_index_block`, and `rewrite_topic_index_file` for `topic-index-sync`, `cyclopsctl.workflow_gen` (reference-file and workflow-refresh migrations), and `cyclopsctl.prompt.is_policy_form`, `cyclopsctl.memory` (`facts_path`, `import_project_memory_if_absent`), and `cyclopsctl.memory_cli` (`plan_ai_context_migration`, `migrate_ai_context_file`) for `ai-context-policy-migrate`.

## Tests

`tests/test_upgrade.py` covers metadata round-trip (including `_extra`), ordered dedupe on save, validation errors, missing file, and `stamp_project_metadata` writing `layoutVersion` 2.