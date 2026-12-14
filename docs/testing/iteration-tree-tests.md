# Iteration tree tests

`tests/test_iteration_tree.py` locks winning-ref commits, worktree restore, glob matching, baseline snapshots, and protected-path checks with temporary git repos. Maps to `docs/archive/prd-iteration.md` tree acceptance and complements `docs/tasks/iteration-winning-tree.md`, `docs/tasks/iteration-worktree-restore.md`, and `docs/tasks/iteration-protected-paths.md`.

Run: `python -m pytest tests/test_iteration_tree.py -q`.

## Ref and restore

| Expectation | Tests |
|-------------|--------|
| Improvement creates `refs/cyclopsctl/best/<tag>`; HEAD and the staged index stay; `.env` and `.cyclopsctl` are absent from the tree | `test_improvement_creates_ref_without_moving_head` |
| Worse and tie restore file content; a deleted in-tree file returns; an added file is removed; secrets and `.cyclopsctl` stay; staged blob and HEAD stay | `test_worse_and_tie_restore_content_and_drop_added_files` |
| `became_best` and a null tree leave the worktree dirty; a losing stop-style restore writes the kept files | `test_iterate_stop_restores_losing_worktree` |
| A directory that is not a repo is initialized and the best ref is stored without creating `HEAD` | `test_missing_repo_is_initialized_and_stores_tree` |
| A missing `git` binary stores `tree: null` and keeps the measurement `ok` | `test_git_missing_stores_null_tree` |
| `iterate stop --yes` restores the winning worktree | `test_iterate_stop_cli_restores_winning_worktree` |
| `*`, `**`, directory prefixes, nested paths, and Windows separators | `test_matches_iteration_patterns_globs` |
| Baseline tree keeps a dirty file, leaves HEAD and the index, and omits `.env`, `.cyclopsctl`, and `preserve_paths` | `test_snapshot_baseline_tree_excludes_secrets_and_preserve` |
| `preserve_paths` stay on disk across restore (modified and untracked) and are omitted from the winning tree; a normal edit is reverted and a normal untracked file is deleted | `test_preserve_paths_survive_restore_and_stay_out_of_winning_tree` |
| Protected globs report a modification, a deletion, and an added file; an unprotected edit is ignored | `test_verify_protected_paths_flags_only_matching_changes` |
