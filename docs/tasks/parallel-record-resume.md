# Resume one parallel record

The next run treats an in-progress task that already has a parallel record as a batch of one and continues from the phase already stored on that record. `loop` calls `resume_parallel_record` (`parallel_schedule.py`) before `plan_local_batch`. A return of `none` or `main` falls through to the normal cycle; any other kind consumes one `--cycles` slot and returns to selection, so phase gates and replans still run between batches, including after a park. A parked task stays `in-progress` and is a batch of one, so it blocks only itself.

## Classification

`prepare_parallel_resume` reads `.cyclopsctl/parallel/<tag>/<id>.json` only when the task status is `in-progress`.

| Record | Next step |
|--------|-----------|
| `implementing`, or `parked` with `reason` `breach` | Keep the worktree and the original `baselineCommit`, set the phase back to `implementing`, start one implementation agent there (`implement`). |
| `ready-to-land` | Do not start an agent. Continue at `land_ready_worktrees` (`apply`). |
| `parked` with `reason` `conflict` | Do not start an agent and do not create another worktree. Flip the record to `ready-to-land` and retry apply once (`conflict`). A second conflict parks again with `conflictPaths`, logs `Task <id>: apply conflict:` once, and raises `ParallelBatchIncompleteError` (exit 1). The same run does not retry again. |
| Worktree directory missing | Delete the record and return `main`. The loop then runs a normal implementation on the main checkout. |

`implement` goes through `run_parallel_worktree_batch` for that single id, then landing and `finish_landed_tasks` on main. `apply` and `conflict` skip the agent and call landing directly. Parallel cloud tasks and a second bridge are out of scope.

## Tests

`tests/test_parallel_schedule.py` — a ready-to-land resume applies without an agent; a breach resume starts one agent in the existing worktree and keeps `baselineCommit`; a conflict resume retries apply once and exits 1 if it conflicts again; a removed worktree deletes the record and calls the main-checkout path.
