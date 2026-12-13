# Internal error crash bundle

When an unhandled cyclopsctl bug (`FailureClass.ORCHESTRATOR_INTERNAL`) escapes a run, operators need a durable diagnostic artifact instead of a silent exit. `failure_report.write_internal_error_bundle` writes that bundle and marks run state as failed. `cli._execute_loaded_run` calls it for that class; see `docs/runtime/run-startup-guards.md`. A desk child that catches the same class also calls it and stores the filename on the result JSON (`docs/tasks/desk-result-failure.md`).

## API

```python
write_internal_error_bundle(
    project_root: Path,
    exc: BaseException,
    *,
    tag: str = "",
    task_id: str = "",
    phase: str = "",
) -> Path
```

Returns the path to the bundle file under `.cyclopsctl/logs/`.

Optional `tag`, `task_id`, and `phase` override values taken from `.cyclopsctl/state.json` when any of them are omitted (empty strings trigger a state read).

Test doubles: `git_status_fn` and `now_fn` inject fake git output and a fixed UTC filename stamp.

## Bundle file

- **Path:** `.cyclopsctl/logs/internal-error-<UTC-timestamp>.txt` (timestamp format `%Y%m%dT%H%M%SZ`).
- **Write:** `state.write_atomic` (unique temp file, atomic replace).
- **Contents:**
  - Full formatted traceback for `exc`
  - Installed cyclopsctl version (`get_package_version`)
  - Resolved `project_root`, `tag`, `task_id`, `phase`, and `error_type`
  - Python executable, `platform.python_version()`, and `platform.platform()`
  - `git status --short` captured via `subprocess_util.run_text`, UTF-8-capped at **4096 bytes** (suffix `...(git status truncated)` when trimmed)

## State file

Updates `.cyclopsctl/state.json` in the same call:

- `status`: `failed`
- `error_type`: exception class name (e.g. `RuntimeError`)
- `internal_error_bundle`: bundle **filename** only (not an absolute path)
- `last_event`: points at `.cyclopsctl/logs/<bundle name>`

Existing fields from a prior snapshot (cycle counters, task title, agent/run ids) are preserved when the file already exists.

## Classification

Use `classify_exception()` first; only `ORCHESTRATOR_INTERNAL` outcomes should trigger a bundle at the run boundary. See `docs/runtime/failure-taxonomy.md`.

## Tests

`tests/test_failure_taxonomy.py` — bundle write uses `write_atomic`, git output is capped at 4 KiB, and `state.json` ends with `status=failed` plus `error_type` / `internal_error_bundle`.

## Related

| Doc | Role |
|-----|------|
| `runtime/failure-diagnostics.md` | `AgentRunError` stderr report and transcript resolution |
| `runtime/crash-recovery-state.md` | General `state.json` lifecycle and `cyclopsctl status` |