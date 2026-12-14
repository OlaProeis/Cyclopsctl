# Restore the worktree from the winning tree

`restore_winning_tree` in `iteration_tree.py` writes the worktree back to a stored tree sha after a measurement that lost or tied. `HEAD` and the index stay put. Secret paths, `.cyclopsctl`, and `preserve_paths` are not written or deleted. Retention is `_is_retained_on_restore`: `_denied` (first path component `.cyclopsctl`, plus `_is_secret_path`) or `matches_iteration_patterns` against `preserve_paths` (default `()`).

Call it before the planner and on stop paths (attempt, failure, target, plateau, deadline, operator stop, and planner stop). A Ctrl+C path must not call it. `advance_iteration` is not wired here.

## When it runs

- `became_best` is true: return `False` and do not touch the worktree. The winning edits stay.
- `tree` is null or empty: return `False` with no warning.
- The directory is not a git worktree, or any git command fails: log one warning (`iteration worktree restore skipped`) and return `False`.

## What it changes

Paths come from `git diff --name-status --no-renames -z <tree>` and `git status --porcelain -uall -z`.

- A path that is in the tree is rewritten from `git cat-file blob <tree>:<path>`. That updates the worktree file only.
- A path that is not in the tree is deleted from the worktree (attempt-added files). The index entry is left alone.
- Retained paths are skipped in both cases, so a modified preserved file is not reset and an untracked preserved file is not deleted.

Returns `True` after a successful pass, including when every listed path was denied or there was nothing to change.

## Tests

`tests/test_iteration_tree.py` — a worse edit and a tie both restore file content, a deleted in-tree file comes back, an added file is removed, and `.env` plus `.cyclopsctl/` stay. With `preserve_paths`, a modified tracked artifact and an untracked artifact stay on disk while a normal edit is reverted and a normal untracked file is removed. The staged blob and `HEAD` stay. `became_best` and a null tree leave the worktree dirty. A stop-style losing measurement restores the same way.
