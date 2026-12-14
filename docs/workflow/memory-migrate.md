# `memory migrate`

`cyclopsctl memory migrate` rewrites an old-form `ai-context.md` (no `## Start here` line) into policy form. It edits only that file.

## Command

```text
cyclopsctl memory migrate [--project-root PATH] [--yes]
```

Guards, in order:

| Case | Result |
|------|--------|
| No `ai-context.md` | Exit 1. Nothing is written. |
| File already has a line `## Start here` | Print `Already in policy form.` Exit 0. Nothing is written. |
| Agent session (`CYCLOPSCTL_AGENT_SESSION=1`) or a live cyclopsctl run | Exit 1 with the same refusal `refuse_operator_cli` uses for `iterate stop`. |
| No terminal and no `--yes` | Exit 1. Nothing is written. |

When a rewrite will happen, the command prints a plan first: each of `## Architecture & Data Model`, `## Where Things Live`, and `## Project Memory` with its character count as `will be deleted`, and every other `##` heading outside the policy allowlist as `will no longer be injected into prompts`. Without `--yes` it then asks `Rewrite ai-context.md? [y/N]` (default is no).

## Write

On confirmation, in order:

1. If `.cyclopsctl/memory/facts.jsonl` does not exist, run the existing one-time `## Project Memory` bullet import (`import_project_memory_if_absent`). The source file is still the old form at this point. This call stays in `run_memory_migrate`; the shared rewrite helper does not import facts.
2. `migrate_ai_context_file(root, write_backup=False)` atomically replaces `ai-context.md` with `write_atomic` (`newline=""`): drop those three sections, insert `## Start here` after `## Conventions` (or at the end when that heading is missing), then fill the topic-index comment block with `write_topic_index` from files under `ai-context/topics/`. The command still prints `Rewrote <path>`. It does not write `ai-context.md.bak`.

## Shared helpers

`src/cyclopsctl/memory_migrate.py` holds the conversion so `memory migrate` and the `ai-context-policy-migrate` upgrade use the same logic. `memory_cli.py` re-exports both names. The upgrade path writes `ai-context.md.bak`; see `docs/tasks/upgrade-ai-context-policy.md`.

| Function | Behavior |
|----------|----------|
| `plan_ai_context_migration(text) -> list[str]` | Pure. Same plan lines the CLI prints. Already-policy-form text returns `[]`. |
| `migrate_ai_context_file(project_root, *, write_backup=False) -> tuple[bool, Path \| None]` | Reads `ai-context.md`. Policy form returns `(False, None)` and writes nothing. Otherwise rewrites the file and returns `(True, backup_path)`. `write_backup=True` writes the original to `workflow_backup_path` (`ai-context.md.bak`) before the replace. |

Every other heading and sentence stays. The command does not create topic files.

`## Start here` is copied from `src/cyclopsctl/templates/workflow-ai-context.md` (bundled templates ship this section for new projects — see `docs/workflow/ai-context-templates.md`). If the heading were missing from the template, migrate falls back to `_FALLBACK_START_HERE` in `memory_migrate.py`, which matches the template verbatim (handover, `docs/index.md`, `ai-context/topics/`, `.cyclopsctl/memory/facts.jsonl`, and the ad-hoc chat `**Memory system:**` guidance).

Tests: `tests/test_migrate.py`.
