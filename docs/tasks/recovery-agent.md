# Run recovery agent

One bounded diagnostic/repair agent for a single incident (`docs/archive/prd-run-recovery.md`). Loop hooks live in `docs/tasks/recovery-loop-wiring.md`; mechanical exit 4 pre-brake hook in `docs/tasks/phase-gate-recovery.md`.

## Module

`src/cyclopsctl/recovery.py` — `run_recovery`

Prompt template: `src/cyclopsctl/templates/recovery-prompt.md` (`{{ diagnostic_json }}`).

## Caps

`run_recovery` returns `RecoveryResult(action="capped")` with no agent call when `config.recovery.enabled` is false, `incident_attempts[incident_key] >= max_attempts_per_incident`, or `run_attempts >= max_attempts_per_run`. A capped result is still appended to `.cyclopsctl/logs/recovery.jsonl`.

A `stop_requested` callback that is already true raises `RunInterruptedError` before the agent starts. A stop during `send`/`wait` is the same error.

## Agent

One fresh local agent via `create_local_agent` (`setting_sources=[]`). A blank `config.recovery.model` uses the Grok standard preset (`detect_grok_standard`); an explicit id is `ModelSelection(id=...)`. The wait budget is `config.recovery.timeout_seconds`. Tests inject `agent_factory`.

The prompt is the rendered template plus `build_diagnostic_packet`. Optional `failed_model_id` and `bridge_error_code` on `run_recovery` are forwarded into that packet when non-empty (see `docs/tasks/recovery-diagnostic-packet.md`). Loop call sites may supply them in a later task.

The agent must reply with only:

```json
{"action": "resolved"|"widen_paths"|"halt"|"retry_with_fallback_model", "diagnosis": "...", "add_paths": [], "target_task_id": null}
```

`extract_json_text` parses the reply. A malformed object gets one repair turn on the same agent (the repair hint lists all four actions). `action` must be one of those four strings. `diagnosis` is 1–500 characters after stripping. `add_paths` is a list of strings. `target_task_id` is an int or null.

### `retry_with_fallback_model`

Use when the incident is provider refusal, provider outage, or another model-specific failure with **no** repository defect worth fixing. The prompt tells the agent to preserve working-tree edits. `run_recovery` logs the action like other outcomes; **loop resume** retries on `ModelRouter.next_fallback_model` with per-task model exclusion — see `docs/tasks/recovery-loop-fallback-model.md` and `docs/runtime/cross-provider-fallback.md`.

For this action, `target_task_id` must identify the task to retry. If the reply omits it and `affected_task_ids` has exactly one id, `run_recovery` defaults to that id. With zero or multiple affected tasks and `target_task_id` null, `run_recovery` raises `RecoveryReplyError`.

Optional `add_paths` are validated and appended through `widen_task_paths` the same way as for `resolved`.

## Guards

Before the agent runs, `run_recovery` snapshots `.cyclopsctl/tasks/tasks.json` bytes and calls `capture_phase_files_snapshot`. After the agent closes, mutated `tasks.json` bytes are restored and `guard_phase_files_after_agent_activity` restores `.cyclopsctl/phases/` files (`phases.json` and `phase-state.json`). Path widening then runs on the restored store.

For `widen_paths`, `resolved`, or `retry_with_fallback_model` with a non-empty `add_paths`, `target_task_id` is required and `widen_task_paths` validates and appends the paths. On `halt`, stderr prints `cyclopsctl recovery halted: <diagnosis>` only when `print_on_halt=True` (default); `_invoke_run_recovery` passes `print_on_halt=False` during Live runs (`docs/tasks/recovery-lifecycle-logging.md`). Every finished outcome, including `capped`, is logged with `append_recovery_log` (runtime fact tag `recovery`).
