# Cloud acceptance scenarios

`tests/test_cloud_acceptance.py` runs the cloud-executor acceptance queue with fakes only: no Cursor SDK, no local agent process, and no git binary.

## Fixture

`tests/fixtures/cloud_acceptance_queue/tasks.json` (tag `master`):

| Id | Kind | Notes |
|----|------|--------|
| 1, 2, 5 | local | No dependencies |
| 3 | cloud | Public web page in a browser; `needsRepo` false |
| 4 | local | Depends on 3 |
| 6 | cloud | Clean-machine test; `needsRepo` true; depends on 1–5 |

## Fakes

- Local cycles use the same `_FakeAgent` as the other acceptance tests. The update phase does not mark the task done; cyclopsctl reconciles status to `done`.
- `CloudSdk` returns scripted `finished` runs. `create_agent` is counted only on that SDK.
- `run_git` is injected into `execute_cloud_task` and `check_queue_capabilities`. It answers `origin`, porcelain status, `branch -r --contains`, `rev-parse`, and `add` / `commit` / `push`. A `dirty` flag toggles one non-`.cyclopsctl` status line until `commit`.
- `cloud_clock` / `cloud_sleep` advance a fake monotonic clock so polls do not wait.

## Scenarios

1. **Enabled, clean, pushed.** `run_cycles` with `--cycles 6` marks all six `done` and exits 0. Two `create_agent` calls (tasks 3 and 6). Task 4's implementation prompt contains `## Results from external agents` and `.cyclopsctl/cloud/results/master/3.md`.
2. **Not enabled.** `format_parse_outcome_lines` reports two cloud tasks and `[cloud] is not enabled`. The run marks 1, 2, and 5 `done`, calls `create_agent` zero times, and exits 6. Stdout names tasks 3 and 6.
3. **Enabled, dirty.** The run commits and pushes the outstanding project file, marks all six tasks `done`, exits 0, and calls `create_agent` twice (tasks 3 and 6). Stderr warns that cloud tasks commit and push to GitHub.

Exit 6 on these stops is `EXIT_CLOUD_TASKS_HELD` via `resolve_run_exit_code`. See `docs/tasks/cloud-held-exit.md` for when a hold ends the run even if later tasks are only dependency-blocked.
