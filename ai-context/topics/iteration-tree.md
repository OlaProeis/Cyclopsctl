---
id: iteration-tree
description: Iteration tree globs and baseline
paths: src/cyclopsctl/iteration_tree.py
tags: iteration
---

`matches_iteration_patterns`, `snapshot_baseline_tree`, and `verify_protected_paths` live in `iteration_tree.py`. Globs, the private-index baseline (HEAD unmoved; `.cyclopsctl`, secrets, and `preserve_paths` omitted), and protected-path diffs are in `docs/tasks/iteration-protected-paths.md`. Winning commits and restore are in `docs/tasks/iteration-winning-tree.md` and `docs/tasks/iteration-worktree-restore.md`.
