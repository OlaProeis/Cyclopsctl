# AI context policy extraction

Policy-form `ai-context.md` files shrink what cyclopsctl injects into implementation prompts: durable rules stay in the repo file, while architecture tables and topic bodies move to `docs/` and `ai-context/topics/`. This task adds **detection and extraction** in `prompt.py`; wiring `load_ai_context` and doctor sizing to use it is a later task (`docs/archive/prd-context.md`).

## Detection

`is_policy_form(text)` returns true when any line equals `## Start here` after stripping trailing whitespace on that line. Legacy files without that marker keep the prior behavior (drop `## Project Memory` only).

## Extraction API

`extract_policy(text, ai_context_max_chars, *, ai_context_path=None, project_facts_path=None)` in `src/cyclopsctl/prompt.py`:

| Input shape | Behavior |
|-------------|----------|
| Empty / missing text | Returns `""`. |
| Policy form | Walks `##` headings; keeps only the allowlist below plus intro text before the first `##`. Applies `ai_context_max_chars` with the same `[... ai-context truncated ...]` suffix as `load_ai_context`. |
| Legacy | Strips `## Project Memory` via `strip_project_memory_section`. When both optional paths are set and `facts.jsonl` is absent, calls `import_project_memory_if_absent` once (does not edit `ai-context.md`). |

`is_policy_form` lives in `prompt.py` (not `topics.py`) so task 6 can import it without circular imports.

## Allowlisted `##` sections

- Intro (content before the first `##` heading)
- `## Rules (DO NOT UPDATE)`
- `## Cyclopsctl prompt selection (read this first)` (when present)
- `## Implementation Phase Rules`
- `## Update Phase Rules`
- `## Handover Files`
- `## Tech Stack`
- `## Conventions`
- `## Start here` — heading plus at most **30 body lines** (lines after leading newlines following the heading; remainder dropped silently)

Never injected from policy form: `## Architecture & Data Model`, `## Where Things Live`, `## Project Memory`, and any other `##` heading not in the list above.

## Topic index comment blocks

HTML comment regions bounded by `<!-- cyclopsctl:topic-index -->` and `<!-- /cyclopsctl:topic-index -->` are copied verbatim. They are kept even when they sit inside a dropped section (for example under `## Architecture & Data Model`), and reappear in the extracted text in the same order relative to surrounding kept material.

## Tests

`tests/test_policy.py` — marker detection, allowlist vs excluded headings, 35→30 `## Start here` truncation, legacy byte-for-byte match with `strip_project_memory_section`, empty input, and legacy import when facts are missing.

## Related docs

- `docs/workflow/ai-context-post-update-verify.md` — post-update shrink check uses `extract_policy` line counts when the before snapshot is policy form
- `docs/workflow/ai-context-injection.md` — current `load_ai_context` path (still strips Project Memory only until later wiring)
- `docs/workflow/memory-automation.md` — `[memory] policy_max_chars` (doctor / injection caps)
- `docs/workflow/topic-files.md` — topic bodies under `ai-context/topics/`