# Doctor context check

`cyclopsctl doctor` always runs an informational **context** check (`check_context` in `doctor.py`). It reads topic files, `ai-context.md`, and `.cyclopsctl/memory/facts.jsonl` only — no agents, no file writes, exit code unchanged when findings are NOTE-only.

## When it appears

| Outcome | Doctor table |
|---------|----------------|
| No findings | **context** row omitted (`check_context` returns `None`) |
| Any finding | `[NOTE] context: …` (`passed=True`, `informational=True`) |

The existing **ai-context size** brownfield NOTE for the 100,000-character injection cut is separate; this check uses `[memory]` limits (`policy_max_chars`, `topic_max_chars`) from `MemoryConfig` defaults when `DoctorConfig` has no `memory` field.

## Findings

| Condition | Message (representative) |
|-----------|---------------------------|
| Old-form `ai-context.md` (no `## Start here`) | Run `cyclopsctl memory migrate` to send the short policy instead of the whole file. |
| Allowlisted policy length over `policy_max_chars` | `allowlisted policy is N chars (limit M)` — policy-form files only |
| Topic file over `topic_max_chars` | `ai-context/topics/<file>.md is N characters (limit M)` |
| Invalid topic parse | `<path>: <error>` |
| Two valid topics share the same id | `topics share id '…': path1, path2` |
| Topic index missing or stale | `topic index block is missing` / `does not match topic files` |
| Non-allowlisted `##` heading in policy form | `<heading>: move to a topic or delete` (not evaluated for old-form files) |
| More than four facts tagged `always` | `more than 4 facts are tagged always: <extra ids>` |

Multiple findings join with `; ` in one detail string.

## Related

| Symbol | Module |
|--------|--------|
| `check_context` | `doctor.py` |
| `extract_policy` / `is_policy_form` / `_POLICY_ALLOWED_HEADINGS` | `prompt.py` |
| `load_all_topics`, `read_topic_index`, `generate_topic_index_block` | `topics.py` |
| `MAX_ALWAYS_FACTS`, `load_facts` | `memory.py` |

End-of-run mechanical review (`context_review.run_mechanical_check`) is similar but runs after cycles and can start a review agent; doctor only reports.

See also: `docs/cli/doctor-cli.md`, `docs/workflow/context-review.md`, `docs/workflow/memory-migrate.md`, `docs/archive/prd-context.md` (Doctor section).

Tests: `tests/test_doctor.py` (`test_check_context_*`).