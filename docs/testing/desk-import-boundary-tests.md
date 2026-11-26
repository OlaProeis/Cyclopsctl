# Desk module import-boundary tests

`tests/test_desk_import_boundary.py` guards the desk sidecar stack so a bare `python -m cyclopsctl.desk` (and importing desk support modules from tooling) never pulls in the agent runtime at import time.

## Forbidden modules

Each test spawns a **fresh interpreter** and asserts none of these appear in `sys.modules` after a single import:

| Module | Why |
|--------|-----|
| `cursor_sdk` | SDK / bridge bootstrap |
| `cyclopsctl.loop` | Run orchestration |
| `cyclopsctl.runner` | Agent lifecycle |
| `cyclopsctl.session` | Cycle session |
| `cyclopsctl.sdk_bridge` | Windows bridge |

## Modules under test

| Import target | Notes |
|---------------|--------|
| `cyclopsctl.desk` | Supervisor process |
| `cyclopsctl.desk_run` | Run-side registration (CLI integration) |
| `cyclopsctl.desk_queue` | Queue JSON |
| `cyclopsctl.desk_tui` | Rich TUI |

Each subprocess uses a 10 s timeout; the parametrized test is cross-platform.

## Keeping the boundary

Desk code must not import `task_selection`, `errors`, or `interrupt` at module level (`desk.py`, `desk_run.py`). `desk_tui` lazy-loads routing, `TaskStore`, and tag helpers; `propose_tag_name` / `slugify_tag_name` are **module-level lazy wrappers** so `tests/test_desk_tui.py` can `monkeypatch` them without eager `project_setup` imports.

`desk_setup.py` is intentionally out of scope (may use SDK during setup runs).

See also `docs/tasks/desk-process.md`, `docs/tasks/desk-run.md`, `docs/tasks/desk-tui.md`, and `docs/tasks/task-lock.md`.