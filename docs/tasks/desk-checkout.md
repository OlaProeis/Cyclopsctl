# Desk checkout rule and host-pressure wait

`checkout_busy` and `pump_waiting_actions` in `desk.py` keep the desk from spawning a second run on the same checkout, and they hold a `host_pressure` restart until free RAM recovers. `handle_restart_request` still applies remaining cycles and restart limits only. It does not poll memory or locks. `run_desk` does not call the pump yet.

## Checkout

`checkout_busy(desk_dir) -> bool` is true when any `runs/<run-id>.lock` is held. Each lock is probed with non-blocking `try_lock` on the anchor (the path without `.lock`). A lock this call acquires is released immediately. An empty or missing `runs/` directory is not busy.

`s` and `g` go through `start_all_queued` and `start_selection` (`dispatch_start_key`). While the checkout is busy they return the inline string `checkout is busy` and do not start rows. Pass `is_busy` in tests instead of touching lock files.

## Waiting actions

`PendingAction` is either `restart` (with `host_pressure`) or `advance` (`finished_row_id`). `pump_waiting_actions` walks that in-memory list:

| Checkout | Action |
|----------|--------|
| Busy | The action stays on `waiting_actions` for the next tick. No spawn, including crash restarts. |
| Free, `advance` | `_advance_pipeline` when both spawn callables were injected. |
| Free, `restart` and not `host_pressure` | `handle_restart_request`. |
| Free, `host_pressure` | Memory wait, then `handle_restart_request` only if headroom returns in time. |

The list is not written to `queue.json`.

## Host-pressure memory wait

Before a `host_pressure` replacement, the pump polls `memory_status()` until `available_fraction` is greater than `MEMORY_HEADROOM_MIN_FRACTION` (same fraction as the run loop). `None` (memory unknown) is treated as ready. The poll interval is `MEMORY_HEADROOM_POLL_SECONDS`.

`clock`, `memory_status`, `sleep_fn`, and `checkout_busy_fn` are injectable. Elapsed time is `clock()` minus the stamp taken at the start of this wait. If it exceeds **600 seconds**, the row or manual run becomes `crashed`, `last_event` is `memory headroom wait exceeded 10 minutes`, and the pipeline is cleared when that row is listed. No replacement is spawned.

## Tests

`tests/test_desk.py` — see [desk-checkout-tests.md](../testing/desk-checkout-tests.md): subprocess run-lock probe, injected `is_busy` for `s`/`g`, busy-then-clear deferred restart, and scripted `memory_status` / `clock` for headroom wait and the 600-second crash cap.
