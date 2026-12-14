# Verify-fix extra allowed paths

`src/cyclopsctl/task_commit.py` supports widening the per-task commit allowlist for paths that a single-task `verify-fix` turn legitimately touched outside `task.paths`. Loop wiring that computes and passes these paths lives in a later verification-health task; this document covers the planner helpers only.

## `plan_task_commit(..., extra_allowed_paths=())`

Optional `extra_allowed_paths` is a sequence of repo-relative paths (normalized like `task.paths`: forward slashes, trimmed slashes). Entries are unioned with `task.paths` for `_is_allowed(...)` checks via `_merge_allowed_paths`.

The denylist still runs first: `.cyclopsctl/**`, secret paths, and handover files are neither staged nor breaches even when listed in `extra_allowed_paths`. Unlisted production source outside `task.paths` remains a breach.

Bookkeeping rules (`docs/`, root markdown files, valid `ai-context/topics/<id>.md`) are unchanged and do not require `extra_allowed_paths`.

## `is_test_or_fixture_path(path, *, failing_test_files=())`

Pure classifier for whether a changed path is test or fixture scope (for building `verify_fix_allowed_paths` in `loop.py`).

Returns `False` when the path is empty or on the commit denylist.

Returns `True` when any of the following hold:

| Rule | Examples |
|------|----------|
| Path is in `failing_test_files` (normalized) | Failing test file outside `tests/` |
| Under `tests/`, `test/`, `__tests__/`, or `spec/` | `tests/fixtures/foo.txt`, `test/integration/a.py` |
| Basename `*_test.py` or `test_*.py` | `pkg/foo_test.py`, `pkg/test_bar.py` |
| Basename `*_test.go` | `handler_test.go` |
| Basename contains `.test.` or `.spec.` | `component.test.tsx`, `auth.spec.js` |

Returns `False` for normal production source (for example `src/cyclopsctl/loop.py`).

## Tests

`tests/test_task_commit.py` covers `extra_allowed_paths` on the planner and parametric cases for `is_test_or_fixture_path`.

## Related

- Stage plan overview: `local-task-stage-plan.md`
- Post-update breach behavior: `path-breach-repair.md`
- Verification-health PRD: `docs/archive/prd-verification-health.md`