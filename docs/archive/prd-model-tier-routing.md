# PRD: Capability-tier model routing and runtime tier escalation

Launch this tag after `docs/archive/prd-recovery-hardening.md` and `docs/archive/prd-verification-health.md`. It depends only on `src/cyclopsctl/routing.py`, `src/cyclopsctl/models.py`, `src/cyclopsctl/config.py`, `src/cyclopsctl/prompt.py`, `src/cyclopsctl/loop.py`, `src/cyclopsctl/tui.py`, `src/cyclopsctl/tasks/`, `src/cyclopsctl/phases/replan_patch.py`, and `src/cyclopsctl/iteration_plan.py`, and is independent of the factory phases so every future operator run and factory job inherits it.

## Overview

Replace the overloaded 1–10 complexity score with an explicit **3-tier capability model** (`low` / `medium` / `high`) decoupled from task size, emit tiers directly during PRD parsing with full context, enrich standalone analysis with structural task signals, add **automatic runtime tier escalation** when an under-routed task fails, upgrade Grok's advanced-tier preset to extended context + highest effort, and show fast/variant modes clearly in the TUI:

1. **Capability tiers (`low` / `medium` / `high`) decoupled from model IDs and task size.** Classify tasks by reasoning difficulty, subtlety, and architectural blast radius rather than file count. Map tiers to concrete model families in `[routing]` (`low` → Composer, `medium` → Grok, `high` → configured `advanced_model`) so changing credits or model generations never requires re-analyzing the queue. Track oversized tasks separately with a boolean `oversized` flag instead of misrouting them to the top model.
2. **Primary classification at `parse-prd` time + context-rich `analyze-complexity`.** Have `parse-prd` (which already runs on a strong model with the full PRD) emit `modelTier` and `tierReason` per task and write the tag's report directly, removing the contradiction where `parse-prd` targeted scores 3–6 while routing reserved `advanced_model` for 9–10. Upgrade `analyze-complexity` to receive `paths`, `testStrategy`, `dependencies`, and downstream dependent count (`downstreamDependentCount`), output `modelTier` + `oversized` + `reasoning`, and warn on oversized tasks.
3. **Runtime tier escalation on failure.** Automatically promote a task one rung (`low → medium`, `medium → high`) on retry after a reopen, unresolved verification regression, or recovery resume, making upfront misrouting cheap without multi-cycle thrashing.
4. **Grok advanced preset (`500k` context + highest effort) and truthful TUI model labels.** When Grok is selected for `high`-tier tasks (`advanced_model = "grok"` or billing fallback to Grok), automatically select the extended-context (`500k` / old Max Mode) + highest-effort variant instead of reusing the standard `medium`-tier preset. Surface `fast` and advanced variant parameters directly in the TUI and cycle logs (e.g. `composer-2.5-fast`, `grok-4.7-fast`, `grok-4.7 (500k, xhigh)`) instead of showing only the bare base model ID.
5. **Full backward compatibility.** Legacy `complexity-report.json` files, legacy `tasks.json` integer `complexity` fields, custom `[[routing.rules]]` score bands, and `[memory] nudge_min_complexity` continue to work without requiring migrations.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-model-tier-routing.md` on a new tag.

## Problem

Inspecting `parse-prd-prompt.md`, `analyze-complexity-prompt.md`, `tasks/analyze.py`, and `routing.py` reveals three structural weaknesses in the current 1–10 complexity system:

- **The parse prompt and router contradict each other.** `src/cyclopsctl/templates/parse-prd-prompt.md` instructs the parser to size every task to score **3–6** and split anything **7+**. `src/cyclopsctl/templates/analyze-complexity-prompt.md` defines **7–8** as *"should have been scoped smaller"* and **9–10** as *"far too large for a single cycle."* Yet `src/cyclopsctl/routing.py` routes `1–5` → Composer, `6–8` → Grok, and `9–10` → `advanced_model`. On well-decomposed queues, most tasks cluster in `3–5` (Composer), Grok is under-used, and `9–10` (`advanced_model`) almost never fires.
- **Task size is conflated with reasoning difficulty.** A small 1–2 file task involving subtle concurrency, locking, state-machine recovery invariants, security/crypto, migrations, or tricky edge cases scores 3–5 on the size rubric and goes to Composer. Meanwhile, a repetitive multi-file rename or mechanical CRUD sweep scores 6–7 and goes to Grok.
- **The standalone analyzer lacks critical task context.** `task_metadata_for_prompt()` in `src/cyclopsctl/tasks/analyze.py` sends only `id`, `title`, `description`, and `details` — omitting `paths`, `testStrategy`, `dependencies`, and how many downstream tasks depend on the task (architectural blast radius).
- **No runtime escalation when an under-routed model struggles.** When Composer gets a task with hidden subtlety and fails verification or gets reopened, subsequent retries keep running on Composer instead of promoting the task to Grok (or promoting a struggling Grok task to `advanced_model`).
- **Grok on `high` tasks uses the exact same variant as `medium` tasks.** Choosing `advanced_model = "grok"` (or falling back to Grok when credits run out) resolves to `capabilities.grok` (standard context, `effort=high`), wasting Grok 4.7's extended `500k` context (old Max Mode) and highest-effort (`xhigh`/`max`) variants on hard tasks.
- **Fast mode is invisible in the TUI.** Cursor SDK fast mode is represented via variant params (`ModelSelection(id="composer-2.5", params=(fast=true,))`), and `loop.py` logs only `routing.model.id` (`composer-2.5`). The dashboard `Model` row therefore hides whether a cycle is running in fast mode or extended-context/effort mode.

## Goals

- Every task can carry a canonical capability tier `modelTier` (`"low"` | `"medium"` | `"high"`), optional `tierReason`, and optional `oversized: bool` in both `.cyclopsctl/reports/complexity-report*.json` and `.cyclopsctl/tasks/tasks.json`.
- Default routing maps `"low"` → Composer (`composer_tier`), `"medium"` → Grok (`grok_tier`, fallback Composer), and `"high"` → `advanced_model` (`neon` | `opus` | `fable` | `grok`, fallback Grok → `default_model`), while supporting optional `[routing.tiers]` overrides and preserving legacy `[[routing.rules]]` score-band configs.
- `parse-prd` emits `modelTier` and `tierReason` directly for each task and saves the tag's complexity report when all tasks are classified, so `analyze-complexity` skips redundant re-scoring unless forced (`skip_if_exists=False`).
- `analyze-complexity` feeds `paths`, truncated `testStrategy`, `dependencies`, and `downstreamDependentCount` to the analysis agent, outputs `modelTier`, `oversized`, and `reasoning`, backfills `modelTier` (and `oversized` when true) onto tasks, and logs a warning listing any `oversized` task IDs.
- Replan and iteration patches (`replan_patch.py`, `iteration_plan.py`) accept optional `modelTier` alongside legacy `complexity`, and stuck-replan additions default to `"medium"` when omitted.
- When `[routing] escalate_on_failure = true` (default), reopened tasks and tasks retried after unresolved verification failure or recovery resume escalate one tier (`low → medium`, `medium → high`) for the remainder of the run until marked `done`.
- Selecting Grok for `high`-tier tasks (`advanced_model = "grok"` or fallback to Grok from another advanced model) uses `capabilities.grok_advanced` — the newest stable Grok variant with extended `500k`+ context (old Max Mode) and the highest available reasoning effort (`max` > `xhigh` > `high`), falling back gracefully to standard Grok when the catalog lists no extended-context variant.
- The TUI `Model` row, parallel member display, and post-run summary table show `-fast` immediately after the model name when `fast=true` (e.g. `composer-2.5-fast`, `grok-4.7-fast`) and show a concise variant suffix for extended-context / highest-effort presets (e.g. `grok-4.7 (500k, xhigh)`), while keeping raw `selection.id` for SDK calls and fallback tracking.
- Handover prompts, `cyclopsctl tasks show` / `next`, `cyclopsctl models`, and `[memory]` fact nudging (`nudge_min_tier`, default `"medium"`) all understand tiers cleanly while remaining backward compatible with legacy numeric `complexity` scores.
- All new and legacy behaviors are covered by pytest with fake agents and no live SDK calls.

## Non-goals

- Embedding concrete model IDs (e.g. `"gemini-4-neon"`, `"grok-4.7"`) directly into `tasks.json` or `complexity-report.json`; tier-to-model mapping stays in `[routing]` so switching models/credits never invalidates task queues.
- Breaking or removing existing `[[routing.rules]]` TOML configs, legacy `complexityScore` report readers, or existing `tasks.json` files without `modelTier`.
- Adding automatic task splitting inside `analyze-complexity` (oversized tasks are surfaced as warnings for the operator or replanner rather than silently rewritten).
- Changing cross-provider content-refusal fallback (`resolve_fallback_model`) or premium billing fallback (`disable_premium_runtime()`).
- Editing `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/` in implementation tasks.

## Rollout safety

This phase edits `routing.py`, `models.py`, `config.py`, `prompt.py`, `loop.py`, `tasks/types.py`, `tasks/models.py`, `tasks/store.py`, `tasks/cli.py`, `tasks/parse_prd.py`, `tasks/analyze.py`, `phases/replan_patch.py`, `iteration_plan.py`, prompt templates, and baseline fixtures on an editable checkout.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being live in the running orchestrator.
- **Zero config schema break.** Existing `cyclopsctl.toml` files remain valid with no required changes. New keys (`[routing] escalate_on_failure`, `[routing.tiers]`, `[routing.fallback] missing_tier`, `[memory] nudge_min_tier`) are optional with safe defaults.
- **Dual-read compatibility.** `ComplexityReport`, `ModelRouter`, `TaskStore`, `prompt.py`, `replan_patch.py`, and `iteration_plan.py` accept both new `modelTier` rows and legacy `complexityScore`-only rows seamlessly.
- **Prompt baseline fixtures stay synchronized.** Any task editing `parse-prd-prompt.md`, `replan-gate-prompt.md`, or `replan-stuck-prompt.md` must update its matching baseline fixture under `tests/fixtures/` in the same task.

## Config

### Additions to `[routing]` (`src/cyclopsctl/routing.py`, `src/cyclopsctl/config.py`, `cyclopsctl.toml.example`)

Extend `RoutingConfig` and `parse_routing_config` with two optional settings and one optional fallback key:

```toml
[routing]
# Automatically promote a task one tier (low -> medium -> high) on retry after
# a reopen, unresolved verification failure, or recovery resume. Default: true.
escalate_on_failure = true

# Optional per-tier model overrides (any known alias or explicit model id).
# When omitted, defaults apply: low -> composer, medium -> grok, high -> advanced_model.
# [routing.tiers]
# low = "composer"
# medium = "grok"
# high = "neon"

# [routing.fallback]
# missing_tier = "composer-2.5"
```

Validation rules:
- `escalate_on_failure`: strict bool (default `True`; reject non-booleans with `RoutingConfigError`).
- `[routing.tiers]`: optional table; allowed keys are `"low"`, `"medium"`, `"high"` only (unknown keys raise `RoutingConfigError`). Each present value is validated through `_normalize_model_reference(...)`.
- `[routing.fallback].missing_tier`: optional model reference validated through `_normalize_model_reference(...)`; falls back to `missing_score`, then `model`, then `default_model`.
- Reject specifying both `[routing.tiers]` and legacy `[[routing.rules]]` in the same `[routing]` table with a clear `RoutingConfigError` (`"routing.tiers and routing.rules cannot both be set"`).

### Additions to `[memory]` (`src/cyclopsctl/config.py`, `cyclopsctl.toml.example`)

Add optional `nudge_min_tier: str = "medium"` to `MemoryConfig` and `parse_memory_config`:
- Allowed values (case-insensitive): `"low"`, `"medium"`, `"high"` (default `"medium"`). Any other value raises `ConfigError`.
- Existing `nudge_min_complexity` (1–10, default `5`) remains accepted for backward compatibility when routing a legacy score-only task.

## Part 1: Canonical 3-tier model, report schema, and router (`src/cyclopsctl/routing.py`, `src/cyclopsctl/models.py`)

### Tier primitives (`src/cyclopsctl/routing.py`)

Add canonical tier types and pure conversion helpers:

- `ModelTier = Literal["low", "medium", "high"]`
- `VALID_MODEL_TIERS: tuple[ModelTier, ...] = ("low", "medium", "high")`
- `_TIER_RANK: dict[ModelTier, int] = {"low": 1, "medium": 2, "high": 3}`
- `normalize_model_tier(value: object, *, label: str = "modelTier") -> ModelTier`:
  - Accepts case-insensitive `"low"`, `"medium"`, `"high"` (plus `"med"` → `"medium"` as a tolerant alias only when normalizing LLM output, or reject unknown strings with `ValueError` / `RoutingConfigError` as appropriate). Let's keep the strict canonical set `{"low", "medium", "high"}` (case-insensitive, stripped) so schema validation stays unambiguous.
- `legacy_score_to_tier(score: int) -> ModelTier`:
  - `score <= COMPOSER_COMPLEXITY_MAX` (`<= 5`) → `"low"`
  - `GROK_COMPLEXITY_MIN <= score <= GROK_COMPLEXITY_MAX` (`6..8`) → `"medium"`
  - `score >= FABLE_COMPLEXITY_MIN` (`>= 9`) → `"high"`
- `tier_to_legacy_score(tier: ModelTier) -> int`:
  - `"low"` → `3`, `"medium"` → `6`, `"high"` → `9`
- `next_higher_tier(tier: ModelTier) -> ModelTier | None`:
  - `"low"` → `"medium"`, `"medium"` → `"high"`, `"high"` → `None`
- `max_model_tier(left: ModelTier | None, right: ModelTier | None) -> ModelTier | None`:
  - Returns the higher-ranked tier when both are set, or whichever is non-`None`.

### Extended `ComplexityReport` and payload parsing (`src/cyclopsctl/routing.py`)

- Update `ComplexityReport`:
  - Keep `scores: Mapping[int, int]` (default `{}` or positional-compatible) and add `tiers: Mapping[int, ModelTier] = field(default_factory=dict)` and `oversized: Mapping[int, bool] = field(default_factory=dict)`.
  - `score_for(task_id: int) -> int | None`: returns explicit score if present, else `None` (preserving legacy score behavior).
  - `tier_for(task_id: int) -> ModelTier | None`: returns `self.tiers[task_id]` if present, else `legacy_score_to_tier(score)` when `task_id in self.scores`, else `None`.
  - `is_oversized(task_id: int) -> bool`: returns `bool(self.oversized.get(task_id, False))`.
- Keep `parse_complexity_payload(data: Mapping[str, Any]) -> dict[int, int]` unchanged in signature and behavior for legacy callers, and add `parse_complexity_report_data(data: Mapping[str, Any]) -> ComplexityReport`:
  - Reads each dict entry in `data["complexityAnalysis"]`:
    - Parses integer `taskId`.
    - Parses optional valid `modelTier` (`"low"` | `"medium"` | `"high"`) into `tiers[task_id]`.
    - Parses optional integer `complexityScore` into `scores[task_id]`.
    - Parses optional bool `oversized` into `oversized[task_id]` when `True`.
  - Update `inspect_complexity_report` to build `ComplexityReport` using `parse_complexity_report_data(data)`.

### Tier-aware routing (`src/cyclopsctl/routing.py`)

- Add `model_tier: ModelTier | None = None` and `escalated_from: ModelTier | None = None` to `RoutingDecision`.
- Add `tiers: Mapping[ModelTier, str] | None = None` (stored as `tuple[tuple[ModelTier, str], ...]` or `TierRoutingOverrides` frozen dataclass with `low: str | None`, `medium: str | None`, `high: str | None` so `RoutingConfig` stays frozen and hashable!) and `escalate_on_failure: bool = True` to `RoutingConfig`.
- Add `resolve_model_for_tier(...) -> RoutingDecision`:
  - When `tier is None`: resolve via `fallback.missing_tier` → `fallback.missing_score` → `fallback.model` → `capabilities.composer` (with `fallback=True`).
  - When `routing_config.tiers` has an entry for `tier`: resolve that alias/model ID through `resolve_model_alias(...)`, applying the same `opus_enabled` / `fable_enabled` / `neon_enabled` gating and `_premium_substitute()` fallback as `_resolve_configured_score`.
  - Otherwise apply default tier bands:
    - `"low"` → `capabilities.composer`
    - `"medium"` → `capabilities.grok` if available else `capabilities.composer` (`fallback=True`)
    - `"high"` → `_resolve_advanced_band(...)` using `advanced_model` (`neon` | `opus` | `fable` | `grok`), falling back to Grok then `default_model`.
- Update `ModelRouter.route(self, task_id: int, *, min_tier: ModelTier | None = None) -> RoutingDecision`:
  - Determine `base_tier = self._report.tier_for(task_id)` and `score = self._report.score_for(task_id)`.
  - Compute `effective_tier = max_model_tier(base_tier, min_tier)`.
  - Set `escalated_from = base_tier` when `min_tier is not None` and `effective_tier != base_tier` (or `"low"` when `base_tier is None` and `min_tier is not None`), else `None`.
  - If `routing_config is not None and routing_config.uses_custom_rules` (legacy `[[routing.rules]]` mode):
    - Compute `effective_score = score` when `escalated_from is None` and `score is not None`, else `tier_to_legacy_score(effective_tier)` when `effective_tier is not None`, else `None`.
    - Delegate to `resolve_model_for_score(...)` and attach `model_tier=effective_tier, escalated_from=escalated_from`.
  - Otherwise delegate to `resolve_model_for_tier(effective_tier, ...)` and attach `complexity_score=score, model_tier=effective_tier, escalated_from=escalated_from`.
- Update `format_models_diagnostic` in `src/cyclopsctl/models.py` to display tier mappings (`low` → Composer, `medium` → Grok, `high` → configured `advanced_model`) alongside legacy score bands.

## Part 2: Task store, PRD parse classification, upgraded analyzer, and replanners

### Task models, store, and CLI (`src/cyclopsctl/tasks/types.py`, `src/cyclopsctl/tasks/models.py`, `src/cyclopsctl/tasks/store.py`, `src/cyclopsctl/tasks/cli.py`)

1. Add `"modelTier"`, `"tierReason"`, and `"oversized"` to `KNOWN_OPTIONAL_FIELDS` in `src/cyclopsctl/tasks/models.py`.
2. Add optional fields `model_tier: str | None = None` and `oversized: bool = False` on both `NextTaskResult` and `TaskShowDetail` in `src/cyclopsctl/tasks/types.py`.
3. Update `tag_has_unscored_tasks(tasks)` in `src/cyclopsctl/tasks/store.py`:
   - A non-done task is considered classified when **either** `task.get("modelTier")` is in `{"low", "medium", "high"}` **or** `task.get("complexity") is not None`.
   - Update `merge_complexity_rows` in `src/cyclopsctl/tasks/store.py` so rows containing `modelTier` (with or without `complexityScore`) merge cleanly and preserve `oversized` when present.
4. Update `src/cyclopsctl/tasks/cli.py`:
   - Populate `model_tier` and `oversized` in `task_to_next_result`, `show_task`, `_summary_task_dict`, `format_next_json`, and `format_show_text` (show `Model Tier: <tier>` and `(oversized)` when `oversized` is true; keep `Complexity:` line when legacy integer `complexity` is present).

### Emit tiers at `parse-prd` time (`src/cyclopsctl/templates/parse-prd-prompt.md`, `src/cyclopsctl/tasks/parse_prd.py`, `tests/fixtures/parse_prd_prompt_baseline.txt`)

1. Update `src/cyclopsctl/templates/parse-prd-prompt.md` (and update `tests/fixtures/parse_prd_prompt_baseline.txt` to match):
   - Remove the 1–10 complexity scoring target ("Size every task so it would score about 3–6 / split anything 7+") from **What ONE task is** and **Before you answer — self-check**. Keep the concrete scope-sizing rules (one cohesive surface, bounded files, single focused session, split monoliths).
   - Add two required task fields under **Required content per task**:
     - `modelTier` (one of `"low"`, `"medium"`, `"high"`): classified by **reasoning difficulty, subtlety, and architectural blast radius** — NOT by file count alone:
       - `"low"` — mechanical, pattern-following, well-specified work (config, scaffolding, simple CRUD/endpoints matching existing patterns, straightforward unit tests, copy/docs), even across several files when repetitive.
       - `"medium"` — default engineering work: business logic, multi-module contract wiring, non-trivial edge cases, refactoring existing behavior, or tricky test harnesses.
       - `"high"` — high reasoning difficulty or high blast radius regardless of file count: concurrency/locking/async races, subtle state machines & recovery loops, security/auth/crypto, data migrations, novel algorithms, parser/compiler edge cases, or foundational interfaces that many downstream tasks depend on.
     - `tierReason` (string, one concise sentence): explains why the task belongs in `modelTier`.
   - Include `"modelTier"` and `"tierReason"` in the JSON output shape example.
2. Update `src/cyclopsctl/tasks/parse_prd.py`:
   - In `_normalize_task_record`: validate and persist optional `"modelTier"` (case-insensitive `"low"` | `"medium"` | `"high"`; raise `TaskStoreValidationError` on invalid non-empty values so the existing parse repair turn fixes typos) and optional `"tierReason"` (stripped string). Preserve legacy `"complexity"` if present.
   - Add helper `build_report_from_parsed_tasks(tasks: Sequence[dict[str, Any]]) -> dict[str, Any] | None`:
     - When every task in `tasks` has a valid `"modelTier"`, build a report document (`meta` + `complexityAnalysis` rows with `taskId`, `taskTitle`, `modelTier`, `reasoning` from `tierReason`, `oversized: False`).
     - Otherwise return `None`.
   - In `parse_prd_with_cursor`: after `store.save_tag_tasks(...)`, if `build_report_from_parsed_tasks(tasks)` is non-`None`, persist it via `store.save_complexity_report(report, tag=active_tag)` so the tag is immediately ready for routing and `analyze-complexity` with `skip_if_exists=True` skips redundant re-scoring.

### Context-rich standalone analyzer (`src/cyclopsctl/templates/analyze-complexity-prompt.md`, `src/cyclopsctl/tasks/analyze.py`)

1. Update `src/cyclopsctl/templates/analyze-complexity-prompt.md`:
   - Replace the 1–10 size rubric with the 3-tier capability rubric (`"low"`, `"medium"`, `"high"` matching `parse-prd-prompt.md` verbatim) plus an independent `oversized` boolean (`true` only when the task bundles multiple unrelated surfaces and should be split; `false` otherwise).
   - Output shape per item in `complexityAnalysis`:
     ```json
     {
       "taskId": 1,
       "taskTitle": "Example task title",
       "modelTier": "medium",
       "oversized": false,
       "reasoning": "Implements retry state transitions with several edge cases."
     }
     ```
2. Update `src/cyclopsctl/tasks/analyze.py`:
   - Compute `downstream_counts: dict[int, int]` across all tasks in the active tag (counting how many other tasks list task `N` in `dependencies`).
   - Enrich `task_metadata_for_prompt(task, *, downstream_dependent_count: int = 0)` to include:
     - `id`, `title`, `description`, `details`
     - `paths`: list of strings (when present, else `[]`)
     - `testStrategy`: stripped string truncated to 600 characters (appending `"..."` when truncated)
     - `dependencies`: list of dependency ID strings
     - `downstreamDependentCount`: integer count of tasks depending on this task
   - Update `_normalize_analysis_item`:
     - Accept `modelTier` (`"low"` | `"medium"` | `"high"`, case-insensitive) as the primary field.
     - For graceful recovery if a model returns only legacy `complexityScore` (1–10), derive `modelTier = legacy_score_to_tier(score)` and preserve `complexityScore`.
     - Parse optional `oversized` boolean (default `False`; reject non-boolean values).
     - Return `{"taskId", "taskTitle", "modelTier", "oversized", "reasoning"}` (plus `"complexityScore"` only when provided).
   - Update `render_analyze_repair_prompt` to specify `modelTier` (`"low"`, `"medium"`, or `"high"`) and optional `oversized` boolean.
   - Update `backfill_task_complexity` (keeping the function name for callers/tests) to write `copy["modelTier"] = item["modelTier"]`, set `copy["oversized"] = True` when `item.get("oversized")` is true (omitting or removing `oversized` when false), and backfill `copy["complexity"]` only when `complexityScore` is present in `item`.
   - After saving the report in `analyze_complexity_with_cursor`, if any analyzed tasks have `oversized=True`, log a concise warning to stderr via `_log_analyze_progress` naming the oversized task IDs.

### Replan & iteration patches (`src/cyclopsctl/phases/replan_patch.py`, `src/cyclopsctl/iteration_plan.py`, prompt templates & fixtures)

1. Update `src/cyclopsctl/phases/replan_patch.py` and `src/cyclopsctl/iteration_plan.py`:
   - Accept optional `"modelTier"` (`"low"` | `"medium"` | `"high"`) on `add` operations alongside legacy `"complexity"` (1–10).
   - When `"modelTier"` is provided, validate it (raising `ReplanPatchError` / `IterationPlanError` on invalid strings), store `record["modelTier"] = tier`, and include `"modelTier": tier` in the complexity report row passed to `merge_complexity_rows`.
   - When only legacy `"complexity"` is provided, keep existing behavior and also derive `record["modelTier"] = legacy_score_to_tier(score)` and `"modelTier"` on the report row.
   - For stuck replans specifically (`apply_replan_patch(..., default_tier="medium")` when called from stuck-replan path), default newly added tasks with neither `modelTier` nor `complexity` to `"medium"`.
2. Update `src/cyclopsctl/templates/replan-gate-prompt.md`, `src/cyclopsctl/templates/replan-stuck-prompt.md`, `src/cyclopsctl/templates/iterate-prompt.md`, and their matching baseline fixtures (`tests/fixtures/replan_gate_prompt_baseline.txt`, `tests/fixtures/replan_stuck_prompt_baseline.txt`) to document `"modelTier"` (`"low"` | `"medium"` | `"high"`) instead of `"complexity": 5`.

## Part 3: Runtime tier escalation on failure (`src/cyclopsctl/loop.py`)

In `_run_cycle_loop` (`src/cyclopsctl/loop.py`):

1. Maintain `escalated_tier_by_task: dict[int, ModelTier] = {}` across cycles of one invocation (never written to `tasks.json` or `complexity-report.json`).
2. Add pure helper `_escalate_task_tier(task_id: int, *, current_tier: ModelTier | None, escalated_tiers: dict[int, ModelTier], config: CyclopsctlConfig, log: CycleLogger, reason: str, cycle_number: int) -> ModelTier | None`:
   - Returns `None` if `config.routing is not None and not config.routing.escalate_on_failure`.
   - Computes `base = max_model_tier(current_tier or "low", escalated_tiers.get(task_id))` and `promoted = next_higher_tier(base)`.
   - If `promoted is None` (already `"high"`), returns `None` (no-op).
   - Stores `escalated_tiers[task_id] = promoted`, emits a `CycleLogger` warning (`f"Task {task_id}: escalating model tier from {base} to {promoted} ({reason})"` with `task_id`, `previous_tier=base`, `escalated_tier=promoted`, `reason=reason`), and records a runtime fact (`extra_tags=("routing",)`).
   - Returns `promoted`.
3. Pass `min_tier=escalated_tier_by_task.get(task_id)` into `model_router.route(task_id, min_tier=...)` when selecting the model for a single-task cycle and for parallel batch members.
4. Trigger `_escalate_task_tier(...)` on:
   - **Reopened dependency owners:** When `_reopen_breach_owners` reopens one or more done owner tasks, escalate each reopened `owner_id` (using `model_router.complexity_report.tier_for(owner_id)` as `current_tier`, `reason="reopened after path breach"`).
   - **Recovery resume:** When `_invoke_run_recovery` returns a resumable action (`"resolved"`, `"widen_paths"`, or `"retry_with_fallback_model"`) for `affected_task_ids`, escalate each affected task ID (`reason=f"recovery {action}"`).
   - **Unresolved verification regression before retry:** When a task raises `VerificationFailedError` (under `on_failure = "stop"` with recovery resuming) or is reopened/retried after verification failure, escalate that `task_id` (`reason="verification failure"`).
5. Clear `escalated_tier_by_task.pop(task_id, None)` when `task_id` completes `done`.
6. When `advanced_model = "grok"` or `disable_premium_runtime()` has downgraded `"high"` to Grok, escalating `medium → high` still resolves cleanly through `model_router.route(...)` onto Grok without error or infinite retry.

## Part 4: Handover display, bootstrap sync, and memory nudge (`src/cyclopsctl/prompt.py`, `src/cyclopsctl/bootstrap.py`, `src/cyclopsctl/parallel_schedule.py`, `src/cyclopsctl/config.py`, `src/cyclopsctl/loop.py`)

1. **`src/cyclopsctl/prompt.py`:**
   - Update `format_model_selection(complexity: int | None, *, model_tier: str | None = None) -> str`:
     - When `model_tier` is `"high"`, `"medium"`, or `"low"`, render the tier directly (e.g. `Model tier **high** → configured advanced model (neon, opus, fable, or grok)...`, `Model tier **medium** → **Grok** (`grok`)...`, `Model tier **low** → **Composer 2.5** (`composer-2.5`)...`).
     - When `model_tier` is `None`, preserve existing numeric `complexity` formatting for legacy queues.
   - Update `render_handover` (and `src/cyclopsctl/bootstrap.py` / `src/cyclopsctl/parallel_schedule.py` where `TaskShowDetail` is hydrated from the report):
     - Show `| Model Tier | <tier> |` in the handover metadata table (with `(oversized)` suffix when `task.oversized` is true); retain `| Complexity | <score> |` only when `model_tier` is `None` and legacy `complexity` is set (or show `unknown` when neither is set).
     - Hydrate `model_tier` from `report.tier_for(task_detail.numeric_id)` when `task_detail.model_tier is None`.
2. **Memory fact nudge (`src/cyclopsctl/config.py`, `src/cyclopsctl/loop.py`):**
   - Add `nudge_min_tier: str = "medium"` to `MemoryConfig` (validated in `parse_memory_config`).
   - Update `_maybe_nudge_for_facts` in `src/cyclopsctl/loop.py`:
     - Accept optional `model_tier: str | None = None` alongside `complexity_score: int | None`.
     - Resolve effective tier from `model_tier` → `task.model_tier` → (`legacy_score_to_tier(score)` when `score is not None`).
     - If effective tier is set and `config.memory.nudge_min_complexity == DEFAULT_MEMORY_NUDGE_MIN_COMPLEXITY` (or `model_tier` is explicitly set), nudge when `_TIER_RANK[tier] >= _TIER_RANK[config.memory.nudge_min_tier]`.
     - If only legacy `complexity_score` is present and the operator explicitly customized `nudge_min_complexity`, honor `score >= config.memory.nudge_min_complexity`.

## Part 5: Grok advanced preset (`500k` context + highest effort) and TUI fast/variant model labels (`src/cyclopsctl/models.py`, `src/cyclopsctl/routing.py`, `src/cyclopsctl/loop.py`, `src/cyclopsctl/tui.py`)

### 1. Grok advanced preset (`src/cyclopsctl/models.py`, `src/cyclopsctl/routing.py`)

1. **Extended-context detection (`src/cyclopsctl/models.py`):**
   - Add `"500k"`, `"512k"` (and any numeric `<N>k` with `N >= 500` or `<N>m` with `N >= 1`) to extended-context detection in `_is_extended_context_param` so Grok's `500k` context variant (old Max Mode) is recognized alongside `1m` / `1000k` / `max=true`.
   - Ensure standard `detect_grok_standard` / `detect_grok_fast` (used for `medium`-tier tasks) continue to prefer non-extended-context variants at `effort=high` when both standard and extended-context variants exist, so `medium` tasks don't unnecessarily pay extended-context cost.
2. **Add `detect_grok_advanced(models: Sequence[SDKModel]) -> ModelSelection | None` (`src/cyclopsctl/models.py`):**
   - Filters to newest stable Grok generation (`_prefer_stable_models(models, _is_grok_model)`).
   - Scores variants to prefer:
     1. Newest generation (`generation_rank`, largest weight).
     2. Extended context (`context` >= `500k` or `max=true` / `max_mode=true` / `"max mode"` display name — bonus `+100`).
     3. Highest available effort (`_effort_rank`: `max`=5 → `+50`, `xhigh`/`extra-high`=4 → `+40`, `high`=3 → `+30`, `medium`=2 → `+15`, `low`=1 → `+5`).
     4. Non-fast (`fast=false` or no `fast=true` param — bonus `+20`, falling back to `fast=true` only if no non-fast variant exists).
   - Falls back cleanly to standard Grok (at highest available effort) if the catalog lists no extended-context Grok variant.
3. **Expose `grok_advanced: ModelSelection | None = None` on `ModelCapabilities` (`src/cyclopsctl/models.py`):**
   - Populated by `discover_model_capabilities(...)` via `detect_grok_advanced(models)`.
   - Displayed in `format_models_diagnostic` as `Grok advanced (tier high / 500k + max effort): <selection>`.
4. **Route `high`-tier Grok to `grok_advanced` (`src/cyclopsctl/routing.py`):**
   - In `_resolve_advanced_band`, `_premium_substitute`, and `resolve_model_for_tier` (when `tier == "high"`): whenever the `"high"` tier resolves to Grok (either because `advanced_model == "grok"` or because another advanced model is unavailable / billing-disabled), pick `capabilities.grok_advanced or capabilities.grok` instead of `capabilities.grok`.
   - When `tier == "medium"`, keep using `capabilities.grok` (standard context, `effort=high`, respecting `grok_tier`).
   - Add `"grok-advanced"` as a recognized model alias in `KNOWN_MODEL_ALIASES` / `_ALIAS_TO_CANONICAL` / `resolve_model_alias` so `[routing.tiers] high = "grok-advanced"` also works explicitly.

### 2. TUI and log fast/variant model labels (`src/cyclopsctl/models.py`, `src/cyclopsctl/loop.py`, `src/cyclopsctl/tui.py`)

1. **Add `format_model_display_name(selection: ModelSelection) -> str` in `src/cyclopsctl/models.py`:**
   - Starts with `base = selection.id`.
   - If `_params_indicate_fast(selection.params)` is true and `not base.lower().endswith(("-fast", "_fast"))`: append `"-fast"` directly behind the model name (e.g. `ModelSelection(id="composer-2.5", params=(fast=true,))` → `"composer-2.5-fast"`, `ModelSelection(id="grok-4.7", params=(effort=high, fast=true))` → `"grok-4.7-fast"`).
   - Collect concise non-default qualifiers when present in `selection.params`:
     - Extended context value (`_is_extended_context_param(p)` → e.g. `"500k"`, `"1m"`, or `"max"` if toggled via `max=true` with no context value).
     - Highest effort (`_canonical_effort(val)` in `{"xhigh", "max"}` → e.g. `"xhigh"`, `"max"`).
   - If qualifiers are non-empty, append `f" ({', '.join(qualifiers)})"` (e.g. `"grok-4.7 (500k, xhigh)"`).
   - When `selection.params` is empty (or contains only `fast=false` and standard `effort=high` / standard context), return `selection.id` unchanged (e.g. `"composer-2.5"`, `"grok-4.7"`), preserving full backward compatibility for existing log/summary assertions.
2. **Surface the formatted label across TUI and logs (`src/cyclopsctl/loop.py`, `src/cyclopsctl/tui.py`):**
   - Pass `format_model_display_name(routing.model)` as `model_id` into `log.log_cycle_start(...)`, `log.log_cycle_complete(...)`, `CycleOutcome.model_id`, `RunStateTracker` active model field, and parallel batch member `"model"` entries so the dashboard `Model` row, parallel member panes, and post-run summary table all display `composer-2.5-fast`, `grok-4.7-fast`, or `grok-4.7 (500k, xhigh)` accurately.
   - Keep raw `routing.model.id` for SDK `create_local_agent` calls, `tried_models` / `excluded_models_by_task` sets, and `model_router.next_fallback_model(...)` lookups so fallback chains and deduplication stay keyed on canonical model IDs.

## Files

| File | Role |
|---|---|
| `src/cyclopsctl/routing.py` | `ModelTier`, conversion & ladder helpers, `TierRoutingOverrides`, `escalate_on_failure`, `ComplexityReport.tiers`/`oversized`/`tier_for`, `parse_complexity_report_data`, `resolve_model_for_tier`, `ModelRouter.route(..., min_tier=...)`, `grok-advanced` alias & `high`-tier Grok resolution |
| `src/cyclopsctl/models.py` | Recognize `500k` extended context, `detect_grok_advanced`, `ModelCapabilities.grok_advanced`, `format_model_display_name`, update `format_models_diagnostic` for tier + Grok-advanced reporting |
| `src/cyclopsctl/config.py` | Parse `[memory] nudge_min_tier`, document/pass `[routing]` tier fields |
| `src/cyclopsctl/tasks/types.py` | Add `model_tier` and `oversized` to `NextTaskResult` and `TaskShowDetail` |
| `src/cyclopsctl/tasks/models.py` | Add `"modelTier"`, `"tierReason"`, `"oversized"` to `KNOWN_OPTIONAL_FIELDS` |
| `src/cyclopsctl/tasks/store.py` | Update `tag_has_unscored_tasks` and `merge_complexity_rows` for `modelTier`/`oversized` |
| `src/cyclopsctl/tasks/cli.py` | Populate and display `model_tier` / `oversized` in `tasks next` and `tasks show` |
| `src/cyclopsctl/templates/parse-prd-prompt.md` | Emit `modelTier` + `tierReason` per task; decouple task sizing from complexity scores |
| `tests/fixtures/parse_prd_prompt_baseline.txt` | Keep baseline fixture synchronized with `parse-prd-prompt.md` |
| `src/cyclopsctl/tasks/parse_prd.py` | Validate `modelTier`/`tierReason`, persist report directly when all parsed tasks carry `modelTier` |
| `src/cyclopsctl/templates/analyze-complexity-prompt.md` | 3-tier capability rubric + `oversized` boolean output shape |
| `src/cyclopsctl/tasks/analyze.py` | Feed `paths`, truncated `testStrategy`, `dependencies`, `downstreamDependentCount`; validate/backfill `modelTier` + `oversized`; warn on oversized tasks |
| `src/cyclopsctl/phases/replan_patch.py` | Accept `modelTier` (and legacy `complexity`), default stuck-replan additions to `"medium"` |
| `src/cyclopsctl/iteration_plan.py` | Accept `modelTier` (and legacy `complexity`) on iteration planner tasks |
| `src/cyclopsctl/templates/replan-gate-prompt.md` | Document `modelTier` on added tasks |
| `src/cyclopsctl/templates/replan-stuck-prompt.md` | Document `modelTier` on stuck-replan tasks |
| `src/cyclopsctl/templates/iterate-prompt.md` | Document `modelTier` on iteration-planner tasks |
| `tests/fixtures/replan_gate_prompt_baseline.txt` | Keep baseline fixture synchronized with `replan-gate-prompt.md` |
| `tests/fixtures/replan_stuck_prompt_baseline.txt` | Keep baseline fixture synchronized with `replan-stuck-prompt.md` |
| `src/cyclopsctl/prompt.py` | Tier-aware `format_model_selection` and handover metadata table |
| `src/cyclopsctl/bootstrap.py` | Hydrate `model_tier` and `oversized` when syncing handover |
| `src/cyclopsctl/parallel_schedule.py` | Hydrate `model_tier` for parallel batch tasks |
| `src/cyclopsctl/loop.py` | `escalated_tier_by_task` tracking, `_escalate_task_tier`, pass `min_tier` to `route()`, tier-aware `_maybe_nudge_for_facts`, emit `format_model_display_name(routing.model)` to logs/TUI/outcomes |
| `src/cyclopsctl/tui.py` | Verify fast/variant display labels render cleanly in `Model` row, parallel member panes, and summary table |
| `cyclopsctl.toml.example` | Document `[routing] escalate_on_failure`, `[routing.tiers]`, `[routing.fallback] missing_tier`, and `[memory] nudge_min_tier` |

## Tests

Pytest only, with fake agents and temporary directories (no live SDK calls):

- **Tier routing & backward compatibility (`tests/test_routing.py`, `tests/test_config.py`):**
  - `ComplexityReport` parses new `modelTier`/`oversized` rows and legacy `complexityScore`-only rows; `tier_for()` maps legacy `1–5 → low`, `6–8 → medium`, `9–10 → high`.
  - Default routing maps `low → Composer`, `medium → Grok`, `high → advanced_model` (`neon`/`opus`/`fable`/`grok`), with billing fallback (`disable_premium_runtime()`) downgrading `high → Grok`.
  - When `advanced_model = "grok"` (or when a `high` task falls back to Grok after credits run out), routing selects `capabilities.grok_advanced` (500k + highest effort) while `medium` tasks stay on `capabilities.grok`.
  - Custom `[routing.tiers]` overrides resolve aliases (including `"grok-advanced"`) and respect `fable_enabled` / `opus_enabled` / `neon_runtime_enabled`; combining `[routing.tiers]` and `[[routing.rules]]` raises `ConfigError`.
  - `ModelRouter.route(task_id, min_tier="medium")` promotes a `low` task to Grok and sets `escalated_from="low"`, while `min_tier="low"` never downgrades a `high` task.
  - `[memory] nudge_min_tier` validates `"low"`/`"medium"`/`"high"` and rejects invalid values.
- **Grok advanced discovery & model display labels (`tests/test_models.py`, `tests/test_tui.py`, `tests/test_loop.py`):**
  - `detect_grok_advanced` selects the newest stable Grok variant with `context=500k` (or `1m` / `max=true`) and highest effort (`max` > `xhigh` > `high`), non-fast, and falls back to standard Grok when no extended-context variant exists; `detect_grok_standard` still avoids `500k` when a standard-context variant exists.
  - `format_model_display_name` returns `"composer-2.5-fast"` when `fast=true` is in params (without double-suffixing `"composer-2.5-fast"`), `"grok-4.7-fast"` for fast Grok, `"grok-4.7 (500k, xhigh)"` for Grok advanced, and plain `"composer-2.5"` / `"grok-4.7"` for standard variants.
  - Dashboard rendering (`RichCycleLogger`) and `CycleOutcome.model_id` display `"composer-2.5-fast"` when Composer runs with `fast=true`.
- **PRD parse & store (`tests/test_parse_prd.py`, `tests/test_parse_prd_prompt.py`, `tests/test_task_store.py`, `tests/test_tasks_cli.py`):**
  - `parse-prd` accepts valid `modelTier` + `tierReason`, rejects invalid `modelTier` values (triggering repair), and writes the tag's complexity report automatically so `tag_has_unscored_tasks` returns `False` and `analyze-complexity` skips when `skip_if_exists=True`.
  - `tasks show` and `tasks next` surface `model_tier` and `oversized`.
- **Upgraded analyzer (`tests/test_analyze.py`, `tests/test_cli_analyze_complexity.py`):**
  - `render_analyze_prompt` includes `paths`, truncated `testStrategy`, `dependencies`, and accurate `downstreamDependentCount` for each task.
  - `parse_analysis_response` validates `modelTier` + `oversized`, still tolerates legacy `complexityScore`-only replies by deriving `modelTier`, backfills `modelTier` and `oversized` onto `tasks.json`, and emits an stderr warning when any task is `oversized: true`.
- **Replanners & iteration planner (`tests/test_replan_patch.py`, `tests/test_replan_context.py`, `tests/test_iteration_plan.py`):**
  - Replan and iteration patches accept `modelTier` (and legacy `complexity`), merge `modelTier` rows into the tag report, and default stuck-replan additions to `"medium"` when omitted.
- **Runtime tier escalation & memory nudge (`tests/test_loop.py`, `tests/test_loop_reopen.py`, `tests/test_loop_recovery.py`, `tests/test_auto_memory.py`):**
  - A `low` task that gets reopened (path breach) or resumes after recovery escalates to `medium` (Grok) on the next attempt and logs a routing warning + runtime fact; a second escalation promotes `medium → high` (`advanced_model`); completing the task clears its escalation entry.
  - `[routing] escalate_on_failure = false` disables escalation.
  - Escalating `medium → high` when `advanced_model = "grok"` upgrades from standard Grok (`capabilities.grok`) to `capabilities.grok_advanced` (500k + highest effort); when `grok_advanced` is unavailable it stays cleanly on Grok with no error.
  - `_maybe_nudge_for_facts` skips `low` tasks and nudges `medium` and `high` tasks under default `nudge_min_tier = "medium"`.
- **Handover & diagnostics (`tests/test_bootstrap.py`, `tests/test_models.py`, `tests/test_cyclopsctl_toml_example.py`):**
  - `render_handover` displays `Model Tier` for tier-classified tasks and retains legacy `Complexity` display for score-only tasks.
  - `cyclopsctl.toml.example` parses cleanly with the updated comments/keys.

## Acceptance

- `python -m pytest` passes with zero regressions across routing, config, parse-prd, analyze-complexity, replan, iteration, task store/CLI, handover/bootstrap, memory, models, TUI, and loop tests.
- Parsing a PRD with `parse-prd` produces `modelTier` (`low`/`medium`/`high`) directly on every task — assigning `"high"` to a small, subtle concurrency/state-machine task and `"low"` to a multi-file mechanical boilerplate task — and writes the tag report so `analyze-complexity` does not overwrite it on the default path.
- Running `analyze-complexity` on an unclassified queue feeds `paths`, `testStrategy`, `dependencies`, and `downstreamDependentCount`, backfills `modelTier`, and flags oversized tasks separately without misrouting them to `advanced_model`.
- Replaying a `low`-tier (Composer) task that fails verification or gets reopened automatically escalates its retry to `medium` (Grok), and a `medium`-tier task that fails/reopens escalates to `high` (`advanced_model`, using `grok_advanced` with `500k` context and highest effort when `advanced_model = "grok"` or after premium credits are exhausted).
- Running a cycle with `composer_tier = "fast"` or `grok_tier = "fast"` displays `composer-2.5-fast` / `grok-4.7-fast` in the TUI `Model` row and summary table; running a `high`-tier task on Grok displays `grok-4.7 (500k, xhigh)` (or the active highest-effort/context suffix).
- Loading an existing project with only legacy 1–10 `complexity-report.json` scores and custom `[[routing.rules]]` continues to route identically with zero manual migration.
