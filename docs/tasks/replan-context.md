# Replan agent prompt assembly

Builds the dedicated gate and stuck replan agent prompts from phase definitions, runtime gate state, the task queue, and (for stuck) `tasks next` lookup reason. Does not invoke the SDK or integrate with the run loop.

## Module

`src/cyclopsctl/phases/replan_context.py`

| API | Role |
|-----|------|
| `build_gate_replan_context` | Load tag state and tasks; render gate replan prompt for `finished_phase` → `target_phase` |
| `build_stuck_replan_context` | Render stuck replan for one `target_phase`; default `lookup_reason` from `get_next_task` |
| `render_replan_gate_prompt` / `render_replan_stuck_prompt` | Render bundled templates with pre-serialized JSON sections |
| `load_replan_gate_template` / `load_replan_stuck_template` | Read `templates/replan-gate-prompt.md` and `replan-stuck-prompt.md` |
| `implementation_templates_exclude_operator_note` | Assert implementation handover templates omit gate operator notes |
| `ReplanContextError` | Missing phases, unknown phase names, or missing gate on finished phase |

## Templates

| File | Contents |
|------|----------|
| `templates/replan-gate-prompt.md` | Patch rules, read-only instruction, gate id/verdict/log tail, evidence paths, operator note (when set), finished-phase summaries, full target-phase tasks, later-phase overview, optional `{{cloud_task_rules}}` before **Patch format** |
| `templates/replan-stuck-prompt.md` | Same patch rules; stuck reason, active (non-`done`) target tasks (full), settled summaries, later phases — **no** operator note; same optional cloud rules slot |

Placeholder substitution uses `{{NAME}}` keys (same pattern as `parse_prd.py`). `max_new_tasks` is injected into the patch-rules section.

## Cloud task rules

When `[cloud] mark_tasks` is true in project-root `cyclopsctl.toml`, `build_gate_replan_context` and
`build_stuck_replan_context` fill `{{cloud_task_rules}}` via `_cloud_task_rules_for_replan`: shared
`render_cloud_task_rules(cloud.max_tasks)` from `tasks/parse_prd.py` plus a replan-only sentence that
an `add` op may set `executor`, `executorReason`, `needsRepo`, and `resultPath`, and an `edit` op may not.
When `mark_tasks` is false, the slot is empty and `_collapse_blank_lines_after_cloud_slot` keeps spacing
aligned with `tests/fixtures/replan_*_prompt_baseline.txt`. With no config file, `CloudConfig` defaults
apply (`mark_tasks` true, `max_tasks` 5). A stored parse choice in `.cyclopsctl/tasks/capability-choices.json`
with `markCloud: false` forces the slot empty even when `mark_tasks` is true; `markCloud: true` still
respects `mark_tasks = false`. Tags with no stored choice keep the TOML behavior. See `docs/tasks/parse-prd.md`
and `docs/tasks/cloud-task-rules.md`.

## Gate replan inputs (PRD)

Per `docs/archive/prd-math.md`: gate id, verdict (runtime gate state), tail of the gate log (from `logPath` or latest `.cyclopsctl/logs/gate-<id>-*.log`), operator note **only on gate replan**, `evidence` paths from `phases.json`, id/title/status for every task in the finished phase, full records for the target phase, id/title/phase for later phases.

## Stuck replan inputs

Lookup reason (explicit or from `get_next_task`), full records for target-phase tasks that are not `done`, id/title/status for `done` tasks in that phase, later-phase overview.

## Operator note isolation

Gate notes from `phases decide` are rendered only in the gate replan prompt (`## Operator note`). Stuck replan and bundled implementation templates (`current-handover-prompt.md`, `update-handover-prompt.md`, parse/analyze prompts) must not mention them; `implementation_templates_exclude_operator_note()` guards the template set in tests.

## Tests

`tests/test_replan_context.py` — gate prompt includes id, evidence, target tasks, and operator note; stuck prompt omits operator note; implementation template guard; `mark_tasks` true/false cloud block and baseline fixtures.