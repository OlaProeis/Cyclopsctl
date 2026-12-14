# Audit file ranking and slice plan

`cyclopsctl.audit.rank_and_slice` turns a list of POSIX-relative paths (typically from `walk_source_files`) into an `AuditPlan`. `write_plan` stores that plan as `plan.json`. Scanners, agents, and `findings.json` are out of scope here. Dry-run printing is `print_plan` in `docs/tasks/audit-run.md`.

## API

```python
from pathlib import Path
from cyclopsctl.audit import rank_and_slice, write_plan

plan = rank_and_slice(
    ["src/auth.py", "src/app.py"],
    Path("."),
    max_slices=6,
    files_per_slice=15,
)
write_plan(Path(".cyclopsctl/audit/plan.json"), plan, {"worker": ""}, ["bandit"])
```

`AuditPlan` fields: `slices` (`list[list[str]]`), `not_reviewed` (count), `not_reviewed_sample` (at most 50 paths).

## Scoring

Each file starts at 0.

- **Path (+1 per keyword):** case-insensitive substring of the POSIX path for `auth`, `login`, `session`, `crypto`, `token`, `secret`.
- **Content (+1 per needle):** literal substring in the first 32 KB (`open` binary, decode UTF-8 with `errors="ignore"`) for `execute(`, `subprocess`, `pickle`, `yaml.load`, `eval(`, `innerHTML`, `shell=True`, `SELECT `, `os.system`, `child_process`.

Files sort by score descending, then path. The top `max_slices * files_per_slice` files are chosen; the rest are not reviewed. `max_slices` or `files_per_slice` below 1 yields an empty slice list and counts every input as not reviewed.

## Slicing

Chosen files group by POSIX parent directory. Directories are packed in best-score order.

- A directory whose file count is at most `files_per_slice` stays in one slice. If it does not fit the remaining room, the current slice is closed first.
- A larger directory fills the current slice, then continues across consecutive slices.
- After packing, slices are ordered by the best score of any file in the slice, descending. Slices past `max_slices` are dropped and those paths join the not-reviewed set (re-sorted by score, then path).

## `plan.json`

`write_plan` uses `write_atomic` (temp file plus replace). JSON keys: `slices`, `not_reviewed`, `not_reviewed_sample`, `models`, `scanner_names`.

## Related docs

- Inventory pass: `docs/tasks/audit-walk-source-files.md`.
- Caps: `docs/setup/audit-config.md` (`max_slices`, `files_per_slice`).
- CLI: `docs/cli/audit-cli.md`.

## Tests

`tests/test_audit.py -k rank_and_slice` — content hit in the first slice, a 20-file directory with `files_per_slice=15` producing two slices, `max_slices=1` leaving at least five files unreviewed, valid `plan.json`, and a 50-path sample cap.
