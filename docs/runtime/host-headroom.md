# Host memory headroom (`host.py`)

Cyclopsctl retries a dead SDK bridge once, then waits for free RAM before the second retry. When the bridge dies twice in one cycle, the run stops with a host-pressure error instead of starting a third agent. Those helpers live in `host.py` so desk and other light modules can use them without importing `loop.py`.

## API

| Symbol | Meaning |
|--------|---------|
| `MEMORY_HEADROOM_MIN_FRACTION` | `0.25` — retry resumes when at least 25 % of physical RAM is available |
| `MEMORY_HEADROOM_MAX_WAIT_SECONDS` | `300.0` — give up waiting after five minutes |
| `MEMORY_HEADROOM_POLL_SECONDS` | `5.0` — interval between `memory_status()` polls |
| `wait_for_memory_headroom(...)` | Blocks via injectable `sleep_fn` until headroom or timeout; returns `True` when OK or memory is unknown, `False` on timeout |
| `memory_status()` | Same RAM snapshot used for resource defaults (Windows `GlobalMemoryStatusEx`, Linux `/proc/meminfo`, `sysconf` fallback) |

`wait_for_memory_headroom` takes a `CycleLogger`, `cycle_number`, and optional overrides for the three constants. It logs warnings on first wait, recovery, and timeout.

## Run loop wiring (`loop.py`)

- `loop` imports `wait_for_memory_headroom as _wait_for_memory_headroom` and calls it after a bridge death in `_run_cycle_with_retry` (see [`transient-retry.md`](transient-retry.md) and [`orchestrator-verification.md`](orchestrator-verification.md)).
- `MAX_BRIDGE_DEATHS_PER_CYCLE` (2) stays in `loop.py`. After the second death, `_host_pressure_error` rewraps the `AgentRunError` with an actionable message and sets **`is_host_pressure = True`** on the exception so result writers can detect host pressure without importing `loop` (`getattr(exc, "is_host_pressure", False)`).

## Import boundary

Import `cyclopsctl.host` (constants + `wait_for_memory_headroom` + `memory_status`) in modules that must stay free of `loop`, `runner`, and SDK wiring. Pipeline desk enforces that boundary in tests.

## Tests

- `tests/test_host.py` — fresh-interpreter import of `host` without `cyclopsctl.loop`; `is_host_pressure` on `_host_pressure_error`
- `tests/test_retry.py` — headroom polling, timeout, bridge-death retry and two-deaths stop