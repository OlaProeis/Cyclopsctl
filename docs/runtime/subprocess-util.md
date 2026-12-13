# Subprocess UTF-8 helpers

Windows defaults and implicit locale decoding on captured pipes can raise `UnicodeDecodeError` when child processes emit UTF-8. Cyclopsctl centralizes safe subprocess capture in `subprocess_util.py` (stdlib only — no `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge` imports) so desk-side imports stay on the lightweight boundary.

## API

| Function | Output | Decoding |
|----------|--------|----------|
| `run_text(args, *, cwd, timeout, env, input_text, creationflags)` | `CompletedProcess[str]` | `text=True`, `encoding="utf-8"`, `errors="replace"` |
| `run_bytes(args, *, cwd, timeout, env, input_bytes, creationflags)` | `CompletedProcess[bytes]` | `text=False`, raw bytes |

Both helpers call `subprocess.run(..., capture_output=True, check=False)` and coerce `None` stdout/stderr to `""` or `b""` respectively.

Optional `input_text` / `input_bytes` map to subprocess `input`. `creationflags` is forwarded for Windows console hiding.

## Usage

Prefer `run_text` when the result is logged, parsed as text, or compared as `str`. Prefer `run_bytes` when the child may emit non-UTF-8 binary or when callers decode explicitly.

Core runtime capture uses the helpers: `git_summary.py` (`_default_run_fn`, binary diffs via `run_bytes`), `task_commit.py` (NUL pathspec stdin via `run_bytes` plus hidden-console `creationflags`), `loop.py` (verify-fix diffs and worktree `rev-parse`), `parallel_schedule.py` (git runner and `git apply` stdin), `verification.py` (`taskkill` via `run_bytes`), and POSIX `ps` in `process_tree.py`.

Streaming or discarded output stays on `subprocess` directly. Bridge discovery in `sdk_bridge.py` uses `Popen` with `text=True`, `encoding="utf-8"`, and `errors="replace"`. `_taskkill_tree` keeps `subprocess.run` with stdout and stderr sent to `DEVNULL` (no text mode). CLI, audit, iteration, and factory modules are a later migration.

New code should use these helpers instead of bare `subprocess.run` with implicit encoding.

## Tests

`tests/test_subprocess_utf8.py` covers UTF-8 punctuation, invalid-byte preservation in `run_bytes`, replacement decoding in `run_text`, non-`None` streams, and stdin forwarding. Child fixtures write UTF-8 via `stdout.buffer` so Windows console encodings do not affect the assertion surface.