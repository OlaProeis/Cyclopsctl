# Desk TUI (queue display)

Rich terminal UI for the pipeline desk (`docs/archive/prd-pipeline-desk.md`). It renders orchestrator rows and manual runs from `.cyclopsctl/desk/queue.json` on each refresh and polls keyboard input on Windows without blocking redraw.

## Module

`src/cyclopsctl/desk_tui.py` — same import boundary as `desk_queue.py` and `desk.py`: **no** `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge` at import time. Heavy deps (`routing`, `TaskStore`, `project_setup` tag helpers) load inside methods; `propose_tag_name` / `slugify_tag_name` are module-level lazy wrappers so tests can patch `cyclopsctl.desk_tui.propose_tag_name`. See `docs/testing/desk-import-boundary-tests.md`.

| API | Purpose |
|-----|---------|
| `DeskTUI` | `cursor_index`, `selected_ids`, `inline_error`; `redraw()` / `tick()` reload via `load_queue` |
| `DeskTUI.run_live` | Rich `Live` loop at `tick_interval` (default 0.5s); each cycle calls `tick()` until `stop_event` or `q` |
| `DeskTUI.poll_keys` | Drain injected or `default_read_key()` and dispatch actions |
| `DeskSupervisorCallbacks` | Injected `add_row`, `delete_row`, `start_all_queued`, `start_selection`, `stop_current`, `quit`, `is_busy` |
| `default_read_key` | `msvcrt.kbhit` / `getwch` on `win32` (arrow prefix `\xe0` + `H`/`P`); `None` elsewhere or when idle |
| `build_desk_renderable` | Header + table + optional `manual_runs` + optional `inline_error` + footer |
| `build_queue_table` | Column layout and row styling |
| `format_prd_display` | Project-relative PRD path, truncated to 40 chars |
| `format_routing` | `composer_tier/grok_tier` with optional `+fable` |
| `status_colour` | Status → Rich colour (see below) |

Optional kwargs: `console` (tests with `record=True`), `sleep_fn` (`run_live`), `read_key` (tests; defaults to `default_read_key`), `input_fn` (tests; defaults to built-in `input` for add-row prompts).

## Layout

1. **Header:** `cyclopsctl pipeline desk – <project_root>`
2. **Table columns:** `#`, Phase (`title`), PRD, Routing, Status, Event (`last_event`, 60 chars)
3. **Cursor row:** `Style(reverse=True)` on the whole row
4. **Selection:** `•` prefix in the `#` column when the row id is in `selected_ids`
5. **`manual_runs`:** Bold section title and one line per entry when non-empty
6. **`inline_error`:** Bold red line when set (busy checkout, delete refused, etc.)
7. **Footer:** `a add  d del  s start-all  g start-sel  x stop  q quit | stop: x, Ctrl+C in phase window, or close phase window`

## Keys

| Key | Behavior |
|-----|----------|
| Up / Down / `k` / `j` | Move cursor (clamped to row bounds) |
| Space | Toggle selection when status is `queued`, `partial`, `needs_operator`, `stopped`, `failed`, or `crashed` |
| `a` | Add row: suspend Rich `Live`, stdin prompts, `add_row(Row)` on success (see below) |
| `d` | `delete_row(id)` unless status is `setup`, `running`, or `waiting` (sets `inline_error`) |
| `s` | `start_all_queued()` unless `is_busy()` (then `inline_error`: `checkout is busy`) |
| `g` | `start_selection(selected_ids)` with the same busy guard |
| `x` | `stop_current(row.run_id or row.id)` on the cursor row |
| `q` | `quit()`; sets internal stop flag so `run_live` exits when `stop_event` is provided |

Keys are read inside `poll_keys` without waiting for Enter. Non-Windows platforms use a stub `read_key` that always returns `None` (desk wiring may inject polling later).

## Add row (`a`)

`_begin_add_row` stops the active Rich `Live` when `live.is_started`, runs plain `input()` prompts via injectable `input_fn`, then restarts `Live` and `redraw()` whether the flow completes or is cancelled. **Ctrl+C** during prompts discards the flow and does **not** call `add_row`.

Prompt order and validation:

1. **PRD path** — must exist (resolved relative to `project_root` when not absolute); stored project-relative when inside the root (`_store_prd_path`).
2. **Phase name (tag)** — default `propose_tag_name(project_root, prd_path)`; must be non-empty, already a slug (`slugify_tag_name(name) == name`), and not used by another row's `tag`. When `TaskStore.get_tasks_for_tag` returns tasks, print total and pending counts and ask **Continue without parsing?** (`y/N`, default no); `n` or empty re-prompts the phase name.
3. **Composer tier** — `standard` or `fast`; default from `[routing]` in `cyclopsctl.toml` (`_routing_defaults` → `_parse_routing_section`, not `load_run_config`).
4. **Grok tier** — same as composer.
5. **Fable on 9–10** — y/N; default from `[routing].fable_enabled`.
6. **Cycles** — positive integer or literal `all` (default `all` on empty input); invalid values re-prompt.

On success the TUI builds a `Row` (`kind=orchestrator`, `status=queued`, `title=tag`, `id=uuid.uuid4().hex`) and calls `callbacks.add_row`. It does not spawn `desk_setup` or start the row.

## Status colours

| Status | Colour |
|--------|--------|
| `completed` | green |
| `running`, `setup`, `waiting` | yellow |
| `failed`, `crashed` | red |
| `queued` | cyan |
| `needs_operator` | magenta |
| other (`partial`, `stopped`, …) | white |

## Wiring

`desk.py` still calls `stub_run_tui` until a later task wires `DeskTUI.run_live` with real `DeskSupervisorCallbacks` tied to checkout and supervision.

## Tests

`tests/test_desk_tui.py` — display tests with `Console(record=True)`; key tests inject a sequence `read_key` and mock `DeskSupervisorCallbacks` via `tick()`. Add-row tests inject `input_fn` and assert validation re-prompts and Live `stop`/`start` on Ctrl+C. No real terminal or `msvcrt` in CI. Key matrix and helpers: `testing/desk-tui-tests.md`.