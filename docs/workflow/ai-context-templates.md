# Bundled ai-context templates (policy form)

New projects receive **`ai-context.md` in policy form** from `workflow_gen.generate_workflow_files()` — no separate migrate step.

## Sources

| File | Role |
|------|------|
| `src/cyclopsctl/templates/workflow-ai-context.md` | PRD/README-aware template (`{{PROJECT_NAME}}`, `{{PROJECT_ROOT}}`, `{{TECH_STACK}}`, `{{TEST_CMD}}`) |
| `src/cyclopsctl/templates/ai-context.md` | Generic stub copied at init; replaced when workflow generation sees unchanged stub content |

Both ship:

- `## Start here` (≤30 body lines): handover, `docs/index.md`, `ai-context/topics/`, `.cyclopsctl/memory/facts.jsonl`, plus a `**Memory system:**` bullet directing ad-hoc IDE chats to read matching `ai-context/topics/<id>.md` files from the topic index, check `cyclopsctl memory list` / `cyclopsctl memory topics` before editing, and record new durable facts with `cyclopsctl memory add` instead of editing `ai-context.md`
- Empty `<!-- cyclopsctl:topic-index -->` … `<!-- /cyclopsctl:topic-index -->` block (filled later from topic frontmatter)
- Cyclopsctl rules headings only — **no** `## Architecture & Data Model` or `## Where Things Live`

`memory migrate` copies the bundled `## Start here` body from `workflow-ai-context.md` when rewriting brownfield files. See `docs/workflow/memory-migrate.md`.

## Staleness

`workflow_file_staleness_reasons()` for `ai-context.md` does not treat policy-form layout as stale; tests assert generated output passes existing heuristics. See `tests/test_workflow_gen.py` (`_assert_policy_form_ai_context`, `test_generated_ai_context_from_template_is_not_stale`).

Golden ai-context expectations compare rendered template output, not frozen fixture files under `tests/fixtures/workflow_gen/expected/`.

## Tests

- `tests/test_workflow_gen.py` — template markers, generation vs `_render_workflow_template`, staleness acceptance
- `tests/test_migrate.py` — brownfield fixture strips policy markers from the bundled stub before simulating old-form files