# Run recovery diagnostic packet and path widening

Python-side context assembly and locked `tasks.json` updates for the run-recovery agent (`docs/archive/prd-run-recovery.md`). The agent runner is `docs/tasks/recovery-agent.md`. Loop hooks are a later task.

## Module

`src/cyclopsctl/recovery.py`

| API | Role |
|-----|------|
| `build_diagnostic_packet` | Bounded dict for the recovery prompt: failure metadata, affected tasks, loop history, capped git output, log tails |
| `widen_task_paths` | Validate `add_paths`, append unique entries to one task under `task_store_lock`, delete that task's commit baseline |

Loop detection and `recovery.jsonl` logging are documented in `docs/tasks/recovery-loop-guard.md`.

## `build_diagnostic_packet`

```text
build_diagnostic_packet(
    project_root,
    *,
    tag,
    kind,
    exit_code,
    incident_key,
    error_text,
    affected_task_ids,
    loop_guard=None,
    incident_attempts=None,
    failure_log_path=None,
    run_fn=None,
    git_timeout=15.0,
    failed_model_id=None,
    bridge_error_code=None,
) -> dict
```

Returns a JSON-serializable object with:

| Key | Content |
|-----|---------|
| `kind`, `exit_code`, `incident_key`, `error_text` | Failure triage inputs |
| `failed_model_id`, `bridge_error_code` | Optional top-level keys when the caller passes non-empty strings (omitted when `None` or empty) |
| `affected_tasks` | From `tasks.json`: `id`, `title`, `status`, `dependencies`, `paths` for each id in `affected_task_ids` |
| `loop_history` | `pair_reopens`, `task_non_advance` from `LoopGuard`; `incident_attempts` map |
| `git_status_porcelain`, `git_diff_stat` | `git status --porcelain` and `git diff --stat`, each capped at 4,000 characters (tail kept; truncation marker when clipped) |
| `failure_log_tail` | Last 120 lines of `failure_log_path` when the file exists, else the newest `.cyclopsctl/logs/verify-cycle-*.log` or `gate-*.log` by mtime |
| `path_repair_log_tail`, `failure_recovery_log_tail` | Last 20 lines of the respective JSONL logs when present |

Optional `run_fn` matches `git_summary.RunFn` for tests.

## `widen_task_paths`

```text
widen_task_paths(project_root, tag, target_task_id, add_paths) -> list[str]
```

1. Each entry is normalized with `validate_normalize_path_entry` from `tasks/paths.py` (rejects `.env`, `.cyclopsctl`, and similar roots).
2. Handover files (`current-handover-prompt.md`, `update-handover-prompt.md`, and `.bak` variants) are rejected even when they would pass path normalization.
3. Under `task_store_lock` on `tasks.json`, unique new paths are appended to the target task's `paths` list.
4. `delete_commit_baseline` runs for that task so the widened allowlist applies on the next turn.

Returns the list of paths actually added (empty when all entries were duplicates).

Raises `TaskStoreValidationError` or `TaskStoreNotFoundError` on invalid input or missing task.

## Tests

`tests/test_recovery.py` — truncation caps, git and log tails, optional `failed_model_id` / `bridge_error_code` in the packet, `run_recovery` forwarding into the prompt JSON, widen under lock with baseline removal, forbidden path rejection.