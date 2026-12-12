# Native complexity analysis via Cursor SDK

Score pending native parent tasks for model routing and handover display using only `CURSOR_API_KEY`.

## Entry points

| Surface | Location |
|---------|----------|
| **CLI** | `cyclopsctl analyze-complexity` — analyze only; see [analyze-complexity-cli.md](../cli/analyze-complexity-cli.md) |
| Backend API | `NativeTaskBackend.analyze_complexity()` → `analyze_complexity_with_cursor()` |
| Core module | `src/cyclopsctl/tasks/analyze.py` |
| Prompt template | `src/cyclopsctl/templates/analyze-complexity-prompt.md` |
| Report path | `.cyclopsctl/reports/<tag>/complexity-report.json` per tag, mirrored to `.cyclopsctl/reports/complexity-report.json` (last analyzed tag) for older consumers |
| Tests | `tests/test_analyze.py`, `tests/test_cli_analyze_complexity.py` |

## Flow

1. Skip when `skip_analyze=True`, or when the **tag's** report already exists, `skip_if_exists=True`, and every task in the tag already carries a `complexity` score (`tag_has_unscored_tasks`). A second tag therefore never inherits the first tag's scores through colliding ids. **Defaults:** pipeline callers (`bootstrap`, `init` repair) skip if the report exists; **`cyclopsctl analyze-complexity`** and **launch PRD-change** pass `skip_if_exists=False` so new tags always get scored.
2. Load non-done parent tasks via `list_pending_tasks()` for the active tag.
3. Batch tasks: one agent call when count ≤ 15; larger queues split into 15-task chunks.
4. Render template with `{{TASKS_JSON}}` (id, title, description, details, paths, dependencies, downstreamDependentCount, and testStrategy truncated at 600 characters). Counts are computed once for the active tag and passed into every chunk. See [analyze-complexity-enrichment.md](analyze-complexity-enrichment.md) and [analyze-complexity-tier-prompt.md](analyze-complexity-tier-prompt.md).
5. Resolve model: `analyze_model` config or `auto` → Composer standard from `Cursor.models.list()`, fallback `composer-2.5`.
6. Create local Cursor agent and `send_and_wait` with stderr progress. Reply text is `joined_assistant_text` on the captured run handle (see [agent-reply.md](agent-reply.md)), so split answers are one payload; injected `send_fn` mocks that only set `RunResult.result` keep working via fallback.
7. Extract JSON with shared `extract_json_text` and validate `complexityAnalysis` items: `modelTier` (`low` / `medium` / `high`), optional boolean `oversized`, and reasoning. A score-only item (1–10) derives the tier and keeps `complexityScore`.
8. On parse failure: one repair retry with the full joined invalid response in the prompt, then `AnalyzeComplexityError`.
9. Merge chunk results, build report with `meta.generatedAt`, `tasksAnalyzed`, `usedResearch`.
10. Persist report via `TaskStore.save_complexity_report(report, tag=...)` — writes the per-tag file and the global mirror.
11. Optionally backfill `modelTier`, `oversized` (set only when true; a false or missing flag clears a stale key), and `complexity` when a score is present (`backfill_complexity=True` by default) under the `tasks.json` advisory lock. Oversized task ids are then logged to stderr.

`config.py` resolves `complexity_report` tag-aware as well: when the active (or `--tag`) tag has its own report it is preferred over the global mirror, so routing sees the right scores.

## Report shape

Compatible with `routing.parse_complexity_payload()` — standard `complexityAnalysis` array shape:

```json
{
  "meta": { "generatedAt": "...", "tasksAnalyzed": N, "usedResearch": false },
  "complexityAnalysis": [
    {
      "taskId": 1,
      "taskTitle": "...",
      "modelTier": "low",
      "oversized": false,
      "complexityScore": 5,
      "reasoning": "..."
    }
  ]
}
```

## Configuration

`AnalyzeComplexityConfig` supports `analyze_model`, `api_key`, `skip_analyze`, `skip_if_exists`, `backfill_complexity`, `batch_threshold`, and `chunk_size`. TOML defaults live in `[tasks]` (`TasksConfig`); model resolution via `tasks/models.resolve_analyze_model` — see `docs/tasks/task-models.md`.

## Testing

All SDK calls are mocked in CI. Inject `create_agent`, `send_fn`, and `wait_fn` into `analyze_complexity_with_cursor` for unit tests. `test_split_reply_persists_analysis_and_repair_contains_first_fragment` mirrors the parse-prd split-reply regression.
