# Per-task implementation prompts for parallel worktree agents

Each member of a multi-task batch (anchor and partners) must receive its **own** implementation prompt. Partners must not read the on-disk `current-handover-prompt.md`, which still names the anchor until landing advances bookkeeping on the main checkout.

## API (`parallel_schedule.py`)

| Function | Role |
|----------|------|
| `render_parallel_worktree_handover` | In-memory handover for one task id: same sections as `write_next_handover` via `render_synced_handover` (details, test strategy, test budget, cloud deps, complexity from main), with `## Environment` showing the **worktree** root. Inserts `## Parallel worktree` before `## Current Task:`. |
| `compose_parallel_worktree_implementation_prompt` | Wraps that body with `compose_agent_prompt` (ai-context + task-scoped facts loaded from the **main** checkout). Resolves and stores that member's topic ids first; see `parallel-member-topics.md`. |

Task metadata and facts always come from `main_project_root`. The agent’s cwd is `worktree_root`.

## Parallel worktree rules block

The injected section lists the task’s `paths` and tells the agent to:

- edit only those paths
- not edit `.cyclopsctl/`
- not commit
- ignore on-disk `current-handover-prompt.md` on main when it names a different task
- not create or modify the task store
- not run `cyclopsctl memory add` or `cyclopsctl tasks set-status`

## Loop wiring

`loop._run_parallel_worktree_batch` calls `compose_parallel_worktree_implementation_prompt` for each member of a batch of two or more. Verification of those worktrees is described in `parallel-worktree-verification.md`. Landing and the update phase on main are still later.

## Tests

`tests/test_parallel_schedule.py::test_parallel_agents_receive_per_task_compose_prompts` — anchor and partner prompts include the correct task id, path list, commit/handover-ignore lines, and worktree root; the partner body is not the on-disk anchor handover.