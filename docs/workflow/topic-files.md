# Topic file parser

Topic bodies live under `ai-context/topics/<id>.md` (see `docs/archive/prd-context.md` for the full injection contract). This module loads and validates those files on disk. Topic **selection** is `resolve_topics` in `docs/workflow/topic-selection.md`; **index block** read/write is `docs/workflow/topic-index.md`; prompt injection is a later task.

## Module

`src/cyclopsctl/topics.py`:

| Symbol | Role |
|--------|------|
| `TOPIC_ID_PATTERN` | Compiled regex `^[a-z0-9]+(?:-[a-z0-9]+)*$` for `id` and tag tokens (reused by later index validation). |
| `TopicFile` | Frozen dataclass: `id`, `description`, `paths`, `tags`, `body` (markdown after frontmatter), `char_count` (full file length), `error` (`None` when valid). |
| `parse_topic_frontmatter(text, filename_stem)` | Split on the first two `---` delimiter lines; parse single-line `key: value` rows only. |
| `load_topic(path)` | UTF-8 read, parse with `path.stem`. |
| `load_all_topics(topics_dir)` | `[]` when the directory is missing; otherwise every `*.md`, including invalid files (not dropped). |

Stdlib only — no YAML dependency.

## Accepted frontmatter

```text
---
id: desk
description: Desk queue and the Windows TUI
paths: src/cyclopsctl/desk.py, src/cyclopsctl/desk_tui.py
tags: desk, tui
---
```

- **`id`:** Required; must match `TOPIC_ID_PATTERN` and the file stem (`desk.md` → `desk`).
- **`description`:** Required; one line, at most 160 characters.
- **`paths`:** Required; comma-separated list of at least one repo-relative path, forward slashes, no `..`, not absolute (no leading `/` or drive letter).
- **`tags`:** Optional; comma-separated tokens, each matching the id pattern. Omitted key → empty list.

Any unknown key, missing required key, or validation failure sets `error` on the `TopicFile`. The stub still sets `id` from `filename_stem` when the stem matches the pattern so doctor-style callers can name the file. `char_count` is always `len(text)`; `body` is the suffix after the closing `---` when delimiters parse.

## Tests

`tests/test_topics.py` — well-formed parse, each validation rule, `char_count`, missing topics directory, and errored files retained in `load_all_topics`.