# Audit merge agent (`run_merge`)

`cyclopsctl.audit.run_merge` sends validated worker findings to one local Cursor agent with no tools and no project rules, then applies the JSON `keep` list. Prompt text is `templates/audit-merge-prompt.md` (`docs/tasks/audit-merge-prompt.md`). An empty input list does not create an agent.

## API

```python
from pathlib import Path

from cyclopsctl.audit import AgentFinding, run_merge
from cyclopsctl.config import AuditConfig

result = run_merge(
    findings,  # list[AgentFinding]; [] -> status "skipped"
    Path("."),
    AuditConfig(),
    models_list=["grok-4.7"],  # optional; omit to call Cursor.models.list()
)
```

`MergeResult` fields: `status` (`ok`, `skipped`, or `failed`), `final_findings`, `discarded_ids`.

## Model and agent

| `merge_model` in `[audit]` | Behavior |
|-----------------------------|----------|
| Blank | `grok-4.7` (Grok 4.7 standard id). If that id is absent from `models_list` or `Cursor.models.list()`, log the Grok-unavailable warning and raise `ConfigError` |
| Non-empty | Must appear in that same list; otherwise `ConfigError` |

`cursor_sdk` is imported only when `models_list` is omitted. The factory call is `agent_factory(model=..., cwd=str(root), tools=[], setting_sources=[])`. The wait uses `RunBudget` phase `audit-merge` and `merge_timeout_seconds`.

## Keep list

The rendered prompt is a JSON array of `id`, `file`, `line`, `quote`, `severity`, `category`, `why`, and `verify` only (no scanner advisory ids, no `title`).

On timeout, agent error, or a reply with no JSON `keep` array, status is `failed`, `final_findings` is the input list, and `discarded_ids` is empty.

When parsing succeeds:

- Unknown `keep` ids are ignored.
- Severity cannot rise above the worker finding; a lower value is kept.
- `file`, `line`, `quote`, and `category` are copied from the original. `hardcoded-secret` quotes stay `[redacted]`. `why` and `verify` come from the merge entry when they are strings.
- Input ids absent from `keep` are listed in `discarded_ids`.

Writing `findings.json` is `write_findings()` (`docs/tasks/audit-write-findings.md`). CLI exit codes are out of scope. Tests: `python -m pytest tests/test_audit.py -k run_merge`.
