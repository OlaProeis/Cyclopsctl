# Analyze-complexity prompt: model tier and oversized

Model-facing rules in `src/cyclopsctl/templates/analyze-complexity-prompt.md` for tier-based complexity analysis (`docs/prd-model-tier-routing.md`). Runtime validation, enriched task JSON in `{{TASKS_JSON}}`, and report persistence are updated in follow-on analyze pipeline tasks; store and routing consumers are in `docs/tasks/task-tier-fields.md` and `docs/runtime/complexity-report-data.md`.

## What changed

The analyze agent no longer scores tasks on a **1–10 absolute rubric**. Classification uses the same **three capability tiers** as `parse-prd-prompt.md` (`low` / `medium` / `high`) with identical bullet rationale (mechanical/pattern vs. business logic vs. concurrency/security/blast-radius).

Each item in the `complexityAnalysis` array must include:

| Field | Values | Meaning |
|-------|--------|---------|
| `modelTier` | `"low"` \| `"medium"` \| `"high"` | Reasoning difficulty and blast radius — **not** file count alone |
| `oversized` | boolean | `true` only when the task bundles multiple unrelated surfaces and should have been split at parse time; **not** reasoning difficulty |
| `reasoning` | string (one or two sentences) | Why the tier fits (and a brief note when `oversized` is true) |

The template example omits legacy `complexityScore`. A backward-compat note tells the model that downstream tooling may still accept legacy score entries; new responses must use `modelTier` and `oversized`.

## Input context documented in the template

The prompt states that each task object in `{{TASKS_JSON}}` may include, beyond title/description/details:

- `paths` — repo-relative file list for the task
- `testStrategy` — verification text (truncated to 600 characters when injected)
- `dependencies` — dependency task IDs
- `downstreamDependentCount` — how many tasks depend on this one

`render_analyze_prompt` (`tasks/analyze.py`) still emits id/title/description/details until the analyze module is extended to pass the enriched fields.

## Rendering and tests

`load_analyze_template` + `{{TASKS_JSON}}` substitution; tier rules are static template text.

Quick sanity check after template edits:

```bash
python -c "import pathlib; t=pathlib.Path('src/cyclopsctl/templates/analyze-complexity-prompt.md').read_text(); assert 'modelTier' in t; assert 'oversized' in t; assert 'downstreamDependentCount' in t; print('OK')"
```

Targeted regression: `python -m pytest tests/ -k analyze`.

There is no byte-for-byte baseline fixture for this template (unlike parse-prd).

## See also

- `docs/tasks/parse-prd-model-tier-prompt.md` — matching tier rubric on parse
- `docs/tasks/analyze-complexity.md` — analyze pipeline entry points and report write path
- `docs/cli/analyze-complexity-cli.md` — standalone CLI