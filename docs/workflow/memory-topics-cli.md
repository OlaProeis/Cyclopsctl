# `memory topics` CLI

Inspect `ai-context/topics/*.md` files and simulate topic selection for a task without writing the task store.

## Commands

| Command | Behavior |
|---------|----------|
| `cyclopsctl memory topics` | List every `*.md` under `ai-context/topics/` |
| `cyclopsctl memory topics --task N` | Run `resolve_topics` for task `N` and print what would attach |

Shared flags: `--project-root`, and `--tag` with `--task` (same tag semantics as `memory list --task`).

## `memory topics` (list)

Calls `load_all_topics` on `project_root / "ai-context" / "topics"`. Missing directory → no output, exit 0.

For each **valid** topic, stdout prints one block:

- `id`
- `description`
- `paths` (comma-separated frontmatter paths)
- `char_count` (full file length, frontmatter included)

For each **invalid** file, stderr prints `filename: error` and listing continues. Exit code stays 0.

## `memory topics --task N`

Loads the task with `get_task_show_detail`, reads `[memory]` caps via `parse_memory_config` and `cyclopsctl.toml` when present (defaults otherwise), and calls `resolve_topics` with the task paths, title, description, and details.

Stdout:

```text
Attached topics task=<N> ids=<csv> chars=<n>+<n>
```

`chars` lists per-selected-file `char_count` values joined with `+` (same shape as the `logging.info` line in `topics.resolve_topics`). When any ids were dropped, a second line prints `dropped: <csv>`.

Does **not** call `assign_task_topics` or modify `tasks.json`. Unknown task id → exit 1.

Selection rules and caps: `docs/workflow/topic-selection.md`.

## Module

`src/cyclopsctl/memory_cli.py` — `topics` subcommand on the `memory` parser.

## Tests

`tests/test_memory.py` — valid/invalid listing, `--task` overlap selection with unchanged `tasks.json`, missing task non-zero exit.

Desk-spawned full-suite runs may set `CYCLOPSCTL_DESK_RUN_ID`; unrelated desk tests clear it so `generate_run_id` is exercised (`docs/workflow/topic-selection.md`).