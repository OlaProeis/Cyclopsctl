# Changelog

Newest entries first. The update phase appends one entry per completed task.

## Unreleased

### Task 7 — Add optional attempt integer to task store and tasks show
- Task records may include optional `attempt` (integer `>= 1`) with store validation on load/save; plain `cyclopsctl tasks show` prints `attempt: <n>` when set. Documented in `docs/tasks/task-attempt-field.md`.

### Task 6 — Create objectives.json atomic store with schema validation
- Added `iteration_objectives.py`: version-1 `.cyclopsctl/tasks/objectives.json` with atomic load/save under the task-store lock, strict objective/measurement/best validation, and a missing file meaning no objective. Documented in `docs/tasks/iteration-objectives.md`.

### Task 5 — Wire --iterate and --no-iterate on launch, init, and bootstrap
- Added a mutually exclusive `--iterate` / `--no-iterate` group on `launch`, `init`, and `bootstrap` and threaded `allow_iteration` through launcher, bootstrap, and project setup into `resolve_prd_capabilities` (`--yes` unchanged). Documented in `docs/cli/iteration-capability-flags.md`.

### Task 4 — Implement iteration capability prompt and three-clause stderr line
- `resolve_prd_capabilities` now takes `allow_iteration`, asks the scored-loop question (default no, stored hash reuse, non-TTY names `--iterate` / `--no-iterate`), and prints `PRD capabilities: phases …, cloud …, iteration …`. Documented in `docs/tasks/iteration-capability-prompt.md`.

### Task 3 — Persist allow_iteration on CapabilityChoice load and save
- `CapabilityChoice` and `capability-choices.json` tag entries now include `allowIteration`; legacy files without the key load as false, and save always writes it. Documented in `docs/tasks/capability-choices.md`.

### Task 2 — Extend scan_prd_text with iteration heading and keyword patterns
- `PrdCapabilityScan` and `scan_prd_text` now expose `iteration` / `iteration_evidence` using the iteration-phase regex list on fence-stripped PRD text; operator prompts and persistence unchanged until later tasks.

### Task 1 — Add IterationConfig and parse [iteration] in cyclopsctl.toml
- Added `iteration_config.py` with `IterationConfig`, strict `[iteration]` parsing, and `CyclopsctlConfig.iteration`; documented in `docs/setup/iteration-config.md` and `cyclopsctl.toml.example`. Default model uses a local `"auto"` constant so config load does not import `tasks.models` / `cursor_sdk` at import time.

### Path breaches on shared workspace files
- A lockfile is allowed when the task already lists the manifest that owns it. Any `Cargo.toml`, including a member manifest, allows the repo-root `Cargo.lock` only. `package.json`, `pyproject.toml`, `requirements.txt`, `Pipfile`, `go.mod`, `composer.json`, and `Gemfile` allow the sibling lockfile that tool rewrites. A source-only task still breaches on an unrelated lockfile.
- Commit baselines use the resolved tag (`cyclopsctl.toml` tag, otherwise the queue's current tag). A radar task 1 and a master task 1 no longer share `.cyclopsctl/commit-baseline/master/1.txt`.
- After implementation, one repair asks the same agent to move any other extra path back into the task's `paths`. A file owned by a done dependency of this task is not edited there: that dependency is set back to `in-progress`, the current task returns to `pending`, and the next cycle resumes the owner. A breach that remains, or a new breach at the commit check, still exits 1 and leaves the task in progress. Each attempt is one line in `.cyclopsctl/logs/path-repair.jsonl` (`repaired`, `reopened`, or `aborted`). Worktree batches still park on breach and do not repair.
- The parse prompt tells the model to list the lockfile a manifest rewrite will touch. The handover lists the task's `paths` and this rule.

### Task 26 — Document parse warnings, task commits, flake retry, and parallel batches
- Operator docs now align README, `cli-configuration.md`, `git-parallel-config.md`, and both Cyclopsctl SKILL copies with wired `commit_per_task`, parse-warning acceptance, flake retry, and `max_agents` 2–3; added `docs/guides/parallel-git-operator-surfaces.md` and lightweight content tests in `test_readme_docs.py` and `test_cyclopsctl_toml_example.py`.

### Task 25 — Cancel active parallel agents on interrupt
- During a multi-task batch, Ctrl+C polls `stop_requested`, cancels every parallel agent, leaves worktrees and `implementing` records in place, skips landing and commit, and raises `RunInterruptedError` (exit 130).

### Task 24 — Resume one parallel record on the next run
- An in-progress task with a parallel record continues as a batch of one: breach or implementing reuses the worktree and baseline, ready-to-land applies with no new agent, a conflict retries apply once and exits 1 if it conflicts again, and a deleted worktree drops the record so the cycle runs on the main checkout.

### Task 23 — Update, commit, and clear ready tasks on the main checkout
- After a parallel batch lands, each ready task gets the update phase and its own commit on main (pre-apply baseline; skipped red-task dirt is not staged by the next task). An allowed finish marks the task done, advances the handover, removes the worktree, and deletes the parallel record and baseline; a parked sibling or a failed commit still lets the others finish, then the run exits 1.

### Task 22 — Apply a ready worktree diff onto the main checkout
- After a parallel batch finishes verification, ready tasks are applied onto main in task-id order (tracked `git apply` plus untracked copies, limited to task paths and excluding the commit denylist). A conflict restores those paths to `HEAD`, parks the record with `conflictPaths`, and continues with the other tasks; update and commit are still later.

### Task 21 — Park a worktree whose diff leaves its path list
- Before parallel verification, each worktree is diffed from `baselineCommit`; changes outside the task `paths` (including bookkeeping files) park the record with `reason` `breach`, leave the task in progress, and skip verify while other batch members continue.

### Task 20 — Verify worktree agents one at a time on the shared bridge
- A batch of two or more starts implementation agents together, then verifies each finished worktree alone (worktree cwd and `PYTHONPATH`, logs under the main checkout). A pass sets the parallel record to `ready-to-land` without update or commit; `on_failure = stop` cancels the other agents, leaves records `implementing` and tasks in progress, and raises `VerificationFailedError`.

### Task 19 — Compose a per-task implementation prompt for each worktree agent
- Added `render_parallel_worktree_handover` and `compose_parallel_worktree_implementation_prompt` in `parallel_schedule.py` so each batch member gets an in-memory handover (paths, no-commit rules, ignore on-disk anchor handover) plus ai-context and facts from main; `tests/test_parallel_schedule.py` covers anchor and partner bodies.

### Task 18 — Create one detached worktree and parallel record per batch member
- `ensure_parallel_worktrees_for_batch` adds sibling `git worktree add --detach` trees, reuses existing worktrees, refuses paths inside a foreign repo (`ParallelWorktreeError`), and writes `.cyclopsctl/parallel/<tag>/<task-id>.json` with phase `implementing`.

### Task 17 — Refuse a multi-task batch on a dirty main checkout
- Before in-progress marks or worktrees, a batch of two or more calls `ensure_clean_main_for_multi_task_batch` (`porcelain_paths_outside_denylist`, same denylist as per-task commits) and exits **1** with one stderr line listing dirty paths; batches of one skip the check.

### Task 16 — Select a non-overlapping batch of local tasks
- Added `plan_local_batch` (`parallel_schedule.py`), called from `run_cycles`, to pair the anchor with pending local tasks whose paths do not overlap, capped by `max_agents` and remaining `--cycles`, and to mark every member in progress before an agent starts.

### Task 15 — Allow max_agents 2 and 3 after the bridge spike
- `parse_parallel_config()` accepts `max_agents` `1`, `2`, or `3`; other integers and non-integers still raise `ConfigError`. Default stays `1`. `cyclopsctl.toml.example` and `tests/test_config.py` updated.

### Task 14 — Spike two local agents on the one SDK bridge
- Added `parallel_spike.py` with `run_parallel_agent_spike`, one `managed_sdk_bridge`, two outside-checkout cwds, checkout fingerprint guard, and `python -m cyclopsctl.parallel_spike` for manual acceptance; `tests/test_parallel_spike.py`.

### Task 13 — Skip or hold the task commit when git or verification cannot finish it
- A local `commit_per_task` cycle skips the commit and still finishes when git identity is missing, nothing is left to stage, verification is still red with `on_failure = continue`, or the project is not a repo. A failed `git commit` exits 1, keeps the baseline, and leaves the task in progress so a later run can commit the same file.

### Task 12 — Commit a verified local task after the update phase
- When `commit_per_task` is true, a local cycle checks path breaches before verification and again after the update phase, then commits only the planner's paths. The task is marked done and the handover advances only after an allowed commit; a breach exits 1 and leaves the task in progress.

### Task 11 — Record a reusable git baseline before implementation
- Added `ensure_commit_baseline` and a local-cycle hook in `loop.py` that writes or reuses `.cyclopsctl/commit-baseline/<tag>/<task-id>.txt` from `git status --porcelain --untracked-files=all`; non-repos log once and set `skip_commit` (tag defaults to `master` when unset).

### Task 10 — Plan which paths a local task may stage
- Added `plan_task_commit` in `task_commit.py` to choose stage paths and breaches from two porcelain snapshots, plus a 72-character `task <id>: <title>` subject and `Cyclopsctl-Task` trailer. No git calls.

### Task 9 — Tell update prompts that cyclopsctl owns status and commits
- All three update-handover templates forbid `cyclopsctl tasks set-status` and `git commit`; workflow refresh treats instructing set-status as stale; `workflow-ai-context.md` forbids commits in implementation; `tests/test_update_prompt_ownership.py`. Verify fix: test session exports `src` on `PYTHONPATH` for subprocess tests.

### Task 8 — Rerun a normal orchestrator verification failure once
- An ordinary non-zero verification exit is repeated once (`verify-cycle-N-flake.log`) before any fix agent; a pass skips the agent and records a flaky runtime fact. Timeout, interrupt, launch failure, and the post-fix re-run are not repeated.

### Task 7 — Add a pure path-overlap helper
- Added `paths_overlap`, `task_paths_overlap_any`, and `is_exclusive` to `tasks/paths.py` with normalization-aligned prefix rules; `tests/test_task_paths.py`.

### Task 6 — Load, save, and show optional task path lists
- `tasks/store.py` validates optional `paths` (list of strings) on load/save; plain `tasks show` prints non-empty path lists; `tests/test_task_store.py` covers round-trip and display.

### Task 5 — Restore the previous tag when a parse is declined
- Declining a vague parse rolls back `add_tag`/`use_tag` in `run_new_tag_pipeline`, prints `Parse cancelled; task store unchanged.`, and exits **1** without writing `last-parsed-prd.json`; bootstrap, init, launch, and desk setup propagate `ParseCancelled` instead of generic setup errors.

### Task 4 — Confirm vague parses and record accepted warnings
- Surviving parse warnings are printed and saved only after a TTY yes, or automatically when `--yes` is set or stdin is not a TTY; a decline raises `ParseCancelled`, and the accepted list is written to `.cyclopsctl/tasks/parse-warnings/<tag>.json`.

### Task 3 — Validate parse warnings and normalize task paths
- `parse_prd.py` validates top-level `warnings`, filters excerpts against PRD text without repair retry, and requires normalized repo-relative `paths` on parsed tasks via `tasks/paths.py` (`tests/test_parse_warnings.py`).

### Task 2 — Extend the parse-PRD prompt with warnings and paths
- Extended `parse-prd-prompt.md` with a `warnings` array schema, per-task `paths` rules, and content tests in `tests/test_parse_prd_prompt.py`; phase, cloud, and granularity guidance unchanged.

### Task 1 — Parse [git] and [parallel] with max_agents locked to 1
- Added `GitConfig.commit_per_task` and `ParallelConfig.max_agents` on `CyclopsctlConfig`, with strict TOML parsing and `max_agents` limited to `1` until parallel agents are enabled.

### 2026-11-27 — Update phase keeps the changelog and README

- The update phase appends one `CHANGELOG.md` entry after every completed task, including bug fixes, and edits `README.md` only when user-facing behavior or README-worthy information changed.
