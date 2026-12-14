# Park a worktree on path breach

Before orchestrator verification, each parallel worktree is checked against the commit it was created from. Only that task's `paths` may differ from that baseline, plus a companion lockfile when its manifest is in `paths` (same map as `local-task-stage-plan.md`, including repo-root `Cargo.lock` when any `Cargo.toml` is listed). Bookkeeping paths (`docs/`, `CHANGELOG.md`, `README.md`, `ai-context.md`) are **not** auto-allowed in the worktree unless they appear in `paths`. Handover files, a `.bak` beside those files, secrets, and `.cyclopsctl/` are reverted in the worktree and are not breaches. Any other change outside `paths` still parks the task. A new file beside a listed path is a breach. The main-checkout repair in `path-breach-repair.md` does not run inside a worktree.

## When it runs

Inside `run_parallel_worktree_batch`, after an implementation agent's `wait()` returns and inside the verification lock, **before** the pytest subprocess. `loop._run_parallel_worktree_batch` passes `task_paths_for` from the task store.

## Diff

| Piece | Role |
|-------|------|
| `baselineCommit` on `.cyclopsctl/parallel/<tag>/<id>.json` | Set when the worktree is first registered (`_write_parallel_record`); preserved on reuse |
| `worktree_paths_changed_since` | `git diff --name-only <baselineCommit>` plus `git ls-files --others --exclude-standard` in the worktree |
| `worktree_path_breaches` (`task_commit.py`) | Worktree-only allow rule: prefix match on `paths`, plus companion lockfiles (no main-checkout bookkeeping allowance) |

## On breach

- Stderr: `Task <id>: worktree path breach: <paths>`
- Parallel record: `phase` `parked`, `reason` `breach`, `breachPaths`
- Task stays `in-progress`; worktree is left in place; nothing is applied
- Verification is skipped for that member; other batch tasks continue

## Records (extended)

| Outcome | Parallel record |
|---------|-----------------|
| Path breach before verification | `parked`, `reason` `breach`, `breachPaths` |

See `parallel-worktree-verification.md` for pass / fail verification outcomes.

## Tests

`tests/test_parallel_schedule.py` — `CHANGELOG.md` edit in a worktree parks the task with `breach` while a partner verifies; edits confined to `paths` are not a breach and reach `ready-to-land`.