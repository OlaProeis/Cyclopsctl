# Pipeline desk TOML configuration

Optional `[desk]` settings in `cyclopsctl.toml` for pipeline desk integration on Windows (`docs/archive/prd-pipeline-desk.md`). `auto_start` is read by `is_desk_integration_on` in `desk_run.py` (`docs/tasks/desk-run.md`). `cli._run_command` applies that switch (`docs/tasks/desk-run-cli.md`).

## Configuration

`cyclopsctl.toml.example` documents the commented `[desk]` table:

| Key | Default | Purpose |
|-----|---------|---------|
| `auto_start` | `true` | When `false`, runs with desk integration otherwise enabled do not start or register with the desk (no files under `.cyclopsctl/desk/`). |
| `max_restarts_without_progress` | `3` | Cap on desk-side restarts without cycle progress (integer **1–10**; booleans rejected). |
| `restart_backoff_seconds` | `[5, 15, 30]` | Non-empty list of wait seconds between restart attempts (each value **0–600**; booleans rejected). |
| `plain_on_native_crash` | `true` | When the desk subprocess dies from a native Windows crash, a later task may append `--plain` to the replacement argv when this is true. |

`parse_desk_config()` in `config.py` merges optional CLI overrides with the `[desk]` section. `DeskConfig` is exposed on `CyclopsctlConfig.desk`.

Unknown keys in `[desk]` raise `ConfigError`. Boolean keys use strict validation (`auto_start`, `plain_on_native_crash`). Integer keys reject TOML booleans before `int()` coercion.

`CYCLOPSCTL_NO_DESK` and other desk integration gates are separate from this table; they are not parsed here.

## Wiring

| Consumer | Status |
|----------|--------|
| `build_run_config` / `load_run_config` | Loads `DeskConfig` onto `CyclopsctlConfig.desk` |
| `desk_run.is_desk_integration_on` | Uses `config.desk.auto_start` (plus platform, dry-run, env, TTY) |
| `desk.py` restart / supervision policy | Planned: `max_restarts_without_progress`, `restart_backoff_seconds`, `plain_on_native_crash` |
| `loop.py`, `cli.py` desk spawn / registration wrapper | Registration and spawn paths |

## Tests

`tests/test_config.py` — defaults without `[desk]`, `auto_start = false`, restart-policy overrides, invalid ranges/types, and TOML merge via `load_run_config`.

`cyclopsctl.toml.example` includes commented `# [desk]` keys (see `tests/test_cyclopsctl_toml_example.py` for parse checks).