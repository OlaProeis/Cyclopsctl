# Iteration tree tests

`tests/test_iteration_tree.py` locks winning-ref commits and worktree restore with temporary git repos. Maps to `docs/prd-iteration.md` tree acceptance and complements `docs/tasks/iteration-winning-tree.md` and `docs/tasks/iteration-worktree-restore.md`.

Run: `python -m pytest tests/test_iteration_tree.py -q`.

## Ref and restore

| Expectation | Tests |
|-------------|--------|
| Improvement creates `refs/cyclopsctl/best/<tag>`; HEAD and the staged index stay; `.env` and `.cyclopsctl` are absent from the tree | `test_improvement_creates_ref_without_moving_head` |
| Worse and tie restore file content; a deleted in-tree file returns; an added file is removed; secrets and `.cyclopsctl` stay; staged blob and HEAD stay | `test_worse_and_tie_restore_content_and_drop_added_files` |
| `became_best` and a null tree leave the worktree dirty; a losing stop-style restore writes the kept files | `test_iterate_stop_restores_losing_worktree` |
| A directory that is not a repo stores `tree: null` and keeps the measurement `ok` | `test_non_repo_stores_null_tree` |
| `iterate stop --yes` restores the winning worktree | `test_iterate_stop_cli_restores_winning_worktree` |
