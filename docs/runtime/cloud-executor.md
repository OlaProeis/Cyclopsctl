# Cloud executor (runtime overview)

Optional per-task execution on a **Cursor cloud agent** instead of the local Cursor agent in the same run loop. Cloud tasks are checks (desktop, browser, clean Ubuntu machine); they do not implement code changes. Spec: `docs/archive/prd-cloud-executor.md`. Module map and deep dives live under `docs/tasks/cloud-*.md`.

## Task fields

Four optional keys on records in `.cyclopsctl/tasks/tasks.json`:

| Key | Role |
|-----|------|
| `executor` | Only `"cloud"` is valid when set |
| `executorReason` | Required non-empty when `executor` is set |
| `needsRepo` | Bool (default `false`): cloud VM needs pushed repo at a commit |
| `resultPath` | Project-relative file for result text; default `.cyclopsctl/cloud/results/<tag>/<task-id>.md` |

Normalization and store validation: `tasks/cloud_fields.py` — `docs/tasks/cloud-fields.md`. CLI display: `docs/tasks/cloud-cli-display.md`.

## `[cloud]` configuration

Optional table in `cyclopsctl.toml` (`CloudConfig` on `CyclopsctlConfig.cloud`):

| Key | Default | Purpose |
|-----|---------|---------|
| `enabled` | `false` | Master switch; `is_configured()` is `true` only when `enabled = true`. A fresh yes or `--mark-cloud` writes `true`. An omitted key stays false until that yes, or until a run finds a stored yes plus an open cloud task |
| `mark_tasks` | `true` | Allow PRD parse to mark `executor: "cloud"` |
| `max_tasks` | `5` | Cap on non-`done` cloud tasks per tag (`0` allowed) |
| `model` | `""` | Cursor cloud model id; blank selects Grok 4.7 high |
| `timeout_seconds` | `3600` | Wall clock for one attempt before cancel |
| `poll_seconds` | `15` | Remote run status poll interval |

Full validation rules: `docs/tasks/cloud-config.md`. Example comments: `cyclopsctl.toml.example`.

**Billing:** Cloud agents are billed by Cursor as **usage** (same account as `CURSOR_API_KEY`). Enabling `[cloud]` does not add a second credential. You can open a running or finished cloud agent in **Cursor Web** for inspection; cyclopsctl does not download screenshots or other artifacts.

## Capability check

Before work starts, cyclopsctl inspects the queue (no SDK call):

| When | Where |
|------|--------|
| After successful PRD parse | `bootstrap.report_after_successful_parse` |
| Run startup (not `--dry-run`) | `loop._log_run_queue_capabilities` → stdout + cycle log |
| `cyclopsctl doctor` | `check_cloud_queue` when `tasks.json` exists |

`capabilities.check_queue_capabilities` counts remaining cloud tasks, `needsRepo`, whether `[cloud]` is configured, optional `origin`, and phased gate counts. One line when needed: `Queue needs: cloud agent (N tasks[, M need the repository]) - …`. Details: `docs/tasks/capabilities.md`, `docs/runtime/run-start-capabilities.md`, `docs/cli/doctor-cloud-check.md`.

## Cloud cycle (vs local cycle)

When the selected task has `executor: "cloud"`, `loop.py` calls `run_cloud_cycle` instead of implement → update → verify:

1. Mark task `in-progress`; log cycle start (`model_id="cloud"`).
2. `execute_cloud_task` — preconditions, brief write, SDK create/send/poll (or reattach). `starting_ref` is the current branch. If Cursor cannot see that branch, the run stops and names the GitHub integration. A commit SHA that GitHub has not listed yet is retried for about half a minute.
3. On **`finished`**: write result to `resultPath` or default path; set task `done`; runtime fact; rewrite `current-handover-prompt.md` from `tasks next` (no update phase, no `[verification]` command).
4. On **precondition or remote failure**: **hold** the task for this invocation (see below).

No local agent, no model routing for cloud tasks. A blank `[cloud] model` is Grok 4.7 high. Still consumes one `--cycles` step. When `[cloud]` is disabled, no SDK `Client` is built for the run. A `needsRepo` task first commits and pushes project files to GitHub. The handover written when the cycle finishes is committed and pushed as well, so the checkout matches GitHub. Deep dive: `docs/tasks/cloud-cycle.md`, dry-run: `docs/runtime/dry-run-cloud.md`.

## Brief and reattach

| Artifact | Path |
|----------|------|
| Brief sent to the agent | `.cyclopsctl/cloud/briefs/<tag>/<task-id>.md` |
| Attempt state | `.cyclopsctl/cloud/tasks/<tag>/<task-id>.json` |
| Default result | `.cyclopsctl/cloud/results/<tag>/<task-id>.md` |

`build_brief` assembles title, description, verification expectations, repo commit/README/command when `needsRepo`, and **Results from earlier cloud tasks** from done cloud dependencies. Rules forbid commit/push/PR; output is text only — `docs/tasks/cloud-executor-brief.md`.

**Reattach:** An open attempt (`idempotency_key`, no `completed_at` / `last_error`) is resumed on the next run (poll `run_id`, or `resume` + `list_runs`, or resend brief) instead of a duplicate cloud run. Agent gone → record deleted and fresh attempt. `docs/tasks/cloud-executor-reattach.md`.

Preconditions when `needsRepo`: `[cloud] enabled`, `origin`, clean tree (except `.cyclopsctl/`), `origin/` contains HEAD — `docs/tasks/cloud-executor-preconditions.md`. SDK wiring: `docs/tasks/cloud-executor-sdk.md`.

## Holds and exit code 6

A cloud cycle that ends with `PreconditionFailure` or `remote_failure` is **held**:

- Task store returns to `pending`; id is in `resume_exclude` for the rest of the run.
- Log: `task <id> held: <reason>; <advice>`.
- Other eligible local (or later cloud) tasks may still run.

When `get_next` finds nothing eligible but `RunLoopResult.held` is non-empty, the run stops with process exit **6** (`EXIT_CLOUD_TASKS_HELD`), including after the last `--cycles` step. This is not empty queue (0) and not a phase gate stop (3–5).

The run window shows a **Cloud checks** list (the `[cloud]` switch, and for `needsRepo` the origin, a clean tree, and whether `HEAD` is on `origin`) plus a yellow warning for each failure. Repo rows are filled even when `[cloud]` is off, so a pushed tree is visible next to the missing switch.

**Stdout** during the run, and **stderr** again under the run summary — one line per held task (sorted by id):

```text
task <id> <reason>; <advice>
```

(`advice` omitted when empty.) Example:

```text
task 6 could not push to GitHub: Authentication failed; fix the git push error, then run again
```

With `[cloud]` disabled, other non-terminal cloud tasks are also listed on exit 6 even if they were never selected. Handover refresh uses `hold_fallback_task_ids` so the file does not claim queue complete. Phased tags may still hit exit 6 before stuck replan when holds block the phase — `docs/tasks/cloud-held-exit.md`, `docs/tasks/cloud-held-phase.md`, `docs/tasks/cloud-hold.md`.

## Non-goals

- For a `needsRepo` task, cyclopsctl commits and pushes outstanding project files to GitHub before the cloud agent starts. `.cyclopsctl` and `.env` stay uncommitted. It does not pull, and it does not commit on a non-GitHub origin.
- No artifact download from the cloud VM (use Cursor Web).
- No parallel cloud tasks, no cloud-side implementation, no model routing for cloud tasks.
- Cursor-hosted agents are **Ubuntu only** (not Windows/macOS cloud VMs).

## Related docs

| Topic | Doc |
|-------|-----|
| Paths and `CloudTaskRecord` | `tasks/cloud-executor-paths.md` |
| Poll and Ctrl+C | `tasks/cloud-poll-interrupt.md` |
| Acceptance fixture | `testing/cloud-acceptance.md` |
| Operator probe script | `setup/cloud-probe.md` |

Implementation: `src/cyclopsctl/cloud_executor.py`, `src/cyclopsctl/loop.py` (`run_cloud_cycle`, holds, exit 6), `src/cyclopsctl/capabilities.py`, `src/cyclopsctl/phase_exit.py`.