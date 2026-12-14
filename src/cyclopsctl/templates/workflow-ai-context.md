# {{PROJECT_NAME}} - AI Context

This file is **whole-project** agent memory across all phases and task tags. It is not phase-scoped. Update it additively; never rewrite it for the current phase alone.

## Rules (DO NOT UPDATE)
- **Implementation sessions:** follow **Implementation Phase Rules** below only.
- **Update sessions:** follow **Update Phase Rules** below only when you receive the update handover prompt.
- Only do the task specified; do not start the next task or go over scope.
- **Test policy:** run **only targeted tests** for what you changed (a single test binary, module, or test-name filter), within the handover's **Test & Resource Budget**. The full `{{TEST_CMD}}` is run by cyclopsctl once after the implementation phase — the handover's Test & Resource Budget block says whether you may run it yourself at all. Never run any suite in the update phase. No VMs, containers, e2e/soak/benchmark suites, or background servers unless the task's Test Strategy names them as the deliverable.
- Follow existing code patterns and conventions.
- Use Context7 MCP to fetch library documentation when needed (resolve library ID first, then fetch docs). Task operations use **`cyclopsctl tasks` CLI only**.

## Implementation Phase Rules
When working from **`current-handover-prompt.md`** (the normal case for every cyclopsctl task cycle):

- **DO:** Implement and test only the current parent task described in the handover.
- **DO:** Meet the task Test Strategy within the handover's **Test & Resource Budget** using targeted tests only; follow the handover's rule about the full `{{TEST_CMD}}` (by default cyclopsctl runs it for you). Anything under "Manual Verification" is for a human — skip it.
- **DO:** Use Context7 MCP for up-to-date library documentation when implementing unfamiliar APIs or frameworks.
- **DO NOT:** Read `prd.md` during cyclopsctl cycles — task scope, details, and test strategy are already in this handover.
- **DO NOT:** Mark tasks done or change task status.
- **DO NOT:** Run `git commit` or create commits; cyclopsctl is the only committer for per-task git commits when that feature is enabled.
- **DO NOT:** Run `cyclopsctl tasks next`, rewrite `current-handover-prompt.md`, or edit `ai-context.md`.
- **DO NOT:** Create or update docs in `docs/`, or edit `docs/index.md`.
- **DO NOT:** Edit `README.md` or `CHANGELOG.md` during implementation.
- **DO NOT:** Edit `update-handover-prompt.md`.

Task completion and all documentation updates happen only in the **update phase** (`update-handover-prompt.md`).

## Update Phase Rules
When `update-handover-prompt.md` is provided (after implementation in the same agent session):

- **DO:** Follow every step in `update-handover-prompt.md`.
- **DO:** Update docs and append durable facts with `cyclopsctl memory add --project-root {{PROJECT_ROOT}}`.
- **DO NOT:** Run `cyclopsctl tasks set-status` or `git commit`; cyclopsctl sets task status after the commit step.
- **DO NOT:** Rewrite `current-handover-prompt.md`. Cyclopsctl writes the next handover from `cyclopsctl tasks next` after the update phase.
- **DO NOT:** Store facts in `ai-context.md`. Facts live in `.cyclopsctl/memory/facts.jsonl` via `cyclopsctl memory add`.
- **DO NOT:** Re-run `{{TEST_CMD}}` or any test suite in the update phase.
- **DO:** Use `cyclopsctl tasks` with `--project-root {{PROJECT_ROOT}}` for all task commands (see Environment in the handover).
- **DO:** Document by feature (e.g., `auth-layer.md`), not by task number; update `docs/index.md` when adding documentation.
- **DO:** Append one `CHANGELOG.md` entry for this task (create the file if it is missing). Bug fixes belong there.
- **DO:** Update `README.md` only when this task changes user-facing behavior or information that belongs in the README. Leave it unchanged for bug fixes and internal work.
- **DO NOT:** Re-implement or extend the task you just finished.
- **DO NOT:** Rewrite `ai-context.md` from scratch or treat it as phase-only context.

## Conventions
- **Documentation:** Feature-based names in `docs/` (e.g., `auth-layer.md`), not `task-1.md`. Update `docs/index.md` in the update phase only. Append `CHANGELOG.md` after every task. Update `README.md` only for user-facing or README-worthy changes.
- **Tasks:** `cyclopsctl tasks` CLI only from agents.

<!-- cyclopsctl:topic-index -->
<!-- /cyclopsctl:topic-index -->

## Start here
- Current implementation handover: `current-handover-prompt.md`
- Documentation map: `docs/index.md`
- Topic files: `ai-context/topics/`
- Project facts: `.cyclopsctl/memory/facts.jsonl`
- **Memory system:** Orchestrated runs attach matching topic files and project facts automatically. In ad-hoc chats, read relevant `ai-context/topics/<id>.md` files from the topic index above and check `cyclopsctl memory list` (or `cyclopsctl memory topics`) before editing; record new durable facts with `cyclopsctl memory add` rather than editing `ai-context.md`.

## Handover Files
| File | Who may edit | When |
|------|----------------|------|
| `current-handover-prompt.md` | Cyclopsctl | After the update phase, from `tasks next` |
| `update-handover-prompt.md` | Human / template only | Never edited by agents |
| `ai-context.md` | Update-phase agent only | Only when architecture/conventions change (additive); durable facts go to `cyclopsctl memory add`, not here |

## Tech Stack
{{TECH_STACK}}
