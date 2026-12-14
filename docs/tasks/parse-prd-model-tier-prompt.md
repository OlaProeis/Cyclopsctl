# Parse-PRD prompt: model tier fields

Model-facing rules in `src/cyclopsctl/templates/parse-prd-prompt.md` for capability-tier routing (`docs/archive/prd-model-tier-routing.md`). Runtime validation and auto report persistence are in `docs/tasks/parse-prd-model-tier-validation.md`; store field allowlists are in `docs/tasks/task-tier-fields.md`.

## What changed

The parse agent no longer sizes tasks against a **1–10 complexity score** (removed “score about 3–6” and “split 7+” guidance). Granularity rules stay: one cohesive surface, bounded files, single session, split monoliths by the existing decomposition bullets.

Each task in the JSON output must include:

| Field | Values | Meaning |
|-------|--------|---------|
| `modelTier` | `"low"` \| `"medium"` \| `"high"` | Reasoning difficulty, subtlety, and architectural blast radius — **not** file count alone |
| `tierReason` | string (one sentence) | Why the task belongs in that tier |

### Tier rubric (prompt wording)

- **low** — mechanical, pattern-following, well-specified work (config, scaffolding, simple CRUD/endpoints matching existing patterns, straightforward unit tests, copy/docs), even across several repetitive files.
- **medium** — default engineering: business logic, multi-module wiring, non-trivial edge cases, refactoring, tricky test harnesses.
- **high** — high reasoning or high blast radius: concurrency/locking/async, subtle state machines and recovery, security/auth/crypto, migrations, novel algorithms, parser/compiler edge cases, foundational interfaces many downstream tasks depend on.

The self-check requires every task to have a valid `modelTier` and `tierReason`. The JSON example object includes both fields after `testStrategy`.

The monolith example calls out bundling many surfaces as warranting a **`high`** `modelTier` split, not a numeric score.

## Rendering and tests

`render_parse_prd_prompt` (`tasks/parse_prd.py`) substitutes the usual placeholders; tier fields are static template text, not a separate slot.

`tests/test_parse_prd_prompt.py`:

- Asserts `modelTier` / `tierReason` appear in the loaded template and that complexity-score phrasing (`score about 3`) is absent.
- Compares `render_parse_prd_prompt(..., mark_tasks=False)` to `tests/fixtures/parse_prd_prompt_baseline.txt` byte-for-byte.

Any edit to `parse-prd-prompt.md` must regenerate the baseline fixture in the same change.

## See also

- `docs/tasks/parse-prd-warnings-paths.md` — warnings, `paths`, and `details` on the same template
- `docs/tasks/parse-prd.md` — full parse pipeline
- `docs/runtime/model-tier.md` — canonical tier types used after parse