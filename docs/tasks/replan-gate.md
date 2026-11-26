# Gate replan agent

Run the dedicated gate-replan agent when a passed gate still has `replan: pending`. The run loop does not call this module yet. Stuck replans live in `replan-stuck.md`.

## Module

`src/cyclopsctl/phases/replan_gate.py`

| API | Role |
|-----|------|
| `run_pending_gate_replan` | Find the earliest pending gate replan, run it, persist the outcome |
| `find_pending_gate_replan` | Passed gate with `replan == pending`, targeting the next phase |
| `GateReplanResult` | `ran`, `outcome` (`applied` / `unchanged` / `rejected`), attempts, `continues` |
| `ReplanGateError` | Definitions or prompt could not be loaded (not a patch rejection) |

## Behavior

- Fresh agent each attempt via `create_local_agent` / `send_and_wait`. Model is `[phases] replan_model` through `resolve_replan_model`. Wall-clock and idle limits are the implementation `[budget]` values, labeled phase `gate-replan`.
- Prompt comes from `build_gate_replan_context`. The reply is parsed with `joined_assistant_text` and applied by `apply_replan_patch` against a snapshot taken before the send.
- Empty ops settle as `unchanged`. A non-empty valid patch settles as `applied` and calls `memory.record_runtime_fact` with the edited, added, and deferred ids.
- A `ReplanPatchError` is one rejection. The validation error and the rejected reply go into one repair prompt. A second rejection sets the gate replan to `rejected` and returns `continues` so the caller can enter the next phase. The queue is unchanged.
- Each finished attempt appends one `kind: gate` line through `append_replan_log` before the gate outcome is stored. The stored outcome is the settling attempt only, so a crash during the repair retry leaves `pending`.
- `AgentRunError.interrupted` cancels the run, closes the agent, and raises `RunInterruptedError`. The gate stays `pending`, `replan.jsonl` is not appended, and phase stuck counters are not touched.

## Tests

`tests/test_replan_gate.py` — one valid apply, double rejection continues, a mocked `pending` replan runs once on the next invoke, interrupt leaves `pending` with no log line.
