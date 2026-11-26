# Desk setup unit tests

`tests/test_desk_setup.py` exercises `desk_setup.py` pipeline branching and CLI logging with pytest mocks only: no Cursor SDK, subprocess, or network.

## Coverage

| Scenario | What is asserted |
|----------|------------------|
| Full setup | `get_tasks_for_tag` → `[]` calls `run_new_tag_pipeline` once with resolved `project_root`, PRD path, tag name, and `bootstrap_model` from `DeskSetupConfig` |
| Tag switch (unscored) | Non-empty tasks and `tag_has_unscored_tasks` true → `use_tag`, `analyze_complexity`, `sync_handover`; pipeline not called |
| Tag switch (all scored) | `tag_has_unscored_tasks` false → `use_tag` and `sync_handover` only |
| CLI failure | `run_new_tag_pipeline` raises → `main()` returns **1**; message and traceback append to `.cyclopsctl/logs/desk-setup-<row-id>.log` |
| Stdio redirect | `main()` and `redirect_stdio` append stdout/stderr to the row log path |
| Store helper | `TaskStore.get_tasks_for_tag` returns `[]` for missing tags and empty tag arrays |

Mocks patch `cyclopsctl.desk_setup` wrappers (`get_tasks_for_tag`, `run_new_tag_pipeline`, `use_tag`, `analyze_complexity`, `tag_has_unscored_tasks`, `sync_handover`) so `run_desk_setup` stays callable without a real task backend. See `docs/tasks/desk-setup.md` for runtime behavior.