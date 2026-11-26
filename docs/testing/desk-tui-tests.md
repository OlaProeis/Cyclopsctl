# Desk TUI key-handling tests

`tests/test_desk_tui.py` exercises `DeskTUI.poll_keys` / `tick()` dispatch without a real terminal, Rich `Live`, `subprocess`, or `msvcrt`. Product key behavior lives in `tasks/desk-tui.md`.

## Injection pattern

| Injected | Role |
|----------|------|
| `_SequenceReadKey(keys)` | Returns one key per call, then `None`; drained in a single `tick()` |
| `DeskSupervisorCallbacks` | `MagicMock` on action callbacks (`add_row`, `delete_row`, `start_*`, `stop_current`, `quit`); `is_busy` lambda when needed |
| `Console(record=True)` | Display tests and add-row flows without `run_live` |
| `input_fn` | `_SequenceInput` or `_InterruptInput` for add-row stdin prompts (separate from key tests); records prompt labels for re-prompt assertions |

`default_read_key` on non-`win32` is asserted to return `None` via `monkeypatch` on `sys.platform`.

## Key dispatch cases

| Test focus | Asserts |
|------------|---------|
| Navigation | `up` / `down` / `k` / `j` move `cursor_index`; `test_cursor_clamps_at_bounds` holds index at first and last row |
| Space | Toggles `selected_ids` on queued row; no selection on `running` row |
| `d` | `delete_row(row_id)` on deletable row; `inline_error` and no callback on `running` |
| `s` | `start_all_queued()` when idle; busy → no call and `inline_error` `checkout is busy` |
| `g` | `start_selection(list(selected_ids))`; same busy guard and message |
| `x` | `stop_current(run_id)` when cursor row has `run_id`, else row id |
| `q` | `quit()` once; `_stop_after_quit` set |

Display-only tests (redraw, cursor highlight, selection bullet, footer hints, queue reload, `format_routing`) use a two-row fixture (`queued` + `running`) and `save_queue` under a temp desk dir.

## Add row (`a` key + `input_fn`)

`_desk_add_context` creates a temp project root with a real PRD file and an empty desk queue. Tests drive `read_key` `a` then drain prompts through injectable `input_fn`—no Rich `Live` loop unless asserting suspend/resume.

| Test focus | Asserts |
|------------|---------|
| Happy path | `add_row` once with `Row` fields (`standard`/`fast` tiers, `fable_enabled`, integer `cycles`) |
| PRD path | Missing file re-prompts (`PRD path:` appears twice) |
| Phase tag | Non-slug name re-prompts (`Phase name` prompt count ≥ 2) |
| Existing tag tasks | Native `TaskStore` + `propose_tag_name` patch; `Continue without parsing?` — `n` picks new slug, `y` keeps tag |
| Cycles | `abc` and `0` re-prompt; `all` and positive `5` accepted |
| Ctrl+C | `_InterruptInput` on first prompt: `add_row` not called; mock `Live.stop` / `start` when `live.is_started` |

Queue persistence is **not** exercised here—the supervisor’s `add_row` callback is the contract under test (see `tasks/desk-tui.md`).

## Related

- Product add-row prompts and routing defaults: `tasks/desk-tui.md`.
- Import boundary: `testing/desk-import-boundary-tests.md`.