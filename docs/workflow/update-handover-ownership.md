# Update phase: cyclopsctl owns status and commits

Update-phase agents must not change task status or create git commits. Cyclopsctl marks the task `done` after its per-task commit step (when `[git] commit_per_task` is enabled) and is the only component that should run `git commit` for that workflow.

## Prompt sources

The same policy appears in every shipped update handover template:

| Path | Role |
|------|------|
| `update-handover-prompt.md` | Live file on the cyclopsctl repo and brownfield projects |
| `src/cyclopsctl/templates/update-handover-prompt.md` | Short template copied at init |
| `src/cyclopsctl/templates/workflow-update-handover-prompt.md` | PRD-aware generation (`{{PROJECT_ROOT}}`, `{{TEST_CMD}}`) |
| `src/cyclopsctl/templates/cursor-rules/cyclopsctl/agent-workflow.mdc` | IDE rule (`alwaysApply`); update phase matches the templates above (docs, topics, facts; no `set-status`) |

Each template includes **Cyclopsctl owns status and commits**: do not run `cyclopsctl tasks set-status` or `git commit`. Step 1 also documents topic editing beside `memory add` (`ai-context/topics/<id>.md`, at most one new topic, no topic index edits in `ai-context.md`) so hand-run updates match cyclopsctl’s `## Topics for this task` block (`update-phase-topics.md`). Final checks confirm the agent did not run those commands.

## Implementation-phase prompt

`src/cyclopsctl/templates/workflow-ai-context.md` adds a **DO NOT** line for `git commit` under Implementation Phase Rules. Update Phase Rules in that template no longer tell the agent to mark the task done manually; they defer to `update-handover-prompt.md` and forbid `set-status` / commit.

## Staleness (brownfield refresh)

`workflow_gen.update_prompt_tells_agent_set_status()` treats an update prompt as **stale** when it still **instructs** the agent to run `cyclopsctl tasks set-status` (for example a ````bash` example without a prohibition on the same line). Lines that only forbid set-status (including checklist lines with markdown emphasis) are not stale.

A fresh update prompt must include the **Cyclopsctl owns status and commits** heading. Older prompts that told agents to run `set-status` are refreshed via `init --refresh-workflow`.

Post–topic-index templates also flag prompts that still say **edit `ai-context.md` additively** or that omit any mention of **`ai-context/topics/`** (facts belong in `cyclopsctl memory add`; topic bodies live under `ai-context/topics/`). Those checks apply only to `update-handover-prompt.md`, not to hand-maintained `ai-context.md`. See `workflow-refresh.md`.

## Tests

| File | Coverage |
|------|----------|
| `tests/test_update_prompt_ownership.py` | All three update templates forbid `set-status` / `git commit`; generated ai-context forbids commit in implementation rules |
| `tests/test_workflow_gen.py` | Staleness and refresh against the new ownership section |

## Related

- `workflow/prompt-handover.md` — handover read and hashing only (agents do not edit `update-handover-prompt.md`)
- `workflow/workflow-refresh.md` — selective regeneration when prompts are stale
- `setup/git-parallel-config.md` — `[git] commit_per_task` (commit behavior wired in a later phase)