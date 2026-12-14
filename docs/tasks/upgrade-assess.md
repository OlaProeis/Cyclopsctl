# Project upgrade assessment

`assess_project_upgrade(project_root)` in `src/cyclopsctl/upgrade.py` is a read-only layout check. It returns an `UpgradePlan` and does not write files. Apply orchestration lives in `apply_project_upgrade` (`docs/tasks/upgrade-apply.md`) and the CLI in `cyclopsctl upgrade` (`docs/cli/upgrade-cli.md`). `MIGRATIONS` includes `reference-files-sync`, `workflow-refresh`, `ai-context-policy-migrate`, and `topic-index-sync`; see `docs/tasks/upgrade-reference-files.md`, `docs/tasks/upgrade-workflow-refresh.md`, `docs/tasks/upgrade-ai-context-policy.md`, and `docs/tasks/upgrade-topic-index-sync.md`.

Corrupt `project.json` still raises `ProjectMetadataError` from `load_project_metadata` with no wrapping.

## Layout detection

| On disk | `initialized` | `recorded_layout_version` | `recorded_cyclopsctl_version` | `metadata_present` |
|---------|---------------|---------------------------|-------------------------------|--------------------|
| Valid `.cyclopsctl/project.json` | true | metadata `layoutVersion` | metadata `cyclopsctlVersion` | true |
| No metadata, `.cyclopsctl/tasks/tasks.json` present | true | `1` | `None` | false |
| Neither file | false | `None` | `None` | false |

`current_layout_version` is `CURRENT_LAYOUT_VERSION` (2). `installed_cyclopsctl_version` is `get_package_version()`. `newer_than_installed` is true only when a recorded layout version is greater than the installed layout version. `needs_upgrade` stays false for a greenfield tree, for a newer-than-installed layout, and when the only findings are advisories.

## Advisories

`advisories` is the concatenation of two checks:

- **Dead topic paths** (`dead-topic-paths`). Each `ai-context/topics/*.md` file is loaded with `load_topic`. Topics with `error` set are skipped. Path strings containing `*`, `?`, or `[` are skipped so globs do not false-positive. One advisory is emitted per remaining topic that lists at least one path that does not exist under the project root. Remediation names that topic file.
- **Gitignore** (`gitignore-missing-cyclopsctl`). Emitted only when `.git` exists and no non-comment `.gitignore` line strips to `.cyclopsctl` or `.cyclopsctl/`. Read errors (`OSError`) on `.gitignore` are caught so assessment degrades cleanly instead of crashing.

## Tests

`tests/test_upgrade.py` covers the three detection rows, both advisory cases, glob skip, and `needs_upgrade` / `newer_than_installed`.
