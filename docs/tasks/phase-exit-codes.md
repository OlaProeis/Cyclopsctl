# Phase stop exit codes and stderr

Phased runs stop with PRD exit codes **2–5** instead of reporting an empty queue. Cloud runs with only held tasks left stop with exit **6** (`cloud-held-exit.md`). `cyclopsctl run` and `cyclopsctl launch` (via `_run_command`) return these codes unchanged.

## Exit codes

| Stop | Code | Gate / queue state |
|------|------|---------------------|
| Gate command timeout, launch error, or phase-step limit | 2 | Gate stays `pending` |
| Gate `waiting` (human, skipped tasks, protected drift) | 3 | Nothing deferred |
| Gate `failed` (mechanical verdict) | 4 | Later phases deferred |
| Stuck (replan off or cap) | 5 | Queue as last patch left it |
| Only cloud held tasks remain | 6 | `empty_queue` false; one stdout line per held task |
| Operator interrupt | 130 | Unchanged; if gate still `pending`, an extra stop line names it |

Queue complete or cycles exhausted without a phase or cloud-held stop remains **0**.

## One-line stderr

`format_phase_run_stop_line` in `src/cyclopsctl/phase_exit.py` prints a single line:

`cyclopsctl: stop; gate <id>; phase '<name>'; state <outcome>; reason <text>; next <remediation>`

Remediation defaults:

- **waiting** (decision): `cyclopsctl phases decide --id Gx --decision continue|stop`
- **waiting** (`protected`): `cyclopsctl phases reopen --id Gx`
- **failed**: `cyclopsctl phases reopen --id Gx`
- **stuck**: adjust queue / `cyclopsctl phases status`
- **error** (pending gate): `run cyclopsctl run again`

## Wiring

| Piece | Role |
|-------|------|
| `loop.py` | Sets `RunLoopResult.phase_stop`, `phase_stop_exit`, and `phase_run_stop` on gate eval, hold, stuck cap, step limit, and cloud-held idle stop |
| `cli._run_command` | `resolve_run_exit_code(result)` after the loop; prints the stop line and returns the code |
| `errors.py` | Re-exports `PHASE_EXIT_*` and `resolve_run_exit_code` |
| `phase_exit.py` | `PhaseRunStop`, builders from `evaluate_gate` / hold / stuck |

Constants `EXIT_ERROR` / `EXIT_WAITING` / `EXIT_FAILED` in `phases/evaluate.py` align with process codes 2–4.

## Tests

- `tests/test_phase_exit_codes.py` — formatting and `resolve_run_exit_code`
- `tests/test_runner.py` — CLI integration for 3, 4, 5 and gate id in stderr