# Cyclopsctl - AI Context

This file is **whole-project** agent memory across all phases and task tags. It is not phase-scoped. Update it additively; never rewrite it for the current phase alone.

## Rules (DO NOT UPDATE)
- **Implementation sessions:** follow **Implementation Phase Rules** below only. Do not apply update-phase work.
- **Update sessions:** follow **Update Phase Rules** below only when you receive the update handover prompt.
- Only do the task specified; do not start the next task or go over scope.
- **Test policy:** run **targeted tests only** for what you changed, within the handover's **Test & Resource Budget**. The full `python -m pytest` is run by cyclopsctl once after your implementation; it sends you the failures to fix. Never run tests in the update phase. No VMs, containers, e2e/soak/benchmark suites, or background servers unless the task's Test Strategy names them as the deliverable.
- Follow existing code patterns and conventions.
- Use Context7 MCP to fetch library documentation when needed (resolve library ID first, then fetch docs). Task queue operations use **`cyclopsctl tasks` CLI only**.

## Cyclopsctl prompt selection (read this first)
The cyclopsctl sends **one implementation body** and **one update body** per cycle. Know which file you received:

| Phase | What the cyclopsctl sends | When |
|-------|---------------------------|------|
| **Implementation** | `current-handover-prompt.md` (+ `ai-context.md` prepended) | **Every normal cycle**, including cycle 1, when the handover file exists with `# Task ID:` |
| **Update** | `update-handover-prompt.md` only (same agent session; no ai-context re-attach) | After implementation completes |
| **Bootstrap only** | `prompts/setup-ai-workflow.md` (configured as `first_prompt`) | Handover missing / no Task ID marker, or human passed `--fresh` |

**Critical — do not confuse bootstrap with task cycles:**
- `prompts/setup-ai-workflow.md` is **greenfield bootstrap only**. It tells the agent to create docs, `ai-context.md`, and handover templates. It is **not** part of normal task execution on this repo.
- If you are implementing a numbered task (`# Task ID: N` in the handover), you received **`current-handover-prompt.md`**, not setup-ai-workflow.
- **Run history does not choose the cycle-1 prompt.** If `current-handover-prompt.md` is ready, cycle 1 uses it even when `.cyclopsctl/run-history.json` says `bootstrap_complete: false`.

**Symptoms of the wrong prompt:** implementation agent edits `docs/`, `docs/index.md`, `ai-context.md`, or handover files instead of `src/` / `tests/`. That usually means setup-ai-workflow was sent by mistake — fix cyclopsctl startup (`docs/runtime/run-history.md`), not agent discipline.

See `docs/runtime/run-history.md`, `docs/runtime/cycle-orchestration.md`, and `docs/workflow/prompt-handover.md`.

## Implementation Phase Rules
When working from **`current-handover-prompt.md`** (the normal case for every cyclopsctl task cycle):

- **DO:** Implement and test only the current parent task described in the handover.
- **DO:** Meet the task Test Strategy within the handover's **Test & Resource Budget** with targeted tests; do not run the full `python -m pytest` — cyclopsctl runs it after you finish. Anything under "Manual Verification" is for a human — skip it.
- **DO NOT:** Read `prd.md` during cyclopsctl cycles — task scope, details, and test strategy are already in this handover.
- **DO NOT:** Mark tasks done or change task status during implementation.
- **DO NOT:** Run `cyclopsctl tasks next`, rewrite `current-handover-prompt.md`, or edit `ai-context.md`.
- **DO NOT:** Create or update docs in `docs/`, or edit `docs/index.md`.
- **DO NOT:** Edit `README.md` or `CHANGELOG.md` during implementation.
- **DO NOT:** Edit `update-handover-prompt.md`.
- **DO NOT:** Split the task into smaller units or expand its scope; implement it as one flat task.
- **DO NOT:** Run bootstrap/setup workflows (`prompts/setup-ai-workflow.md`) — if you see instructions to generate workflow files, you received the wrong prompt; stop and report.

If you receive `prompts/setup-ai-workflow.md` instead of a task handover, that is **bootstrap-only** (missing handover or `--fresh`). Do not treat it as a task cycle on a cyclopsctl-ready repo.

Task completion (`cyclopsctl tasks set-status`) and all documentation updates happen only in the **update phase** (`update-handover-prompt.md`).

## Update Phase Rules
When `update-handover-prompt.md` is provided (after implementation in the same agent session):

- **DO:** Follow every step in `update-handover-prompt.md`.
- **DO:** Mark the current task done, update docs, and append durable facts with `cyclopsctl memory add`.
- **DO:** Append one `CHANGELOG.md` entry for the task just finished (create the file if it is missing). Bug fixes belong there.
- **DO:** Update `README.md` only when this task changes user-facing behavior or information that belongs in the README. Leave it unchanged for bug fixes and internal work.
- **DO NOT:** Rewrite `current-handover-prompt.md`. Cyclopsctl writes the next handover from `cyclopsctl tasks next` after the update phase.
- **DO NOT:** Edit the legacy `## Project Memory` section or add filler "no new project memory" lines. Facts live in `.cyclopsctl/memory/facts.jsonl` and are injected for the current task.
- **DO NOT:** Run `python -m pytest` or any test suite or build in the update phase; cyclopsctl already ran the full suite after implementation.
- **DO NOT:** Rewrite `ai-context.md` from scratch or treat it as phase-only context.
- **DO NOT:** Re-implement or extend the task you just finished.

## Handover Files
| File | Who may edit | When |
|------|----------------|------|
| `current-handover-prompt.md` | Cyclopsctl | After the update phase, from `tasks next` |
| `update-handover-prompt.md` | Human / template only | Never edited by agents |
| `ai-context.md` | Update-phase agent only | Rules and architecture stay here; durable facts go to `.cyclopsctl/memory/facts.jsonl` |

The cyclopsctl **snapshots** `current-handover-prompt.md` before the update phase and **fails the run** if `# Task ID:` and content are unchanged afterward.

In default mode, if an implementation agent edits handover files anyway, the cyclopsctl **restores** them from the cycle-start snapshot before the update phase. With `--strict-handover`, that violation fails the run immediately with `ImplementationHandoverViolationError`.

## Tech Stack
- **Language:** Python 3.10+
- **Agent runtime:** `cursor-sdk` (`cursor_sdk`) — `Agent.create` / `send` / `wait`, local `cwd` = project root
- **Task system:** Native `.cyclopsctl/tasks/` via **`cyclopsctl tasks` CLI**
- **Config:** Environment `CURSOR_API_KEY` (auto-loaded from project-root `.env`); optional `cyclopsctl.toml` for run defaults (copy from `cyclopsctl.toml.example`); `python-dotenv`
- **Handover files:** `current-handover-prompt.md`, `update-handover-prompt.md` (cyclopsctl passthrough only)

## Conventions
- **Modularity:** One feature per file; thin CLI, logic in modules.
- **Errors:** Strict error handling, no silent failures.
- **Documentation:** Feature-based names in `docs/` (e.g. `cli-skeleton.md`), not `task-1.md`. Update `docs/index.md` in the update phase only. Append `CHANGELOG.md` after every task. Update `README.md` only for user-facing or README-worthy changes.
- **Task queue:** Cyclopsctl reads complexity report only; agents use `cyclopsctl tasks` CLI for status/show/list.

<!-- cyclopsctl:topic-index -->
- `analyze-complexity` — Complexity analyzer CLI. Paths: `src/cyclopsctl/tasks/analyze.py`
- `audit` — Audit inventory and plan. Paths: `src/cyclopsctl/audit.py`
- `desk-result-failure` — Desk failure_class fingerprint. Paths: `src/cyclopsctl/desk_run.py`
- `desk-start-all` — Desk start-all idle reload. Paths: `src/cyclopsctl/desk_session.py`
- `doctor-lean-toolchain` — Doctor Lean 4 Lake toolchain check. Paths: `src/cyclopsctl/doctor.py`
- `doctor-project-version` — Doctor layout version check. Paths: `src/cyclopsctl/doctor.py`
- `factory-listen` — Factory listen loop. Paths: `src/cyclopsctl/factory/listen.py`
- `factory-lock` — Factory exclusive locks. Paths: `src/cyclopsctl/state.py`
- `factory-registry` — Factory registry I/O. Paths: `src/cyclopsctl/factory/registry.py`
- `failure-taxonomy` — FailureClass mapping. Paths: `src/cyclopsctl/errors.py`
- `iteration-loop` — Iteration advance loop wiring. Paths: `src/cyclopsctl/iteration.py`
- `iteration-measure` — Iteration measure stage. Paths: `src/cyclopsctl/iteration_measure.py`
- `iteration-parse` — Iteration objective parse. Paths: `src/cyclopsctl/tasks/parse_prd.py`
- `iteration-plan` — Iteration planner hypothesis, pivot, and domain prompt. Paths: `src/cyclopsctl/iteration_plan.py`
- `iteration-tree` — Iteration tree globs and baseline. Paths: `src/cyclopsctl/iteration_tree.py`
- `lean` — Lean 4 Lake check and measure. Paths: `src/cyclopsctl/lean.py`, `src/cyclopsctl/lean_cli.py`
- `maintenance` — Maintenance runner gate. Paths: `src/cyclopsctl/maintenance.py`
- `memory-migrate` — Policy-form migrate helper. Paths: `src/cyclopsctl/memory_migrate.py`
- `model-routing` — Model tier routing. Paths: `src/cyclopsctl/routing.py`
- `recovery` — Bounded run recovery. Paths: `src/cyclopsctl/recovery.py`
- `upgrade` — Project upgrade migrations. Paths: `src/cyclopsctl/upgrade.py`
- `verification-plan` — Verification plan tiers. Paths: `src/cyclopsctl/verification.py`
<!-- /cyclopsctl:topic-index -->

## Start here
- Current implementation handover: `current-handover-prompt.md`
- Documentation map: `docs/index.md`
- Topic files: `ai-context/topics/`
- Project facts: `.cyclopsctl/memory/facts.jsonl`
- **Memory system:** Orchestrated runs attach matching topic files and project facts automatically. In ad-hoc chats, read relevant `ai-context/topics/<id>.md` files from the topic index above and check `cyclopsctl memory list` (or `cyclopsctl memory topics`) before editing; record new durable facts with `cyclopsctl memory add` rather than editing `ai-context.md`.

