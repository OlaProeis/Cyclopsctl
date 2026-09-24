# Run budget (per-phase time limits)

Wall-clock and idle limits for every agent send during `cyclopsctl run`. Without them the only bound on an implementation run was the 1-hour bridge read timeout, which was then classified as *transient* and restarted the task with a fresh agent — the root cause of multi-hour test loops.

## Configuration

| Setting | Default | CLI | Meaning |
|---------|---------|-----|---------|
| `implementation_timeout_minutes` | `120` | `--implementation-timeout-minutes N` | Hard deadline for one implementation send |
| `update_timeout_minutes` | `20` | `--update-timeout-minutes N` | Hard deadline for the update send (also used for the fact nudge) |
| `idle_timeout_minutes` | `30` | `--idle-timeout-minutes N` | Cancel when no stream event arrives for this long |
| `test_timeout_minutes` | `15` | `--test-timeout-minutes N` | Advisory budget rendered into the handover's **Test & Resource Budget** block |

`0` disables a limit. TOML (`cyclopsctl.toml.example`):

```toml
[budget]
implementation_timeout_minutes = 120
update_timeout_minutes = 20
idle_timeout_minutes = 30
test_timeout_minutes = 15
```

## Behavior

`runner.send_and_wait` runs `run.wait()` on a worker thread and polls once per second (`_wait_with_watchdog`). The main thread checks three things:

1. **Deadline** — elapsed time since send exceeds the phase timeout.
2. **Idle** — no activity event (`consume_run_activity` feeds `_ActivityClock.observe`) for `idle_timeout_minutes`, **unless a tool call is open**. A `tool-call-started` / `partial-tool-call` / `tool_call(status=running)` event marks the run busy; any later event (`tool-call-completed`, text, thinking) clears it. A 40‑minute `cargo test` or VM build therefore does not trip the idle limit — only the wall-clock deadline bounds it. A hang right after a tool starts is still caught by the phase deadline.
3. **Stop requested** — the interrupt controller asked to stop (Ctrl+C).

On breach the runner calls `run.cancel()` (best effort) and raises `AgentRunError(kind=RUN, result_detail="budget exceeded: …", budget_exceeded=True)`. A non-empty `result_detail` means the failure is **never retried**: neither same-agent continue nor a fresh-agent retry runs. The loop records an automatic project fact (`auto`, `runtime`, `budget` tags) so the next attempt at that task sees the warning in its prompt (see `docs/workflow/ai-context-injection.md`).

The budget summary is logged once at run start together with the effective resource caps.

### Update-phase breach degrades to orchestrator bookkeeping

The update phase is bookkeeping only; when its agent overruns the budget (usually by re-running the test suite it was told not to run) the implementation is already finished and on disk. Instead of failing the cycle and re-implementing the task from scratch on the next launch, `loop._run_single_cycle` absorbs a `budget_exceeded` update failure: it logs a warning, records a runtime fact (`budget`, `update` tags), then runs the normal post-update steps itself — `_reconcile_task_status_after_update` sets the task `done` and `write_next_handover` advances the handover. Docs and facts the agent would have written are skipped. Interrupts and other update failures still propagate. Under `--strict-handover` the missing `set-status` still raises `HandoverVerificationError`.

### Bridge RPC timeout follows the budget

`run.wait()` is one long bridge RPC. If the bridge read timeout (default 1 h, `CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS`) is shorter than a phase deadline, the transport gives up first; that `ReadTimeout` is classified as a *transient* startup failure and triggers a fresh-agent retry that redoes the work. `cli.py` therefore installs a floor before the bridge starts: `sdk_bridge.configure_bridge_timeout_floor(bridge_timeout_floor_from_budget((impl, update)))` = longest enabled phase deadline + 15 min. `resolve_bridge_client_timeout` uses `max(default, floor)` unless the env var is set explicitly (an explicit value, including `0` to disable, still wins). With all phase deadlines disabled no floor is derived and the operator must set the env var.

## Handover block

`prompt.render_test_budget_block` renders a `## Test & Resource Budget` section into every synced handover:

- the verification command and the advisory test time budget,
- "targeted tests first, full suite at most once, stop and report when the suite exceeds budget",
- the effective env caps from `[resources]` so the agent does not override them,
- an optional `## Manual Verification (not run by agent)` section when the task carries `manualVerification`.

`templates/parse-prd-prompt.md` asks the parse model for automated, local, bounded `testStrategy` values and to move VMs, containers, e2e/soak suites into `manualVerification`.

## Modules

| Module | Role |
|--------|------|
| `budget.py` | `BudgetConfig`, `RunBudget`, `parse_budget_config`, `format_budget_summary` |
| `runner.py` | `_ActivityClock` (tool-aware idle), `classify_tool_call_event`, `_wait_with_watchdog`, `AgentRunError.budget_exceeded` |
| `session.py` | Passes `budget.for_phase(...)` and `stop_requested` to the runner; `cancel_active_run` |
| `loop.py` | Startup summary, budget-breach runtime fact, `_should_degrade_update_breach` |
| `sdk_bridge.py` | `configure_bridge_timeout_floor`, `bridge_timeout_floor_from_budget`, `resolve_bridge_client_timeout` |
| `prompt.py` | `HandoverTestBudget`, `render_test_budget_block` |
| `config.py` / `cli.py` | `[budget]` parsing and `--*-timeout-minutes` flags; bridge timeout floor before bridge start |
| `workflow_gen.py` | `update_prompt_runs_tests` staleness heuristic for update prompts that re-run tests |

## Tests

- `tests/test_budget.py` — parsing, watchdog deadline/idle/stop cancellation, session wiring
- `tests/test_queue_recovery.py` — tool-aware idle (open tool call suspends idle, completion re-arms it), update-breach bookkeeping, bridge timeout floor, stale update prompt detection
- `tests/test_test_policy.py` — handover block rendering, `manualVerification`, verification command preservation
- `tests/test_auto_memory.py` — budget breach records a runtime fact
