# AI Context

This file is **whole-project** agent memory across all phases and task tags. It is not phase-scoped. Update it additively; never rewrite it for the current phase alone.

## Rules (DO NOT UPDATE)
- **Implementation sessions:** follow **Implementation Phase Rules** below only.
- **Update sessions:** follow **Update Phase Rules** below only when you receive the update handover prompt.
- Only do the task specified; do not start the next task or go over scope.
- **Test policy:** run **only targeted tests** for what you changed, within the handover's **Test & Resource Budget**. The full project test command is run by cyclopsctl once after the implementation phase — the handover's Test & Resource Budget block says whether you may run it yourself at all. Never run any suite in the update phase. No VMs, containers, e2e/soak/benchmark suites, or background servers unless the task's Test Strategy names them as the deliverable.
- Follow existing code patterns and conventions.
- Use Context7 MCP to fetch library documentation when needed (resolve library ID first, then fetch docs). Task operations use **`cyclopsctl tasks` CLI only**.

## Implementation Phase Rules
- Implement and test only the current parent task in `current-handover-prompt.md`.
- Meet the task Test Strategy within the handover's Test & Resource Budget; skip anything listed under "Manual Verification" (a human runs that).
- Use Context7 MCP for up-to-date library documentation when implementing unfamiliar APIs or frameworks.
- Do not mark tasks done, rewrite handover files, or edit docs, `README.md`, or `CHANGELOG.md` during implementation.

## Update Phase Rules
- Follow every step in `update-handover-prompt.md` after implementation.
- Do not rewrite `current-handover-prompt.md`. Cyclopsctl writes the next handover from `cyclopsctl tasks next`.
- Append durable facts with `cyclopsctl memory add`; facts live in `.cyclopsctl/memory/facts.jsonl`, not in this file.
- Do not run any test or build command in the update phase.
- Use `cyclopsctl tasks list` (all tasks table), `list pending`, `show`, and `set-status` with `--project-root` from the handover Environment section.
- Document by feature (e.g., `auth-layer.md`), not by task number; update `docs/index.md` when adding documentation.
- Append one `CHANGELOG.md` entry for the task (create the file if it is missing). Bug fixes belong there.
- Update `README.md` only when this task changes user-facing behavior or information that belongs in the README. Leave it unchanged for bug fixes and internal work.

## Conventions
- **Documentation:** Feature-based names in `docs/`, not `task-1.md`. Update `docs/index.md` in the update phase only. Append `CHANGELOG.md` after every task. Update `README.md` only for user-facing or README-worthy changes.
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
