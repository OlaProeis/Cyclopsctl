# CLI configuration

`cyclopsctl run` loads settings from CLI flags and an optional TOML file. **CLI flags override file values.**

## Quick start (copy and run)

1. Copy the checked-in template to a local config file (gitignored):

   ```bash
   cp cyclopsctl.toml.example cyclopsctl.toml
   ```

2. Edit `cyclopsctl.toml`:
   - Set `project_root` to the **absolute** path of your repository.
   - Adjust `cycles`, handover paths, and other optional keys as needed.
   - Do not commit secrets or machine-specific paths you do not intend to share.

3. Run the cyclopsctl:

   ```bash
   cyclopsctl run
   ```

   `run`, `launch`, `doctor` and `status` load `<project-root>/cyclopsctl.toml` automatically when the file exists (`config.discover_config_path`). `--config FILE` selects a different file; without either, built-in defaults apply. The run start logs `Using config file …` or `No cyclopsctl.toml found in …` so a silently ignored config is visible.

   Override any file value on the command line when needed, for example:

   ```bash
   cyclopsctl run --cycles 3 --plain
   cyclopsctl run --config profiles/overnight.toml --cycles 3
   ```

The template at `cyclopsctl.toml.example` documents every supported TOML key with comments. Use it as the source of truth when adding new settings.

## Where the run lives (Windows)

A run started inside an IDE integrated terminal (Cursor, VS Code) shares that terminal's console with everything it spawns. When the IDE crashes, reloads or updates, the console is no longer read and every attached process blocks on its next console write: the dashboard, the verification build, even `taskkill`. Therefore:

- `cyclopsctl launch --console auto` (default) detects an IDE terminal (`TERM_PROGRAM=vscode`, `CURSOR_TRACE_ID`, `VSCODE_PID`, …) and starts `run` via `python -m cyclopsctl` in a **new console window** (`CREATE_NEW_CONSOLE`) with the IDE's bridge variables removed and `CYCLOPSCTL_OWN_CONSOLE=1` set. The IDE terminal prints the pid and waits; Ctrl+C there detaches. The run window pauses for Enter after the summary. `--console new-window` forces this, `--console inherit` disables it.
- `cyclopsctl run` inside an IDE terminal logs a warning (`console.format_ide_terminal_warning`) but runs in place.
- Bridge, verification command and `taskkill` always get their own hidden console (`CREATE_NO_WINDOW`), on every path.

Implementation: `src/cyclopsctl/console.py`, `cli._run_in_new_console`, `cli._pause_before_exit`.

## Required settings

| Setting | TOML key | Flag | Notes |
|---------|----------|------|--------|
| Cycles | `cycles` | `--cycles` | Positive integer |
| Project root | `project_root` | `--project-root` | **Absolute** path to repo |
| First prompt | `first_prompt` | `--first-prompt` | Bootstrap-only file (e.g. `prompts/setup-ai-workflow.md`); used when handover missing or `--fresh` — **not** cycle 1 when handover is ready |
| Current handover | `current_handover` | `--current-handover` | File under project |
| Update handover | `update_handover` | `--update-handover` | File under project |

## Optional settings

| Setting | TOML key | Flag | Default |
|---------|----------|------|---------|
| Config file | — | `--config` | `<project-root>/cyclopsctl.toml` when it exists |
| Complexity report | `complexity_report` | `--complexity-report` | `.cyclopsctl/reports/<tag>/complexity-report.json` when it exists for the active tag, else `.cyclopsctl/reports/complexity-report.json` (explicit `--complexity-report` or custom non-default TOML paths override verbatim) |
| Task tag | `tag` | `--tag` | — |
| Fallback model | `default_model` | `--default-model` | `composer-2.5` |
| Plain text logs | `plain` | `--plain` | `false` (Rich dashboard when stderr is a TTY) |
| Strict handover alignment | `strict_handover` | `--strict-handover` | `false` (warn on Task ID mismatch; see `docs/workflow/handover-alignment.md`) |
| Task source | `task_source` | `--task-source` | `handover` (`sequential`; see `docs/tasks/task-selection.md`) |
| Pinned next cycle | `task_id` | `--task-id` | — (pending task validated via `cyclopsctl tasks show`) |
| Run budget | `[budget]` table | `--implementation-timeout-minutes`, `--update-timeout-minutes`, `--idle-timeout-minutes`, `--test-timeout-minutes` | see `docs/runtime/run-budget.md` |
| Orchestrator verification | `[verification]` table | `--verification-run-by`, `--verification-command`, `--verification-timeout-minutes` | see **Orchestrator verification (`[verification]`)** below |
| Resource caps | `[resources]` table | `--max-build-jobs`, `--max-test-threads`, `--max-memory-gb` | see `docs/runtime/resource-caps.md` |
| Memory automation | `[memory]` table | — | see `docs/workflow/memory-automation.md` |
| Phase replan limits | `[phases]` table | — | see **Phased tags** below and `docs/tasks/phases-config.md` |
| Cloud executor | `[cloud]` table | — | see **Cloud executor (`[cloud]`)** below and `docs/runtime/cloud-executor.md` |
| Pipeline desk | `[desk]` table | — | see `docs/setup/desk-config.md` and `docs/archive/prd-pipeline-desk.md` |
| Per-task git commit | `[git]` table | — | see **Git automation (`[git]`)** below |
| Parallel local agents | `[parallel]` table | — | see **Parallel agents (`[parallel]`)** below |
| Iteration loop | `[iteration]` table | — | see **Iteration loop (`[iteration]`)** below |
| PRD iteration capability | — | `--iterate`, `--no-iterate` on `launch`, `init`, `bootstrap` | see **Iteration capability flags** below |

Relative paths in TOML or CLI resolve against `project_root`. Missing or non-absolute `project_root` fails fast with `ConfigError`.

When `cyclopsctl.toml` sits in the checkout you are running from and its `project_root` points somewhere else, `launch`, `run`, `doctor`, and `status` ask before rewriting that value to the folder that contains the file. Answer `y` to update it. A recorded directory that no longer exists is updated without the question when you pass `launch --yes` or `doctor --fix`. A non-interactive run without those flags stops and names both paths. An explicit `--project-root` is used as given and does not rewrite the file. A config file stored outside the checkout is left alone while the recorded directory still exists.

Boolean keys (`plain`, `strict_handover`, `fresh`, `resume`, `dry_run`, `git_summary`, `require_ai_context`, `opus_enabled`, `fable_enabled`, `fix`) are parsed strictly: TOML `true`/`false`, or the strings `true/yes/on/1` and `false/no/off/0`. Anything else (`"maybe"`) raises `ConfigError` instead of silently becoming `True`. `task_backend` (or `[tasks] backend`) must be `native`; other values raise `ConfigError`.

## Cycle-1 prompt selection

`first_prompt` is **required in config** but used only for greenfield bootstrap:

| Situation | Cycle 1 implementation body |
|-----------|----------------------------|
| `current-handover-prompt.md` has `# Task ID:` | `current_handover` |
| Handover missing / no marker | `first_prompt` |
| `--fresh` | `first_prompt` |

On a cyclopsctl-ready repo, normal `cyclopsctl run` always sends the current handover for cycle 1. Run history (`.cyclopsctl/run-history.json`) affects resume warnings only — it does **not** switch back to `first_prompt` when `bootstrap_complete` is false.

Log line to expect: `Using current-handover-prompt.md for cycle 1`. If you see `Starting fresh bootstrap…` while a task handover exists, check for `--fresh` or a missing/invalid handover file.

See `docs/runtime/run-history.md` and `docs/workflow/prompt-handover.md`.

## Example TOML

See `cyclopsctl.toml.example` at the repository root for a fully commented template. Minimal shape:

```toml
cycles = 5
project_root = "/path/to/your/project"
first_prompt = "prompts/setup-ai-workflow.md"
current_handover = "current-handover-prompt.md"
update_handover = "update-handover-prompt.md"
plain = false
```

Implementation: `src/cyclopsctl/config.py` (`CyclopsctlConfig`, `load_run_config`). The run loop is in `src/cyclopsctl/loop.py` — see `docs/runtime/cycle-orchestration.md`.

## Cloud executor (`[cloud]`)

Tasks with `executor: "cloud"` run on Cursor-hosted **Ubuntu** machines through the same `CURSOR_API_KEY` and SDK cyclopsctl already uses. Hub doc: `docs/runtime/cloud-executor.md`.

Optional keys in `cyclopsctl.toml.example`:

| Key | Default | Role |
|-----|---------|------|
| `enabled` | `false` | Run cloud tasks when `true` (`CloudConfig.is_configured()`) |
| `mark_tasks` | `true` | Let PRD parse mark cloud tasks |
| `max_tasks` | `5` | Cap non-`done` cloud tasks per tag |
| `model` | `""` | Cursor cloud model id (blank = Cursor default) |
| `timeout_seconds` | `3600` | Wall clock per attempt before cancel |
| `poll_seconds` | `15` | Remote run poll interval |

**Billing:** Cloud agents are billed by Cursor as **usage**. You can open agents in **Cursor Web**; cyclopsctl does not download artifacts from the VM.

## Orchestrator verification (`[verification]`)

Cyclopsctl can run verification once per cycle after implementation (`run_by = "orchestrator"`, default) instead of asking the agent to run the full suite. Two-tier scheduling runs fast targeted tests most cycles and periodic or tag-final full runs in targeted mode.

Optional keys in `cyclopsctl.toml.example` (full list and comments there):

| Key | Default | Role |
|-----|---------|------|
| `run_by` | `orchestrator` | `orchestrator` \| `agent` \| `off` — who runs the suite |
| `command` | handover `## Verification` | Full verification shell command |
| `every_n_cycles` | `1` | Run verification only every Nth cycle (`VerificationConfig.due`) |
| `mode` | `targeted` | `targeted` enables two-tier fields; `full` runs the full `command` every scheduled cycle |
| `targeted_command` | `""` | Targeted-cycle command; empty uses auto-mapping from task paths + diff (`{files}` template supported) |
| `full_every_n_cycles` | `5` | In targeted mode, full suite every N cycles (`0` disables periodic full only) |
| `full_on_tag_complete` | `true` | In targeted mode, full suite before the tag closes when the last cycle was not already full |
| `timeout_minutes` | `30` | Wall clock (`0` disables) |
| `max_fix_attempts` | `1` | Same-agent verify-fix rounds after a red run |
| `on_failure` | `continue` | `continue` records a runtime fact; `stop` raises `VerificationFailedError` |
| `flake_retry` | `true` | One immediate repeat on an ordinary red exit before verify-fix |
| `escalate_new_regressions` | `true` | Bounded recovery for new regressions when `[recovery]` is enabled |

`parse_verification_config()` exposes `VerificationConfig` on `CyclopsctlConfig.verification`. Unknown keys or invalid tier types raise `ConfigError`. Per-cycle execution: `docs/runtime/orchestrator-verification.md`, `docs/runtime/verification-tiers.md`, `docs/runtime/cycle-verification.md`.

## Pipeline desk (`[desk]`)

Windows-only **pipeline desk** supervision (`docs/runtime/pipeline-desk.md`). Bare `cyclopsctl` (empty argv) opens the desk TUI; interactive `run` / `launch` may register runs and ensure the desk process is running.

Optional keys in `cyclopsctl.toml.example`:

| Key | Default | Role |
|-----|---------|------|
| `auto_start` | `true` | When `false`, runs that would otherwise integrate with the desk do not spawn or register under `.cyclopsctl/desk/` |
| `max_restarts_without_progress` | `3` | Desk restart budget without cycle progress (`1`–`10`) |
| `restart_backoff_seconds` | `[5, 15, 30]` | Non-empty backoff delays in seconds (`0`–`600` each) |
| `plain_on_native_crash` | `true` | Prefer plain stderr when replacing a desk child after a native crash |

`parse_desk_config()` exposes `DeskConfig` on `CyclopsctlConfig.desk`. Unknown `[desk]` keys or invalid types/ranges raise `ConfigError`. Restart keys are consumed by `desk.py` (`apply_outcome`, `handle_restart_request`). Detail: `docs/setup/desk-config.md`, `docs/runtime/pipeline-desk.md`.

**Environment:** set `CYCLOPSCTL_NO_DESK=1` to disable desk integration for scripts and CI (pytest sets this in `conftest.py`). Desk-spawned children receive `CYCLOPSCTL_DESK_RUN_ID` and `CYCLOPSCTL_DESK_DIR`; those override the TTY requirement only, not platform, `dry_run`, or `auto_start`.

Integration is on only when **all** hold: `win32`, not `--dry-run`, `CYCLOPSCTL_NO_DESK` unset, `desk.auto_start` true, interactive TTY (unless `CYCLOPSCTL_DESK_RUN_ID` is set). See `desk_run.is_desk_integration_on`.

## Git automation (`[git]`)

Per-task commits on the **main checkout** after a successful local cycle (verification, update, then commit before `done` and handover advance). Optional keys in `cyclopsctl.toml.example`:

| Key | Default | Role |
|-----|---------|------|
| `commit_per_task` | `true` | When `false`, cyclopsctl will not create a commit after each finished local task |
| `require_clean_start` | `false` | When `true`, `cyclopsctl run` exits 1 before an agent if tracked non-bookkeeping source files are dirty; default logs the dirty count. See `docs/runtime/run-startup-guards.md`. |

When `true`, cyclopsctl stages only each task's allowed `paths`, commits once, then marks the task done and advances the handover when the commit succeeds. Missing git `user.name` / `user.email`, an empty stage, or a still-red suite with `on_failure = continue` skips the commit and still finishes the task. A path the task introduced is restored and the cycle continues. A path that was already dirty when the task started, or a failed `git commit`, exits **1** and leaves the task `in-progress`. Agent prompts still forbid `git commit`; cyclopsctl is the committer. Cloud cycles use a separate publish commit before a `needsRepo` agent (see [Cloud executor (`[cloud]`)](#cloud-executor-cloud) below); that path is unchanged by `commit_per_task`.

`parse_git_config()` exposes `GitConfig` on `CyclopsctlConfig.git`. Unknown `[git]` keys or non-boolean boolean keys raise `ConfigError`. Detail: `docs/tasks/local-task-commit.md`, `docs/setup/git-parallel-config.md`.

## Parallel agents (`[parallel]`)

Multiple **non-overlapping** local implement agents in one cyclopsctl run (worktree batch). Optional keys in `cyclopsctl.toml.example`:

| Key | Default | Role |
|-----|---------|------|
| `max_agents` | `1` | Upper bound on concurrent local agents per run |

Config load accepts **`max_agents` `1`, `2`, or `3`** (default `1`). Other integers (`0`, `4`, …) raise `ConfigError`. Non-integer values and unknown `[parallel]` keys also fail config load. `parse_parallel_config()` exposes `ParallelConfig` on `CyclopsctlConfig.parallel`.

With `2` or `3`, `loop.py` batches the anchor task with pending partners whose path lists do not overlap, up to `min(max_agents, cycles remaining)`. Implementation runs in per-task git worktrees; **verification, update, per-task commit, and handover advancement stay serial on the main checkout**. Cloud tasks and overlapping paths stop batch growth. Detail: `docs/tasks/local-task-batch.md`, `docs/setup/git-parallel-config.md`.

## Security audit (`[audit]` and exit codes)

`cyclopsctl audit` loads an optional `[audit]` table from the project-root `cyclopsctl.toml` (via `discover_config_path` / `load_effective_config`). There is no CLI flag to point at a different file for audit alone — use `--config` only when your workflow shares one file with other commands. CLI `--max-slices N` overrides `max_slices` after load; it is not read inside `parse_audit_config()`.

`parse_audit_config()` returns `AuditConfig` defaults when the section is missing. Unknown keys or a non-table `[audit]` raise `ConfigError`. Call `AuditConfig.validate()` before starting work: `max_parallel` must be exactly `1`; every other integer field must be positive.

Optional keys (see `cyclopsctl.toml.example`):

| Key | Type | Default | Role |
|-----|------|---------|------|
| `max_slices` | integer | `6` | Maximum worker agents started in one run |
| `files_per_slice` | integer | `15` | Maximum files named in one worker prompt |
| `max_file_bytes` | integer | `100000` | Files larger than this are listed as not reviewed |
| `max_parallel` | integer | `1` | Concurrent workers; only `1` is valid |
| `worker_timeout_seconds` | integer | `900` | Wall clock for one worker agent, then cancel |
| `merge_timeout_seconds` | integer | `600` | Wall clock for the merge pass, then cancel |
| `scanner_timeout_seconds` | integer | `600` | Wall clock for each scanner subprocess |
| `quote_max_lines` | integer | `8` | Longer agent quotes are discarded |
| `worker_model` | string | `""` | Blank → Composer standard preset; ignores target `[routing]` |
| `merge_model` | string | `""` | Blank → Grok 4.7 standard preset; ignores target `[routing]` |

Scanners (`trivy`, `osv-scanner`, `gitleaks`) are **optional binaries the operator installs**; cyclopsctl only runs what is on `PATH` unless `--no-scanners` is set.

### `cyclopsctl audit` exit codes

These apply only to the audit subcommand (not `run` / `launch`):

| Code | Meaning |
|------|---------|
| **1** | Did not start (API key, SDK without `tools`, bad config, non-TTY without `--yes`, invalid `--max-slices`, unknown model, and similar guards) |
| **2** | Started but every worker failed, or required merge failed; partial output may remain under `.cyclopsctl/audit/` |
| **130** | Interrupted with Ctrl+C; incomplete report retained |

Exit **0** means a finished report (including zero findings), `--dry-run`, or the operator declined the TTY confirmation. Detail: `docs/cli/audit-cli.md`.

## Phased tags (`[phases]` and exit codes)

Tags with an entry in `.cyclopsctl/tasks/phases.json` use **phase gates** between named phases. Unphased tags ignore `[phases]` and exit codes 3–5. Cloud-held stops use exit **6** on any tag. Operator overview: `docs/tasks/phase-gates.md`.

Optional `[phases]` keys (see `cyclopsctl.toml.example`):

| Key | Default | Role |
|-----|---------|------|
| `replan_on_stuck` | `true` | Run a stuck-replan agent instead of exit 5 |
| `max_stuck_replans` | `3` | Stuck replans per phase before exit 5 |
| `max_new_tasks` | `10` | Cap on tasks one replan patch may add |
| `replan_model` | `auto` | Model for gate and stuck replan agents |

When a run stops on a gate, stuck cap, or held cloud tasks, `cyclopsctl run` / `launch` return dedicated exit codes (phase stops print one stderr line per `docs/tasks/phase-exit-codes.md`; held cloud tasks print one **stdout** line per held task):

| Code | Meaning |
|------|---------|
| **2** | Gate command timeout/launch error, phase-step limit, or (unphased) agent/verification/queue-blocked failure |
| **3** | Gate `waiting` (human, skipped tasks, protected drift) |
| **4** | Gate `failed` (mechanical verdict); later phases may be `deferred` |
| **5** | Stuck replan disabled or at cap |
| **6** | Only **held** cloud tasks block further work (`docs/tasks/cloud-held-exit.md`) |

Remediation is in the stop line (`cyclopsctl phases decide`, `phases reopen`, fix repo/`[cloud]` and re-run, etc.). Queue complete without a phase or cloud hold stop remains **0**.

## Iteration loop (`[iteration]`)

Scored **iteration** tags run measure → plan → implement cycles against a tag objective in `.cyclopsctl/tasks/objectives.json`. PRD overview: `docs/archive/prd-iteration.md`. Module detail: `docs/setup/iteration-config.md`.

`build_run_config` / `load_run_config` attach `IterationConfig` to `CyclopsctlConfig.iteration` on every `cyclopsctl run` (and when parse loads defaults from the project-root TOML). There are no CLI overrides for `[iteration]` today — only the TOML table is read (`parse_iteration_config()`).

Optional keys in `cyclopsctl.toml.example` (must match `IterationConfig` in `iteration_config.py`):

| Key | Default | Role |
|-----|---------|------|
| `max_attempts` | `3` | Cap on measurements before stop (see **When settings apply** below) |
| `plateau` | `2` | Consecutive measurements without strict improvement before stop |
| `max_failures` | `2` | Consecutive failed measurements before stop |
| `max_new_tasks` | `3` | Maximum `add` ops one planner reply may emit |
| `measure_timeout_seconds` | `600` | Wall clock per check command, measure command, and related subprocess bounds |
| `plan_timeout_seconds` | `900` | Wall clock for the planner agent |
| `model` | `auto` | Cursor model id for the planner (`resolve_replan_model`) |
| `confirm_runs` | `1` | Confirmation measure runs on a candidate winner before updating `best` (iteration v2; `1` = current behavior) |
| `min_delta` | `0.0` | Minimum score improvement over `best` for strict improvement (iteration v2) |
| `max_cost` | omitted | Optional cumulative spend cap from measure output; omitted = no budget stop |
| `protected_paths` | empty | Verification globs that must not change between measure steps (research / Lean) |
| `preserve_paths` | empty | Globs kept across tree restore/commit; cannot overlap `.git` / `.cyclopsctl` |
| `check_timeout_seconds` | omitted | Optional check-stage timeout; omit to fall through to `measure_timeout_seconds` at measure time |
| `screen_timeout_seconds` | omitted | Optional screen-stage timeout; omit to fall through to `measure_timeout_seconds` at measure time |
| `pivot_after` | omitted | Optional plateau streak before planner stagnation pivot; warn when `>= plateau` |
| `domain` | `default` | `default` \| `research` \| `lean` planner prompt domain |

Unknown keys, non-integer caps/timeouts, integers below 1, invalid floats for `min_delta` / `max_cost`, invalid glob lists, overlapping `protected_paths` / `preserve_paths`, or an empty `model` string raise `ConfigError` via `IterationConfigError`. Boolean TOML values for integer or float fields are rejected.

### When settings apply

| Fields | When consumed |
|--------|----------------|
| `max_attempts`, `plateau`, `max_failures` | **Copied at PRD parse** into the tag objective when the parse JSON omits `maxAttempts`, `plateau`, or `maxFailures`. Explicit PRD values win. After persist, **stop rules read the stored objective**, not live `[iteration]` — editing TOML does not retroactively change caps on an existing objective until you re-parse or edit the objective file. |
| `measure_timeout_seconds` | **Read at measure time** from `CyclopsctlConfig.iteration` on each `advance_iteration` measure step (`iteration_measure.py`). |
| `plan_timeout_seconds`, `model`, `max_new_tasks` | **Read at plan time** from `CyclopsctlConfig.iteration` on each planner run (`iteration_plan.py`). |
| `confirm_runs`, `min_delta`, `max_cost` | Parsed on every config load with inert defaults when omitted; **iteration v2** copies them onto the tag objective at PRD parse and applies them during measure / stop rules (`docs/archive/prd-iteration-v2.md`). |
| `protected_paths`, `preserve_paths`, `check_timeout_seconds`, `screen_timeout_seconds`, `pivot_after`, `domain` | **Copied at PRD parse** into the tag objective when the parse JSON omits the matching fields (same pattern as caps). Measure and the planner read these from the **stored objective** thereafter — editing TOML does not retroactively change them until re-parse or manual edit of `objectives.json`. Detail: `docs/setup/iteration-config.md`, `docs/tasks/iteration.md` (research track). |

Implementation agents still use normal complexity routing; only the **planner** agent uses `[iteration] model`.

## Iteration capability flags

Before PRD parse on **`launch`**, **`init`**, and **`bootstrap`**, cyclopsctl may ask whether to create a scored loop when the PRD text matches iteration patterns. That choice is separate from `[iteration]` caps and timeouts.

| Flag | Effect |
|------|--------|
| `--iterate` | Force **yes** — parse must persist an iteration objective for the tag |
| `--no-iterate` | Force **no** — parse without an objective (replace drops an existing objective) |

Omitting both leaves the decision to an interactive prompt or a stored answer in `.cyclopsctl/tasks/capability-choices.json` (`allowIteration`). **`--yes` does not enable iteration**; only `--iterate` / `--no-iterate` do.

On a non-interactive run, a PRD match with no stored answer and no flag raises `PrdCapabilityError` and names both flags (same pattern as `--phases` / `--mark-cloud`). Flag wiring: `docs/cli/iteration-capability-flags.md`, prompt and storage: `docs/tasks/iteration-capability-prompt.md`.
