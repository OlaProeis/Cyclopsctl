# Provider content-refusal detection

Detect upstream model-provider content-policy and safety refusals from bridge error text and `AgentRunError` fields so cyclopsctl does not send a same-agent continue that repeats an identical prompt on a provider that just refused it. **`resolve_fallback_model`** in `routing.py` picks the next provider id; **`_run_implementation_phase`** in `loop.py` retries on that id when `should_retry_with_fallback_model` is true (see `docs/runtime/cross-provider-fallback.md`).

## Signals

`bridge_store.is_provider_content_refusal_code(code)` returns true when `code` (case-insensitive) contains any of:

- `refused to serve this request`
- `based on the content`
- `content policy` / `content filter`
- `safety policy` / `safety filter`
- `blocked by safety`

`None` and empty strings return false. Auth, quota, and transport-drop wording are not matched (see `is_backend_rejection_code` and `docs/runtime/transient-retry.md`).

## Runner helpers

| Function | Role |
|----------|------|
| `should_retry_with_fallback_model(exc)` | True for `RunFailureKind.RUN` when refusal text appears on `exc.bridge_error_code`, `exc.result_detail`, or `str(exc)`; false when `budget_exceeded` or `interrupted`. |
| `should_continue_same_agent(exc)` | Returns false when `should_retry_with_fallback_model` is true, even if `result_detail` is empty. |

`loop.py` `_run_implementation_phase` combines `should_retry_with_fallback_model` with `ModelRouter.next_fallback_model` (capped cross-provider switches per task turn). Same-agent continue still returns false when the refusal helper is true.

## Modules

| Module | Role |
|--------|------|
| `bridge_store.py` | `is_provider_content_refusal_code` |
| `runner.py` | `should_retry_with_fallback_model`, updated `should_continue_same_agent` |

## Tests

- `tests/test_bridge_store.py` — refusal substring matching vs auth/transport
- `tests/test_runner.py` — `should_continue_same_agent` false when fallback retry is indicated