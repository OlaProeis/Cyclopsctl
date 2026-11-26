# Queue capability check

Pure inspection of what a tag's queue still needs for cloud execution and phased gates, without contacting Cursor or starting agents. Spec: `docs/archive/prd-cloud-executor.md` (Capability check).

## Module

`src/cyclopsctl/capabilities.py` intentionally does **not** import `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge`, so doctor, bootstrap, and launch can call it before any bridge session.

| Symbol | Role |
|--------|------|
| `QueueCapabilities` | Dataclass: remaining cloud task counts, `cloud_configured`, optional `has_origin_remote`, and phase/gate counts |
| `check_queue_capabilities(store, tag, config, project_root, *, run_git=subprocess.run)` | Build `QueueCapabilities` from the task store, `config.cloud`, and `load_phases_definitions` |
| `format_capabilities(caps)` | One-line operator message, or `""` when nothing to report |
| `report_queue_capabilities_line(caps, *, console, log_info)` | Emit one capability line to console and an info-level run-log callback |
| `format_parse_outcome_lines` / `report_parse_outcome` | Post-parse operator lines (capability, assessment, per-cloud-task reasons); see `parse-outcome-report.md` |

`config` only needs a `.cloud: CloudConfig` attribute (`_CapabilitiesConfig` protocol).

## Counting rules

**Tasks.** Only tasks whose status is not `done` or `cancelled` count toward cloud totals. Cloud tasks use `executor == "cloud"` (`CLOUD_EXECUTOR`). `needsRepo` is counted among those remaining cloud tasks.

**Git origin.** `git remote get-url origin` runs in `project_root` only when at least one remaining cloud task has `needsRepo`. Otherwise `has_origin_remote` stays `None` and `run_git` is not called.

**Phases.** When `phases.json` defines the tag, `phase_count` is the number of phases; `gate_count` is phases that have a gate; `gates_without_mechanical` is gates with missing or blank `mechanical`.

**Configuration.** `cloud_configured` is `config.cloud.is_configured()` (`enabled=true`).

## Formatted line

Returns `""` when `cloud_tasks == 0` and `phase_count == 0`.

Otherwise prefixes with `Queue needs:` and may include:

- `cloud agent (N tasks[, M need the repository])` with `- [cloud] is not enabled.`, `- no origin remote`, or `- ready` when cloud tasks remain
- `Phases (P, G gates, W without a check).` when the tag has phase definitions

Example (from the PRD): `Queue needs: cloud agent (6 tasks, 2 need the repository) - [cloud] is not enabled. Phases (4, 3 gates, 3 without a check).`

## Wiring

| Consumer | Status |
|----------|--------|
| Post-parse report | `bootstrap.report_after_successful_parse` after bootstrap, init, and launch PRD-change parse; see `parse-outcome-report.md` |
| Run start | `loop._log_run_queue_capabilities` after startup resolution; `console.print_operator_line` + `cyclopsctl.cycle` INFO; skipped on `--dry-run`; see `runtime/run-start-capabilities.md` |
| `doctor.py` | `check_cloud_queue` in `run_diagnostics` when `tasks.json` exists; see `cli/doctor-cloud-check.md` |

## Tests

`tests/test_capabilities.py` — cloud counts and format when `[cloud]` is disabled, empty queue, origin check and injectable `run_git`, phase gate counts, and a subprocess import guard.

`tests/test_run_observability.py` — run-start `Queue needs` line before cycle 1 when cloud tasks remain, and omission on a local-only queue during dry-run.