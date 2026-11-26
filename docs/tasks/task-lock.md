# Tasks advisory lock (`tasks/lock.py`)

Cross-process serialization for `tasks.json` read-modify-write sequences and a **lightweight public API** for desk and pipeline modules that must not import the agent runtime.

## Import isolation

`import cyclopsctl.tasks.lock` loads only the lock module (plus the minimal `cyclopsctl.tasks` package init). It does **not** pull in `cursor_sdk`, `cyclopsctl.loop`, `cyclopsctl.runner`, `cyclopsctl.session`, or `cyclopsctl.sdk_bridge`. Desk code should import symbols from `cyclopsctl.tasks.lock` directly, not from `cyclopsctl.tasks.store` or the tasks CLI.

Regression: `tests/test_lock_importability.py` (subprocess `sys.modules` check).

## Public API

Exported via `__all__`:

| Symbol | Role |
|--------|------|
| `lock_path_for(path)` | Sidecar path (`tasks.json` → `tasks.json.lock`) |
| `task_store_lock(path, timeout=30)` | Context manager: blocking acquire with poll, re-entrant per thread; raises `TaskStoreLockTimeout` |
| `try_lock(path) -> bool` | Non-blocking exclusive acquire; `True` if held, `False` if another holder or open failure |
| `release_lock(path)` | Release a lock acquired by `try_lock` in this thread (same-thread re-entry on `try_lock` is a no-op success) |
| `try_lock_fd(fd) -> bool` | Non-blocking lock on an already-open descriptor (POSIX `flock` / Windows `msvcrt.locking`) |
| `unlock_fd(fd)` | Release descriptor lock from `try_lock_fd` |
| `TaskStoreLockTimeout` | Raised when `task_store_lock` exceeds `timeout` |

`task_store_lock` and `try_lock` share the same on-disk sidecar and OS primitives but use separate thread-local tracking; do not mix them on the same path in one thread without releasing first.

## Usage in the codebase

`store.py`, `tasks/cli.py`, `parse_prd.py`, and `analyze.py` wrap writes with `task_store_lock`. Phase state and replan patches also depend on the same pattern (`docs/tasks/task-store.md`, `docs/tasks/replan-patch.md`).

## Tests

- `tests/test_lock_importability.py` — import isolation, `try_lock` / `release_lock`, `__all__`
- `tests/test_phase3_structural.py` — re-entrancy, cross-thread contention, concurrent `set_task_status`