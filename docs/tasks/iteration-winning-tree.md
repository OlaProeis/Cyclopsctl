# Winning commit on refs/cyclopsctl/best

`commit_winning_tree` in `iteration_tree.py` snapshots the worktree onto `refs/cyclopsctl/best/<tag>` without moving `HEAD` or the operator index. Call it when a measurement should become the kept tree. Restoring a later losing worktree is `restore_winning_tree` in `docs/tasks/iteration-worktree-restore.md`.

## Snapshot

The commit uses a temporary `GIT_INDEX_FILE`:

1. `git rev-parse --is-inside-work-tree` must print `true`. When it does not, and `git` itself can be run, cyclopsctl runs `git init` in the project root and continues. `HEAD` is left unborn. A missing `git` binary skips this step.
2. The private index starts from `HEAD` (`git read-tree HEAD`), or `git read-tree --empty` when `HEAD` does not exist.
3. `git status --porcelain -uall` is applied so the private index matches the worktree, including both the staged and unstaged halves of each path. Rename sources are removed.
4. Paths whose first component is `.cyclopsctl`, paths `_is_secret_path` in `cloud_executor.py` would skip, and paths matching `preserve_paths` (`matches_iteration_patterns`) are removed from the private index and are not added. `preserve_paths` defaults to `()`.
5. `git write-tree`, then `git commit-tree`. The parent is `HEAD` when it exists. The message is:

```text
iteration <tag> measurement <n>: <score>

Cyclopsctl-Iteration: <tag>
```

6. `git update-ref refs/cyclopsctl/best/<tag> <commit>`.

The tree sha from `write-tree` is stored on `measurement.tree`. `measurement.ok` is left as it was.

## Skips

The ref is not created or moved, one warning is logged, and `measurement.tree` is set to null when:

- the tag contains `/` or `..` (or is empty)
- `git` cannot be run, or `git init` fails
- any git command in the snapshot fails

A failed `update-ref` leaves the previous ref in place. A measurement that is not `ok`, or that has no score, is ignored and does not log a warning.

## Tests

`tests/test_iteration_tree.py` uses a temp repo: an improvement creates the ref, leaves `HEAD` and the staged index unchanged, and omits `.env` and `.cyclopsctl` from the tree. With `preserve_paths`, a tracked artifact under that glob is also omitted even when it is in `HEAD`. A directory that is not a repo is initialized, the best ref is created, and `HEAD` stays unborn. A missing `git` binary stores a null tree and keeps the measurement `ok`.
