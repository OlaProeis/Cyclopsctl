# Audit quote matching (`find_quote`)

`cyclopsctl.audit.find_quote` validates worker-reported code quotes against file text before findings are accepted. It performs no file I/O; callers read UTF-8 source and pass strings.

## API

```python
from cyclopsctl.audit import find_quote

start = find_quote(
    file_text,
    quote_text,
    max_lines=4,
    reported_line=42,  # optional, 1-based hint from the worker
)
# start is 1-based first line of the match, or None
```

| Parameter | Role |
|-----------|------|
| `text` | Full file contents |
| `quote` | Multi-line snippet the worker claimed exists |
| `max_lines` | Reject quotes longer than this line count (see `[audit] quote_max_lines` in config) |
| `reported_line` | Optional 1-based line hint; picks the nearest matching run |

## Matching rules

1. **Newlines:** `\r\n` and lone `\r` become `\n` in both `text` and `quote`.
2. **Trailing whitespace:** Each line is compared after `rstrip()` on both sides.
3. **Full lines only:** A quote line must equal the entire text line after strip; a quote that is only a substring of a longer line does not match.
4. **Consecutive lines:** The quote must match `len(quote_lines)` adjacent lines in order.
5. **Empty quote:** An empty `quote` string always returns `None`.
6. **No match / over cap:** Returns `None` when there is no run, or when `len(quote_lines) > max_lines`.
7. **Multiple matches:** Without `reported_line`, the earliest match wins. With `reported_line`, minimize `abs(match_start - reported_line)`; ties favor the earlier start line.

## Related docs

- Worker validation: `docs/tasks/audit-worker-findings.md` (`validate_worker_findings`).
- Quote line cap default: `docs/setup/audit-config.md` (`quote_max_lines`).
- Inventory and planning: `docs/tasks/audit-walk-source-files.md`, `docs/tasks/audit-plan.md`.

## Tests

`tests/test_audit.py -k find_quote` — two-line match, CRLF text, trailing spaces on text lines, substring rejection, missing quote, `max_lines` cap, nearest-match selection, and empty quote.