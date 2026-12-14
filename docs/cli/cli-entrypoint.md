# CLI entrypoint and argv normalization

Console script `cyclopsctl`, `python -m cyclopsctl` (`__main__.py`), and programmatic callers share one path through `cyclopsctl.cli.main`.

## `main(argv=None)`

When `argv` is omitted, `main` resolves `argv = sys.argv[1:]` **before** `_normalize_argv` runs. Without that step, shell invocations passed `None` through to `_parse_args`, argparse read `sys.argv` directly, and normalization never applied (for example `cyclopsctl --cycles 3` treated `3` as a subcommand instead of defaulting to `launch --cycles 3`).

When the resolved list is **empty**, `main` first calls `_dispatch_bare_argv_desk`. On **Windows** that may open the pipeline desk and exit without normalization; when dispatch returns `None`, behavior is the same as before (empty argv → `launch`). See `docs/cli/desk-bare-entry.md`.

Tests and internal code that call `main([...])` with an explicit list are unchanged.

## `_normalize_argv`

Pure rewrite rules (no `sys.argv` access):

| Input | Output |
|-------|--------|
| `None` | `None` (only when `_main` is called directly with `None`; `main()` always passes a list) |
| `[]` | `["launch"]` |
| first token `-h` / `--help` / `--version` / `-V` | unchanged |
| first token not in `_KNOWN_COMMANDS` | `["launch", *argv]` |
| otherwise | unchanged |

`_KNOWN_COMMANDS` must list every real subcommand so flags and commands are not prefixed with `launch`. It includes `memory` so `cyclopsctl memory add` is not rewritten to `launch memory add` (update-phase agents rely on the `memory` CLI).

Current set: `run`, `launch`, `doctor`, `check`, `status`, `models`, `bootstrap`, `analyze-complexity`, `init`, `tasks`, `memory`, `phases`, `iterate`, `audit`, `factory`.

## Tests

Shell parity cannot be covered by calling `main([...])` alone. `tests/test_entrypoint_subprocess.py` runs `python -m cyclopsctl` in a child process (`subprocess.run`, `timeout=30`):

| Case | I/O | Assertion |
|------|-----|-----------|
| Bare module (no args) | `stdin=DEVNULL`; on Windows `stdout=PIPE` (both DEVNULL still report as TTY on Windows); `stderr=PIPE` | Windows: exit 2 and `requires a terminal` in stderr/stdout; other platforms: exit ≠ 2 |
| `memory --help` | stdio `PIPE` | exit 0; `memory` in stdout |
| `--cycles 3` | `stdin`/`stdout` `DEVNULL`, `stderr=PIPE` | stderr must not contain `unknown command` |
| `main([])` | in-process mocks | desk dispatch bypassed; normalized `launch`; mock launch returns 0 |

Also: `tests/test_launcher.py` (`test_normalize_argv_defaults_to_launch`, `test_module_entry_memory_help`, `test_module_entry_cycles_not_mistaken_for_command`) and desk bare-argv subprocess coverage in `tests/test_cli.py`.

## Related

- `docs/cli/desk-bare-entry.md` — bare `cyclopsctl` on Windows → pipeline desk
- `docs/cli/launch-cli.md` — default bare `cyclopsctl` → `launch` (non-Windows and when desk dispatch does not apply)
- `docs/setup/package-scaffold.md` — package layout and console script