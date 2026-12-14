# Cyclopsctl: Grok Build Task Orchestrator

[![GitHub](https://img.shields.io/badge/GitHub-OlaProeis%2FCyclopsctl-blue?logo=github)](https://github.com/OlaProeis/Cyclopsctl)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Built with Grok Build](https://img.shields.io/badge/Built%20with-Grok%20Build-000000?logo=cursor&logoColor=white)](https://cursor.com)
[![cursor-sdk](https://img.shields.io/badge/Powered%20by-cursor--sdk-5b5bd6)](https://pypi.org/project/cursor-sdk/)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)](#prerequisites)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](https://github.com/OlaProeis/Cyclopsctl/pulls)
[![AI-generated](https://img.shields.io/badge/Code-100%25%20AI--generated-purple)](#)

**Run Grok Build (formerly Cursor) agents in structured, self-healing cycles from your terminal. Implement, verify, update, commit, repeat.**

Cyclopsctl is a Python CLI that drives [Grok Build](https://cursor.com) agents end-to-end from a product requirements doc (`prd.md`). You write a PRD, run `cyclopsctl init` to build a native task queue with dependency tracking and model-tier sizing, then run `cyclopsctl launch` (or the Windows Pipeline Desk) to execute verified cycles until the queue drains.

![Cyclopsctl orchestration architecture](docs/images/workflow-overview.jpg)

Each cycle handles one task with strict separation of responsibilities:

- **Fresh agent** implements the task and runs targeted tests inside host-aware CPU/RAM caps.
- **Orchestrator** enforces path boundaries, runs two-tier verification (with flake retry and bounded same-agent fixes), commits task-allowed paths, marks the task done, and writes + verifies the next handover.
- **Same agent session** handles lightweight bookkeeping (docs, changelog, scoped topics, durable facts) with no test runs.
- **Fail closed** on stuck handovers, dirty-source conflicts, or unrecoverable failures — while self-healing transient SDK drops, bridge crashes, reopen loops, and chronic suite regressions automatically.

![Live dashboard during a cyclopsctl run](assets/screenshot.png)

> During a parallel local batch (`[parallel] max_agents = 2` or `3`), the Rich dashboard splits into one column per active worktree task while keeping verification, update, and commit serial on `main`.
>
> The codebase is 100% AI-generated (Python, docs, and config), built with the same [AI-assisted workflow](https://github.com/OlaProeis/Ferrite/blob/master/docs/ai-workflow/ai-development-workflow.md) used for [Ferrite](https://github.com/OlaProeis/Ferrite).

---

## Quick start

Requires **Python 3.10+** and a `CURSOR_API_KEY`.

### 1. Install

**From GitHub (no clone needed):**

```bash
pip install "cyclopsctl @ git+https://github.com/OlaProeis/Cyclopsctl.git"
```

Pin a release tag by appending `@v0.2.0` (or the latest release tag).

**Or use the install scripts after cloning:**

```bash
# Windows
.\install.ps1

# macOS / Linux
./install.sh
```

Verify the install and set your API key:

```bash
cyclopsctl --version
```

Copy `.env.example` to `.env` in your target project and set `CURSOR_API_KEY`. Cyclopsctl loads `.env` automatically from the project root (pass `--no-env` to skip).

### 2. New project

Write a `prd.md` in your repo (see [`prd.example.md`](prd.example.md) — `init` copies this annotated example into your project), then run:

```bash
cyclopsctl init      # scaffold config + workflow files, parse PRD, assign tiers, write handover #1
cyclopsctl launch    # preflight checks, interactive confirmation, start cycles
```

### 3. Existing project

```bash
cd /path/to/your-project
cyclopsctl init      # idempotent: repairs missing files and catches up safely
cyclopsctl launch    # resumes pending tasks, or offers a new phase tag if prd.md changed
```

If an existing repository is on an older cyclopsctl layout (for example legacy `ai-context.md` or outdated workflow templates), run `cyclopsctl upgrade --check` to preview and `cyclopsctl upgrade` to migrate safely with `.bak` backups.

---

## How a cycle works

![Inside one cycle — Implement, Verify, Update, Commit](docs/images/cycle-detail.jpg)

### From PRD to task queue

`cyclopsctl init` (or `cyclopsctl bootstrap`) parses `prd.md` into `.cyclopsctl/tasks/tasks.json`, assigns each task a capability tier (`low`, `medium`, `high`), declared `paths`, dependencies, and test strategy, and writes the first `current-handover-prompt.md`.

- **Parse vagueness warnings:** Ambiguous PRD requirements print to `stderr` one at a time with concrete suggestions, **Leave it as written**, or **Cancel the parse**. Picking an answer patches that sentence in the PRD and its derived tasks; `--yes` or non-interactive `stdin` keeps them as written and logs them under `.cyclopsctl/tasks/parse-warnings/`.
- **Opt-in PRD capabilities:** A plain PRD produces a single local queue. Phase gates (`--phases`), cloud check tasks (`--mark-cloud`), and scored iteration loops (`--iterate`) only activate when the PRD uses those patterns and you explicitly opt in (default: no; `--yes` does not auto-enable them).

### Inside each local cycle

1. **Implement (Fresh Grok Build Agent):** Cyclopsctl marks the task `in-progress`, captures a per-task git baseline, routes the model by tier, and composes a focused prompt (`current-handover-prompt.md` + policy `ai-context.md` + matched topics + relevant facts). The agent implements the task and runs targeted tests only.
   - **Path-breach guard:** Edits must stay within the task's `paths` (plus lockfiles owned by a listed manifest — e.g. a listed `Cargo.toml` allows the repo-root `Cargo.lock`). Any other edited path gets one same-agent repair pass before verification (move the change back in scope, or reopen the done dependency that owns that file). Introduced paths left behind are restored cleanly; repeated restores escalate to `[recovery]`. All attempts log to `.cyclopsctl/logs/path-repair.jsonl`. See [`docs/tasks/path-breach-repair.md`](docs/tasks/path-breach-repair.md).
2. **Verify (Orchestrator-owned):** With `[verification] run_by = "orchestrator"` and `mode = "targeted"` (defaults), cyclopsctl auto-maps task and diff paths to a targeted test command (`pytest`, `cargo test`, `go test`, `jest`/`vitest`), skips subprocesses on docs-only changes, and runs the **full** suite every `full_every_n_cycles` (default `5`) and once before a tag closes green (`full_on_tag_complete = true`).
   - Ordinary non-zero failures trigger one immediate **flake retry** (`verify-cycle-N-flake.log`); if that passes, the fix agent is skipped and a flaky runtime fact is recorded.
   - Persistent failures go back to the **same agent** as a bounded `verify-fix` follow-up (`max_fix_attempts = 1`), skipping re-runs when the fix turn made no worktree changes.
3. **Update (Same Agent Session):** Receives `update-handover-prompt.md` only. Bookkeeping only (no tests or builds): updates feature docs and `docs/index.md`, updates scoped topic files when needed, appends one `CHANGELOG.md` entry, updates `README.md` only for user-facing changes, and records durable facts via `cyclopsctl memory add`. If the update phase hits its budget or drops, cyclopsctl finishes bookkeeping itself rather than wasting the completed implementation.
4. **Commit & Advance (Orchestrator-owned):** When `[git] commit_per_task = true` (default), cyclopsctl stages and commits the task's allowed paths plus bookkeeping files (agents never run `git commit`), marks the task `done`, writes the next `current-handover-prompt.md` from `tasks next`, and verifies that both Task ID and content changed (fail-closed). Missing git identity, empty diffs, or a continued red suite under `on_failure = "continue"` finish without failing on commit.

### Parallel local execution

Set `[parallel] max_agents = 2` or `3` in `cyclopsctl.toml` to run batches of **non-overlapping** tasks concurrently: implementation agents work in isolated git worktrees, while verification, update, per-task commits, and handover advancement stay strictly serial on the main checkout.

---

## Layered memory & context architecture

![Layered memory and context architecture](docs/images/memory-context-architecture.jpg)

Long multi-phase projects fail when a monolithic context file bloats every prompt. Cyclopsctl uses a three-layer context system (Layout v2) so every implementation prompt stays lean and task-specific:

| Layer | File(s) | How it works |
|-------|---------|--------------|
| **1. Policy** | `ai-context.md` | Contains frozen workflow rules, tech stack, conventions, a capped `## Start here` block (max 30 lines), and an auto-synced `<!-- cyclopsctl:topic-index -->` map. Whole-repo architecture dumps are no longer injected on every turn. |
| **2. Scoped Topics** | `ai-context/topics/*.md` | Small markdown files with `id`, `description`, `paths`, and `tags` frontmatter. Cyclopsctl matches them against the current task's paths/tags and inlines only the top relevant topics (default `topics_per_task = 2`, capped by `topic_max_chars` and `topics_max_chars`). |
| **3. Durable Facts** | `.cyclopsctl/memory/facts.jsonl` | Append-only project and runtime facts. Update agents record gotchas with `cyclopsctl memory add --task-id N --text "…"` (and retire stale facts via `--supersedes <id>`). Cyclopsctl automatically records runtime facts (budget breaches, bridge drops, flakes, fallbacks) and sends a short post-update **fact nudge** on `medium`/`high` tasks when none were added. |

At the end of a run, `[memory] review = "auto"` runs a mechanical context check (and invokes a review agent only when findings exist) to keep topics and facts tidy. Older projects using a monolithic `ai-context.md` continue working seamlessly and can convert in one step via `cyclopsctl upgrade` or `cyclopsctl memory migrate`.

Guides: [`docs/workflow/ai-context-policy.md`](docs/workflow/ai-context-policy.md), [`docs/workflow/topic-files.md`](docs/workflow/topic-files.md), [`docs/workflow/memory-automation.md`](docs/workflow/memory-automation.md).

---

## 3-tier model routing & runtime escalation

Each parsed task carries a capability tier (`low`, `medium`, `high`) stored on the task and in `.cyclopsctl/reports/<tag>/complexity-report.json` (legacy 1–10 complexity scores remain supported for older queues and custom `[[routing.rules]]`):

| Tier | Legacy score | Default model |
|------|--------------|---------------|
| **`low`** | 1–5 | Composer (`composer_tier`: `standard` or `fast`) |
| **`medium`** | 6–8 | Grok 4.7 (`grok_tier`: `standard` or `fast`; default `standard`) |
| **`high`** | 9–10 | `[routing] advanced_model` (`neon`, `fable`, `opus`, or `grok` → `grok_advanced` 500k context; bare package default without `[routing]` is Fable, `cyclopsctl init` writes `advanced_model = "neon"`, falls back cleanly if disabled or unavailable) |

- **Runtime tier escalation (`escalate_on_failure = true`):** If a task fails verification, gets reopened on a path breach, or restarts from diagnostic recovery, cyclopsctl automatically promotes that task's minimum tier by one rung (`low → medium → high`) for the remainder of the run and resets on completion.
- **Cross-provider refusal fallback:** If a provider refuses a prompt on content policy, cyclopsctl retries on a deterministic fallback chain across providers without requiring config edits.
- **Overrides & presets:** Override via `[routing.tiers]`, `[[routing.rules]]`, named `[profile.*]` presets, CLI flags (`--composer-tier`, `--grok-tier`, `--no-fable`, `--no-opus`), or `cyclopsctl launch` prompts. Inspect available models with `cyclopsctl models`.

Guides: [`docs/runtime/tier-aware-routing.md`](docs/runtime/tier-aware-routing.md), [`docs/runtime/model-routing.md`](docs/runtime/model-routing.md), [`docs/runtime/runtime-tier-escalation.md`](docs/runtime/runtime-tier-escalation.md).

---

## Reliability, self-healing & resource caps

Cyclopsctl is engineered for unattended, multi-hour builds on real repositories:

- **Per-phase budgets & tool-aware idle detection (`[budget]`):** Defaults to 120 min implementation, 20 min update, 30 min idle. Open tool calls (long `cargo test` or build steps) never count as idle; only the wall-clock deadline bounds them.
- **Host-aware resource caps (`[resources]`):** Exports `CARGO_BUILD_JOBS`, `RUST_TEST_THREADS`, `MAKEFLAGS`, `CMAKE_BUILD_PARALLEL_LEVEL`, `GOFLAGS`, `PYTEST_XDIST_AUTO_NUM_WORKERS`, and `NODE_OPTIONS` derived from machine CPUs/RAM (never exceeding `.cargo/config.toml` `[build] jobs`). On Windows (≥ 8 GB RAM), wraps the entire bridge → agent → child process tree in a **Job Object** capped at 65% of physical RAM (50% per-process cap) so runaway linkers cannot starve the host.
- **Bridge crash & orphan recovery (Windows):** Automatically manages `cursor-sdk-bridge` with budget-aware RPC timeouts and hidden consoles (`CREATE_NO_WINDOW`). If the bridge dies under memory pressure, cyclopsctl kills orphaned descendant build trees (`cargo`, `rustc`, `link.exe`, `node`), waits for RAM headroom, resumes with a work-in-progress note, and halts cleanly after 2 deaths in one cycle.
- **Diagnostic recovery agent (`[recovery]`, on by default):** Automatically invokes a bounded repair agent on reopen loops, repeated path-breach restores, recoverable exits (`1`, `2`, `5`), and failed mechanical phase gates (`4`). Can diagnose and resolve, widen task paths, retry on a fallback model, or halt cleanly with an incident report. Human gates (`3`), cloud holds (`6`), and Ctrl+C (`130`) are never auto-recovered.
- **Between-cycle run-health maintenance (`[maintenance]`, on by default):** Monitors verification telemetry across cycles and triggers a bounded maintenance pass (outside your `--tasks` budget) when the suite stays persistently red, degrades sharply in runtime, or hits chronic flakes.
- **Dirty-tree & crash safeguards:** Optional `[git] require_clean_start = true` (default `false`) refuses to launch on dirty tracked source files; unhandled orchestrator exceptions write a crash bundle to `.cyclopsctl/logs/internal-error-*.txt`; `state.json` + `run-history.json` always reconcile against `tasks.json` as the single source of truth on `--resume`.
- **Console isolation (Windows):** `cyclopsctl launch` detects IDE terminals (Grok Build / VS Code) and opens the run in its own console window (`--console auto`) so an editor reload cannot freeze an overnight build.
- **Durable logs (`.cyclopsctl/logs/`):** `cycles.jsonl`, `cyclopsctl.log`, `bridge.log`, `path-repair.jsonl`, `failure-recovery.jsonl`, and per-cycle `verify-cycle-N*.log` files survive terminal scrollback loss.

Guides: [`docs/runtime/orchestrator-verification.md`](docs/runtime/orchestrator-verification.md), [`docs/runtime/resource-caps.md`](docs/runtime/resource-caps.md), [`docs/tasks/recovery-loop-wiring.md`](docs/tasks/recovery-loop-wiring.md), [`docs/runtime/maintenance-loop-wiring.md`](docs/runtime/maintenance-loop-wiring.md).

---

## Project layout versioning & `cyclopsctl upgrade`

Managed repositories record `.cyclopsctl/project.json` (`layoutVersion`, installed `cyclopsctlVersion`, and `appliedMigrations`). New `cyclopsctl init` runs stamp Layout v2 automatically; existing v1 repos are detected without breaking runs.

```bash
cyclopsctl upgrade --check   # read-only plan; exits 0 (clean) or 2 (upgrades pending)
cyclopsctl upgrade           # interactive apply with .bak backups (or --yes in scripts)
```

Ordered, deterministic, zero-LLM migrations in `cyclopsctl upgrade`:

1. `reference-files-sync` — sync `prd.example.md`, `.cursor/rules/cyclopsctl/agent-workflow.mdc`, and `.cursor/skills/cyclopsctl/SKILL.md`.
2. `workflow-refresh` — refresh stale `update-handover-prompt.md` and `ai-context.md` rules blocks (preserving custom files and writing `.bak` backups).
3. `ai-context-policy-migrate` — import legacy `## Project Memory` into `facts.jsonl` and convert `ai-context.md` to policy form.
4. `topic-index-sync` — rebuild the `<!-- cyclopsctl:topic-index -->` block from `ai-context/topics/*.md`.

Pending upgrades surface automatically in `cyclopsctl doctor` (**Project version**), interactive `cyclopsctl launch` (bypass with `--no-upgrade-prompt`), and the Windows Pipeline Desk banner. See [`docs/cli/upgrade-cli.md`](docs/cli/upgrade-cli.md).

---

## Pipeline desk (Windows)

On Windows, bare `cyclopsctl` (no subcommand) opens the **Pipeline Desk** TUI to queue and supervise multiple PRD/phase runs from one screen, including when no PRD has been parsed yet. A folder with no `cyclopsctl.toml` asks once, then writes the init files without creating a task queue or parsing a PRD:

- **Controls:** Up/Down/`j` navigate · `Space` multi-select · `a` add PRD/phase row · `d` delete row · `s` strict sequential start-all · `g` start selected · `k` skip/restore row · `x` stop active run · `R` reload desk code when idle · `q` quit.
- **Strict sequential gating:** `s` refuses to skip past a `stopped` or `needs_operator` row until you resume (`g`) or explicitly skip (`k`).
- **Auto-restart with circuit breakers:** Recovers transient infrastructure/native crashes and recoverable path-breach exits with persisted restart counters, backoff, identical-fingerprint breakers, native-crash `--plain` fallback, and restart-context tier promotion.
- **Opt-out:** Set `CYCLOPSCTL_NO_DESK=1`, `[desk] auto_start = false`, pass `--dry-run`, or run non-interactively / on macOS or Linux.

Guide: [`docs/runtime/pipeline-desk.md`](docs/runtime/pipeline-desk.md).

---

## Scored iteration, research & Lean 4 loops

![Scored iteration and research loop](docs/images/iteration-loop.jpg)

When a PRD defines a measurable objective (benchmarks, parameter sweeps, scientific conjectures, or formal proofs) and you opt in with `--iterate` (default: off; `--yes` does not auto-enable it), cyclopsctl runs scaffold tasks through normal verified cycles, then switches into a measure → evaluate → plan loop until a stop rule triggers (`attempts`, `failures`, `target`, `budget`, `plateau`, `deadline`, or `planner`):

- **Multi-stage measure pipeline & noise controls:** Runs `check` → optional fast `screen` → `measure`. With `confirm_runs > 1`, candidate winners are re-measured and scored by their **median** (`samples`) before promotion, while losing attempts pay for only one run. Require a real gain with `min_delta`, and bound paid evaluations with measure JSON `cost` + `max_cost` (`budget` stop).
- **Winning ref without moving `HEAD`:** Strict improvements commit `refs/cyclopsctl/best/<tag>` from a private index (`HEAD` stays untouched). Losses, ties, or invalid attempts automatically restore `best.tree` (Ctrl+C leaves the worktree as-is).
- **Anti-cheat guards & persistent lab artifacts:** `protected_paths` verifies immutable oracles, tests, or theorem statements against `best.tree` / `baseline_tree` before any command executes. `preserve_paths` keeps notebooks, counterexamples, and telemetry on disk across reverts without polluting winning snapshots or planner code diffstats.
- **Validity constraints, hypotheses & stagnation pivots:** Measure JSON can return `valid` and `constraints` booleans so invalid attempts still feed structured `parts` diagnostics into `.cyclopsctl/logs/iteration-ledger.jsonl` without ever promoting to `best`. Planners track `hypothesis` and `strategy` (`exploit` / `explore` / `falsify` / `formalize`), inject a mandatory stagnation pivot once `plateau_streak >= pivot_after`, support `domain = "default" | "research" | "lean"`, and allow independent `check_timeout_seconds` / `screen_timeout_seconds`.
- **First-class Lean 4 verification (`cyclopsctl lean`):** No `CURSOR_API_KEY` required. `cyclopsctl lean check` runs `lake build`, a static cheat scanner (`axiom`, `@[extern`, `implemented_by`, `unsafe`, `opaque`, `native_decide`, `sorry`/`admit`), and a `#print axioms` kernel audit (allowing only `propext`, `Classical.choice`, `Quot.sound`). `cyclopsctl lean measure` outputs `{score, valid, constraints, parts}` JSON for smooth `sorry` burn-down loops, and `cyclopsctl doctor` checks the Lean toolchain automatically when a `lakefile` is present.

```bash
cyclopsctl iterate status [--format json]   # objective, caps, streaks, cost, validity, winning ref
cyclopsctl iterate stop [--yes]             # halt loop safely and restore best.tree
cyclopsctl lean check [--format plain|json] # lake build + static cheat scan + kernel axiom audit
cyclopsctl lean measure                     # progress JSON for iteration measure commands
```

Guides: [`docs/tasks/iteration.md`](docs/tasks/iteration.md), [`docs/setup/iteration-config.md`](docs/setup/iteration-config.md), [`docs/cli/lean-cli.md`](docs/cli/lean-cli.md).

---

## Advanced workflows

### Multi-phase tags & phase gates

- **Multi-phase builds:** Keep each PRD focused. Start phase 2 with `cyclopsctl launch --prd prd-phase2.md` to parse into a fresh tag while preserving earlier tags and reports. Manage tags with `cyclopsctl tasks tags` and `cyclopsctl tasks use-tag <name>`.
- **Phase gates (`--phases`):** Writes `.cyclopsctl/tasks/phases.json` (`G0`, `G1`, …). Gates can run a `mechanical` check command, pause for a `"human": true` decision, or trigger a gate/stuck replan agent. Control gates with `cyclopsctl phases status | decide | reopen` (exit codes `3`–`5`). Guide: [`docs/tasks/phase-gates.md`](docs/tasks/phase-gates.md).

### Cloud tasks

Tasks marked **`executor: "cloud"`** represent checks a local checkout cannot perform (e.g., browser walk-throughs or clean Ubuntu installs). When **`[cloud] enabled = true`** in `cyclopsctl.toml` (set automatically on `--mark-cloud` or answering yes at parse), cyclopsctl runs them on a Grok Build-hosted cloud agent instead of a local implement → update cycle:

- Billed as standard Grok Build **usage** on your existing `CURSOR_API_KEY` (no second credential).
- Before a `needsRepo` cloud task starts, cyclopsctl commits and pushes project files to GitHub `origin` (keeping `.cyclopsctl/` and `.env` uncommitted). Private repos must grant access to the Grok Build GitHub app.
- Results write to `.cyclopsctl/cloud/results/` (or the task's `resultPath`), skipping local update and `[verification]`. Ctrl+C during polling leaves the remote run active so the next run reattaches.
- When cloud tasks block completion (`[cloud]` disabled, dirty `needsRepo` tree, or only cloud tasks left), cyclopsctl stops with **exit code `6`** and prints each held check. Guides: [`docs/tasks/cloud-cycle.md`](docs/tasks/cloud-cycle.md), [`docs/tasks/cloud-held-exit.md`](docs/tasks/cloud-held-exit.md).

### Security audit (`cyclopsctl audit`)

Runs a **read-only** multi-agent security and quality review (requires `cursor-sdk >= 1.5.5`), combining optional local scanners (`trivy`, `osv-scanner`, `gitleaks` when installed on `PATH`) with worker and merge agents to write `.cyclopsctl/audit/report.md` and `findings.json` for human triage. Supports `--dry-run`, `--no-scanners`, `--max-slices N`, and `--yes`. Guide: [`docs/cli/audit-cli.md`](docs/cli/audit-cli.md).

### GitHub factory listener (`cyclopsctl factory`)

Polls GitHub issues and pull requests via the local `gh` CLI into `.cyclopsctl/factory/registry.json` (`cyclopsctl factory listen [--once] [--interval N]` and `cyclopsctl factory status [--format json]`), with baseline snapshotting, self-filtering, and lock-safe event logging — no webhooks or `CURSOR_API_KEY` required. Guide: [`docs/cli/factory-listen.md`](docs/cli/factory-listen.md).

---

## Prerequisites

- **Python 3.10+**
- **`CURSOR_API_KEY`** — in project-root `.env` or environment (`--no-env` skips `.env`)
- **`cursor-sdk >= 1.5.5`** — installed automatically (`>= 1.5.5` provides read-only tool allowlists for `cyclopsctl audit`)
- **Git** — recommended for per-task commits, path-breach baselines, and parallel worktrees
- **Windows:** `managed_sdk_bridge` is bootstrapped automatically for all SDK commands, preventing Python 3.11 pipe/blocking crashes

---

## CLI reference

### Commands

| Command | Description |
|---------|-------------|
| `cyclopsctl` | **Windows (no args):** Pipeline Desk (asks to initialize a new folder; does not parse a PRD); **otherwise:** interactive `launch` |
| `cyclopsctl init` | Scaffold `cyclopsctl.toml`, workflow files, `.gitignore`, `.cyclopsctl/project.json`; parse `prd.md` |
| `cyclopsctl launch` | Preflight + Rich menu, upgrade/PRD-change checks, spawn `run` |
| `cyclopsctl run` | Execute verified implement → verify → update → commit cycles directly |
| `cyclopsctl bootstrap` | Explicit PRD → parse → analyze → sync handover pipeline |
| `cyclopsctl analyze-complexity` | Score/tier pending tasks on the active tag without re-parsing the PRD |
| `cyclopsctl doctor` / `check` | Preflight diagnostics: API key, SDK bridge, queue/handover alignment, **Lean toolchain** (Lake projects only), **Project version**, context/topic caps, reference sync, `[resources]`, cloud checks |
| `cyclopsctl upgrade` | Inspect (`--check`) or apply idempotent project layout migrations to `.cyclopsctl/project.json` |
| `cyclopsctl tasks` | Native queue CRUD: `list [status]`, `show <id>`, `next`, `set-status`, `tags`, `use-tag <name>` |
| `cyclopsctl phases` | Inspect and control phase gates: `status`, `decide --id Gx --decision continue\|stop`, `reopen --id Gx` |
| `cyclopsctl iterate` | Scored-loop control: `status [--format json]`, `stop [--yes]` |
| `cyclopsctl lean` | Lean 4: [`check`](docs/cli/lean-cli.md) `[--format plain\|json]` (build + cheat scan + axioms), [`measure`](docs/cli/lean-cli.md) (progress JSON; no API key) |
| `cyclopsctl memory` | Memory & topics CLI: `add --task-id N --text "…" [--supersedes ID]`, `list`, `topics [--task N]`, `migrate [--yes]` |
| `cyclopsctl audit` | Read-only security/quality audit (optional scanners + worker/merge agents → `.cyclopsctl/audit/report.md`) |
| `cyclopsctl factory` | GitHub listener (`factory listen`, `factory status`) |
| `cyclopsctl status` | Crash-recovery state (`state.json`) and tag-scoped run history summary |
| `cyclopsctl models` | List discovered Grok Build models and tier/preset mappings |

Shared flags across commands: `--project-root PATH`, `--config FILE`, `--no-env`, `--plain`. `cyclopsctl.toml` at `<project-root>` is auto-discovered. `python -m cyclopsctl …` is equivalent to `cyclopsctl …`.

### Key `run` & `launch` flags

| Flag | Scope | Description |
|------|-------|-------------|
| `--tasks N` / `--cycles N` | `run`, `launch` | Number of distinct tasks to complete |
| `--tag NAME` / `--profile NAME` | `run`, `launch` | Select task tag or `[profile.*]` config preset |
| `--composer-tier` / `--grok-tier` / `--no-fable` / `--no-opus` | `run`, `launch` | Override model routing tiers for this run |
| `--resume` / `--fresh` / `--task-id N` / `--task-source handover\|sequential` | `run`, `launch` | Control task selection and resume behavior (`--task-id` / `--task-source` are `run`-only) |
| `--no-recovery` / `--no-maintenance` | `run`, `launch` | Disable diagnostic recovery agent or between-cycle maintenance |
| `--console auto\|new-window\|inherit` | `launch` (Windows) | Isolate run dashboard in its own console window when launched from an IDE terminal |
| `--phases` / `--no-phases`, `--mark-cloud` / `--no-mark-cloud`, `--iterate` / `--no-iterate` | `init`, `bootstrap`, `launch` | Non-interactive PRD capability flags |
| `--no-upgrade-prompt` / `--yes` / `--fix` | `launch` / `doctor` / `init` | Skip launch upgrade prompt, accept confirmations non-interactively, or auto-fix stub `.env` in `doctor` |
| `--dry-run` / `--strict-handover` / `--retry-on off` | `run` (`--strict-handover` also on `launch`) | Plan without running agents, fail on handover drift, or disable transient retries |
| `--verification-run-by orchestrator\|agent\|off`, `--verification-command CMD`, `--verification-timeout-minutes N` | `run` | Override verification ownership, command, or timeout |
| `--implementation-timeout-minutes N`, `--update-timeout-minutes N`, `--idle-timeout-minutes N`, `--test-timeout-minutes N` | `run` | Override per-phase time budgets (`0` disables) |
| `--max-build-jobs N`, `--max-test-threads N`, `--max-memory-gb GB` | `run` | Override host resource caps |

See [`cyclopsctl.toml.example`](cyclopsctl.toml.example) for the complete TOML schema covering `[routing]`, `[profile.*]`, `[tasks]`, `[budget]`, `[resources]`, `[verification]`, `[maintenance]`, `[recovery]`, `[memory]`, `[git]`, `[parallel]`, `[desk]`, `[phases]`, `[iteration]`, `[cloud]`, and `[audit]`.

### Exit codes

| Code | Meaning |
|------|---------|
| `0` | Completed requested cycles, queue drained cleanly, or clean `doctor`/`status`/`upgrade --check` |
| `1` | Startup/config failure, cancelled PRD parse, `upgrade` failure (corrupt metadata, newer layout, or non-TTY cancel), dirty tracked source under `require_clean_start = true`, unrecoverable path breach on pre-existing dirty file, or failed `git commit` |
| `2` | Agent failure, handover verification failure, budget breach, queue blocked with pending tasks, gate command error, or `upgrade --check` pending migrations |
| `3` | (Phased) Gate waiting — human decision, skipped tasks, or protected drift (`cyclopsctl phases decide` / `reopen`) |
| `4` | (Phased) Mechanical gate failed |
| `5` | (Phased) Stuck replan disabled or cap reached |
| `6` | Cloud task(s) held — `[cloud]` disabled, `needsRepo` dirty/unpushed tree, or only cloud tasks remain |
| `130` | Interrupted (`Ctrl+C`): local agent closed, or cloud poll detached with remote run still active |

---

## Handover & workflow files

| File | Owner | Role |
|------|-------|------|
| `current-handover-prompt.md` | Orchestrator | Single active task (`# Task ID: <n>`), declared `paths`, and Test & Resource Budget; rewritten & verified after every cycle |
| `update-handover-prompt.md` | Template / human | Fixed bookkeeping prompt for the update phase (docs, changelog, topics, facts; never runs tests) |
| `ai-context.md` | Policy / human | Frozen rules, conventions, `## Start here`, and auto-synced topic index |
| `ai-context/topics/*.md` | Update agent / human | Path- and tag-scoped subsystem docs selectively inlined per task |
| `.cyclopsctl/memory/facts.jsonl` | Update agent + orchestrator | Durable project and runtime facts injected into implementation prompts |
| `.cyclopsctl/project.json` | Orchestrator (`init` / `upgrade`) | Layout version (`v2`), installed `cyclopsctl` version, and applied migration history |
| `.cursor/skills/cyclopsctl/SKILL.md` | Installed reference | Grok Build agent skill for ad-hoc CLI usage outside orchestrated runs |

---

## Project layout

```text
Cyclopsctl/
├── src/cyclopsctl/            # Python package (CLI, loop, routing, verification, recovery, iteration, lean, desk, upgrade, audit, factory)
├── install.ps1 / install.sh   # Global install scripts
├── docs/                      # Feature-level technical documentation (see docs/index.md)
│   ├── images/                # Architecture diagrams used in this README
│   ├── guides/                # User guides, technical brief, testing guide
│   ├── setup/                 # Install, init, config, bootstrap
│   ├── workflow/              # Handovers, policy ai-context, topics, memory, reference sync
│   ├── tasks/                 # Native queue, PRD parse, commits, recovery, gates, iteration, cloud, upgrade
│   ├── runtime/               # Loop, routing, verification, maintenance, resources, desk, TUI
│   ├── cli/                   # CLI command references
│   └── archive/               # Completed phase PRDs
├── ai-context/topics/         # Scoped subsystem context files for this repo
├── .cursor/skills/cyclopsctl/ # Operator skill copied to target repos on init
├── cyclopsctl.toml.example    # Full annotated configuration reference
└── prd.example.md             # Annotated PRD template copied on init
```

Browse the full documentation index in [`docs/index.md`](docs/index.md) and the module-level architecture overview in [`docs/guides/technical-brief.md`](docs/guides/technical-brief.md).

---

## Development and testing

```bash
pip install -e ".[dev]"
python -m pytest
```

**Windows:** if `pip install -e .` hits `WinError 32` (`cyclopsctl.exe` locked), stop running processes first or invoke `python -m cyclopsctl …`:

```powershell
Get-Process cyclopsctl -ErrorAction SilentlyContinue | Stop-Process -Force
pip install -e .
```

For manual greenfield and brownfield validation walkthroughs, see [`docs/guides/testing-guide.md`](docs/guides/testing-guide.md).

---

## Design philosophy

1. **Orchestrate runs, not plans.** Sequence agent cycles, routing, verification, commits, and recovery; task definitions live in prompts and `.cyclopsctl/tasks/`.
2. **Lean, layered context.** Keep `ai-context.md` small and policy-only; load subsystem topics and durable facts on demand per task.
3. **Orchestrator owns the hard edges.** Verification, path-breach enforcement, git commits, task status transitions, and handover generation belong to deterministic Python code, not agent discipline.
4. **The host sets the limits.** Build parallelism, test threads, and Windows Job Object memory ceilings derive from real machine capacity.
5. **Fail closed, recover smartly.** Never silently loop on an unchanged handover or dirty tree; auto-recover transient drops, flakes, reopen loops, and chronic regressions within strict caps.
6. **The queue is the truth.** `state.json` and `run-history.json` are caches reconciled against `tasks.json` at every startup.

Full original product requirements: [`docs/archive/prd.md`](docs/archive/prd.md).

---

## License

MIT — see [`LICENSE`](LICENSE).
