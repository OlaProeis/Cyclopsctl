# Doctor project version check

`cyclopsctl doctor` and launch preflight call `check_project_version` in `run_diagnostics` before brownfield readiness (and therefore before `check_installed_reference_files` rewrites reference copies). The check is read-only: it uses `assess_project_upgrade` and does not apply migrations.

## When it appears

The row is omitted when the project has neither a native task store nor `.cyclopsctl/project.json`.

| Outcome | Doctor table |
|---------|----------------|
| Stamped layout matches this install and `cyclopsctlVersion` matches | `[PASS] Project version` |
| Layout newer than this install | `[NOTE]` — upgrade the installed package before running tasks |
| Legacy v1 (tasks present, no `project.json`) or other pending upgrade | `[NOTE]` — `cyclopsctl upgrade --project-root <root>` |
| Layout current, `cyclopsctlVersion` differs | `[NOTE]` — `cyclopsctl upgrade` to refresh project metadata |
| Corrupt `project.json` | `[FAIL]` — detail `project.json: <error>`; exit code 2 |

NOTE rows stay `passed=True`, so a legacy project still exits 0 when every other check passes. Pending migration ids are listed in the detail (`pending: …`). Advisories from `assess_project_upgrade` do not change this row.

## Related

| Symbol | Module |
|--------|--------|
| `check_project_version` | `doctor.py` |
| `assess_project_upgrade` | `upgrade.py` |

See also: `docs/cli/doctor-cli.md`, `docs/cli/upgrade-cli.md`.
