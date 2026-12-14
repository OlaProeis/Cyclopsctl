# PRD: Task-based run budget, reopen fix, and bounded error recovery

Launch this tag before `docs/prd-factory-02-floor.md` so every later factory job and operator run inherits the fixed run loop. It depends on nothing in the factory phases.

## Overview

Fix three run-loop defects that allowed an unattended 50-cycle run to bounce between two tasks 25 times and exit 0 reporting 50 verified cycles:

1. **Fix path-breach reopening.** Clear the caller's stale commit baseline when reopening a done dependency, pass a reopen note telling the owner why it was reopened, and refuse to reopen a dependency whose immediately preceding run failed to commit.
2. **Count distinct completed tasks, not loop iterations.** Change the operator language and loop budget from "cycles" to **tasks to complete** (`--tasks N`, keeping `--cycles N` as an accepted alias). A reopen, retry, re-run of an already-completed task, or recovery attempt does not spend the task budget and is not counted as a completed task.
3. **Detect loops and triage failures with a bounded recovery agent.** After 3 repeats of a task or `(caller, owner)` reopen pair, or before exiting on a recoverable non-zero failure (including failed mechanical phase gates), deploy a dedicated diagnostic/repair agent once to fix the root cause or cleanly widen `paths` — then halt with a clear diagnosis if the incident persists.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-run-recovery.md` on a new tag.

## Problem

Checked against the code today:

- `_reopen_breach_owners` in `src/cyclopsctl/loop.py` sets the current task back to `pending` and reopens the owning dependency to `in-progress`, but never deletes the caller's `.cyclopsctl/commit-baseline/<tag>/<task-id>.txt`. `ensure_commit_baseline` in `src/cyclopsctl/task_commit.py` reuses that stale file. If the reopened dependency skips committing (for example because verification failed under `[verification] on_failure = "continue"`), its file remains dirty; on the next turn the caller's stale baseline sees that file as a new breach even if the caller did not touch it, reopening the dependency again forever.
- Even when the dependency does commit, `_write_task_handover` writes the owner's original task description with no explanation of why it was reopened or what the caller needed. The two tasks fight over the same file indefinitely.
- There is no reopen counter or loop detector in `_run_cycle_loop`.
- In `_run_cycle_loop` (`src/cyclopsctl/loop.py`), `result.completed_cycles += 1` and `_consume_cycle_budget()` run unconditionally after every cycle, including when `outcome.verification_result == "reopened"` or when a reopened task is re-run. `cli.py` then prints `Completed N verified cycle(s)`.
- Outside transient SDK blips, one flake retry + verify-fix, and desk restarts for `PathBreachError` / `ParallelBatchIncompleteError`, every other run failure exits immediately without root-cause triage, including persistent test failures, dirty-baseline commit failures, handover verification errors, and failed mechanical phase gates (exit 4).

## Goals

- Deleting the caller's commit baseline on reopen prevents stale-baseline ping-pong.
- A reopened owner receives a concise `## Reopen context` block in its implementation prompt naming the caller task, breached paths, and `git diff --stat`.
- Choosing `50` tasks runs until 50 distinct tasks finish `done` (or the queue empties, or a stop/cap triggers), regardless of reopens, retries, or recovery runs.
- Interactive prompts in `launcher.py` and `desk_tui.py`, CLI help in `cli.py`, and the post-run summary banner speak in **tasks**, while `--cycles` and TOML `cycles` continue to work without breaking existing callers or desk registrations.
- Looping on the same task or `(caller, owner)` pair 3 times stops the loop and invokes the recovery agent instead of burning the remaining budget.
- Recoverable run errors (exit codes 1, 2, 4, and 5 as listed in [Error-code triage](#error-code-triage)) get up to `[recovery] max_attempts_per_incident` bounded recovery attempts before exiting with the original exit code.
- Non-recoverable stops (exit 3 human gate, exit 6 cloud hold, exit 130 interrupt, startup/config/auth errors) never start a recovery agent.
- All recovery actions are logged to `.cyclopsctl/logs/recovery.jsonl` and tested with fake agents and temporary git repos (no live SDK calls in pytest).

## Non-goals

- Removing `[git] commit_per_task`, path allowlists, or `path-breach-repair`.
- Letting the recovery agent edit `.cyclopsctl/phases/` or rewrite `.cyclopsctl/tasks/tasks.json` directly via shell/file tools; path widening happens only through Python validation of the agent's JSON reply.
- Removing `--cycles`, `CyclopsctlConfig.cycles`, or `RunLoopResult.completed_cycles`. Keep them as compatibility aliases so existing scripts, tests, desk state, and factory PRDs keep working.
- Auto-approving human phase gates (exit 3) or overriding `[cloud] enabled = false` / cloud holds (exit 6).
- Changing model routing bands, complexity scoring, parallel worktree scheduling, or scored-loop (`iteration`) stop rules.
- Editing `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/` in implementation tasks.

## Rollout safety

This phase edits `loop.py`, `task_commit.py`, `cli.py`, `launcher.py`, `config.py`, and `desk_tui.py` on an editable checkout while cyclopsctl runs itself.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being live in the running orchestrator.
- **Backward-compatible CLI and config aliases.** `--tasks` is the primary flag; `--cycles` remains accepted on `run` and `launch`. `tasks` is accepted in `cyclopsctl.toml`; `cycles` remains accepted. `RunLoopResult.completed_cycles` remains populated (equal to `completed_tasks`).
- **Desk compatibility.** `queue.json` field names (`cycles`, `cycles_requested`) stay unchanged on disk; only the interactive prompt wording and display labels change to tasks.
- **Opt-out switch.** `[recovery] enabled = false` or `--no-recovery` disables the recovery agent while keeping the reopen-baseline fix and distinct-task budget active.

## Config

Add a `[recovery]` table to `src/cyclopsctl/config.py` and commented defaults to `cyclopsctl.toml.example`. Unknown keys and wrong types fail config load, matching `[verification]` and `[memory]`.

```toml
[recovery]
# Run a bounded diagnostic/repair agent on loops and recoverable errors.
enabled = true
# Reopens or repeated non-advancing attempts before invoking recovery.
loop_threshold = 3
# Maximum recovery agent runs for the same incident (task+error, loop pair, or gate).
max_attempts_per_incident = 2
# Maximum recovery agent runs across one cyclopsctl invocation.
max_attempts_per_run = 6
# Hard safety cap on total loop iterations: max(tasks * factor, tasks + 20).
max_total_attempts_factor = 4
# Blank uses the Grok standard preset. Explicit model id is validated like [audit].
model = ""
# Wall-clock timeout in seconds for one recovery agent run.
timeout_seconds = 900
```

Validation rules:
- `enabled`: strict bool (default `true`).
- `loop_threshold`: int `1..10` (default `3`).
- `max_attempts_per_incident`: int `1..5` (default `2`).
- `max_attempts_per_run`: int `1..20` (default `6`).
- `max_total_attempts_factor`: int `2..20` (default `4`).
- `model`: str (default `""`).
- `timeout_seconds`: int `>= 30` (default `900`).

Top-level TOML accepts `tasks` as an alias for `cycles`. Setting both `tasks` and `cycles` in the same file with different values raises `ConfigError`. On the CLI (`run` and `launch`), `--tasks N` is primary and `--cycles N` is an alias; passing both with different values exits 2 with a clear usage error. Add `--no-recovery` to `run` and `launch` (forwarded to `run`).

## Part 1: Reopen fix

Changes in `src/cyclopsctl/loop.py` and `src/cyclopsctl/task_commit.py`:

1. **Delete caller baseline on reopen.** In `_reopen_breach_owners`, delete the caller task's commit baseline (`delete_commit_baseline`) before setting the caller back to `pending`, so the caller captures a fresh baseline when it next runs.
2. **Track uncommitted completions in the run.** Record a `set[int]` of task IDs whose latest completion in this run skipped git commit (for example red suite under `on_failure = "continue"`). In `_repair_path_breach_or_abort`, if every candidate owner in `owned` is in that uncommitted set, do **not** reopen that owner; escalate directly to the loop/recovery path as incident `reopen_uncommitted_owner`.
3. **Write and inject a reopen note.** When `_reopen_breach_owners` reopens owner `O` for caller `C` on paths `P`, write `.cyclopsctl/reopen-note/<sanitized-tag>/<O>.json` atomically containing `caller_task_id`, `caller_title`, `breach_paths`, and a capped `git diff --stat` (max 4,000 chars) of those paths. Before `_run_implementation_phase` sends the prompt for task `O`, if a reopen note exists, append a `## Reopen context` section naming `C`, `P`, and the diffstat, and telling the agent to incorporate or cleanly resolve what task `C` needed in those files. Delete the note file once task `O` finishes implementation (or on recovery reset).

## Part 2: Task-based budget and operator language

Changes in `src/cyclopsctl/loop.py`, `src/cyclopsctl/cli.py`, `src/cyclopsctl/launcher.py`, `src/cyclopsctl/desk_tui.py`, and `src/cyclopsctl/tui.py`:

1. **Distinct-task budget.** In `_run_cycle_loop`:
   - Maintain `completed_task_ids_this_run: set[int]`, `reopen_attempts: int`, `recovery_attempts: int`, and `total_attempts: int`.
   - Decrement `tasks_remaining` **only** when a task transitions to `done` (local verified completion, allowed `on_failure = "continue"` completion, parallel landed completion, or cloud `finished`) and its ID was not already in `completed_task_ids_this_run`.
   - Never decrement `tasks_remaining` for `verification_result == "reopened"`, a re-run of an already-completed task ID, a held cloud task, or a recovery agent run.
   - Enforce `max_total_attempts = max(config.cycles * config.recovery.max_total_attempts_factor, config.cycles + 20)`. If `total_attempts >= max_total_attempts`, stop cleanly with exit code 2 (`RunLoopResult.phase_stop = "attempt_limit"`) and print the reason to stderr.
   - `RunLoopResult` gains `completed_tasks: int`, `reopen_attempts: int`, and `recovery_attempts: int`. Keep `completed_cycles` equal to `completed_tasks` for callers/tests that read it.
2. **Operator language.**
   - `launcher.py`: prompt `"How many tasks to complete"` (and scaffold/scored-loop variants: `"How many scaffold tasks to complete..."`), confirmation `"Start N task(s)..."`.
   - `desk_tui.py`: `_prompt_cycles` prompt `"Tasks (positive integer or all) [all]: "`, display `"{n} tasks"` instead of `"{n} cycles"`.
   - `cli.py`: `--tasks` primary help (`--cycles` alias), end-of-run summary:
     - `Completed N task(s) at <root>.` (and `Task queue empty (...). Completed N task(s) in this run at <root>.`).
     - Append ` ({reopen_attempts} reopen(s), {recovery_attempts} recovery attempt(s))` when either count is non-zero.
   - `tui.py`: summary table adds `reopened` styling (`[yellow]reopened[/yellow]`) and `recovered` styling (`[cyan]recovered[/cyan]`).

## Part 3: Loop detection and bounded error recovery

New module `src/cyclopsctl/recovery.py` and prompt template `src/cyclopsctl/templates/recovery-prompt.md`.

### Loop detector

`LoopGuard` (pure, in `recovery.py`) tracks within one `run_cycles` call:
- `task_non_advance[task_id]`: consecutive or cumulative non-completing turns (`reopened`, failed verify/commit retry, re-run without new progress) for `task_id`.
- `pair_reopens[(caller_id, owner_id)]`: count of reopens between the same pair.

When `pair_reopens[(caller_id, owner_id)] >= config.recovery.loop_threshold` or `task_non_advance[task_id] >= config.recovery.loop_threshold`:
- Do **not** perform another reopen or retry.
- Trigger `run_recovery(...)` with `kind = "loop_detected"` and incident key `f"loop:{caller_id}:{owner_id}"` (or `f"loop:task:{task_id}"`).

### Error-code triage

| Exit code | Failure class | Recovery eligible? | Action on `"resolved"` / `"widen_paths"` |
|---|---|---|---|
| **1** | `PathBreachError`, `TaskCommitError`, `DirtyMainCheckoutError`, `ParallelWorktreeError`, `ParallelBatchIncompleteError` | Yes | Refresh baseline / widen `paths` if requested; retry the task turn. |
| **1** | Startup / config / CLI usage / missing API key / `ParseCancelled` | No | Exit 1 immediately. |
| **2** | `VerificationFailedError`, `HandoverVerificationError`, `HandoverAlignmentError`, `ImplementationHandoverViolationError`, `AiContextVerificationError`, `TaskQueueBlockedError`, non-startup `AgentRunError` (after existing transient retries), `reopen_uncommitted_owner`, `_MAX_PHASE_STEPS_PER_RUN` | Yes | Refresh baseline / handover alignment as needed; retry the current step. |
| **3** | Human phase gate waiting (`waiting`) | No | Exit 3 immediately. |
| **4** | Mechanical phase gate failed (`failed`) | Yes (before applying failure brake) | Run recovery with the failing gate log and command; re-run the mechanical gate once. If it passes, clear the gate and continue; if it still fails, apply the failure brake and exit 4. |
| **5** | Stuck phase after `stuckReplans` cap | Yes (1 final diagnostic triage unless cap spent) | If `"resolved"` or `"widen_paths"` unblocks a task, continue; otherwise exit 5 with diagnosis. |
| **6** | Cloud tasks held | No | Exit 6 immediately. |
| **130** | `RunInterruptedError` (Ctrl+C / desk stop) | No | Exit 130 immediately. |

### Recovery agent contract

`run_recovery(...)` in `src/cyclopsctl/recovery.py`:

1. Checks `config.recovery.enabled`, `incident_attempts[incident_key] < max_attempts_per_incident`, and `run_attempts < max_attempts_per_run`. If disabled or capped, returns `RecoveryResult(action="capped", ...)` with no agent call.
2. Builds a diagnostic packet in Python:
   - Failure kind, exit code, incident key, and error text.
   - Affected task record(s): `id`, `title`, `status`, `dependencies`, `paths`.
   - Recent loop history (reopen pairs, attempt counts).
   - `git status --porcelain` and `git diff --stat` (capped at 4,000 chars each).
   - Last 120 lines of the latest failing verification or gate log (when present).
   - Last 20 lines of `.cyclopsctl/logs/path-repair.jsonl` and `.cyclopsctl/logs/failure-recovery.jsonl` (when present).
3. Renders `src/cyclopsctl/templates/recovery-prompt.md` and starts one fresh local agent via `create_local_agent` (`setting_sources=[]`, model from `[recovery] model` or Grok standard preset, timeout `config.recovery.timeout_seconds`, respecting `stop_requested` for Ctrl+C).
4. Guards `.cyclopsctl/phases/` with `capture_phase_files_snapshot` / `guard_phase_files_after_agent_activity` (same as normal cycles) and forbids direct edits to `.cyclopsctl/tasks/tasks.json` (snapshot bytes before/after; restore on unauthorized edit).
5. Parses the agent's final JSON object with `extract_json_text` (one repair message if malformed):

```json
{
  "action": "resolved",
  "diagnosis": "Task 9 imports helper from src/foo.py owned by Task 4; added export and fixed test_foo.",
  "add_paths": ["src/foo.py"],
  "target_task_id": 9
}
```

- `action` must be `"resolved"`, `"widen_paths"`, or `"halt"`.
- `diagnosis` must be a non-empty string (1 to 500 chars).
- For `"widen_paths"` (or `"resolved"` with non-empty `add_paths`): Python validates every entry with `validate_normalize_path_entry` from `src/cyclopsctl/tasks/paths.py`, rejects any forbidden path (`.env`, `.cyclopsctl`, handover files), and appends the new paths to `target_task_id` in `tasks.json` under `task_store_lock`, then deletes that task's commit baseline so the widened allowlist takes effect cleanly.
- For `"halt"`: logs the diagnosis, prints `cyclopsctl recovery halted: <diagnosis>` to stderr, and lets the caller exit with the original exit code without further retries.
- Records one JSON line per recovery attempt in `.cyclopsctl/logs/recovery.jsonl` (`time`, `tag`, `incident_key`, `kind`, `exit_code`, `action`, `diagnosis`, `add_paths`, `target_task_id`, `agent_id`, `run_id`) and one runtime fact via `record_runtime_fact`.

## Files

| File | Role |
|---|---|
| `src/cyclopsctl/recovery.py` | `LoopGuard`, `RecoveryConfig`, `RecoveryResult`, diagnostic packet builder, `run_recovery`, `widen_task_paths`, `recovery.jsonl` logger |
| `src/cyclopsctl/templates/recovery-prompt.md` | Prompt for the diagnostic/repair recovery agent |
| `src/cyclopsctl/config.py` | `RecoveryConfig`, `parse_recovery_config`, `tasks` alias for `cycles`, `--no-recovery` |
| `src/cyclopsctl/loop.py` | Reopen baseline delete, reopen note write/inject, uncommitted-owner guard, distinct-task budget, `LoopGuard`, error/gate recovery hooks |
| `src/cyclopsctl/phases/evaluate.py` | Optional pre-brake mechanical gate retry hook for exit-4 recovery |
| `src/cyclopsctl/cli.py` | `--tasks` primary + `--cycles` alias, `--no-recovery`, updated completion banner |
| `src/cyclopsctl/launcher.py` | Task-based interactive prompts and confirmation wording |
| `src/cyclopsctl/desk_tui.py` | Task-based add-row prompt and manual-run label |
| `src/cyclopsctl/tui.py` | `reopened` and `recovered` styles in summary table |
| `cyclopsctl.toml.example` | Commented `[recovery]` section |

## Tests

Pytest only, with fake agents and temporary git repos (no live SDK calls):

- **Reopen baseline fix:** Task 9 breaches a file owned by done Task 4, Task 4 finishes with verification red (`on_failure = "continue"`, uncommitted), and Task 9's baseline was deleted on reopen so it does not loop on a stale baseline; attempting to reopen an uncommitted owner escalates directly to recovery instead of reopening.
- **Reopen context:** Reopened owner's implementation prompt includes `## Reopen context` naming the caller task, breached paths, and diffstat, and the sidecar note is deleted after the owner runs.
- **Distinct-task budget:** Requesting `--tasks 2` where task 2 triggers one reopen still completes both distinct tasks (2 completed, 1 reopen logged) instead of stopping at 1 completed task. Re-running a reopened task does not double-count. `max_total_attempts` stops an unbounded mock loop with exit 2.
- **CLI & config aliases:** `--tasks 5`, `--cycles 5`, and TOML `tasks = 5` / `cycles = 5` all resolve identically; conflicting `--tasks 5 --cycles 3` fails cleanly; `[recovery]` rejects unknown keys and out-of-range values.
- **Loop detection:** 3 bounces between `(9, 4)` triggers `run_recovery` with `kind = "loop_detected"` instead of a 4th reopen.
- **Recovery actions:** `"widen_paths"` validates entries via `validate_normalize_path_entry`, updates `tasks.json` under lock, rejects `.env`/`.cyclopsctl`, deletes the stale baseline, and lets the next turn succeed; `"halt"` prints the diagnosis and exits with the original code; unauthorized edits to `tasks.json` or `.cyclopsctl/phases/` by the recovery agent are restored.
- **Error-code triage:** Recoverable exit 1 (`TaskCommitError`), exit 2 (`VerificationFailedError`, `HandoverVerificationError`), and exit 4 (mechanical gate failure) invoke `run_recovery` up to `max_attempts_per_incident` and resume when resolved; exit 3 (human gate), exit 6 (cloud hold), exit 130 (interrupt), and `--no-recovery` never invoke `run_recovery`.
- **Caps & logging:** Exceeding `max_attempts_per_incident` or `max_attempts_per_run` stops cleanly with the original exit code and writes `.cyclopsctl/logs/recovery.jsonl`.

## Acceptance

- `python -m pytest` passes with zero regressions across existing loop, phase-gate, parallel, desk, launcher, and CLI tests.
- Running `cyclopsctl launch` interactively asks how many **tasks** to complete and confirms in tasks; `cyclopsctl run --tasks N` and `--cycles N` both work; the final summary reports distinct tasks completed separately from reopens and recovery attempts.
- A simulated Task 9 ↔ Task 4 path-breach loop breaks at 3 bounces, runs the recovery agent, logs to `.cyclopsctl/logs/recovery.jsonl`, and either finishes both tasks or exits with a concrete root-cause diagnosis — never burning 50 cycles on two tasks.
