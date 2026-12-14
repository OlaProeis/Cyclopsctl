# Parse-PRD prompt: vagueness warnings and task paths

Model-facing rules in `src/cyclopsctl/templates/parse-prd-prompt.md` for the parallel-PRD track. Runtime validation is in `docs/tasks/parse-prd-warnings-validation.md`. The operator question is in `docs/tasks/parse-prd-accepted-warnings.md`. This doc covers the prompt only.

## Output shape

The parse model returns a JSON object with:

- `warnings` — array of `{ "prdExcerpt", "reason", "choices", "taskIds" }` (use `[]` when none). `choices` is 2 or 3 replacement sentences. `taskIds` lists the tasks that implement that sentence. Cyclopsctl adds leave and cancel; the model does not.
- `tasks` — same flat task list as before, with a required `paths` string array on every task.

Existing placeholders are unchanged: `{{PRD_CONTENT}}`, `{{MAX_TASKS_SUFFIX}}`, `{{phase_rules}}`, `{{phase_field_rule}}`, `{{phase_output_clause}}`, `{{cloud_task_rules}}`, plus granularity and decomposition guidance.

## `details` and topics

The prompt tells the parse model not to paste project background into `details` when a topic file or a doc already holds it, and not to emit a `topics` field on tasks (topic attachment is cyclopsctl’s job after parse).

## `paths` on each task

Each task lists repo-relative files the implementation may **create, change, or delete**, including tests. Prefer concrete files; use a directory only when the task owns everything under it. No globs or wildcards.

When a task creates or edits a manifest, `paths` must include the lockfile that tool rewrites. For Cargo that file is the workspace-root `Cargo.lock`, not a `Cargo.lock` next to a member such as `services/ais-fusion/Cargo.toml`. Other manifests take the sibling lockfile: `package.json` (`package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`, `bun.lock`, or `bun.lockb`), `pyproject.toml` or `requirements.txt` (`uv.lock` or `poetry.lock`), `Pipfile` (`Pipfile.lock` only), `go.mod` (`go.sum`), `composer.json` (`composer.lock`), and `Gemfile` (`Gemfile.lock`).

`plan_task_commit` still stages that lockfile when the manifest is listed and the parsed queue forgot the lockfile. A lockfile whose manifest is outside `paths` stays a breach. The map is in `local-task-stage-plan.md`.

## When to emit a warning

The prompt tells the model to warn (one sentence in `reason`) when in-scope PRD text:

- Leaves a real choice open (`either/or`, `TBD`, `decide later`, `something like`, `maybe`).
- Names no file, module, command, endpoint, or field an implementer could locate.
- Contains contradictory in-scope sentences.
- Cannot be tied to any repo-relative path (empty or guesswork `paths`).

## When not to warn

- Out-of-scope items.
- Choices the PRD already resolved.
- Tasks whose `paths` already has more than one entry.

## Full coverage despite warnings

Warnings are diagnostic only. The model must still return the **full** `tasks` array, must not stop early, and must not drop a requirement because it also warned about it.

## Tests

`tests/test_parse_prd_prompt.py` asserts the template retains phase, cloud, and granularity slots and includes warnings schema, paths rules, do-not-warn cases, and the bundled `agent-workflow.mdc` topic-workflow alignment. Rendered default prompt baseline: `tests/fixtures/parse_prd_prompt_baseline.txt` (via `render_parse_prd_prompt` with `mark_tasks=False`).

## See also

- `docs/tasks/parse-prd.md` — full parse pipeline.
- `docs/archive/prd-parallel.md` — product spec for warnings, path validation, and operator flow.