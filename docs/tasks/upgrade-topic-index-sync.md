# Topic-index sync upgrade migration

`topic-index-sync` is the fourth entry in `MIGRATIONS` in `src/cyclopsctl/upgrade.py`, after `ai-context-policy-migrate`. It rewrites the topic-index comment block in a policy-form `ai-context.md` so it matches `ai-context/topics/*.md`. `apply_project_upgrade` and `cyclopsctl upgrade` are later tasks; this migration is registered so assessment can list it.

Block helpers live in `docs/workflow/topic-index.md`.

## Detect

`_TopicIndexSync.detect` reads `ai-context.md`. A missing or unreadable file, text that is not policy form (`is_policy_form` requires a `## Start here` line), or a topics directory with no `*.md` files returns `None`.

Otherwise it loads topics with `load_all_topics` and compares `read_topic_index(text)` to `read_topic_index(generate_topic_index_block(topics))`. `generate_topic_index_block` includes the HTML comment markers; `read_topic_index` returns only the inner lines, so both sides go through `read_topic_index`. A missing block (`None`) or a different inner body returns `MigrationDetection` with `migration_id` `topic-index-sync`, `target_layout_version` 2, summary `Sync topic index block in ai-context.md`, and `affected_paths` `('ai-context.md',)`. A matching inner body returns `None`.

## Apply

`_TopicIndexSync.apply` calls `rewrite_topic_index_file` on `ai-context.md` and `ai-context/topics`. `changed_paths` is `('ai-context.md',)` when that call returns true, and empty when the file is unchanged. A second detect after a successful apply returns `None`.

## Tests

`tests/test_upgrade.py` (`-k topic_index`) covers a missing block, an already-correct block (`detect` is `None`), apply plus a second detect of `None`, and a non-policy-form file that is not detected.
