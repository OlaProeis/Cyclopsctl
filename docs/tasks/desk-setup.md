# Desk setup child (`desk_setup`)

The pipeline desk runs tag preparation in a **windowless** child before the first `run` on a row (`docs/archive/prd-pipeline-desk.md`). It does not import the desk TUI module and must not be imported by `desk.py` at module level (future task).

## Invocation

```text
python -m cyclopsctl.desk_setup --project-root <root> --prd <path> --tag <name> --row-id <id>
```

Stdout and stderr append to `.cyclopsctl/logs/desk-setup-<row-id>.log` for the whole process. Before calling `run_desk_setup`, `main()` enters `managed_sdk_bridge(project_root)` (from `sdk_bridge.py`) so Windows SDK parse/analyze calls use cyclopsctl's managed bridge instead of hitting Python pipe/socket crashes (`[Errno 22] Invalid argument`). Exit **0** on success; **1** on any exception (message and traceback in the log).

## Branching (tag-only)

Unlike launch PRD-change, `desk_setup` does **not** call `prd_source_changed`. It inspects the tag queue only:

| Condition | Behavior |
|-----------|----------|
| Tag has **no** tasks (missing or empty in `tasks.json`) | Full [new-tag pipeline](../setup/new-tag-pipeline.md): `run_new_tag_pipeline` with non-interactive bootstrap (`stdin_is_tty=False`, `assume_yes=True`), `[tasks]` / `bootstrap_model` from TOML |
| Tag **has** tasks | **Never** parse PRD: `use_tag`, `analyze_complexity` only when `tag_has_unscored_tasks`, then `sync_current_handover` |

Out of scope for this module: `cyclopsctl run`, row `prd_sha256` (recorded by the desk after full setup).

## Module API

`src/cyclopsctl/desk_setup.py`:

| Symbol | Role |
|--------|------|
| `main` / `parse_args` | CLI and exit codes |
| `redirect_stdio` | Append redirect of stdout/stderr to the row log |
| `load_desk_setup_config` | `discover_config_path`, `parse_tasks_config`, default handover/report/ai-context paths |
| `run_desk_setup` | Core branch logic (testable without subprocess) |
| `get_tasks_for_tag` | Thin wrapper over `TaskStore.get_tasks_for_tag` |
| `use_tag` / `analyze_complexity` / `sync_handover` | Thin backend/bootstrap wrappers for tests |

`TaskStore.get_tasks_for_tag(tag)` in `tasks/store.py` returns `[]` when the tag is absent, corrupt, or has an empty `tasks` array — used for the empty-tag decision without raising `TaskStoreNotFoundError`.

## Config

`DeskSetupConfig` carries project paths, `TasksConfig`, and optional `[tasks].bootstrap_model` from TOML (passed to `run_new_tag_pipeline` when the full pipeline runs).

## Related

- [new-tag-pipeline.md](../setup/new-tag-pipeline.md) — shared full setup sequence with launch
- [desk-run.md](desk-run.md) — run-side registration (spawned after setup)
- [desk-queue.md](desk-queue.md) — queue rows that reference PRD path and tag

Tests: `tests/test_desk_setup.py` — see [desk-setup-tests.md](../testing/desk-setup-tests.md).