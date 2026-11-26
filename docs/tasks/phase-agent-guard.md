# Phase JSON agent guard

Keeps operator-owned phase files out of agent hands during cyclopsctl task cycles (`docs/archive/prd-math.md`).

## Agent session marker

`CYCLOPSCTL_AGENT_SESSION=1` is set for the lifetime of `managed_sdk_bridge` (`sdk_bridge.py`): apply on context enter, clear in `finally` via `apply_agent_session_env` / `clear_agent_session_env` in `resources.py`. The bridge and every command the agent runs inherit `os.environ`, but the flag is removed when the bridge context exits so in-process pytest or a follow-up operator CLI in the same parent process is not blocked.

`phases decide` and `phases reopen` refuse when the variable is set (`phases/operator.py`). See `docs/tasks/phases-cli.md`.

## Phase file snapshots

`src/cyclopsctl/phases/agent_guard.py` byte-snapshots `.cyclopsctl/tasks/phases.json` and `phase-state.json` at cycle start. After implementation and after update, `guard_phase_files_after_agent_activity` compares on-disk bytes to the snapshot and restores with a warning (same pattern as handover guard in `verify.py`). Missing files at cycle start are recorded as `None` and restored by deleting any file the agent created.

## Run loop wiring

`loop.py` (`_run_single_cycle`):

1. `capture_phase_files_snapshot` alongside handover snapshots (before the agent).
2. `_record_protected_hashes_at_cycle_start` — loads phased config for the run tag, calls `record_protected_hashes_at_cycle_start`, and `save_phase_state` when new protected digests are recorded (see `docs/tasks/gate-protected.md`).
3. `guard_phase_files_after_agent_activity` after implementation and again after update.

Operators may edit `phases.json` between runs; agents must not touch either JSON file during a cycle.

## Tests

`tests/test_phase_agent_guard.py` — env apply/clear, byte restore, full-cycle restore, subprocess refusal of `phases decide`/`reopen` with `CYCLOPSCTL_AGENT_SESSION=1`.