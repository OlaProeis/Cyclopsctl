# Audit command TOML configuration

Optional `[audit]` settings in `cyclopsctl.toml` tune the read-only multi-agent audit command (`docs/archive/prd-audit.md`). The CLI loads this table when running `cyclopsctl audit` (see `docs/cli/audit-cli.md`); orchestration and scanners land in later audit tasks.

## Configuration

`cyclopsctl.toml.example` documents the `[audit]` table (commented keys, same style as `[cloud]`):

| Key | Default | Purpose |
|-----|---------|---------|
| `max_slices` | `6` | Most worker agents started in one run |
| `files_per_slice` | `15` | Most files named in one worker prompt |
| `max_file_bytes` | `100000` | Larger source files are listed as not reviewed |
| `max_parallel` | `1` | Workers at once; only `1` is valid |
| `worker_timeout_seconds` | `900` | Wall clock for one worker, then cancel |
| `merge_timeout_seconds` | `600` | Wall clock for the merge pass, then cancel |
| `scanner_timeout_seconds` | `600` | Wall clock for each scanner binary |
| `quote_max_lines` | `8` | Longer quotes are discarded |
| `worker_model` | `""` | Blank → Composer standard preset; ignores target `[routing]` |
| `merge_model` | `""` | Blank → Grok 4.7 standard preset; ignores target `[routing]` |

`parse_audit_config()` in `config.py` reads the `[audit]` section from merged file config. A missing section returns `AuditConfig()` defaults. Unknown keys or a non-table `[audit]` raise `ConfigError`. Integer fields accept TOML integers; string model ids are passed through as strings.

Call `AuditConfig.validate()` after parsing before starting audit work: `max_parallel` must be exactly `1` (message: `max_parallel must be 1`); every other integer field must be positive.

CLI `--max-slices` is **not** applied inside `parse_audit_config`; the audit command layer overrides `max_slices` after load.

## Wiring

| Consumer | Status |
|----------|--------|
| `parse_audit_config` / `AuditConfig.validate` | Implemented in `config.py` |
| `cyclopsctl audit` (flags, guards, `--max-slices` override) | `cli.py`; see `docs/cli/audit-cli.md` |
| `run_audit` / scanners / agents | Later audit tasks |

## Tests

`tests/test_audit.py -k config` — defaults without `[audit]`, `validate()` on `max_parallel = 2`, full override round-trip, and `cyclopsctl.toml.example` contains `[audit]` and `max_slices`.