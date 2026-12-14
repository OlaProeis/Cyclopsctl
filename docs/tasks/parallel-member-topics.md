# Per-member topics for parallel worktree prompts

Each worktree member resolves its own topic ids before its implementation prompt is built. The batch does not share one union of ids, and the on-disk `current-handover-prompt.md` on the main checkout is not rewritten for this.

## Implementation prompt

`compose_parallel_worktree_implementation_prompt` (`parallel_schedule.py`), when it has the task detail:

1. Calls `resolve_topics` with that member's paths, title, description, and details, using `MemoryConfig` caps and `ai-context/topics` next to the ai-context file.
2. Stores the selected ids on that task with `assign_task_topics`.
3. Puts only those ids in the in-memory handover under `## Attached topics` (`upsert_attached_topics_section`).
4. Passes the ids to `compose_agent_prompt` when `attach_ai_context` is true, so the topic bodies are inlined once for that member.

## Main-checkout update

The worktree session is already closed. `finish_landed_tasks` calls `compose_parallel_main_update_prompt` per ready task with `attach_ai_context=True` and the ids stored on that task. The composed prompt includes policy and that task's topic bodies once. `compose_update_phase_message` appends `## Topics for this task`, which names the ids and does not repeat the bodies. The bookkeeping line from `parallel_main_update_prompt` stays in the update text.

Run-loop agents, including these sessions, still use `run_loop_setting_sources()` (`[]`).

## Tests

`tests/test_parallel_schedule.py::test_parallel_members_attach_only_their_own_topics` — member A’s prompt contains A’s topic body and not B’s, and the reverse; the main update is composed with `attach_ai_context=True` and contains that member’s body once.
