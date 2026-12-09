# Update-phase topic ids

The same-session update prompt tells the agent which topic files were attached for the task, without re-sending topic bodies. Implementation already inlined those bodies via `compose_agent_prompt` (`docs/workflow/prompt-composition.md`).

## Message shape

After the update handover text (and before the agent send), cyclopsctl appends a `## Topics for this task` block built in `loop.compose_update_phase_message`. Ids come from `_stored_topic_ids` (the persisted `topics` list on the task in the active tag).

When ids are present:

```text
## Topics for this task

desk, phases

The implementation prompt already included these files.
- Edit `ai-context/topics/<id>.md` only to fix a sentence this task made false.
…
```

When `topics` is unset, empty, or unreadable, the id line is: `No topic was attached. You may create at most one new topic.`

The bullet list matches the context PRD: at most one new topic, no topic index edits in `ai-context.md`, no changes to Rules / Implementation Phase Rules / Update Phase Rules.

## Hand-run updates (templates)

Cyclopsctl-driven cycles inject that guidance via `compose_update_phase_message`. The same rules also live in step 1 of both update-handover **source** templates so a manual update phase matches automation:

- `src/cyclopsctl/templates/update-handover-prompt.md`
- `src/cyclopsctl/templates/workflow-update-handover-prompt.md`

Wording aligns with `_UPDATE_TOPICS_GUIDANCE` in `loop.py`. Workflow generation copies the PRD-aware template into project `update-handover-prompt.md`; refresh stale copies via `workflow-refresh.md`. Golden output: `tests/fixtures/workflow_gen/expected/python-update-handover-prompt.md`.

## Wiring

- **Update:** `loop._run_single_cycle` reads `config.update_handover_text()`, calls `compose_update_phase_message(..., _stored_topic_ids(config, selected_task))`, and sends the result through `_agent_prompt(..., attach_ai_context=False)` so policy, bodies, and facts are not duplicated.
- **Verify-fix and fact-nudge:** unchanged prompts; they must not include `## Topics for this task`.
- **Topic index:** still rewritten after update via `_refresh_topic_index` (`docs/workflow/handover-attached-topics.md`).

Helper functions: `render_update_topics_block`, `compose_update_phase_message` in `src/cyclopsctl/loop.py`.

## Tests

- `tests/test_desk_session.py` — unit tests for `compose_update_phase_message` (ids vs no attachment).
- `tests/test_desk.py::test_update_phase_injects_topic_ids_without_bodies` — cycle integration: update names ids without bodies; verify-fix and fact nudge omit the block.

Desk-spawned full-suite runs may set `CYCLOPSCTL_DESK_RUN_ID`; `tests/test_cli.py::test_run_command_desk_integration_call_order` clears it so `generate_run_id` is exercised (see `docs/workflow/topic-selection.md`).