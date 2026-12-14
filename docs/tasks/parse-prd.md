# Native PRD parsing via Cursor SDK

Turn a `prd.md` into native task JSON using only `CURSOR_API_KEY`.

## Entry points

| Surface | Location |
|---------|----------|
| Backend API | `NativeTaskBackend.parse_prd()` → `parse_prd_with_cursor()` → `ParsePrdResult` (optional `cloud_assessment`) |
| Core module | `src/cyclopsctl/tasks/parse_prd.py` |
| Prompt template | `src/cyclopsctl/templates/parse-prd-prompt.md` |
| Tests | `tests/test_parse_prd.py`, `tests/test_parse_prd_prompt.py`, `tests/test_parse_warnings.py` |

## Decomposition prompt

`parse-prd-prompt.md` instructs the model to split the PRD into many small, flat,
self-contained tasks rather than hitting a target count. Every task emits a required
3-tier capability classification (`modelTier`: `"low"` / `"medium"` / `"high"` and
`tierReason`; see `docs/tasks/parse-prd-model-tier-prompt.md` and
`docs/tasks/parse-prd-model-tier-validation.md`) plus explicit split heuristics and a
worked example. There is **no subtask concept** — every task is a flat unit
implemented in one cycle. The prompt also forbids the agent from writing or editing
any files (it must return JSON only) and reminds the model that `prdExcerpt` and
`details` are JSON strings (keep literal backticks unescaped, escape backslashes,
never emit illegal markdown `` \` `` escapes); the cyclopsctl owns persistence.

The prompt also asks the model for a top-level `warnings` array (`prdExcerpt`, `reason`, `choices`, `taskIds`) and a `paths` list on every task. Prompt rules: `docs/tasks/parse-prd-warnings-paths.md`. Runtime validation (repair on bad schema, PRD substring filter, path normalizer): `docs/tasks/parse-prd-warnings-validation.md`. The operator question and the sentence rewrite are in `docs/tasks/parse-prd-accepted-warnings.md`.

## Flow

1. Read PRD from disk; render template with `{{PRD_CONTENT}}`, optional `{{MAX_TASKS_SUFFIX}}` when `max_tasks` is set, and optional `{{cloud_task_rules}}` when `mark_tasks` is set (see `docs/tasks/cloud-task-rules.md`).
2. Resolve model via `tasks/models.resolve_parse_model`: `parse_model` or `auto` → Sonnet-class from listings; warns and uses Composer when only Composer-tier models exist; fallback `claude-sonnet-4`.
3. Create local Cursor agent (`cwd` = project root) and `send_and_wait` with stderr progress via `on_activity`. The reply text is `joined_assistant_text` on the live run (see `docs/tasks/agent-reply.md`), so a split answer is one payload. The repair retry uses the same helper, and the repair prompt includes that full joined text.
4. Extract JSON from the response (bare object/array or markdown fence).
5. Validate: sequential ids 1…N, required fields, statuses in `ALLOWED_STATUSES` from `tasks/cli.py`. Optional fields survive only when listed in `KNOWN_OPTIONAL_FIELDS` (`phase`, cloud quartet, `manualVerification`); see `docs/tasks/task-phase-field.md` and `docs/tasks/parse-prd-cloud-fields.md`. When `mark_tasks` is set, `validate_cloud_marking` enforces `cloudAssessment` and cloud task caps (`docs/tasks/parse-prd-cloud-assessment.md`). Tasks are flat — no `subtasks` field is emitted.
6. On validation/parse failure (including phase rules below): one repair prompt retry, then `ParsePrdError`.
7. Persist to `.cyclopsctl/tasks/tasks.json` (replace or append with id remapping). The store tolerates an older flat `{"tasks": [...]}` file on load by migrating it under the default tag — see `docs/tasks/task-store.md`.
8. Write `.cyclopsctl/last-parsed-prd.json` only after successful persistence (reuses `project_setup.write_last_parsed_prd`).

## Pre-parse phases and cloud marking

Before `init`, `bootstrap`, `launch` (PRD change), or a desk row parse calls the model, `resolve_prd_capabilities` in `prd_capabilities.py` reads the PRD locally. Local scan patterns (phases, cloud, and iteration) are documented in `docs/tasks/prd-capability-scan.md`. The scored-loop question is in `docs/tasks/iteration-capability-prompt.md`. A normal PRD does not ask: phase gates, cloud marking, and iteration stay off, and stderr prints `PRD capabilities: phases off, cloud marking off, iteration off.`

The read asks only when it finds a real phase list (a `Phases` heading, or at least two `Phase N` headings or list items) or a check a local checkout cannot do (a browser pass, a GUI walk-through, a clean Ubuntu machine). Fenced code blocks are ignored. A single use of the word "phase" or "browser" does not ask.

Each question defaults to no. Yes for phases puts the phase rules in the parse prompt and allows `phases.json`. Yes for cloud marking puts `templates/cloud-task-rules.md` in the prompt and writes `[cloud] enabled = true` when `cyclopsctl.toml` exists, so the next run spends cloud usage. No, or a plain PRD, makes the prompt forbid that field, and the parser rejects it if the model emits it anyway. An explicit `enabled = false` pauses those tasks until a later yes or a file edit. A run whose file omitted `enabled`, whose stored answer is yes, and that still has an open cloud task writes `enabled = true` at start (`loop._enable_cloud_after_operator_yes`).

Non-interactive runs do not accept a detected capability unless the flag is set. `--yes` does not answer these questions.

| Flag | Effect |
|------|--------|
| `--phases` | Create phase gates for this parse |
| `--no-phases` | Parse with phase gates off |
| `--mark-cloud` | Allow cloud check tasks |
| `--no-mark-cloud` | Parse with cloud marking off |

The choice is stored in `.cyclopsctl/tasks/capability-choices.json` for the tag and the PRD hash. The same file is reused when the hash still matches, including the windowless desk setup child. A gate or stuck replan includes cloud marking rules only when that stored `markCloud` is true and `[cloud] mark_tasks` is not false. Tags parsed before this file existed keep the previous replan behavior.

The desk add-row prompt asks at the same point, before routing, and writes the choice the setup child reads.

## Phases

When the PRD defines phases, `parse-prd-prompt.md` asks for a top-level `phases` array of name strings and a `phase` on each task. Gates are not tasks.

`interpret_parse_response` returns tasks plus those names. `enforce_phase_rules` builds a `PhasesConfig` and calls `validate_phased_tasks` (`docs/tasks/phases-validation.md`): every task `phase` must be in the list, and a dependency must not point at a later phase. Tasks that carry `phase` with no phase list at all also fail.

On success, if `phases.json` has no entry for the tag, `write_default_phases_if_absent` atomically writes one (`write_atomic` under `task_store_lock`). Each phase gets a gate `G0`, `G1`, … with `replan: true` and no `mechanical` command. An existing tag entry is left as-is. `--append` when that entry already exists logs `ignoring phases from parse output` and validates new tasks against the stored list. Operator workflow after parse: `docs/tasks/phase-gates.md`; customize gates in `phases.json` per `docs/tasks/phases-definitions.md`.

## Replace vs append

- **Replace** (`append=False`): overwrites the tag’s task queue.
- **Append** (`append=True`): loads existing tag tasks, offsets new task ids and in-batch dependencies via `remap_tasks_for_append`, then merges.

## Configuration

`ParsePrdConfig` supports `max_tasks` (optional cap), `parse_model`, `api_key`, `allow_phases`, `mark_tasks`, and `cloud_max_tasks`. Callers pass `allow_phases` and `mark_tasks` from the pre-parse choice above; both default off on `NativeTaskBackend.parse_prd`. TOML defaults live in `[tasks]` (`TasksConfig`); see `docs/tasks/task-models.md`. Cloud marking rules in the prompt: `docs/tasks/cloud-config.md` and `docs/tasks/cloud-task-rules.md`.

## Cloud task marking (parse output)

When `[cloud] mark_tasks` is true (default in `cyclopsctl.toml.example`), the parse prompt includes the shared rules block from `templates/cloud-task-rules.md` via `{{cloud_task_rules}}` (`docs/tasks/cloud-task-rules.md`). The model may mark individual tasks and must pair cloud tasks with a top-level assessment object.

### Four optional task fields

Each marked task may carry:

| Field | Role |
|-------|------|
| `executor` | `"cloud"` when the task should run on the Cursor cloud executor |
| `executorReason` | Short operator-facing reason (required when `executor` is set) |
| `needsRepo` | When true, the remote agent needs a pushed, clean repository before the run |
| `resultPath` | Repo-relative path for the cloud agent’s written result (default computed when omitted) |

Normalization and store rules: `docs/tasks/parse-prd-cloud-fields.md`, `docs/tasks/cloud-fields.md`.

### `cloudAssessment`

When any task has `executor: "cloud"`, the parse JSON must include a sibling object `cloudAssessment` with **`useful: true`** and a non-empty **`reason`**. It is validated by `validate_cloud_marking` in `interpret_parse_response` but **not** written to `tasks.json` (`docs/tasks/parse-prd-cloud-assessment.md`).

When `mark_tasks` is false, cloud fields in the model reply are rejected. When `mark_tasks` is true, the open (non-`done` / non-`cancelled`) cloud task count must not exceed `[cloud] max_tasks` (via `cloud_max_tasks` on the parse config).

### Enforcement summary

| Check | Failure |
|-------|---------|
| `mark_tasks` false + any `executor` | Parse repair / `ParsePrdError` |
| Cloud tasks without `cloudAssessment` | `(cloudAssessment required)` |
| Cloud tasks + `useful` not true or empty `reason` | Assessment field errors |
| More cloud tasks than `max_tasks` | `(max_tasks)` |

During the SDK call, stderr logs `cloudAssessment: useful=…, reason=…`. After a successful **bootstrap**, **init**, or **launch PRD-change** parse, `report_after_successful_parse` prints operator lines: optional `Queue needs: …`, `Cloud assessment: useful=… - …`, and one indented line per cloud task (`task <id>: … - <executorReason>`). See `docs/tasks/parse-outcome-report.md`.

## Testing

All SDK calls are mocked in CI. Inject `create_agent`, `send_fn`, and `wait_fn` into `parse_prd_with_cursor` for unit tests.
