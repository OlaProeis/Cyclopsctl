# Path overlap and exclusivity

Pure helpers in `src/cyclopsctl/tasks/paths.py` give scheduling and commit checks one definition of when two repo-relative path lists touch the same file or directory. They perform no I/O. Parse-time normalization (`validate_normalize_path_entry`, `normalize_task_paths`) lives in the same module — see `docs/tasks/parse-prd-warnings-validation.md`.

## Overlap rules

After paths are normalized (forward slashes, no `..`, no forbidden roots such as `.env` or `.cyclopsctl`):

| Relationship | Overlaps? |
|--------------|-----------|
| Equal paths | Yes |
| One path is a directory prefix of the other (`src` vs `src/app.py`) | Yes |
| Sibling paths under the same parent (`src/app.py` vs `src/app2.py`) | No |

Comparison uses string equality and `path/child` prefix checks only (no globbing, git status, or worktrees).

## API

| Function | Role |
|----------|------|
| `paths_overlap(a, b)` | `True` when two path strings or two sequences of strings share any overlapping entry (Cartesian check across lists). |
| `task_paths_overlap_any(paths, other_path_lists)` | `True` when a task’s path list overlaps any list in an iterable of batch members. |
| `is_exclusive(task)` | `True` when `paths` is missing or an empty list (exclusive in the parallel-PRD model). Non-list `paths` returns `False` (invalid record; store validation is separate). |

Downstream parallel batch planning and commit/path-breach checks import these helpers; store persistence and CLI display of `paths` are documented in `docs/tasks/task-paths-field.md`.

## Tests

`tests/test_task_paths.py` — entry and list overlap, set overlap via `task_paths_overlap_any`, `is_exclusive`, and normalization rejects (`pytest tests/test_task_paths.py`).