# `apply_project_upgrade` and `MIGRATIONS` Registry

`src/cyclopsctl/upgrade.py` provides `apply_project_upgrade(project_root, *, refuse_if_active=True) -> UpgradeResult` to execute the registered layout migrations in PRD order and atomically stamp `.cyclopsctl/project.json`.

## Migration Order

`MIGRATIONS` registers all four layout migrations in fixed order:

1. `reference-files-sync` (`_ReferencesSync`)
2. `workflow-refresh` (`_WorkflowRefresh`)
3. `ai-context-policy-migrate` (`_AiContextPolicyMigrate`)
4. `topic-index-sync` (`_TopicIndexSync`)

## Execution Flow

1. Calls `assess_project_upgrade(project_root)` to build the initial `UpgradePlan`.
2. When `refuse_if_active` is `True` and `plan.initialized` is `True`, calls `refuse_operator_cli("upgrade", project_root)` from `cyclopsctl.status` (raises `OperatorCommandRefused` during `CYCLOPSCTL_AGENT_SESSION=1` or when `.cyclopsctl/state.json` records a live running PID).
3. Raises `ProjectMetadataError` if `plan.newer_than_installed` is `True`, without writing any files.
4. Returns `UpgradeResult(..., applied=(), metadata_written=False)` when the directory is uninitialized or already current on both layout version and `cyclopsctlVersion`.
5. When `not plan.needs_upgrade` and only `cyclopsctlVersion` differs, rewrites `.cyclopsctl/project.json` preserving `_extra`, `layout_version`, and `applied_migrations`, and returns `metadata_written=True, applied=()`.
6. Otherwise iterates `MIGRATIONS`, re-checking `migration.detect(project_root)` on the current on-disk state before calling `migration.apply(project_root)` so downstream steps see post-migration files. If a later migration raises, any earlier migrations that already succeeded are persisted into `.cyclopsctl/project.json`'s `appliedMigrations` **without** bumping `layoutVersion` to `CURRENT_LAYOUT_VERSION`, and `ProjectMetadataError` is raised cleanly.
7. Deduplicates `applied_migrations` (preserving existing order and unknown `_extra` keys) and atomically writes `.cyclopsctl/project.json` at `CURRENT_LAYOUT_VERSION` via `save_project_metadata`.

## Import Boundary

`upgrade.py` lazy-imports `refuse_operator_cli` (`cyclopsctl.status`) and `memory_cli` helpers inside the functions that need them so `import cyclopsctl.upgrade` never pulls in `cursor_sdk`, `cyclopsctl.loop`, `cyclopsctl.runner`, `cyclopsctl.session`, or `cyclopsctl.sdk_bridge`.

## Tests

Covered in `tests/test_upgrade.py`: full legacy-repo upgrade and idempotency, `cyclopsctlVersion`-only metadata bump, `newer_than_installed` refusal, `CYCLOPSCTL_AGENT_SESSION=1` and live-PID refusal guards, and a subprocess import-boundary test.
