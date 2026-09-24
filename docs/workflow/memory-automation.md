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

```toml
[memory]
nudge = true
nudge_min_complexity = 5
auto_runtime_facts = true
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

- `tests/test_auto_memory.py` — config, dedup, runtime facts, nudge sent/skipped/failure, CLI filters
- `tests/test_memory.py` — fact store, selection, import
