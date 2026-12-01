# Commit baseline before implementation

Before the local implementation agent runs, cyclopsctl records a porcelain snapshot so a retry of the same unfinished task can still commit files from the first attempt. Cloud cycles skip this step; dry runs skip it as well.

## On-disk layout

```
.cyclopsctl/commit-baseline/<sanitized-tag>/<task-id>.txt
```

`<sanitized-tag>` comes from `tasks/tag_filename.sanitize_tag_filename` (same helper as parse-warning JSON files). The directory tag is the run's resolved tag: `CyclopsctlConfig.tag` when it is set, otherwise `TaskStore.current_tag()` (`loop._resolve_active_tag`, the same rule as `_resolve_run_tag`). A radar task 1 and a master task 1 therefore use different files. `commit_baseline_path` uses `master` only when the caller passes no tag (the store could not be read).

## Behavior

| Condition | Action |
|-----------|--------|
| Baseline file already exists | Reuse it; do not overwrite |
| File missing and inside a git work tree | Run `git status --porcelain --untracked-files=all` and write stdout to the file |
| `git rev-parse --is-inside-work-tree` fails | Log one warning, set `skip_commit` on the result, write no file, delete nothing |
| Cloud cycle or `dry_run` | Baseline step not run |

The snapshot is the full porcelain output (not filtered like `git_summary.capture_worktree_fingerprint`). Later commit planning compares current porcelain against this baseline via `plan_task_commit`.

## Code

| Piece | Location |
|-------|----------|
| Path helper, git capture, idempotent write | `ensure_commit_baseline`, `commit_baseline_path`, `CommitBaselineResult` in `task_commit.py` |
| Cycle hook (after in-progress, before implementation) | `loop._ensure_commit_baseline_before_implementation` |

Staging, committing, and deleting the baseline after success are handled in later tasks.

## Tests

`tests/test_task_commit.py` — first write in a temp repo, reuse when the tree changes, non-repo warning with no file, and an unset config tag with store current tag `radar` writing `commit-baseline/radar/<id>.txt` (`pytest tests/test_task_commit.py`).