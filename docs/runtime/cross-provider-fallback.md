# Cross-provider fallback routing

When a runtime model refuses or blocks a task on policy grounds, cyclopsctl may switch to another **provider** without changing complexity bands or `[routing]` TOML. Task selection and primary routing stay in `resolve_model_for_score` / `ModelRouter.route`; fallback picks the next model id for retry.

## When this applies

`should_retry_with_fallback_model` in `runner.py` (see `docs/runtime/provider-content-refusal.md`) decides whether an implementation failure should try another model. `_run_implementation_phase` in `loop.py` calls `ModelRouter.next_fallback_model` when that helper is true on an implementation `AgentRunError`.

## APIs (`routing.py`)

| Function | Role |
|----------|------|
| `resolve_fallback_model(failed_model_id, *, excluded_model_ids=(), capabilities=None)` | Return the next `ModelSelection` after a failed id, or `None` when no candidate remains. |
| `ModelRouter.next_fallback_model(failed_model_id, *, excluded_model_ids=())` | Same as above using the router’s discovered `ModelCapabilities`. |

**Excluded ids:** Compared case-insensitively. The failed model id is always skipped even if it is not listed in `excluded_model_ids`.

**Capability defaults:** `grok_standard` and `composer_standard` come from `ModelCapabilities` when present; otherwise `GROK_MODEL_ID` (`grok-4.7`) and `COMPOSER_MODEL_ID` (`composer-2.5`) from `models.py`.

## Provider family → candidate order

Family is inferred from substrings in `failed_model_id.lower()` (first matching rule):

| Family signal in failed id | Candidates (in order) |
|---------------------------|------------------------|
| `gemini` or `neon` | Grok standard, Composer standard |
| `claude`, `fable`, `opus`, or `sonnet` | Grok standard, Composer standard |
| `grok` | Composer standard only |
| `composer` | Grok standard only |
| Anything else | Grok standard, Composer standard |

The first candidate whose `.id` is not the failed id and not excluded wins.

Example chain for a refused Neon task: `gemini-4-neon` → `grok-4.7` → `composer-2.5` → `None` once all three ids are in `excluded_model_ids`.

## Implementation loop (`loop.py`)

`_run_implementation_phase` runs the implementation prompt and may retry on a different **model id** without changing task routing bands or disabling the primary provider for later tasks.

| Parameter | Role |
|-----------|------|
| `excluded_models` | Model ids already refused this task turn; if the routed id is listed, the first non-excluded fallback is chosen before the first `make_session` call. |
| `fallback_resume_note` | Optional text merged ahead of any transient `resume_note` and prepended to the implementation body. |

On each attempt, Opus/Fable **billing** failures still use `should_retry_with_composer_after_opus_failure` and `model_router.disable_premium_runtime()` (unchanged). **Content refusals** use a separate branch:

1. Add `current_routing.model.id` to `tried_models`.
2. `next_model = model_router.next_fallback_model(refused_id, excluded_model_ids=tried_models)`; re-raise the `AgentRunError` if `next_model` is `None`.
3. Log a warning with `task_id`, `refused_model_id`, `fallback_model_id`, and `bridge_error_code`; append an orchestrator runtime fact with tag `routing` when `[memory] auto_runtime_facts` is on.
4. If `worktree_changed_since` relative to implementation start, prepend `_PARTIAL_WORK_FALLBACK_RESUME_NOTE` so the fallback model finishes partial edits instead of redoing work.
5. `replace(current_routing, model=next_model)` and start a **new** session (up to `_CROSS_PROVIDER_FALLBACK_MAX_SWITCHES` = 2 switches, 3 model attempts per turn).

Neon/Grok/Composer runtime enable flags are not cleared on cross-provider fallback (only the premium billing path disables premium runtime).

## Recovery-agent fallback across cycles

When `run_recovery` returns `retry_with_fallback_model`, `_run_cycle_loop` maintains `excluded_models_by_task` and `fallback_notes_by_task`, verifies a fallback model remains, and passes `excluded_models` / `fallback_resume_note` into the next `_run_cycle_with_retry`. See `docs/tasks/recovery-loop-fallback-model.md`.

## Out of scope here

- Complexity score bands and `[routing]` syntax

## Tests

- `tests/test_routing.py` — neon/fable/grok/composer chains and case-insensitive exclusions.
- `tests/test_loop_recovery.py` — neon refusal → grok retry with partial-work note, two-switch cap, entry-time `excluded_models`, and recovery `retry_with_fallback_model` wiring.