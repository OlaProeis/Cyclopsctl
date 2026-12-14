# Cycle orchestration

`src/cyclopsctl/loop.py` implements the main run loop wired from `cyclopsctl run`: **implement → update → verify** for local tasks, and a **cloud cycle** branch for tasks with `executor: "cloud"`. Hub: `docs/runtime/cloud-executor.md`.

## Task budget

`CyclopsctlConfig.cycles` is the number of **distinct tasks** to complete in one run (reopens, held cloud tasks, and duplicate ids on the same run do not consume a slot). A separate **attempt** cap prevents infinite loops (`docs/runtime/distinct-task-budget.md`). `RunLoopResult` exposes `completed_tasks`, `reopen_attempts`, and `recovery_attempts` alongside `completed_cycles`.

## Flow

For each loop attempt until the task budget is spent or a stop rule fires:

1. **Task selection** — `task_selection.build_cycle_task_resolver` picks the cycle task (`handover` or `sequential`; optional `--task-id` pin). Held cloud task ids sit in `resume_exclude`. When nothing is eligible, a phased tag runs gate evaluation and replans without consuming a cycle (`docs/tasks/phase-loop.md`). If only **held** cloud tasks block progress, the run stops with exit **6** (`docs/tasks/cloud-held-exit.md`) instead of `TaskQueueBlockedError` or empty queue. An empty queue otherwise stops successfully (see `docs/tasks/empty-queue-completion.md`). Details: `docs/tasks/task-selection.md`.
2. **Branch on executor** — when the selected task has `executor: "cloud"`, skip the steps below and run **`run_cloud_cycle`** (`execute_cloud_task`, brief/result paths under `.cyclopsctl/cloud/`). On success: task `done`, handover sync, no update phase and no `[verification]`. On precondition or remote failure: **hold** the task (`docs/tasks/cloud-hold.md`) and continue if other work is eligible. See `docs/tasks/cloud-cycle.md`.
3. **`ModelRouter.route(task_id)`** — (local only) select Composer or Opus from the complexity report using the **selected** task id.
4. **Selected vs next warning** — when selected id ≠ `cyclopsctl tasks next`, log a warning.
5. **Handover alignment** — `alignment.verify_handover_alignment` compares handover `# Task ID:` to the **expected task for this cycle** before agent work (warn by default; `--strict-handover` fails fast). Skipped when the handover file is missing on cycle 1. See `docs/workflow/handover-alignment.md`.
6. **`CycleSession`** — new agent for implementation; same agent for update.
7. **Implementation prompt** — cycle 1 uses `current_handover` when the handover file is ready; `first_prompt` only for `--fresh` or missing handover. Later cycles send `current_handover` unchanged. Implementation prompts include `ai-context.md`; update sends `update_handover` only (same session).
8. **Pre-update snapshot** — `verify.capture_pre_update_snapshot` (allows missing file on cycle 1).
9. **Update prompt** — send `update_handover` on the same agent (no ai-context re-attach).
10. **Post-update read + verify** — `verify.read_post_update_snapshot` and `verify.verify_handover_advanced` (secondary `cyclopsctl tasks next` when hash changes but task id does not).
11. **Structured logging** — `logging.CycleLogger` records cycle, run, snapshot, and verification events.

At run startup (not `--dry-run`), `capabilities.report_queue_capabilities_line` may print what the queue still needs for cloud tasks (`docs/runtime/run-start-capabilities.md`).

The local path stops on the first error (`AgentRunError`, store, prompt, session, or verification failure) without starting the next cycle. Cloud precondition/remote failures do not stop the whole run unless only held cloud tasks remain.

After each verified cycle, `write_next_handover` syncs `current-handover-prompt.md` from `cyclopsctl tasks next` (phase-aware when `phases.json` defines the tag).

When the cycle loop finishes without raising, `run_cycles` runs end-of-run context review (`_run_end_context_review`): mechanical check, one stdout summary line, and optional review agent per `[memory] review`. Skipped on `--dry-run`; does not use a cycle slot or change exit code on review failure. See `docs/workflow/context-review.md`.

## Phased tags

When `phases.json` has an entry for the active tag and no task is eligible, `loop.py` runs **phase steps** without consuming a `--cycles` slot: gate replan after a passed gate, gate evaluation, stuck replan, or a phase stop (`waiting` / `failed` / `error` / stuck cap). Gate evaluation uses mechanical commands, skipped-task rules, and protected-file checks (`docs/tasks/gate-evaluate.md`). A current uncleared gate prevents a false empty-queue stop (`docs/tasks/phase-queue-hold.md`).

At cycle start on phased tags, `phases/agent_guard.py` snapshots `phases.json` and `phase-state.json`; the loop restores them after implementation and update so agents cannot mutate gate definitions. `CYCLOPSCTL_AGENT_SESSION=1` is set for the SDK bridge for the same reason (`docs/tasks/phase-agent-guard.md`).

`RunLoopResult.phase_stop`, `phase_stop_exit`, and `phase_run_stop` record gate, stuck, and **held** stops; the CLI maps them to process exit **2–6** via `resolve_run_exit_code` (`docs/tasks/phase-exit-codes.md`, `docs/tasks/cloud-held-exit.md`). Hub doc: `docs/tasks/phase-gates.md`, step order: `docs/tasks/phase-loop.md`.

## Public API

| Symbol | Role |
|--------|------|
| `run_cycles(config, ...)` | Run until the distinct-task budget or a stop rule; returns `RunLoopResult` |
| `CycleOutcome` / `RunLoopResult` | Per-turn and run summaries; `completed_tasks` / `reopen_attempts` / `recovery_attempts`; `empty_queue` when the queue is finished; `phase_stop` / `phase_stop_exit` for gates, stuck, held cloud, or `attempt_limit` |

Verification API lives in `verify.py`; see `docs/workflow/handover-verification.md`. Logging API in `docs/runtime/structured-logging.md`.

## Test hooks

`run_cycles` accepts injectable `get_next_task_fn`, `list_pending_tasks_fn`, `get_task_by_id_fn`, `router`, and `session_factory` for integration tests without live subprocess or SDK calls.

## CLI wiring

`src/cyclopsctl/cli.py` loads config, calls `run_cycles`, maps `AgentRunError.exit_code` (1 startup / 2 run failure), returns stop codes 2–6 from `resolve_run_exit_code` when `RunLoopResult.phase_stop_exit` is set (phased 2–5, held cloud **6**), and returns 2 for other failures.

Tests: `tests/test_loop.py`.
