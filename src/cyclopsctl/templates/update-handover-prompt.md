# Update Handover Instructions

The **implementation work for this cycle is finished**. Do not write more feature code. **Do not re-run the test suite in this phase** — it already ran once at the end of implementation; the update phase is bookkeeping only.

This prompt runs only in the **update phase** (same agent session after implementation).

**Project root for all `cyclopsctl tasks` commands:** use the path from `## Environment` in `current-handover-prompt.md` (`--project-root <path>`). Use **CLI only**.

## 1. Mark current task done

```bash
cyclopsctl tasks set-status --id=<current-task-id> --status=done --project-root <project-root>
```

## 2. Documentation and project memory

Create feature-based documentation for what was implemented and update `docs/index.md`.

Append durable facts with `cyclopsctl memory add`. Facts live in `.cyclopsctl/memory/facts.jsonl`, not in `ai-context.md`; do not add filler facts when nothing new was learned.

```bash
cyclopsctl memory add --text "<durable fact>" --tag <area> --task-id <current-task-id> --project-root <project-root>
```

- Add at most a few facts (new modules, patterns, gotchas).
- Use tag `always` only for facts every task needs.
- Never edit Rules (DO NOT UPDATE), Implementation Phase Rules, or Update Phase Rules.

## 3. Leave the handover to cyclopsctl

Do not rewrite `current-handover-prompt.md`. After this phase, cyclopsctl writes the next handover from `cyclopsctl tasks next` (lowest pending task whose dependencies are done, or `# Task ID: 0` when the queue is empty).

## 4. Final checks

- [ ] `cyclopsctl tasks set-status` succeeded
- [ ] `docs/index.md` updated
- [ ] New facts, if any, were appended with `cyclopsctl memory add`
- [ ] `current-handover-prompt.md` was not rewritten
- [ ] The test suite was **not** re-run in this phase (it ran once during implementation)
