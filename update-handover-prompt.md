# Update Handover Instructions

The **implementation work for this cycle is finished**. Do not write more feature code. **Do not run any tests or builds in this phase** — the full `python -m pytest` is cyclopsctl's job (it already ran after implementation); the update phase is bookkeeping only.

This prompt runs only in the **update phase** (same agent session after implementation). Follow these steps in order.

**Project root for all `cyclopsctl tasks` commands:** `G:\DEV\Cyclopsctl` (`--project-root G:\DEV\Cyclopsctl`).

---

## Cyclopsctl owns status and commits

- **Do not** run `cyclopsctl tasks set-status`. Cyclopsctl marks the task `done` after the commit step.
- **Do not** run `git commit` or otherwise create commits. Cyclopsctl is the only committer for per-task git commits when that feature is enabled.

---

## 1. Documentation and project memory

Create feature-based documentation for what was implemented, then append durable facts. Facts live in `.cyclopsctl/memory/facts.jsonl` (via the CLI), not in `ai-context.md`.

1. Group by **feature**, not task number.
2. Add a doc under `docs/` or `docs/technical/`.
3. **Update `docs/index.md`** with the new entry and a one-line description.
4. **Append facts** with `cyclopsctl memory add` — whole-project memory for **all phases/tags**, not a changelog (the per-task record is `CHANGELOG.md`, next step):
   - Add **at most a few** facts for durable details from this task (new modules, patterns, gotchas, how things connect).
   - Point to `docs/` for long detail — do not copy full doc text into a fact.
   - Use `--tag always` only for facts every later task needs.
   - If nothing new is worth remembering, add no fact.
   - Add a fact only for a gotcha that is not already a sentence in an attached topic.
   - **Never edit:** Rules (DO NOT UPDATE), Implementation Phase Rules, or Update Phase Rules.
5. **Topics** (`ai-context/topics/`):
   - Edit `ai-context/topics/<id>.md` only to fix a sentence this task made false.
   - Create at most one new topic, and only for a stable area no current topic's paths cover.
   - A topic is not a copy of the doc you just wrote. One line may name the doc path.
   - Do not edit the topic index in `ai-context.md`. Cyclopsctl rewrites it after this step.

```bash
cyclopsctl memory add --text "<durable fact>" --tag <area> --task-id <current-task-id> --project-root G:\DEV\Cyclopsctl
```

**Naming:** Good: `feature-name.md`. Bad: `task-1.md`.

---

## 2. Changelog and README

Reader-facing bookkeeping. Still no tests or builds.

### `CHANGELOG.md` — every task

Append one entry for the task you just finished. If `CHANGELOG.md` does not exist, create it at the project root like this (newest entries first):

```markdown
# Changelog

Newest entries first. One entry per completed task.

## Unreleased

### Task <id> — <short title>
- <what changed, including bug fixes, in one or two sentences>
```

Read `# Task ID:` and the task title from `current-handover-prompt.md`. Insert the new `### Task …` block directly under `## Unreleased`. Add that heading when it is missing. Keep the entry to one or two sentences. Bug fixes belong here.

### `README.md` — only when the README would be wrong or incomplete

Update `README.md` only when this task changes something a reader of that file needs:

- a new or changed user-facing feature, command, flag, or workflow
- behavior the README already describes
- information that belongs in the quick start, the command reference, or "how it works"

Leave `README.md` unchanged for bug fixes, internal refactors, tests, and other work that does not change what the README tells the reader. If the README would still be accurate and complete, do not add a line for this task.

---

## 3. Leave the handover to cyclopsctl

Do not rewrite `current-handover-prompt.md` and do not pick the next task id. After this phase, cyclopsctl writes the next handover from `cyclopsctl tasks next` (the lowest pending task whose dependencies are done). An empty queue becomes `# Task ID: 0`.

---

## 4. Final checks

- [ ] You did **not** run `cyclopsctl tasks set-status` or `git commit`
- [ ] `docs/index.md` updated
- [ ] New facts, if any, were appended with `cyclopsctl memory add`
- [ ] `CHANGELOG.md` has an entry for this task
- [ ] `README.md` was updated only if user-facing behavior or README-worthy information changed; otherwise it was left unchanged
- [ ] `current-handover-prompt.md` was not rewritten
- [ ] `python -m pytest` (or any other test/build command) was **not** run in this phase