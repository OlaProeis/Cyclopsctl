# Pipeline desk TOML configuration

Optional `[desk]` settings in `cyclopsctl.toml` for pipeline desk integration on Windows (`docs/archive/prd-pipeline-desk.md`). `auto_start` is read by `is_desk_integration_on` in `desk_run.py` (`docs/tasks/desk-run.md`). `cli._run_command` applies that switch (`docs/tasks/desk-run-cli.md`).

## Configuration

`cyclopsctl.toml.example` documents the commented `[desk]` table:

| Key | Default | Purpose |
|-----|---------|---------|
| `auto_start` | `true` | When `false`, runs with desk integration otherwise enabled do not start or register with the desk (no files under `.cyclopsctl/desk/`). |

`parse_desk_config()` in `config.py` merges optional CLI overrides with the `[desk]` section. `DeskConfig` is exposed on `CyclopsctlConfig.desk`.

Unknown keys in `[desk]` raise `ConfigError`. `auto_start` must be a TOML boolean (string values such as `"yes"` are rejected).

`CYCLOPSCTL_NO_DESK` and other desk integration gates are separate from this table; they are not parsed here.

## Wiring

| Consumer | Status |
|----------|--------|
| `build_run_config` / `load_run_config` | Loads `DeskConfig` onto `CyclopsctlConfig.desk` |
| `desk_run.is_desk_integration_on` | Uses `config.desk.auto_start` (plus platform, dry-run, env, TTY) |
| `loop.py`, `cli.py` desk spawn / registration wrapper | Future pipeline-desk tasks |

## Tests

`tests/test_config.py` — defaults without `[desk]`, `auto_start = false` via `parse_desk_config` and TOML merge via `load_run_config`.

`cyclopsctl.toml.example` includes a commented `# [desk]` / `# auto_start = true` block (see `tests/test_cyclopsctl_toml_example.py` for parse checks).