# Audit worker agent prompt (`audit-worker-prompt.md`)

Bundled template at `src/cyclopsctl/templates/audit-worker-prompt.md` is the system prompt for each read-only audit worker agent (one slice per run, sequential). Python renders the slice file list into the template before `create_local_agent`; validation and merge use separate code paths.

## Placeholder

Rendering follows the same `{{KEY}}` string-replace convention as `parse-prd-prompt.md` and `analyze-complexity-prompt.md` (see `tasks/parse_prd.py` / `tasks/analyze.py`).

| Placeholder | Replaced with |
|-------------|---------------|
| `{{ files }}` | Bulleted list of project-relative paths for the slice (one path per line, leading `- `) |

`run_workers` in `cyclopsctl.audit` builds that list and substitutes into the template (see `docs/tasks/audit-run-workers.md`). The template intentionally omits `ai-context.md`, pasted file bodies, and scanner output.

## Prompt contents

1. **Files to review** — injected list; agents are told to open only those paths (`read`, `grep`, `glob`, `ls`).
2. **Checklist** — PRD security items: injection (SQL/shell/path/HTML/template), missing auth on private data, unsafe deserialization/`eval`, user-controlled path joins, user-controlled command execution, credential literals in source.
3. **Skip** — dependency versions, style, performance, missing tests, unquotable issues; no patch suggestions.
4. **Output** — JSON only (no fences or prose). Top-level object with a `findings` array.

### Worker finding shape

Each finding object fields: `title`, `severity`, `category`, `file`, `line`, `quote`, `confidence`, `why`, `verify`.

| Field | Allowed values |
|-------|----------------|
| `severity` | `high`, `medium`, `low` |
| `confidence` | `high`, `medium`, `low` |
| `category` | `injection`, `auth`, `deserialization`, `path-traversal`, `command-execution`, `hardcoded-secret`, `xss` |

Python drops low-confidence/low-severity rows, validates `file` against the slice and `quote` via `find_quote()` before merge. JSON is extracted from the reply with the same helper parse-prd uses.

## Agent creation (product)

Workers use `tools=["read", "grep", "glob", "ls"]`, `setting_sources=[]`, `cwd` at project root, and `worker_timeout_seconds` from `[audit]`. See `docs/archive/prd-audit.md` (Workers).

## Related docs

- Quote validation: `docs/tasks/audit-find-quote.md`.
- Slice planning: `docs/tasks/audit-plan.md`.
- Config timeouts and model: `docs/setup/audit-config.md`.
- Merge prompt: `docs/tasks/audit-merge-prompt.md`.

## Tests

`tests/test_audit.py -k worker_prompt` — template exists, checklist keywords (`injection`, `subprocess`), `"confidence"` in the schema example, and `{{ files }}` placeholder.