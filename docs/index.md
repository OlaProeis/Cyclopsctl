# Documentation Index

> **Index rules:** This file is a documentation map only. Do not add project history, task lists, architecture overviews, or session notes. When adding docs, append a single bullet with a one-line description under the appropriate section.

## Core Context
- `ai-context.md` - Core project architecture, implementation vs update phase rules, cyclopsctl prompt selection (handover vs bootstrap), and module map.
- `prompts/setup-ai-workflow.md` - **Bootstrap only** — generate workflow files when no handover exists; never sent during normal task cycles when `current-handover-prompt.md` is ready.
- `prompts/sync-current-handover.md` - Regenerate `current-handover-prompt.md` from the native task queue after parse-prd.

## User Guides
- `guides/testing-guide.md` - Manual validation on a fresh repo and on an existing repo (greenfield, brownfield, resume); links to pytest regression.
- `guides/user-documentation.md` - Scenario-first README and technical-brief layout, when the update phase may edit the README, phased and cloud operator surfaces (README, TOML example, Cursor skill), and `test_readme_docs.py` content checks.
- `guides/cloud-operator-surfaces.md` - User-facing map for cloud tasks: README cloud section, parse-prd/tasks-cli docs, identical SKILL cloud section, exit 6 playbook, and `test_cyclopsctl_toml_example.py` content checks.
- `guides/parallel-git-operator-surfaces.md` - User-facing map for parse warnings, `[git] commit_per_task`, flake retry, and `[parallel] max_agents`: README, cli/git-parallel config, SKILL per-task commit subsection, and `test_readme_docs.py` / `test_cyclopsctl_toml_example.py` content checks.
- `guides/technical-brief.md` - Agent-oriented module map, adoption flow (install → init → bootstrap → launch), and testing approach.

## Setup & Configuration
- `setup/package-scaffold.md` - Python package layout, editable install, and `cyclopsctl` entrypoint.
- `setup/package-distribution.md` - Global install scripts (`install.ps1` / `install.sh`), git/local `pip install`, version metadata, and wheel packaging.
- `setup/cli-configuration.md` - `cyclopsctl run` flags, TOML config (`cyclopsctl.toml.example` template), path validation, `CyclopsctlConfig`, wired `[git]` / `[parallel]` behavior, `[cloud]` and `[phases]` keys, and run exit codes 2–6.
- `setup/git-parallel-config.md` - `[git]` `commit_per_task` and `[parallel]` `max_agents` (`1`–`3` at config load; default `1`): `GitConfig` / `ParallelConfig` on `CyclopsctlConfig`, strict validation in `config.py`.
- `setup/iteration-config.md` - `[iteration]` measure/plan caps and timeouts (`IterationConfig` on `CyclopsctlConfig.iteration`), strict validation in `iteration_config.py`; loaded at run start, runtime wiring in later iteration tasks.
- `setup/desk-config.md` - `[desk]` TOML settings (`DeskConfig` on `CyclopsctlConfig.desk`): `auto_start` default `true`, strict boolean validation; consumed by `is_desk_integration_on` and `cli._run_command`.
- `setup/config-profiles.md` - Named `[profile.*]` / `[routing_profile.*]` TOML presets, merge precedence, `--profile` on run/init, and built-in init seeding profiles.
- `setup/project-scaffold.md` - `cyclopsctl init` as the single first-time setup command: delegates to `project_setup`, fail-fast prerequisites, power-user flags, and ready messaging for `launch`.
- `setup/project-setup.md` - Idempotent assess-and-setup engine (`project_setup.py`): prerequisites, greenfield/attach/continue init modes table, repair sequence, PRD-change guard, `last-parsed-prd.json` state, and init CLI integration tests.
- `setup/new-tag-pipeline.md` - `run_new_tag_pipeline` in `project_setup.py`: shared add-tag/parse/analyze/workflow/handover/last-parsed steps for launch PRD-change and future `desk_setup`.
- `setup/env-loading.md` - Automatic project-root `.env` loading, `--no-env`, and startup order before preflight.
- `setup/prd-bootstrap.md` - `cyclopsctl bootstrap` PRD pipeline (native parse/analyze, handover sync, optional workflow generation).
- `setup/prd-continue-init.md` - `cyclopsctl init` PRD continue mode when PRD exists but queue is empty on an existing repo: `repo_has_existing_content()` heuristic, SDK cost confirm UX, `init --from-prd`/`--yes`, and same parse pipeline as greenfield.
- `setup/brownfield-attach-init.md` - `cyclopsctl init` attach mode when tasks exist without PRD: warn/confirm UX, `--attach`/`--yes`, non-destructive repairs, and skipped parse/last-parsed state.
- `setup/cloud-probe.md` - Operator script `scripts/cloud_probe.py`: one real cloud run to verify `starting_ref` SHA, `idempotency_key`, and empty `repos` before the cloud-executor phase; injectable `run_probe` and `tests/test_cloud_probe.py`.

## Workflow & Handover
- `workflow/prompt-handover.md` - Handover file read, Task ID parsing, normalization, and content hashing.
- `workflow/ai-context-injection.md` - Cyclopsctl-side prepending of `ai-context.md` to implementation prompts only; update sends handover template unchanged.
- `workflow/memory-automation.md` - Self-maintaining `facts.jsonl`: agent adds, same-agent fact nudge, orchestrator runtime facts (budget/drop/fallback), dedup, `memory list --task`, `[memory]` config.
- `workflow/handover-verification.md` - Pre/post update handover snapshots, advancement rules, and `HandoverVerificationError`.
- `workflow/handover-alignment.md` - Pre-agent handover Task ID vs selected task check, warn/strict modes, and `HandoverAlignmentError`.
- `workflow/workflow-generation.md` - PRD-aware generation of `ai-context.md` (Context7, test cmd, phase rules), `update-handover-prompt.md`, and `docs/index.md` via `--with-workflow`.
- `workflow/workflow-readme-fallback.md` - README and repo-metadata context when `prd.md` is absent: context-source preference, attach-init logging, and golden-test fixtures.
- `workflow/workflow-refresh.md` - Staleness heuristics for outdated workflow files (including update prompts that omit changelog and README bookkeeping), doctor/launch upgrade signals, and selective `init --refresh-workflow` regeneration.
- `workflow/update-handover-ownership.md` - Update agents must not run `tasks set-status` or `git commit`; template locations, workflow staleness for legacy set-status prompts, and `tests/test_update_prompt_ownership.py`.
- `workflow/native-workflow-templates.md` - Native `cyclopsctl tasks` command references in bundled/generated workflow files and cyclopsctl Cursor rules (`.cursor/rules/cyclopsctl/`).

## Tasks
- `tasks/task-backend.md` - `TaskBackend` protocol, `get_task_backend()` factory, `NativeTaskBackend`, and shared dataclasses under `tasks/`.
- `tasks/backend-wiring.md` - Init, launch, and bootstrap wired through `get_task_backend()`; native path (CURSOR_API_KEY only) and complexity report resolution.
- `tasks/task-store.md` - Native `.cyclopsctl/tasks/` layout, atomic JSON persistence, path resolution, circular dependency validation, and `TaskStore` helpers.
- `tasks/task-lock.md` - Advisory lock sidecar (`tasks/lock.py`): `task_store_lock`, non-blocking `try_lock`/`release_lock`, fd-level primitives, and SDK-free import for desk modules; `tests/test_lock_importability.py`.
- `tasks/desk-queue.md` - `.cyclopsctl/desk/queue.json` v1 schema (`desk_queue.py`): `Row`/`ManualRun`/`QueueFile`, atomic load/save, row status and pipeline helpers; SDK-free; `tests/test_desk_queue.py`.
- `tasks/desk-tui.md` - Rich desk queue TUI (`desk_tui.py`): live redraw, Windows `msvcrt` key poll, `DeskSupervisorCallbacks` (incl. `add_row`), navigation/selection/actions, `a` add-row stdin prompts with Live suspend; `tests/test_desk_tui.py`.
- `tasks/desk-setup.md` - Desk setup child (`desk_setup.py`): `python -m cyclopsctl.desk_setup` full vs tag-switch prepare, row log append, `TaskStore.get_tasks_for_tag`; calls `run_new_tag_pipeline` when the tag is empty; `tests/test_desk_setup.py`.
- `tasks/desk-process.md` - Desk supervisor bootstrap (`desk.py`): `desk.lock` via `try_lock` on `desk/`, atomic `desk.json`, queue load, logs dir, run adoption, supervision/TUI stubs, clean shutdown without touching children or `queue.json`; `tests/test_desk.py`.
- `tasks/desk-adoption.md` - Desk startup adoption (`adopt_runs`): live vs dead registrations, result application, crashed without a result, `setup`/`waiting` → `stopped`, pipeline kept only when a live run id is listed; adoption tests in `tests/test_desk.py` use `_hold_run_lock_thread` plus corrupt-registration `caplog` checks.
- `tasks/desk-supervision.md` - Desk supervision thread (`start_supervision_thread`): handle poll vs 2 s run-lock watch, `DeskRunResult` enqueue, `desk.log` errors; restart policy is separate; `tests/test_desk.py`.
- `tasks/desk-outcome.md` - Desk outcome mapping (`apply_outcome`): status table, pipeline advance, `all`-row continuation without a restart, in-memory `restart_requests`; `tests/test_desk.py`.
- `tasks/desk-restart.md` - Desk restart policy (`handle_restart_request`): remaining cycles, argv replacement, 3-restart cap, 15-second immediate-death guard; `tests/test_desk.py`.
- `tasks/desk-checkout.md` - Desk checkout rule and host-pressure wait (`checkout_busy`, `pump_waiting_actions`): one live run lock blocks spawns, `s`/`g` return `checkout is busy`, deferred restarts, 600 s memory-headroom crash; tests in `testing/desk-checkout-tests.md`.
- `tasks/desk-run.md` - Run-side desk (`desk_run.py`): integration switch, run id, lock, one-shot registration, write-once results (`O_CREAT|O_EXCL`), outcome mapping, `run_with_result`; `ensure_desk_running` (minimized `python -m cyclopsctl.desk` when `desk.lock` is free), stop-file watcher, Windows console-close `stopped` handler; early `stopped` from `interrupt.request_stop`; `tests/test_desk_run.py` (write-once/idempotency, `map_run_command_result` paths, lingering-window `completed`, opt-outs, conftest isolation, subprocess run lock, registration + `done_at_start` from task store, stop-watcher `Event` sync and cross-run-id ignore, mocked console-close write-once behavior).
- `tasks/desk-run-cli.md` - `_run_command` desk wiring: after config load, lock, registration, desk spawn, stop watcher, interrupt context, and `run_with_result`; lock or registration failure continues the run with integration off; `tests/test_cli.py`.
- `tasks/tasks-cli.md` - `cyclopsctl tasks` native CRUD: `list` (optional **phase** and conditional **executor** columns), `list pending` / `done` / status filters, `show` (JSON record or plain with phase and cloud lines), `next`, `set-status`, JSON/plain output, and lazy-import pattern for `NativeTaskBackend`.
- `tasks/cloud-cli-display.md` - `tasks list` Executor column and `tasks show` cloud lines (`executorReason`, needs-repo, result path with `default_result_path`); unchanged list layout when no cloud tasks.
- `tasks/prd-capability-scan.md` - `scan_prd_text` / `PrdCapabilityScan`: fence stripping, phase/cloud/iteration line patterns; `tests/test_prd_capabilities.py`.
- `tasks/iteration-capability-prompt.md` - `resolve_prd_capabilities(..., allow_iteration=)` scored-loop question (default no), stored-hash reuse, non-TTY `--iterate`/`--no-iterate` error, and the three-clause `PRD capabilities:` stderr line.
- `tasks/capability-choices.md` - `.cyclopsctl/tasks/capability-choices.json` v1 schema, `CapabilityChoice` load/save (`allowPhases`, `markCloud`, `allowIteration`, `prdSha256`); missing `allowIteration` loads as false; tests in `test_prd_capabilities.py`.
- `tasks/iteration-objectives.md` - `.cyclopsctl/tasks/objectives.json` v1 per-tag scored-loop store (`iteration_objectives.py`): atomic load/save under `task_store_lock`, missing file means no objective; measure/status/measurement/best schema.
- `tasks/parse-prd.md` - Native PRD→tasks pipeline via Cursor SDK (`tasks/parse_prd.py`): pre-parse phases and cloud marking (`prd_capabilities.py`, `--phases` / `--mark-cloud`), joined replies, schema and phase validation, default `phases.json` gates, cloud marking (`cloudAssessment`, four fields, `mark_tasks`/`max_tasks`, post-parse report), repair retry, replace/append persistence, and `last-parsed-prd.json`.
- `tasks/parse-prd-warnings-paths.md` - Parse prompt `warnings` + per-task `paths`: when to warn, do-not-warn cases, full-queue coverage rule, and `test_parse_prd_prompt.py` content checks.
- `tasks/parse-prd-warnings-validation.md` - Parse runtime `warnings` schema + PRD excerpt filter and required per-task `paths` validation (`tasks/paths.py`, repair retry, `tests/test_parse_warnings.py`).
- `tasks/parse-prd-accepted-warnings.md` - One question per vagueness warning before save (Enter leaves the sentence, a choice rewrites it, cancel raises `ParseCancelled`, `--yes` or non-TTY leaves them) and write `.cyclopsctl/tasks/parse-warnings/<tag>.json`.
- `tasks/parse-prd-cancel-restore.md` - On `ParseCancelled`, `restore_task_store_after_parse_cancel` in the new-tag pipeline, caller exit **1**, and no `last-parsed-prd.json`; tests in `tests/test_parse_warnings.py`.
- `tasks/agent-reply.md` - `joined_assistant_text` for multi-segment SDK replies and `extract_json_text` rules that prefer `tasks`/`complexityAnalysis` objects over leading dependency arrays.
- `tasks/parse-prd-task-granularity.md` - Parse-prd task granularity design notes and implementation guidance.
- `tasks/parse-prd-granularity-assessment.md` - Assessment of parse-prd granularity changes and rollout status.
- `tasks/analyze-complexity.md` - Native complexity scoring via Cursor SDK (`tasks/analyze.py`): joined multi-segment replies (`joined_assistant_text`), shared `extract_json_text`, batching/chunking, routing-compatible report write, optional task backfill, and skip-when-exists semantics.
- `tasks/task-models.md` - `[tasks]` TOML settings (`TasksConfig`), and centralized `auto` model resolution for parse (Sonnet-preferred) and analyze (Composer) in `tasks/models.py`.
- `tasks/phases-config.md` - `[phases]` TOML settings (`PhasesRunConfig` on `CyclopsctlConfig.phases`), replan/stuck limits for phased tags only, and `resolve_replan_model` via `tasks/models.py`.
- `tasks/cloud-config.md` - `[cloud]` TOML settings (`CloudConfig` on `CyclopsctlConfig.cloud`): enabled/mark_tasks/max_tasks/model/timeouts; `is_configured()` is `enabled`; strict booleans and validation; executor wiring is later tasks.
- `tasks/capabilities.md` - Pure queue capability check (`capabilities.py`): remaining cloud/repo counts, conditional `origin` probe, phase gate stats, `format_capabilities` one-liner, `report_queue_capabilities_line`; no SDK/loop imports; post-parse and run-start wiring.
- `tasks/parse-outcome-report.md` - After bootstrap/init/launch PRD-change parse: `report_parse_outcome` / `report_after_successful_parse` prints queue needs, `Cloud assessment`, and per-cloud `executorReason` lines to console and logger; `ParsePrdResult` from `NativeTaskBackend.parse_prd`.
- `tasks/cloud-fields.md` - Optional task `executor` / `executorReason` / `needsRepo` / `resultPath`: `normalize_cloud_fields` and `default_result_path` in `tasks/cloud_fields.py`, store load/save validation, and `TaskShowDetail` type fields; CLI display in `cloud-cli-display.md`.
- `tasks/cloud-executor-paths.md` - `cloud_executor.py`: `.cyclopsctl/cloud/` brief/result/record paths, `CloudTaskRecord` JSON with `new_attempt` / `is_open_attempt`, atomic load/save/`write_result`.
- `tasks/cloud-executor-sdk.md` - Injectable `CloudSdk` (`real(client)` lazy-binds `cursor_sdk`), `build_create_kwargs`, `call_with_retry` (`is_retryable` / `RateLimitError` until a monotonic deadline), `describe_sdk_error`, `classify_agent_gone`.
- `tasks/cloud-executor-preconditions.md` - `check_preconditions` / `list_precondition_checks` / `PreconditionFailure` / `PreconditionCheck` / `RepoInfo` and `normalize_repo_url` in `cloud_executor.py`: `[cloud] enabled`, optional `needsRepo` git checks (origin, clean tree excluding `.cyclopsctl/`, `origin/` contains HEAD). The list keeps going after the first failure for the run window; `check_preconditions` still returns that first failure and skips git until cloud is enabled. See `cloud-executor-paths.md` for on-disk layout.
- `tasks/cloud-executor-brief.md` - `build_brief` / `write_brief` in `cloud_executor.py`: section order, verification via config or `verification_command_from_handover`, done cloud dependency results (20k cap), no absolute `project_root`; tests in `test_cloud_executor.py`.
- `tasks/cloud-executor-attempt.md` - `run_cloud_attempt` / `poll_run` / `CloudOutcome`: save the attempt before SDK calls, poll until a terminal status or timeout, one `cancel_run` on timeout, classify `finished` vs `remote_failure` without changing task status.
- `tasks/cloud-executor-reattach.md` - `execute_cloud_task`: continue an open record (poll `run_id`, resume and send, or recreate with the recorded key), cancel when `started_at` is already past the timeout, clear the record when `classify_agent_gone` and start a new attempt; preconditions skipped on reattach.
- `tasks/cloud-cycle.md` - `run_cloud_cycle` in `loop.py`: cloud tasks skip the local agent, update phase, and `[verification]`; `finished` writes `resultPath`, marks done, records a runtime fact, and rewrites the handover; failures count toward `--cycles`; observability uses phase/model `cloud`, activity lines, and `cycle_complete` with the remote run id.
- `tasks/handover-external-agent-results.md` - `collect_done_cloud_dependency_results` + `render_synced_handover`: optional `## Results from external agents` on the implementation handover when done cloud dependencies exist (paths only, not file content).
- `tasks/cloud-poll-interrupt.md` - `poll_run` / `run_cloud_cycle`: Ctrl+C during cloud polling leaves the remote run and open attempt record alone, task stays `in-progress`, exit 130; reattach on the next run; timeout deadline still from recorded `started_at`.
- `tasks/cloud-hold.md` - After a cloud precondition or remote failure, `_hold_failed_cloud_task` resets the task to `pending`, writes `last_error`, optional runtime fact, `RunLoopResult.held`, and `resume_exclude` for the rest of the run.
- `tasks/cloud-held-exit.md` - Exit code 6 when held cloud tasks block the queue, including dependency-blocked followers and a hold on the last `--cycles` step; disabled runs also name cloud tasks that were never selected.
- `tasks/cloud-held-phase.md` - Held cloud tasks block phase settlement and stuck replan: gate does not run, exit 6 before `run_stuck_replan`, and waiting/failed gates keep their exit code while listing held tasks.
- `tasks/parse-prd-cloud-fields.md` - PRD parse keeps and validates the four cloud optional fields via `KNOWN_OPTIONAL_FIELDS`, `normalize_cloud_fields`, and `project_root` on `interpret_parse_response`; repair retry on `TaskStoreValidationError`.
- `tasks/parse-prd-cloud-assessment.md` - `CloudAssessment`, `validate_cloud_marking`, and `ParsePrdResult` in `parse_prd.py`; rule-tagged repair retries; assessment logged but not stored in `tasks.json`.
- `tasks/cloud-task-rules.md` - `templates/cloud-task-rules.md` and `render_cloud_task_rules`; `{{cloud_task_rules}}` in parse and replan prompts when cloud marking is enabled (`ParsePrdConfig.mark_tasks` or `[cloud] mark_tasks` on replan).
- `tasks/phase-gates.md` - Operator/implementer overview of phases, gates, and replans: definitions, on-disk files, `phases` CLI, run-loop gate steps, exit codes 2–5, and links to module docs.
- `tasks/task-selection.md` - Per-cycle task source (`handover`, `sequential`), `--task-id` pinning with startup phase eligibility, handover fallback when gates block, and selected-vs-next warnings.
- `tasks/empty-queue-completion.md` - Empty task queue as normal run completion (exit 0, partial `--cycles` stop); phased tags with a current gate are not empty (`phase-queue-hold.md`).
- `tasks/phase-queue-hold.md` - Phased tags do not set `empty_queue` while a gate is current; Task ID 0 handover names the gate and its state.
- `tasks/phase-loop.md` - Run loop phase steps (`loop.py`): gate eval and gate/stuck replans do not consume `--cycles`; handover refresh after a pass or applied patch; `phase_stop` on the result.
- `tasks/phase-exit-codes.md` - Phase gate/stuck stops: process exit 2–5, `phase_exit.py` stop line on stderr, and `cli._run_command` / launch pass-through.
- `tasks/phases-definitions.md` - Tag-keyed `phases.json` load/validation (`phases/definitions.py`), `PhasesDefinitionError`, and run startup check in `cli.py` before the SDK bridge.
- `tasks/phases-validation.md` - `validate_phased_tasks` (`phases/validation.py`): unknown task phases and cross-phase dependencies; wired in `_validate_phases_at_startup` with `PhasesDefinitionError`.
- `tasks/phases-cli.md` - `cyclopsctl phases status`, `decide`, and `reopen` (`phases_cli.py`, `phases/operator.py`): status visibility plus operator pass/fail, failure brake, deferred-task restore, and protected-hash refresh.
- `tasks/phase-state.md` - Tag-keyed `phase-state.json` persistence (`phases/state.py`): gate runtime fields, `stuckReplans`, `load_phase_state`/`save_phase_state`, advisory lock + `write_atomic`.
- `tasks/gate-protected.md` - `gate.protected` SHA-256 tracking (`phases/protected.py`): cycle-start recording, evaluation drift before mechanical checks, and `refresh_protected_hashes` on `phases reopen`.
- `tasks/phase-agent-guard.md` - `CYCLOPSCTL_AGENT_SESSION` (scoped to `managed_sdk_bridge`), phase JSON byte snapshots in `phases/agent_guard.py`, and cycle-start protected-hash recording in `loop.py`.
- `tasks/gate-runner.md` - Gate `mechanical` command runner (`phases/gate_runner.py`): same subprocess path as orchestrator verification, gate env vars, log path `gate-<id>-<n>.log`, and `GateMechanicalOutcome` pass/fail/error.
- `tasks/gate-evaluate.md` - Gate evaluation state machine (`phases/evaluate.py`): protected check, mechanical pass/fail/error, human and skipped-task waiting, replan `pending` on pass, and the failure brake that defers later `pending` tasks.
- `tasks/replan-patch.md` - Replan `{summary, ops}` validation and one-lock apply (`phases/replan_patch.py`): edit/add/defer rules, cloud fields on `add` only, `max_new_tasks`, complexity-report hook, and snapshot restore on drift.
- `tasks/replan-log.md` - Append-only `.cyclopsctl/logs/replan.jsonl` audit lines (`phases/replan_log.py`): tag, gate/stuck kind, patch, outcome, and rejection reason per replan attempt.
- `tasks/replan-gate.md` - Gate replan agent (`phases/replan_gate.py`): next-phase target, one repair retry, `applied`/`unchanged`/`rejected` on the gate, runtime fact on apply, interrupt leaves `pending`.
- `tasks/replan-stuck.md` - Stuck replan agent (`phases/replan_stuck.py`): earliest open phase with pending work, per-phase `stuckReplans` cap, empty patch and double rejection count, reset when a task in the phase becomes `done`.
- `tasks/replan-context.md` - Gate and stuck replan prompt assembly (`phases/replan_context.py` + `templates/replan-*-prompt.md`): PRD field gathering, patch rules, optional shared cloud marking rules from `[cloud]`, operator note only on gate replan.
- `tasks/phase-predicates.md` - Pure phase/gate/task predicates (`phases/predicates.py`): cleared gate, current/open phases, settled/complete, and skipped task ids over definitions + `PhaseTagState` + task dicts (no I/O).
- `tasks/phase-selection.md` - Unified eligibility (`phases/selection.py`), `get_next_task`/`tasks next`, `task_selection_eligibility_reason`, and handover/`--task-id` paths via `task_selection.py`; unphased tags skip `phases.json` reads.
- `tasks/task-phase-field.md` - Optional task `phase` string: parse normalization (`_normalize_task_record`), `optional_task_phase_from_raw` / `validate_stored_task_optional_fields` on `tasks.json` load/save, and show JSON round-trip.
- `tasks/task-attempt-field.md` - Optional task `attempt` integer `>= 1` on stored tasks (`optional_task_attempt_from_raw`, load/save validation); plain `tasks show` prints `attempt: <n>` only; list unchanged; planner wiring is a later task.
- `tasks/task-paths-field.md` - Optional task `paths` string array: `validate_stored_task_paths` on `tasks.json` load/save (list of strings; missing key = exclusive), plain `tasks show` when non-empty; parse normalization in `parse-prd-warnings-validation.md`.
- `tasks/task-paths-overlap.md` - Pure `paths_overlap`, `task_paths_overlap_any`, and `is_exclusive` in `tasks/paths.py` (prefix/equality rules, no I/O) for parallel scheduling and commit checks; `tests/test_task_paths.py`.
- `tasks/local-task-batch.md` - `plan_local_batch` in `parallel_schedule.py` and `loop._plan_and_mark_local_batch`: non-overlapping pending partners up to `min(max_agents, cycles remaining)`, one memory read, and in-progress marks before any agent.
- `tasks/parallel-batch-clean-main.md` - `ensure_clean_main_for_multi_task_batch` and `porcelain_paths_outside_denylist`: one cleanup agent when a batch of two or more sees paths outside the commit denylist, then the same check (exit 1, no worktrees or in-progress marks) if dirt remains; batches of one skip the check.
- `tasks/parallel-batch-worktrees.md` - `ensure_parallel_worktrees_for_batch`: sibling detached worktrees, reuse when already registered, foreign-repo guard via `--git-common-dir`, and `.cyclopsctl/parallel/<tag>/<id>.json` records starting at `implementing`.
- `tasks/parallel-worktree-prompts.md` - `render_parallel_worktree_handover` and `compose_parallel_worktree_implementation_prompt`: in-memory per-task handover + `compose_agent_prompt` for worktree agents (paths-only rules, facts from main); `loop._run_parallel_worktree_batch` sends those prompts.
- `tasks/parallel-worktree-verification.md` - Concurrent worktree implementation, then one verification lock: worktree cwd and `PYTHONPATH`, logs `verify-task-<id>-cycle-<N>.log` on main, `ready-to-land` without update; `on_failure = stop` cancels siblings and leaves records `implementing`.
- `tasks/parallel-batch-interrupt.md` - `run_parallel_worktree_batch` polls `stop_requested` during batch agents: cancel every handle, records stay `implementing`, no land/commit, `RunInterruptedError` exit 130; distinct from verification `on_failure = stop`.
- `tasks/parallel-worktree-path-breach.md` - Before verification in a batch, diff each worktree from `baselineCommit`; only task `paths` plus companion lockfiles (no bookkeeping allowance); breach parks with `reason` `breach` and skips verify while other members continue.
- `tasks/parallel-worktree-landing.md` - `land_ready_worktrees` after a batch: apply each ready worktree's path-limited diff onto main (`git apply` plus untracked copies); a conflict restores those paths to `HEAD` and parks with `reason` `conflict` and `conflictPaths`.
- `tasks/parallel-main-bookkeeping.md` - `finish_landed_tasks` on the main checkout after landing: update prompt plus the bookkeeping-only line, one commit per ready task from the pre-apply baseline, then done, handover, worktree remove, and record/baseline delete; parked or failed commits finish the others and exit 1.
- `tasks/parallel-record-resume.md` - `resume_parallel_record` before a new batch: an in-progress parallel record continues as a batch of one (`implementing` / breach reuse the worktree; `ready-to-land` applies with no agent; conflict retries apply once; a deleted worktree drops the record and uses main).
- `tasks/commit-baseline.md` - `ensure_commit_baseline` in `task_commit.py` and `loop._ensure_commit_baseline_before_implementation`: idempotent porcelain under `.cyclopsctl/commit-baseline/<resolved-tag>/<task-id>.txt` (config tag, otherwise the store's current tag) before local implementation (skipped for cloud/dry-run/non-repo).
- `tasks/local-task-stage-plan.md` - Pure `plan_task_commit` in `task_commit.py`: stage list, denylist, companion lockfiles, and path breaches from two porcelain snapshots plus the commit subject and `Cyclopsctl-Task` trailer; no git invocation.
- `tasks/local-task-commit.md` - Local cycle commit after the update phase (`loop.py`, `commit_staged_plan`): one path-breach repair before verification and a second check before commit; skip without a commit when identity, the stage list, or a red suite (`on_failure = continue`) cannot finish one; a failed `git commit` exits 1 and keeps the baseline.
- `tasks/path-breach-repair.md` - One repair after a local path breach: move stray files back into `paths`, or reopen the done dependency that owns the file and resume it next; a second breach aborts. Logged in `.cyclopsctl/logs/path-repair.jsonl`.

## Runtime
- `runtime/model-routing.md` - Complexity report lookup, default Composer/Grok/Fable bands, optional `[routing]` TOML/JSON rules, tier flags, and `ModelRouter`.
- `runtime/model-discovery.md` - `Cursor.models.list()` wrapper, Composer/Grok tier selection (standard/fast), Fable/Opus preset detection, and `ModelCapabilities`.
- `runtime/agent-session.md` - SDK `create`/`send`/`wait` wrapper, error classification, per-cycle `CycleSession`, same-agent continue after empty-detail run errors, and the Windows SDK bridge bootstrap with its env-fallback default client (fixes `missing_api_key` on `run.wait()`).
- `runtime/parallel-agent-spike.md` - `parallel_spike.py` gate: two local agents on one `managed_sdk_bridge`, workdirs outside the checkout, `CannotHostSecondAgentError` without a second bridge, and `python -m cyclopsctl.parallel_spike` for manual acceptance.
- `runtime/cloud-executor.md` - Cloud executor hub: task fields, `[cloud]`, capability check, cloud cycle vs local cycle, brief/reattach, `.cyclopsctl/cloud/` layout, holds and exit 6, billing/Cursor Web, and non-goals.
- `runtime/cycle-orchestration.md` - Main implement → update run loop, cloud cycle branch and holds, phased gate/replan steps without consuming `--cycles`, agent guard, verification gating, and CLI exit 2–6 wiring.
- `runtime/structured-logging.md` - Per-cycle text/JSONL logging, `CycleLogger`, and error context helpers.
- `runtime/cycle-dashboard.md` - Rich live terminal dashboard, live agent activity streaming (prose coalescing, width-aware wrap), `RunDashboardState`, `RichCycleLogger`, and `managed_cycle_display`.
- `runtime/agent-plan-panel.md` - Composer `TodoWrite` parsing from the SDK activity stream, `AgentPlanState`, merge/replace semantics, and Rich dashboard checklist above Recent activity.
- `runtime/tui-queue-strip.md` - Parent-task queue strip at cycle start: `TaskQueueSnapshot`/`TaskQueueStripState`, backend `list_pending` injection from `loop.py`, Rich and plain one-line summaries.
- `runtime/post-run-summary.md` - Post-run Rich/plain summary table of verified cycle outcomes and resume-skipped tasks after Live teardown.
- `runtime/run-observability.md` - `cyclopsctl run --dry-run`, optional per-cycle git diff summaries, transcript JSON sidecars, and extended post-run/JSONL fields.
- `runtime/run-start-capabilities.md` - Live run startup prints/logs `Queue needs` via `loop._log_run_queue_capabilities`, `report_queue_capabilities_line`, and `print_operator_line` before cycle 1 (skipped on `--dry-run`).
- `runtime/dry-run-phases.md` - Phased `--dry-run`: phase-aware simulated selection, stop at first uncleared gate (`dry_run_gate_id`), no gate/replan execution (`_finish_dry_run_idle`).
- `runtime/dry-run-cloud.md` - Cloud dry-run lines after `dry_run_plan`: `executor: cloud`, `check_preconditions` outcome, optional `would reattach run`; no SDK or cloud on-disk writes (`loop._report_cloud_dry_run`).
- `runtime/graceful-interrupt.md` - SIGINT handling, cooperative shutdown, exit code 130, Rich Live teardown, early desk `stopped` via `write_result_once` on the first stop request, stop-file watcher, and Windows `CTRL_CLOSE_EVENT` handler.
- `runtime/pipeline-desk.md` - Operator reference: bare Windows entry, `queue.json` schema and row statuses, TUI keys, restart/stop policy, platform notes, and desk opt-outs (`[desk]`, `CYCLOPSCTL_NO_DESK`).
- `runtime/crash-recovery-state.md` - Atomic `.cyclopsctl/state.json` persistence, `cyclopsctl status`, `gate`/`replan` phases with `gate_id` and `replan_kind`, `failed` status on agent failure, and post-crash inspection lifecycle.
- `runtime/failure-diagnostics.md` - Actionable `AgentRunError` report on exit: result detail, optional `context:` from `diagnostic_detail` (conversation scrape), `recovery:` after same-agent continue, transcript path (`encode_project_slug`), `AgentRunError.phase`, and `failed` state persistence.
- `runtime/run-history.md` - Cross-invocation `.cyclopsctl/run-history.json`, cycle-1 handover vs bootstrap prompt selection, `--fresh`, `--resume` task-level skip, partial history on mid-run failure/interrupt, and handover validation (history warns only; does not gate handover use).
- `runtime/transient-retry.md` - Default-on `retry_on = "transient"` for SDK send/wait blips and errored runs with no SDK detail, instant-rejection resend with backoff (bridge `error_code` lookup via `bridge_store.py`), same-agent continue before a fresh-agent retry, update-phase bookkeeping fallback, git-based productive-drop guard, capped fresh retries for empty-detail run errors, backoff config, `--retry-on off`, and non-retryable failure boundaries.
- `runtime/run-budget.md` - `[budget]` per-phase wall-clock/idle deadlines enforced by a `run.wait()` watchdog with `run.cancel()`, non-retryable budget breaches, advisory test budget and the handover `Test & Resource Budget` block.
- `runtime/host-headroom.md` - `host.py` memory-headroom constants, `wait_for_memory_headroom`, bridge-retry polling, and `AgentRunError.is_host_pressure` from `_host_pressure_error` (import boundary for desk).
- `runtime/resource-caps.md` - `[resources]` env caps (`CARGO_BUILD_JOBS`, `RUST_TEST_THREADS`, `MAKEFLAGS`, `NODE_OPTIONS`, …) applied before bridge launch, operator-value precedence, and the doctor heavy-build/WSL warning.
- `runtime/orchestrator-verification.md` - `[verification]`: cyclopsctl runs the full suite once per cycle (low priority, memory-capped, own hidden console, logged with per-attempt unique log names, shown as a live dashboard step), repeats one ordinary non-zero exit before any fix agent (`verify-cycle-N-flake.log`), then bounded same-agent fix follow-ups; host-aware resource defaults (`host.py`), orphan sweep after bridge death (`process_tree.py`), memory-headroom wait and two-deaths stop in the retry loop, stale template refresh at launch, and durable `.cyclopsctl/logs/`.
- `setup/cli-configuration.md` also covers config auto-discovery (`<project-root>/cyclopsctl.toml`) and console isolation on Windows (`launch --console`, IDE-terminal detection, `console.py`).

## CLI
- `cli/cli-entrypoint.md` - `main()` resolves `sys.argv[1:]` before `_normalize_argv`; `_KNOWN_COMMANDS` (incl. `memory`); shell vs `main([...])` parity; subprocess coverage in `tests/test_entrypoint_subprocess.py`.
- `cli/desk-bare-entry.md` - Windows bare `cyclopsctl` (`argv == []`): `_dispatch_bare_argv_desk` in `main` before normalization (TTY, init, desk lock, IDE spawn, in-process `run_desk`); non-Windows still defaults to `launch`.
- `cli/model-inspection-cli.md` - `cyclopsctl models` diagnostic subcommand and routing preset report.
- `cli/doctor-cli.md` - `cyclopsctl doctor` / `check` preflight diagnostics, native checks, remediation hints, `--fix` stub `.env`, exit codes, and Rich/plain output.
- `cli/doctor-cloud-check.md` - Doctor **Cloud** check: `check_cloud_queue` + `check_queue_capabilities`, `[cloud]` / `origin` NOTEs (exit 0), and `DoctorConfig.cloud` from TOML.
- `cli/launch-cli.md` - Default `cyclopsctl` / `cyclopsctl launch` cycles-only TTY flow, auto handover repair, inferred resume/routing from config, power-user `--action` dispatch, and internal `run` spawn.
- `cli/analyze-complexity-cli.md` - `cyclopsctl analyze-complexity` standalone scoring for the active tag (no PRD parse); recovery when phase tags lack scores; `--skip-if-exists` and Windows SDK bridge.
- `cli/launch-prd-change.md` - Path-aware PRD-change detection at launch (`--prd` for new phase files or in-place `prd.md` edits), new tag creation, forced analyze on new tags, parse/analyze/handover sync, tag naming, phase-complete nudge, Windows SDK bridge on launch, and the bootstrap/init destructive-reparse guards.
- `cli/launch-attach-readiness.md` - Relaxed `cyclopsctl launch` readiness for attach repos: toml + non-empty tasks + repairable handover (no PRD/last-parsed), `prepare_launch_workspace`, and attach-aware doctor remediation.
- `cli/iteration-capability-flags.md` - `--iterate` / `--no-iterate` on `launch`, `init`, and `bootstrap`: shared argparse group, passthrough into `resolve_prd_capabilities`, non-TTY behavior, and desk setup using the same resolver.

## Testing
- `testing/fresh-repo-regression.md` - Pytest fixture (`minimal-smoke-prd.md`), mocked init/launch integration tests, and CI guidance for fresh-repo regression.
- `testing/brownfield-regression.md` - Pytest fixtures (`tests/fixtures/brownfield-*`), `test_brownfield_integration.py` mocked init/launch chains, and CI guidance for brownfield scenarios B1–B6.
- `testing/brownfield-readiness.md` - Warn-by-default doctor/launch preflight via `TaskBackend`: handover drift, stale workflow, tag mismatch, launch summary line, and git dirty check.
- `testing/phased-math-fixtures.md` - Math-shaped phased queue factory (`tests/fixtures/phased_math_queue/`), `GateScriptHooks`, conftest fixtures, and `test_phased_fixtures.py` for `archive/prd-math.md` acceptance tests without the live Math repo.
- `testing/desk-queue-tests.md` - `test_desk_queue.py`: `Row`/`ManualRun`/`QueueFile` JSON round-trip, missing and corrupt `load_queue`, atomic save/load equality, and status/pipeline helpers (no subprocess/network).
- `testing/desk-setup-tests.md` - `test_desk_setup.py`: full-setup vs tag-switch mocks, pipeline failure exit 1, row log stdio redirect; no SDK or subprocess.
- `testing/desk-outcome-supervision-tests.md` - `test_desk.py`: fake `process_watcher` and task-store reader, full `apply_outcome` matrix (including six `all`-row continuation edge cases and `restarts_used` vs `handle_restart_request`), `desk.log` checks, and supervision death → pipeline advance integration; no subprocess/SDK.
- `testing/desk-restart-tests.md` - `test_desk.py`: `handle_restart_request` policy with injected clock and task store—remaining cycles, argv strip/replace, 3-restart cap, progress reset, 15 s immediate-death guard, remaining 0 `completed`/`partial`; no subprocess/SDK.
- `testing/desk-checkout-tests.md` - `test_desk.py`: subprocess `checkout_busy`, injected `is_busy` / `checkout_busy_fn`, deferred restart gating, and host-pressure `memory_status` + `clock` (headroom wait and 600 s crash); no SDK/network.
- `testing/desk-import-boundary-tests.md` - `test_desk_import_boundary.py`: subprocess `sys.modules` guard for `desk`, `desk_run`, `desk_queue`, `desk_tui` (no SDK/run loop at import); lazy-wrapper pattern on `desk_tui` for monkeypatch-friendly tag prompts.
- `testing/desk-tui-tests.md` - `test_desk_tui.py`: key dispatch via `_SequenceReadKey` and `tick()`; add-row full prompt matrix via `_SequenceInput` / `_InterruptInput` and mocked `add_row` (validation, existing-tag branch, cycles, Ctrl+C + Live resume); non-Windows `default_read_key` stub; no subprocess/msvcrt.
- `testing/cloud-acceptance.md` - Six-task cloud acceptance fixture and `test_cloud_acceptance.py`: enabled run, disabled run (exit 6), and dirty-then-clean `needsRepo` run, all with fake SDK, local agent, and git.
- `testing/prd-sample-fixtures.md` - Three short sample PRDs (`tests/fixtures/prds/`) for manual cloud-assessment judgement; `test_prd_fixtures.py` structural checks only.
- `testing/phased-acceptance-unattended.md` - PRD scenario 1 pytest (`test_phase_acceptance_unattended.py`): full Math-shaped run with injected gates/replans, stuck unblock, and gate-cleared ordering checks.
- `testing/phased-acceptance-negative.md` - PRD scenario 2 pytest (`test_phase_acceptance_negative.py`): G1 fail brakes discover/close, re-run exit 4, `phases reopen`, then discover continuation.
- `testing/phased-acceptance-human.md` - PRD scenario 3 pytest (`test_phase_acceptance_human.py`): human G0 exit 3 after orient, `phases decide continue`, calibrate run, discover blocked until G1 passes.
- `testing/phased-acceptance-stuck-cap.md` - PRD scenario 4 pytest (`test_phase_acceptance_stuck_cap.py`): calibrate deadlock, three empty stuck replans, exit 5, counter persists across restart, CLI stderr names phase and blocked task.
- `testing/phased-unit-coverage.md` - PRD Math **Tests** bullets in unit modules (`test_gate_evaluate.py`, `test_replan_gate.py`, `test_phases_cli.py`): drift reject on agent `tasks.json` write, operator note only in gate replan prompt, failed gate skips re-mechanical.

## Phase PRDs
- `prd-parallel.md` - Phase PRD: parse-time vagueness warnings, one git commit per finished local task, one flake retry before verify-fix, and optional parallel tasks with non-overlapping path lists.
- `prd-audit.md` - Factory sequence 6. `cyclopsctl audit` writes a local security report from optional scanners and read-only agents. It does not change the repo or the task queue. Parse it when its tuning defaults are accepted.
- `prd-iteration.md` - Phase PRD: a scored loop that stays off unless the operator says yes. Scaffold tasks run once; later tasks are added from a measure command's numeric result.
- `prd-parallel-tui.md` - Phase PRD: the run dashboard shows one column per task while a parallel batch is in progress, with that task's phase and activity. A single task keeps one column.

## Factory sequence

Launch one tag at a time, in this order. Sequence 6 does not wait for 3, 4, or 5. Sequence 7 waits for 2 and 6.

- `prd-factory-01-listener.md` - 1. `cyclopsctl factory listen` polls GitHub with `gh`, stores a baseline registry, and ignores the factory's own issues and pull requests.
- `prd-factory-02-floor.md` - 2. Setup checklist and Windows floor. An approved bug issue becomes a pull request. A green external bug-fix can land on the experimental branch.
- `prd-factory-03-talk.md` - 3. After classification, comment on the issue or pull request. Ask up to three questions when the class is unclear, and wait for a reply before a job starts.
- `prd-factory-04-plan.md` - 4. A checked module map, then one PRD per module, run in order on one factory branch. One-bug approval stays on sequence 2.
- `prd-factory-05-studio.md` - 5. Describe an app or a game, confirm a Rust or web stack, then hand the brief to sequence 4.
- `prd-audit.md` - 6. The audit command. Same file as the phase-PRD entry above.
- `prd-factory-07-audit.md` - 7. `cyclopsctl factory audit` runs the sequence 6 command and prints the report path.
- `prd-factory-08-docs.md` - 8. A read-only docs report, then an approved pull request that touches docs only.

## Archive
Completed product and phase PRDs. Living behavior is in the module docs above.
- `archive/prd.md` - Original cyclopsctl product requirements: implement/update cycles, handover verification, model routing, and the native task queue.
- `archive/prd-math.md` - Phase PRD: phase gates and replanning inside the run loop (gate checks, the brake, gate and stuck replans, `phases` commands, exit codes 3 to 5).
- `archive/prd-cloud-executor.md` - Phase PRD: Cursor cloud agent as a per-task executor in the run loop (desktop, browser, and clean-machine tasks through the SDK), parser marking of cloud tasks, the capability check, and exit code 6.
- `archive/prd-pipeline-desk.md` - Phase PRD for the pipeline desk: bare `cyclopsctl` queue TUI, crash watching and restart for existing `run` / `launch`, and the entry-point normalization fix.
