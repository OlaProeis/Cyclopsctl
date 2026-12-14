# Runtime tier escalation (`loop.py`)

Per-run promotion of under-routed tasks when a cycle fails and retries within one `cyclopsctl run` invocation. State lives only in memory (`escalated_tier_by_task`); it is not written to `tasks.json` or `complexity-report.json`.

## State and routing

- `_run_cycle_loop` initializes `escalated_tier_by_task: dict[int, ModelTier] = {}`.
- `_route_for_task(model_router, task_id, escalated_tier_by_task)` passes `min_tier=escalated_tier_by_task.get(task_id)` into `ModelRouter.route` for single-task cycles, parallel batch members, dirty-main cleanup, and pre-cycle routing checks.
- When a task counts toward the completed-task budget, the loop clears `escalated_tier_by_task.pop(task_id, None)` alongside `excluded_models_by_task`.

See `docs/runtime/tier-aware-routing.md` for how `min_tier` raises the effective tier and sets `RoutingDecision.escalated_from`.

## `_escalate_task_tier`

Pure helper in `loop.py`:

- Returns `None` immediately when `config.routing is not None` and `not config.routing.escalate_on_failure` (default `escalate_on_failure` is `true`; see `docs/setup/tier-routing-config.md`).
- Computes `base = max_model_tier(current_tier or "low", escalated_tiers.get(task_id))`, then `promoted = next_higher_tier(base)`.
- No-op when already `high` (`promoted is None`).
- Stores `escalated_tiers[task_id] = promoted`, logs a `CycleLogger` warning with `previous_tier` / `escalated_tier` / `reason`, and records a runtime fact with `extra_tags=("routing",)` when `[memory] auto_runtime_facts` is on.

## Trigger points

| Event | Tasks escalated | `reason` |
|-------|-----------------|----------|
| Path-breach reopen (`_reopen_breach_owners`) | Each reopened owner id | `reopened after path breach` |
| Recovery resume (`_invoke_run_recovery`, action in `resolved` / `widen_paths` / `retry_with_fallback_model`) | `affected_task_ids` | `recovery {action}` |
| `VerificationFailedError` before recovery (`_offer_exception_recovery`) | `task_id` on the exception (or fallback id) | `verification failure` |

Recovery does **not** escalate again for `kind == "verification_failed"` so a verification failure plus recovery resume only promotes one rung via the verification path.

## Disabling escalation

Set `[routing] escalate_on_failure = false` in `cyclopsctl.toml`. Config parsing: `docs/setup/tier-routing-config.md`.

## Tests

```bash
python -m pytest tests/test_loop.py tests/test_loop_reopen.py tests/test_loop_recovery.py -k escalate
```

Parallel clean-main mocks should accept `route(..., min_tier=None)` because `_recover_dirty_main_checkout` uses `_route_for_task`.

## Related

- Tier helpers: `docs/runtime/model-tier.md`
- `min_tier` routing: `docs/runtime/tier-aware-routing.md`
- Config flag: `docs/setup/tier-routing-config.md`
- PRD: `docs/archive/prd-model-tier-routing.md`