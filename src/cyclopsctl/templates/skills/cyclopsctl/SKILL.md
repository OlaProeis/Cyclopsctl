---
name: cyclopsctl
description: >-
  Manage Cyclopsctl native task queues and project setup outside orchestrated
  runs. Use when the user asks to view, update, or work on tasks, mark task
  status, sync handover, switch tags or phases, inspect the queue, check
  project memory/topics, or run cyclopsctl CLI commands (cyclopsctl tasks,
  phases, memory, bootstrap, doctor, upgrade, audit, status, init, launch).
---

# Cyclopsctl (ad-hoc operator)

Help a **human in the IDE** manage a Cyclopsctl project **outside** an active `cyclopsctl run`. Run CLI commands; do not guess task state from files alone.

## Project root

Pass `--project-root` on every command (default: cwd). Use the repo root that contains `.cyclopsctl/`.

```bash
cyclopsctl tasks list --project-root {{PROJECT_ROOT}}
```

## Task queue (`cyclopsctl tasks`)

```bash
cyclopsctl tasks list --project-root {{PROJECT_ROOT}}
cyclopsctl tasks list pending --project-root {{PROJECT_ROOT}}
cyclopsctl tasks list done --format json --project-root {{PROJECT_ROOT}}
cyclopsctl tasks show <id> --format json --project-root {{PROJECT_ROOT}}
cyclopsctl tasks next --format json --project-root {{PROJECT_ROOT}}
cyclopsctl tasks set-status --id=<id> --status=done --project-root {{PROJECT_ROOT}}
cyclopsctl tasks tags --project-root {{PROJECT_ROOT}}
cyclopsctl tasks use-tag <name> --project-root {{PROJECT_ROOT}}
```

Shared flags: `--tag <name>`, `--format json|plain`.

**Statuses:** `pending`, `in-progress`, `done`, `review`, `cancelled`, `blocked`, `deferred`.

### Picking the "next" task

| User intent | Command |
|-------------|---------|
| Show pending work | `tasks list pending` |
| Mark task done | `tasks set-status --id=N --status=done` |
| Task details | `tasks show N --format json` |
| Handover / "next task to implement" | `tasks next` (lowest `in-progress`, else lowest `pending` that passes eligibility; phased tags also require open phases and cleared gates — when empty, `Reason:` explains what blocks) |
| Cyclopsctl run selection | `tasks next` (same eligibility; cyclopsctl writes the handover after each cycle) |

**Phased tags:** `list` / `show` include a `phase` field when set. Gate definitions live in `.cyclopsctl/tasks/phases.json`; runtime gate state in `phase-state.json` — use CLI commands, do not edit these by hand during runs.

Storage: `.cyclopsctl/tasks/tasks.json`, active tag in `.cyclopsctl/tasks/state.json`.

## Phase gates (`cyclopsctl phases`)

Only when `.cyclopsctl/tasks/phases.json` has an entry for the active tag:

```bash
cyclopsctl phases status --project-root {{PROJECT_ROOT}}
cyclopsctl phases status --json --project-root {{PROJECT_ROOT}}
cyclopsctl phases decide --id G0 --decision continue --project-root {{PROJECT_ROOT}}
cyclopsctl phases decide --id G0 --decision stop --note "reason" --project-root {{PROJECT_ROOT}}
cyclopsctl phases reopen --id G0 --project-root {{PROJECT_ROOT}}
```

| Situation | Action |
|-----------|--------|
| Inspect gates / stuck counters | `phases status` |
| Human gate waiting | `phases decide --decision continue\|stop` |
| Failed gate or protected drift | `phases reopen` |

`decide` and `reopen` are refused while a `cyclopsctl run` is in progress (`CYCLOPSCTL_AGENT_SESSION=1`). A run that stops on a gate prints exit **3**, **4**, or **5** and one stderr remediation line.

A plain PRD does not create `phases.json`. Parse asks when the PRD has a phase list (a `Phases` heading, or at least two `Phase N` headings or list items; wording is in `prd.example.md`). The question defaults to no. `--phases` creates gates; `--no-phases` parses without them. `--yes` does not answer. Default gates are `G0`, `G1`, … with replan on and no command: the gate passes when the phase is complete, then a replan agent may adjust the next phase. Edit `phases.json` between runs to set `mechanical` or `"human": true` when the gate should check or wait.

## Cloud tasks (held run, exit code 6)

Cloud tasks have `executor: "cloud"` in the queue. They are checks (a browser walk-through, a clean Ubuntu machine), not implementation. Cyclopsctl runs them remotely only when `[cloud] enabled = true` in `cyclopsctl.toml` (billing is normal Cursor usage on `CURSOR_API_KEY`). A blank `[cloud] model` uses Grok 4.7 high. The project must be on GitHub: before the cloud agent starts, the run commits and pushes outstanding project files. Files under `.cyclopsctl` and `.env` stay uncommitted. A private repository must be granted to the Cursor GitHub app.

A plain PRD does not mark cloud tasks. Parse asks only when the PRD describes a check a local checkout cannot do (wording is in `prd.example.md`). The question defaults to no. `--mark-cloud` records cloud tasks and sets `[cloud] enabled = true`. `--no-mark-cloud` forbids them and leaves the switch alone. `--yes` does not answer the question. `enabled = false` still pauses cloud tasks that are already in the queue. A later run turns the switch on when the stored answer is yes and the file never set `enabled`.

| User intent | What to check |
|-------------|----------------|
| See which tasks are cloud | `tasks list` — **Executor** column appears when any listed task is cloud |
| Why a task is cloud | `tasks show <id>` — plain text adds executor reason, needs-repo, and result path |

A **`cyclopsctl run`** that stops with **exit code 6** means one or more **cloud tasks are held**: the executor is disabled, only cloud work remains, or a `needsRepo` task needs a clean pushed tree. The run window lists every cloud check that passed or failed, and stderr prints the hold line again under the run summary (enable cloud, commit/push, or skip). This is not an empty queue and not a phase gate stop (3–5).

| Situation | Action |
|-----------|--------|
| Unwanted cloud task in the queue | `cyclopsctl tasks set-status --id=<id> --status=cancelled` |
| PRD should not mark cloud tasks | Re-parse with `--no-mark-cloud` (or answer no). `[cloud] mark_tasks = false` also stops later replans from adding cloud tasks |
| Held line says uncommitted changes / needs repo | Commit and **push** the branch the cloud agent uses, then run again |

After parse, bootstrap/init may print `Cloud assessment: …` and per-cloud-task reason lines — read these before starting a run.

## Iteration mode (scored loop)

A plain PRD does not start a scored loop. Parse asks only when the PRD describes iteration (an `Iteration` or `Score loop` heading, or phrases such as `leaderboard` or `best score`; wording is in `prd.example.md`). The question defaults to **no**. `--iterate` creates scaffold tasks plus an objective in `.cyclopsctl/tasks/objectives.json`; `--no-iterate` parses without a loop. `--yes` does not answer. Non-interactive parse without a stored answer stops and names `--iterate` / `--no-iterate`.

**Scaffold vs attempt:** parse writes **scaffold** tasks (no `attempt` field) and one objective; later **attempt** tasks (with `attempt` ≥ 1) come from the planner after each measurement. Scaffold tasks use the normal implement → verify → update cycle. Attempt tasks skip verify/update for that task; one measurement runs after the whole attempt round.

After each score, a result that is not a new best may **restore** the project worktree from the winning tree (`best.tree`) without moving **HEAD** or the index — secrets and `.cyclopsctl` stay untouched. Ctrl+C does not restore. `cyclopsctl iterate stop` can halt the loop and restore the winning tree when set.

Optional `[iteration]` keys in `cyclopsctl.toml` include `protected_paths` (verification assets the loop must not modify), `preserve_paths` (globs kept across winning-tree restore/commit), `pivot_after` (plateau streak before a stagnation-pivot planner hint), and `domain` (`default`, `research`, or `lean`). Research and Lean measure JSON may set `valid: false` with named `constraints` when a check or screen fails.

| User intent | Command |
|-------------|---------|
| Score, caps, winning ref | `cyclopsctl iterate status [--format json] --project-root {{PROJECT_ROOT}}` |
| Halt loop and restore winner | `cyclopsctl iterate stop [--yes] --project-root {{PROJECT_ROOT}}` |
| Lean build / cheat scan (check) | `cyclopsctl lean check [--lean-dir REL] [--format plain\|json] --project-root {{PROJECT_ROOT}}` |
| Lean score JSON (measure) | `cyclopsctl lean measure [--lean-dir REL] --project-root {{PROJECT_ROOT}}` |

No `CURSOR_API_KEY` required for `iterate status`, `iterate stop`, `lean check`, or `lean measure`. Operator hub: `docs/tasks/iteration.md` in the cyclopsctl repo.

## Pipeline desk (Windows)

The **pipeline desk** supervises multiple phase rows (PRD + tag + routing + cycles) from one TUI. State lives under `.cyclopsctl/desk/` (`queue.json`, run registration, stop files).

| Entry | Behavior |
|-------|----------|
| `cyclopsctl` with **no arguments** (Windows, TTY) | Open or attach to the desk TUI, including an empty queue. A folder without `cyclopsctl.toml` asks to initialize first; that init writes the usual project files and leaves parsing until a desk row starts |
| `cyclopsctl` elsewhere, or `cyclopsctl --anything` | Normal CLI (`launch` or normalized subcommand) |

**Desk keys (when the TUI has focus):** `a` add row, `d` delete row, `s` strict sequential start-all, `g` start selection, `k` skip/restore row, `x` stop current phase run, `R` reload desk when idle, `q` quit; Up/Down or `j` move cursor; **Space** toggles selection on restartable statuses. Adding a row for an empty tag asks the same phase-gate, cloud-marking, and iteration questions as `init`, before routing.

**Opt-out (no desk files / no desk spawn on run):** `CYCLOPSCTL_NO_DESK=1`, `[desk] auto_start = false` in `cyclopsctl.toml`, `--dry-run`, non-Windows, or non-interactive (no TTY). Do not disable desk integration during pytest — `conftest.py` already sets `CYCLOPSCTL_NO_DESK=1`.

Reference: `docs/runtime/pipeline-desk.md` in the cyclopsctl repo. Operators stop a phase with `x`, Ctrl+C in the phase window, or closing that window — all map to cooperative stop (exit 130) when desk integration is on. A failed run is restored and restarted when it is an introduced path breach, a worktree path breach, or a parallel batch that stopped early. The three-restart cap still applies. Other failures stay stopped.

This skill does not replace the desk for queueing phases; use **`cyclopsctl tasks`** for task CRUD outside the desk.

## Handover sync (no agent run)

When the queue exists but `current-handover-prompt.md` is missing or stale:

```bash
cyclopsctl bootstrap --sync-handover-only --project-root {{PROJECT_ROOT}}
```

Synced handover must include `# Task ID: <n>`.

## Diagnostics

```bash
cyclopsctl doctor --project-root {{PROJECT_ROOT}}
cyclopsctl status --project-root {{PROJECT_ROOT}}
```

`status` reports the last run's outcome (running / completed / interrupted / failed) from `.cyclopsctl/state.json` — use it to check whether a previous run crashed before touching the queue.

## Memory & topics (`cyclopsctl memory`)

Outside an orchestrated run, read relevant subsystem topic files in `ai-context/topics/` (indexed in `ai-context.md`) and inspect durable project facts before making changes:

```bash
cyclopsctl memory topics --project-root {{PROJECT_ROOT}}
cyclopsctl memory topics --task <id> --project-root {{PROJECT_ROOT}}
cyclopsctl memory list --project-root {{PROJECT_ROOT}}
cyclopsctl memory list --task <id> --project-root {{PROJECT_ROOT}}
cyclopsctl memory add --task-id <id> --text "Durable gotcha or convention" --project-root {{PROJECT_ROOT}}
cyclopsctl memory add --task-id <id> --supersedes <old-id> --text "Updated fact" --project-root {{PROJECT_ROOT}}
```

Facts live in `.cyclopsctl/memory/facts.jsonl` (append-only; retire stale entries with `--supersedes`). Do not paste facts into `ai-context.md`.

## Project upgrade (`cyclopsctl upgrade`)

Preview or apply idempotent layout migrations (reference copies, workflow refresh, `ai-context.md` policy form, topic index) and stamp `.cyclopsctl/project.json`. Use `--check` for a read-only plan (exit **2** when work is pending).

```bash
cyclopsctl upgrade --check --project-root {{PROJECT_ROOT}}
cyclopsctl upgrade --yes --project-root {{PROJECT_ROOT}}
```

Refused during an active `cyclopsctl run` or agent session. Detail: `docs/cli/upgrade-cli.md` in the cyclopsctl repo.

## Security audit (`cyclopsctl audit`)

Read-only review of the repo: optional **scanners** (install `trivy`, `osv-scanner`, or `gitleaks` yourself — cyclopsctl does not ship them) plus Cursor worker and merge agents over a ranked file slice. Does not modify source, the task queue, or handover files.

```bash
cyclopsctl audit --project-root {{PROJECT_ROOT}}
cyclopsctl audit --dry-run --project-root {{PROJECT_ROOT}}
cyclopsctl audit --yes --project-root {{PROJECT_ROOT}}
cyclopsctl audit --no-scanners --project-root {{PROJECT_ROOT}}
```

| Flag | Use |
|------|-----|
| `--dry-run` | Print slice/file counts, models, and which scanners are on `PATH`; writes nothing |
| `--yes` | Required on non-TTY for a real run |
| `--no-scanners` | Agent-only pass (no scanner subprocesses) |
| `--max-slices N` | Override `[audit].max_slices` for one run |

Output: `.cyclopsctl/audit/report.md` (human), `findings.json`, `plan.json`. Treat the report as **input to a later review** — **agent findings are unconfirmed hypotheses**; scanner rows still need triage. Requires `CURSOR_API_KEY` in the environment (audit does not read `.env`) and **cursor-sdk ≥ 1.5.5**. Detail: `docs/cli/audit-cli.md` in the cyclopsctl repo.

## Factory listener (`cyclopsctl factory listen`)

`cyclopsctl factory listen` polls the checkout's GitHub `origin` with **`gh`** (no port, no webhooks) and writes **`.cyclopsctl/factory/registry.json`**. The **first successful snapshot is a baseline**: open items are stored but are not treated as new factory work. Later polls emit `opened` only for new numbers. **Self items** matched by author (`ignoreSelf` default), label `cyclopsctl-factory`, head branch prefix `factory/`, or a `Cyclopsctl-Factory-Job:` body line stay **`ignored`** on every poll. Use `cyclopsctl factory listen --once` for a single poll; `cyclopsctl factory status` reads the registry without calling `gh`. Detail: `docs/cli/factory-listen.md` in the cyclopsctl repo.

## Setup and queue bootstrap

Requires `CURSOR_API_KEY` (from project `.env` or environment).

```bash
cyclopsctl init --project-root {{PROJECT_ROOT}}
cyclopsctl bootstrap --project-root {{PROJECT_ROOT}}
cyclopsctl bootstrap --from-prd prd.md --project-root {{PROJECT_ROOT}}
cyclopsctl analyze-complexity --project-root {{PROJECT_ROOT}}
```

Bootstrap refuses to re-parse into a tag that already has tasks (it would reset statuses) — use `cyclopsctl launch --prd <file>` for a new phase tag, `--append` to add tasks, or `--replace` only when overwriting is intended.

## Starting runs

Only when the user explicitly wants to **start** agent cycles:

```bash
cyclopsctl launch --project-root {{PROJECT_ROOT}}
cyclopsctl run --cycles <n> --project-root {{PROJECT_ROOT}}
```

On **Windows**, bare `cyclopsctl` (no args) opens the **pipeline desk**, not launch — use `launch` or `run` explicitly to start cycles without the desk TUI. An empty queue still opens the desk. A new folder asks before writing init files.

## During orchestrated runs

Implementation agents must **not** mutate the queue or handover files — the cyclopsctl owns that. This skill applies to **interactive IDE** requests outside runs.

### Per-task git commits

During `cyclopsctl run`, **cyclopsctl** is the committer for finished local tasks when `[git] commit_per_task` is true (default): one commit on the main checkout after verification and the update phase, staging only that task's allowed paths. Implement and update agent prompts still say **not** to run `git commit` or `tasks set-status`. Set `commit_per_task = false` to disable per-task commits. The cloud **publish** commit before a `needsRepo` cloud agent is separate and unchanged. If git `user.name` / `user.email` are missing, cyclopsctl **skips** the per-task commit and still finishes the task — it does not fail the run for missing identity. A lockfile is allowed when the task already lists the manifest that owns it (any `Cargo.toml` allows the repo-root `Cargo.lock`). Any other path outside the allowlist gets one repair before verification (`docs/tasks/path-breach-repair.md`): move the work back into `paths`, or reopen the done dependency that owns the file. A path this task introduced is restored and the cycle continues. A path that was already dirty still exits 1. Each attempt is one line in `.cyclopsctl/logs/path-repair.jsonl` or `.cyclopsctl/logs/failure-recovery.jsonl`. Worktree batches park on breach and do not repair; the pipeline desk restarts that run.

## Reference

Every command supports `--help` (e.g. `cyclopsctl tasks --help`, `cyclopsctl phases --help`, `cyclopsctl run --help`). Full documentation lives in the cyclopsctl source repository under `docs/` (e.g. `docs/tasks/tasks-cli.md`, `docs/tasks/phase-gates.md`, `docs/index.md`) and may not be present in this project.
