# Desk upgrade notice

The pipeline desk paints a yellow line under the header when an initialized project has a pending layout upgrade. `build_desk_renderable` calls `_project_upgrade_notice` after `build_header` and before the stale-code line and the queue table.

## Guard

`_project_upgrade_notice` returns `None` immediately when neither `.cyclopsctl/tasks/tasks.json` nor `.cyclopsctl/project.json` exists. That keeps an uninitialized desk from importing `cyclopsctl.upgrade`.

The only import is inside the function:

```python
try:
    from cyclopsctl.upgrade import assess_project_upgrade
    plan = assess_project_upgrade(project_root)
except Exception:
    return None
```

There is no top-level `cyclopsctl.upgrade` import in `desk_tui.py`. `tests/test_desk_import_boundary.py` still forbids SDK and run-loop modules at import time; `upgrade` itself is not on that forbidden list.

## Lines

| Plan | Text |
|------|------|
| `newer_than_installed` | `Project uses layout v{recorded} (newer than installed v{current}) — upgrade cyclopsctl` |
| `needs_upgrade` and `has_file_changes` | `Upgrade available: layout v{from} -> v{to} ({n} change(s)) — run cyclopsctl upgrade` |
| `needs_upgrade` without file changes | `Project metadata needs stamp (layout v{current}) — run cyclopsctl upgrade` |
| otherwise | no line |

`n` is `len(plan.pending)`. A missing recorded version renders as `?`.

A current `project.json` still shows **Upgrade available** when reference copies or other migrations are pending. Missing installed reference files count as pending. Advisories alone do not.

## Tests

`tests/test_desk_tui.py`: no banner without both marker files; no banner when metadata is current and reference copies match the install; yellow **Upgrade available** when `tasks.json` exists and `project.json` does not (legacy layout v1).
