# Factory file lock (`state.py`)

Cross-process exclusive locks for factory files. Registry and listener code acquire locks only through these helpers in `cyclopsctl.state`. They are separate from `cyclopsctl.tasks.lock` (`docs/tasks/task-lock.md`): different signatures, different thread-local maps, and a different on-disk directory.

## API

```python
from cyclopsctl.state import RegistryBusy, lock_path_for, release_lock, try_lock

lock_file = lock_path_for(project_root / ".cyclopsctl" / "factory" / "registry")
# .../factory/registry.lock

held = try_lock("registry", project_root, timeout_ms=5000, retry_ms=50)
release_lock("registry", project_root)
```

| Symbol | Role |
|--------|------|
| `lock_path_for(name_path)` | Same path with `.lock` appended to the file name |
| `try_lock(name, project_root, *, timeout_ms, retry_ms) -> bool` | Exclusive lock on `.cyclopsctl/factory/<name>.lock` |
| `release_lock(name, project_root)` | Close this thread's handle; no-op when none is recorded |
| `RegistryBusy` | Exception callers raise after `try_lock` returns `False`. `try_lock` itself does not raise it |

`try_lock` creates parent directories, then retries a non-blocking OS lock every `retry_ms` milliseconds until `timeout_ms` elapses. POSIX uses `fcntl.flock(fd, LOCK_EX | LOCK_NB)`. Windows uses `msvcrt.locking` with `LK_NBLCK` (the lock file is given one byte when empty, which that API requires).

Open handles live in a `threading.local()` dict keyed by the resolved lock-file path. A second `try_lock` for the same name on the thread that already holds it returns `True` without taking the OS lock again. `release_lock` removes that entry and closes the file, which drops the OS lock. One release clears the hold even if `try_lock` returned `True` more than once. A lock taken on one thread cannot be released from another. The operating system drops the lock when the process exits; there is no stale-lock file cleanup.

## Tests

`python -m pytest tests/test_factory_registry.py -k "lock or RegistryBusy"`
