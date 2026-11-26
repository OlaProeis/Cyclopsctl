# Desk checkout and host-pressure wait tests

`tests/test_desk.py` covers `checkout_busy`, `start_all_queued` / `start_selection`, and `pump_waiting_actions` (deferred restarts and `host_pressure` memory wait). One subprocess holds a real run lock for `checkout_busy`; everything else uses injected `is_busy`, `checkout_busy_fn`, `memory_status`, and `clock`. No SDK or network.

Runtime behavior is documented in `tasks/desk-checkout.md`.

## Helpers

| Helper | Role |
|--------|------|
| `_hold_run_lock` | Subprocess acquires `runs/<run-id>.lock` until a sentinel file is removed |
| `_pump_host_pressure` | Minimal queue plus `PendingAction(..., host_pressure=True)` into `pump_waiting_actions` |
| `_scripted_clock` | Monotonic stamps for memory-wait and crash-cap cases |

## Cases

| Test | Asserts |
|------|---------|
| `test_checkout_busy_follows_subprocess_lock` | `checkout_busy` is true while another process holds the lock, false after release |
| `test_start_all_queued_returns_error_when_busy` | Injected busy → `checkout is busy` for `s` and `g`; free checkout → `None` |
| `test_pending_restart_fires_when_checkout_clears` | `pump_waiting_actions` keeps a deferred restart while checkout busy; spawn on second tick when clear |
| `test_host_pressure_waits_until_memory_recovers` | Two low `MemoryStatus` readings, then sufficient headroom → `handle_restart_request` spawn once |
| `test_host_pressure_wait_crashes_after_ten_minutes` | Always-low memory and clock past 600 s → row `crashed`, pipeline cleared, no spawn |