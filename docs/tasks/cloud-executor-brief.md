# Cloud executor brief assembly

Markdown prompt written to `.cyclopsctl/cloud/briefs/<tag>/<task-id>.md` before a cloud agent run. Built from the task record and done cloud dependency results; optional **context injection** prepends policy, topic bodies, and facts for live cloud cycles (see `cloud-brief-context-injection.md`). No SDK calls in this assembly step.

## API

`src/cyclopsctl/cloud_executor.py`:

| Function | Role |
|----------|------|
| `build_brief(task, store, cloud_paths, *, commit=None, verification_command=None, readme_relpath="README.md", brief_injection=None)` | Assemble brief text; optional `CloudBriefInjection` prepends ai-context blocks |
| `write_brief(path, text)` | Atomic write (same pattern as `write_result`) |

`task` is the in-memory task dict (include `needsRepo` and cloud fields as you intend the brief to reflect; store normalization during save can strip `needsRepo` when `executor` is unset).

## Section order

1. `# <title>`, then `description` and `details` when non-empty.
2. **`## What the result must show`** — only when `testStrategy` and/or `manualVerification` is present; both fields are included as-is when set.
3. **`## Repository`** — only when `needsRepo` is true: commit SHA (from `commit` argument), project-relative README path, verification command.
4. **`## Results from earlier cloud tasks`** — only when at least one dependency is a **`done`** task with `executor: cloud`: `### <title>` plus result file text.
5. **`## Rules`** — no commit/push/PR; last message must be the full report with a one-paragraph summary.

## Verification command in the Repository section

Resolved in order:

1. `verification_command` argument (e.g. `[verification] command` from config).
2. First non-empty line inside the `## Verification` fenced block in `current-handover-prompt.md` via `verification_command_from_handover` in `verification.py` (also used by bootstrap and the orchestrator verification path).
3. The sentence `No verification command is defined.`

## Dependency results

For each id in `task.dependencies`, the store is loaded for `cloud_paths.tag`. Missing tasks, non-`done` tasks, and non-cloud tasks are skipped (local done dependencies add nothing).

Result text is read from `resultPath` when set, otherwise `tasks/cloud_fields.default_result_path(tag, id)`. Each block is truncated to **20,000** characters with a trailing `[cut at 20000 characters]` note.

## Paths

The assembled brief must not contain the resolved `project_root` string. If task text accidentally embeds that path, `build_brief` strips those occurrences.

Sending the brief to the cloud agent and polling are later tasks; see `docs/archive/prd-cloud-executor.md`.

## Tests

`tests/test_cloud_executor.py` — plain brief (sections + rules, no absolute project root), `needsRepo` with/without verification command, 25k-char dependency truncation, ignored local dependency, `write_brief`.