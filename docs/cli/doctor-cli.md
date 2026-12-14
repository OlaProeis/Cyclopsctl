# Doctor diagnostics CLI

`cyclopsctl doctor` (alias `cyclopsctl check`) runs preflight-only diagnostics before a long cyclopsctl run. It validates toolchain and configuration without starting agents or mutating the task queue.

## Commands

```bash
cyclopsctl doctor --project-root /path/to/project
cyclopsctl check --project-root /path/to/project --plain
cyclopsctl doctor --config cyclopsctl.toml --project-root /path/to/project
cyclopsctl doctor --project-root /path/to/project --fix
```

Shared flags: `--config`, `--project-root`, `--current-handover`, `--complexity-report`, `--tag`, `--plain`, `--no-env`, `--fix`.

## Checks

| Check | When | Pass criteria |
|-------|------|---------------|
| `CURSOR_API_KEY` | Always | Non-empty after optional `.env` load |
| Cursor SDK bridge | Always | Env configured, Windows bootstrap succeeds, or not required |
| `Native tasks` | Always | Readable `tasks.json`, or greenfield NOTE when no queue yet |
| Complexity report | When `tasks.json` exists | File exists; valid JSON object; counts entries via `parse_complexity_report_data` (both `modelTier` and legacy numeric `complexityScore`) |
| Cloud | When `tasks.json` exists | `check_cloud_queue` → `check_queue_capabilities`: PASS when no cloud tasks remain or cloud is ready; NOTE (still exit 0) when tasks with `executor: "cloud"` remain but `[cloud] enabled` is false and/or `needsRepo` tasks have no `origin` remote — same line as run-start `Queue needs:` (see `doctor-cloud-check.md`, `docs/runtime/cloud-executor.md`) |
| Handover Task ID | Launch only (`run_launch_diagnostics`) | File exists; `# Task ID: <n>` parses |
| Native queue next | Launch only | `TaskBackend.get_next()` succeeds; task found or queue empty (reported as NOTE) |
| Native pending list | Launch only | Pending queue summary via `TaskBackend` |
| context | Always | Informational policy/topics/facts review; row omitted when clean — see `doctor-context-check.md` |
| Lean toolchain / Lean elan / Lean Mathlib cache | When `lakefile.lean` or `lakefile.toml` exists at project root or under `lean/` | `lake`/`lean` on PATH and version vs `lean-toolchain`; optional NOTE for missing `elan` or Mathlib cache — see `doctor-lean-toolchain.md` |
| Project version | Task store or `.cyclopsctl/project.json` present | Layout and package stamp via `check_project_version`; row omitted when both are absent; corrupt metadata FAILs; newer layout, legacy v1, pending upgrades, and a version-stamp mismatch are NOTEs — see `doctor-project-version.md` |

When native `tasks.json` exists, doctor and launch add **brownfield readiness** warn-by-default checks (handover drift, stale workflow, tag mismatch, etc.) via `TaskBackend` — see `docs/testing/brownfield-readiness.md`. The **Reference files** check rewrites `prd.example.md`, `.cursor/skills/cyclopsctl/SKILL.md`, and `.cursor/rules/cyclopsctl/agent-workflow.mdc` when they differ from the templates in the cyclopsctl package that is running, then shows `[NOTE] Updated from installed cyclopsctl …`. Copies that already match stay `[PASS]`. See `docs/workflow/reference-file-sync.md`. Launch runs extended preflight (handover, `ai-context`, `next`, pending list) and prints a one-line summary (`Pending · Handover · Next · Tag`). The same doctor table is inside the launch overview.

An empty queue is **not** a failure — it is reported clearly as `[NOTE]` and still exits **0** when all other checks pass.

### Project version check

`check_project_version` runs when `.cyclopsctl/tasks/tasks.json` and/or `.cyclopsctl/project.json` exists. It is read-only (`assess_project_upgrade`); remediation is always `cyclopsctl upgrade` (often with `--project-root`). Full detail: [doctor-project-version.md](doctor-project-version.md).

| Doctor line | Meaning | Remediation |
|-------------|---------|-------------|
| `[PASS] Project version` | Stamped layout matches this install and `cyclopsctlVersion` matches; no pending migrations. | — |
| `[NOTE] Project version` | Legacy v1 (tasks present, no `project.json`), pending migration ids, layout current but package stamp differs, or layout newer than this install. Pending ids appear in the detail (`pending: …`). | `cyclopsctl upgrade --project-root <root>` (upgrade the **package** first when layout on disk is newer than installed). |
| *(row omitted)* | Neither task store nor `project.json` present (uninitialized greenfield). | `cyclopsctl init` when ready. |
| `[FAIL] Project version` | Corrupt or invalid `project.json`. | Fix or remove the file; detail names `project.json: <error>`. Contributes to doctor exit **2**. |

NOTE rows keep `passed=True`, so legacy v1 projects still exit **0** when every other check passes. Advisories from `assess_project_upgrade` do not change this row.

## Exit codes

| Code | Meaning |
|------|---------|
| 0 | All checks passed |
| 1 | Startup/tooling failure (API key, bridge) |
| 2 | Configuration/content failure (handover, report, next-task error) |

Configuration errors (`ConfigError`, `EnvLoadError`) use the same CLI error path as `cyclopsctl run`.

## Output

- **TTY stderr:** Rich summary table via `render_diagnostics_rich`
- **`--plain` or non-TTY:** Plain-text lines with `[PASS]`, `[FAIL]`, or `[NOTE]`

Failed checks and empty-queue NOTE rows include a **Remediation** line with copy-pasteable next steps. Plain and Rich modes use the same `format_check_detail()` text so hints stay aligned.

Remediation hints are **context-aware**: mature projects with an existing queue get `cyclopsctl bootstrap --sync-handover-only`, `cyclopsctl tasks show`, or `cyclopsctl bootstrap --append`; greenfield projects get `cyclopsctl init` / `cyclopsctl bootstrap` guidance.

## Safe auto-fix (`--fix`)

`--fix` applies limited filesystem-only repairs, then re-runs diagnostics:

| Condition | Action |
|-----------|--------|
| `CURSOR_API_KEY` missing and no `.env` file | Create stub `.env` with `CURSOR_API_KEY=` placeholder and Cursor settings comment only |

`--fix` never invokes parse-prd, bootstrap pipelines, or agent runs. It does not overwrite an existing `.env`.

## Configuration

`DoctorConfig` in `config.py` requires `--project-root` only. Handover defaults to `current-handover-prompt.md`; the complexity report resolves to `.cyclopsctl/reports/<tag>/complexity-report.json` when present for the active tag (even when `cyclopsctl.toml` sets the default global `.cyclopsctl/reports/complexity-report.json`), falling back to `.cyclopsctl/reports/complexity-report.json`. Values from `cyclopsctl.toml` merge with CLI flags (CLI wins).

## Implementation

| Symbol | Module | Role |
|--------|--------|------|
| `remediation_for_check` | `doctor.py` | Context-aware hint text per check/failure mode |
| `enrich_checks_with_remediation` | `doctor.py` | Attaches remediation to diagnostic results |
| `apply_safe_fixes` | `doctor.py` | `--fix` filesystem actions (stub `.env` only) |
| `check_native_tasks_directory` | `doctor.py` | Native tasks readability / greenfield NOTE |
| `check_cloud_queue` | `doctor.py` | Cloud queue capability NOTE via `check_queue_capabilities` |
| `check_lean_toolchain` | `doctor.py` | Lean 4 Lake toolchain when a lakefile exists; see `doctor-lean-toolchain.md` |
| `check_project_version` | `doctor.py` | Layout and package stamp before reference-file sync; see `doctor-project-version.md` |
| `check_installed_reference_files` | `doctor.py` | Rewrites `prd.example.md`, the cyclopsctl skill, and the agent-workflow rule from the running install when they differ |
| `check_context` | `doctor.py` | Informational policy, topics, index, and always-facts NOTEs; omitted when clean |
| `run_diagnostics` | `doctor.py` | Runs doctor checks; returns enriched `DiagnosticCheck` list |
| `run_launch_diagnostics` | `doctor.py` | Doctor checks plus launch-only file and queue summary |
| `run_doctor` | `doctor.py` | Optional fix pass, prints results, returns exit code |
| `load_doctor_config` | `config.py` | Path merge and validation for doctor (`fix` flag) |
| `_doctor_command` | `cli.py` | Loads `.env`, then calls `run_doctor` |

Tests: `tests/test_doctor.py`.

Related: `docs/cli/doctor-context-check.md`, `docs/cli/doctor-lean-toolchain.md`, `docs/cli/doctor-cloud-check.md`, `docs/setup/env-loading.md`, `docs/workflow/prompt-handover.md`, `docs/workflow/reference-file-sync.md`, `docs/tasks/tasks-cli.md`, `docs/tasks/capabilities.md`.
