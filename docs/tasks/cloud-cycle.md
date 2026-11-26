# Cloud cycle in the run loop

When the selected task's stored `executor` is `cloud`, `loop.py` runs `run_cloud_cycle` instead of the local implement → update → verify cycle. Dry-run still uses the local dry-run path and prints cloud precondition lines via `_report_cloud_dry_run` (`docs/runtime/dry-run-cloud.md`).

## Cycle

`run_cloud_cycle(ctx, task)` marks the task `in-progress`, logs a cycle start, and calls `execute_cloud_task`. The SDK is `ctx.cloud_sdk` when tests inject one. Otherwise `CloudSdk.real` uses the SDK default client. When `[cloud]` is not enabled, no bridge `Client` is constructed; `execute_cloud_task` returns `PreconditionFailure` before any SDK call.

A `finished` outcome:

1. Writes `result_text` with `write_result` to the task `resultPath`, or `default_result_path(tag, id)` when that field is absent.
2. Sets the task `done` and resets a phase stuck-replan counter when the task has a phase.
3. Records a runtime fact: `task <id> (<title>) completed by cloud agent; result at <resultPath>`, plus `; pushed branch <name>` when the outcome has a branch.
4. Rewrites `current-handover-prompt.md` from `tasks next`, excluding the finished id (same helper path as the update-phase bookkeeping handover).

The cycle starts no local agent, runs no update phase, and does not run the `[verification]` command. It still counts as one `--cycles` step. Result text is stored as-is, including text that mentions failing tests.

## Interrupt

Ctrl+C or cooperative `stop_requested` during cloud polling raises `RunInterruptedError` (`phase="cloud"`, exit 130). The task stays `in-progress`, the attempt record stays open, and the remote run is not cancelled. See `cloud-poll-interrupt.md`.

## Failures

`PreconditionFailure` and `CloudOutcome(kind="remote_failure")` are returned from `run_cloud_cycle` unchanged, then the run loop applies a **hold** (`HeldTask`, `resume_exclude`, status back to `pending`). See `cloud-hold.md`. The latest failure is also stored on `RunLoopResult.cloud_outcome`. If nothing else is eligible afterward, the run exits 6 (`cloud-held-exit.md`).

`run_cycles` accepts `cloud_sdk`, `cloud_clock`, and `cloud_sleep` so tests can script `CloudSdk` and the poll clock. Tests live in `tests/test_cloud_cycle.py`.

## Observability

Cloud cycles are recorded like local cycles for crash recovery, the Rich dashboard, JSONL cycle logs, and the plain post-run summary.

| Surface | Behavior |
|---------|----------|
| `RunStateTracker` | Phase stays `cloud` for the attempt (`cloud cycle started`, formatted `running (Ns)` activity lines, then `cloud <outcome>` with remote `run_id` / `agent_id` when known). Wired via `CloudCycleContext.state_tracker` from the run loop. |
| Rich dashboard | `log_cycle_start` with `model_id="cloud"` sets dashboard phase `cloud` and replaces the local step list with Cloud preconditions, Cloud agent, and Write result. Before the SDK call, `list_precondition_checks` fills a **Cloud checks** list and yellow warning lines for every failure (so a disabled executor still shows whether origin, the working tree, and `HEAD` are ready). Activity lines: `started`, `running (<elapsed>s)` while polling, then `finished` or `held · <reason>; <advice>`. `log_cycle` marks phase `complete` and stores the remote run id. |
| Cycle log / summary | One `cycle_complete` JSONL record per cloud attempt with `model_id="cloud"`, `impl_run_id=<remote run id>`, empty update fields, and `verification_result` `cloud` or the failure kind. `CycleOutcome.verification_detail` carries the hold reason. The summary Verification cell and a stderr repeat under the table use that text. `CycleOutcome.model_id` is `cloud` so `format_plain_summary` shows model and run id columns. |

Constant `CLOUD_CYCLE_MODEL_ID` in `loop.py` is the literal `"cloud"` (not the remote Cursor model name from `[cloud]` config).

Optional `[run] git_summary` still captures a diff after a cloud cycle when enabled.

## Tests (observability)

- `tests/test_run_observability.py` — tracker phases, JSONL `cycle_complete`, post-run summary
- `tests/test_tui.py` — Rich activity lines and dashboard phase for `run_cloud_cycle`
