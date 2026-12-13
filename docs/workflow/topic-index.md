# Topic index block in ai-context.md

Cyclopsctl maintains a machine-generated index of valid topic files inside `ai-context.md`, between HTML comment markers. Agents do not edit this block; the update step and end-of-run review rewrite it from topic frontmatter (wiring in later tasks).

## Markers and line format

```text
<!-- cyclopsctl:topic-index -->
- `desk` — Desk queue and the Windows TUI. Paths: `src/cyclopsctl/desk.py`, `src/cyclopsctl/desk_tui.py`
<!-- /cyclopsctl:topic-index -->
```

- One inner line per **valid** topic (`TopicFile.error is None`), sorted by `id` ascending.
- Invalid topic files are omitted from the index (doctor surfaces them separately).

Policy-form extraction (`extract_policy` in `prompt.py`) copies topic-index blocks verbatim even when they sit under a dropped `##` section. See `docs/workflow/ai-context-policy.md`.

## Module (`src/cyclopsctl/topics.py`)

| Symbol | Role |
|--------|------|
| `TOPIC_INDEX_START` / `TOPIC_INDEX_END` | Marker strings for the comment region. |
| `read_topic_index(text)` | Inner lines between markers, or `None` when absent. |
| `generate_topic_index_block(topics)` | Full marker block from a list of `TopicFile` (skips errored entries). |
| `write_topic_index(text, valid_topics)` | Replace existing markers, or insert on policy-form text; otherwise unchanged. |
| `rewrite_topic_index_file(ai_context_path, topics_dir)` | Load topics from disk, rewrite file only when content changes; `False` if missing or unchanged. |

### `write_topic_index` placement

| Markers | Policy form (`## Start here` in file) | Result |
|---------|----------------------------------------|--------|
| Present | any | Replace inner content (regenerate full block). |
| Absent | yes | Insert full block after the `## Conventions` section body; append at EOF when that heading is missing. |
| Absent | no (legacy) | Return `text` unchanged. |

`is_policy_form` is imported from `cyclopsctl.prompt` (lazy coupling only at call time; `prompt.py` does not import `topics`).

The `topic-index-sync` upgrade migration calls `rewrite_topic_index_file` when the policy-form index is missing or stale. See `docs/tasks/upgrade-topic-index-sync.md`.

## Tests

`tests/test_topics.py` — read/generate/write/rewrite cases, policy vs legacy text, and missing `ai-context.md`.

Desk-spawned full-suite runs may set `CYCLOPSCTL_DESK_RUN_ID`; `tests/test_cli.py::test_run_command_desk_integration_call_order` clears it so `generate_run_id` is exercised (see `docs/workflow/topic-selection.md`).