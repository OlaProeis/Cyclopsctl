# PRD: Project layout versioning and guided `cyclopsctl upgrade`

Launch this tag after `docs/archive/prd-verification-health.md` (and optionally `docs/prd-model-tier-routing.md`). It depends on `src/cyclopsctl/version.py`, `src/cyclopsctl/workflow_gen.py`, `src/cyclopsctl/memory_cli.py`, `src/cyclopsctl/topics.py`, `src/cyclopsctl/doctor.py`, `src/cyclopsctl/launcher.py`, `src/cyclopsctl/project_setup.py`, `src/cyclopsctl/desk_tui.py`, `src/cyclopsctl/status.py`, and `src/cyclopsctl/cli.py`. It is independent of the factory phases (`prd-factory-02-floor.md` onward) so every existing repository gets a single upgrade path before major factory and orchestrator changes land.

## Overview

Give every cyclopsctl-managed repository a durable layout version stamp and a single, idempotent upgrade flow so major cyclopsctl changes are detected automatically and repaired safely instead of requiring operators to remember scattered commands:

1. **Project metadata stamp (`.cyclopsctl/project.json`).** Record `layoutVersion` (integer schema/layout generation, decoupled from package semver), `cyclopsctlVersion` (installed `get_package_version()`), `updatedAt`, and `appliedMigrations`. Existing repos with `.cyclopsctl/tasks/tasks.json` and no `project.json` are recognized as legacy layout `v1`; new `cyclopsctl init` runs stamp `CURRENT_LAYOUT_VERSION` (`2`).
2. **Unified migration registry (`src/cyclopsctl/upgrade.py`).** Consolidate existing scattered upgrade steps into ordered, idempotent migrations with deterministic detection, `.bak` backups, and zero LLM calls:
   - `reference-files-sync` — match `prd.example.md`, `.cursor/rules/cyclopsctl/agent-workflow.mdc`, and `.cursor/skills/cyclopsctl/SKILL.md` to the running install.
   - `workflow-refresh` — refresh stale cyclopsctl-owned workflow files (`update-handover-prompt.md`, `ai-context.md` rules blocks) with `.bak` backups and the foreign-file guard.
   - `ai-context-policy-migrate` — convert old-form `ai-context.md` (no `## Start here`) into policy form, running the one-time `## Project Memory` → `facts.jsonl` import first and saving `ai-context.md.bak`.
   - `topic-index-sync` — rewrite the `<!-- cyclopsctl:topic-index -->` block in policy-form `ai-context.md` to match `ai-context/topics/*.md`.
   - Plus read-only **advisories** (non-mutating hints): dead `paths:` entries in topic frontmatter pointing at missing files, and missing `.cyclopsctl/` entry in `.gitignore`.
3. **Standalone CLI (`cyclopsctl upgrade`).** Preview the exact plan (`--check` exits `2` when upgrades are pending, `0` when clean), ask for confirmation on a TTY (or apply directly with `--yes`), refuse to run during an active run or agent session (`refuse_operator_cli`), apply each pending migration, and atomically stamp `.cyclopsctl/project.json`.
4. **Doctor, launch, init, and desk surfacing.**
   - `cyclopsctl doctor` adds a `Project version` check showing layout/package mismatch, pending migrations, newer-layout warnings, and remediation (`cyclopsctl upgrade`).
   - `cyclopsctl launch` detects pending upgrades on interactive TTYs and offers to run the upgrade plan before starting a run (never blocking non-TTY or `--yes` automation).
   - `cyclopsctl init` stamps `.cyclopsctl/project.json` on completion.
   - The pipeline desk (`desk_tui.py`) displays a single non-intrusive status notice when an initialized repository has pending upgrades or was written by a newer cyclopsctl layout, without pulling SDK or run-loop imports into desk modules.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-project-upgrade.md` on a new tag.

## Problem

Checked against the current codebase:

- **No project-side version or layout metadata exists.** `pyproject.toml` stays at `0.1.12` across multiple major feature phases (`prd-context.md`, `prd-parallel.md`, `prd-iteration.md`, `prd-run-recovery.md`, `prd-audit.md`), and `.cyclopsctl/` stores no record of which cyclopsctl version or layout an existing project was scaffolded or last upgraded for.
- **Upgrade steps are fragmented across four separate surfaces:**
  1. `workflow_gen.sync_installed_reference_files` runs silently during `doctor`, `launch`, and `run`.
  2. `workflow_gen.refresh_stale_workflow_files` runs automatically inside `launcher.refresh_stale_workflow_at_launch`, and manually via `cyclopsctl init --refresh-workflow`.
  3. `cyclopsctl memory migrate` (`memory_cli.py`) converts old-form `ai-context.md` to policy form, but is only surfaced as an informational `[NOTE]` inside `doctor.check_context` and never offered at launch.
  4. `doctor --fix` (`doctor.apply_safe_fixes`) only writes a stub `.env` when `CURSOR_API_KEY` is missing.
- **Older projects silently stay on outdated layouts.** Even this repository has `ai-context/topics/` files while its root `ai-context.md` remains in old form (injecting ~24 KB on every turn) until an operator manually notices the doctor note and runs `cyclopsctl memory migrate`.
- **Windows desk users bypass `launch`.** Bare `cyclopsctl` on Windows opens the pipeline desk directly (`_dispatch_bare_argv_desk`), so launch-only checks never reach operators who launch runs from the desk.
- **Upcoming major changes need one migration hook.** Future orchestrator and factory phases will add config sections, state layouts, and workflow conventions; without a versioned migration registry, each new phase has to invent another ad-hoc doctor check and manual command.

## Goals

- `.cyclopsctl/project.json` stores `version` (`1`), `layoutVersion` (int), `cyclopsctlVersion` (str), `updatedAt` (UTC ISO-8601 `Z`), and `appliedMigrations` (ordered unique list of migration ids), written atomically via `state.write_atomic`.
- `CURRENT_LAYOUT_VERSION = 2` is defined in one place (`src/cyclopsctl/upgrade.py`). An initialized project (`tasks.json` present) without `project.json` is assessed as legacy `layoutVersion = 1`; a greenfield repo with no `tasks.json` and no `project.json` is not flagged as needing an upgrade.
- `assess_project_upgrade(project_root)` is pure read-only inspection (no writes, no network, no SDK, no subprocesses beyond optional git-free file checks) and returns a structured `UpgradePlan` containing:
  - recorded vs installed `layoutVersion` and `cyclopsctlVersion`,
  - `newer_than_installed: bool` when `recorded_layout > CURRENT_LAYOUT_VERSION`,
  - ordered pending `MigrationDetection` items (only migrations whose `detect()` finds real work),
  - read-only `UpgradeAdvisory` items (dead topic `paths:`, missing `.cyclopsctl/` gitignore entry).
- `apply_project_upgrade(project_root, ...)` refuses to run during an active run or agent session (`refuse_operator_cli`), refuses when `newer_than_installed` is true, applies every pending migration in order with `.bak` backups before overwriting tracked workflow/context files, and atomically writes `.cyclopsctl/project.json` when all migrations succeed.
- `cyclopsctl upgrade` prints the exact plan (pending migrations, files affected, and advisories):
  - `--check` never writes anything; exits `0` when up to date, `2` when upgrades are pending, and `1` on corrupt metadata or `newer_than_installed`.
  - Interactive TTY asks `Apply <n> upgrade(s) to this project? [y/N]` (default no). Non-TTY without `--yes` exits `1` and writes nothing.
  - Running `cyclopsctl upgrade` a second time after a clean upgrade prints `Project is up to date` and writes nothing.
- `cyclopsctl doctor` runs `check_project_version(project_root)` and reports:
  - `[PASS]` when `project.json` matches `CURRENT_LAYOUT_VERSION` and no migrations are pending (noting a package version bump cleanly if only `cyclopsctlVersion` changed).
  - `[NOTE]` when upgrades are pending (listing migration ids and remediation `Run cyclopsctl upgrade --project-root <root>`).
  - `[FAIL]` when `project.json` is corrupt JSON / invalid schema, or `[NOTE]` warning when `layoutVersion > CURRENT_LAYOUT_VERSION` (instructing the operator to upgrade the installed `cyclopsctl` package).
- `cyclopsctl launch` checks `assess_project_upgrade` on interactive TTYs before prompting for cycle/model choices: if upgrades are pending (and no active run), prints the concise plan and asks `Run project upgrade now? [y/N]`. Saying yes applies the upgrade and re-gathers launch status; saying no continues launch unchanged. Non-TTY and `--yes` print a one-line stderr hint and never block on stdin.
- `cyclopsctl init` stamps `.cyclopsctl/project.json` with `CURRENT_LAYOUT_VERSION` on non-dry-run completion.
- `desk_tui.py` shows a single notice line in the desk view when an initialized repo has pending upgrades (or a newer layout than installed), keeping `tests/test_desk_import_boundary.py` green and leaving minimal/uninitialized desk renders unchanged.
- All behaviors are covered by pytest with temporary directories (no network, no live SDK calls, no real subprocesses).

## Non-goals

- Running `pip install`, `git pull`, or checking PyPI/GitHub for newer releases of the `cyclopsctl` package.
- Invoking any LLM / Cursor SDK agent during `upgrade`, `doctor`, or `assess_project_upgrade` (codebase-to-memory semantic auditing is a separate future PRD).
- Automatically rewriting user-owned settings in `cyclopsctl.toml`, modifying task records in `.cyclopsctl/tasks/tasks.json`, or creating new topic files under `ai-context/topics/`.
- Changing `doctor --fix` behavior (it stays limited to creating a stub `.env` so `cyclopsctl upgrade` is the single owner of project upgrades).
- Modifying `ai-context.md`, `update-handover-prompt.md`, or `.cyclopsctl/project.json` of this repository during implementation tasks of this phase.
- Downgrading a project whose `layoutVersion` is greater than the installed `CURRENT_LAYOUT_VERSION`.

## Rollout safety

This phase adds `src/cyclopsctl/upgrade.py` and `src/cyclopsctl/upgrade_cli.py` and edits `memory_cli.py`, `doctor.py`, `launcher.py`, `project_setup.py`, `desk_tui.py`, and `cli.py` on an editable checkout while cyclopsctl runs itself.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being live in the running orchestrator.
- **No implementation task mutates this repository's own workflow or context files.** Never run `cyclopsctl upgrade` or `memory migrate` against this checkout inside tests or implementation tasks; tests use `tmp_path` exclusively.
- **Desk import boundary stays strict.** `src/cyclopsctl/upgrade.py` must **not** import `cursor_sdk`, `cyclopsctl.loop`, `cyclopsctl.runner`, `cyclopsctl.session`, or `cyclopsctl.sdk_bridge` at module level (or inside `assess_project_upgrade`). `desk_tui.py` imports `assess_project_upgrade` lazily inside the render helper wrapped in `try ... except Exception`, so a corrupt file or import error never breaks desk rendering.
- **Existing desk and doctor tests stay green without fixture rewrites.**
  - `desk_tui.py` renders **no** upgrade line when `.cyclopsctl/tasks/tasks.json` is absent or when `assess_project_upgrade` reports no pending upgrades — preserving exact output for existing `test_desk_tui.py` and `test_factory_desk_pane.py` fixtures.
  - `check_project_version` returns an informational `[NOTE]` (not `[FAIL]`) for legacy `v1` repos without `project.json`, so existing brownfield doctor tests that expect exit code `0` continue to pass.
  - `launcher.py` skips the interactive upgrade prompt when `not interactive`, `assume_yes` is true, or `action` is `DOCTOR` / `MODELS`, so non-interactive launcher tests and scripted runs do not see unexpected stdin reads.

## Project metadata schema (`.cyclopsctl/project.json`)

Path constant: `PROJECT_METADATA_REL = Path(".cyclopsctl/project.json")`.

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

Validation rules (`load_project_metadata(project_root) -> ProjectMetadata | None`):
- Missing file → return `None`.
- Invalid JSON or root not a dict → raise `ProjectMetadataError`.
- `version`: must be integer `1` (reject bools and other values).
- `layoutVersion`: must be integer `>= 1` (reject bools).
- `cyclopsctlVersion`: must be non-empty string.
- `updatedAt`: must be non-empty string.
- `appliedMigrations`: must be list of non-empty strings (preserve order, dedupe on save).
- Unknown top-level keys are ignored on load and preserved on save so future phases can store additive metadata without breaking older readers.
- `save_project_metadata(project_root, metadata)` creates `.cyclopsctl/` if needed and writes via `state.write_atomic(..., newline="\n")`.

### Layout version detection rules

| Project state on disk | `initialized` | `recorded_layout_version` | `recorded_cyclopsctl_version` |
|---|---|---|---|
| `project.json` present and valid | `True` | `metadata.layout_version` | `metadata.cyclopsctl_version` |
| No `project.json`, `.cyclopsctl/tasks/tasks.json` present | `True` | `1` (inferred legacy) | `None` |
| No `project.json`, no `tasks.json` | `False` | `None` | `None` |

`CURRENT_LAYOUT_VERSION = 2`:
- Layout `1`: pre-versioning projects (may have old-form `ai-context.md`, stale update handover templates, out-of-sync reference files, or missing topic index).
- Layout `2`: policy-form `ai-context.md`, native topic-aware `update-handover-prompt.md`, synced reference copies, and synchronized topic index block.

## Migration registry (`src/cyclopsctl/upgrade.py`)

### Data model

- `MigrationDetection(frozen=True)`: `migration_id: str`, `target_layout_version: int`, `summary: str`, `affected_paths: tuple[str, ...]`, `details: tuple[str, ...] = ()`.
- `MigrationApplyResult(frozen=True)`: `migration_id: str`, `changed_paths: tuple[str, ...]`, `backup_paths: tuple[str, ...] = ()`, `skipped_paths: tuple[str, ...] = ()`, `notes: tuple[str, ...] = ()`.
- `UpgradeAdvisory(frozen=True)`: `kind: str`, `detail: str`, `remediation: str | None = None`.
- `UpgradePlan(frozen=True)`:
  - `project_root: Path`
  - `initialized: bool`
  - `current_layout_version: int` (`CURRENT_LAYOUT_VERSION`)
  - `recorded_layout_version: int | None`
  - `installed_cyclopsctl_version: str`
  - `recorded_cyclopsctl_version: str | None`
  - `metadata_present: bool`
  - `newer_than_installed: bool`
  - `pending: tuple[MigrationDetection, ...]`
  - `advisories: tuple[UpgradeAdvisory, ...]`
  - Property `needs_upgrade: bool`: `True` when `initialized` and not `newer_than_installed` and (`bool(pending)` or `(recorded_layout_version or 0) < current_layout_version` or `not metadata_present`).
  - Property `has_file_changes: bool`: `bool(pending)`.
- `UpgradeResult(frozen=True)`:
  - `plan: UpgradePlan`
  - `applied: tuple[MigrationApplyResult, ...]`
  - `metadata_written: bool`
  - `layout_version_after: int`
  - `cyclopsctl_version_after: str`

### Ordered v2 migrations

Each migration implements `detect(project_root: Path) -> MigrationDetection | None` (read-only!) and `apply(project_root: Path) -> MigrationApplyResult`. Every migration is idempotent: running `detect()` immediately after a successful `apply()` returns `None` (unless a foreign file was intentionally left alone, which is reported as a note rather than an infinite loop).

| Order | `id` | `detect()` (read-only) | `apply()` |
|---|---|---|---|
| 1 | `reference-files-sync` | Compares `INSTALLED_REFERENCE_FILES` (`prd.example.md`, `.cursor/rules/cyclopsctl/agent-workflow.mdc`, `.cursor/skills/cyclopsctl/SKILL.md`) against bundled templates using the same canonicalization as `sync_installed_reference_files`, without writing. Returns differing/missing paths. | Calls `sync_installed_reference_files(project_root)`. |
| 2 | `workflow-refresh` | Calls `detect_stale_workflow_files(project_root)` and filters to files that `refresh_stale_workflow_files` would actually rewrite (excluding `current-handover-prompt.md`, excluding foreign `ai-context.md` that would be skipped, and excluding files whose rendered result already matches existing content). | Calls `refresh_stale_workflow_files(WorkflowGenConfig(project_root=project_root, prd_path=None))`, preserving `.bak` backups and foreign-file guard. |
| 3 | `ai-context-policy-migrate` | When `ai-context.md` exists and `not is_policy_form(text)`, returns detection listing deleted headings (`## Architecture & Data Model`, `## Where Things Live`, `## Project Memory`) with character counts and any non-allowlisted headings that will no longer be injected. | Writes `ai-context.md.bak` (`workflow_backup_path`), imports `## Project Memory` into `.cyclopsctl/memory/facts.jsonl` if absent (`import_project_memory_if_absent`), rewrites `ai-context.md` atomically via shared helper from `memory_cli.py`. |
| 4 | `topic-index-sync` | When `ai-context.md` exists and is in policy form (or will be after migration 3, checked cleanly on the post-step file during apply; during `detect()`, checked only when `ai-context.md` is already policy form and `ai-context/topics/` has `.md` files), returns detection if `read_topic_index(text)` is `None` or differs from `read_topic_index(generate_topic_index_block(topics))`. | Calls `rewrite_topic_index_file(project_root / "ai-context.md", project_root / "ai-context" / "topics")`. |

Note on shared `memory_cli.py` helper:
- Extract `plan_ai_context_migration(text: str) -> list[str]` and `migrate_ai_context_file(project_root: Path, *, write_backup: bool = False) -> tuple[bool, Path | None]` in `src/cyclopsctl/memory_cli.py` (or `src/cyclopsctl/memory_migrate.py` imported by both `memory_cli.py` and `upgrade.py`) so `cyclopsctl memory migrate` and `upgrade`'s `ai-context-policy-migrate` never diverge. `cyclopsctl memory migrate` keeps its exact existing CLI flags, output lines, and behavior.

Note on read-only reference check helper in `workflow_gen.py`:
- Add `detect_outdated_reference_files(project_root: Path) -> tuple[str, ...]` in `src/cyclopsctl/workflow_gen.py` sharing `_installed_reference_template` and `_canonicalize_reference` with `sync_installed_reference_files`, so `upgrade --check` and `assess_project_upgrade` can inspect reference files without mutating disk.

### Read-only advisories (`assess_project_upgrade`)

Advisories are reported in `cyclopsctl upgrade` output (and when `--check` runs) without modifying user files:

1. **`dead-topic-paths`**: For each valid topic under `ai-context/topics/*.md`, check every path in `topic.paths`. If `(project_root / rel_path)` does not exist (neither file nor directory, ignoring glob wildcards containing `*`, `?`, or `[`), emit an advisory naming the topic file and missing path(s), suggesting updating the topic frontmatter.
2. **`gitignore-missing-cyclopsctl`**: When `.git` exists at `project_root` and `.gitignore` either does not exist or has no line ignoring `.cyclopsctl` / `.cyclopsctl/`, emit an advisory suggesting adding `.cyclopsctl/` to `.gitignore`.

Advisories alone do **not** make `needs_upgrade` true and do **not** cause `upgrade --check` to exit `2`.

## CLI: `cyclopsctl upgrade` (`src/cyclopsctl/upgrade_cli.py`, `src/cyclopsctl/cli.py`)

```text
cyclopsctl upgrade [--check] [--yes] [--project-root PATH] [--plain]
```

Register `"upgrade"` in `_KNOWN_COMMANDS` in `src/cyclopsctl/cli.py` so `cyclopsctl upgrade` is never rewritten to `launch`.

Behavior and exit codes:

| Case | Exit code | Behavior |
|---|---|---|
| Corrupt `.cyclopsctl/project.json` | `1` | Print error naming the file and issue; write nothing. |
| Uninitialized project (`not plan.initialized`) | `0` | Print `No cyclopsctl project found at <root>. Run cyclopsctl init first.` Write nothing. |
| `plan.newer_than_installed` (`layoutVersion > CURRENT_LAYOUT_VERSION`) | `1` | Print `Project uses cyclopsctl layout v<recorded>, newer than installed cyclopsctl <installed> (layout v<current>). Upgrade cyclopsctl first.` Write nothing. |
| `--check` and `not plan.needs_upgrade` | `0` | Print `Project is up to date (layout v<n>, cyclopsctl <ver>).` Print any advisories. Write nothing. |
| `--check` and `plan.needs_upgrade` | `2` | Print the full upgrade plan (layout/version summary, each pending migration with affected paths/details, and advisories). Write nothing. |
| Apply path, `not plan.needs_upgrade` and `recorded_cyclopsctl_version == installed` | `0` | Print `Project is up to date (layout v<n>, cyclopsctl <ver>).` Print any advisories. Write nothing. |
| Apply path, `not plan.needs_upgrade` and only `cyclopsctlVersion` differs | `0` | Guard with `refuse_operator_cli`, update `cyclopsctlVersion` and `updatedAt` in `project.json`, print one confirmation line. |
| Apply path, `plan.needs_upgrade`, active run or `CYCLOPSCTL_AGENT_SESSION=1` | `1` | Refused via `refuse_operator_cli("upgrade", root)`. Write nothing. |
| Apply path, `plan.needs_upgrade`, no terminal and no `--yes` | `1` | Print `cyclopsctl: error: upgrade requires --yes when there is no terminal.` Write nothing. |
| Apply path, `plan.needs_upgrade`, user declines `[y/N]` | `1` | Print `Upgrade cancelled.` Write nothing. |
| Apply path, `plan.needs_upgrade`, confirmed or `--yes` | `0` | Apply migrations in order, print updated/backup paths per migration, stamp `.cyclopsctl/project.json` with `CURRENT_LAYOUT_VERSION` and `installed_cyclopsctl_version`, print advisories. |

## Doctor, launch, init, and desk wiring

### 1. `cyclopsctl doctor` (`src/cyclopsctl/doctor.py`)

Add `check_project_version(project_root: Path) -> DiagnosticCheck | None` and call it in `run_diagnostics` when `native_tasks_storage_exists(project_root)` or `PROJECT_METADATA_REL` exists:

- Corrupt `project.json` → `passed=False`, name `"Project version"`, detail naming the parse/validation error.
- `plan.newer_than_installed` → `passed=True, informational=True`, detail `"Project uses layout v<rec> (cyclopsctl <rec_ver>), newer than installed cyclopsctl <inst> (layout v<cur>)"`, remediation `"Upgrade your installed cyclopsctl package before running tasks on this project."`.
- `plan.needs_upgrade` → `passed=True, informational=True`, detail listing recorded vs current layout (`layout v1 -> v2` or `project.json missing`) and pending migration ids (e.g. `pending: workflow-refresh, ai-context-policy-migrate`), remediation `f"Run \`cyclopsctl upgrade --project-root {root}\` to apply pending project upgrades."`.
- Up to date, same version → `passed=True, informational=False`, detail `"Layout v<n> matches installed cyclopsctl <ver>"`.
- Up to date, package version differs (`recorded_cyclopsctl_version != installed`) → `passed=True, informational=True`, detail `"Layout v<n> is current (project stamped by cyclopsctl <rec_ver>, installed <inst>)"`, remediation `f"Run \`cyclopsctl upgrade --project-root {root}\` to refresh project metadata."`.

Note on check ordering in `run_diagnostics`: run `check_project_version` **before** `check_installed_reference_files` (or before `run_brownfield_readiness_checks`) so `Project version` reflects reference-file drift accurately before `check_installed_reference_files` syncs them. Keep `check_installed_reference_files` working as today for existing doctor tests.

### 2. `cyclopsctl launch` (`src/cyclopsctl/launcher.py`)

Add `maybe_offer_upgrade_at_launch(config: LaunchConfig, *, interactive: bool, assume_yes: bool, prompts: LaunchPrompts | None = None, stdout_or_stderr=sys.stderr) -> bool` called inside `run_launch` right after `print_launch_status` and only when `resolved_action` is `LaunchAction.RUN` (never for `DOCTOR`, `MODELS`, or `BOOTSTRAP`):

- Calls `assess_project_upgrade(config.project_root)`. On `ProjectMetadataError`, prints a warning to stderr and returns `False`.
- If `plan.newer_than_installed`: prints a warning to stderr naming the newer layout version and returns `False`.
- If `not plan.needs_upgrade`: returns `False` silently.
- If `not interactive` or `assume_yes`: prints one stderr line (`cyclopsctl: project upgrade available (layout v<from> -> v<to>, <n> pending) — run \`cyclopsctl upgrade\``) and returns `False` (never reads stdin).
- If `interactive` and `not assume_yes`:
  - Checks `cyclopsctl_run_active(root)` and `agent_session_active()`; if active, prints the one-line hint and skips prompting.
  - Prints the concise plan (pending migration ids and affected paths) and asks via `ask.ask_confirm("Run project upgrade now?", default=False)` (so pressing Enter without opting in never modifies files).
  - If confirmed, runs `apply_project_upgrade(config.project_root)`, prints the applied summary, and returns `True`. `run_launch` then re-runs `gather_launch_status` so `status.checks` reflects the upgraded workspace.

Add `--no-upgrade-prompt` flag on `launch` in `src/cyclopsctl/cli.py` to suppress the interactive prompt when desired.

### 3. `cyclopsctl init` (`src/cyclopsctl/project_setup.py`)

At the end of `run_project_setup` (when `not config.dry_run`), call `stamp_project_metadata(config.project_root, applied_migrations=...)` from `src/cyclopsctl/upgrade.py` so every newly initialized or setup-repaired repository immediately records `layoutVersion = CURRENT_LAYOUT_VERSION` and `cyclopsctlVersion = get_package_version()`.

### 4. Pipeline desk (`src/cyclopsctl/desk_tui.py`)

Add a lightweight helper `_project_upgrade_notice(project_root: Path) -> str | None` in `desk_tui.py`:
- Returns `None` immediately when `(project_root / ".cyclopsctl" / "tasks" / "tasks.json")` is not a file and `(project_root / ".cyclopsctl" / "project.json")` is not a file.
- Lazily imports `assess_project_upgrade` inside `try ... except Exception: return None`.
- When `plan.newer_than_installed`: returns `"Project uses layout v<rec> (newer than installed v<cur>) — upgrade cyclopsctl"`.
- When `plan.needs_upgrade`: returns `"Upgrade available: layout v<from> -> v<to> (<n> change(s)) — run cyclopsctl upgrade"` (when `has_file_changes`) or `"Project metadata needs stamp (layout v<cur>) — run cyclopsctl upgrade"` (when only metadata stamp is missing).
- Otherwise returns `None`.
- In `build_desk_renderable`, when `_project_upgrade_notice(project_root)` returns a string, render it as one yellow line right under `build_header(project_root)`.

## Files

| File | Role |
|---|---|
| `src/cyclopsctl/upgrade.py` | `CURRENT_LAYOUT_VERSION`, `PROJECT_METADATA_REL`, `ProjectMetadata`, `ProjectMetadataError`, `load_project_metadata`, `save_project_metadata`, `stamp_project_metadata`, `Migration`, `MIGRATIONS` registry, `assess_project_upgrade`, `apply_project_upgrade`, advisory checks; SDK-free |
| `src/cyclopsctl/upgrade_cli.py` | `add_upgrade_subparser`, `run_upgrade_command`, plain/Rich plan rendering, exit codes `0`/`1`/`2` |
| `src/cyclopsctl/workflow_gen.py` | Read-only `detect_outdated_reference_files(project_root)` sharing canonicalization with `sync_installed_reference_files` |
| `src/cyclopsctl/memory_cli.py` | Export reusable `plan_ai_context_migration` and `migrate_ai_context_file(..., write_backup=...)` shared with `upgrade.py` |
| `src/cyclopsctl/doctor.py` | `check_project_version(project_root)` wired into `run_diagnostics` with remediation |
| `src/cyclopsctl/launcher.py` | `maybe_offer_upgrade_at_launch` wired into `run_launch` for interactive TTY `RUN` actions |
| `src/cyclopsctl/project_setup.py` | Stamp `.cyclopsctl/project.json` after non-dry-run `run_project_setup` |
| `src/cyclopsctl/desk_tui.py` | Lazy, guarded `_project_upgrade_notice` rendered only when an initialized repo has pending upgrades or newer layout |
| `src/cyclopsctl/cli.py` | Register `upgrade` subcommand and `_KNOWN_COMMANDS` entry; add `--no-upgrade-prompt` on `launch` |

## Tests

Pytest only, no network, no live SDK calls, all mutations inside `tmp_path`:

- **`tests/test_upgrade.py`:**
  - `load_project_metadata` / `save_project_metadata` round-trip, atomic write, unknown top-level keys preserved, corrupt JSON / invalid types raise `ProjectMetadataError`.
  - Greenfield dir (no `tasks.json`, no `project.json`) → `initialized=False`, `needs_upgrade=False`.
  - Legacy repo (`tasks.json`, no `project.json`, old-form `ai-context.md`, stale `update-handover-prompt.md`, outdated skill) → `recorded_layout_version=1`, detects `reference-files-sync`, `workflow-refresh`, and `ai-context-policy-migrate`.
  - `apply_project_upgrade` executes migrations in order, creates `ai-context.md.bak` and `update-handover-prompt.md.bak`, imports `## Project Memory` into `facts.jsonl`, rewrites `ai-context.md` to policy form with topic index, and stamps `project.json` at `layoutVersion=2`.
  - Second call to `assess_project_upgrade` after apply returns `pending=()` and `needs_upgrade=False` (idempotency).
  - Foreign `ai-context.md` (not cyclopsctl-generated) is left alone by `workflow-refresh` and does not cause an infinite pending loop.
  - Project with `layoutVersion=99` sets `newer_than_installed=True` and `apply_project_upgrade` refuses without modifying `project.json`.
  - Advisories: dead path in `ai-context/topics/foo.md` emits `dead-topic-paths` (glob paths like `src/*.py` do not false-positive); git repo without `.cyclopsctl/` in `.gitignore` emits `gitignore-missing-cyclopsctl`; advisories alone keep `needs_upgrade=False`.
  - `apply_project_upgrade` is refused when `CYCLOPSCTL_AGENT_SESSION=1` or when `.cyclopsctl/state.json` shows a live running pid (`refuse_operator_cli`).
  - Import boundary subprocess test: importing `cyclopsctl.upgrade` does not import `cursor_sdk`, `cyclopsctl.loop`, `cyclopsctl.runner`, `cyclopsctl.session`, or `cyclopsctl.sdk_bridge`.
- **`tests/test_upgrade_cli.py`:**
  - `cyclopsctl upgrade` is in `_KNOWN_COMMANDS` and never rewritten to `launch`.
  - `--check` exits `0` when up to date, `2` when upgrades pending (and writes nothing), `1` when corrupt or `newer_than_installed`.
  - Non-TTY without `--yes` exits `1` and writes nothing; `--yes` applies cleanly and exits `0`.
  - Interactive decline (`n` or empty Enter) exits `1` and writes nothing; `y` applies and exits `0`.
- **`tests/test_doctor.py`:**
  - `check_project_version` returns `[PASS]` when stamped and current, `[NOTE]` with `cyclopsctl upgrade` remediation for legacy `v1` or pending migrations, `[NOTE]` for `newer_than_installed`, and `[FAIL]` for corrupt `project.json`.
- **`tests/test_launcher.py`:**
  - Interactive TTY with pending upgrade prompts once; declining continues launch unchanged; accepting runs upgrade and refreshes status.
  - Non-TTY, `--yes`, `--no-upgrade-prompt`, and `action=DOCTOR`/`MODELS` never prompt on stdin.
- **`tests/test_project_setup.py`:**
  - `run_project_setup` creates `.cyclopsctl/project.json` at `CURRENT_LAYOUT_VERSION` (and skips it on `dry_run=True`).
- **`tests/test_desk_tui.py` & `tests/test_desk_import_boundary.py`:**
  - Minimal desk fixture without `tasks.json` renders identically to before (no upgrade banner).
  - Initialized repo with legacy layout renders the `Upgrade available` notice line; up-to-date repo renders no banner.
  - `tests/test_desk_import_boundary.py` passes unchanged.

## Acceptance

```bash
python -m pytest tests/test_upgrade.py tests/test_upgrade_cli.py tests/test_doctor.py tests/test_launcher.py tests/test_project_setup.py tests/test_desk_tui.py tests/test_desk_import_boundary.py
```

- `python -m pytest` passes with zero regressions.
- On a copy of a pre-v2 project (with `tasks.json`, old-form `ai-context.md`, stale `update-handover-prompt.md`, and no `project.json`), `cyclopsctl upgrade --check` exits `2` and lists all pending migrations without writing any files; `cyclopsctl upgrade --yes` exits `0`, creates `.bak` backups, migrates `ai-context.md` to policy form, imports legacy facts, syncs reference files, and writes `.cyclopsctl/project.json` at `layoutVersion: 2`; a subsequent `cyclopsctl upgrade --check` exits `0` and `cyclopsctl doctor` reports `[PASS] Project version`.

## Documentation

Update in the same phase:
- `docs/cli/upgrade-cli.md` — `.cyclopsctl/project.json` schema, layout version vs package version, migration registry, `cyclopsctl upgrade` flags/exit codes, and doctor/launch/desk integration. Add one bullet in `docs/index.md` under CLI.
- `docs/cli/doctor-cli.md` and `docs/cli/launch-cli.md` — document the `Project version` doctor check and the interactive launch upgrade offer.
- `docs/runtime/pipeline-desk.md` — note the upgrade-available banner on initialized repos.
- `README.md` command list — add one line for `cyclopsctl upgrade`.
- Both operator skills (`src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` and `.cursor/skills/cyclopsctl/SKILL.md`) — short mention of `cyclopsctl upgrade [--check]`.
