# Maintenance snapshot (dirty-tree-safe rollback)

`capture_maintenance_snapshot`, `diff_maintenance_changes`, and `restore_maintenance_snapshot` in `maintenance.py` record the worktree before a maintenance agent runs and roll its edits back without `git checkout` or `git clean`. `evaluate_maintenance_gate` calls restore on rejection (`docs/runtime/maintenance-gate.md`). `run_maintenance` captures the snapshot before the agent (`docs/runtime/maintenance-runner.md`). Loop wiring is still later work. The private index follows `iteration_tree.py`: a temporary `GIT_INDEX_FILE`, not the operator index.

## `MaintenanceSnapshot`

Frozen record:

| Field | Role |
|-------|------|
| `tree` | Tree SHA from `git write-tree` on the private index |
| `pre_existing_dirty_paths` | Porcelain paths already dirty or untracked at capture, excluding `.cyclopsctl/` and secret paths |

## Capture

`capture_maintenance_snapshot(project_root)` returns `None` (one warning) when the directory is not a git worktree or git fails. It does not run `git init`.

When `HEAD` exists, the private index is seeded with `git read-tree HEAD`; otherwise `git read-tree --empty`. Porcelain entries are applied so the tree matches the worktree, then `.cyclopsctl/` and secret paths are stripped. `HEAD` and the operator index are not updated.

## Diff

`diff_maintenance_changes(project_root, snapshot)` builds a second private-index tree of the current worktree and returns `git diff-tree --name-only` paths between that tree and `snapshot.tree` (created, modified, or deleted). Paths whose content still matches the snapshot are omitted, including pre-existing dirty files the agent did not touch. `.cyclopsctl/` and secret paths are absent from both trees, so they never appear.

## Restore

`restore_maintenance_snapshot(project_root, snapshot)` writes blob contents from `snapshot.tree` for paths that differ and deletes files that are not in that tree. It does not move `HEAD` or the operator index. `.cyclopsctl/` and secret paths are left on disk as they are, including edits made after capture. Pre-existing dirty content is the snapshot blob, not `HEAD`.

## Tests

`tests/test_maintenance.py` uses temporary git repos with staged, dirty, and untracked files, plus `.env` and `.cyclopsctl/`, and checks that diff lists only maintenance edits and restore puts those edits back without moving `HEAD` or the index.

## Related

- Winning-tree private index: `docs/tasks/iteration-winning-tree.md`
- Product design: `docs/archive/prd-verification-health.md` (Part 4)
- Metrics and weakening detector: `docs/runtime/maintenance-metrics.md`
- Post-agent gate: `docs/runtime/maintenance-gate.md`
- Anomaly state machine: `docs/runtime/run-health-monitor.md`
