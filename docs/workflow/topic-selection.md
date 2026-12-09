# Topic selection (`resolve_topics`)

Cyclopsctl picks which `ai-context/topics/<id>.md` files attach to a task. This module is **selection only**. The run loop stores the returned ids and writes the handover section (`docs/workflow/handover-attached-topics.md`). Prompt composition inlines bodies from those stored ids.

## Module

`src/cyclopsctl/topics.py`:

| Symbol | Role |
|--------|------|
| `TOPIC_STOPWORDS` | PRD frozenset for fallback token scoring; digit-only tokens count as stopwords. |
| `resolve_topics(...)` | Pure function: given task paths and text fields plus caps, returns `(selected_ids, dropped_ids)`. Optional `task_id=` kwarg for logging. |

File loading and frontmatter validation are documented in `docs/workflow/topic-files.md`.

## Matching

**When `task_paths` is non-empty (normal case):**

- Each valid topic matches when `paths_overlap` from `src/cyclopsctl/tasks/paths.py` is true between any task path and any topic path.
- Tags and description are **not** used for matching (a shared tag alone must not attach a topic).
- Rank by count of overlapping **task** paths (descending), then topic `id` ascending.

**When `task_paths` is empty (legacy fallback):**

- Match when any topic `tags` entry appears as a whole token in the combined `task_title`, `task_description`, and `task_details` (lowercase, punctuation stripped), **or** when the topic `description` shares at least two non-stopword tokens with that text.
- Rank by token overlap score (description tokens plus matching tags), then `id` ascending.

Invalid topic files (`TopicFile.error` set) never enter the ranked list; their `id` (from filename stem when valid) is appended to **dropped** immediately.

## Caps and dropped ids

Walk the ranked list in order:

1. `char_count > topic_max_chars` → dropped (body too large for one slot).
2. Already at `topics_per_task` → dropped.
3. Adding this body would exceed `topics_max_chars` total → dropped.
4. Otherwise → **selected**.

Remaining ranked matches that did not fit are **dropped**. Dropped ids are not stored on the task; they appear only in the log line below.

## Logging

When at least one topic matched or was dropped, emit one `logging.info` line:

```text
Attached topics task=<task_id> ids=<csv> chars=<n>+<n> dropped=<csv>
```

`chars` lists per-selected-file `char_count` values joined with `+`. If `task_id` is omitted, the log uses `task=?`.

## Tests

`tests/test_topics.py` — parser/loader cases plus `resolve_topics`: path overlap, overlap-count ranking, `topics_per_task`, per-file and total char budgets, path mode ignoring tag-only matches, empty-path tag fallback, stopword-only non-match, errored files in dropped, and log emission.

`tests/test_cli.py::test_run_command_desk_integration_call_order` clears `CYCLOPSCTL_DESK_RUN_ID` so `generate_run_id` runs under desk-spawned pytest (that env var skips id generation by design).