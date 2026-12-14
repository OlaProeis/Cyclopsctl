# Factory listen poll and loop

`cyclopsctl.factory.listen` runs one GitHub poll and the continuous listener loop (`docs/archive/prd-factory-01-listener.md`). CLI argument parsing and status output are out of scope.

## API

| Symbol | Role |
|--------|------|
| `ListenResult` | `events`, `issues_truncated`, `pulls_truncated` from one successful poll. |
| `ListenerBusy` | Listener lock still held after 2 seconds. Message: `factory listener already running`. |
| `listen_once(project_root, *, now, gh=None, git=None)` | Detect, config, snapshot, then `update_registry`. |
| `take_listener_lock(project_root, *, clock, sleep)` | Acquire the `listener` lock using the injected clock. |
| `listen_loop(...)` | Hold the listener lock, poll, sleep, recover errors after a registry exists. |

`gh` and `git` default to the production runners (`None` passed into `get_login`, `fetch_snapshot`, and `detect_repo`).

## `listen_once`

Order, with no registry lock held during `gh`:

1. `detect_repo` → `(owner, repo)`.
2. `load_listen_config`.
3. `load_registry` (no lock). When `repo` is a non-empty string and it differs from `owner/repo`, raise `RegistryError` (`registry is for <stored>`) and do not call `gh`.
4. `get_login`, then `fetch_snapshot`.
5. `update_registry` with `mutate` calling `apply_snapshot` (`login`, `ignoreAuthors`, `ignoreSelf` from config). `detected_repo` is `owner/repo` so the helper does not run git again.

A `gh` or `git` failure before `registry.json` exists leaves the file absent. `listen_once` does not take the listener lock.

## Listener lock

`take_listener_lock` retries `try_lock('listener', timeout_ms=0, retry_ms=0)` and sleeps `50 ms` on `clock` / `sleep` until 2 seconds elapse, then raises `ListenerBusy`. The wall-clock wait inside `try_lock` is not used, so tests can advance time without waiting.

`listen_loop` takes the lock once, on the calling thread, and `release_lock('listener', ...)` on the way out (Ctrl+C and other exits). Ctrl+C is re-raised so the CLI can exit 130.

## Loop recovery

Between polls, `listen_loop` sleeps `interval_seconds` in 1-second steps.

When `listen_once` raises and `.cyclopsctl/factory/registry.json` is missing, the error propagates. When the file exists, the loop prints the error to stderr, appends one `events.jsonl` object `{"at", "type": "error", "message"}` through `update_registry`, and continues. The message replaces newlines with spaces and is clipped to 300 characters. The registry document is rewritten unchanged (same login and stored repo are passed in so the helper does not emit a login event or a repo mismatch).
