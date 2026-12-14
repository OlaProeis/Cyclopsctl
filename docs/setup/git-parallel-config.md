# Git commit and parallel agent TOML configuration

Optional `[git]` and `[parallel]` sections in `cyclopsctl.toml` control **per-task commits** on the main checkout and **worktree parallel batches** for local tasks (`docs/archive/prd-parallel.md`).

## `[git]`

| Key | Default | Purpose |
|-----|---------|---------|
| `commit_per_task` | `true` | When `false`, cyclopsctl will not create a git commit after each finished local task |
| `require_clean_start` | `false` | When `true`, `cyclopsctl run` prints tracked dirty source paths and exits 1 before an agent starts. Default logs a one-line count warning. See `docs/runtime/run-startup-guards.md`. |

When `true`, after verification and the update phase cyclopsctl stages only that task's allowed `paths` and creates one commit on the main checkout, then marks the task `done` and advances the handover when the commit is allowed. A lockfile of a listed manifest is allowed (any `Cargo.toml` allows the repo-root `Cargo.lock`). Any other path outside the allowlist gets one repair before verification (`docs/tasks/path-breach-repair.md`). A path this task introduced is then restored and the cycle continues. Implement and update agents are still told not to run `git commit`. Missing git `user.name` / `user.email`, nothing to stage, or a red suite with `on_failure = continue` skips the commit without failing the run. A path that was already dirty when the task started, or a failed `git commit`, exits **1** and leaves the task `in-progress`. Reopening a done dependency continues the run.

This is separate from the **cloud publish** commit: before a `needsRepo` cloud agent, cyclopsctl still commits and pushes outstanding project files on its own schedule; turning off `commit_per_task` does not change that.

`parse_git_config()` in `config.py` merges optional CLI overrides with the `[git]` table. `GitConfig` is exposed on `CyclopsctlConfig.git`. Unknown keys or non-boolean `commit_per_task` / `require_clean_start` values raise `ConfigError`.

## `[parallel]`

| Key | Default | Purpose |
|-----|---------|---------|
| `max_agents` | `1` | Upper bound on concurrent local implement agents per run |

`parse_parallel_config()` in `config.py` merges optional CLI overrides with the `[parallel]` table. `ParallelConfig` is exposed on `CyclopsctlConfig.parallel`.

Config load accepts **`max_agents` `1`, `2`, or `3`** (default `1`). Any other integer (`0`, `4`, …) raises `ConfigError`. Non-integer values and unknown `[parallel]` keys also fail config load.

With `2` or `3`, `plan_local_batch` in `parallel_schedule.py` (called from `run_cycles`) groups the selected anchor with pending local tasks whose path lists do not overlap, capped by `min(max_agents, cycles remaining)`. Each member is marked `in-progress` before any agent starts. Implementation agents run in isolated git worktrees; verification (including the single ordinary flake retry), update, per-task commit, worktree removal, and handover writes run **serially on the main checkout**.

## Wiring

| Consumer | Role |
|----------|------|
| `build_run_config` / `load_run_config` | Loads `GitConfig` and `ParallelConfig` onto `CyclopsctlConfig` |
| `loop.py` | Commit baseline, path-breach checks, per-task commit, batch planning, parallel landing |
| `parallel_schedule.py` | Batch pairing, worktree verification, serial main-bookkeeping |

## Tests

`tests/test_config.py` — defaults without sections, `commit_per_task = false`, `require_clean_start` default/override and invalid types, `max_agents` accepts `2` and `3`, rejects `0`/`4`/non-integer, unknown keys, and TOML merge via `load_run_config`.

`cyclopsctl.toml.example` includes commented `# [git]` and `# [parallel]` blocks. Overview table and short sections also live in `docs/setup/cli-configuration.md`.