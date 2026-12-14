# New-tag pipeline (`run_new_tag_pipeline`)

Shared sequence for bootstrapping a **new task tag** from a PRD: add/switch tag, SDK parse, complexity analyze, non-destructive workflow refresh, handover sync, and `last-parsed-prd.json` update. Both **`cyclopsctl launch`** (PRD-change path) and **`python -m cyclopsctl.desk_setup`** (when the tag has no tasks) call the same function so parse/analyze/handover logic is not duplicated.

## When it runs

| Caller | Guard |
|--------|--------|
| `handle_launch_prd_change` | Runs only when `prd_source_changed` is true on a mature project (see [launch-prd-change.md](../cli/launch-prd-change.md)). |
| `desk_setup` | Tag has no tasks — full pipeline; does **not** use `prd_source_changed` (see [desk-setup.md](../tasks/desk-setup.md)). |

Launch keeps all PRD-change detection, tag proposal, `--no-new-tag`, and interactive tag prompts in `handle_launch_prd_change`; on change it builds config/state and calls `run_new_tag_pipeline`.

## Pipeline steps

1. Resolve bootstrap task models (`resolve_bootstrap_tasks_settings` from `[tasks]` / CLI overrides)
2. `add_tag` when `NewTagPipelineState.create_tag` is true (existing `--tag` skips add)
3. `use_tag`
4. `parse_prd` (SDK)
5. `report_after_successful_parse` (cloud assessment note when present)
6. `analyze_complexity` with `skip_if_exists=False`
7. `generate_workflow_files` with `force_workflow=False` (stale/missing only)
8. `sync_current_handover`
9. `write_last_parsed_prd`

Failures propagate as raised exceptions. Launch wraps `TasksCliError`, `BootstrapError`, and `ValueError` as `LaunchPrdChangeError`. Any `BaseException` raised during `parse_prd` (including `ParseCancelled`, SDK failures, or interrupts) calls `restore_task_store_after_parse_cancel` to roll back `currentTag` and remove any newly inserted tag key so a failed parse never leaves behind a copied task list from the previous tag (see [parse-prd-cancel-restore.md](../tasks/parse-prd-cancel-restore.md)). `ParseCancelled` is re-raised unwrapped.

## API

| Symbol | Role |
|--------|------|
| `run_new_tag_pipeline(project_root, prd_path, tag_name, bootstrap_model, config, state)` | Executes the pipeline; mutates `state.steps`. |
| `NewTagPipelineConfig` | Handover/complexity/ai-context paths, parse/analyze model overrides, optional `TaskBackend`, TTY/`assume_yes` for bootstrap settings. |
| `NewTagPipelineState` | `create_tag` flag and append-only `steps` list (e.g. `"parse-prd"`, `"handover sync"`). |

Module: `src/cyclopsctl/project_setup.py`.

## Related

- [launch-prd-change.md](../cli/launch-prd-change.md) — launch integration and tag naming
- [prd-pipeline-desk.md](../archive/prd-pipeline-desk.md) — desk setup child and tag-only gating (no parse when tag already has tasks)

Tests: `tests/test_project_setup.py` (`test_run_new_tag_pipeline_calls_steps_in_order`), `tests/test_launch_prd_change.py`, `tests/test_desk_setup.py`.