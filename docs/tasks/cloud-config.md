# Cloud executor TOML configuration

Optional `[cloud]` settings in `cyclopsctl.toml` for the Cursor cloud-agent executor described in `docs/archive/prd-cloud-executor.md`. The run loop and parser wiring consume these settings in later tasks.

## Configuration

`cyclopsctl.toml.example` documents the `[cloud]` table:

| Key | Default | Purpose |
|-----|---------|---------|
| `enabled` | `false` | Master switch; the executor is **configured** when this is `true` (`CloudConfig.is_configured()`). Yes or `--mark-cloud` writes `true`. `false` pauses. An omitted key is turned on at run start when the tag already agreed and a cloud task is still open. |
| `mark_tasks` | `true` | Allow the PRD parser to mark tasks with `executor: "cloud"`. |
| `max_tasks` | `5` | Cap on non-`done` cloud tasks per tag (`0` is allowed). |
| `model` | `""` | Cursor cloud model id; blank selects Grok 4.7 high (`effort=high`, `fast=false`). |
| `timeout_seconds` | `3600` | Wall clock for one cloud attempt before cancel. |
| `poll_seconds` | `15` | Poll interval for remote run status. |

`parse_cloud_config()` in `config.py` reads the `[cloud]` section (optional CLI overrides use the same key names in the merged CLI dict). `CloudConfig` is exposed on `CyclopsctlConfig.cloud`.

Unknown keys in `[cloud]` raise `ConfigError`. `enabled` and `mark_tasks` must be TOML booleans (string values such as `"yes"` are rejected). `max_tasks` must be a non-negative integer; `timeout_seconds` and `poll_seconds` must be positive integers.

Cloud agents are billed by Cursor as usage; enabling `enabled` does not add a second API key — runs already require `CURSOR_API_KEY`.

## Wiring

| Consumer | Status |
|----------|--------|
| `build_run_config` / `load_run_config` | Loads `CloudConfig` onto `CyclopsctlConfig.cloud` |
| Capability check | `capabilities.py` (`check_queue_capabilities`, `format_capabilities`); see `capabilities.md` |
| Parser marking, `cloud_executor.py`, run loop, doctor/bootstrap surfaces | Future cloud-executor tasks |

## Tests

`tests/test_config.py` — defaults without `[cloud]`, full table round-trip, validation errors, and TOML merge via `load_run_config`.

`tests/test_cyclopsctl_toml_example.py` — example file parses as TOML and defines `[cloud]` with `enabled = false`.