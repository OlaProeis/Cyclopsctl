# Iteration globs, baseline tree, and protected paths

`iteration_tree.py` matches research globs, snapshots a baseline tree, and lists protected paths that drifted from that tree. The same globs keep `preserve_paths` out of `commit_winning_tree` and on disk across `restore_winning_tree` (`docs/tasks/iteration-winning-tree.md`, `docs/tasks/iteration-worktree-restore.md`). Measurement does not call these helpers yet.

## Glob matching

`matches_iteration_patterns(rel_path, patterns)` is true when any pattern matches. Paths and patterns are normalized with `PurePosixPath` after backslashes become `/`.

- `*` matches inside one path segment (`src/*.py` matches `src/app.py`, not `src/pkg/app.py`).
- `**` matches zero or more directories (`src/**/*.py`, `keep/**`).
- A trailing `/` is treated as `/**` (`notes/` matches `notes/a.md` and `notes/sub/b.md`).

## Baseline snapshot

`snapshot_baseline_tree(repo_root, preserve_paths=())` returns the tree sha of the current worktree. It uses a temporary `GIT_INDEX_FILE`: `read-tree` from `HEAD` (or `--empty`), porcelain so the private index matches the worktree, then `git write-tree`. `HEAD` and the operator index stay put. The function does not create a commit or a ref, and it does not run `git init`.

Paths removed from the private index:

- first component `.cyclopsctl`
- secret paths (`_is_secret_path`)
- paths matching `preserve_paths` via `matches_iteration_patterns`

A missing worktree or any git failure logs one warning and returns `""`.

## Protected-path check

`verify_protected_paths(repo_root, reference_tree, protected_paths)` returns sorted relative paths that both differ from `reference_tree` and match `protected_paths`. Collection follows `capture_pre_planner_diffstat`: `git diff --name-only --no-renames -z` against the reference tree, plus `git status --porcelain -uall -z` for untracked paths. The winning-commit denylist is omitted before the glob filter. Modified, deleted, and newly added matches are included. An empty pattern list, an empty reference, or a git failure returns `[]` (one warning on git failure).

## Tests

`tests/test_iteration_tree.py` covers `*`, `**`, directory prefixes, nested paths, and Windows separators; a temp-repo baseline that keeps a dirty file, leaves `HEAD` and the index, and omits `.env`, `.cyclopsctl`, and `preserve_paths`; and protected-path checks for an unprotected edit, a modification, a deletion, and an added file.
