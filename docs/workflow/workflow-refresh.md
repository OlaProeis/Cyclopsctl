# Stale workflow detection and selective refresh

Heuristic detection and safe regeneration for brownfield workflow files that predate native `cyclopsctl tasks` CLI conventions.

## Problem

Older adopted repos may still have `ai-context.md` or `update-handover-prompt.md` missing native task-engine instructions or referencing obsolete external task CLIs. Blind overwrite is wrong; silent staleness confuses update-phase agents.

## Staleness heuristics

`workflow_gen.py` evaluates existing files (no LLM):

| File | Stale when |
|------|------------|
| `ai-context.md` | Missing `cyclopsctl tasks`, `Implementation Phase Rules`, or `Update Phase Rules` |
| `update-handover-prompt.md` | Missing `cyclopsctl tasks`; **still instructs** the agent to run `cyclopsctl tasks set-status` (`update_prompt_tells_agent_set_status` — prohibition lines and markdown emphasis are stripped before matching); missing **Cyclopsctl owns status and commits**; selects the "lowest numeric" id; **tells the agent to run a test command** (`update_prompt_runs_tests`: a line with `pytest` / `cargo test` / `npm test` / … and no negation such as "was **not** re-run"); omits `CHANGELOG.md` / `README.md` bookkeeping (`update_prompt_release_note_gaps`); still says to **edit `ai-context.md` additively** (`update_prompt_tells_edit_ai_context_additively`); or never mentions **`ai-context/topics/`** (`update_prompt_missing_topics_guidance`). Older prompts that marked tasks done via `set-status` are stale. Older generated files carried `- [ ] cargo test passes`, which re-runs a 30–60 min suite inside the 20‑min update budget. Matches glued into path tokens (`pytest-of-user`) are ignored. No new staleness rules apply to `ai-context.md` itself. See `update-handover-ownership.md` and `update-phase-topics.md`. |
| `docs/index.md` | Missing expected native workflow doc references |
| `current-handover-prompt.md` | Contains obsolete external task CLI references only (never auto-refreshed) |

## Surfaces

| Entry point | Behavior |
|-------------|----------|
| `cyclopsctl doctor` | `[NOTE]` **Stale workflow** check with per-file reasons; remediation → `cyclopsctl init --refresh-workflow` |
| `cyclopsctl launch` | Same check via brownfield readiness; summary line adds `Workflow: upgrade available` when stale |

## Refresh command

```bash
cyclopsctl init --refresh-workflow
cyclopsctl init --refresh-workflow --project-root /path/to/repo
```

| Behavior | Detail |
|----------|--------|
| Selective | Regenerates only files matching staleness heuristics |
| Preserves | Non-stale customized files are never touched |
| Backup | Every overwritten file is first copied to `<name>.bak` (`workflow_backup_path`); reported as `Workflow refresh backed up:` |
| Foreign guard | `ai-context.md` that does not look cyclopsctl-generated (`looks_cyclopsctl_generated`: no phase-rule headings / handover references) is **skipped** with `Workflow refresh skipped (not cyclopsctl-generated, use --force):` |
| Force | `init --refresh-workflow --force` (`force_workflow`) overwrites foreign files too — still with a `.bak` |
| Logging | stderr logs `Workflow refresh updated:` and `Workflow refresh skipped (not stale):` |
| Templates | Uses native `workflow-*.md` templates from `src/cyclopsctl/templates/` |
| Handover | Never writes `current-handover-prompt.md` |

`--refresh-workflow` runs as part of the normal idempotent `run_project_setup` path (after default workflow generation). Dry-run plans `workflow refresh: <path>` for each stale target. A stale file whose content already equals the generated template is not rewritten (no spurious `.bak`).

## Implementation

| Symbol | Module | Role |
|--------|--------|------|
| `workflow_file_staleness_reasons` | `workflow_gen.py` | Per-file heuristic reasons |
| `detect_stale_workflow_files` | `workflow_gen.py` | Scan project workflow paths |
| `refresh_stale_workflow_files` | `workflow_gen.py` | Selective regeneration entry point; returns `updated_paths`, `skipped_paths`, `backup_paths`, `foreign_paths` |
| `looks_cyclopsctl_generated` / `workflow_backup_path` | `workflow_gen.py` | Foreign-content heuristic (applied to `FOREIGN_CHECK_RELATIVE_PATHS`) and `.bak` path |
| `workflow_upgrade_recommended` | `workflow_gen.py` | True when doctor Stale workflow check reports upgrade |
| `check_stale_workflow_files` | `doctor.py` | Brownfield diagnostic check |
| `run_project_setup` | `project_setup.py` | `--refresh-workflow` repair path and logging |
| `format_launch_summary_line` | `launcher.py` | Appends upgrade hint when stale |

Related: `workflow-generation.md`, `native-workflow-templates.md`, `brownfield-readiness.md`. `prd.example.md`, the cyclopsctl skill, and the agent-workflow rule are a separate check: `reference-file-sync.md`.

## Tests

- `tests/test_workflow_gen.py` — heuristics, selective refresh, customized preserve/overwrite
- `tests/test_workflow_staleness.py` — rules-only `ai-context.md` refresh and update-handover topics/additive staleness
- `tests/test_phase3_structural.py` — `.bak` creation, foreign `ai-context.md` skipped unless forced, no-op when content matches
- `tests/test_doctor.py` — upgrade detail and `--refresh-workflow` remediation
- `tests/test_launcher.py` — `Workflow: upgrade available` in summary line
- `tests/test_project_setup.py` — `init --refresh-workflow` matrix
