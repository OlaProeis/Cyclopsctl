# Worktree content digest

Content-aware snapshots in `git_summary.py` detect whether the working tree’s **file contents** changed, even when `git status --porcelain` paths and flags are unchanged. The orchestrator uses this for verify-fix “no-op” detection (wired from `loop.py` in a later verification-health task).

## API

| Function | Returns |
|----------|---------|
| `capture_worktree_content_digest(project_root, *, run_fn=None)` | SHA-256 hex digest, or `None` when not a git worktree or git fails |
| `worktree_contents_changed_since(project_root, before_digest, *, run_fn=None)` | `False` if digest unchanged, `True` if changed, `None` if baseline or capture is unknown |

Injectable `run_fn` matches `RunFn` (`subprocess.CompletedProcess` with `text=True`) for tests.

Callers treat `None` from `worktree_contents_changed_since` conservatively as “may have changed.”

## Digest inputs

Combined in fixed order (excluding `.cyclopsctl/` via `_is_orchestrator_state_line` and diff pathspec `:(exclude).cyclopsctl`):

1. **`HEAD`** — `git rev-parse HEAD`, or the literal `UNBORN` on an empty repository.
2. **Porcelain** — sorted lines from `git status --porcelain --untracked-files=all` after filtering orchestrator paths.
3. **Differences** — raw stdout bytes of `git diff --no-ext-diff` and `git diff --cached --no-ext-diff` with the exclude pathspec.
4. **Untracked files** — for each `??` path outside `.cyclopsctl/`, repo-relative path and SHA-256 of file bytes (or `MISSING` if the path vanished); entries sorted by path.

The final digest is SHA-256 over a labeled payload (`HEAD:`, `STATUS:`, `DIFF_WORKTREE:`, `DIFF_CACHED:`, `UNTRACKED:`).

## Comparison with `capture_worktree_fingerprint`

`capture_worktree_fingerprint` hashes only filtered porcelain text plus `HEAD`. Editing an already-dirty tracked file can leave porcelain identical while `git diff` changes — the content digest catches that case.

`.cyclopsctl/` writes are ignored in both helpers.

## Tests

- `tests/test_git_summary.py` — dirty tracked edits, stable re-capture, untracked content, cyclopsctl ignore, non-git `None`

## Related

- Per-cycle diff stat for `--git-summary`: `docs/runtime/run-observability.md`
- Path-breach / porcelain planning: `docs/tasks/local-task-stage-plan.md`