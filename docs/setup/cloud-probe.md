# Cloud SDK probe (`scripts/cloud_probe.py`)

One-shot operator script for the [cloud executor phase](../archive/prd-cloud-executor.md). It is **not** part of the `cyclopsctl` package and is **not** run from pytest against the live API.

## Purpose

Before building cloud task execution in cyclopsctl, confirm three behaviours of the installed `cursor-sdk` that were documented but not verified:

1. A full 40-character commit SHA is accepted as `CloudRepository.starting_ref`.
2. Calling `Agent.create` twice with the same `idempotency_key` (same vs new agent id, or an error).
3. Creating a cloud agent with `repos=[]` (empty machine), when the account allows it.

Each check prints a single `CHECK N (...): PASS` or `FAIL` line (check 3 is **SKIP** unless `--empty-machine` is passed).

## Requirements

- `CURSOR_API_KEY` in the environment (project `.env` is not loaded automatically; export the key or use your shell’s dotenv workflow).
- For check 1: a pushed Git remote (`--repo-url`) and the matching full commit SHA (`--commit`).

## Usage

```bash
python scripts/cloud_probe.py \
  --repo-url https://github.com/<owner>/<repo> \
  --commit <40-char-sha> \
  --idempotency-key probe-<unique> \
  --empty-machine
```

Optional flags:

| Flag | Default | Role |
|------|---------|------|
| `--model` | omitted | Passed to `Agent.create` when non-empty |
| `--poll-seconds` | `5` | Interval between `Agent.get_run` polls |
| `--timeout-seconds` | `600` | Cancel via `Agent.cancel_run` if status stays `running` |

Process exit code is `0` only when every executed check passed (skipped check 3 does not fail the exit code).

Check 1 sends a one-line prompt asking the agent to run `git rev-parse HEAD` and compares the reply to `--commit`. Check 2 uses the same `--repo-url` (without `starting_ref`) for both idempotent creates. Check 3 calls `Agent.create` with `CloudAgentOptions(repos=[])`.

## Testability

`run_probe()` accepts injectable `create`, `send`, `get_run`, `cancel_run`, `sleep`, and `emit`, with real SDK callables as defaults (same idea as `create_agent` in `cyclopsctl.runner`).

Unit tests live in `tests/test_cloud_probe.py` (fakes only, no network). Imports add `scripts/` to `sys.path` and call `run_probe` directly.

## After a probe run

If any check prints `FAIL`, update assumptions in `docs/archive/prd-cloud-executor.md` before implementing later cloud-executor tasks.