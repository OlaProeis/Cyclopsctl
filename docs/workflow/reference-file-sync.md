# Installed reference file sync

`prd.example.md`, the cyclopsctl Cursor skill, and the agent-workflow rule are copied into a project at init. Later package changes do not reach those copies on their own. Doctor, launch, and `cyclopsctl run` compare them to the templates in the cyclopsctl package that is executing and rewrite only the copies that differ.

## Files

| Project copy | Template in the running package |
|--------------|----------------------------------|
| `prd.example.md` | `templates/prd.example.md` |
| `.cursor/rules/cyclopsctl/agent-workflow.mdc` | `templates/cursor-rules/cyclopsctl/agent-workflow.mdc` |
| `.cursor/skills/cyclopsctl/SKILL.md` | `templates/skills/cyclopsctl/SKILL.md` |

`{{PROJECT_ROOT}}`, the absolute project root, and `--project-root .` are the same spelling for this check. A copy that differs only by that spelling, or only by CRLF line endings, is not rewritten. When the text itself differs, a file that already uses `.` keeps `.`; a new file gets the absolute project root. `prd.md` and `cyclopsctl.toml` are not part of this set.

The templates are read from the package next to `workflow_gen.py`. An editable install of this tree uses this tree. An older `pip` install uses that install's templates, not a newer checkout.

## Surfaces

| Entry | Behavior |
|-------|----------|
| `cyclopsctl doctor` | When `tasks.json` exists. `[NOTE]` lists paths that were written. `[PASS]` when every copy already matches. |
| `cyclopsctl launch` | Same check, shown in the doctor table on the launch overview. |
| `cyclopsctl run` | Same rewrite before preflight when `tasks.json` exists. Prints the update line only when a file was written. A write error is a warning and the run still starts. |

A second launch in the same project does not write the files again.

## Implementation

| Symbol | Module | Role |
|--------|--------|------|
| `INSTALLED_REFERENCE_FILES` | `workflow_gen.py` | Template path and project path for each copy |
| `sync_installed_reference_files` | `workflow_gen.py` | Compare and write; returns the paths written |
| `detect_outdated_reference_files` | `workflow_gen.py` | Same compare, no writes; returns paths that are missing or differ |

The `reference-files-sync` upgrade migration calls the read-only detector, then `sync_installed_reference_files`. See `docs/tasks/upgrade-reference-files.md`.
| `check_installed_reference_files` | `doctor.py` | Doctor / launch row **Reference files** |
| `_sync_reference_files_at_run` | `cli.py` | Run-start rewrite and the one update line |
