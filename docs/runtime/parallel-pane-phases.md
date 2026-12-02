# Parallel pane phases

`RunDashboardState.set_member_phase(task_id, phase, detail)` updates one split pane. Unknown task ids are ignored. The batch loop does not call this yet. Per-pane activity and plans use `append_member_activity` and `set_member_plan` (`docs/runtime/parallel-pane-activity.md`).

`detail` is one string:

| Phase | `detail` |
|-------|----------|
| `parked` | `breach` or `conflict`, a newline, then one repo-relative path per line |
| `verifying` | Log file name only (stored as `log_name`) |
| `ready-to-land` | `verify-failed` or empty |
| `update` | `failed` or empty |
| `done` | `not committing` or empty |

## Phase line

The `Phase` row is the phase name. Parked appends ` · {reason}` and one path per following line. Verifying appends ` · {log name}`. `done` with `not committing` appends that phrase.

## Steps

Icons match the single-column dashboard: ○ pending, ● running, ✓ done, ✗ failed.

| Step | When |
|------|------|
| Implementation | ● only in `implementing`. ✓ in every later phase, including a pane that starts in `ready-to-land`. |
| Full verification (cyclopsctl) | Hidden when `parallel_verification_due` is false, and while the pane is `implementing`. Otherwise ○ in `waiting to verify`, ● in `verifying` and `verify-fix` (elapsed since that pane entered the suite, plus `log_name`), ✓ from `ready-to-land` onward, ✗ for a breach park or `ready-to-land` / `verify-failed`. |
| Update | Hidden until `ready-to-land`. ● only in `update` without `failed`. ✗ when `update` detail is `failed` (phase stays `update`). ✓ in `done`. A breach park hides it. A conflict park shows ○. |

## Heartbeat

Each pane uses `render_idle_heartbeat` with `PANE_HEARTBEAT_PHASES` (`implementing`, `verifying`, `verify-fix`, `update`) and that pane's `last_activity_monotonic`. The idle threshold is `HEARTBEAT_IDLE_THRESHOLD_SECONDS` (15s). `waiting to verify`, `ready-to-land`, `parked`, and `done` show no heartbeat.

`set_member_phase` stamps the pane activity clock. Entering `verifying` or `verify-fix` also stamps `verify_started_monotonic` for the suite elapsed label.

## Tests

`tests/test_parallel_tui.py` covers the verifying log line, breach and conflict parks, `verify-failed`, `not committing`, a ready-to-land start, and heartbeat only on the four active phases.
