# Doctor cloud queue check

When native `.cyclopsctl/tasks/tasks.json` exists, `cyclopsctl doctor` runs a **Cloud** check that reuses `check_queue_capabilities` from `capabilities.py`. It never contacts Cursor or starts the SDK bridge beyond the existing doctor bridge preflight.

## When it runs

`run_diagnostics` resolves the active tag (`--tag` or `TaskBackend.current_tag`), reads `[cloud]` into `DoctorConfig.cloud` via `build_doctor_config`, and appends `check_cloud_queue` after the complexity report check.

## Outcomes

| Situation | Status | Detail |
|-----------|--------|--------|
| No remaining cloud tasks (`executor` not `cloud`, or status `done`/`cancelled`) | `[PASS]` | `No remaining cloud tasks` |
| Cloud tasks remain, `[cloud]` disabled (`enabled=false`) | `[NOTE]` | `N cloud task(s) remain and [cloud] is not enabled` |
| `needsRepo` cloud tasks remain, no `origin` remote | `[NOTE]` | `N cloud task(s) need the repository and there is no origin remote` |
| Cloud tasks remain and configured / origin OK | `[PASS]` | Count plus `[cloud] is enabled` |

Warnings use `informational=True` with `passed=True`, so doctor still exits **0** when only Cloud NOTEs appear (same convention as an empty queue on **Backend next**).

Both warnings can appear in one semicolon-separated detail when `[cloud]` is off and `needsRepo` tasks lack `origin`.

## Remediation

`remediation_for_check` on **Cloud** NOTE rows suggests enabling `[cloud]` in `cyclopsctl.toml` or adding a Git `origin` remote. Plain and Rich output use the shared **Remediation** line.

## Related

| Symbol | Module |
|--------|--------|
| `check_cloud_queue` | `doctor.py` |
| `check_queue_capabilities` | `capabilities.py` |
| `parse_cloud_config` / `DoctorConfig.cloud` | `config.py` |

See also: `docs/cli/doctor-cli.md`, `docs/tasks/capabilities.md`, `docs/tasks/cloud-config.md`.

Tests: `tests/test_doctor.py` (cloud warn cases).