# Cloud executor fields in the tasks CLI

Operators inspect which tasks are marked for the Cursor cloud executor and why before starting a run. Display lives in `src/cyclopsctl/tasks/cli.py` and uses stored task fields validated by `docs/tasks/cloud-fields.md`.

## `cyclopsctl tasks list`

Rich (default) and `--plain-table` output add an **Executor** column **only when at least one task in the result set** has `executor` set. Queues with no cloud tasks keep the pre-cloud layout (no extra column).

| Row | Executor column |
|-----|------------------|
| `executor: "cloud"` | `cloud` |
| No executor | `—` (when the column is present) |

JSON `list` summaries are unchanged (`_summary_task_dict` does not add executor fields).

## `cyclopsctl tasks show`

Plain `show` (default format) prints extra lines **only when** `executor` is set on the task:

- `Executor: cloud`
- `Executor reason: <executorReason>`
- `Needs repo: yes` or `no` (from `needsRepo`, default `no`)
- `Result path: <path>` — stored `resultPath`, or `default_result_path(active_tag, task_id)` from `tasks/cloud_fields.py` when unset

Local tasks omit these lines entirely. JSON `show` still returns the full stored record via `_show_task_record` (including cloud fields when present).

## Wiring

`_task_show_detail` fills `TaskShowDetail.executor`, `executor_reason`, `needs_repo`, and `result_path` (`tasks/types.py`). `get_task_show_detail` and `run_show` pass the active tag so default result paths match the tag context.

List helpers: `_list_shows_executor_column`, `_executor_list_display`, `_task_executor`.

## Tests

`tests/test_tasks_cli.py` — mixed cloud/local list, unchanged plain list without cloud tasks, cloud and local `show` output (`pytest tests/test_tasks_cli.py -k cloud`).