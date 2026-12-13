# Reference-files upgrade migration

`reference-files-sync` is the first entry in `MIGRATIONS` in `src/cyclopsctl/upgrade.py`. It brings the installed reference copies in line with the cyclopsctl package that is running. `apply_project_upgrade` and `cyclopsctl upgrade` are later tasks; this migration is registered so assessment can list it.

## Detect

`detect_outdated_reference_files(project_root)` in `workflow_gen.py` walks `INSTALLED_REFERENCE_FILES` and reuses `_installed_reference_template` and `_canonicalize_reference`. A path is included when the project file is missing, unreadable, or differs from the installed template after the same spelling and newline rules as the writer. The function returns those project-relative paths and does not write.

`_ReferencesSync.detect` returns `None` when that tuple is empty. Otherwise it returns `MigrationDetection` with `migration_id` `reference-files-sync`, `target_layout_version` 2, summary `Sync installed reference files to running install`, and `affected_paths` set to those paths.

## Apply

`_ReferencesSync.apply` calls `sync_installed_reference_files(project_root)` and returns `MigrationApplyResult` with the same migration id and `changed_paths` equal to the paths the sync wrote. A second detect after a successful apply returns `None`.

Doctor, launch, and run still call `sync_installed_reference_files` directly. See `docs/workflow/reference-file-sync.md`.

## Tests

`tests/test_workflow_gen.py` covers an empty result when every copy matches, and a non-empty result when a copy is missing or stale. `tests/test_upgrade.py` covers detection of an outdated `prd.example.md`, `None` when copies are current, and apply followed by a clean second detect.
