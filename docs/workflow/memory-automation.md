# Self-maintaining project memory

Project facts live in `.cyclopsctl/memory/facts.jsonl` and are injected into implementation prompts (see `docs/workflow/ai-context-injection.md`). No human step is required: facts come from three automated sources.

## Sources

| Source | Trigger | Tags |
|--------|---------|------|
| **Update-phase agent** | `update-handover-prompt.md` instructs `cyclopsctl memory add --task-id N "…"` | agent-chosen |
| **Fact nudge** | After the update phase, when `facts.jsonl` did not grow and task complexity ≥ `nudge_min_complexity`, cyclopsctl sends one short follow-up on the **same agent** asking for 1–3 durable facts or `NONE` | agent-chosen |
| **Runtime facts** | Orchestrator-observed events, no LLM involved | `auto`, `runtime`, plus a kind tag |

Runtime fact kinds recorded by `loop.py` via `memory.record_runtime_fact`:

- `budget` — implementation/update deadline or idle timeout breached
- `drop` — empty-detail run error after the agent had already changed files (productive drop)
- `fallback` — premium model (Fable/Opus) fell back to Composer
- `handover` — agent violated the handover-restore rule during implementation

Because `select_facts` prefers `source_task` matches, these facts appear automatically in the prompt the next time the same task runs.

## Configuration

`MemoryConfig` in `config.py` is loaded from `[memory]` in `cyclopsctl.toml` (and from `cyclopsctl.toml.example` as commented defaults). Unknown keys or wrong types fail at config load.

| Key | Default | Validation | Role |
|-----|---------|------------|------|
| `nudge` | `true` | boolean | Same-agent fact follow-up after update when no fact was added |
| `nudge_min_complexity` | `5` | int 1–10 | Minimum complexity score before a nudge runs |
| `auto_runtime_facts` | `true` | boolean | Orchestrator runtime observations appended to `facts.jsonl` |
| `policy_max_chars` | `8000` | int ≥ 1 | Allowlisted `ai-context.md` body; doctor warns above this (text still sent) |
| `topic_max_chars` | `4000` | int ≥ 1 | Per-topic file cap (frontmatter included); over limit, file is not inlined |
| `topics_per_task` | `2` | int 1–5 | How many matching topics a task may receive |
| `topics_max_chars` | `8000` | int ≥ 1 | Sum cap for inlined topic bodies on one task |
| `review` | `"auto"` | `auto` / `always` / `off` | End-of-run context review agent (see context PRD) |
| `review_timeout_seconds` | `600` | int ≥ 1 | Wall clock for that review agent |

The six keys after `auto_runtime_facts` are parsed and validated today; topic selection, doctor policy sizing, and the review loop consume them in later tasks (`docs/prd-context.md`).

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
cyclopsctl memory list --task 12       # facts that would be injected for task 12
cyclopsctl memory list --tag runtime   # runtime-generated facts only
```

## Guarantees

- `verify_facts_after_update` fails the cycle if the update phase **shrank** the file.
- The nudge runs under the update budget and its failure never fails the cycle.
- `ai-context.md` is no longer edited for memory; the legacy `## Project Memory` section is imported once (tagged `imported`) and then ignored.

## Modules

| Module | Role |
|--------|------|
| `memory.py` | `append_fact_detailed`, `record_runtime_fact`, `facts_grew`, `render_fact_nudge_prompt`, `select_facts_for_task` |
| `memory_cli.py` | `memory add` / `memory list --task/--tag` |
| `loop.py` | `_maybe_nudge_for_facts`, `_record_agent_failure_fact`, fallback/handover facts |
| `session.py` | `run_followup` (same-agent nudge send) |
| `config.py` | `MemoryConfig`, `parse_memory_config` |

## Tests

- `tests/test_auto_memory.py` — original `[memory]` keys, dedup, runtime facts, nudge sent/skipped/failure, CLI filters
- `tests/test_config.py` — defaults and validation for `policy_max_chars`, topic caps, `review`, `review_timeout_seconds`
- `tests/test_memory.py` — fact store, selection, import
