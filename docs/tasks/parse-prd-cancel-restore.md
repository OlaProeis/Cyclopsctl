# Parse decline: restore task store and exit

When an operator declines a vague parse (`ParseCancelled`), cyclopsctl leaves the native task store unchanged and exits **1** with `Parse cancelled; task store unchanged.` (`PARSE_CANCELLED_USER_MESSAGE` in `tasks/parse_prd.py`). `ParseCancelled` is not `ParsePrdError`; there is no repair retry.

## New-tag pipeline rollback

`run_new_tag_pipeline` still calls `add_tag` and `use_tag` before `parse_prd`. It records the active tag first (`load_current_tag`, or `TaskStore.current_tag()` when state is missing).

On `ParseCancelled` inside the pipeline:

| Situation | Rollback (`restore_task_store_after_parse_cancel`) |
|-----------|-----------------------------------------------------|
| `NewTagPipelineState.create_tag` was true | Remove the new tag key from `tasks.json` if this run inserted it |
| Any cancel in this pipeline | Restore `currentTag` in `.cyclopsctl/tasks/state.json` to the pre-pipeline value |
| All cancels | Do not write `last-parsed-prd.json`; parsed tasks and accepted-warning files are never written |

Reparsing an **existing** tag (`create_tag=False`) does not delete that tag or its tasks—only `currentTag` is restored.

## Callers

| Entry | Behavior |
|-------|----------|
| `run_bootstrap` | Re-raises `ParseCancelled` (not `BootstrapError`) |
| `run_project_setup` / init | Re-raises `ParseCancelled` |
| `handle_launch_prd_change` | Re-raises `ParseCancelled` (not `LaunchPrdChangeError`) |
| `cyclopsctl` CLI (`bootstrap`, `init`) | `_exit_parse_cancelled()` prints the user message and returns exit code **1** (`PARSE_CANCELLED_EXIT_CODE`) |
| Launch (`_apply_prd_change_at_launch`) | Same message and exit **1** |
| `desk_setup` | Message to setup log, exit **1** |

See also [parse-prd-accepted-warnings.md](./parse-prd-accepted-warnings.md) (when `ParseCancelled` is raised) and [new-tag-pipeline.md](../setup/new-tag-pipeline.md) (full pipeline steps).

Tests: `tests/test_parse_warnings.py` (`test_decline_after_new_tag_restores_store`, `test_decline_while_reparse_existing_tag_keeps_tag`).