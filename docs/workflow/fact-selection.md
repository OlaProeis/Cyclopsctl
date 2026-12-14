# Fact selection

`select_facts` in `memory.py` chooses which lines from `.cyclopsctl/memory/facts.jsonl` go into an implementation prompt. Caps are unchanged: at most 12 facts and 6,000 characters (`MAX_SELECTED_FACTS`, `MAX_SELECTED_FACT_CHARS`). Each `ProjectFact` may also store an optional `source_tag: str | None` (round-tripped in JSONL); `append_fact_detailed` and `record_runtime_fact` automatically infer `source_tag` from the active tag in `.cyclopsctl/tasks/tasks.json` whenever `source_task` is set and no explicit `source_tag` is passed.

First, drop any fact whose `id` appears in another line's `supersedes` list (see `docs/workflow/memory-supersedes.md`). Then rank the remainder and apply the caps (`FactQuery` carries `tag: str | None`, populated by `select_facts_for_task` and `facts_section_for_task`):

1. Tag `always`, newest id first, at most 4 (`MAX_ALWAYS_FACTS`). Further `always` facts stay on disk and are not injected.
2. `source_task` equals the current task id (and `fact.source_tag == query.tag` whenever `query.tag` is set, preventing cross-tag task-number collisions).
3. `source_task` is in the current task's dependency list (with the same `source_tag == query.tag` guard when `query.tag` is set).
4. A tag equals an attached topic id (`attached_topic_ids`).
5. Token overlap with the task title, description, and details.

Step 5 drops `FACT_STOPWORDS` (the same frozenset as `TOPIC_STOPWORDS` in `topics.py`) and pure-digit tokens. `token_overlap_score` is that intersection size. A fact whose only shared token is a stopword such as `and` scores 0 and is not selected.

Orchestrator-generated facts tagged `auto` (every `record_runtime_fact` entry) compete only in steps 2 and 3. They do not match topics or token overlap on a different task. Agent-written facts with `--tag runtime` (without `auto`) remain eligible for steps 4 and 5.

After ranking and applying the fact and character caps, drop any remaining fact whose normalized text (`normalize_fact_text`: lowercase, collapsed whitespace, trailing punctuation stripped) is a **substring** of a normalized attached topic body. Bodies load from `ai-context/topics/<id>.md` via `load_topic` (frontmatter stripped); only ids in `attached_topic_ids` are read. Pass `project_root` into `select_facts`, `select_facts_for_task`, or `facts_section_for_task` so this filter can run; when `project_root` is omitted, ranking and caps behave as before but topic-body dedup is skipped.

`facts_section_for_task` takes `attached_topic_ids` from the caller. The local run loop passes topic ids already stored on the task (`loop._agent_prompt` via `_stored_topic_ids`).

## `select_facts_for_task` and `memory list --task`

`cyclopsctl memory list --task N` calls `select_facts_for_task` so operators see the same ranked list the implementation prompt would get (caps, step 4, topic-body dedup).

When `attached_topic_ids` is not passed explicitly:

1. Load `topics` from the task record in `tasks.json` for the active tag (same as the run loop).
2. If `topics` is set (including an empty list), use those ids for step 4.
3. If `topics` is unset (`topics` key missing, or invalid list treated as unset), call `resolve_topics` with the task paths, title, description, details, and `[memory]` caps — same as `memory topics --task N`. Do **not** call `assign_task_topics` or modify `tasks.json`.

Pass `attached_topic_ids` explicitly only in tests or callers that need to override store/resolve behavior.

Covered by `tests/test_memory.py` (`test_memory_list_task_uses_stored_topics_for_ranking`, `test_memory_list_task_resolves_topics_without_store_write`).
