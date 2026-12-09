# AI context post-update verification

After handover verification each cycle, `verify_ai_context_after_update()` in `src/cyclopsctl/verify.py` compares the `ai-context.md` snapshot taken before the update phase with the file on disk after the update.

## Protected sections

The after file must still contain substring markers for:

- `Rules (DO NOT UPDATE)`
- `Implementation Phase Rules`
- `Update Phase Rules`

Missing any of these raises `AiContextVerificationError` regardless of policy vs legacy form.

## Destructive shrink guard

When the before snapshot existed and was at least **80 lines** (by the metric below), the after file fails if line count drops by **40% or more**.

| Before snapshot form | Line counts used for shrink |
|----------------------|------------------------------|
| Policy form (`is_policy_form` on before text; see `docs/workflow/ai-context-policy.md`) | `extract_policy(..., -1)` line counts on before and after text |
| Legacy (no `## Start here`) | Whole-file line counts (unchanged behavior) |

Policy-form extraction excludes `## Architecture & Data Model`, `## Where Things Live`, `## Project Memory`, and other non-allowlisted headings. Removing only those sections does not reduce the shrink metric and does not fail the cycle. Removing allowlisted rule sections fails via the protected-markers check and/or shrink.

The soft max warning (~1000 **whole-file** lines) is unchanged.

## Snapshot capture

`capture_ai_context_snapshot()` in the same module still records whole-file `line_count` for logging; shrink logic recomputes policy-form counts at verify time via `_shrink_check_line_counts()`.

## Tests

`tests/test_verify.py` covers policy-form deletion of `## Where Things Live` (pass), removal of `## Implementation Phase Rules` (fail), large drops in excluded sections only (pass), and legacy destructive shrink (fail).

For composition and injection, see `docs/workflow/ai-context-injection.md`.