# Attached topics on the handover

The run loop resolves topic ids when it writes `current-handover-prompt.md`, stores them on the task, and lists them in an **Attached topics** section. At the next cycle start it resolves again so a changed topic file is reflected before the guard snapshot. Topic bodies stay out of the handover; prompt composition inlines them from the stored ids (`docs/workflow/prompt-composition.md`).

Selection rules are in `docs/workflow/topic-selection.md`. Caps come from `[memory]` (`topics_per_task`, `topic_max_chars`, `topics_max_chars`).

## When the handover is written

`loop._write_task_handover` wraps `bootstrap.write_next_handover`. After a real task id is written (not task id 0), `_stamp_topics_on_handover`:

1. Loads the task with `get_task_show_detail` (paths, title, description, details).
2. Calls `resolve_topics` against `ai-context/topics/` next to `ai-context.md`.
3. Saves the selected ids with `assign_task_topics` in `tasks/store.py` (missing task → no write).
4. Appends or replaces only the `## Attached topics` section.

Matched ids are a comma-separated line, then: “These files are already in the prompt above this handover. Do not open them during implementation.” No match is the single line `No topic file matched this task.` The section never includes a topic body.

Callers that used to call `write_next_handover` from the loop (normal cycle, iteration attempt finish, path-breach reopen, cloud handover, phase refresh, held cloud tasks) go through `_write_task_handover`.

## Cycle start

After handover alignment and before `capture_pre_update_snapshot`, `_refresh_attached_topics_before_snapshot` resolves again. When the ids differ from the stored `topics` list (including unset versus a new list), it updates the store and replaces only that section in the existing file. An unchanged list leaves the handover bytes alone.

## Update-phase prompt

The update agent receives topic **ids** again in `## Topics for this task` (not bodies). `loop.compose_update_phase_message` builds that block from stored `topics` after the update handover text. Details: `docs/workflow/update-phase-topics.md`.

## After the update phase

When the update step finishes (including a degraded bookkeeping finish), `_refresh_topic_index` calls `rewrite_topic_index_file` so the topic-index comment in `ai-context.md` matches the topic files. See `docs/workflow/topic-index.md`.

## What does not set `topics`

Parse and replan output still cannot persist `topics`. `construct_task_from_llm_response` strips the key, and parse normalization never copies it. Parallel member resolution and cloud-specific resolution are separate from this path.

## Tests

`tests/test_loop.py::test_cycle_writes_attached_topics_and_refreshes_them_in_place` — overlap sets `task.topics` and the handover section; a path change between the write and the next cycle start replaces the section in place; a task with no matching topic file gets the no-match line; a parse payload that includes `topics` does not keep it.
