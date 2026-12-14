# Project setup layout stamp

Non-dry-run `run_project_setup()` records the current cyclopsctl layout generation in `.cyclopsctl/project.json` so freshly initialized or repair-completed repos are assessable without inferring legacy layout from `tasks.json` alone.

## Behavior

| Condition | Action |
|-----------|--------|
| `config.dry_run is False` | After scaffold, workflow generation, optional parse/analyze, advanced-model prompt, and model-generation announcement, call `sync_installed_reference_files(config.project_root)` (ensuring installed reference copies match the running install) and then `stamp_project_metadata(config.project_root)` from `upgrade.py`. |
| `config.dry_run is True` | Early return with a planned repair list only; **no** `project.json` write. |

`applied_migrations` is left empty: setup does not run individual layout migrations—it stamps the tree at `CURRENT_LAYOUT_VERSION` with `cyclopsctlVersion = get_package_version()`.

## Module wiring

| Symbol | File |
|--------|------|
| `run_project_setup` | `project_setup.py` — stamp at the end of the non-dry-run path |
| `stamp_project_metadata` | `upgrade.py` — atomic write via `save_project_metadata` |

Schema and I/O details: `docs/tasks/upgrade-metadata.md`. Doctor and launch upgrade flows use `assess_project_upgrade` / `apply_project_upgrade` for older trees.

## Tests

`tests/test_project_setup.py`:

- `test_run_project_setup_stamps_project_metadata` — full setup writes `layoutVersion == CURRENT_LAYOUT_VERSION`.
- `test_run_project_setup_dry_run_skips_project_metadata_stamp` — dry-run plans repairs without creating `project.json`.

Related: `docs/setup/project-setup.md`, `docs/archive/prd-project-upgrade.md`.