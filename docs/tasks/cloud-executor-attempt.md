# Cloud attempt start, poll, and outcome

`run_cloud_attempt` in `cloud_executor.py` runs one fresh cloud attempt. It does not change the task's status. `execute_cloud_task` reattaches an open record or calls this after preconditions (`cloud-executor-reattach.md`). The run loop calls this through `execute_cloud_task` (`cloud-cycle.md`). Operator interrupt during polling is `cloud-poll-interrupt.md`.

## Start

1. `CloudTaskRecord.new_attempt(commit)` is saved under `CloudPaths.record_path` before any SDK call. `commit` is `RepoInfo.head_sha` when the task has `needsRepo`.
2. `build_brief` / `write_brief` write `.cyclopsctl/cloud/briefs/<tag>/<id>.md`.
3. `create_agent(**build_create_kwargs(...))` runs through `call_with_retry`. The agent id is saved immediately.
4. `send(agent, brief)` runs through `call_with_retry`. The run id is saved immediately. A branch name on the send result (`branch`, `git_branch`, `branch_name`, or `pushed_branch`) is stored on the record.

A final SDK error on create or send returns `CloudOutcome(kind="remote_failure")` with `describe_sdk_error`. The record's `last_error` is set and `completed_at` stays empty. A create failure leaves `agent_id` empty. A blank `[cloud] model` still omits the `model` keyword.

`repository_cls` and `cloud_options_cls` are optional so tests can build create kwargs without importing `cursor_sdk`.

## Poll

`poll_run(record, record_path, sdk, cloud_config, *, started_at, clock, sleep, logger, on_activity, stop_requested=None)` is separate so reattach can resume the same deadline. `started_at` is the `clock` reading from the start of the attempt (the on-disk `started_at` stays an ISO timestamp). The retry deadline is `started_at + timeout_seconds`. Backoff defaults to `DEFAULT_RETRY_BACKOFF_SECONDS`.

Every `poll_seconds`, `get_run(run_id, {"runtime": "RUNTIME_CLOUD", "agentId": ...})` goes through `call_with_retry`. A cloud run looked up without that runtime is reported as not found. `finished`, `error`, `cancelled`, and `expired` are terminal. Any other status is running: the record is saved, `on_activity("running", elapsed)` fires, then the loop sleeps.

When `clock() - started_at >= timeout_seconds`, `cancel_run(run_id, agent_id=...)` is called once. A failed cancel is logged and ignored. The outcome is `remote_failure` with error `timed out after N s`.

## Outcomes

`CloudOutcome` fields: `kind` (`finished` or `remote_failure`), `result_text`, `run_id`, `agent_id`, `branch`, `error`.

| Run | Outcome | Record |
|-----|---------|--------|
| `finished` with a non-empty `result` (also `result_text` or `text`) | `finished` | `completed_at` set, `last_error` cleared, `status` `finished` |
| `finished` with an empty result | `remote_failure`, error `finished with an empty result` | `last_error` set, `completed_at` empty |
| `error`, `cancelled`, `expired` | `remote_failure`, error is the status name | `last_error` set, `status` is that name |
| Timeout | `remote_failure`, `timed out after N s` | `status` `timeout` |
| Final SDK error while polling | `remote_failure` with `describe_sdk_error` | `status` `error` |

The result file is not written here. Tests live in `tests/test_cloud_executor.py` with a scripted `CloudSdk` and a fake clock.
