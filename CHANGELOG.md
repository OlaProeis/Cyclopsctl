# Changelog

Newest entries first. The update phase appends one entry per completed task.

## Unreleased

## [0.2.0] - 2026-12-14

### Iteration baseline timeout calibration, failure taxonomy, and stage timing telemetry
- Fixed `check` timeout classification in `iteration_measure.py` (`check timed out` / `check_timeout` instead of collapsing into `check failed`), added structured `failure_kind`, `stage_durations`, `exit_code`, and `timeout_seconds` across `Measurement` (`objectives.json`), `iteration.jsonl`, `iteration-ledger.jsonl`, and `cyclopsctl iterate status --format plain`.
- Added Attempt 0 baseline timeout auto-calibration for `check` and `screen` (probes once up to `measure_timeout_seconds`, calibrates to `ceil(T_base * 1.5)` without consuming `maxFailures`, or stops with `status="stopped"`, `reason="baseline_timeout"` and an actionable runtime fact).
- Added `{{TIMEOUT_DIAGNOSTIC_SECTION}}` to `iterate-prompt.md` so the planner sees elapsed time vs budget, recent wall times, and `protectedPaths` after timeout failures. See `docs/tasks/iteration-measure-stages.md`, `docs/tasks/iteration-advance.md`, and `docs/tasks/iteration-planner-prompt.md`.

### Dynamic replan task-budget expansion and `PARTIAL:` completion banner
- Expanded the run loop's distinct-task budget (`_expand_task_budget` / `RunLoopResult.added_tasks`) automatically when gate or stuck replans add tasks, propagating the updated total to the TUI and desk run metadata.
- Populated `RunLoopResult.remaining_runnable_task_ids` at cycle-cap stops and updated `format_post_run_completion_message` to print `PARTIAL: Completed N task(s) ... — R runnable task(s) remain (#...)` when runnable tasks are still pending. See `docs/tasks/phase-loop.md`, `docs/runtime/distinct-task-budget.md`, and `docs/cli/run-task-budget-flags.md`.

### Task 17 — Document research iteration controls and Lean 4 CLI across docs/ and README.md
- Expanded `docs/cli/lean-cli.md` (axiom audit, JSON contracts), research/Lean sections in `docs/tasks/iteration.md` and iteration config hubs, `README.md` links to the lean CLI; `tests/test_readme_docs.py` asserts README and `docs/index.md` cover `cyclopsctl lean check` / `measure`.

### Task 16 — Update prd.example.md and SKILL.md operator templates with research and Lean examples
- Extended fenced iteration v2, research, and Lean examples in `prd.example.md` and its template; aligned operator SKILL copies with `[iteration]` path/domain keys, measure `valid`/`constraints`, and `cyclopsctl lean check` / `lean measure`. See `docs/setup/prd-example-template.md` and `docs/guides/iteration-operator-surfaces.md`.

### Task 15 — Add conditional Lean 4 toolchain check to cyclopsctl doctor
- `check_lean_toolchain` in `doctor.py` reports `lake`/`lean` vs `lean-toolchain` (and optional Mathlib cache NOTE) only when `lakefile.lean` or `lakefile.toml` exists at the project root or under `lean/`; injectable `which`/`lean_runner` for tests. See `docs/cli/doctor-lean-toolchain.md`.

### Task 14 — Add cyclopsctl lean check and cyclopsctl lean measure CLI subcommands
- Added `src/cyclopsctl/lean_cli.py` and registered `cyclopsctl lean check` / `lean measure` in `cli.py` (`_KNOWN_COMMANDS`); no `CURSOR_API_KEY`. Check supports `--format plain|json` and measure prints one JSON object on stdout. See `docs/cli/lean-cli.md`.

### Task 13 — Implement Lake build runner, lean_check, and lean_measure scoring in lean.py
- Added Lake workspace resolution, `run_lake_build`, `lean_check`, and `lean_measure` in `src/cyclopsctl/lean.py`. Score is `100 * targets_proved + 5 * lemmas_proved - 2 * sorry_count` with no normalize flag; `valid` is false on cheat violations or forbidden axioms. See `docs/tasks/lean-check-measure.md`.

### Task 12 — Implement Lean 4 static cheat scanner and kernel axiom auditor in lean.py
- Added `src/cyclopsctl/lean.py` with a `.lean` static cheat scanner (stripping line/nested-block comments and string literals, excluding `.lake/`) and a `#print axioms` kernel axiom auditor (`audit_lean_axioms`) with injectable `lake env lean` execution and standard-axiom validation. See `docs/tasks/lean-verification.md`.

### Task 11 — Display research fields and latest validity in cyclopsctl iterate status
- `format_iterate_status_plain` appends `Domain`, protected/preserve path counts, `Pivot after`, and `Latest validity: invalid (…)` when configured or when the latest `ok=True` measurement has `valid=False`; JSON status still emits `objective.to_dict()`. See `docs/tasks/iteration-cli.md`.

### Task 10 — Support optional research objective keys in PRD parsing and iteration-parse-rules.md
- PRD parse accepts optional `protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, and `domain`, rejects `null` and invalid types with one repair retry, and copies omitted keys from `[iteration]`. `iteration-parse-rules.md` tells the parser to copy those keys only when the PRD states them. See `docs/tasks/parse-prd-objective-persist.md`.

### Task 9 — Surface protected/preserve paths, hypothesis, and domain guidance in implementation prompt
- `render_iteration_implementation_section` adds optional protected and preserve path lines, current hypothesis/strategy (explicit kwargs or `.cyclopsctl/iteration-planner-meta.json` when `project_root` and `tag` are supplied), and research/Lean domain templates for non-default `domain`. See `docs/tasks/iteration-implementation-prompt.md`.

### Task 8 — Add hypothesis tracking, stagnation pivots, domain templates, and preserve_paths diffstat to iteration_plan
- `iteration_plan.py` parses optional planner `hypothesis` and `strategy`, stores `valid`, `constraints`, `hypothesis`, and `strategy` on the experiment ledger, injects a stagnation-pivot section and research/Lean domain templates into the planner prompt, and omits `preserve_paths` from the pre-planner diffstat with a preserved-artifacts footer. See `docs/tasks/iteration-plan-hypothesis.md`.

### Task 7 — Add research and Lean domain prompt templates and update iterate-prompt.md
- Added `iteration-domain-research.md` and `iteration-domain-lean.md`, and extended `iterate-prompt.md` with optional `hypothesis` / `strategy` in the planner JSON plus `{{STAGNATION_PIVOT_SECTION}}` and `{{DOMAIN_GUIDANCE}}` slots for later wiring. See `docs/tasks/iteration-domain-prompts.md` and `docs/tasks/iteration-planner-prompt.md`.

### Task 6 — Wire baseline_tree, protected/preserve paths, and hypothesis metadata into iteration loop
- `advance_iteration` snapshots `baseline_tree` on attempt 0, checks protected paths on later attempts, passes `preserve_paths` through commit and restore, skips confirmation when `valid` is false, and copies the planner's `hypothesis` and `strategy` onto the next measurement. See `docs/tasks/iteration-advance.md`.

### Task 5 — Add protected-path pre-check, stage timeouts, and constraint parsing to iteration_measure
- `run_iteration_measure` skips check, screen, and measure when `attempt_index >= 1` and `verify_protected_paths` reports hits, forwards separate check and screen timeouts, and parses `valid` / `constraints` so any false constraint forces `valid` false without dropping score, parts, or log. See `docs/tasks/iteration-measure-stages.md`.

### Task 4 — Preserve artifact paths across restore_winning_tree and exclude from commit_winning_tree
- `restore_winning_tree` leaves `preserve_paths` on disk (modified files are not reset; untracked files are not deleted), and `commit_winning_tree` strips those globs from the winning tree. Default remains `()`. See `docs/tasks/iteration-worktree-restore.md` and `docs/tasks/iteration-winning-tree.md`.

### Task 3 — Add glob pattern matching, baseline tree snapshot, and protected-path verification
- Added `matches_iteration_patterns`, `snapshot_baseline_tree` (private index, HEAD unmoved, `.cyclopsctl` / secrets / `preserve_paths` omitted), and `verify_protected_paths` in `iteration_tree.py`. See `docs/tasks/iteration-protected-paths.md`.

### Task 2 — Extend Objective and Measurement schemas with research fields and validity gating
- Added optional research fields (`protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, `domain`, `baselineTree`) to `IterationObjective` and (`valid`, `constraints`, `hypothesis`, `strategy`) to `Measurement` in `iteration_objectives.py` with strict load validation and default omission on save, and gated `is_strict_improvement` / `apply_iteration_measurement` so `ok=True, valid=False` measurements never update `best` or hit `target` while resetting `failure_streak` and incrementing `plateau_streak`.

### Task 1 — Add research iteration keys to IterationConfig and cyclopsctl.toml.example
- Extended `[iteration]` with six optional research/Lean keys (`protected_paths`, `preserve_paths`, `check_timeout_seconds`, `screen_timeout_seconds`, `pivot_after`, `domain`) on `IterationConfig`, with glob validation, preserve-path guards, and a config warning when `pivot_after >= plateau`; documented in `cyclopsctl.toml.example` and `docs/setup/iteration-config.md`.

### Task 10 — Update iteration reference documentation for v2 controls
- Documented v2 iteration controls (`screen`, `confirmRuns`, `minDelta`, `cost`/`maxCost`, confirmation median, and `budget` stop precedence) in `docs/tasks/iteration.md`, `docs/setup/iteration-config.md`, `docs/tasks/iteration-objectives.md`, and `docs/tasks/iteration-measure.md` (hub TOML table already in `docs/setup/cli-configuration.md`).

### Task 9 — Surface screen, confirm_runs, min_delta, and budget in attempt prompt
- `render_iteration_implementation_section` appends Screen, Confirm runs, Minimum improvement (`min_delta`), and Budget lines only when configured or non-default. See `docs/tasks/iteration-implementation-prompt.md`.

### Task 8 — Display screen, confirm_runs, min_delta, and cost in iterate status
- `format_iterate_status_plain` appends `Screen`, `Confirm runs`, `Min delta`, `Total cost`, and `Max cost` lines only when configured or non-default; JSON status still emits `objective.to_dict()`. See `docs/tasks/iteration-cli.md`.

### Task 7 — Include samples and cost in iteration experiment ledger
- `format_experiment_ledger` adds `samples` and `cost` to planner ledger rows when present on a `Measurement`, omitting those keys when unset. See `docs/tasks/iteration-experiment-ledger.md`.

### Task 6 — Support screen, confirmRuns, minDelta, and maxCost in PRD parsing
- `parse_prd` accepts optional `screen`, `confirmRuns`, `minDelta`, and `maxCost` on an iteration objective, rejects null or invalid values with one repair retry, and copies omitted numeric fields from `[iteration]` onto the stored objective. See `docs/tasks/parse-prd-objective-validation.md` and `docs/tasks/parse-prd-objective-persist.md`.

### Task 5 — Wire confirmation, min_delta, and budget stop into iteration loop
- Guarded winning-tree commits in `iteration.py` (`_measure_and_maybe_plan`) with `is_strict_improvement(..., min_delta=objective.min_delta)` after confirmation completes, and added loop tests for confirmed median promotion/rejection, confirmation failure/interrupt handling, and `budget` stop when cumulative `cost >= max_cost`. See `docs/tasks/iteration-advance.md`.

### Task 4 — Implement confirm-on-win runner and median aggregation in iteration_measure
- When `confirm_runs` is greater than 1 and the first score is a strict improvement, `run_iteration_measure` runs extra measure executions, stores the median score and summed cost, and reports `confirm failed:` with accumulated cost on a confirmation failure. See `docs/tasks/iteration-measure-confirm.md`.

### Task 3 — Add screen stage and optional cost parsing to iteration_measure
- `run_iteration_measure` runs optional `screen` between `check` and `measure` (timeout `screen timed out`, non-zero exit `screen failed`, either skips measure). `parse_measure_payload` attaches a finite non-negative `cost` from the winning scored JSON and ignores invalid cost. See `docs/tasks/iteration-measure.md`.

### Task 2 — Extend objectives.json schema, improvement check, and budget stop rule
- Added optional v1-compatible fields (`screen`, `confirmRuns`, `minDelta`, `maxCost`, `samples`, `cost`) and `"budget"` reason to `iteration_objectives.py`, updated `is_strict_improvement` with `min_delta`, added `total_cost`, and inserted `budget` into `matching_stop_reason` precedence (`attempts` > `failures` > `target` > `budget` > `plateau` > `deadline`). See `docs/tasks/iteration-objectives.md` and `docs/tasks/iteration-stop-rules.md`.

### Task 1 — Add confirm_runs, min_delta, and max_cost to IterationConfig and example TOML
- Extended `[iteration]` parsing with `confirm_runs` (default `1`), `min_delta` (default `0.0`), and optional `max_cost` on `IterationConfig`, documented in `cyclopsctl.toml.example`, with validation in `iteration_config.py` and tests in `tests/test_config.py` / `tests/test_cyclopsctl_toml_example.py`. See `docs/setup/iteration-config.md`.

### Bug fixes — Model-tier display/safeguards, handover verification detection, and commit path-breach handling
- **`tasks list` & `doctor` tier support:** Replaced the `Complexity` column in `cyclopsctl tasks list` (table and plain) with a `Tier` column showing `modelTier` (and `(oversized)`) with legacy `complexity` fallback (`src/cyclopsctl/tasks/cli.py`); updated `check_complexity_report_readable()` in `src/cyclopsctl/doctor.py` to count `modelTier` entries via `parse_complexity_report_data()`; updated unavailable-model fallback warnings in `src/cyclopsctl/routing.py` to trigger on `modelTier` as well as legacy scores.
- **Automatic complexity analysis & startup validation:** `maybe_ensure_complexity_analysis_at_launch` (`src/cyclopsctl/launcher.py`) now runs `analyze-complexity` automatically without prompting when pending tasks lack scores (ignoring `deferred` tasks) and blocks launch if tasks remain unscored; `_validate_complexity_at_startup` (`src/cyclopsctl/cli.py`) hydrates a missing tag report from task `modelTier` fields and refuses live runs (exit 2) when pending tasks are unscored or report JSON is corrupt.
- **Stack-aware handover verification command:** `bootstrap.py` (`_detect_verification_command`) now resolves the project's test command via `workflow_gen.resolve_workflow_inputs()` when creating a fresh handover instead of defaulting to `python -m pytest`.
- **Pre-existing dirty files & build artifacts in `plan_task_commit`:** Threaded `run_start_porcelain` into `plan_task_commit`, `_plan_local_task_commit`, and `_commit_verified_local_task` (`src/cyclopsctl/task_commit.py`, `src/cyclopsctl/cycle_commit.py`, `src/cyclopsctl/loop.py`) so pre-existing out-of-`paths` edits present before a resumed run start are ignored instead of halting on a stale baseline; added `_is_build_artifact_path` to `_is_denied` so standard toolchain build/cache outputs (root `target/`, `node_modules/`, `__pycache__/`, `.pytest_cache/`, `.venv/`, `*.pyc`, etc.) are neither staged nor flagged as path breaches.

### Hardening & bug fixes — Desk/CLI integration, upgrade resilience, memory scoping, routing, parser, and iteration
- **Desk ↔ CLI outcome propagation, routing preservation, and dirty-file protection:** Added stdlib-only `RunOutcomeReport` in `desk_run.py` wired from `cli._dispatch_loaded_run` / `_execute_loaded_run` so returned exit codes propagate `exception`, `reason`, `task_id`, `cycles_finished`, and deduplicated `existing_bundle` into `run_with_result`; added `update_desk_run_result_context` / `get_desk_run_result_context` (`interrupt.py`, `loop.py`) for accurate cycle counts on interrupt; classified `SdkBridgeError` as `INFRA_TRANSIENT` and `EnvLoadError` / `TaskSelectionError` as `OPERATOR_REQUIRED` (`errors.py`); shared `build_row_run_argv` (`desk.py`, `desk_session.py`) so restarts preserve `--composer-tier`, `--grok-tier`, and `--no-fable`; recorded `run_start_porcelain` in `desk_dir/runs/<run-id>.json` and read it in `failure_recovery.recover_failed_run` so Desk path-breach restores never revert pre-existing operator edits.
- **Upgrade resilience, init reference sync, and ad-hoc memory templates:** Guarded `_advisory_gitignore` against `OSError` and recorded completed migration IDs on mid-upgrade failure without bumping `layoutVersion` to `2` (`upgrade.py`); caught `(ProjectMetadataError, OSError)` cleanly in `launcher.maybe_offer_upgrade_at_launch`; called `sync_installed_reference_files` before `stamp_project_metadata` in `project_setup.py`; added ad-hoc chat memory-system guidance under `## Start here` in `templates/ai-context.md`, `templates/workflow-ai-context.md`, and `memory_migrate._FALLBACK_START_HERE` plus `## Memory & topics` in `SKILL.md`.
- **Memory tag-scoping & context review crash fix:** Fixed `_send_review_prompt` in `context_review.py` to import `send_and_wait` (instead of nonexistent `send_prompt`); added `source_tag` on `ProjectFact` and `tag` on `FactQuery` (`memory.py`) to eliminate cross-tag `source_task` collisions; narrowed `_is_auto_or_runtime` to `"auto" in tags` so agent-written `--tag runtime` facts remain eligible for topic/token-overlap selection.
- **Per-tag complexity report resolution & Gemini Neon billing fallback:** Added `_resolve_complexity_report_setting` (`config.py`) so `cyclopsctl.toml` files with the default global `complexity_report` resolve `.cyclopsctl/reports/<tag>/complexity-report.json` when present; included `used_neon` in `RoutingDecision.used_premium`, added `neon_enabled` / `ModelRouter.neon_runtime_enabled` (`routing.py`), and logged `"Neon"` plus the actual resolved fallback model in `loop.py`.
- **Windows git-add chunking, post-update reopen, and UTF-8 subprocess safety:** Chunked `git add --` under the 32,767-char Windows command-line limit in `task_commit.py` and `cloud_executor.publish_repo_for_cloud` (`OSError` / WinError 206 mapped to `TaskCommitError` or cloud `PreconditionFailure`); ended cycles cleanly without exit 1 when post-update path-breach repair reopens a done dependency (`loop.py`); read git diffs as UTF-8/raw bytes in `git_summary.py` to eliminate Windows cp1252 `stdout=None` crashes.
- **Desk setup, batch model prompt, PRD parser JSON extraction, and iteration fixes:** Entered `managed_sdk_bridge` in `desk_setup.main`, rolled back newly inserted tags on any parse failure in `run_new_tag_pipeline`, and added the batch high-tier model prompt on Desk `s`/`g` (`desk_tui.py`); read live `joined_assistant_text` before `agent.close()` with boundary-token overlap deduplication and strict root-document JSON error reporting (`agent_reply.py`, `tasks/parse_prd.py`, `tasks/analyze.py`, replan/iteration planners); fixed scored-loop scaffold-to-attempt handoff, Task ID 0 idle-queue handling (`history.handover_is_idle_queue`), open-objective Desk completion guard (`desk._objective_open_for_tag`), and automatic `git init` for winning refs in non-git directories (`iteration_tree.py`).

### Task 14 — Create docs/cli/upgrade-cli.md and update doctor-cli.md, launch-cli.md, pipeline-desk.md, README.md, docs/index.md, and skill files
- Expanded `docs/cli/upgrade-cli.md` with `.cyclopsctl/project.json` schema, layout vs package version, the four migrations, exit-code table, and doctor/launch/init/desk integration; cross-linked doctor, launch, pipeline desk, and both operator skills for `cyclopsctl upgrade [--check]`.

### Task 13 — Add _project_upgrade_notice to desk_tui.py with lazy import and import boundary preservation
- The pipeline desk shows a yellow upgrade line under the header when an initialized project has a pending layout upgrade. `assess_project_upgrade` is imported only inside that helper, so an uninitialized desk does not load `cyclopsctl.upgrade`. See `docs/tasks/desk-upgrade-notice.md`.

### Task 12 — Stamp .cyclopsctl/project.json at the end of run_project_setup
- Non-dry-run `run_project_setup` now calls `stamp_project_metadata` so init and repair flows record `layoutVersion` at `CURRENT_LAYOUT_VERSION`; dry-run leaves `project.json` untouched. See `docs/tasks/project-setup-layout-stamp.md`.

### Task 11 — Add maybe_offer_upgrade_at_launch to launcher.py and --no-upgrade-prompt flag
- Interactive `cyclopsctl launch` run actions ask once before applying a pending project upgrade and refresh launch status after a yes. `--yes` and non-interactive launches print a hint; `--no-upgrade-prompt` skips the check. See `docs/cli/launch-upgrade-prompt.md`.

### Task 10 — Add check_project_version diagnostic to doctor.py
- `cyclopsctl doctor` reports **Project version** from `assess_project_upgrade` before reference-file sync: PASS when current, NOTE for a newer layout, legacy v1, pending upgrades, or a package stamp mismatch, and FAIL for corrupt `project.json`. See `docs/cli/doctor-project-version.md`.

### Task 9 — Create upgrade_cli.py and register cyclopsctl upgrade subcommand in cli.py
- Added `cyclopsctl upgrade` (`--check`, `--yes`, `--project-root`, `--plain`) in `upgrade_cli.py`, registered it in `_KNOWN_COMMANDS`, and wired dispatch in `cli.py`. `--check` exits 0 or 2 without writing; a non-TTY apply without `--yes` exits 1. See `docs/cli/upgrade-cli.md`.

### Task 8 — Implement apply_project_upgrade and complete the MIGRATIONS registry
- Added `apply_project_upgrade` in `src/cyclopsctl/upgrade.py` to enforce `refuse_operator_cli`, re-detect and apply all four `MIGRATIONS` in order, deduplicate `applied_migrations`, and atomically stamp `.cyclopsctl/project.json`, while lazy-importing `status` and `memory_cli` to keep `cyclopsctl.upgrade` free of `cursor_sdk` imports. See `docs/tasks/upgrade-apply.md`.

### Task 7 — Implement topic-index-sync migration in upgrade.py
- `MIGRATIONS` registers `topic-index-sync`: detect reports a missing or stale topic-index block in policy-form `ai-context.md` when topic files exist, and apply calls `rewrite_topic_index_file`. See `docs/tasks/upgrade-topic-index-sync.md`.

### Task 6 — Implement ai-context-policy-migrate migration in upgrade.py
- `MIGRATIONS` registers `ai-context-policy-migrate`: detect lists an old-form `ai-context.md`, and apply imports `## Project Memory` into `facts.jsonl` before `migrate_ai_context_file` with a `.bak` backup. See `docs/tasks/upgrade-ai-context-policy.md`.

### Task 5 — Extract plan_ai_context_migration and migrate_ai_context_file helpers from memory_cli.py
- Shared ai-context policy conversion now lives in `memory_migrate.py` (`plan_ai_context_migration`, `migrate_ai_context_file` with optional `.bak`). `memory migrate` calls those helpers and still imports project memory itself, with the same flags and output. See `docs/workflow/memory-migrate.md`.

### Task 4 — Implement workflow-refresh migration in upgrade.py
- `MIGRATIONS` registers `workflow-refresh`: detect keeps only files `refresh_stale_workflow_files` would rewrite, and apply delegates to that refresh (`.bak` backups and foreign-file notes). See `docs/tasks/upgrade-workflow-refresh.md`.

### Task 3 — Add detect_outdated_reference_files to workflow_gen.py and implement reference-files-sync migration
- `detect_outdated_reference_files` reports missing or stale installed reference copies without writing, and `MIGRATIONS` registers `reference-files-sync` so detect calls that helper and apply calls `sync_installed_reference_files`. See `docs/tasks/upgrade-reference-files.md`.

### Task 2 — Implement assess_project_upgrade with layout detection rules and advisory checks
- `assess_project_upgrade` classifies greenfield, legacy `tasks.json` (layout 1), and stamped projects, and emits dead-topic and gitignore advisories without treating advisories as upgrades. `MIGRATIONS` stays empty. See `docs/tasks/upgrade-assess.md`.

### Task 1 — Create upgrade.py with project metadata schema, I/O helpers, and all upgrade data-model types
- Added `src/cyclopsctl/upgrade.py` with `.cyclopsctl/project.json` load/save/stamp, `CURRENT_LAYOUT_VERSION = 2`, frozen upgrade pipeline datatypes, and tests in `tests/test_upgrade.py`. See `docs/tasks/upgrade-metadata.md`.

### Task 20 — Update runtime, setup, index, and README documentation for reliability phase
- Documented two-tier `[verification]`, strict desk `start-all` / `k` skip / `R` reload, unified `FailureClass` diagnostics and path-breach loop breaking, and config keys in `docs/runtime/orchestrator-verification.md`, `pipeline-desk.md`, `failure-diagnostics.md`, `docs/setup/cli-configuration.md`, `docs/index.md`, and `README.md`.

### Task 19 — Add k skip key, strict start-all refusal notice, and R idle reload UI in desk_tui.py
- The desk TUI binds `k` to skip, shows the start-all hold message inline, renders a yellow stale-code notice, and reloads with `R` only when the checkout is idle. See `docs/tasks/desk-tui.md`.

### Task 18 — Implement strict sequential start-all gating, k skip toggle, and stale-code detector in desk_session.py
- `start-all` now runs from the first unfinished orchestrator row and refuses to jump a `stopped` or `needs_operator` row; `enqueue_toggle_skip` skips or restores rows, and the session detects on-disk desk module changes and reloads only when idle. See `docs/tasks/desk-start-all.md`.

### Task 17 — Implement unified desk auto-restart policy, circuit breakers, native-crash --plain, and restart context in desk.py
- Replaced dynamic attributes in `desk.py` with persisted `Row`/`ManualRun` fields and `SetupOutcome`, implemented the unified restart decision table (`infra_transient` backoff, `orchestrator_internal` bundle surfacing, `operator_required` stop), persisted immediate-death/fingerprint/max-restart circuit breakers, native-crash `--plain` detection, and pre-spawn `.cyclopsctl/desk/restart-context/<new-run-id>.json` creation. See `docs/tasks/desk-restart.md`.

### Task 16 — Emit failure_class, failure_fingerprint, and internal error bundle hook in desk_run.py
- Desk child results now include `failure_class` and a stable `failure_fingerprint`, and an `orchestrator_internal` exception writes an internal-error bundle whose filename is stored on the result. Sharing-lock and interrupt outcomes stay unclassified. See `docs/tasks/desk-result-failure.md`.

### Task 15 — Add skipped status and persisted restart fields to Row and ManualRun in desk_queue.py
- Added `"skipped"` to desk row status and serialized restart supervision on `Row` and `ManualRun` (`restart_done_seen`, `last_spawn_at`, `immediate_deaths`, `last_error_type`, `last_exit_code`, `last_failure_fingerprint`) with v1 `queue.json` load defaults. See `docs/tasks/desk-queue.md`.

### Task 14 — Wire pre-run dirty-tree check, restart-context banner, and internal-error bundle in cli.py
- `cyclopsctl run` refuses a dirty tracked source tree when `[git] require_clean_start` is true (otherwise it logs the count), prints the desk resume banner and deletes the restart-context file, and writes an internal-error bundle when an unhandled orchestrator exception escapes the run. See `docs/runtime/run-startup-guards.md`.

### Task 13 — Extract cycle_recovery.py with repeated-path-breach escalation and restart-context loader
- Moved exception recovery helpers from `loop.py` into `src/cyclopsctl/cycle_recovery.py` (re-exported), escalates a second consecutive out-of-paths restore once via `run_recovery` kind `repeated_path_breach_loop` (or raises `PathBreachError` naming the file), and loads then deletes the desk restart-context file while promoting that task's capability tier by one rung. See `docs/runtime/cycle-recovery.md`.

### Task 12 — Extract cycle_commit.py with consecutive-restore loop breaker and run-start dirty guard
- Extracted commit-baseline, path-breach repair, reopen, and local task commit helpers from `loop.py` into `src/cyclopsctl/cycle_commit.py` (re-exported in `loop.py`), added a 2-cycle `consecutive_restored_paths` loop breaker that raises `PathBreachError` instead of silently reverting repeatedly, and captured `run_start_porcelain` at `run_cycles` startup so `cycle_commit.py` and `failure_recovery.py` never overwrite pre-existing uncommitted files. See `docs/runtime/cycle-commit.md`.

### Task 11 — Extract cycle_verification.py with two-tier runner and tag-final full verification gate
- Extracted `_run_orchestrator_verification`, flake retry, `verify-fix` follow-ups, and baseline failure handling into `src/cyclopsctl/cycle_verification.py` (re-exported from `loop.py`), wired two-tier targeted/full verification with `completed_since_full` tracking and tier logging, and added the end-of-tag full verification gate (`verify-tag-final-<tag>.log`). See `docs/runtime/cycle-verification.md`.

### Task 10 — Add thread-safe RLock and immutable DashboardSnapshot rendering in tui.py
- Guarded `RunDashboardState` with an `RLock`, added frozen `PlanItemSnapshot`/`PaneSnapshot`/`DashboardSnapshot` rendering, distinguished targeted/full/tag-final verification labels in `format_suite_step_label`, and wrapped `DashboardDisplay._repaint()` in an error boundary that degrades to plain stderr. See `docs/runtime/tui-snapshot-rendering.md`.

### Task 9 — Add verification tier metadata to logging.py
- `log_suite_start` and `log_suite_result` emit optional `tier` (`targeted` / `full` / `tag_full`, default `full`) and `target_count` on JSONL and text lines; see `docs/runtime/structured-logging.md`.

### Task 8 — Implement resolve_verification_plan for targeted and full test resolution
- Added `resolve_verification_plan` to map task and changed paths to a targeted pytest, cargo, go, or jest/vitest command, or to a docs-only skip, a forced full suite, or a full-suite fallback when no tests match. See `docs/runtime/verification-plan.md`.

### Task 7 — Add two-tier VerificationConfig keys and validation in verification.py
- Extended `[verification]` with `mode`, `targeted_command`, `full_every_n_cycles`, and `full_on_tag_complete` (backward-compatible defaults and strict validation in `parse_verification_config`). Documented in `cyclopsctl.toml.example` and `docs/runtime/verification-tiers.md`; tests in `tests/test_verification_tiers.py`.

### Task 6 — Extend DeskConfig and GitConfig with restart tuning and require_clean_start
- Added optional `[desk]` restart-policy fields and `[git] require_clean_start` with strict validation and backward-compatible defaults in `config.py` and `cyclopsctl.toml.example`. Runtime wiring is deferred; see `docs/setup/desk-config.md` and `docs/setup/git-parallel-config.md`.

### Task 5 — Add internal error crash bundle writer in failure_report.py
- Added `write_internal_error_bundle` to atomically write `.cyclopsctl/logs/internal-error-*.txt` (traceback, version, run context, capped git status) and persist `failed` state with `error_type` and `internal_error_bundle`. See `docs/runtime/internal-error-bundle.md`.

### Task 4 — Add FailureClass enum and classify_exception in errors.py
- Added `FailureClass` and pure `classify_exception()` so config, agent, task, stdlib, and internal exceptions share one class plus a non-empty reason. `RunInterruptedError` stays a separate `"stopped"` path. See `docs/runtime/failure-taxonomy.md`.

### Task 3 — Migrate remaining subprocess calls and add static UTF-8 AST guard test
- Doctor, bootstrap, iteration, context review, audit scanners, factory git/`gh`, and init/iterate CLI git capture now use `run_text` / `run_bytes`; `tests/test_subprocess_utf8.py` adds an AST guard over `src/cyclopsctl/`. See `docs/runtime/subprocess-util.md`.

### Task 2 — Migrate core runtime subprocess calls to subprocess_util
- Git, loop, parallel schedule, task commit, verification, and process-tree capture now go through `run_text` / `run_bytes`; the bridge discovery pipe sets explicit UTF-8. See `docs/runtime/subprocess-util.md`.

### Task 1 — Create subprocess_util.py with UTF-8 run_text and run_bytes helpers
- Added `subprocess_util.run_text` and `run_bytes` for UTF-8-safe captured subprocess output on Windows; unit tests in `tests/test_subprocess_utf8.py`. See `docs/runtime/subprocess-util.md`.

### Task 22 — Wire format_model_display_name into loop.py logs and tui.py dashboard display
- Cycle logs, `CycleOutcome.model_id`, and parallel batch panes show `format_model_display_name` labels; SDK agent creation and fallback exclusion lists keep raw `ModelSelection.id`. See `docs/runtime/model-display-names.md`.

### Task 21 — Add format_model_display_name and tier mappings in models diagnostics
- `format_model_display_name` renders `-fast` and param qualifiers on `ModelSelection` ids; `format_models_diagnostic` lists Grok advanced, plus low/medium/high tier mappings for `cyclopsctl models`. See `docs/runtime/model-display-names.md`.

### Task 20 — Route high-tier Grok tasks to grok_advanced in routing.py and add grok-advanced alias
- High-tier Grok resolution uses `capabilities.grok_advanced` (fallback to standard Grok); medium stays on `capabilities.grok`. Added `grok-advanced` routing alias and `_grok_for_tier`. See `docs/runtime/model-routing.md`.

### Task 19 — Add detect_grok_advanced and ModelCapabilities.grok_advanced with 500k context detection
- Extended-context params recognize `500k`+ and `1m`+ windows; `detect_grok_advanced` scores 500k + highest-effort non-fast Grok while standard/fast Grok skip extended variants. See `docs/runtime/model-discovery.md`.

### Task 18 — Update _maybe_nudge_for_facts in loop.py to use tier-aware nudge logic
- Fact nudges after update use `_memory_nudge_threshold_met` with `routing.model_tier` and `memory.nudge_min_tier`; customized `nudge_min_complexity` applies only when no `model_tier` is passed. See `docs/workflow/memory-automation.md`.

### Task 17 — Hydrate model_tier from complexity report in bootstrap.py and parallel_schedule.py
- `_hydrate_model_tier_from_report` fills handover `TaskShowDetail` tier and oversized flags from the tag complexity report when `tasks.json` has no `modelTier`; task dict values take precedence. Used in `write_next_handover` and `render_parallel_worktree_handover`. See `docs/tasks/handover-tier-hydration.md`.

### Task 16 — Update prompt.py with tier-aware format_model_selection and render_handover Model Tier display
- `format_model_selection` accepts `model_tier` for high/medium/low copy; `render_synced_handover` shows `| Model Tier |` (with `(oversized)` when set) or legacy `| Complexity |` for score-only tasks. See `docs/tasks/handover-model-tier-display.md`.

### Task 15 — Implement runtime tier escalation in loop.py with _escalate_task_tier helper and trigger points
- The run loop keeps in-process `escalated_tier_by_task`, promotes tasks one tier on path-breach reopen, recovery resume, or verification failure, passes `min_tier` into every `ModelRouter.route` call, and clears escalation when a task finishes. Disable with `[routing] escalate_on_failure = false`. See `docs/runtime/runtime-tier-escalation.md`.

### Task 14 — Update replan-gate, replan-stuck, and iterate prompt templates to use modelTier; sync baseline fixtures
- Updated `replan-gate-prompt.md`, `replan-stuck-prompt.md`, and `iterate-prompt.md` to use `modelTier` / `tierReason` examples with the 3-tier rubric (noting the stuck-replan `"medium"` default while keeping legacy `complexity` documented) and synced `tests/fixtures/replan_gate_prompt_baseline.txt` and `tests/fixtures/replan_stuck_prompt_baseline.txt`. See `docs/tasks/replan-context.md`.

### Task 13 — Accept modelTier alongside legacy complexity in iteration_plan.py
- Iteration planner `add` ops validate `modelTier`, derive tier from legacy `complexity` when needed, and merge tier into complexity-report rows without a stuck-style default when both are omitted. Verify-fix serialized `restart_done_seen` on desk `Row` / `ManualRun` in `desk_queue.py`. See `docs/tasks/iteration-plan-patch.md`.

### Task 12 — Accept modelTier alongside legacy complexity in replan_patch.py with stuck-replan medium default
- Replan `add` ops validate `modelTier`, derive tier from legacy `complexity` when needed, and merge tier into complexity-report rows; stuck replan calls `apply_replan_patch` with `default_tier="medium"`. Verify-fix added serialized `restart_done_seen` on desk `Row` / `ManualRun`. See `docs/tasks/replan-patch.md`.

### Task 11 — Enrich analyze.py task metadata, normalize modelTier/oversized, backfill tasks, and warn on oversized
- The complexity analyzer now sends paths, truncated test strategy, dependencies, and downstream counts, stores `modelTier` (deriving it from a legacy score when needed) and `oversized`, backfills those onto tasks, and warns on stderr when tasks are oversized. Verify-fix serialized `restart_done_seen` on desk `Row` / `ManualRun`. See `docs/tasks/analyze-complexity-enrichment.md`.

### Task 10 — Update analyze-complexity-prompt.md with 3-tier capability rubric and oversized output shape
- Replaced the 1–10 rubric in `analyze-complexity-prompt.md` with the same low/medium/high capability tiers as parse-prd, added independent `oversized`, updated the `complexityAnalysis` example to `modelTier` + `oversized` + `reasoning`, and documented enriched task context fields for future `{{TASKS_JSON}}` injection. Verify-fix added serialized `restart_done_seen` on desk `Row` / `ManualRun` in `desk_queue.py`. See `docs/tasks/analyze-complexity-tier-prompt.md`.

### Task 9 — Validate modelTier/tierReason in parse_prd.py and auto-persist complexity report when all tasks carry tiers
- `parse_prd.py` validates and normalizes `modelTier` / `tierReason`, builds a parse-sourced complexity report via `build_report_from_parsed_tasks`, and saves it after a successful parse when every non-done task has a tier. Verify-fix added serialized `restart_done_seen` on desk `Row` / `ManualRun` in `desk_queue.py`. See `docs/tasks/parse-prd-model-tier-validation.md`.

### Task 8 — Update parse-prd-prompt.md to emit modelTier and tierReason per task and sync baseline fixture
- Replaced 1–10 complexity sizing in `parse-prd-prompt.md` with required `modelTier` and `tierReason` (3-tier rubric), updated the JSON example and self-check, and synced `tests/fixtures/parse_prd_prompt_baseline.txt` with prompt snapshot tests. Verify-fix persisted `restart_done_seen` on desk `Row` / `ManualRun` and isolated desk CLI integration tests from `CYCLOPSCTL_DESK_RUN_ID`. See `docs/tasks/parse-prd-model-tier-prompt.md`.

### Task 7 — Display model_tier and oversized in tasks show and tasks next CLI output
- `tasks/cli.py` populates and renders `model_tier` / `oversized` in plain `show`, JSON `next`, and list summaries; verify-fix added serialized `restart_done_seen` on desk `Row` / `ManualRun` so restart supervision matches `desk.py`. See `docs/tasks/task-tier-cli-display.md`.

### Task 6 — Add modelTier, tierReason, and oversized to task store types, models, and store helpers
- Registered tier fields in `KNOWN_OPTIONAL_FIELDS`, added `model_tier` / `oversized` on `NextTaskResult` and `TaskShowDetail`, classified tasks via `modelTier` or legacy `complexity` in `tag_has_unscored_tasks`, and extended `merge_complexity_rows` to backfill tasks or persist report rows. Verify-fix serialized `restart_done_seen` on desk `Row` / `ManualRun`. See `docs/tasks/task-tier-fields.md`.

### Task 5 — Implement resolve_model_for_tier and update ModelRouter.route to accept min_tier
- `resolve_model_for_tier` maps low/medium/high (and optional tier overrides) to a model, and `ModelRouter.route` accepts `min_tier` so the effective tier can only rise. Verify-fix added serialized `restart_done_seen` on desk `Row` and `ManualRun` so restart progress survives a queue reload. See `docs/runtime/tier-aware-routing.md`.

### Task 4 — Add TierRoutingOverrides and wire model_tier/escalated_from into routing types
- Added frozen `TierRoutingOverrides` and typed `RoutingConfig.tiers`, plus `RoutingDecision.model_tier` and `escalated_from`; verify-fix serialized `restart_done_seen` on desk `Row` / `ManualRun`. See `docs/runtime/tier-routing-overrides.md`.

### Task 3 — Add routing.tiers, escalate_on_failure, fallback.missing_tier, and memory.nudge_min_tier to config
- Parsed optional `escalate_on_failure`, `[routing.tiers]`, `missing_tier`, and `[memory] nudge_min_tier` with validation (tiers vs rules mutual exclusion; strict bool for escalation). Desk `restart_done_seen` is now a serialized queue field so restart progress survives `queue.json` reload. See `docs/setup/tier-routing-config.md`.

### Task 2 — Extend ComplexityReport with tiers/oversized dicts and add parse_complexity_report_data
- Extended `ComplexityReport` with optional `tiers` and `oversized`, accessors `tier_for` / `is_oversized` / `score_for`, and `parse_complexity_report_data`; `inspect_complexity_report` uses the richer parser while `parse_complexity_payload` stays unchanged. See `docs/runtime/complexity-report-data.md`.

### Task 1 — Add ModelTier canonical types and pure conversion helpers to routing.py
- Added `ModelTier`, tier rank table, and five pure helpers (`normalize_model_tier`, `legacy_score_to_tier`, `tier_to_legacy_score`, `next_higher_tier`, `max_model_tier`) in `routing.py` with tier tests in `tests/test_routing.py`. See `docs/runtime/model-tier.md`.

### Task 15 — Add --no-maintenance CLI flags and maintenance_runs banner output in cli.py
- `run` and `launch` accept `--no-maintenance` (forwarded from launch) to set `maintenance.enabled = false` without disabling verification waste cuts or in-cycle regression prevention; the post-run stderr banner appends non-zero `maintenance_runs` to the reopen/recovery parenthetical. See `docs/cli/run-task-budget-flags.md`.

### Task 14 — Wire between-cycles RunHealthMonitor and run_maintenance into loop.py
- `_run_cycle_loop` records orchestrator samples on `CycleOutcome.health_sample`, invokes `run_maintenance` when `RunHealthMonitor` fires (without consuming the task budget), tracks `RunLoopResult.maintenance_runs`, and refreshes verification baseline state on applied maintenance. See `docs/runtime/maintenance-loop-wiring.md`.

### Task 13 — Wire in-cycle regression prevention and recovery escalation into loop.py
- `_run_cycle_loop` tracks `known_baseline_failures`, skips flake retry and verify-fix when every failure is already known, keeps non-weakening verify-fix test edits on the task commit, and escalates remaining new regressions once via `run_recovery` (`new_verification_regression`). See `docs/runtime/in-cycle-regression.md`.

### Task 12 — Wire verification waste cuts and run_kind logging into loop.py
- `_run_orchestrator_verification` skips the post-fix suite when verify-fix made no content changes, skips flake retries when the failure signature matches `prior_red_signature` from the prior verified cycle (or when `flake_retry` is false), and passes `run_kind` / `expect_fix` through suite logging. See `docs/runtime/verification-waste-cuts.md`.

### Task 11 — Implement run_maintenance agent runner, commit handling, and audit logging
- Added `run_maintenance` and `MaintenanceOutcome` to run the bounded maintenance agent, restore `tasks.json` and phase files, apply or roll back through the gate, commit clean fixes, and append `.cyclopsctl/logs/maintenance.jsonl` plus a runtime fact. `RunInterruptedError` leaves the worktree unrestored. See `docs/runtime/maintenance-runner.md`.

### Task 10 — Add maintenance prompt template and mechanical test-integrity gate
- Added `templates/maintenance-prompt.md` plus `evaluate_maintenance_gate`, prompt rendering helpers, and `MaintenanceGateResult` so maintenance edits must pass forbidden-path, weakening-diff, and post-verify metric checks before optional commit. See `docs/runtime/maintenance-gate.md`.

### Task 9 — Add private-index maintenance snapshot, diff, and restore in maintenance.py
- Added `MaintenanceSnapshot`, `capture_maintenance_snapshot`, `diff_maintenance_changes`, and `restore_maintenance_snapshot` so maintenance can roll back its own edits without clobbering pre-existing dirty work, `HEAD`, the operator index, `.cyclopsctl/`, or secret paths. See `docs/runtime/maintenance-snapshot.md`.

### Task 8 — Add RunHealthMonitor and anomaly trigger logic in maintenance.py
- Added `RunHealthMonitor` with `CycleVerificationSample` / `HealthAnomaly` and priority-ordered `persistent_red_suite`, `verify_slowdown`, and `chronic_flake` triggers gated by `MaintenanceConfig`. Aligned `tests/test_flake_retry.py` dashboard label with `flake re-run`. See `docs/runtime/run-health-monitor.md`.

### Task 7 — Add VerificationMetrics parser and test-weakening diff detector in maintenance.py
- Added `maintenance.py` with `parse_verification_metrics` for pytest/cargo/go/jest output and `detect_test_weakening_in_diff` for skip/ignore and narrow discovery config in unified diffs; reuses `extract_failure_signature`. See `docs/runtime/maintenance-metrics.md`.

### Task 6 — Add run_kind and maintenance phase support to logging.py and tui.py
- Suite JSONL and the Rich dashboard distinguish initial, flake, and fix verification runs (`run_kind`); `expect_fix` keeps the phase on `verification` until a fix agent is due. Added a single-column `maintenance` dashboard view and wired `run_kind` / `expect_fix` from `_run_orchestrator_verification`. See `docs/runtime/verification-run-kind.md`.

### Task 5 — Add extra_allowed_paths and is_test_or_fixture_path to task_commit.py
- `plan_task_commit` accepts optional `extra_allowed_paths` unioned with `task.paths` for allow checks while the denylist still wins, and `is_test_or_fixture_path` classifies test/fixture paths for upcoming verify-fix commit widening. See `docs/tasks/verify-fix-extra-allowed-paths.md`.

### Task 4 — Extend build_verification_fix_prompt with new vs pre-existing failure sections
- `build_verification_fix_prompt` accepts optional `new_failures` and `preexisting_failures` lists, surfaces focused fix guidance before the log tail, and permits updating `tests/` fixtures during verify-fix when regressions are new. See `docs/runtime/verification-failure-signatures.md`.

### Task 3 — Add verification config flags and failure signature extraction to verification.py
- Added strict `[verification]` `flake_retry` and `escalate_new_regressions` on `VerificationConfig`, plus `extract_failure_signature` and `extract_failing_test_files` for pytest/cargo/go/jest output. See `docs/runtime/verification-failure-signatures.md`.

### Task 2 — Add MaintenanceConfig and parse_maintenance_config to config.py
- Added strict `[maintenance]` parsing on `CyclopsctlConfig.maintenance` and documented the table plus `[verification] flake_retry` / `escalate_new_regressions` in `cyclopsctl.toml.example`. See `docs/setup/maintenance-config.md`.

### Task 1 — Add content-aware worktree digest helpers to git_summary.py
- Added `capture_worktree_content_digest` and `worktree_contents_changed_since` so content edits on already-dirty files change the digest while `.cyclopsctl/` writes stay ignored. See `docs/runtime/worktree-content-digest.md`.

### Task 9 — Print recovery diagnosis after Rich Live teardown in CLI exit handlers
- `_log_and_exit` and `_log_and_exit_agent_run` call `_print_recovery_diagnosis_if_any` so halted or capped recovery prints `recovery diagnosis (<action>): …` on stderr after the error summary once Live has torn down. See `docs/tasks/recovery-lifecycle-logging.md`.

### Task 8 — Log recovery lifecycle via CycleLogger and attach diagnosis to halting exceptions
- `_invoke_run_recovery` logs recovery start/finish through `CycleLogger`, calls `run_recovery` with `print_on_halt=False` during Live runs, and sets `recovery_diagnosis` / `recovery_action` on the original exception when recovery returns `halt` or `capped`. See `docs/tasks/recovery-lifecycle-logging.md`.

### Task 7 — Wire retry_with_fallback_model recovery handling into cycle loop
- `_run_cycle_loop` tracks per-task excluded models and recovery resume notes, resumes when a cross-provider fallback remains, and passes them through to `_run_implementation_phase`; exclusions clear when the task completes. See `docs/tasks/recovery-loop-fallback-model.md`.

### Task 6 — Add retry_with_fallback_model action to recovery and prompt template
- Recovery accepts a fourth JSON action for model- or provider-specific incidents: optional `add_paths` via `widen_task_paths`, `target_task_id` defaulting when one task is affected, and prompt template documentation. Loop-side fallback resume remains separate. See `docs/tasks/recovery-agent.md`.

### Task 5 — Scope exception recovery packets to the active task and failed model
- `_offer_exception_recovery` fills `affected_task_ids` from the selected task when the exception has no task id, suffixes plain `incident_key` values per task, and passes `failed_model_id` and `bridge_error_code` through to `run_recovery`. See `docs/tasks/recovery-exception-scoping.md`.

### Task 4 — Include failed_model_id and bridge_error_code in recovery diagnostic packets
- `build_diagnostic_packet` and `run_recovery` accept optional `failed_model_id` and `bridge_error_code`; non-empty values appear as top-level keys in the diagnostic JSON for the recovery agent. See `docs/tasks/recovery-diagnostic-packet.md`.

### Task 3 — Add cross-provider fallback loop to _run_implementation_phase
- `_run_implementation_phase` retries implementation on `ModelRouter.next_fallback_model` when a provider refuses content (up to two model switches, partial-work resume note, optional `excluded_models` / `fallback_resume_note`) without disabling the primary provider for later tasks. See `docs/runtime/cross-provider-fallback.md`.

### Task 2 — Implement deterministic cross-provider fallback chain in routing
- Added `resolve_fallback_model` and `ModelRouter.next_fallback_model` for provider-family fallback chains (Grok/Composer) without changing `[routing]` bands; loop retry wiring remains a follow-up. See `docs/runtime/cross-provider-fallback.md`.

### Task 1 — Add provider content-refusal detection in bridge_store and runner
- Added `is_provider_content_refusal_code`, `should_retry_with_fallback_model`, and blocked same-agent continue on content-policy refusals; loop model fallback is a follow-up task. See `docs/runtime/provider-content-refusal.md`.

### Task 10 — Update operator language in launcher, desk TUI, and run summary styles
- Interactive launch and desk add-row flows ask for **tasks** (with scaffold/scored-loop variants) and confirm `Start N task(s)…`; desk manual-run lines show `{n} tasks` while `queue.json` still uses `cycles` / `cycles_requested`. The Rich run summary styles `reopened` and `recovered` verification outcomes. See `docs/cli/operator-task-language.md`.

### Task 9 — Add --tasks, --cycles alias, --no-recovery flags, and task-based banner to cli.py
- `run` and `launch` accept `--tasks N` with `--cycles N` as an alias (exit 2 when both differ); `--no-recovery` disables the recovery agent on `run` and forwards on `launch`; stderr completion lines report distinct tasks plus optional reopen and recovery counts. See `docs/cli/run-task-budget-flags.md`.

### Task 8 — Add pre-brake mechanical phase-gate recovery hook (exit 4)
- Failed mechanical gates can invoke `run_recovery` once before the failure brake; `resolved` or `widen_paths` re-runs the gate command, otherwise exit 4 applies as before. See `docs/tasks/phase-gate-recovery.md`.

### Task 7 — Wire LoopGuard and error-code triage (exits 1, 2, 5) into _run_cycle_loop
- `_run_cycle_loop` calls `run_recovery` for reopen loops and recoverable exits 1, 2, and 5, retries on `resolved`/`widen_paths`, and keeps the original exit on `halt`, `capped`, or a recovery agent that fails to start. See `docs/tasks/recovery-loop-wiring.md`.

### Task 6 — Switch _run_cycle_loop to distinct-task budget and max_total_attempts cap
- `_run_cycle_loop` decrements the run budget only on first distinct task completion (reopens, held cloud, and recovery turns do not count); enforces `max_total_attempts` with `phase_stop == "attempt_limit"` and exit 2. See `docs/runtime/distinct-task-budget.md`.

### Task 5 — Fix path-breach reopen baseline deletion, uncommitted-owner guard, and reopen-note injection
- On dependency reopen, delete the caller's commit baseline, write `.cyclopsctl/reopen-note/` sidecars with diffstat, inject `## Reopen context` into the owner's implementation prompt, and raise `ReopenUncommittedOwnerError` instead of reopening owners that skipped commit in this run. See `docs/tasks/path-breach-repair.md`.

### Task 4 — Add recovery prompt template and run_recovery agent runner
- Added `templates/recovery-prompt.md` and `run_recovery`: one capped local agent, phase and `tasks.json` restore, one JSON repair turn, path widening from the reply, and `recovery.jsonl` logging. Loop wiring is still later. See `docs/tasks/recovery-agent.md`.

### Task 3 — Add diagnostic packet builder and validated widen_task_paths in recovery.py
- Added `build_diagnostic_packet` and `widen_task_paths` in `recovery.py`: bounded failure context for the recovery agent and locked, validated widening of task `paths` with commit-baseline cleanup. See `docs/tasks/recovery-diagnostic-packet.md`.

### Task 2 — Implement LoopGuard, RecoveryResult, and recovery.jsonl logger
- Added `src/cyclopsctl/recovery.py` with `LoopGuard` (reopen-pair and non-advance loop detection), `RecoveryResult`, and `append_recovery_log` to `.cyclopsctl/logs/recovery.jsonl` plus runtime facts. See `docs/tasks/recovery-loop-guard.md`.

### Task 1 — Add [recovery] config model, TOML tasks alias, and example defaults
- Added `RecoveryConfig`, strict `[recovery]` parsing on `CyclopsctlConfig`, scalar top-level `tasks` as alias for `cycles`, and commented defaults in `cyclopsctl.toml.example`. See `docs/setup/recovery-config.md`.

### Task 11 — Write `docs/cli/factory-listen.md` and update README and operator skills
- Added user-facing `docs/cli/factory-listen.md` (baseline, self filter, registry/listener locks, exit codes), a CLI index line, README `cyclopsctl factory listen` entry, and factory-listener subsections in both operator SKILL files.

### Task 10 — Wire `factory listen` and `factory status` subcommands in `cli.py` and implement `status` output
- Completed factory CLI parsers and dispatch: `listen` with `--once` and `--interval` (≥ 60), listener lock around polls, and `status` with JSON or plain open-item summaries via `status_factory`. See `docs/cli/factory-cli.md`.

### Task 9 — Implement `listen_once`, `take_listener_lock`, and the listen loop in `src/cyclopsctl/factory/listen.py`
- Added `listen_once`, `take_listener_lock`, `listen_loop`, and `ListenerBusy`: GitHub fetch before the registry lock, repo mismatch before `gh`, and error-event recovery once `registry.json` exists. See `docs/tasks/factory-listen.md`.

### Task 8 — Implement `update_registry`, registry load/validate, and `events.jsonl` append in `src/cyclopsctl/factory/registry.py`
- Added `load_registry()`, `update_registry()`, `RegistryError`, and append-only `events.jsonl` writes under the factory registry lock, with repo/login checks and support for `mutate` returning either event lists or an `(document, events)` tuple. See `docs/tasks/factory-registry-io.md`.

### Task 7 — Implement `apply_snapshot` in `src/cyclopsctl/factory/registry.py`
- Added pure `apply_snapshot()` to merge a GitHub snapshot into the factory registry: baseline vs later dispositions, self-filter events, close/reopen, and preserved non-listen keys. See `docs/tasks/factory-registry-apply-snapshot.md`.

### Task 6 — Implement `try_lock`, `release_lock`, `lock_path_for`, and `RegistryBusy` locking utilities
- Added factory file locks in `cyclopsctl.state`: exclusive `.cyclopsctl/factory/<name>.lock` with per-thread re-entry, POSIX `flock` or Windows `msvcrt.locking`, and `RegistryBusy` for callers when the wait expires. See `docs/tasks/factory-file-lock.md`.

### Task 5 — Implement `self_ignore_reason` and `fingerprint` in `src/cyclopsctl/factory/registry.py`
- Added `self_ignore_reason()` (author, label, branch, body rules in PRD order) and `fingerprint()` over seven tracked snapshot fields for dict or dataclass items. See `docs/tasks/factory-registry-self-filter.md`.

### Task 4 — Implement GitHub snapshot fetch and login detection in `src/cyclopsctl/factory/github.py`
- Added `get_login()`, `fetch_snapshot()`, `Snapshot` / `SnapshotItem`, and `GhError` with injectable `GhRunner`, PRD field normalization, per-kind truncation flags, and stderr truncation lines. See `docs/tasks/factory-github-snapshot.md`.

### Task 3 — Implement `detect_repo` in `src/cyclopsctl/factory/git_repo.py`
- Added `detect_repo()` and `RepoError` to read `origin` via git, accept HTTPS and SSH GitHub URL shapes, and return `(owner, repo)`; non-GitHub or malformed remotes fail fast. See `docs/tasks/factory-git-repo.md`.

### Task 2 — Implement `load_listen_config` in `src/cyclopsctl/factory/config.py`
- Added `ListenConfig`, `FactoryConfigError`, and `load_listen_config()` for version-1 `.cyclopsctl/factory/config.json` with listen validation and defaults when the file is absent; the loader never writes the file. See `docs/setup/factory-config.md`.

### Task 1 — Create factory package scaffold and register `factory` in `_KNOWN_COMMANDS`
- Added `cyclopsctl.factory` package marker, `factory` CLI subcommand with stub `listen` / `status` help, and lazy import in `_factory_command` so incomplete factory code cannot break other commands. See `docs/cli/factory-cli.md`.

### Task 20 — Update documentation for cyclopsctl audit
- Operator docs for `cyclopsctl audit`: `docs/cli/audit-cli.md`, `[audit]` and audit exit codes in `docs/setup/cli-configuration.md`, README command list and minimum `cursor-sdk` version, both cyclopsctl skill copies, and `docs/index.md` CLI index entry. States that the report is input to later review, agent rows are hypotheses, and scanners are optional.

### Task 19 — Implement run_audit() orchestration, exit codes, Ctrl+C handling, and complete print_plan()
- `run_audit()` in `cyclopsctl.audit` runs the SDK check, scanners, workers, and merge, writes findings and the report, and returns 0, 1, 2, or 130. `print_plan()` shows slice and file counts, models, and which scanner binaries are on PATH. `--dry-run` prints that plan and writes nothing. See `docs/tasks/audit-run.md`.

### Task 18 — Implement audit log writer in audit.py
- Added `open_audit_log()` and `AuditLog` in `cyclopsctl.audit`: append-only `.cyclopsctl/logs/audit-YYYYMMDDTHHMMSSZ.log` with structured plan, scanner, agent, and discard lines (no scanner stdout/stderr or agent transcripts). See `docs/tasks/audit-write-log.md`.

### Task 17 — Implement report.md writer in audit.py
- Added `write_report()` in `cyclopsctl.audit`: human-readable six-section `report.md` from findings-shaped data (counts, coverage, scanners, grouped scanner rows, agent rows with merge-failed note, closing disclaimer), atomic `report.md.tmp` replace, and `[redacted]` quotes as stored. See `docs/tasks/audit-write-report.md`.

### Task 16 — Implement findings.json writer and previous-run backup in audit.py
- Added `write_findings()` in `cyclopsctl.audit`: v1 JSON with coverage and merge status, one-generation rotation of `findings.json` / `report.md` / `plan.json` into `previous/`, and atomic `findings.json.tmp` replace. See `docs/tasks/audit-write-findings.md`.

### Task 15 — Implement merge agent execution and result integration in audit.py
- Added `run_merge()` and `MergeResult` in `cyclopsctl.audit`: one tools-empty Grok 4.7 agent over kept worker findings, severity capped at the worker level, unknown keep ids ignored, and the original findings returned on failure. See `docs/tasks/audit-run-merge.md`.

### Task 14 — Write audit merge prompt template
- Added `src/cyclopsctl/templates/audit-merge-prompt.md` with `{{ findings_json }}`, keep/drop rules, severity-ceiling merge output (`keep` array only), and no scanner wording; content test `tests/test_audit.py -k merge_prompt`. See `docs/tasks/audit-merge-prompt.md`.

### Task 13 — Implement worker JSON validation, deduplication, ID assignment, and secret redaction in audit.py
- Added `validate_worker_findings()`, `AgentFinding`, and `DiscardedFinding` in `cyclopsctl.audit`: parse-prd JSON extract, schema/path/quote checks, low confidence and severity drops, `[redacted]` hardcoded-secret quotes, and `(file, original quote)` dedup with `w1` ids. See `docs/tasks/audit-worker-findings.md`.

### Task 12 — Implement worker agent creation loop in audit.py
- Added `run_workers()`, `WorkerResult`, and prompt rendering in `cyclopsctl.audit`: one sequential local agent per slice with read-only tools, `setting_sources=[]`, `worker_timeout_seconds`, and raw reply collection; blank `worker_model` uses `composer-2.5` without consulting target `[routing]`. See `docs/tasks/audit-run-workers.md`.

### Task 11 — Write audit worker prompt template
- Added `src/cyclopsctl/templates/audit-worker-prompt.md` with the PRD security checklist, `{{ files }}` placeholder, JSON-only worker output shape, and allowed severity/category/confidence values; content test in `tests/test_audit.py -k worker_prompt`. See `docs/tasks/audit-worker-prompt.md`.

### Task 10 — Implement Gitleaks JSON parser and invocation in audit.py
- Added `run_gitleaks()` (stdout JSON array or `findings` wrapper, `Secret`/`Match` dropped) and `_choose_scanners()` (Trivy-only when on PATH, else `osv-scanner`/`gitleaks` on PATH, or `[]` with `--no-scanners`). See `docs/tasks/audit-gitleaks.md`.

### Task 9 — Implement CVSS v3.1 base score calculator and OSV-scanner JSON parser in audit.py
- Added `compute_cvss31_base_score()` (stdlib CVSS v3.0/v3.1; `None` on bad or v2 vectors) and `run_osv()`, which keeps osv-scanner rows at high/critical by label, numeric score, or computed vector and treats exit 0 or 1 with a `results` array as success. See `docs/tasks/audit-osv.md`.

### Task 8 — Implement Trivy JSON parser and scanner invocation in audit.py
- Added `run_trivy()`, `_to_rel()`, and `_parse_trivy_json()` to map Trivy `fs` JSON into `ScannerFinding` rows with secret `Match`/`Code` dropped and out-of-root targets ignored; success status is `ran`. See `docs/tasks/audit-trivy.md`.

### Task 7 — Implement scanner subprocess runner with environment filtering in audit.py
- Added `ScannerFinding`, `ScannerResult`, `_build_scanner_env()`, `run_scanner()` with injectable `run_fn`, and `is_binary_on_path()` for external scanners; subprocess env is allowlist-only with non-interactive git credential defaults. See `docs/tasks/audit-scanner-runner.md`.

### Task 6 — Implement find_quote() in audit.py
- Added public `find_quote(text, quote, *, max_lines, reported_line=None)` for full-line consecutive quote validation with newline normalization, trailing-whitespace tolerance, and nearest-match selection. Tests in `tests/test_audit.py -k find_quote`. See `docs/tasks/audit-find-quote.md`.

### Task 5 — Implement file ranking, directory-based slicing, and plan.json write in audit.py
- `rank_and_slice` scores paths and content, packs parent directories into slices, and caps not-reviewed samples; `write_plan` writes `plan.json` atomically. `print_plan` prints `Plan ready.` and is not wired to the CLI yet. See `docs/tasks/audit-plan.md`.

### Task 4 — Implement walk_source_files() in audit.py
- Added `cyclopsctl.audit.walk_source_files` with PRD skip rules for dirs, lockfiles, secrets, symlinks, size, and UTF-8 text; tests in `tests/test_audit.py -k walk_source`. See `docs/tasks/audit-walk-source-files.md`.

### Task 3 — Add audit subcommand to CLI and register it in _KNOWN_COMMANDS
- `cyclopsctl audit` with `--project-root`, `--yes`, `--dry-run`, `--no-scanners`, and `--max-slices`; non-TTY and confirmation guards; plan/`run_audit` stubs in `cli.py` until `cyclopsctl.audit` lands. See `docs/cli/audit-cli.md`.

### Task 2 — Add [audit] config table to config.py and cyclopsctl.toml.example
- `AuditConfig` and `parse_audit_config()` in `config.py` with PRD defaults, `validate()` (`max_parallel` must be 1, other ints positive), and a commented `[audit]` block in `cyclopsctl.toml.example`. See `docs/setup/audit-config.md`.

### Task 1 — Add tools/disallowed_tools params to create_local_agent and sdk_supports_tools()
- `runner.sdk_supports_tools()` probes `AgentOptions.tools`; `apply_agent_tool_create_kwargs` forwards optional allowlists from both `runner.create_local_agent` and `sdk_bridge.create_local_agent` without changing callers that omit them. `cursor-sdk` lower bound raised to 1.5.5. See `docs/runtime/local-agent-tools.md`.

### Task 28 — Add `context` informational check to doctor
- `check_context` in `doctor.py` reports old-form `ai-context.md`, policy and topic size over `[memory]` limits, topic parse errors and duplicate ids, stale topic index, non-allowlisted headings (policy form only), and more than four `always` facts; a clean tree omits the check from doctor output. Documented in `docs/cli/doctor-context-check.md`.

### Task 27 — Wire end-of-run context review into the main run loop
- `run_cycles` calls `_run_end_context_review` after a successful loop: mechanical check, `context review:` stdout line, optional review agent when `[memory] review` is `auto`/`always`; skipped on `--dry-run` and when no task completed this run; review errors do not change exit code. See `docs/workflow/context-review.md` and `docs/runtime/cycle-orchestration.md`.

### Task 26 — Implement end-of-run review agent with file guard/restore and post-review commit
- `run_review_agent` starts one Composer review when findings exist and review is not `off`, restores non-topic edits, rewrites the topic index, and commits changed topic files as `Review project context` when `commit_per_task` and a git identity allow it. Not wired into the run loop. See `docs/workflow/context-review.md`.

### Task 25 — Implement the end-of-run mechanical context check
- `run_mechanical_check` in `context_review.py` returns over-budget, index, invalid, duplicate, and no-update findings and prints `context review: clean` when there is no `ai-context.md` and no topic files. Not wired into the run loop. See `docs/workflow/context-review.md`.

### Task 24 — Add staleness rule for update-handover in `workflow_gen.py`
- `update-handover-prompt.md` is stale when it still says to edit `ai-context.md` additively or omits `ai-context/topics/`; refresh keeps `.bak` and does not add new `ai-context.md` staleness rules. See `docs/workflow/workflow-refresh.md`.

### Task 23 — Update bundled cursor rule template and parse-prd prompt
- Bundled `agent-workflow.mdc` update phase now documents docs/topics/facts and forbids additive `ai-context` edits and update-phase `set-status`; parse-prd prompt skips background in `details` and `topics` on tasks. Golden `tests/fixtures/workflow_gen/expected/agent-workflow.mdc` and `tests/test_parse_prd_prompt.py` updated. See `docs/workflow/native-workflow-templates.md` and `docs/tasks/parse-prd-warnings-paths.md`.

### Task 22 — Update ai-context templates for new projects to include `## Start here` and topic-index markers
- `workflow-ai-context.md` and `ai-context.md` stubs ship policy form for new projects (Start here pointer, empty topic-index markers; Architecture and Where Things Live removed). Workflow-gen tests assert markers and compare generated output to rendered templates; migrate tests strip policy markers from the bundled stub when simulating brownfield files. See `docs/workflow/ai-context-templates.md`.

### Task 21 — Update the update-handover templates to include topic editing rules
- Step 1 of `update-handover-prompt.md` and `workflow-update-handover-prompt.md` now documents topic edit/create rules beside `memory add`, matching `loop.compose_update_phase_message`. Golden fixture `tests/fixtures/workflow_gen/expected/python-update-handover-prompt.md` updated. See `docs/workflow/update-phase-topics.md`.

### Task 20 — Update `memory list --task` to use the new topic-aware fact ranking
- `select_facts_for_task` loads persisted `topics` for step 4 when set, otherwise runs `resolve_topics` read-only (no `tasks.json` write) so `memory list --task` matches the implementation prompt. Documented in `docs/workflow/fact-selection.md`.

### Task 19 — Implement `memory migrate` command to convert old-form `ai-context.md` to policy form
- `cyclopsctl memory migrate [--yes]` atomically drops `## Architecture & Data Model`, `## Where Things Live`, and `## Project Memory`, inserts `## Start here` and the topic-index markers, and imports Project Memory bullets when `facts.jsonl` is missing. Documented in `docs/workflow/memory-migrate.md`.

### Task 18 — Implement `memory topics` CLI command with `--task` flag
- `cyclopsctl memory topics` lists valid topic frontmatter on stdout and invalid filenames on stderr; `memory topics --task N` runs `resolve_topics` with `[memory]` caps without writing `tasks.json`. Documented in `docs/workflow/memory-topics-cli.md`. Verification fix: `test_run_command_desk_integration_call_order` clears `CYCLOPSCTL_DESK_RUN_ID` when set on the pytest process.

### Task 17 — Allow `ai-context/topics/<id>.md` paths in `task_commit.py` bookkeeping
- `_is_bookkeeping` and `plan_task_commit` now stage valid `ai-context/topics/<id>.md` files with the update step (id pattern from `topics.TOPIC_ID_PATTERN`); other paths under `ai-context/` remain breaches when not listed on the task. Documented in `docs/tasks/local-task-stage-plan.md`.

### Task 16 — Update `verify_ai_context_after_update` for policy-form files
- Post-update shrink checks in `verify.py` use `extract_policy` line counts when the before snapshot is policy form, so dropping excluded sections (`Architecture`, `Where Things Live`, `Project Memory`) does not fail the cycle; legacy files keep whole-file shrink. Documented in `docs/workflow/ai-context-post-update-verify.md`. Verification fix: `test_run_command_desk_integration_call_order` clears `CYCLOPSCTL_DESK_RUN_ID` when set on the pytest process.

### Task 15 — Skip facts that duplicate attached topic body content
- After ranking and caps, `select_facts` omits facts whose normalized text is already contained in an attached topic body loaded from `ai-context/topics/<id>.md`. `select_facts_for_task` and `facts_section_for_task` pass `project_root` for the check. Documented in `docs/workflow/fact-selection.md`.

### Task 14 — Add `--supersedes` flag to `memory add` and exclude superseded facts from selection
- `cyclopsctl memory add --supersedes <id>` (repeatable) validates existing ids, stores a `supersedes` array on the new fact line, and `select_facts` never injects any id listed there. Documented in `docs/workflow/memory-supersedes.md`.

### Task 13 — Overhaul fact selection ranking with five-step order, stopwords, and always-cap
- `select_facts` ranks `always` (newest id, at most 4), current task, dependencies, attached topic tags, then stopword-filtered token overlap. Facts tagged `auto` or `runtime` compete only in the source-task steps. The local implementation prompt passes stored topic ids. Documented in `docs/workflow/fact-selection.md`.

### Task 12 — Inject policy, topic bodies, and facts into the cloud task brief
- Cloud cycles prepend the same policy, attached topic bodies, and facts as local implementation via `prepend_cloud_brief_context` and optional `brief_injection` on `build_brief`; topic ids are resolved and stored before compose, and the brief tells the remote agent not to open `ai-context.md` or topic files. Cloud `Agent.create` passes `setting_sources=[]`. Documented in `docs/tasks/cloud-brief-context-injection.md`. Verification fix: `test_run_command_desk_integration_call_order` clears `CYCLOPSCTL_DESK_RUN_ID` when set on the pytest process.

### Task 11 — Attach per-member topic ids in parallel worktree prompts and parallel main update
- Each parallel worktree member resolves and stores its own topic ids, and its in-memory handover and implementation prompt include only that member's topics. The new main-checkout update session attaches those stored ids once (`attach_ai_context=True`) plus the id-only update block. The anchor handover file is not rewritten. Documented in `docs/tasks/parallel-member-topics.md`.

### Task 10 — Inject topic id block into the same-session update message
- The update send appends `## Topics for this task` (stored ids or the no-attachment line plus PRD guidance) via `compose_update_phase_message` in `loop.py`, still with `attach_ai_context=False`. Verify-fix and fact-nudge do not get the block. Documented in `docs/workflow/update-phase-topics.md`. Verification fix: `test_run_command_desk_integration_call_order` clears `CYCLOPSCTL_DESK_RUN_ID` under desk-spawned pytest.

### Task 9 — Write Attached topics section to handover and wire topic resolve into the main loop
- The run loop resolves topic ids when it writes `current-handover-prompt.md`, stores them with `assign_task_topics`, and lists them under `## Attached topics`. Cycle start re-resolves and replaces that section before the guard snapshot when the ids change, and the update step regenerates the topic index in `ai-context.md`. Documented in `docs/workflow/handover-attached-topics.md`. Verification fix: the desk call-order test clears `CYCLOPSCTL_DESK_RUN_ID` when that variable is already set on the pytest process.

### Task 8 — Refactor `compose_agent_prompt` to inject policy, topic bodies, and facts with `attach_ai_context` flag
- `compose_agent_prompt` now injects `extract_policy` output, stored topic bodies, and facts in that order, and returns the message unchanged when `attach_ai_context=False`. The implementation send attaches context; update, verify-fix, and fact-nudge do not. Documented in `docs/workflow/prompt-composition.md`. Verification fix: desk call-order test clears `CYCLOPSCTL_DESK_RUN_ID` when that variable is already set on the pytest process.

### Task 7 — Add `setting_sources` parameter to `create_local_agent` and pass `[]` from run-loop callers
- `sdk_bridge.create_local_agent` forwards optional `setting_sources` to `LocalAgentOptions`; `RunLoopCycleSession` and `_make_default_cycle_session` pass `parallel_schedule.run_loop_setting_sources()` (`[]`) for normal and parallel run-loop agents; clean-main uses plain `CycleSession` with `setting_sources=None`. Documented in `docs/runtime/local-agent-setting-sources.md`.

### Task 6 — Implement topic-index block reader, writer, and file regenerator
- Added `read_topic_index`, `generate_topic_index_block`, `write_topic_index`, and `rewrite_topic_index_file` in `topics.py` to maintain the `<!-- cyclopsctl:topic-index -->` block from valid topic frontmatter. Documented in `docs/workflow/topic-index.md`. Verification fix: `test_run_command_desk_integration_call_order` clears `CYCLOPSCTL_DESK_RUN_ID` under desk-spawned pytest.

### Task 5 — Implement policy form detection and allowlist-filtered policy extraction
- Added `is_policy_form` and `extract_policy` in `prompt.py` for policy-form `ai-context.md` (`## Start here` marker), allowlisted heading injection, preserved topic-index comment blocks, and legacy `## Project Memory` handling with optional one-time facts import. Documented in `docs/workflow/ai-context-policy.md` and `tests/test_policy.py`.

### Task 4 — Add memory/topic config keys to cyclopsctl config and example file
- Extended `MemoryConfig` / `parse_memory_config` with `policy_max_chars`, `topic_max_chars`, `topics_per_task`, `topics_max_chars`, `review`, and `review_timeout_seconds` (validated defaults; not yet used by selection or review). Documented keys in `cyclopsctl.toml.example`, `docs/workflow/memory-automation.md`, and `tests/test_config.py`.

### Task 3 — Add `topics` field to task model, strip from parse/replan output, and display in `tasks show`
- Optional `topics` on native task records (`tasks/models.py`, store validation, `construct_task_from_llm_response` drops model-authored ids); plain and JSON `tasks show` surface attached topic ids. Verification fix: desk integration call-order test clears `CYCLOPSCTL_DESK_RUN_ID` so `generate_run_id` runs under desk-spawned pytest.

### Task 2 — Implement topic selection via path overlap (resolve_topics)
- Added `resolve_topics`, `TOPIC_STOPWORDS`, and path/tag fallback selection in `topics.py` with caps and attach logging; extended `tests/test_topics.py`. Verification fix: desk integration order test clears `CYCLOPSCTL_DESK_RUN_ID` so `generate_run_id` is exercised under desk-spawned pytest.

### Task 1 — Implement topic frontmatter parser and file loader
- Added `src/cyclopsctl/topics.py` (`TopicFile`, `parse_topic_frontmatter`, `load_topic`, `load_all_topics`, exported `TOPIC_ID_PATTERN`) and `tests/test_topics.py` for the `ai-context/topics/<id>.md` shape defined in the context PRD.

### Reference copies follow the installed cyclopsctl
- `cyclopsctl doctor`, `launch`, and `run` rewrite `prd.example.md`, `.cursor/skills/cyclopsctl/SKILL.md`, and `.cursor/rules/cyclopsctl/agent-workflow.mdc` when their text differs from the templates in the cyclopsctl package that is running. Matching copies, including `--project-root .` versus the absolute project root, are left untouched. The doctor table names the paths that were written.

### Failure recovery for path breaches and stopped batches
- A local cycle restores paths the current task introduced when the repair agent does not move them (a new file is deleted, a tracked file is checked out from `HEAD`) and continues. The same restore runs again before commit. A path that was already dirty in the commit baseline still exits 1 and leaves the task in progress.
- The pipeline desk restarts a failed run for an introduced path breach, a worktree path breach, or a parallel batch that stopped early, under the existing three-restart cap. It does not edit the task's `paths`. Each attempt is one line in `.cyclopsctl/logs/failure-recovery.jsonl`.

### Task 13 — Document the parallel batch dashboard
- Added `docs/tasks/parallel-batch-tui.md` (split timing, pane phases, clean-main column, plain `parallel pane task=` lines, single-column exceptions), an index entry, and a README sentence on one column per parallel batch member.

### Task 12 — Forward batch phase hooks to the cycle logger
- `loop._parallel_batch_on_phase` shares one `on_phase` into `run_parallel_worktree_batch`, `land_ready_worktrees`, and `finish_landed_tasks`, forwarding `(task_id, phase, detail)` to `note_parallel_phase` for batches of two or more (not dry-run); cloud and solo batches omit the hook.

### Task 11 — Pass per-member activity and plan sinks into start_agent
- `loop.ParallelMemberSinks` caches per-task activity and plan callbacks into member panes via `RichCycleLogger`; parallel `start_agent` and resume pass them to `make_session`, verify-fix reuses the same session, and the dirty-checkout cleanup agent keeps default single-column sinks.

### Task 10 — Set clean-main around the dirty-checkout cleanup agent
- `loop._recover_dirty_main_checkout` calls `begin_clean_main_dashboard` with batch cycle numbers and task ids before the cleanup `start_implementation` (no `log_cycle_start`); verification fixed `test_parallel_schedule` stubs to expose the new logger hook.

### Task 9 — Open and close the split around the parallel batch
- `loop._parallel_dashboard_brackets_batch` wraps `run_parallel_worktree_batch` with `begin_parallel_dashboard` / `end_parallel_dashboard` for batches of two or more (not dry-run), using member titles/models and the same queue snapshot as single-cycle starts; plain loggers stay no-op.

### Task 8 — Emit update, done, and conflict phases while landing
- `land_ready_worktrees` and `finish_landed_tasks` accept the same optional `on_phase` hook as the batch: conflict parks emit `parked` with paths; finish emits `update`, `done`, or `update`/`failed` without stopping sibling members.

### Task 7 — Emit implement-through-park phases from the worktree batch
- `run_parallel_worktree_batch` takes an optional `on_phase` hook and reports implementing, waiting to verify, verifying, verify-fix, ready-to-land, and parked breach as the worker enters each step; omitting the hook leaves the batch unchanged.

### Task 6 — Honor per-session activity and plan callbacks in make_session
- Added `make_session_factory` in `sdk_bridge.py` so each `make_session` call can override `on_activity` and `on_plan_update` like `budget`, plus `CycleSession.emit_activity_line` for targeted tests in `tests/test_parallel_tui.py`.

### Task 5 — Log pane phase changes from the plain and Rich cycle loggers
- `CycleLogger` and `RichCycleLogger` expose `note_parallel_phase` plus split/clean-main `begin_*` / `end_parallel_dashboard` helpers: plain mode logs one warning line; Rich mode writes the same text to JSONL and updates the member pane via `set_member_phase`.

### Task 4 — Show clean-main on the single column before the split
- `RunDashboardState.begin_clean_main` shows phase `clean-main`, batch cycle header, `Tasks` line, and a single running **Clean main checkout** step on the existing single column until `begin_parallel` clears activity and plan and turns on the split.

### Task 3 — Keep agent plans and activity inside one pane
- Each split pane keeps its own eight-line activity buffer and TodoWrite plan; `append_member_activity` and `set_member_plan` do not write the single-column buffers while the split is on.

### Task 2 — Map each pane phase onto steps, detail, and heartbeat
- `set_member_phase` drives each split pane's phase line, Implementation / verification / Update icons, parked paths, and a heartbeat only while that member is implementing, verifying, in verify-fix, or updating.

### Task 1 — Render the split dashboard header and empty panes
- `RunDashboardState.begin_parallel` draws one bordered pane per batch member, a `Cycle n/total · Tasks` header, progress from the completed-cycle count, and a queue strip that marks every member current; `end_parallel` restores the single column. Below 110 columns the panes stack.

### Task 38 — Update cyclopsctl SKILL.md files and README iterate command
- Added matching **Iteration mode (scored loop)** sections to both cyclopsctl SKILL copies, led the README command table with `cyclopsctl iterate status`, added `test_readme_documents_iterate_status_command`, and indexed `docs/guides/iteration-operator-surfaces.md`.

### Task 37 — Sync prd.example.md files with iteration capability section
- Aligned `src/cyclopsctl/templates/prd.example.md` and root `prd.example.md` with an iteration appendix (fenced triggers, default-no prompt, `--iterate`/`--no-iterate`, three-clause capability line) and extended `tests/test_init_scaffold.py`; documented in `docs/setup/prd-example-template.md`.

### Task 36 — Document [iteration] settings and flags in cli-configuration.md
- Expanded `docs/setup/cli-configuration.md` with the full `[iteration]` table aligned to `IterationConfig`, parse-time vs measure/plan field consumption, and `--iterate` / `--no-iterate` on launch/init/bootstrap; linked from `docs/setup/iteration-config.md` and `docs/index.md`.

### Task 35 — Write docs/tasks/iteration.md and link from docs/index.md
- Added operator overview `docs/tasks/iteration.md` (capability question, objectives, measure/plan loop, stop reasons, winning-tree restore, `iterate status`/`stop`), indexed it from `docs/index.md`, and `test_docs_index_links_iteration_overview` in `tests/test_readme_docs.py`.

### Task 34 — Complete tests/test_iteration_cli.py CLI acceptance scenarios
- Expanded `test_iteration_cli.py` for PRD CLI acceptance: parametrized `_KNOWN_COMMANDS` guard, corrupt/missing objective on `status` and `stop`, and stale vs live orchestrator `state.json` on stop. Documented the matrix in `docs/testing/iteration-cli-tests.md`.

### Task 33 — Complete tests/test_iteration_loop.py end-to-end cycle scenarios
- Added a `run_cycles` case where a stopped objective does not promote a deferred attempt, measure, or write a Task ID 0 handover. The loop matrix is in `docs/testing/iteration-loop-tests.md`.

### Task 32 — Complete tests/test_iteration_plan.py planner acceptance scenarios
- Expanded `test_iteration_plan.py` for PRD planner acceptance: extra patch rejections (`edit`, empty ops), objectives snapshot drift, and end-to-end prompt wiring for score series and diffstat. Documented the matrix in `docs/testing/iteration-plan-tests.md`.

### Task 31 — Complete tests/test_iteration_tree.py git acceptance scenarios
- Temp-repo acceptance in `test_iteration_tree.py` covers the winning ref without moving HEAD, worse and tie restore (including added-file removal and preserved secrets), a null tree outside a repo, and `iterate stop` restore. Documented in `docs/testing/iteration-tree-tests.md`.

### Task 30 — Complete tests/test_iteration_measure.py acceptance scenarios
- Filled PRD measure acceptance in `test_iteration_measure.py` (streak helpers, stop precedence, target-only-on-improvement). Fixed `matching_stop_reason` so reason `target` requires a strict `best` update on that measurement; documented the matrix in `docs/testing/iteration-measure-tests.md`.

### Task 29 — Complete tests/test_iteration_parse.py acceptance scenarios
- Filled PRD parse acceptance in `test_iteration_parse.py`: empty-measure and null-target repair with no store writes, atomic success assertions, and config-only `maxFailures` default; documented the matrix in `docs/testing/iteration-parse-tests.md`.

### Task 28 — Complete tests/test_prd_capabilities.py iteration coverage
- Added parametrized iteration keyword and fence tests, three-clause stderr when iteration is on, combined non-TTY flag naming, and argparse `--yes` vs `--iterate` checks; documented the PRD test matrix in `docs/testing/prd-capabilities-tests.md`.

### Task 27 — Implement iterate stop with confirmation and running-session guards
- Added `cyclopsctl iterate stop` with TTY confirmation, `--yes` for non-TTY, guards via `status.py` (agent session and live orchestrator `state.json`), attempt-task deferral, and `restore_winning_tree` when `best.tree` is set. Documented in `docs/tasks/iteration-operator-stop.md`.

### Task 26 — Register iterate command and implement iterate status
- Added `cyclopsctl iterate status` (`iteration_cli.py`): plain or JSON readout from `objectives.json`, winning ref via `git rev-parse` when present, no API key. Registered `iterate` in `_KNOWN_COMMANDS`. Documented in `docs/tasks/iteration-cli.md`.

### Task 25 — Append Iteration section to attempt task implementation prompts
- `render_iteration_implementation_section` appends a `## Iteration` block (measure/check, direction, attempt, winning score, latest measurement JSON, worktree note, and do-not rules) for tasks with `attempt` before `compose_agent_prompt`. Documented in `docs/tasks/iteration-implementation-prompt.md`.

### Task 24 — Skip verify, update, and per-task commit for attempt tasks in loop
- Tasks with an `attempt` field finish after implementation only: no orchestrator verification, update phase, commit baseline, path-breach repair, or per-task commit. The loop marks the attempt done, records an iteration runtime fact, and calls `advance_iteration`. Documented in `docs/tasks/iteration-cycle-hook.md`.

### Task 23 — Call advance_iteration from run_cycles at success and idle queue paths
- `run_cycles` calls `advance_iteration` after a successful attempt and when the queue is idle past phase and cloud holds. `promoted` continues, `finished` writes a Task ID 0 handover and exits 0, and a barren idle is not measured again until another attempt finishes. Documented in `docs/tasks/iteration-cycle-hook.md`.

### Task 22 — Append iteration.jsonl audit lines for measure and plan events
- `append_iteration_log` appends measure and plan outcomes to `.cyclopsctl/logs/iteration.jsonl` from `advance_iteration` (stop reason, `failed`/`continued`, score, planner rejection reason). Documented in `docs/tasks/iteration-audit-log.md`.

### Task 18 — Implement advance_iteration state machine in iteration.py
- `advance_iteration` returns `idle`, `promoted`, or `finished`: unfinished scaffold and runnable attempts wait, the lowest ready deferred attempt is promoted, and one measurement applies stops with restore before the planner unless that measurement became best. Two barren plans finish through the planner's restore and runtime fact. Documented in `docs/tasks/iteration-advance.md`.

### Task 21 — Run iteration planner agent with snapshot guard and barren handling
- `run_iteration_planner` runs the local planner with `plan_timeout_seconds`, one repair retry, and snapshot rollback of `tasks.json` and `objectives.json`. Empty ops or a timeout increments `barrenPlans`; at 2 the objective stops with `reason=planner`, the winning tree is restored, and a runtime fact is recorded. Interrupt applies nothing. Documented in `docs/tasks/iteration-planner-run.md`.

### Task 20 — Validate and apply planner add patches to tasks.json
- `apply_iteration_plan_patch` writes add-only deferred attempt tasks under one lock, rejects cloud fields, phases, edit/defer, external deps, and model-supplied `attempt`, resets `barrenPlans`, and promotes the lowest ready new task. Documented in `docs/tasks/iteration-plan-patch.md`.

### Task 19 — Add templates/iterate-prompt.md for iteration planner
- Added `templates/iterate-prompt.md` (add-only JSON patch, max tasks cap) and wired `build_iteration_planner_prompt` with objective, best, measurement, score series, diffstat, log tail, and queue summaries. Documented in `docs/tasks/iteration-planner-prompt.md`.

### Task 17 — Capture capped pre-planner diffstat versus prior best or HEAD
- `capture_pre_planner_diffstat` builds a capped `git diff --stat` against the pre-measurement winning tree or `HEAD`, omits the winning-commit denylist, and includes untracked paths; git failure returns empty with one warning. `build_iteration_planner_prompt` embeds the block for later planner wiring. Documented in `docs/tasks/iteration-pre-planner-diffstat.md`.

### Task 16 — Restore project files from best.tree after non-winning measurements
- `restore_winning_tree` writes the worktree back to the stored tree after a loss or tie, drops attempt-added files, and leaves HEAD, the index, secrets, and `.cyclopsctl` alone. It skips when the measurement became best or the tree is null, and logs once if git cannot restore. Documented in `docs/tasks/iteration-worktree-restore.md`.

### Task 15 — Create winning commit on refs/cyclopsctl/best without moving HEAD
- `commit_winning_tree` snapshots the worktree onto `refs/cyclopsctl/best/<tag>` through a temporary index and stores the tree sha on the measurement. A bad tag, missing git, or a git error logs once, leaves the ref unmoved, and stores `tree: null` while the measurement stays ok. Documented in `docs/tasks/iteration-winning-tree.md`.

### Task 14 — Evaluate plateau, failure, attempt, target, and deadline stop rules
- After each saved measurement, the first matching stop rule sets `status=done` with reason `attempts`, `failures`, `target`, `plateau`, or `deadline`. The attempt cap wins on the same record; plateau skips failures; deadline uses an injectable clock. Documented in `docs/tasks/iteration-stop-rules.md`.

### Task 13 — Apply strict-improvement best updates after each measurement
- `begin_iteration_measurement`, `is_strict_improvement`, and `apply_iteration_measurement` update `best` only on strict max/min wins; `run_iteration_measure` transitions `pending`→`running` at start. Documented in `docs/tasks/iteration-measure-best.md`.

### Task 12 — Parse measure output into score, parts, and log fields
- `parse_measure_stdout` and `IterationMeasureRun.measurement_record` build a `Measurement` from measure stdout (last finite numeric `score`, safe `parts`/`log`); non-zero exits record runner errors without reading score. Documented in `docs/tasks/iteration-measure-parse.md`.

### Task 11 — Implement check and measure subprocess runners for iteration
- `run_iteration_measure` runs an optional check, then measure, with verification subprocess rules and `measure_timeout_seconds`. A check that does not exit 0 records `check failed` and skips measure; Ctrl+C kills the subprocess and writes no measurement. Documented in `docs/tasks/iteration-measure.md`.

### Task 10 — Persist parse tasks and objective under single lock with append rules
- A valid iteration parse now saves scaffold tasks and the tag objective under the `tasks.json` lock, rolling both files back if either write fails. Omitted attempt limits use `[iteration]` defaults; append refuses an existing objective before the model call, and replace with `--no-iterate` deletes it. Documented in `docs/tasks/parse-prd-objective-persist.md`.

### Task 9 — Validate parse-prd objective JSON with one repair retry
- `validate_parse_objective` rejects a malformed iteration `objective` or a task `attempt`; the existing parse repair runs once, then `ParsePrdError` is raised and no store files are written. Documented in `docs/tasks/parse-prd-objective-validation.md`.

### Task 8 — Add iteration-parse-rules template and parse-prd placeholder
- Added `templates/iteration-parse-rules.md` and `{{iteration_rules}}` in the parse prompt; `render_iteration_parse_rules` and `ParsePrdConfig.allow_iteration` inject the block when enabled. Documented in `docs/tasks/iteration-parse-rules.md`.

### Task 7 — Add optional attempt integer to task store and tasks show
- Task records may include optional `attempt` (integer `>= 1`) with store validation on load/save; plain `cyclopsctl tasks show` prints `attempt: <n>` when set. Documented in `docs/tasks/task-attempt-field.md`.

### Task 6 — Create objectives.json atomic store with schema validation
- Added `iteration_objectives.py`: version-1 `.cyclopsctl/tasks/objectives.json` with atomic load/save under the task-store lock, strict objective/measurement/best validation, and a missing file meaning no objective. Documented in `docs/tasks/iteration-objectives.md`.

### Task 5 — Wire --iterate and --no-iterate on launch, init, and bootstrap
- Added a mutually exclusive `--iterate` / `--no-iterate` group on `launch`, `init`, and `bootstrap` and threaded `allow_iteration` through launcher, bootstrap, and project setup into `resolve_prd_capabilities` (`--yes` unchanged). Documented in `docs/cli/iteration-capability-flags.md`.

### Task 4 — Implement iteration capability prompt and three-clause stderr line
- `resolve_prd_capabilities` now takes `allow_iteration`, asks the scored-loop question (default no, stored hash reuse, non-TTY names `--iterate` / `--no-iterate`), and prints `PRD capabilities: phases …, cloud …, iteration …`. Documented in `docs/tasks/iteration-capability-prompt.md`.

### Task 3 — Persist allow_iteration on CapabilityChoice load and save
- `CapabilityChoice` and `capability-choices.json` tag entries now include `allowIteration`; legacy files without the key load as false, and save always writes it. Documented in `docs/tasks/capability-choices.md`.

### Task 2 — Extend scan_prd_text with iteration heading and keyword patterns
- `PrdCapabilityScan` and `scan_prd_text` now expose `iteration` / `iteration_evidence` using the iteration-phase regex list on fence-stripped PRD text; operator prompts and persistence unchanged until later tasks.

### Task 1 — Add IterationConfig and parse [iteration] in cyclopsctl.toml
- Added `iteration_config.py` with `IterationConfig`, strict `[iteration]` parsing, and `CyclopsctlConfig.iteration`; documented in `docs/setup/iteration-config.md` and `cyclopsctl.toml.example`. Default model uses a local `"auto"` constant so config load does not import `tasks.models` / `cursor_sdk` at import time.

### Path breaches on shared workspace files
- A lockfile is allowed when the task already lists the manifest that owns it. Any `Cargo.toml`, including a member manifest, allows the repo-root `Cargo.lock` only. `package.json`, `pyproject.toml`, `requirements.txt`, `Pipfile`, `go.mod`, `composer.json`, and `Gemfile` allow the sibling lockfile that tool rewrites. A source-only task still breaches on an unrelated lockfile.
- Commit baselines use the resolved tag (`cyclopsctl.toml` tag, otherwise the queue's current tag). A radar task 1 and a master task 1 no longer share `.cyclopsctl/commit-baseline/master/1.txt`.
- After implementation, one repair asks the same agent to move any other extra path back into the task's `paths`. A file owned by a done dependency of this task is not edited there: that dependency is set back to `in-progress`, the current task returns to `pending`, and the next cycle resumes the owner. A breach that remains, or a new breach at the commit check, still exits 1 and leaves the task in progress. Each attempt is one line in `.cyclopsctl/logs/path-repair.jsonl` (`repaired`, `reopened`, or `aborted`). Worktree batches still park on breach and do not repair.
- The parse prompt tells the model to list the lockfile a manifest rewrite will touch. The handover lists the task's `paths` and this rule.

### Task 26 — Document parse warnings, task commits, flake retry, and parallel batches
- Operator docs now align README, `cli-configuration.md`, `git-parallel-config.md`, and both Cyclopsctl SKILL copies with wired `commit_per_task`, parse-warning acceptance, flake retry, and `max_agents` 2–3; added `docs/guides/parallel-git-operator-surfaces.md` and lightweight content tests in `test_readme_docs.py` and `test_cyclopsctl_toml_example.py`.

### Task 25 — Cancel active parallel agents on interrupt
- During a multi-task batch, Ctrl+C polls `stop_requested`, cancels every parallel agent, leaves worktrees and `implementing` records in place, skips landing and commit, and raises `RunInterruptedError` (exit 130).

### Task 24 — Resume one parallel record on the next run
- An in-progress task with a parallel record continues as a batch of one: breach or implementing reuses the worktree and baseline, ready-to-land applies with no new agent, a conflict retries apply once and exits 1 if it conflicts again, and a deleted worktree drops the record so the cycle runs on the main checkout.

### Task 23 — Update, commit, and clear ready tasks on the main checkout
- After a parallel batch lands, each ready task gets the update phase and its own commit on main (pre-apply baseline; skipped red-task dirt is not staged by the next task). An allowed finish marks the task done, advances the handover, removes the worktree, and deletes the parallel record and baseline; a parked sibling or a failed commit still lets the others finish, then the run exits 1.

### Task 22 — Apply a ready worktree diff onto the main checkout
- After a parallel batch finishes verification, ready tasks are applied onto main in task-id order (tracked `git apply` plus untracked copies, limited to task paths and excluding the commit denylist). A conflict restores those paths to `HEAD`, parks the record with `conflictPaths`, and continues with the other tasks; update and commit are still later.

### Task 21 — Park a worktree whose diff leaves its path list
- Before parallel verification, each worktree is diffed from `baselineCommit`; changes outside the task `paths` (including bookkeeping files) park the record with `reason` `breach`, leave the task in progress, and skip verify while other batch members continue.

### Task 20 — Verify worktree agents one at a time on the shared bridge
- A batch of two or more starts implementation agents together, then verifies each finished worktree alone (worktree cwd and `PYTHONPATH`, logs under the main checkout). A pass sets the parallel record to `ready-to-land` without update or commit; `on_failure = stop` cancels the other agents, leaves records `implementing` and tasks in progress, and raises `VerificationFailedError`.

### Task 19 — Compose a per-task implementation prompt for each worktree agent
- Added `render_parallel_worktree_handover` and `compose_parallel_worktree_implementation_prompt` in `parallel_schedule.py` so each batch member gets an in-memory handover (paths, no-commit rules, ignore on-disk anchor handover) plus ai-context and facts from main; `tests/test_parallel_schedule.py` covers anchor and partner bodies.

### Task 18 — Create one detached worktree and parallel record per batch member
- `ensure_parallel_worktrees_for_batch` adds sibling `git worktree add --detach` trees, reuses existing worktrees, refuses paths inside a foreign repo (`ParallelWorktreeError`), and writes `.cyclopsctl/parallel/<tag>/<task-id>.json` with phase `implementing`.

### Task 17 — Refuse a multi-task batch on a dirty main checkout
- Before in-progress marks or worktrees, a batch of two or more calls `ensure_clean_main_for_multi_task_batch` (`porcelain_paths_outside_denylist`, same denylist as per-task commits) and exits **1** with one stderr line listing dirty paths; batches of one skip the check.

### Task 16 — Select a non-overlapping batch of local tasks
- Added `plan_local_batch` (`parallel_schedule.py`), called from `run_cycles`, to pair the anchor with pending local tasks whose paths do not overlap, capped by `max_agents` and remaining `--cycles`, and to mark every member in progress before an agent starts.

### Task 15 — Allow max_agents 2 and 3 after the bridge spike
- `parse_parallel_config()` accepts `max_agents` `1`, `2`, or `3`; other integers and non-integers still raise `ConfigError`. Default stays `1`. `cyclopsctl.toml.example` and `tests/test_config.py` updated.

### Task 14 — Spike two local agents on the one SDK bridge
- Added `parallel_spike.py` with `run_parallel_agent_spike`, one `managed_sdk_bridge`, two outside-checkout cwds, checkout fingerprint guard, and `python -m cyclopsctl.parallel_spike` for manual acceptance; `tests/test_parallel_spike.py`.

### Task 13 — Skip or hold the task commit when git or verification cannot finish it
- A local `commit_per_task` cycle skips the commit and still finishes when git identity is missing, nothing is left to stage, verification is still red with `on_failure = continue`, or the project is not a repo. A failed `git commit` exits 1, keeps the baseline, and leaves the task in progress so a later run can commit the same file.

### Task 12 — Commit a verified local task after the update phase
- When `commit_per_task` is true, a local cycle checks path breaches before verification and again after the update phase, then commits only the planner's paths. The task is marked done and the handover advances only after an allowed commit; a breach exits 1 and leaves the task in progress.

### Task 11 — Record a reusable git baseline before implementation
- Added `ensure_commit_baseline` and a local-cycle hook in `loop.py` that writes or reuses `.cyclopsctl/commit-baseline/<tag>/<task-id>.txt` from `git status --porcelain --untracked-files=all`; non-repos log once and set `skip_commit` (tag defaults to `master` when unset).

### Task 10 — Plan which paths a local task may stage
- Added `plan_task_commit` in `task_commit.py` to choose stage paths and breaches from two porcelain snapshots, plus a 72-character `task <id>: <title>` subject and `Cyclopsctl-Task` trailer. No git calls.

### Task 9 — Tell update prompts that cyclopsctl owns status and commits
- All three update-handover templates forbid `cyclopsctl tasks set-status` and `git commit`; workflow refresh treats instructing set-status as stale; `workflow-ai-context.md` forbids commits in implementation; `tests/test_update_prompt_ownership.py`. Verify fix: test session exports `src` on `PYTHONPATH` for subprocess tests.

### Task 8 — Rerun a normal orchestrator verification failure once
- An ordinary non-zero verification exit is repeated once (`verify-cycle-N-flake.log`) before any fix agent; a pass skips the agent and records a flaky runtime fact. Timeout, interrupt, launch failure, and the post-fix re-run are not repeated.

### Task 7 — Add a pure path-overlap helper
- Added `paths_overlap`, `task_paths_overlap_any`, and `is_exclusive` to `tasks/paths.py` with normalization-aligned prefix rules; `tests/test_task_paths.py`.

### Task 6 — Load, save, and show optional task path lists
- `tasks/store.py` validates optional `paths` (list of strings) on load/save; plain `tasks show` prints non-empty path lists; `tests/test_task_store.py` covers round-trip and display.

### Task 5 — Restore the previous tag when a parse is declined
- Declining a vague parse rolls back `add_tag`/`use_tag` in `run_new_tag_pipeline`, prints `Parse cancelled; task store unchanged.`, and exits **1** without writing `last-parsed-prd.json`; bootstrap, init, launch, and desk setup propagate `ParseCancelled` instead of generic setup errors.

### Task 4 — Confirm vague parses and record accepted warnings
- Surviving parse warnings are printed and saved only after a TTY yes, or automatically when `--yes` is set or stdin is not a TTY; a decline raises `ParseCancelled`, and the accepted list is written to `.cyclopsctl/tasks/parse-warnings/<tag>.json`.

### Task 3 — Validate parse warnings and normalize task paths
- `parse_prd.py` validates top-level `warnings`, filters excerpts against PRD text without repair retry, and requires normalized repo-relative `paths` on parsed tasks via `tasks/paths.py` (`tests/test_parse_warnings.py`).

### Task 2 — Extend the parse-PRD prompt with warnings and paths
- Extended `parse-prd-prompt.md` with a `warnings` array schema, per-task `paths` rules, and content tests in `tests/test_parse_prd_prompt.py`; phase, cloud, and granularity guidance unchanged.

### Task 1 — Parse [git] and [parallel] with max_agents locked to 1
- Added `GitConfig.commit_per_task` and `ParallelConfig.max_agents` on `CyclopsctlConfig`, with strict TOML parsing and `max_agents` limited to `1` until parallel agents are enabled.

### 2026-11-27 — Update phase keeps the changelog and README

- The update phase appends one `CHANGELOG.md` entry after every completed task, including bug fixes, and edits `README.md` only when user-facing behavior or README-worthy information changed.
