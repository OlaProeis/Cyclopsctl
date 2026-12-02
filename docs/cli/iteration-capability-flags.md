# Iteration capability CLI flags

`--iterate` and `--no-iterate` bypass or force the scored-loop capability question before PRD parse on the same entry points as `--phases` and `--mark-cloud`. Prompt text, defaults, storage, and stderr are in [`docs/tasks/iteration-capability-prompt.md`](../tasks/iteration-capability-prompt.md).

## Where they live

`_add_prd_capability_arguments` in `cli.py` adds a mutually exclusive group (`dest="allow_iteration"`) to **`launch`**, **`init`**, and **`bootstrap`**. Omitted flags leave `allow_iteration=None` so `resolve_prd_capabilities` can prompt or reuse a stored choice. `--yes` does **not** set iteration; only `--iterate` / `--no-iterate` do.

| Command | Wiring |
|---------|--------|
| `cli._launch_command` | `args.allow_iteration` → `handle_launch` / PRD-change pipeline |
| `cli` init path | `args.allow_iteration` → `resolve_project_setup_config` → `run_project_setup` |
| `cli` bootstrap path | `args.allow_iteration` → `resolve_bootstrap_config` → `run_bootstrap` |

`BootstrapConfig`, `ProjectSetupConfig`, and launch PRD-change helpers carry `allow_iteration: bool | None` through to a single `resolve_prd_capabilities(..., allow_iteration=config.allow_iteration)` call before parse (`bootstrap.py`, `project_setup.py`, `launcher.py`). There is no second iteration prompt in those paths.

## Non-interactive use

When `scan_prd_text` matches iteration patterns and there is no stored answer for the tag/hash, a non-TTY run without `--iterate` or `--no-iterate` raises `PrdCapabilityError` and names both flags. Explicit `--iterate` or `--no-iterate` satisfies that check the same way as for phases and cloud.

## Desk setup

The pipeline desk’s add-row flow calls `resolve_prd_capabilities` with TTY `input_fn` only (no CLI flags). That is the same resolver as init/launch/bootstrap, not a separate question implementation.

## Tests

`tests/test_prd_capabilities.py` — argparse group on launch/init/bootstrap, mutual exclusion with `--iterate` + `--no-iterate`, and `--yes` leaving `allow_iteration` unset. Matrix: `docs/testing/prd-capabilities-tests.md`.

`tests/test_launcher.py` / `tests/test_bootstrap.py` — mocked resolver receives `allow_iteration=True/False` from config when the entry point runs the parse pipeline.