# Factory registry load, update, and events log

Locked read/write for `.cyclopsctl/factory/registry.json` and append-only `events.jsonl`. Pure merge logic stays in `apply_snapshot` (`docs/tasks/factory-registry-apply-snapshot.md`). Locks use `try_lock` / `release_lock` in `cyclopsctl.state` (`docs/tasks/factory-file-lock.md`).

## Paths

| File | Role |
|------|------|
| `.cyclopsctl/factory/registry.json` | Version-1 registry document |
| `.cyclopsctl/factory/events.jsonl` | One JSON object per line, UTF-8, newline-terminated |
| `.cyclopsctl/factory/registry.lock` | Exclusive lock for writers (`try_lock("registry", ...)`) |

## `load_registry`

`load_registry(project_root: Path) -> dict | None` in `cyclopsctl.factory.registry`.

- Missing file → `None` (no lock).
- Present but invalid JSON, non-object root, or `version != 1` → `RegistryError`.

Read-only callers (for example `factory status`) use this and do not take the registry lock.

## `update_registry`

`update_registry(project_root, mutate, *, now, login, detected_repo=None) -> list[dict]`

1. Refuse a nested call on the same thread with `RuntimeError` before locking. `try_lock` is re-entrant per thread; nested `update_registry` would release the outer hold on the first inner `release_lock`.
2. `try_lock("registry", project_root, timeout_ms=5000, retry_ms=50)`; on timeout raise `RegistryBusy` (imported from `cyclopsctl.state`).
3. Load with `load_registry`. When the document’s non-empty `repo` differs from `detected_repo` (argument or `detect_repo()` → `owner/repo`), raise `RegistryError` with `registry is for <repo>`.
4. When the file existed, deep-copy it for `mutate`. If stored `login` differs from the `login` argument, prepend `{"type": "login", "login": "<new>"}` to the returned events and set `login` on the copy before `mutate`.
5. Call `mutate(doc_or_none)`. Missing file passes `None`. `mutate` does no I/O. An exception releases the lock and writes nothing.
6. Resolve the document to save: if `mutate` returns `(document, events)`, use that document; if it returns only `list[dict]`, use the in-place mutated copy (or an empty version-1 shell when the file was absent).
7. `write_atomic` on `registry.json`, then append each event as one JSON line to `events.jsonl` while still holding the lock.
8. `release_lock` and return all events (login prefix plus mutate events).

Callers supply `login`; auto-detection is not done here. `apply_snapshot` and listen wiring are described in `docs/archive/prd-factory-01-listener.md`.

## Errors

| Type | Module | When |
|------|--------|------|
| `RegistryError` | `cyclopsctl.factory.registry` | Invalid on-disk registry or repo mismatch |
| `RegistryBusy` | `cyclopsctl.state` | Registry lock not acquired within 5 seconds |

## Tests

`python -m pytest tests/test_factory_registry.py -k "update_registry or nested or mutate_raises or sequential_keys or RegistryBusy or events_jsonl or load_registry"`