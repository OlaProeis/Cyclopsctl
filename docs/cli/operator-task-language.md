# Operator task language (launch, desk, summary)

Distinct-task budgeting uses **task** wording in interactive surfaces while CLI flags and desk queue JSON keep legacy **`cycles`** names for compatibility. See `docs/runtime/distinct-task-budget.md` and `docs/cli/run-task-budget-flags.md` for the run budget; this doc covers prompts and labels only.

## Interactive launch (`launcher.py`)

| Surface | Wording |
|---------|---------|
| Default count prompt | `How many tasks to complete` (default `min(pending, 5)` unless iteration is open — see below) |
| Scored loop, scaffold still pending | `How many scaffold tasks to complete (pending scaffold: N; these tasks are the scaffold)` |
| Scored loop, scaffold finished | `How many tasks to complete (scaffold is finished; the scored loop starts next)` |
| Confirmation | `Start N task(s)?` / `Start 1 task?`, with scaffold variants `Start N scaffold task(s)?` and scored-loop-specific lines |

Helpers: `_cycle_count_prompt`, `_format_cycles_confirm_message`, `_task_budget_label`, `_scaffold_task_budget_label`. The assembled `run` argv still passes `--cycles` (same numeric budget as `--tasks`).

## Pipeline desk TUI (`desk_tui.py`)

| Surface | Wording |
|---------|---------|
| Add-row budget prompt (`_prompt_cycles`) | `Tasks (positive integer or all) [all]: ` |
| Manual-run display | `{n} tasks` in Rich and plain lines |

**Unchanged on disk:** `queue.json` / row models still use `cycles` and `cycles_requested`; only operator-visible strings moved to **tasks**.

## Post-run summary table (`tui.py`)

Rich verification cells use `_verification_style` on the normalized result token:

| Result | Style |
|--------|--------|
| passed / failed / interrupted | green / red / yellow (existing) |
| `reopened` | `[yellow]reopened[/yellow]` |
| `recovered` | `[cyan]recovered[/cyan]` |

Plain summary mode prints the raw verification string without Rich markup.

## Tests

- `tests/test_launcher.py` — interactive prompt and confirm strings
- `tests/test_desk_tui.py` — `Tasks` prompt prefix; row `cycles` field unchanged in assertions
- `tests/test_run_summary.py` — summary table and verification styling (including recovery outcomes when parametrized)

## Related

- `docs/cli/launch-cli.md` — full launch flow
- `docs/tasks/desk-tui.md` — desk add-row sequence
- `docs/runtime/post-run-summary.md` — when the summary prints