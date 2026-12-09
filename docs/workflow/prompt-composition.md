# Prompt composition

`compose_agent_prompt` in `src/cyclopsctl/prompt.py` is the only function that inserts policy, topic bodies, and project facts. Callers pass `attach_ai_context`.

## Implementation (`attach_ai_context=True`)

Order is fixed. Empty blocks are omitted.

```
# AI Context

<extract_policy(ai-context text, ai_context_max_chars)>

# Attached topics

## Topic: <id>

<body without frontmatter>

# Project Facts

<selected facts>

---

<handover or message body>
```

- Policy comes from `extract_policy`. A file with `## Start here` keeps only the allowlisted headings. A file without that marker keeps the previous shape: `## Project Memory` removed, other headings left in place. See `docs/workflow/ai-context-policy.md`.
- Topic bodies are read from `ai-context/topics/<id>.md` next to `ai-context.md`, using the ids in `topic_ids`. Frontmatter is stripped. Each id is rendered once under `## Topic: <id>`. A missing file is logged and skipped. No ids, or an empty list, omits `# Attached topics`.
- `# Project Facts` is omitted when `facts_section` is empty. A section that already starts with that heading is not wrapped again.
- No `ai-context.md`, and no topics or facts, returns the body unchanged. A required missing file still raises `PromptComposeError`.

`loop._agent_prompt` loads facts with `facts_section_for_task` and topic ids with `_stored_topic_ids` (the `topics` field on the task in the current tag's `tasks.json`). The implementation send passes `attach_ai_context=True`.

## Same-session follow-ups (`attach_ai_context=False`)

`compose_agent_prompt` returns the message body unchanged when `attach_ai_context=False` (no policy, topic bodies, or facts).

The **update** send still augments the handover: `loop.compose_update_phase_message` appends `## Topics for this task` with comma-separated ids from the task record (or the no-attachment line) and the update-phase topic guidance. See `docs/workflow/update-phase-topics.md`.

**Verify-fix** and **fact-nudge** use the raw prompt only; they must not include that block.

Parallel member prompts still call `compose_agent_prompt` from `parallel_schedule.py` and do not pass stored topic ids yet.
