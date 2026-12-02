# Parallel per-session activity and plan sinks

Parallel worktree agents need their own activity and TodoWrite plan sinks so lines stay inside one dashboard pane. `make_session_factory` in `sdk_bridge.py` builds the per-run `make_session` callable used for that wiring.

## `make_session_factory`

The factory closes over run defaults (project root, API key, default activity/plan callbacks from the cycle logger, budget, stop hook, instant-retry backoff, sleep). The returned `make_session(**kwargs)` constructs a `CycleSession` and pops optional overrides the same way as `budget`:

| Keyword | When omitted |
|---------|----------------|
| `project_root` | Run default root (main checkout) |
| `on_activity` | Run-default `ActivityCallback` |
| `on_plan_update` | Run-default plan callback |
| `budget` | Run `BudgetConfig` |

Callers pass `model` (required) and, for worktree agents, `project_root=<worktree>`. A cleanup agent on main omits `on_activity` / `on_plan_update` and keeps the single-column sinks.

Parallel batch `start_agent` in `loop.py` passes per-member overrides from `ParallelMemberSinks` (`docs/runtime/parallel-member-sinks.md`). `run_cycles` still uses an inline `CycleSession` lambda; kwargs overrides follow the same pop semantics as this factory.

## `CycleSession.emit_activity_line`

`session.emit_activity_line(line)` forwards one formatted activity string to `on_activity` when set. `send_and_wait` uses the same callbacks during a live run; tests call `emit_activity_line` without starting an agent.

## Tests

`tests/test_parallel_tui.py` — `test_make_session_honors_per_session_on_activity` builds one session with a custom `on_activity` and one without, and asserts each emission hits only the matching sink.