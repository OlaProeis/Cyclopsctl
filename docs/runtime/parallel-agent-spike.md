# Two-agent bridge spike

`src/cyclopsctl/parallel_spike.py` is a **gate** for the parallel local-tasks track (`docs/archive/prd-parallel.md`). It proves one cyclopsctl process can run two local Cursor agents through a **single** `managed_sdk_bridge` context, without starting a second bridge. Worktree batch scheduling stays out of scope; after the spike passes manual verification, config may accept `max_agents` `2` or `3` (`docs/setup/git-parallel-config.md`).

## API

| Symbol | Role |
|--------|------|
| `run_parallel_agent_spike` | Core spike: one bridge, two sequential `Agent.create` + `send_and_wait` one-line prompts |
| `ParallelSpikeResult` | `agent_ids`, `cwd_a`, `cwd_b` on success |
| `ParallelSpikeError` | Invalid workdirs, first-agent failure, or main checkout changed |
| `CannotHostSecondAgentError` | Second `Agent.create` failed; **no** second bridge attempted |
| `SPIKE_ONE_LINE_PROMPT` | Default one-line prompt for both agents |

### Workdir rules

Both agent `cwd` paths must resolve to directories **outside** the main checkout (sibling dirs are fine; paths inside the repo tree are rejected). The main checkout fingerprint is captured before the bridge opens and compared after both runs via `git_summary.worktree_changed_since` (same helper as run observability).

### Injection hooks

Tests and future wiring can pass `create_agent`, `send_fn`, `wait_fn`, and `bridge_manager` (defaults to `managed_sdk_bridge`). The spike does not read `[parallel] max_agents`; allowed values (`1`–`3`) are enforced only at config load (`docs/setup/git-parallel-config.md`).

## Manual verification

```bash
python -m cyclopsctl.parallel_spike --project-root <main-checkout>
```

Optional `--workdir-a`, `--workdir-b`, and `--model`. When workdirs are omitted, the module creates sibling directories `.cyclopsctl-parallel-spike-a` and `.cyclopsctl-parallel-spike-b` under the checkout’s parent. Loads `CURSOR_API_KEY` from `<project-root>/.env` when present.

Exit **0** prints agent ids and cwd paths; exit **1** prints a failure reason on stderr.

## Tests

`tests/test_parallel_spike.py` — injected factory asserts two `LocalAgentOptions.cwd` values outside the checkout, unchanged checkout fingerprint, and `CannotHostSecondAgentError` with exactly one bridge context when the factory refuses a second agent.

## Related

- `docs/runtime/agent-session.md` — `create_local_agent`, `send_and_wait`, Windows bridge bootstrap
- `docs/setup/git-parallel-config.md` — `[parallel] max_agents` validation (`1`–`3`)