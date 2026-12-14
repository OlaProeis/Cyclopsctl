# Self-maintaining project memory

Project facts live in `.cyclopsctl/memory/facts.jsonl` and are injected into implementation prompts (see `docs/workflow/ai-context-injection.md`). No human step is required: facts come from three automated sources.

## Sources

| Source | Trigger | Tags |
|--------|---------|------|
| **Update-phase agent** | `update-handover-prompt.md` instructs `cyclopsctl memory add --task-id N "…"` | agent-chosen |
| **Fact nudge** | After the update phase, when `facts.jsonl` did not grow and the task meets the nudge threshold (tier-aware; see below), cyclopsctl sends one short follow-up on the **same agent** asking for 1–3 durable facts or `NONE` | agent-chosen |
| **Runtime facts** | Orchestrator-observed events, no LLM involved | `auto`, `runtime`, plus a kind tag |

Runtime fact kinds recorded by `loop.py` via `memory.record_runtime_fact`:

- `budget` — implementation/update deadline or idle timeout breached
- `drop` — empty-detail run error after the agent had already changed files (productive drop)
- `fallback` — premium model (Neon/Fable/Opus) fell back to the resolved fallback model (e.g. `grok-4.7` or Composer)
- `handover` — agent violated the handover-restore rule during implementation

Orchestrator runtime facts (tagged `auto`) are injected only when `source_task` matches the current task or one of its dependencies on the same `source_tag` (steps 2–3 in `docs/workflow/fact-selection.md`). They do not ride token overlap into a later task or collide across phase tags. Agent-written facts with `--tag runtime` (without `auto`) stay eligible for topic and token-overlap matching.

## Configuration

`MemoryConfig` in `config.py` is loaded from `[memory]` in `cyclopsctl.toml` (and from `cyclopsctl.toml.example` as commented defaults). Unknown keys or wrong types fail at config load.

| Key | Default | Validation | Role |
|-----|---------|------------|------|
| `nudge` | `true` | boolean | Same-agent fact follow-up after update when no fact was added |
| `nudge_min_complexity` | `5` | int 1–10 | Minimum complexity score before a nudge runs (legacy score path) |
| `nudge_min_tier` | `medium` | `low` / `medium` / `high` | Minimum task tier before a nudge runs when tier routing is active (`docs/setup/tier-routing-config.md`) |
| `auto_runtime_facts` | `true` | boolean | Orchestrator runtime observations appended to `facts.jsonl` |
| `policy_max_chars` | `8000` | int ≥ 1 | Allowlisted `ai-context.md` body; doctor warns above this (text still sent) |
| `topic_max_chars` | `4000` | int ≥ 1 | Per-topic file cap (frontmatter included); over limit, file is not inlined |
| `topics_per_task` | `2` | int 1–5 | How many matching topics a task may receive |
| `topics_max_chars` | `8000` | int ≥ 1 | Sum cap for inlined topic bodies on one task |
| `review` | `"auto"` | `auto` / `always` / `off` | End-of-run context review after `run_cycles` (mechanical check always when tasks completed; agent when findings and not `off`) |
| `review_timeout_seconds` | `600` | int ≥ 1 | Wall clock for that review agent |

The six keys after `auto_runtime_facts` are parsed and validated; topic selection, doctor policy sizing, and end-of-run review use them (`docs/workflow/context-review.md`, `docs/archive/prd-context.md`).

### Fact nudge threshold

`loop._memory_nudge_threshold_met` decides whether `_maybe_nudge_for_facts` runs (after `memory.nudge` and `facts_grew` checks). Each cycle passes `routing.model_tier` and `routing.complexity_score` from `ModelRouter.route`.

1. **Effective tier** — use `model_tier` when valid; else `legacy_score_to_tier(complexity_score)` when a score is present.
2. **Tier rank** (`_TIER_RANK` in `routing.py`) — when `nudge_min_complexity` is still the default (`5`) **or** `model_tier` was supplied on the call, nudge when `effective_tier` rank ≥ `memory.nudge_min_tier` rank.
3. **Legacy score** — when the operator customized `nudge_min_complexity` **and** `model_tier` was not passed, nudge when `complexity_score >= nudge_min_complexity`.
4. **Fallback** — otherwise compare tier ranks if `effective_tier` is known; skip when tier cannot be resolved.

Customizing only `nudge_min_complexity` no longer blocks a nudge when routing provides `model_tier` (tier comparison wins in that case). Raising `nudge_min_tier` (for example to `high`) is the tier knob when model routing is active.

```toml
[memory]
nudge = true
nudge_min_complexity = 5
auto_runtime_facts = true
policy_max_chars = 8000
topic_max_chars = 4000
topics_per_task = 2
topics_max_chars = 8000
review = "auto"
review_timeout_seconds = 600
```

## Deduplication

`append_fact_detailed` normalizes text (case, whitespace, trailing punctuation) and returns the existing fact when a duplicate exists. `cyclopsctl memory add` prints whether the fact was added or already present. Pass `dedup=False` to force an append.

## Inspecting facts

```
cyclopsctl memory list                 # all facts
cyclopsctl memory list --task 12       # same ranked facts as the task 12 implementation prompt (stored or resolved topics; see fact-selection.md)
cyclopsctl memory list --tag runtime   # runtime-generated facts only
cyclopsctl memory add --text "…" --supersedes 12   # hide fact 12 from selection (repeatable)
cyclopsctl memory topics               # list topic files under ai-context/topics/
cyclopsctl memory topics --task 12     # simulate topic attach for task 12 (read-only)
```

Supersede semantics: `docs/workflow/memory-supersedes.md`. Topic listing and dry-run selection: `docs/workflow/memory-topics-cli.md`.

## Guarantees

- `verify_facts_after_update` fails the cycle if the update phase **shrank** the file.
- The nudge runs under the update budget and its failure never fails the cycle.
- `ai-context.md` is no longer edited for memory; the legacy `## Project Memory` section is imported once (tagged `imported`) and then ignored.

## Modules

| Module | Role |
|--------|------|
| `memory.py` | `append_fact_detailed`, `record_runtime_fact`, `facts_grew`, `render_fact_nudge_prompt`, `select_facts_for_task` |
| `memory_cli.py` | `memory add` / `memory list --task/--tag` / `memory topics [--task]` |
| `loop.py` | `_memory_nudge_threshold_met`, `_maybe_nudge_for_facts`, `_record_agent_failure_fact`, fallback/handover facts |
| `session.py` | `run_followup` (same-agent nudge send) |
| `config.py` | `MemoryConfig`, `parse_memory_config` |

## Tests

- `tests/test_auto_memory.py` — original `[memory]` keys, dedup, runtime facts, tier-aware nudge threshold, nudge sent/skipped/failure, CLI filters
- `tests/test_config.py` — defaults and validation for `policy_max_chars`, topic caps, `review`, `review_timeout_seconds`
- `tests/test_memory.py` — fact store, selection, import
