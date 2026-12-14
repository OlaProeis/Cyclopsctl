# PRD: Cross-provider model fallback and recovery hardening

Launch this tag after `docs/archive/prd-run-recovery.md` and before `docs/prd-factory-02-floor.md`. It depends only on `src/cyclopsctl/recovery.py`, `src/cyclopsctl/bridge_store.py`, `src/cyclopsctl/routing.py`, and `src/cyclopsctl/loop.py` from `docs/archive/prd-run-recovery.md`.

## Overview

Harden implementation error recovery so a model-provider refusal or mid-work agent error does not halt an unattended run when another provider can finish the task:

1. **Cross-provider model fallback on provider refusal.** Detect upstream provider content-policy / unauthorized-content refusals (for example Gemini refusing cryptographic hashing code) and automatically switch that task to the next provider in a deterministic fallback chain while keeping any partial edits already in the working tree.
2. **Task-scoped recovery packets.** Pass the active task ID, failed model ID, and `bridge_error_code` into exception recovery so `affected_tasks` is never empty on an `AgentRunError` and `incident_key` is scoped to the failing task.
3. **`retry_with_fallback_model` recovery action.** Extend `src/cyclopsctl/recovery.py` and `src/cyclopsctl/templates/recovery-prompt.md` with a fourth action (`retry_with_fallback_model`) so the recovery agent can route a provider-blocked or model-stuck task onto a different provider instead of halting when there is no repository defect.
4. **Visible recovery reporting.** Emit recovery start/outcome events through `CycleLogger` and print the final recovery diagnosis after Rich Live teardown when a run stops.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-recovery-hardening.md` on a new tag.

## Problem

Observed in a live run right after `docs/archive/prd-run-recovery.md` shipped:

- Task 24 (`Create rpwsh-codec crate for hashes, Base64, CRC, deflate, gzip, and zip`) routed to `gemini-4-neon`. While writing `crates/codec/src/hash.rs`, Gemini returned `bridge_error_code = "Unauthorized request. The provider refused to serve this request based on the content"`.
- Same-agent continue sent a follow-up to the same `gemini-4-neon` agent and hit the same refusal. Fresh-agent retry was suppressed because the agent had already edited `Cargo.toml` and `crates/codec/src/lib.rs` (`work_in_progress = True`).
- `_run_implementation_phase` in `src/cyclopsctl/loop.py` only falls back to Composer when Opus or Fable hits a billing/credits error (`should_retry_with_composer_after_opus_failure`). It has no cross-provider fallback for content refusals or other non-billing model errors.
- `_offer_exception_recovery(exc)` in `src/cyclopsctl/loop.py` only reads `getattr(exc, "task_id", None)`. Because `AgentRunError` has no `task_id` attribute, the recovery agent received `"affected_tasks": []` and `"incident_key": "agent_run"`, with no failed model ID and no `bridge_error_code`.
- `src/cyclopsctl/recovery.py` only permits `resolved`, `widen_paths`, or `halt`. Seeing no broken code or tests, the recovery agent returned `halt`, and `print("cyclopsctl recovery halted: ...", file=sys.stderr)` ran before Rich Live teardown so the operator barely saw that recovery had run.

## Goals

- A provider content-policy refusal during implementation switches that task to the next cross-provider fallback model without disabling the primary provider for later tasks.
- Partial working-tree edits from the refused agent are preserved, and the fallback agent receives a short resume note telling it to continue from the existing edits rather than redoing completed work.
- Exception recovery always receives the active task ID (when a task is selected), failed model ID, and `bridge_error_code` (when present), scoping `incident_key` as `f"{kind}:{task_id}"`.
- The recovery agent can return `"action": "retry_with_fallback_model"` to retry the failing task on the next cross-provider model when the issue is model- or provider-specific rather than a repository bug.
- Recovery start, action, and diagnosis are logged through `CycleLogger`, and any `halt` or `capped` diagnosis is printed cleanly after Rich Live teardown.
- All behaviors are covered by pytest with fake agents and no live SDK calls.

## Non-goals

- Permanently disabling a provider for the entire run after a one-off content refusal (unlike billing/credits exhaustion, a content refusal is task-specific).
- Retrying human gates (exit 3), cloud holds (exit 6), operator interrupts (exit 130), or startup/config/API-key errors.
- Changing model complexity bands, TOML `[routing]` syntax, or default primary model selection.
- Allowing unbounded model switching; fallback per task is capped at 2 fallback models (3 models total: primary, fallback 1, fallback 2).
- Editing `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/` in implementation tasks.

## Rollout safety

This phase edits `bridge_store.py`, `runner.py`, `routing.py`, `recovery.py`, `loop.py`, `cli.py`, and `templates/recovery-prompt.md` on an editable checkout.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being live in the running orchestrator.
- **No config schema break.** Existing `cyclopsctl.toml` files and `[recovery]` tables remain valid with no required new keys.
- **Existing recovery actions unchanged.** `resolved`, `widen_paths`, and `halt` keep their exact behavior; `retry_with_fallback_model` is additive.

## Part 1: Provider refusal detection and cross-provider fallback

### Detection (`src/cyclopsctl/bridge_store.py` and `src/cyclopsctl/runner.py`)

Add `is_provider_content_refusal_code(code: str | None) -> bool` in `src/cyclopsctl/bridge_store.py` matching case-insensitive substrings:

- `"refused to serve this request"`
- `"based on the content"`
- `"content policy"`
- `"content filter"`
- `"safety policy"`
- `"safety filter"`
- `"blocked by safety"`

Add `should_retry_with_fallback_model(exc: AgentRunError) -> bool` in `src/cyclopsctl/runner.py`:

- Returns `False` when `exc.kind != RunFailureKind.RUN`, `exc.budget_exceeded` is true, or `exc.interrupted` is true.
- Returns `True` when `is_provider_content_refusal_code(exc.bridge_error_code)` is true, or when `is_provider_content_refusal_code(exc.result_detail)` is true, or when `is_provider_content_refusal_code(str(exc))` is true.
- Also update `should_continue_same_agent(exc)` in `src/cyclopsctl/runner.py` to return `False` when `should_retry_with_fallback_model(exc)` is true, so cyclopsctl does not waste a second identical call on a provider that just refused the content.

### Cross-provider fallback chain (`src/cyclopsctl/routing.py`)

Add `resolve_fallback_model(failed_model_id: str, *, excluded_model_ids: Collection[str] = (), capabilities: ModelCapabilities | None = None) -> ModelSelection | None`:

Determine provider family from `failed_model_id.lower()`:
- `gemini` or `neon` → candidates `[grok_standard, composer_standard]`
- `claude`, `fable`, `opus`, or `sonnet` → candidates `[grok_standard, composer_standard]`
- `grok` → candidates `[composer_standard]`
- `composer` → candidates `[grok_standard]`
- Any other model ID → candidates `[grok_standard, composer_standard]`

`grok_standard` uses `capabilities.grok_standard` when available else `ModelSelection(id=GROK_MODEL_ID)`. `composer_standard` uses `capabilities.composer_standard` when available else `ModelSelection(id=COMPOSER_MODEL_ID)`. Return the first candidate whose `.id.lower()` is not `failed_model_id.lower()` and not in `{m.lower() for m in excluded_model_ids}`, or `None` when none remain.

Expose `ModelRouter.next_fallback_model(self, failed_model_id: str, *, excluded_model_ids: Collection[str] = ()) -> ModelSelection | None` delegating to `resolve_fallback_model` with `self._capabilities`.

### Implementation fallback loop (`src/cyclopsctl/loop.py`)

Extend `_run_implementation_phase` in `src/cyclopsctl/loop.py`:

- Accept optional `excluded_models: set[str] | None = None` and `fallback_resume_note: str | None = None`.
- If `excluded_models` already contains the primary routed model ID (for example after a `retry_with_fallback_model` recovery decision), resolve the first non-excluded fallback via `model_router.next_fallback_model(...)` before starting the session.
- Keep the existing Opus/Fable billing fallback (`should_retry_with_composer_after_opus_failure` + `disable_premium_runtime()`) intact.
- Add a cross-provider fallback branch (up to 2 fallback switches per task turn, 3 total model attempts) when `should_retry_with_fallback_model(impl_exc)` is true:
  1. Add `current_routing.model.id` to `tried_models`.
  2. Call `next_model = model_router.next_fallback_model(current_routing.model.id, excluded_model_ids=tried_models)`. If `None`, re-raise `impl_exc`.
  3. Log a warning through `log.log_warning(...)` naming the task ID, refused model ID, fallback model ID, and `bridge_error_code`.
  4. Record a runtime fact (`extra_tags=("routing",)`).
  5. If the working tree changed since implementation started (`worktree_changed_since`), prepend a resume note: `"Previous model (<failed_id>) was refused by its provider mid-task. Inspect the partial edits already in the working tree and finish the remaining work for this task without redoing completed parts."`
  6. Update `current_routing` with `model=next_model` and continue the loop without disabling the primary provider for later tasks.

## Part 2: Task-scoped recovery context

Changes in `src/cyclopsctl/loop.py` and `src/cyclopsctl/recovery.py`:

1. Update `_offer_exception_recovery` in `src/cyclopsctl/loop.py` to accept optional `fallback_task_id: int | None = None` and `failed_model_id: str | None = None`:
   - When `_affected_task_ids(exc)` is empty and `fallback_task_id is not None`, use `(fallback_task_id,)` as `affected_task_ids`.
   - When `incident_key` has no task suffix (e.g. `"agent_run"`, `"verification_failed"`, `"task_commit"`) and `affected_task_ids` is non-empty, scope `incident_key` to `f"{incident_key}:{affected_task_ids[0]}"`.
   - Pass `fallback_task_id=lookup.task.numeric_id` (and the routed `model_id` for that turn) at every task-scoped `_offer_exception_recovery` call site in `_run_cycle_loop`.
2. Extend `build_diagnostic_packet` and `run_recovery` in `src/cyclopsctl/recovery.py` with optional `failed_model_id: str | None = None` and `bridge_error_code: str | None = None`, included as top-level keys in the diagnostic packet JSON when present.

## Part 3: `retry_with_fallback_model` recovery action

Changes in `src/cyclopsctl/recovery.py`, `src/cyclopsctl/templates/recovery-prompt.md`, and `src/cyclopsctl/loop.py`:

1. Add `"retry_with_fallback_model"` to `_RECOVERY_ACTIONS` in `src/cyclopsctl/recovery.py` and update `_recovery_exchange`'s repair hint and `src/cyclopsctl/templates/recovery-prompt.md`:
   - Explain that `"retry_with_fallback_model"` tells cyclopsctl to retry `target_task_id` on the next cross-provider fallback model (preserving working-tree edits) when the failure was a model/provider refusal, provider outage, or model-specific failure with no repository defect.
   - Require `target_task_id` to be an integer when `action == "retry_with_fallback_model"` (if `None` and `affected_task_ids` has exactly one task, cyclopsctl may default it to `affected_task_ids[0]`).
   - Allow optional `add_paths` with `"retry_with_fallback_model"` (validated and applied via `widen_task_paths`, identical to `"resolved"`).
2. In `src/cyclopsctl/loop.py`:
   - Add `"retry_with_fallback_model"` to `_RECOVERY_RESUME_ACTIONS`.
   - Track `excluded_models_by_task: dict[int, set[str]]` and `fallback_notes_by_task: dict[int, str]` across `_run_cycle_loop`.
   - When recovery returns `"retry_with_fallback_model"` for `task_id`:
     - Add the failed `model_id` to `excluded_models_by_task[task_id]`.
     - Verify `model_router.next_fallback_model(failed_model_id, excluded_model_ids=excluded_models_by_task[task_id])` is not `None`. If no fallback model remains, treat recovery as not resumable (log warning and let the original error exit).
     - Store a resume note for `task_id` summarizing the recovery diagnosis and telling the fallback agent to inspect existing working-tree edits and finish the task.
     - Pass `excluded_models_by_task.get(task_id)` and `fallback_notes_by_task.pop(task_id, None)` into `_run_cycle_with_retry` → `_run_single_cycle` → `_run_implementation_phase`.
     - Clear `excluded_models_by_task.pop(task_id, None)` once `task_id` completes `done`.

## Part 4: Visible recovery reporting

Changes in `src/cyclopsctl/loop.py`, `src/cyclopsctl/recovery.py`, and `src/cyclopsctl/cli.py`:

1. In `_invoke_run_recovery` (`src/cyclopsctl/loop.py`):
   - Before calling `run_recovery`, emit `log.log_warning(f"Starting recovery agent ({kind}, exit {exit_code}, incident={incident_key})", ...)` so both plain logs and the TUI activity stream show recovery is running.
   - After `run_recovery` returns, emit `log.log_warning(f"Recovery finished ({kind}): action={action} — {diagnosis}", ...)`.
   - When `action in {"halt", "capped"}` and the loop is about to re-raise the original exception, attach `exc.recovery_diagnosis = diagnosis` and `exc.recovery_action = action` on the exception (using `setattr` safely).
2. In `src/cyclopsctl/recovery.py`:
   - Remove the direct `print("cyclopsctl recovery halted: ...", file=sys.stderr)` from inside `run_recovery` (or keep it only when called standalone outside `loop.py`, controlled by `print_on_halt: bool = True` with `loop.py` passing `print_on_halt=False`) so Rich Live output is not corrupted mid-teardown.
3. In `src/cyclopsctl/cli.py`:
   - After Rich Live teardown, in `_log_and_exit_agent_run` and `_log_and_exit`, if `getattr(exc, "recovery_diagnosis", None)` is set, print `  recovery diagnosis (<action>): <diagnosis>` to stderr right alongside the error summary.

## Files

| File | Role |
|---|---|
| `src/cyclopsctl/bridge_store.py` | `is_provider_content_refusal_code` |
| `src/cyclopsctl/runner.py` | `should_retry_with_fallback_model`, skip same-agent continue on content refusal |
| `src/cyclopsctl/routing.py` | `resolve_fallback_model`, `ModelRouter.next_fallback_model` |
| `src/cyclopsctl/recovery.py` | `failed_model_id` / `bridge_error_code` packet fields, `retry_with_fallback_model` action, `print_on_halt` flag |
| `src/cyclopsctl/templates/recovery-prompt.md` | Document `retry_with_fallback_model` action and rules |
| `src/cyclopsctl/loop.py` | Implementation content-refusal fallback loop, task-scoped `_offer_exception_recovery`, per-task `excluded_models_by_task`, `CycleLogger` recovery logs, attach `recovery_diagnosis` |
| `src/cyclopsctl/cli.py` | Print `recovery_diagnosis` cleanly after Live teardown |

## Tests

Pytest only, with fake agents and no live SDK calls:

- **Content refusal detection:** `is_provider_content_refusal_code` matches `"Unauthorized request. The provider refused to serve this request based on the content"`, `"content policy"`, and `"blocked by safety"`, and returns `False` for transport drops and auth errors. `should_continue_same_agent` returns `False` when `should_retry_with_fallback_model` is true.
- **Cross-provider fallback chain:** `resolve_fallback_model` maps `gemini-4-neon` → `grok-4.7` → `composer-2.5` → `None`, `claude-fable-*` → `grok-4.7` → `composer-2.5`, `grok-4.7` → `composer-2.5`, and `composer-2.5` → `grok-4.7`, respecting `excluded_model_ids`.
- **Automatic implementation fallback:** When `gemini-4-neon` fails mid-work with a provider content refusal after modifying a file in a temp git repo, `_run_implementation_phase` automatically retries on `grok-4.7` with the partial-work resume note, leaves `gemini-4-neon` enabled for the next task, and succeeds without halting.
- **Task-scoped recovery packet:** When `AgentRunError` (no `.task_id` attribute) escapes `_run_cycle_with_retry` for task 24 routed to `gemini-4-neon`, `_offer_exception_recovery` passes `affected_task_ids=(24,)`, `incident_key="agent_run:24"`, `failed_model_id="gemini-4-neon"`, and `bridge_error_code`.
- **`retry_with_fallback_model` action:** When recovery returns `{"action": "retry_with_fallback_model", "diagnosis": "...", "add_paths": [], "target_task_id": 24}`, the loop retries task 24 excluding `gemini-4-neon` (routing to `grok-4.7`) and completes the task. When no fallback model remains, the loop stops with the original error.
- **Post-Live diagnosis visibility:** `_invoke_run_recovery` logs start/finish warnings through `CycleLogger`, attaches `recovery_diagnosis` on `halt`/`capped`, and `cli.py` prints the diagnosis to stderr after Live teardown.

## Acceptance

- `python -m pytest` passes with zero regressions across `test_runner.py`, `test_routing.py`, `test_recovery.py`, `test_loop.py`, `test_cli.py`, and `test_bridge_store.py` (or equivalent test modules).
- Replaying a simulated `gemini-4-neon` content-policy refusal mid-task on a cryptographic hashing module automatically switches that task to `grok-4.7`, preserves the partial files on disk, finishes the task, and continues the run without operator intervention.
- When recovery halts or hits its cap, the operator sees the recovery diagnosis clearly printed below the error summary after the TUI closes.
