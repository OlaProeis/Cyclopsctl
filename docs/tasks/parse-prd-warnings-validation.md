# Parse-PRD: warnings and task path validation

Runtime validation in `parse_prd.py` and shared path helpers in `tasks/paths.py` for the parallel-PRD track. Prompt rules live in `docs/tasks/parse-prd-warnings-paths.md`.

## Warnings

`interpret_parse_response` reads a top-level `warnings` array from decode JSON:

| Input | Behavior |
|-------|----------|
| Missing `warnings` key | Treated as `[]` |
| Each item | Must be an object with non-empty string `prdExcerpt` and `reason`. Optional `choices` is an array of 1 to 4 non-empty sentences, none of them a copy of the excerpt. Optional `taskIds` is an array of positive task ids. An empty `choices` array is treated as omitted |
| Malformed shape | `TaskStoreValidationError` → `ParsePrdError`; existing **one-shot repair** retry |
| Second invalid reply | `ParsePrdError`; nothing written |

After schema validation, excerpts and the PRD are normalized (`CR`/`CRLF` → `LF`, trailing whitespace stripped per line via `normalize_prd_text`). A warning is **kept** only when the normalized excerpt is a **substring** of the normalized PRD text. Dropped warnings do **not** fail the parse and do **not** consume the repair retry. `parse_prd_with_cursor` passes PRD file content into `interpret_parse_response` for this filter.

Warnings are validated and filtered only. They are not stored in `tasks.json`. The operator confirm and the accepted-warning file are in `docs/tasks/parse-prd-accepted-warnings.md`.

## Task `paths`

`paths` is in `KNOWN_OPTIONAL_FIELDS` so older task records without the field still load. **New parses** require `paths` on every task (`parse_tasks_payload` uses `require_paths=True`).

Each entry must be a non-empty string. Rejected when any of the following apply:

- Absolute path, drive letter, or leading `/`
- `..` segment, backslashes
- `.env`, `.cyclopsctl`, or anything under those roots

Stored form: forward slashes, no trailing slash, duplicates removed, order preserved. An empty `paths` array is valid (task is **exclusive** in the parallel spec).

Normalization and validation live in `tasks/paths.py` (`validate_normalize_path_entry`, `normalize_task_paths`, `normalize_prd_text` for warnings).

## Repair retry interaction

Schema failures for warnings or paths use the same path as cloud/phase validation: first `ParsePrdError` → `render_repair_prompt` → one agent call → hard fail if still invalid.

PRD excerpt mismatches are **not** schema failures; they are silently dropped.

## Tests

`tests/test_parse_warnings.py` covers valid payloads, bad warning repair then hard fail without persistence, excerpt drops, path rejection rules, and deduped forward-slash storage. `tests/test_parse_prd.py` and helpers include `paths` on sample tasks for parse-time validation.

## See also

- `docs/tasks/parse-prd.md` — full parse pipeline
- `docs/tasks/parse-prd-warnings-paths.md` — prompt-only rules
- `docs/prd-parallel.md` — operator UI and overlap (later tasks)