# Bare `cyclopsctl` (Windows desk entry)

On **Windows**, an empty argument list opens the **pipeline desk** instead of defaulting to `launch`. Other platforms keep the existing behavior: `_normalize_argv([])` becomes `launch`.

Dispatch runs in `main()` **after** `argv = sys.argv[1:]` (when `argv` is `None`) and **before** `_normalize_argv` / `_main`. Non-empty argv is unchanged.

## Decision order (Windows, `argv == []`)

| Step | Condition | Action | Exit |
|------|-----------|--------|------|
| 1 | `not (stdin.isatty() and stdout.isatty())` | `cyclopsctl desk requires a terminal` on stderr | **2** |
| 2 | `not is_project_initialized_for_launch(project_root)` | `cyclopsctl: {format_init_required_message(...)}` on stderr | **1** |
| 3 | `try_lock(desk_dir / "desk")` fails (desk alive) | `desk running (pid …)` from `desk.json` when present | **0** |
| 4 | `ide_terminal_name()` is not `None` | `ensure_desk_running(project_root, desk_dir)`; `desk spawned (pid …)` when spawn returns a handle | **0** |
| 5 | else | `run_desk(project_root)` in-process | `run_desk` return code |

`project_root` is `resolve_project_root(None)` (current working directory).

## Implementation (`cli.py`)

| Symbol | Role |
|--------|------|
| `_dispatch_bare_argv_desk(argv)` | Returns an exit code when bare Windows desk dispatch applies; `None` to fall through to normalization |
| `_read_desk_json_pid(desk_dir)` | Informational pid from `.cyclopsctl/desk/desk.json` (not used for liveness) |

IDE spawn uses the same `ensure_desk_running` as run-side desk integration (`docs/tasks/desk-run.md`), with an injectable `popen` wrapper so the parent can print the child pid.

`_normalize_argv` still maps `[]` → `["launch"]` so unit tests and non-Windows shells behave as before when dispatch returns `None`.

## Tests

`tests/test_cli.py`: unit cases per branch (platform, TTY, init, desk lock, IDE terminal, in-process `run_desk`); subprocess coverage uses piped I/O and `PYTHONPATH` to the repo `src/` tree (on Windows, `DEVNULL` often still reports TTY for some handles).

## Related

- `docs/cli/cli-entrypoint.md` — argv resolution and `_KNOWN_COMMANDS`
- `docs/cli/launch-cli.md` — default entry on non-Windows and when argv is non-empty
- `docs/tasks/desk-process.md` — `run_desk` / `python -m cyclopsctl.desk`
- `docs/archive/prd-pipeline-desk.md` — product behavior for bare entry