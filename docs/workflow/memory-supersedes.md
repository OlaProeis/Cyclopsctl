# Superseding project facts

When an update agent replaces an outdated fact without shrinking `facts.jsonl`, it appends a new line and points at the old id with `--supersedes`. The old line stays on disk so `verify_facts_after_update` still passes; selection simply never injects a superseded id again.

## CLI

```bash
cyclopsctl memory add --text "New routing detail" --tag routing --supersedes 12
cyclopsctl memory add --text "…" --supersedes 12 --supersedes 15   # repeatable
```

- Each `--supersedes` id must already exist in `.cyclopsctl/memory/facts.jsonl`. Unknown ids print an error, exit non-zero, and write nothing.
- The new JSON line includes `"supersedes": [12, 15]`. Other fields match a normal fact (`id`, `text`, `tags`, `created`, optional `source_task`).
- Chaining is allowed: a superseded fact may itself list other ids in `supersedes`.

## Selection

Before the five-step rank in `select_facts` (`docs/workflow/fact-selection.md`), cyclopsctl collects every id listed in any fact's `supersedes` array and drops those facts from consideration—including `always` facts and facts that would otherwise win on token overlap. Superseded lines remain in the file for audit and shrink checks.

## Modules and tests

| Module | Role |
|--------|------|
| `memory.py` | `ProjectFact.supersedes`, load/save in JSONL, `_superseded_fact_ids`, filter in `select_facts`, `append_fact_detailed(..., supersedes=...)` |
| `memory_cli.py` | `memory add --supersedes` validation and append |

`tests/test_memory.py` covers selection exclusion, unknown-id CLI failure, and end-to-end append + selection.