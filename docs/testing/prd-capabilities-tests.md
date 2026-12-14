# PRD capability tests

`tests/test_prd_capabilities.py` locks the pre-parse capability contract: `scan_prd_text`, `resolve_prd_capabilities`, `capability-choices.json`, argparse flags, and a few cloud-run side paths. No Cursor SDK, network, or subprocess. Iteration-phase acceptance in `docs/archive/prd-iteration.md` maps to this file for scan, prompt, storage, stderr, and flags.

## Iteration scan (`scan_prd_text`)

| PRD expectation | Representative tests |
|-----------------|------------------------|
| `### Iteration` / `## Score loop` headings | `test_iteration_heading_is_detected`, `test_score_loop_heading_is_detected` |
| Keyword lines (`leaderboard`, `best score`, `score loop`, `until the score\|metric`, maximize/minimize spellings) | `test_leaderboard_matches_iteration`, `test_iteration_keyword_line_patterns_match` (parametrized) |
| Fenced headings and keyword lines ignored | `test_fenced_iteration_heading_is_ignored`, `test_fenced_iteration_keyword_lines_are_ignored` |
| Bare `score` and “tests must pass” do not match | `test_bare_score_does_not_match_iteration`, `test_tests_must_pass_does_not_match_iteration` |

Feature detail: `docs/tasks/prd-capability-scan.md`.

## Iteration prompt and stderr

| PRD expectation | Representative tests |
|-----------------|------------------------|
| TTY question, default no | `test_iteration_prompt_defaults_to_no` |
| `y` / `yes` / other answers; EOF cancel | `test_iteration_yes_and_other_answers`, `test_iteration_eof_cancels` |
| Three-clause stderr (`iteration off` / `on`) | `test_plain_prd_resolves_without_asking`, `test_iteration_prompt_defaults_to_no`, `test_iteration_yes_prints_three_clause_stderr_line` |
| Non-TTY names `--iterate` / `--no-iterate` (alone or with phases) | `test_iteration_noninteractive_names_flags`, `test_noninteractive_phases_and_iteration_name_iterate_flags` |
| Flags force or decline without prompt; stored hash reuse | `test_iteration_flags_force_without_a_match_or_prompt`, `test_stored_iteration_choice_is_reused` |

Feature detail: `docs/tasks/iteration-capability-prompt.md`.

## `allowIteration` storage

| PRD expectation | Representative tests |
|-----------------|------------------------|
| Missing key loads as false | `test_load_v1_choice_without_allow_iteration_is_false` |
| Save round-trip | `test_save_capability_choice_round_trip_includes_allow_iteration` |
| Invalid type rejected | `test_load_capability_choice_rejects_non_boolean_allow_iteration` |

Feature detail: `docs/tasks/capability-choices.md`.

## CLI flags

| PRD expectation | Representative tests |
|-----------------|------------------------|
| `--iterate` / `--no-iterate` on launch, init, bootstrap; mutual exclusion | `test_capability_flags_default_to_unset` |
| `--yes` does not set `allow_iteration` | same test (`yes_only.allow_iteration is None`; `--yes` plus `--iterate` still sets iteration explicitly) |
| Setup config passthrough | `test_resolve_project_setup_config_carries_allow_iteration` |

Feature detail: `docs/cli/iteration-capability-flags.md`.

## Command

```bash
python -m pytest tests/test_prd_capabilities.py -q
```

Phase/cloud cases in the same module cover headings, fences, cloud prompts, and run-start cloud enablement; they are not duplicated here.