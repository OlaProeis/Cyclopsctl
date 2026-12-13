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

Existing `subprocess.run` call sites are migrated in later reliability tasks; new code in cyclopsctl should use these helpers instead of bare `subprocess.run` with implicit encoding.

## Tests

`tests/test_subprocess_utf8.py` covers UTF-8 punctuation, invalid-byte preservation in `run_bytes`, replacement decoding in `run_text`, non-`None` streams, and stdin forwarding. Child fixtures write UTF-8 via `stdout.buffer` so Windows console encodings do not affect the assertion surface.