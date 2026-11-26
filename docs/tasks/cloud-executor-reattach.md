# Reattach an open cloud attempt

`execute_cloud_task` in `cloud_executor.py` is the entry that either continues an attempt with no outcome or starts a new one. It does not change task status. The run loop calls it from `run_cloud_cycle` (`cloud-cycle.md`). Interrupt during polling propagates as `KeyboardInterrupt`; see `cloud-poll-interrupt.md`.

## Order

1. **Not configured.** `CloudConfig.is_configured()` is false: return `PreconditionFailure` (`cloud executor is not enabled`). No SDK call.
2. **Open record.** `load_record(CloudPaths.record_path).is_open_attempt()` is true when the JSON has an `idempotency_key` and both `completed_at` and `last_error` are empty. Preconditions are skipped.
   - `run_id` set: `poll_run` on that id.
   - `agent_id` only: `resume_agent(agent_id)`, then `list_runs(agent_id)`. The last run that has an id is polled. An empty list re-reads `.cyclopsctl/cloud/briefs/<tag>/<id>.md` (rewritten with `build_brief` when the file is missing), `send`s it, and polls.
   - Neither id: `create_agent` with the recorded `idempotency_key` and, when `needsRepo`, the recorded `commit` (origin URL only; the dirty-tree check still does not run). Then send and poll, same as a fresh start.
3. **Gone.** Any error for which `classify_agent_gone` is true deletes the record file and falls through to step 4. Other SDK errors on this path become `remote_failure` on the existing record.
4. **Preconditions, then start.** `check_preconditions`, then `run_cloud_attempt` (a new key). A record whose last attempt already has `completed_at` or `last_error` is not open, so it takes this path.

## Deadline

The on-disk `started_at` is an ISO timestamp. Reattach maps its age onto the monotonic `clock` (`clock() - age`) and passes that into `poll_run` and `call_with_retry`. An attempt already past `timeout_seconds` is cancelled once when it has a `run_id` and returned as `remote_failure` with `timed out after N s`. A failed cancel is logged and does not change that outcome.

`run_cloud_attempt` still starts its own monotonic clock after writing a new record. Shared create/send/poll lives in `_launch_saved_attempt`. Reattach sets `reraise_gone` so a not-found during that create clears the record instead of storing `last_error`.

Tests: `tests/test_cloud_executor.py`.
