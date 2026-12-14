# Iteration section on attempt implementation prompts

When the selected task has `attempt` ≥ 1, cyclopsctl appends a `## Iteration` block to the implementation body (after resume notes, before `compose_agent_prompt`). Scaffold tasks are unchanged.

## Where it lives

| Piece | Location |
|-------|----------|
| Section renderer | `render_iteration_implementation_section`, `append_iteration_section_to_implementation_prompt` in `prompt.py` |
| Loop wiring | `_append_iteration_context_to_implementation_prompt`, `task_attempt` on `_run_implementation_phase` in `loop.py` |

The tag objective comes from `load_objective` for `_iteration_tag(config, lookup) or config.tag`. When there is no objective, the handover body is sent unchanged.

## Section contents

- Measure command (always) and check command (only when `objective.check` is set)
- Screen command (only when `objective.screen` is set)
- Direction phrase (`higher is better` / `lower is better`)
- Confirm runs with median confirmation note (only when `confirm_runs > 1`)
- Minimum improvement / `min_delta` (only when `min_delta > 0`)
- Budget `spent / max_cost` via `total_cost(measurements)` (only when `max_cost` is set)
- Protected paths (`DO NOT MODIFY`) and preserved artifact paths (comma-separated globs) when configured on the objective
- Attempt number, winning score (`none` when no `best`), latest measurement JSON (`{}` when empty)
- Current hypothesis and strategy when set on the render call, or loaded from `.cyclopsctl/iteration-planner-meta.json` when `project_root` and `tag` are passed into `append_iteration_section_to_implementation_prompt` (written by `advance_iteration` after each planner run)
- Worktree note, cyclopsctl-owned measure after the task, and do-not rules (no commit, no `.cyclopsctl` edits, no `cyclopsctl tasks set-status`)
- Bundled research or Lean domain guidance (`iteration-domain-research.md` / `iteration-domain-lean.md`) appended after the do-not rules when `objective.domain` is `research` or `lean`

Cyclopsctl does not run measure during the agent session; scoring stays in `advance_iteration` after implementation.

## Tests

- `tests/test_iteration_prompt.py` — section fields, omitted check and optional v2 lines at defaults, configured screen/confirm/min_delta/budget, protected/preserve paths, hypothesis/strategy and planner-meta load, research/lean domain snippets, min direction, empty best/measurements
- `tests/test_iteration_loop.py` — attempt cycle implementation prompt includes `## Iteration`

Attempt cycles still skip verify, update, and per-task commit (`docs/tasks/iteration-cycle-hook.md`).