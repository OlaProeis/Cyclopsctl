# Audit worker agent loop (`run_workers`)

`cyclopsctl.audit.run_workers` runs one local Cursor agent per plan slice, sequentially (`max_parallel` stays 1 in config). Each worker gets a rendered `audit-worker-prompt.md`, read-only tools, and no project rules. Reply text is collected raw. JSON validation is `validate_worker_findings` (`docs/tasks/audit-worker-findings.md`).

## API

```python
from pathlib import Path

from cyclopsctl.audit import run_workers, WorkerResult
from cyclopsctl.config import AuditConfig, parse_audit_config

config = AuditConfig()  # or parse_audit_config(...)
results: list[WorkerResult] = run_workers(
    [["src/auth.py", "src/app.py"]],
    Path("."),
    config,
    models_list=["composer-2.5"],  # optional; omit to call Cursor.models.list()
)
```

`WorkerResult` fields: `slice_index`, `reply` (`str | None`), `failed`, `model` (resolved worker id string).

## Model resolution

| `worker_model` in `[audit]` | Behavior |
|-----------------------------|----------|
| Blank | `config.DEFAULT_MODEL` (`composer-2.5`); target `[routing]` is not consulted |
| Non-empty | Must appear in `models_list` when passed, or in `Cursor.models.list()` when `models_list` is `None`; otherwise `ConfigError` |

`cursor_sdk` is imported inside helpers (`ModelSelection`, `Cursor.models.list()`), not at `audit.py` import time.

## Per-slice flow

1. `_render_audit_worker_prompt` reads `templates/audit-worker-prompt.md` and replaces `{{ files }}` with a bulleted list of slice paths.
2. `agent_factory(model=..., cwd=str(root), tools=["read","grep","glob","ls"], setting_sources=[])` creates the agent. Default factory lazy-imports `runner.create_local_agent` and uses `sdk_bridge.create_local_agent` when `setting_sources` is set (always `[]` for workers).
3. `_run_audit_worker_agent` calls `send_and_wait` with `RunBudget` phase `audit-worker` and `worker_timeout_seconds`. Reply text uses `joined_assistant_text` with fallback to `SendRunResult.result`.
4. Any exception or budget timeout yields `failed=True`, `reply=None`. The agent’s `close()` runs in a `finally` block when creation succeeded.

Injectable `agent_factory` supports tests without a live SDK.

## Out of scope here

- Parsing or validating worker JSON (`validate_worker_findings`, later task).
- Merge agent, `findings.json`, or CLI orchestration.

## Related docs

- Worker prompt template: `docs/tasks/audit-worker-prompt.md`.
- Slice input: `docs/tasks/audit-plan.md`.
- Config: `docs/setup/audit-config.md` (`worker_timeout_seconds`, `worker_model`).
- Agent tools and `setting_sources`: `docs/runtime/local-agent-tools.md`, `docs/runtime/local-agent-setting-sources.md`.

## Tests

`tests/test_audit.py -k run_workers` — success reply, timeout failure, factory kwargs, unknown model `ConfigError`, routing TOML ignored when `worker_model` is blank.