# Cloud brief context injection

Remote cloud agents are **new sessions**: they never see the local implementation prompt. The markdown written to `.cyclopsctl/cloud/briefs/<tag>/<id>.md` must therefore include the same three preamble blocks as `compose_agent_prompt` uses for a local implementation send, then the task-specific brief `build_brief` already assembled.

## API

| Symbol | Module | Role |
|--------|--------|------|
| `CloudBriefInjection` | `tasks/backend.py` | `ai_context_path`, optional `ai_context_max_chars`, optional `memory` caps |
| `resolve_and_persist_cloud_task_topics` | `tasks/backend.py` | `resolve_topics` for the task paths/title/description/details; `assign_task_topics` before compose |
| `prepend_cloud_brief_context` | `tasks/backend.py` | `compose_agent_prompt(..., attach_ai_context=True)` plus the do-not-open-files sentence |
| `build_brief(..., brief_injection=None)` | `cloud_executor.py` | When set, prepends context after the task body; strips `project_root` again if needed |
| `build_create_kwargs` | `cloud_executor.py` | Passes `setting_sources=[]` on `Agent.create` so `.cursor/rules` are not loaded on top of inlined policy |

`run_cloud_cycle` in `loop.py` passes `CloudBriefInjection` from run config into `execute_cloud_task`, which threads it through `run_cloud_attempt` / `_launch_saved_attempt` and `_read_or_rewrite_brief` when a missing brief file is rebuilt.

The local loop does **not** call `_agent_prompt` for cloud tasks; the brief is the only implementation prompt.

## Prompt shape

When injection is active and `ai-context.md` exists, the sent brief begins with the same order as local implementation (see `docs/workflow/prompt-composition.md`):

1. `# AI Context` — allowlisted policy from `extract_policy`
2. `# Attached topics` — bodies for resolved ids (omitted when none matched)
3. `# Project Facts` — facts selected for this task (omitted when empty)
4. `Do not open \`ai-context.md\` or the topic files; they are already included above.`
5. `---`
6. Existing cloud brief sections (`# <title>`, verification, dependency results, rules, …)

Topic ids are resolved **once** per `build_brief` call with injection (not read from a prior handover). Reattach paths that reuse an on-disk brief file do not re-resolve.

## Callers without injection

`build_brief` without `brief_injection` keeps the pre–task-12 shape (title-first). `tests/test_cloud_executor.py` uses that path.

## Tests

`tests/test_task_backend.py` — full injection with a topic file, mocked `resolve_topics`, parse/replan/iteration prompts without topic bodies, and `setting_sources=[]` on `build_create_kwargs`.