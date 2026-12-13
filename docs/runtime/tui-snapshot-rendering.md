# TUI Snapshot Rendering & Thread Safety

`src/cyclopsctl/tui.py` guards `RunDashboardState` with a dedicated `threading.RLock` and renders Rich frames exclusively from deeply immutable snapshots so background timer repaints never race with worker-thread mutations.

## Snapshot Data Model
- `PlanItemSnapshot`: frozen dataclass (`id`, `content`, `status` as plain `str`).
- `PaneSnapshot`: frozen dataclass holding one parallel pane's member metadata, phase, detail, log name, monotonic timestamps, `activity_lines: tuple[str, ...]`, and `agent_plan_items: tuple[PlanItemSnapshot, ...]`.
- `DashboardSnapshot`: frozen dataclass containing only plain immutable Python values (`str`, `int`, `float`, `bool`, `None`, `tuple[...]`).
- `RunDashboardState.snapshot() -> DashboardSnapshot` acquires `self._lock` and copies all mutable lists, dicts, queue strip fields, cloud checks, and parallel panes into a `DashboardSnapshot`.

## Locking & Lock Ordering
- Every method and property on `RunDashboardState` acquires `self._lock`.
- `RichCycleLogger` methods acquire `self.state._lock` around state mutations and release it **before** calling `self._refresh()`, preventing lock-ordering deadlocks with `DashboardDisplay._lock`.
- `render_dashboard()` accepts either `RunDashboardState` (calling `.snapshot()`) or `DashboardSnapshot` and builds fresh Rich `Table`/`Panel`/`Text` objects without touching live mutable state.

## Verification Tier Labels
`format_suite_step_label` distinguishes:
- `Targeted verification (<N> file(s))` when `suite_tier == "targeted"` (using `suite_targeted_files`)
- `Full verification (cyclopsctl)` (default)
- `Tag-final full verification` when `suite_tier` is `"tag-final"` / `"tag_final"`

## Repaint Error Boundary
`DashboardDisplay._repaint()` catches any rendering exception, sets `live_disabled = True`, stops the background refresh thread, restores stdio proxies, shows the cursor, writes a plain fallback status line to stderr, and invokes an optional `on_disable(exc)` callback (which `managed_cycle_display` uses to re-enable plain logs on `RichCycleLogger`). Subsequent `refresh()` calls are no-ops and `inject_above()` writes plain lines directly to stderr.
