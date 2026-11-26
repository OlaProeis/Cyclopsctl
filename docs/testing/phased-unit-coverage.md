# Phased gates and replan — unit test coverage

Targeted pytest modules that cover `docs/archive/prd-math.md` **Tests** bullets without duplicating the Math-shaped acceptance suites in `test_phase_acceptance_*.py` or the loop integration in `test_phase_loop.py`.

## When to extend which file

| PRD theme | Module | Role |
|-----------|--------|------|
| Gate mechanical evaluation | `tests/test_gate_evaluate.py` | `evaluate_gate` in isolation (pass/fail/timeout/waiting, brake, env vars). |
| Gate replan agent | `tests/test_gate_evaluate.py` (unchanged) + `tests/test_replan_gate.py` | Orchestration via `run_pending_gate_replan` with injected agents. |
| Operator CLI | `tests/test_phases_cli.py` | `cyclopsctl phases decide` / `reopen` and handover/replan prompt boundaries. |
| Prompt assembly | `tests/test_replan_context.py` | Template rendering; `implementation_templates_exclude_operator_note()`. |
| Patch apply / drift | `tests/test_replan_patch.py` | `apply_replan_patch`, snapshot restore, validation rejects. |

Acceptance scenarios (unattended full run, G1 fail/reopen, human G0, stuck cap) stay in `test_phase_acceptance_*.py`. Loop-level “second run exits 4 without command” remains in `test_phase_loop.py`; `test_gate_evaluate.py` holds the same contract at the evaluate API.

## PRD bullets covered here (task 35)

**Replan agent writes `tasks.json`**

- `test_replan_gate.py::test_agent_tasks_json_write_is_reverted_and_patch_rejected` — fake `send_fn` mutates `tasks.json` before a valid JSON patch; both attempts record `rejected`, bytes match pre-run snapshot, `replan.jsonl` cites drift.

**Operator decide note**

- `test_phases_cli.py::test_decide_note_absent_from_implementation_prompt_snapshot` — after `phases decide --note`, bundled implementation templates pass `implementation_templates_exclude_operator_note()`; synced handover, `render_synced_handover` for a task, and `compose_agent_prompt` omit the note; `build_gate_replan_context` includes it.

**Failed gate not re-evaluated**

- `test_gate_evaluate.py::test_failed_gate_second_evaluate_does_not_run_mechanical` — first call sets `failed`; second returns `unchanged` and the mechanical runner is never invoked again.

## Targeted run

```bash
python -m pytest tests/test_replan_gate.py tests/test_phases_cli.py tests/test_gate_evaluate.py -q
```