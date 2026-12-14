# Audit merge agent prompt (`audit-merge-prompt.md`)

Bundled template at `src/cyclopsctl/templates/audit-merge-prompt.md` is the system prompt for the post-worker merge agent (`tools=[]`, no repository tools). It receives only validated worker findings as JSON — no scanner output, no `ai-context.md`, and no extra repository text beyond quotes already on each finding.

## Placeholder

Same `{{KEY}}` string-replace convention as `audit-worker-prompt.md` and other bundled prompts.

| Placeholder | Replaced with |
|-------------|---------------|
| `{{ findings_json }}` | Serialized JSON array of worker findings (`id`, `file`, `line`, `quote`, `severity`, `category`, `why`, `verify`) |

Python wiring for rendering and the merge agent loop lands in a later task (see `docs/archive/prd-audit.md` merge step).

## Prompt contents

1. **Input** — injected findings array; fields are treated as fixed worker facts.
2. **Task** — per finding, **keep** or **drop**; deduplicate overlaps; may **lower** severity but never raise it above the input value; must not change `file`, `line`, `quote`, or `category`; no patches or new findings.
3. **Output** — JSON only (no fences or prose). Top-level object with a `keep` array.

### Kept row shape

Each object in `keep` includes only: `id`, `severity`, `why`, `verify`. Findings not listed in `keep` are dropped.

| Field | Rules |
|-------|--------|
| `id` | Must match an input finding `id` (e.g. `w1` from `validate_worker_findings`) |
| `severity` | `high`, `medium`, or `low`; ceiling is the input severity for that `id` |
| `why` / `verify` | One sentence each; may refine wording but must not contradict the quote |

The template deliberately omits scanner advisory IDs or scanner-specific vocabulary.

## Related docs

- Worker output and ids: `docs/tasks/audit-worker-findings.md`.
- Worker prompt: `docs/tasks/audit-worker-prompt.md`.
- Merge timeout and model: `docs/setup/audit-config.md` and `docs/archive/prd-audit.md`.

## Tests

`tests/test_audit.py -k merge_prompt` — template exists; contains `"keep"` and `severity`; `{{ findings_json }}` placeholder; does not contain `advisory`.