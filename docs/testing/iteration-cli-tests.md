# Iteration CLI tests

`tests/test_iteration_cli.py` exercises `cyclopsctl iterate` routing and operator `status` / `stop` edge cases without a live Cursor agent. Maps to `docs/archive/prd-iteration.md` CLI acceptance and `docs/tasks/iteration-cli.md` / `docs/tasks/iteration-operator-stop.md`.

Run: `python -m pytest tests/test_iteration_cli.py -q`.

Git worktree restore on stop is covered in `tests/test_iteration_tree.py` (`test_iterate_stop_cli_restores_winning_worktree`).

## Entry and status

| Expectation | Tests |
|-------------|--------|
| `iterate` stays in `_KNOWN_COMMANDS`; `status` / `stop` argv is not rewritten to `launch` | `test_iterate_argv_not_rewritten_to_launch` (parametrized) |
| Missing objective for the tag: exit **1** | `test_iterate_status_missing_objective_exits_one`, `test_iterate_stop_missing_objective_exits_one` |
| Corrupt `objectives.json`: exit **1**, `cyclopsctl: error:` | `test_iterate_status_corrupt_objectives_exits_one` |
| Plain readout omits default v2 and research fields; configured objectives show screen/confirm/min-delta/cost and research lines | `test_iterate_status_plain_with_fixture_objective`, `test_iterate_status_plain_shows_optional_fields_when_configured`, `test_iterate_status_plain_shows_research_fields_when_configured`, `test_iterate_status_plain_shows_latest_validity_when_invalid` |
| `--format json` match stored `to_dict()` including optional fields | `test_iterate_status_json_with_fixture_objective`, `test_iterate_status_json_includes_configured_optional_fields`, `test_iterate_status_json_includes_research_fields` |

## Stop guards and effects

| Expectation | Tests |
|-------------|--------|
| Non-TTY without `--yes` leaves objective and attempt tasks unchanged | `test_iterate_stop_non_tty_without_yes_unchanged` |
| Live orchestrator run (`state.json` running + alive PID) refuses before writes | `test_iterate_stop_refuses_fake_running_state` |
| Stale `running` record with dead PID does not block stop | `test_iterate_stop_allows_stale_running_state_with_dead_pid` |
| `CYCLOPSCTL_AGENT_SESSION=1` refuses | `test_iterate_stop_refuses_agent_session` |
| Terminal objective is no-op exit **0** | `test_iterate_stop_terminal_objective_no_op` |
| `--yes` defers attempt tasks, sets `stopped` / `operator`, calls restore stub | `test_iterate_stop_with_tree_restores` |