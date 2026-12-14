# Transient retry on agent failures

Per-cycle retry for short-lived agent failures during `cyclopsctl run`. **Enabled by default** (`retry_on = "transient"`); set `retry_on = "off"` / `--retry-on off` to stop on the first failure.

## Configuration

| Setting | Default | CLI |
|---------|---------|-----|
| `retry_on` | `transient` | `--retry-on transient` / `--retry-on off` |
| `retry_max_attempts` | `3` | `--retry-max-attempts N` |
| `retry_backoff_seconds` | `5, 15` | `--retry-backoff-seconds 5,15` |

TOML example (`cyclopsctl.toml.example`):

```toml
retry_on = "transient"
retry_max_attempts = 3
retry_backoff_seconds = [5, 15]
```

## Behavior

When `retry_on = "transient"`, each cycle retries up to `retry_max_attempts` times on a transient `AgentRunError`. The full implement → update → verify cycle is retried with a **fresh agent**; the selected task is resolved once per cycle.

**Retried:**

- `RunFailureKind.STARTUP` — SDK create/send/wait `CursorAgentError` where `is_retryable` is true, or the message/status suggests connectivity or startup instability (network, timeout, rpc, 502/503/504, etc.).
- `RunFailureKind.RUN` with **empty SDK detail** — the run completed with `status == "error"` but the SDK returned no result text. In practice this is an upstream infrastructure blip (model/server/connection inside the agent host), not an agent logical failure; retrying the cycle with a fresh agent is the same recovery as a manual relaunch.

**Instant rejections are resent in place first:** a run that reaches `status == "error"` within `INSTANT_RUN_FAILURE_SECONDS` (15 s) of `send` with no streamed activity and no agent output in the conversation - or whose bridge `error_code` is an up-front backend refusal (`bridge_store.is_backend_rejection_code`: "Authentication error …", `resource_exhausted`, rate limit) - never reached the model. `CycleSession._send_with_instant_failure_backoff` resends the **identical prompt** after `INSTANT_FAILURE_BACKOFF_SECONDS` (30 s, 120 s, 300 s), checking `stop_requested` every second of the pause. A "continue where you left off" nudge 0.2 s later cannot outlast such a blip, and a fresh agent would redo the task. Transport-drop codes ("Connection stalled", "Stream closed …") are deliberately not treated as rejections: after those the agent may be mid-work. `--retry-on off` disables the resends (`CycleSession.instant_failure_backoff_seconds = ()`). `AgentRunError.run_duration_seconds`, `.activity_seen`, `.bridge_error_code` and `.instant_retries` carry the evidence into the failure report.

**Same-agent continue next:** `CycleSession` sends one continue nudge on the live agent before the loop considers a fresh-agent retry (see `docs/runtime/agent-session.md`). That recovers the common case where `wait()` returned `error` with no detail but the handle is still usable. Provider content-policy refusals skip same-agent continue (`should_retry_with_fallback_model` / `is_provider_content_refusal_code` — see `docs/runtime/provider-content-refusal.md`).

**Update phase degrades to bookkeeping:** when the *update* run fails with an empty-detail error after the resends and the continue (or exceeds its budget), `loop._should_degrade_update_breach` lets cyclopsctl mark the task done and write the next handover itself instead of ending the run - the implementation is already verified and on disk, and the update is bookkeeping. A runtime fact (`infrastructure`, `update` tags) records that docs/facts for the task may be missing. Failures the SDK explains (`result_detail`) and interrupts still propagate.

**Verify-fix phase degrades to "still failing":** the same-agent fix round after a red cyclopsctl verification (`CycleSession.run_verify_fix`) gets the resends and the same-agent continue like implementation. If it still fails (any `AgentRunError` except an interrupt), `_run_orchestrator_verification` re-runs the suite and lets `[verification] on_failure` decide, instead of ending the run — the implementation is finished and the fix is best effort. See `docs/runtime/orchestrator-verification.md`.

**Not retried:** run errors that carry an SDK detail (e.g. billing/credits — see the Opus → Composer fallback in `loop.py`), budget breaches (`AgentRunError.budget_exceeded`, see `docs/runtime/run-budget.md`), errors raised after Ctrl+C (`AgentRunError.interrupted`), handover verification errors, task queue errors, config errors, auth failures, other non-transient startup errors, or empty-detail run errors **after** a same-agent continue when the agent was already mid-work. Fresh-agent retry in that case re-runs the whole implementation (often another full suite) and frequently re-triggers OOM or host drops. Work is already on disk; relaunch the queue.

**Productive-drop guard (git-based):** `loop.py` captures a `WorktreeFingerprint` (HEAD + hash of `git status --porcelain`, ignoring `.cyclopsctl/`) at cycle start. When an empty-detail run error arrives and the tree changed, the error is annotated `work_in_progress=True`, which is authoritative over the older text heuristics (`looks_like_productive_run_drop`) and suppresses the fresh-agent retry. Fresh retries for empty-detail run errors are additionally capped at `MAX_EMPTY_DETAIL_RUN_ATTEMPTS` (2 attempts total, i.e. one retry) regardless of `retry_max_attempts`.

Each retry logs a warning with `attempt`, `max_attempts`, `retry_delay_seconds`, and error context. `stop_requested` is checked before every retry sleep and at the start of every cycle, so Ctrl+C during backoff never spawns a new agent.

## Diagnostics for errored runs with no SDK detail

When a run errors with an empty SDK result, `runner.extract_run_error_detail` fetches the run conversation (`run.conversation_json()`) best-effort and attaches the most recent error-keyed string (or the agent's last prose) as `AgentRunError.diagnostic_detail`. Billing fallback still keys off `result_detail` only. After a same-agent continue, `looks_like_productive_run_drop` uses the diagnostic (and exception text) to skip a fresh-agent retry. The failure report shows the diagnostic as a `context:` line and notes when continue already ran.

The SDK `RunResult` carries no error message, but the Windows bridge records one in its SQLite store (`<stateRoot>/index.db`, table `runs`, column `error_code`). `bridge_store.lookup_run_error_code(run_id)` reads it read-only (`mode=ro`, 1 s timeout, never raises); `sdk_bridge` registers the `stateRoot` from the bridge discovery line, with a fallback scan of `~/.cursor/projects/*/sdk-agent-store/*/index.db`. The code appears as `(bridge: …)` in the exception message, as a `bridge:` line in the failure report (with a login/usage hint for backend rejections), and as `bridge_error_code` on the `error` log event.

## Modules

| Module | Role |
|--------|------|
| `runner.py` | `is_transient_cursor_agent_error`, `is_transient_agent_failure`, `should_continue_same_agent`, `should_retry_with_fallback_model`, `is_instant_infrastructure_failure`, `looks_like_productive_run_drop`, `extract_run_error_detail`, backoff helpers |
| `bridge_store.py` | Read-only `runs.error_code` lookup, `is_backend_rejection_code`, `is_provider_content_refusal_code` |
| `session.py` | Instant-rejection resend with backoff, then same-agent continue after empty-detail run errors (`start_implementation`, `run_update`, `run_verify_fix`) |
| `loop.py` | `_run_cycle_with_retry` wraps single-cycle execution; `_should_degrade_update_breach` finishes update bookkeeping after a failed update run; `_run_orchestrator_verification` absorbs a failed verify-fix run |
| `config.py` | `retry_on`, `retry_max_attempts`, `retry_backoff_seconds` on `CyclopsctlConfig` |
| `cli.py` | `--retry-on`, `--retry-max-attempts`, `--retry-backoff-seconds` |

## Tests

- `tests/test_runner.py` — classification and backoff unit tests (including productive-drop skip, instant-failure rules, bridge error surfacing)
- `tests/test_bridge_store.py` — store lookup (configured root, home fallback, broken store, read-only), rejection-code matching
- `tests/test_session.py` — instant-rejection resends and same-agent continue after empty-detail run errors
- `tests/test_queue_recovery.py` — update-phase run error degrades to cyclopsctl bookkeeping
- `tests/test_verification.py` — verify-fix agent drop: same-agent continue, suite re-run, cycle continues (or `VerificationFailedError` with `on_failure = "stop"`), never exit code 2
- `tests/test_retry.py` — loop integration (retry success, same-agent continue, mid-work drop does not fresh-retry, non-retryable paths, budget exhaustion)
- `tests/test_retry_guard.py` — worktree fingerprint, `work_in_progress` override, empty-detail retry cap
- `tests/test_config.py` — config defaults and validation
