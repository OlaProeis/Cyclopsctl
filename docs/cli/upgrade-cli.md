# `cyclopsctl upgrade`

Apply idempotent project-layout migrations on a cyclopsctl-managed repository. The command is read-only with `--check`, interactive on a TTY, or non-interactive with `--yes`. It does not call the Cursor SDK or any LLM.

Implementation: `src/cyclopsctl/upgrade_cli.py` (`run_upgrade_command`), registry and pipeline in `src/cyclopsctl/upgrade.py`. `cli.py` lists `upgrade` in `_KNOWN_COMMANDS` so bare `cyclopsctl upgrade` is never rewritten to `launch`.

## Command

```bash
cyclopsctl upgrade [--check] [--yes] [--project-root PATH] [--plain]
```

| Flag | Effect |
|------|--------|
| `--check` | Assess and print status or the full plan. Never writes files. |
| `--yes` | Apply pending work without a `[y/N]` confirmation (required on non-TTY when upgrades are pending). |
| `--project-root PATH` | Project root (default: `resolve_project_root()`, usually cwd). |
| `--plain` | Plain text instead of Rich panels/tables. |

## Project metadata (`.cyclopsctl/project.json`)

Path constant: `PROJECT_METADATA_REL` → `.cyclopsctl/project.json`.

### Schema (version 1)

| Field | Type | Meaning |
|-------|------|---------|
| `version` | integer | Metadata file format; must be `1` (bools rejected). |
| `layoutVersion` | integer | Project layout generation (`>= 1`); see **Layout vs package version** below. |
| `cyclopsctlVersion` | string | Installed package semver when metadata was last stamped (`get_package_version()`). |
| `updatedAt` | string | UTC ISO-8601 timestamp with `Z` suffix. |
| `appliedMigrations` | string[] | Ordered, deduplicated migration ids successfully applied. |

Example (layout v2, all migrations applied):

```json
{
  "version": 1,
  "layoutVersion": 2,
  "cyclopsctlVersion": "0.1.12",
  "updatedAt": "2026-12-10T18:30:00Z",
  "appliedMigrations": [
    "reference-files-sync",
    "workflow-refresh",
    "ai-context-policy-migrate",
    "topic-index-sync"
  ]
}
```

`load_project_metadata` returns `None` when the file is missing. Invalid JSON, wrong types, or empty required strings raise `ProjectMetadataError`. Unknown top-level keys are preserved on load and save so future cyclopsctl versions can add fields without breaking older readers. `save_project_metadata` writes via `state.write_atomic`.

### Layout vs package version

| Concept | Stored in | Purpose |
|---------|-----------|---------|
| **Layout version** (`layoutVersion`, `CURRENT_LAYOUT_VERSION` in code) | `project.json` | Integer **schema/generation** for cyclopsctl-owned files and conventions (workflow templates, policy-form `ai-context.md`, topic index, reference copies). Bumps when migrations are required—not on every package release. |
| **Package version** (`cyclopsctlVersion`) | `project.json` | Records which **installed cyclopsctl semver** last stamped the file. A newer install with the same layout may only need a metadata refresh (no file migrations). |

`CURRENT_LAYOUT_VERSION = 2`: layout **1** is inferred for initialized repos with `tasks.json` but no `project.json` (pre-versioning). Layout **2** is the current target (policy-form context, synced references, topic index block). If `layoutVersion` on disk is **greater** than the installed `CURRENT_LAYOUT_VERSION`, apply is refused until the operator upgrades the cyclopsctl package.

### Detection without `project.json`

| On disk | `initialized` | Recorded layout | Recorded package |
|---------|---------------|-----------------|------------------|
| Valid `project.json` | yes | `metadata.layoutVersion` | `metadata.cyclopsctlVersion` |
| `tasks.json`, no `project.json` | yes | `1` (legacy) | `None` |
| No `tasks.json`, no `project.json` | no | — | — |

Greenfield trees (not initialized) are not upgrade targets: the command prints guidance to run `cyclopsctl init` and exits **0** without writing.

## Migration registry (`MIGRATIONS`)

Migrations run **in order** during apply. Each implements read-only `detect(project_root)` and mutating `apply(project_root)`. After a successful apply, re-running `detect()` returns nothing (idempotent). `apply_project_upgrade` refuses during an active run or agent session (`refuse_operator_cli`) and when `newer_than_installed` is true.

| Order | Id | `detect()` | `apply()` |
|-------|-----|------------|-----------|
| 1 | `reference-files-sync` | Compare installed reference copies (`prd.example.md`, `.cursor/rules/cyclopsctl/agent-workflow.mdc`, `.cursor/skills/cyclopsctl/SKILL.md`) to bundled templates via `detect_outdated_reference_files` (no writes). | `sync_installed_reference_files(project_root)`. |
| 2 | `workflow-refresh` | Stale cyclopsctl-owned workflow files that `refresh_stale_workflow_files` would rewrite (skips foreign `ai-context.md`, handover, and already-matching content). | `refresh_stale_workflow_files` with `.bak` backups and foreign-file guard. |
| 3 | `ai-context-policy-migrate` | `ai-context.md` exists and is not policy form (`## Start here` / policy rules). | Backup `ai-context.md.bak`, import `## Project Memory` into `.cyclopsctl/memory/facts.jsonl` if needed, rewrite via shared `migrate_ai_context_file` helper. |
| 4 | `topic-index-sync` | Policy-form `ai-context.md` with `ai-context/topics/*.md`, and topic index block missing or stale vs generated index. | `rewrite_topic_index_file` on `ai-context.md`. |

Read-only **advisories** (reported in plan output; they do **not** set `needs_upgrade` and do **not** make `--check` exit **2**):

- **`dead-topic-paths`** — topic frontmatter `paths:` pointing at missing files (glob paths with `*`, `?`, `[` are skipped).
- **`gitignore-missing-cyclopsctl`** — git repo without a `.cyclopsctl/` ignore line in `.gitignore`.

## Exit codes and behavior

| Case | Exit | Behavior |
|------|------|----------|
| Corrupt `.cyclopsctl/project.json` | `1` | Stderr names the file and validation error. Write nothing. |
| Uninitialized project (`not plan.initialized`) | `0` | `No cyclopsctl project found at <root>. Run cyclopsctl init first.` Write nothing. |
| `plan.newer_than_installed` | `1` | Project layout newer than installed cyclopsctl; upgrade the package first. Write nothing. |
| `--check`, not `needs_upgrade` | `0` | `Project is up to date (layout v<n>, cyclopsctl <ver>).` Advisories printed if any. Write nothing. |
| `--check`, `needs_upgrade` | `2` | Full plan: layout summary, each pending migration (paths, details), advisories. Write nothing. |
| Apply, up to date (layout and `cyclopsctlVersion` match) | `0` | Same up-to-date line; advisories if any. Write nothing. |
| Apply, only `cyclopsctlVersion` differs | `0` | After `refuse_operator_cli`, stamp `project.json` with installed version and `updatedAt`. One confirmation line. No `[y/N]`. |
| Apply, `needs_upgrade`, active run or agent session | `1` | `OperatorCommandRefused`. Write nothing. |
| Apply, `needs_upgrade`, no TTY and no `--yes` | `1` | `cyclopsctl: error: upgrade requires --yes when there is no terminal.` Write nothing. |
| Apply, TTY, user declines `[y/N]` | `1` | `Upgrade cancelled.` Write nothing. |
| Apply, `--yes` or confirmed | `0` | Migrations in registry order; per-migration changed/backup paths; stamp `project.json` at `CURRENT_LAYOUT_VERSION` and installed semver; advisories. |

Interactive prompt (apply path, TTY, pending upgrades): `Apply <n> upgrade(s) to this project? [y/N] ` (default no). Non-TTY means `not stdin.isatty()`.

## Integration with other commands

| Surface | Role |
|---------|------|
| **`cyclopsctl doctor`** | **Project version** check via `check_project_version` / `assess_project_upgrade` (before reference-file sync). See [doctor-cli.md](doctor-cli.md) and [doctor-project-version.md](doctor-project-version.md). |
| **`cyclopsctl launch`** | Interactive **Run** action offers `Run project upgrade now? [y/N]` when upgrades are pending; `--no-upgrade-prompt` skips; non-TTY / `--yes` print a one-line stderr hint only. See [launch-cli.md](launch-cli.md) and [launch-upgrade-prompt.md](launch-upgrade-prompt.md). |
| **`cyclopsctl init`** | Non-dry-run `run_project_setup` calls `stamp_project_metadata` so new or repaired repos get current `layoutVersion`. See [../setup/project-setup.md](../setup/project-setup.md). |
| **Pipeline desk** | Yellow upgrade line under the header on initialized repos with pending upgrades or newer layout than installed. See [../runtime/pipeline-desk.md](../runtime/pipeline-desk.md) and [../tasks/desk-upgrade-notice.md](../tasks/desk-upgrade-notice.md). |

`cyclopsctl memory migrate` shares the same `ai-context-policy-migrate` helper; prefer `cyclopsctl upgrade` as the single guided path for layout v1 → v2.

## Tests

`tests/test_upgrade.py`, `tests/test_upgrade_cli.py`, plus doctor, launcher, project setup, and desk TUI tests for integrated surfacing.

## Related

- [../archive/prd-project-upgrade.md](../archive/prd-project-upgrade.md) — phase PRD
- [../workflow/reference-file-sync.md](../workflow/reference-file-sync.md) — reference copies
- [../workflow/workflow-refresh.md](../workflow/workflow-refresh.md) — stale workflow refresh