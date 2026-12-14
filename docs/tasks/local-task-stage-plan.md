# Local task stage plan

`src/cyclopsctl/task_commit.py` decides which paths a local task may stage by comparing two `git status --porcelain` snapshots. `ensure_commit_baseline` (see `commit-baseline.md`) writes or reuses the baseline file before implementation; `plan_task_commit` does not call git and does not advance the handover.

## Inputs

| Input | Role |
|-------|------|
| Baseline porcelain | Tree state before the task's edits. |
| Current porcelain | Tree state when planning the commit. |
| Task `paths` | Optional allowlist. Missing or empty means every non-denied change may be staged. |
| `extra_allowed_paths` | Optional union with `task.paths` for allow checks only; denylist still applies first. See `verify-fix-extra-allowed-paths.md`. |
| `run_start_porcelain` | Optional `git status --porcelain` captured when the current run started. Out-of-allowlist paths whose signature already matched `run_start_porcelain` are ignored (neither staged nor breaches) when reusing an older task baseline. |
| Task id and title | Commit subject and trailer only. |

Paths are compared with forward slashes the same way `cloud_executor._porcelain_path` reads a porcelain line (destination side of a rename). Gitignored files never appear in porcelain, so they are neither staged nor breaches.

## What counts as a change

A path is a candidate when its porcelain signature `(XY status, forward-slash path)` differs from the baseline. That covers content changes, new files, deletions, and renames. A path that is already dirty with the same signature is not selected. When `paths` is non-empty, an out-of-allowlist path whose signature already matched `run_start_porcelain` is also skipped so edits made by the operator between a cancelled run and a resumed run are neither staged nor flagged as breaches (partial edits *inside* `paths` are still staged).

## Denylist

Denied paths are omitted from both the stage list and the breach list (and ignored by `is_ignored_worktree_noise` / `worktree_path_breaches`):

- `.cyclopsctl/**`, using `git_summary._is_orchestrator_state_line`
- Secret paths from `cloud_executor._is_secret_path`: `.env`, `.env.*` except `.env.example`, `credentials.json`, `id_rsa`, `*.pem`, `*.key`
- `current-handover-prompt.md` and `update-handover-prompt.md`
- Standard toolchain build/cache outputs (`_is_build_artifact_path`): repo-root `target/` (not nested source paths like `src/target/...`), any path component in `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `.tox`, `.nox`, `.hypothesis`, `node_modules`, `.next`, `.nuxt`, `.svelte-kit`, `.turbo`, `.parcel-cache`, `.gradle`, `.venv`, and `.pyc`/`.pyo` files

## Allowlist when `paths` is non-empty

A changed path may be staged when it equals a task path or sits under one (`src` allows `src/app.py`; a sibling file does not), or when it is under `docs/`, or when it is exactly `ai-context.md`, `CHANGELOG.md`, or `README.md`, or when it matches `ai-context/topics/<id>.md` with `<id>` satisfying `topics.TOPIC_ID_PATTERN` (lowercase alphanumeric segments separated by hyphens), or when it is a companion lockfile of a manifest in the list. Any other path under `ai-context/` (for example `ai-context/notes.md` or `ai-context/index.md`) is a breach when not on the task list. A breach does not widen this list. The local cycle asks once for the extra file to be moved back, or reopens the done dependency that owns it (`path-breach-repair.md`).

`_is_bookkeeping` encodes the topic path rule via `_is_ai_context_topic_bookkeeping`. Update-phase agents write topic files on the main checkout; implementation agents must not edit them.

When `paths` is missing or empty, every changed path outside the denylist is staged and nothing is a breach.

## Companion lockfiles

A changed lockfile is staged, not a breach, when `paths` already lists the manifest that owns it. Paths are repo-relative with forward slashes. The manifest entry itself must be listed; a parent directory does not imply a manifest. A source-only list does not allow an unrelated lockfile. The same companions apply to `worktree_path_breaches` and `paths_to_land`.

A new file beside a listed file is a breach, including a new Rust module beside `lib.rs`. A change to a file listed on a done dependency is a breach for this task. The planner does not stage a path whose porcelain signature already matches the baseline.

| Manifest in `paths` | Lockfile that may change |
| --- | --- |
| `Cargo.toml` or any nested `Cargo.toml` | Repo-root `Cargo.lock` only. Not a `Cargo.lock` beside a member. |
| `package.json` | Sibling `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, or `bun.lockb`. |
| `pyproject.toml` or `requirements.txt` | Sibling `uv.lock` or `poetry.lock`. |
| `Pipfile` | Sibling `Pipfile.lock` only. |
| `go.mod` | Sibling `go.sum`. |
| `composer.json` | Sibling `composer.lock`. |
| `Gemfile` | Sibling `Gemfile.lock`. |

The denylist is unchanged and is applied first. A denied path is neither staged nor a breach on the main checkout.

## Extra allowed paths (verify-fix)

`plan_task_commit` accepts optional `extra_allowed_paths` so a later loop step can keep verified test/fixture edits that sit outside `task.paths`. Callers use `is_test_or_fixture_path` to decide which fix-turn paths qualify. Details: `verify-fix-extra-allowed-paths.md`.

## Commit text

`plan_task_commit` returns a `TaskCommitPlan` (`stage_paths`, `breaches`, `subject`, `body`).

- Subject: `task <id>: <title>`, newlines in the title replaced by spaces, truncated to 72 characters.
- Body line: `Cyclopsctl-Task: <id>`.

## Tests

`tests/test_task_commit.py` covers the planner, companion lockfiles, the worktree helper, and baseline capture (`pytest tests/test_task_commit.py`).
