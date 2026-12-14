# Cyclopsctl — Technical Brief (for AI agents)

## What this is

**Cyclopsctl** is a **Python 3.10+ CLI harness** that automates a repeatable, self-healing Cursor-agent development loop for repositories using a **native task queue** (`.cyclopsctl/tasks/tasks.json`), **layered memory** (policy `ai-context.md`, scoped `ai-context/topics/*.md`, and `.cyclopsctl/memory/facts.jsonl`), and **file-based handover prompts**.

It is a **sequencer + verifier + hard-edge enforcer**:

1. Resolves which parent task (or non-overlapping parallel batch) to work on
2. Routes a Cursor model by 3-tier capability (`low` / `medium` / `high`) with runtime escalation and cross-provider fallback
3. Composes a focused implementation prompt (policy + matched topic bodies + relevant facts + handover) and runs a fresh **implementation** agent inside host-aware resource/budget caps
4. Enforces path boundaries (with bounded repair/reopen), runs orchestrator-owned two-tier **verification** (with flake retry and same-agent `verify-fix`), and optionally runs between-cycle run-health **maintenance**
5. Runs a lightweight **update** pass on the **same** agent session (docs, changelog, topics, durable facts — no tests or builds)
6. Commits task-allowed paths + bookkeeping on main (`[git] commit_per_task`), marks the task `done`, writes and verifies the next handover, and repeats until the distinct-task budget or queue completes

Task implementation and bookkeeping content live in **Markdown prompt files** and **agent behavior**; deterministic Python code owns verification, path-breach enforcement, per-task git commits, task status transitions, handover advancement, and recovery/maintenance bounds.

---

## Adoption flow

The recommended user path is **install → init → launch** (with `bootstrap`, `analyze-complexity`, and `upgrade` for existing or multi-phase repos):

```
┌──────────────────────────────────────────────────────────────────┐
│ INSTALL                                                          │
│   install.ps1 / install.sh  OR  pip / pipx / git one-liner      │
│   + CURSOR_API_KEY in .env                                       │
├──────────────────────────────────────────────────────────────────┤
│ INIT (once per repo; idempotent)                                 │
│   cyclopsctl init [--profile NAME] [--yes]                       │
│   → cyclopsctl.toml, policy workflow files, .cyclopsctl/project  │
│     .json (layout v2), native tasks, synced handover             │
├──────────────────────────────────────────────────────────────────┤
│ UPGRADE (existing repos on layout v1 / older templates)          │
│   cyclopsctl upgrade --check   # preview (exit 0 or 2)           │
│   cyclopsctl upgrade [--yes]   # deterministic zero-LLM apply    │
├──────────────────────────────────────────────────────────────────┤
│ BOOTSTRAP / ANALYZE (explicit PRD parse or score-only)           │
│   cyclopsctl bootstrap --from-prd prd.md [--with-workflow]       │
│   cyclopsctl analyze-complexity [--tag phase-N]                  │
├──────────────────────────────────────────────────────────────────┤
│ LAUNCH / DESK / RUN                                              │
│   cyclopsctl         (Windows bare argv → Pipeline Desk TUI;     │
│                       elsewhere → interactive launch)            │
│   cyclopsctl launch  (preflight, upgrade/PRD-change checks → run)│
│   cyclopsctl run --config cyclopsctl.toml --tasks N              │
└──────────────────────────────────────────────────────────────────┘
```

End-to-end smoke validation on fresh and brownfield repos: [`docs/guides/testing-guide.md`](testing-guide.md).

---

## Architectural boundaries

### Cyclopsctl responsibilities

| Does | Does not |
|------|----------|
| **`init` / `upgrade`** scaffold, reference sync, layout versioning (`.cyclopsctl/project.json`) | Rewrite user source outside explicit restore/recovery guards |
| **`bootstrap` / `analyze-complexity`** PRD parse (`modelTier`, `paths`, vagueness warnings) and scoring via Cursor SDK | Run tests or builds during the update phase |
| Native queue CRUD via `cyclopsctl tasks` / `TaskBackend` | Let agents run `git commit` or `tasks set-status` |
| Two-tier orchestrator verification (`targeted` / `full` / `tag_full`), flake retry, `verify-fix`, and between-cycle maintenance | Silently loop on unchanged handovers or dirty-source conflicts |
| Layered context composition (policy `ai-context.md` + matched topics + tag-scoped facts) and end-of-run context review | Dump monolithic architecture docs on every turn |
| 3-tier model routing (`low` / `medium` / `high`), runtime tier escalation, billing/refusal fallback | Auto-enable opt-in PRD capabilities (`--phases`, `--mark-cloud`, `--iterate`) |
| Diagnostic recovery (`[recovery]`), Windows Pipeline Desk (`desk*`), parallel worktree batches (`[parallel]`), phase gates, scored iteration, cloud executor, `audit`, `factory` | Require a second credential for cloud tasks (`CURSOR_API_KEY` only) |

### Agent responsibilities (via prompt files)

**Implementation phase** (`current-handover-prompt.md` or first-run bootstrap prompt):

- Implement and run targeted tests only for the current parent task within declared `paths` and the handover's **Test & Resource Budget**
- Do **not** mark tasks done, run `git commit`, or edit `docs/`, `README.md`, `CHANGELOG.md`, `ai-context.md`, or handover files

**Update phase** (`update-handover-prompt.md`, same agent session):

- Bookkeeping only (no tests or builds): update feature docs and `docs/index.md`, update matching `ai-context/topics/<id>.md` files when warranted, append one `CHANGELOG.md` entry, update `README.md` only for user-facing changes, and append durable facts via `cyclopsctl memory add`
- Do **not** run `cyclopsctl tasks set-status`, `git commit`, or rewrite `current-handover-prompt.md` — cyclopsctl owns status transitions, per-task commits, and handover advancement

---

## Runtime stack

| Component | Role |
|-----------|------|
| **Python 3.10+** | Cyclopsctl language |
| **`cursor-sdk >= 1.5.5`** (`cursor_sdk`) | `Agent.create`, `send`, `wait` (local + cloud), read-only tool allowlists for `audit` |
| **Native task store** | `.cyclopsctl/tasks/` JSON + advisory locks (`tasks/lock.py`) + `cyclopsctl tasks` CLI |
| **`python-dotenv`** | Auto-load `CURSOR_API_KEY` from project-root `.env` (`--no-env` skips) |
| **`rich`** | Live cycle dashboard (`RunDashboardState`, `RichCycleLogger`, parallel panes), launch overview, Pipeline Desk TUI |
| **`tomli`** | Parse `cyclopsctl.toml` on Python < 3.11 |

**Required env:** `CURSOR_API_KEY` (not needed for read-only/local commands like `tasks`, `memory`, `upgrade`, `status`, or `factory`).

---

## Core execution model: one local cycle

One cycle completes one distinct flat parent task (no subtask hierarchy). Cloud tasks branch into `cloud_executor.py`; parallel batches (`[parallel] max_agents = 2|3`) run implementation in isolated git worktrees and keep verification, update, commit, and handover advancement serial on main.

```
┌──────────────────────────────────────────────────────────────────────┐
│ 1. RESOLVE TASK & BASELINE  task_selection.py + task_commit.py       │
│ 2. ROUTE MODEL              routing.py + models.py (tier + escalate) │
│ 3. PRE-AGENT ALIGNMENT      alignment.py (warn / --strict-handover)  │
│ 4. IMPLEMENTATION           session.py + runner.py (fresh Agent)     │
│ 5. PATH-BREACH GUARD        cycle_commit.py + path_repair.py         │
│ 6. VERIFY (ORCHESTRATOR)    cycle_verification.py + verification.py  │
│ 7. UPDATE (SAME SESSION)    update_handover only (bookkeeping only)  │
│ 8. COMMIT & ADVANCE         cycle_commit.py + verify.py + handover   │
│ 9. HEALTH / CONTEXT REVIEW  maintenance.py / context_review.py       │
└──────────────────────────────────────────────────────────────────────┘
```

---

## Python package structure

```
src/cyclopsctl/
├── cli.py                  # Entrypoint: launch, run, init, bootstrap, analyze-complexity,
│                           #   doctor/check, upgrade, tasks, phases, iterate, memory,
│                           #   audit, factory, status, models
├── config.py               # CyclopsctlConfig, TOML + CLI merge, per-tag report resolution
├── profiles.py             # [profile.*] / [routing_profile.*] merge precedence
├── env.py                  # Project-root .env loading (--no-env)
├── init_scaffold.py        # Low-level scaffold helpers and bundled templates
├── project_setup.py        # Idempotent assess-and-setup engine, new-tag pipeline, layout stamp
├── bootstrap.py            # PRD bootstrap pipeline, stack-aware handover sync
├── workflow_gen.py         # PRD/README-aware workflow generation, staleness, reference sync
├── upgrade.py              # .cyclopsctl/project.json metadata, assess, ordered MIGRATIONS
├── upgrade_cli.py          # cyclopsctl upgrade CLI (--check, --yes, --plain)
├── prd_capabilities.py     # Local PRD scan + capability-choices.json (phases/cloud/iteration)
├── capabilities.py         # Pure queue capability inspection (cloud/origin/gates)
├── tasks/                  # Native store, backend, parse/analyze, CLI, locks, paths
│   ├── store.py            # Atomic .cyclopsctl/tasks/tasks.json persistence
│   ├── backend.py          # TaskBackend protocol, factory, cloud brief context prepender
│   ├── native_backend.py   # NativeTaskBackend implementation
│   ├── cli.py              # cyclopsctl tasks list/show/next/set-status/tags/use-tag
│   ├── parse_prd.py        # PRD → tasks (modelTier, paths, warnings, phases, cloud, iteration)
│   ├── analyze.py          # 3-tier complexity analyzer + oversized backfill
│   ├── models.py           # Parse/analyze/replan auto model resolution
│   ├── lock.py             # Advisory file locks (SDK-free import boundary)
│   ├── paths.py            # Path normalization and overlap predicates
│   ├── cloud_fields.py     # Cloud task optional field normalization
│   └── types.py            # NextTaskResult, TaskShowDetail, NextTaskLookup
├── task_selection.py       # handover | sequential | --task-id selection
├── routing.py              # 3-tier ModelRouter, legacy score bands, escalation, fallback
├── models.py               # Cursor.models.list(), presets, grok_advanced, display names
├── prompt.py               # Handover parse/hash, policy filter, layered prompt composition
├── topics.py               # ai-context/topics/*.md loader, topic-index sync, resolve_topics
├── memory.py               # facts.jsonl store, tag-scoped select_facts, dedup, supersedes
├── memory_cli.py           # cyclopsctl memory add/list/topics/migrate
├── memory_migrate.py       # Shared old-form → policy-form ai-context.md conversion
├── context_review.py       # End-of-run mechanical context check and optional Composer review
├── alignment.py            # Pre-agent handover vs selected-task alignment
├── verify.py               # Post-update handover/facts/ai-context verification
├── preflight.py            # API key checks
├── doctor.py               # cyclopsctl doctor diagnostics (incl. context, cloud, project version)
├── launcher.py             # Interactive launch flow, upgrade/PRD-change/auto-analyze hooks
├── loop.py                 # Main run loop (run_cycles), distinct-task budget, orchestration
├── cycle_verification.py   # Two-tier targeted/full verification, flake retry, tag-final gate
├── cycle_commit.py         # Commit baselines, path-breach repair/reopen, local task commit
├── cycle_recovery.py       # Exception recovery, repeated-path-breach escalation, restart context
├── task_commit.py          # Pure plan_task_commit, build-artifact denylist, chunked git add
├── path_repair.py          # Path-breach repair prompt and restore helpers
├── parallel_schedule.py    # Non-overlapping worktree batches, landing, main bookkeeping
├── verification.py         # Two-tier VerificationConfig, resolve_verification_plan, runner
├── maintenance.py          # RunHealthMonitor, verification metrics, dirty-tree snapshot, gate
├── recovery.py             # LoopGuard, diagnostic packet, bounded recovery agent
├── failure_recovery.py     # Desk recoverable-failure restoration (respects run_start_porcelain)
├── failure_report.py       # Internal-error crash bundle writer (.cyclopsctl/logs/internal-error-*)
├── session.py              # CycleSession / RunLoopCycleSession (impl + update/followup)
├── runner.py               # SDK create/send/wait, activity stream, transient retry, watchdog
├── agent_reply.py          # Multi-segment assistant text join + overlap dedup
├── sdk_bridge.py           # Windows managed_sdk_bridge, bridge.log, orphan process sweep
├── bridge_store.py         # Bridge error-code lookup for instant-rejection backoff
├── interrupt.py            # SIGINT controller, RunInterruptedError, early desk stopped write
├── state.py                # Atomic state.json persistence + factory file locks
├── status.py               # cyclopsctl status + active-run/agent-session operator guards
├── history.py              # Tag-scoped .cyclopsctl/run-history.json, --fresh, --resume
├── git_summary.py          # Content-aware worktree digests and per-cycle diff summaries
├── subprocess_util.py      # UTF-8-safe run_text / run_bytes helpers (SDK-free)
├── logging.py              # Structured CycleLogger (JSONL + text, verification tiers)
├── transcript_export.py    # Optional cycle transcript JSON sidecars
├── tui.py                  # Thread-safe DashboardSnapshot Rich live UI + parallel panes
├── console.py              # Windows IDE-terminal detection and new-console isolation
├── budget.py               # [budget] per-phase wall-clock and tool-aware idle deadlines
├── resources.py            # [resources] host-aware build/test/memory caps
├── host.py                 # RAM / CPU detection and memory-headroom wait
├── process_tree.py         # Descendant process snapshot and orphan kill
├── job_object.py           # Windows Job Object memory caps
├── desk.py                 # Pipeline Desk supervisor, unified restart policy, circuit breakers
├── desk_queue.py           # .cyclopsctl/desk/queue.json v1 schema (SDK-free)
├── desk_run.py             # Run-side desk lock, registration, RunOutcomeReport, write-once results
├── desk_session.py         # Strict start-all, skip toggle, stale-code detector, child supervision
├── desk_setup.py           # Windowless tag-setup child (managed_sdk_bridge + new-tag pipeline)
├── desk_tui.py             # Windows Rich Pipeline Desk TUI (keys, upgrade/stale banners)
├── phases/                 # Phase definitions, validation, gate runner/eval, gate/stuck replans
├── phases_cli.py           # cyclopsctl phases status/decide/reopen
├── phase_exit.py           # Exit codes 2–5 phase stop formatting
├── iteration.py            # Scored iteration advance_iteration state machine
├── iteration_config.py     # [iteration] TOML parsing and validation
├── iteration_objectives.py # .cyclopsctl/tasks/objectives.json store
├── iteration_measure.py    # Check/measure command runner and JSON score parser
├── iteration_plan.py       # Pre-planner diffstat, planner prompt, add-only patch apply
├── iteration_tree.py       # Private-index refs/cyclopsctl/best/<tag> commit and restore
├── iteration_cli.py        # cyclopsctl iterate status/stop
├── cloud_executor.py       # Cursor cloud agent preconditions, chunked publish, brief, reattach
├── audit.py                # Read-only multi-agent security audit + optional local scanners
├── factory/                # GitHub issue/PR listener (config, git_repo, github, registry, listen)
├── installer.py            # Global install helpers, PATH remediation, --verify-only
├── version.py              # get_package_version() via importlib.metadata
└── errors.py               # FailureClass, classify_exception, KNOWN_RUN_ERRORS, exit_code_for
```

Entry point: `cyclopsctl = cyclopsctl.cli:main` (`pyproject.toml`).

---

## CLI surface

```bash
cyclopsctl                    # Windows bare argv (initialized TTY): Pipeline Desk; else → launch
cyclopsctl launch             # Preflight, upgrade/PRD-change/auto-analyze checks → run
cyclopsctl init               # Scaffold config + policy workflow + project.json; parse PRD
cyclopsctl upgrade [--check]  # Inspect or apply deterministic layout migrations (v1 → v2)
cyclopsctl bootstrap          # Explicit PRD → parse → analyze → handover sync
cyclopsctl analyze-complexity # Score/tier pending tasks on active tag without re-parsing
cyclopsctl run                # Execute verified implement → verify → update → commit cycles
cyclopsctl doctor | check     # Preflight diagnostics (API, bridge, context, cloud, project version)
cyclopsctl status             # Crash-recovery state + tag-scoped run history summary
cyclopsctl models             # Discovered models + tier/preset mappings
cyclopsctl tasks ...          # Native CRUD: list [status], show <id>, next, set-status, tags, use-tag
cyclopsctl memory ...         # Durable memory & topics: add, list [--task|--tag], topics, migrate
cyclopsctl phases ...         # Phase gates: status, decide, reopen
cyclopsctl iterate ...        # Scored loops: status [--format json], stop [--yes]
cyclopsctl audit              # Read-only security/quality audit (.cyclopsctl/audit/report.md)
cyclopsctl factory ...        # GitHub listener: listen [--once|--interval N], status
```

Config: `cyclopsctl.toml` (auto-discovered at `<project-root>/cyclopsctl.toml`; full schema in `cyclopsctl.toml.example`). CLI flags override profile and base TOML.

### Exit codes (`run` / `launch`)

| Code | Meaning |
|------|---------|
| `0` | Completed requested tasks, queue drained cleanly, or clean `doctor`/`status`/`upgrade --check` |
| `1` | Startup/config/preflight error, cancelled PRD parse, dirty source under `require_clean_start = true`, unrecoverable path breach, failed `git commit`, or `upgrade` failure |
| `2` | Agent/verification/handover failure, budget breach, blocked queue, unscored tasks at startup, gate command error, or `upgrade --check` pending migrations |
| `3` | (Phased) Gate waiting — human decision, skipped tasks, or protected drift |
| `4` | (Phased) Mechanical gate failed |
| `5` | (Phased) Stuck replan disabled or at cap |
| `6` | Cloud task(s) held (`[cloud]` disabled, dirty/unpushed `needsRepo` tree, or only cloud tasks remain) |
| `130` | Interrupted (`Ctrl+C`): local agent closed, or cloud poll detached with remote run active |

---

## Model routing (`routing.py`, `models.py`)

Each task carries a capability tier (`low`, `medium`, `high`) in `tasks.json` and `.cyclopsctl/reports/<tag>/complexity-report.json` (legacy 1–10 `complexityScore` reports and `[[routing.rules]]` remain supported). `_resolve_complexity_report_setting` in `config.py` prefers `.cyclopsctl/reports/<tag>/complexity-report.json` over the default global path whenever it exists.

| Tier | Legacy score | Default model |
|------|--------------|---------------|
| `low` | 1–5 | Composer (`composer_tier`: `standard` or `fast`) |
| `medium` | 6–8 | Grok 4.7 (`grok_tier`: `standard` or `fast`; default `standard`) |
| `high` | 9–10 | `[routing] advanced_model` (`neon`, `opus`, `fable`, or `grok` → `grok_advanced` 500k context) |

Runtime tier escalation (`[routing] escalate_on_failure = true`) promotes a failing/reopened/recovered task by one rung (`low → medium → high`) for the run and resets on completion. Billing fallback disables premium models (`used_premium` covers Neon, Fable, and Opus) and retries on Grok/Composer; content-policy refusals use deterministic cross-provider fallback. See [`docs/runtime/model-routing.md`](../runtime/model-routing.md) and [`docs/runtime/tier-aware-routing.md`](../runtime/tier-aware-routing.md).

---

## Layered context & handover contracts (`prompt.py`, `topics.py`, `memory.py`, `verify.py`)

- **`ai-context.md` (Policy):** Frozen workflow rules, tech stack, conventions, capped `## Start here` (≤30 lines, including ad-hoc chat memory instructions), and auto-synced `<!-- cyclopsctl:topic-index -->`.
- **`ai-context/topics/<id>.md` (Scoped Topics):** Frontmatter (`id`, `description`, `paths`, `tags`); `resolve_topics` attaches top matching topic bodies per task within `[memory]` char caps.
- **`.cyclopsctl/memory/facts.jsonl` (Durable Facts):** Append-only project and runtime facts with `source_tag` scoping, deduplication, and `--supersedes` retirement.
- **`current-handover-prompt.md`:** Single active `# Task ID: <n>` with declared `paths`, `## Attached topics`, and `## Test & Resource Budget`; rewritten and verified by cyclopsctl after every cycle (fail-closed if unchanged).
- **`update-handover-prompt.md`:** Fixed bookkeeping template sent unchanged on the same agent session (plus `## Topics for this task` ids).

---

## Testing approach

### Unit and integration tests

```bash
python -m pytest
```

Over 90 test modules under `tests/` cover config, profiles, init, upgrade, bootstrap, project setup, workflow generation, prompt/policy/topics/memory/context review, verification/maintenance, routing/models, session/runner/loop/recovery, parallel worktrees, phase gates, scored iteration, cloud executor, Pipeline Desk (including import-boundary guards), UTF-8 subprocess AST checks, security audit, and factory listener. Tests inject hooks (`get_next_task_fn`, `session_factory`, `router`, `cycle_logger`, fake git/SDK runners) for deterministic execution without live API calls; `tests/conftest.py` sets `CYCLOPSCTL_NO_DESK=1` and stubs `loop.run_verification_command`.

### User-facing doc checks

`tests/test_readme_docs.py` asserts README scenario sections (`install` → `init` → `launch`), advanced CLI coverage, testing-guide link, resolved license, and technical-brief module map completeness.

### Fresh-repo & brownfield manual smoke

[`docs/guides/testing-guide.md`](testing-guide.md) — checklist for `install` → `init` → `bootstrap` → `doctor` → optional live `run` in fresh and existing repositories.

---

## Design invariants

1. **Native task store is the source of truth** — `state.json` and `run-history.json` reconcile against `tasks.json` on startup; agents use `cyclopsctl tasks` CLI only.
2. **Orchestrator owns the hard edges** — verification, path-breach enforcement, per-task `git commit`, `tasks set-status`, and handover generation live in deterministic Python code.
3. **Lean, layered context** — policy-only `ai-context.md`, on-demand topics, and tag-scoped facts.
4. **SDK-free import boundary** — `desk*`, `upgrade.py`, `subprocess_util.py`, and `tasks/lock.py` must never import `cursor_sdk`, `loop`, `runner`, `session`, or `sdk_bridge` at module load.
5. **Fail closed, recover within caps** — never loop silently on unchanged handovers or dirty trees; bound retries, restarts, recovery agents, and maintenance passes strictly.

Full original spec: `docs/archive/prd.md`. Module-level documentation index: `docs/index.md`. User-facing overview: `README.md`.
