# PRD: Task context

Build order step **1**. It waits for nothing. The factory phases come after it, because every factory job is a `cyclopsctl run`, and this phase is what makes each task's prompt small. The order is the Build order list in `docs/index.md`.

## Overview

Cyclopsctl keeps two kinds of project memory, and it attaches them to a task before the implementation agent starts.

- **Policy** is the short rule file, `ai-context.md`. Every implementation agent receives it.
- **Topics** are small files under `ai-context/topics/`. Cyclopsctl picks the ones whose paths overlap the task, stores those ids on the task, and inlines those files once.
- **Facts** stay in `.cyclopsctl/memory/facts.jsonl`. Cyclopsctl still inlines a capped subset, ranked for that task.

A model does not pick the files. The run loop does, from the task record and the topic frontmatter. The task stores the ids. The prompt receives the bodies once. The handover, the task details, and the update message do not receive a second copy.

The update step of the same cycle is what keeps the files true. It is part of the documentation step, not a later phase. After the run, cyclopsctl checks the files. It starts a review agent only when that check has something to fix, or when a finished task had no update step.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. It does not depend on an unfinished phase. Parallel worktrees, cloud tasks, and iteration are already in the tree; this phase threads the same prompts. Implement it with `cyclopsctl launch --prd docs/prd-context.md` on a new tag.

## Problem

Checked against the code and this repo's files while writing this.

What the implementation prompt is today (`compose_agent_prompt` in `src/cyclopsctl/prompt.py`, called from `_agent_prompt` in `loop.py`):

```text
# AI Context
<entire ai-context.md, except ## Project Memory>

# Project Facts
<up to 12 facts, 6000 characters>

---
<current-handover-prompt.md>
```

`ai-context.md` in this repo is 27,419 characters and 223 lines. Stripping `## Project Memory` still leaves about 24,200 characters, roughly 6,000 tokens, on every implementation turn and on every later turn of that session. About 16,700 of those characters are `## Architecture & Data Model` and `## Where Things Live`. `docs/index.md` is 54,584 characters and is already left out of the prompt. The two headings are a second copy of that map.

The generated template (`src/cyclopsctl/templates/workflow-ai-context.md`) is 5,315 characters and 71 lines. New projects are fine. The file grows because the update instructions say to edit it only by adding, and `verify_ai_context_after_update` fails the cycle when a file of 80 lines or more shrinks by 40% or more. Doctor speaks up at 60,000 characters. The hard cut is 100,000. None of those fire on this file.

Facts are already capped: 243 facts, 94,538 bytes on disk, 12 facts and 6,000 characters in the prompt. Zero facts use the tag `always`. 49 are runtime facts. `select_facts` has no stopwords. A token is any run of three letters or digits, so "task", "the", and "run" match widely. A runtime fact from an old task can ride that overlap into a new task.

Other prompt paths, and what they attach today:

| Prompt | Session | Attaches `ai-context.md` |
|---|---|---|
| Implementation, including the iteration block appended to the body | New agent | Yes, once |
| Update (`update-handover-prompt.md`) | Same agent | No |
| Verify-fix | Same agent | No |
| Fact nudge | Same agent | No |
| Parallel worktree implementation | New agent per task | Yes, once, from the main checkout's file |
| Parallel update on main (`_run_parallel_main_update`) | New agent. The worktree session is already closed | No |
| Cloud `build_brief` | New remote agent | No |
| Parse, analyze, gate replan, stuck replan, iteration planner | Own agents | No |
| Path repair, clean-main | Own agents | No |

`create_local_agent` does not pass `setting_sources`. Cursor rules in `.cursor/rules/` are for IDE chats. A future SDK default that loads those rules into the run agent would put the phase rules in the window twice, because `agent-workflow.mdc` repeats them and is `alwaysApply: true`.

`plan_task_commit` treats `ai-context.md`, `CHANGELOG.md`, `README.md`, and anything under `docs/` as bookkeeping. A file under `ai-context/topics/` is a path breach today. The update agent cannot maintain topics until that allowlist includes them.

## Goals

- Cyclopsctl writes `topics` on the task: the ids it will inline. `tasks show` prints them. The handover names them. The bodies are not stored on the task and are not written into the handover file.
- The implementation prompt contains the policy once, each attached topic body once, and the fact block once.
- A follow-up on that same agent (update, verify-fix, fact nudge) does not contain those bodies again.
- A new agent that has to do the task or to maintain memory (parallel update, cloud brief) receives the same three blocks once, because it never saw the implementation prompt.
- Parse, analyze, replan, the iteration planner, path repair, and clean-main receive none of the three.
- The update step edits a topic when this task made a sentence false, and adds facts for gotchas that are not already in an attached topic. It does not paste docs into a topic, and it does not grow `ai-context.md` with a module map.
- Every run prints a context-review line. A review agent runs only for the cases in End of run. Its failure does not change the run's exit code.
- After the operator runs the migrate command, this repo's injected policy is under 8,000 characters, without the architecture table or the where-things-live table, and without a topic that is those tables moved sideways.
- A project that has not been migrated receives the policy block it receives today.

## Non-goals

- A model call whose job is to choose topics. Path overlap is the chooser.
- Embeddings, Mem0, Letta, Graphiti, or any new service or Python dependency. Topic frontmatter is a few `key: value` lines, parsed in cyclopsctl.
- Loading `.cursor/rules` or `AGENTS.md` into a run agent.
- Copying `docs/index.md`, a PRD, or a feature doc into a topic or a fact.
- One topic per task, or a topic that lists every module.
- Putting topic bodies in `tasks.json`, in the handover file, or in the task's `details`.
- Attaching topics to parse, analyze, replan, the iteration planner, path repair, or clean-main.
- A new `run` exit code. A broken review logs the error and the run's exit code stays what the cycles produced.
- Deleting fact lines. A replacement points at the old id. The line stays.
- Changing model routing, phase gates, or the cloud executor's lifecycle.
- Trimming the policy by cutting the middle of the rules. An over-budget policy is warned about and still sent, up to the existing 100,000-character safety cut.
- Changing what an existing project's agents receive before that project has been migrated. See Rollout safety.
- An implementation task that edits this repo's `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/`.

## Rollout safety

This phase changes the prompt every run agent receives, and it is built by a run of the orchestrator it changes. The install is editable, so the files on disk are the live code. Four rules keep the phase from breaking the run that builds it and the projects that already use cyclopsctl.

**A running process keeps the code it started with.** A `cyclopsctl run` process imports its modules once. A task late in this phase is still checked by the functions that process loaded before the first task. A change to `verify_ai_context_after_update` therefore does not apply until the next process. Nothing in this phase may depend on an earlier task of this same phase being live.

**No agent in this phase rewrites this repo's own policy.** The current check fails a cycle when `ai-context.md` loses 40% of its lines, and deleting the two map tables loses more than that. An agent task that did the deletion would fail its own cycle under the old check that is still in memory. It would also be an implementation agent editing a file the implementation rules forbid. The deletion is a command, `cyclopsctl memory migrate`, that this phase builds and the operator runs once after the phase is finished. See This repo.

**Tasks edit templates, not this repo's generated copies.** `update-handover-prompt.md` at the repo root is a handover file. The run guards it and never stages it. `.cursor/rules/` is gitignored. A task that edited either would have its edit restored away or left out of the commit. Tasks edit the files under `src/cyclopsctl/templates/` and the staleness rule in `workflow_gen.py`. The operator runs `cyclopsctl init --refresh-workflow` after the phase, outside any run.

**An existing project keeps today's prompt until it is migrated.** The allowlist in What is inside the policy applies only to a file in policy form. A file in the old form is injected whole, exactly as today. A project that never runs the migration loses no sentence from its prompt.

`create_local_agent` gains `setting_sources`, default `None`. `None` leaves the argument out of the SDK call, which is today's call. Every existing caller that does not pass it is unchanged.

## Terms

- **Policy:** the allowlisted part of `ai-context.md`. Phase rules, handover rules, tech stack, conventions, a short start-here list, and the generated topic index.
- **Topic:** one file, `ai-context/topics/<id>.md`. It describes one stable area. Its frontmatter names the paths that area owns.
- **Attached topics:** the ids stored on the task for this selection. At most two, and at most 8,000 characters together.
- **Fact:** one JSON line in `.cyclopsctl/memory/facts.jsonl`. Facts are gotchas and decisions that do not belong in a topic. They are not a changelog and not a module map.
- **Same session:** the implementation agent is still open. Update, verify-fix, and the fact nudge are messages on that agent. The bodies are already in its history.
- **New session:** a new `Agent.create`. Parallel main update and the cloud agent are new sessions. They need their own single copy.

## One copy

These rules are the whole injection contract. A change that breaks one of them is wrong even if the tests for a single prompt still pass.

1. Topic bodies are read from disk at compose time from the ids stored on the task. They are not copied into the task, the handover, the fact log, or `ai-context.md`.
2. The on-disk handover gains a short **Attached topics** section: the ids, then the sentence "These files are already in the prompt above this handover. Do not open them during implementation." An empty selection says "No topic file matched this task." The section does not contain a topic sentence.
3. `compose_agent_prompt` is the only function that inserts policy, topic bodies, and facts. Callers pass the task id and whether this session has already received them.
4. Same-session follow-ups pass `attach_ai_context=False` and do not call `compose_agent_prompt` in a way that inserts the three blocks again. The update message may name the ids. It must not include a body.
5. A new session whose job is implementation or memory maintenance passes `attach_ai_context=True` for that task only. Parallel update is this case. It is a new session, so the flag is true once. It is not "update, therefore false".
6. Agents that plan, repair a path, or clean the checkout do not call `compose_agent_prompt`.
7. The cloud brief is a different composer with the same contents: policy, that task's topic bodies, facts, then the brief that `build_brief` already builds. The brief tells the remote agent not to open `ai-context.md` or the topic files. The local loop does not also send an implementation prompt for that cloud task.
8. A parallel batch attaches each member's own ids. A member does not receive the union of the batch.
9. The iteration block stays inside the handover body, under the separator. It does not repeat a topic.
10. The run loop's agents are created with `setting_sources=[]`, so project rules are not added on top of the policy. `create_local_agent` gains the parameter and passes it to `LocalAgentOptions`. The installed `cursor-sdk` 0.1.6 has that field, and the Python SDK's default already loads no project, user, or team settings, so the empty list changes nothing today. It is there so a later SDK default cannot start loading `.cursor/rules`. Do not also paste `.cursor/rules` into the prompt. `docs/archive/prd-audit.md` adds the `tools` parameter to the same function. This phase does not.

### Prompt shape

Implementation, and any other new session that is allowed a copy:

```text
# AI Context

<allowlisted policy, including the generated topic index>

# Attached topics

## Topic: desk

<desk body, frontmatter removed>

## Topic: phases

<phases body, frontmatter removed>

# Project Facts

<facts for this task>

---

<handover or brief body>
```

Omit `# Attached topics` when the id list is empty. Omit `# Project Facts` when no fact is selected. The order is fixed: policy, topics, facts, separator, body. Policy is the stable prefix. The task-specific parts come after it.

### Same-session update

The update message is the update handover plus this block, filled with the ids stored on the task. No bodies.

```text
## Topics for this task

desk, phases

The implementation prompt already included these files.
- Edit `ai-context/topics/<id>.md` only to fix a sentence this task made false.
- Create at most one new topic, and only for a stable area no current topic's paths cover.
- A topic is not a copy of the doc you just wrote. One line may name the doc path.
- Add a fact only for a gotcha that is not already a sentence in an attached topic.
- Do not edit the topic index in `ai-context.md`. Cyclopsctl rewrites it after this step.
- Do not edit Rules (DO NOT UPDATE), Implementation Phase Rules, or Update Phase Rules.
```

When the id list is empty, the block says no topic was attached, and the agent may create at most one. The fact and doc instructions already in the update handover stay. This block is part of step 1 (documentation and project memory), not a new step after the changelog.

### Who receives what

| Prompt | Session | Policy | Topic bodies | Facts |
|---|---|---|---|---|
| Implementation | New | Once | That task's ids, once | Once |
| Update, verify-fix, fact nudge | Same | No | No. Update names the ids | No |
| Parallel worktree implementation | New, per member | Once | That member's ids, once | Once, from main |
| Parallel update on main | New | Once | That task's ids, once | Once |
| Cloud brief | New remote | Once | That task's ids, once | Once |
| End-of-run review | New, only when End of run says so | No | Only a file the check named | No |
| Parse, analyze, replan, iteration planner, path repair, clean-main | Own | No | No | No |

The fact nudge stays a request for facts or `NONE`. It does not mention topics. The update step just ran on that session and already had the topic job.

## Files

```text
ai-context.md                 # policy. Cyclopsctl rewrites only the index block
ai-context/topics/<id>.md     # one area each
.cyclopsctl/memory/facts.jsonl
```

There is no `ai-context/index.md`. A second index file would either be skipped or injected beside the policy. The index lives inside `ai-context.md` between these markers, one line per topic, generated from frontmatter:

```text
<!-- cyclopsctl:topic-index -->
- `desk` — Desk queue and the Windows TUI. Paths: `src/cyclopsctl/desk.py`, `src/cyclopsctl/desk_tui.py`
<!-- /cyclopsctl:topic-index -->
```

Cyclopsctl rewrites that block after the update step and again after a review that edits a topic. Agents do not edit the block. A hand edit there is overwritten. When the markers are missing and the file is in policy form, cyclopsctl inserts the block after `## Conventions`, or at the end of the file when that heading is missing. A file in the old form is not written. A project with no `ai-context.md` gets no file created for the index.

### Topic file

```text
---
id: desk
description: Desk queue and the Windows TUI
paths: src/cyclopsctl/desk.py, src/cyclopsctl/desk_tui.py
tags: desk, tui
---

Sentences an agent needs before editing those paths. Not a file listing.
```

The parser accepts that shape and nothing richer. No nested YAML, no multi-line values, no new dependency. `id` matches `^[a-z0-9]+(?:-[a-z0-9]+)*$` and matches the filename stem. `description` is one line, at most 160 characters. `paths` is a comma-separated list of at least one relative path, forward slashes, no `..`, not absolute. `tags` is an optional comma-separated list of the same id pattern. Any other key, a missing `id`, a missing `description`, or a missing `paths` makes the file invalid.

An invalid topic is not attached. Doctor names it. The rest of the topics still attach.

A topic body that exceeds `topic_max_chars` (default 4,000, frontmatter included) is not inlined. The prompt does not get a truncated middle. Doctor names the file. The review agent is the thing that shortens it.

### What is inside the policy

`ai-context.md` is in **policy form** when it contains a `## Start here` heading. New projects are generated in that form. `cyclopsctl memory migrate` puts an existing file into it.

A file in the **old form** has no `## Start here`. It is injected as it is today: the whole file, minus `## Project Memory`, under the 100,000-character cut. The shrink check for it stays the whole-file check of today. Topics that exist on disk still attach, after the policy. Doctor says once that the file is in the old form and names the migrate command. This is what keeps a project with its own headings from silently losing them.

A project with no `ai-context.md` gets no policy block, as today. Topics and facts still attach.

For a file in policy form, injection keeps these headings, wherever they sit in the file, plus the intro before the first heading, plus the topic-index block:

- `## Rules (DO NOT UPDATE)`
- `## Cyclopsctl prompt selection (read this first)` when present
- `## Implementation Phase Rules`
- `## Update Phase Rules`
- `## Handover Files`
- `## Tech Stack`
- `## Conventions`
- `## Start here`

`## Start here` is capped at 30 lines in the prompt. Extra lines are omitted and doctor names the heading. It is the short pointer list: handover, `docs/index.md`, topics, facts, config. It is not a module table.

These headings are never injected, in any position:

- `## Architecture & Data Model`
- `## Where Things Live`
- `## Project Memory`

Any other `##` heading is not injected. Doctor lists it and says to move it to a topic or delete it.

`## Project Memory` is still stripped before the allowlist runs, and the one-time import into facts stays for a project whose facts file does not exist yet.

The 100,000-character safety cut applies to the allowlisted text only. Topic bodies are not part of that cut. They are dropped whole when over `topic_max_chars`, or dropped from the end of the ranked list when the task's topic budget is full.

## Attaching ids to the task

`topics` is an optional list of strings on the task, next to `paths` and `phase`. Missing means this task has not been selected since the field existed. `[]` means it was selected and nothing matched. After a selection the key is always present.

Cyclopsctl is the only writer. `KNOWN_OPTIONAL_FIELDS` may carry `topics` so an old file still loads, and parse removes the key before save. A parse or replan reply that includes `topics` does not keep them. The model does not choose, and the task details do not get a paste of the topic.

### When the ids are written

1. When cyclopsctl renders `current-handover-prompt.md` for a real task, it resolves topics, saves them on that task, and writes the id section into the handover.
2. At the start of the cycle it resolves again. Files may have changed since the handover was written. If the ids changed, it saves them and replaces the handover's **Attached topics** section in place. That write sits after handover alignment and before `handover_at_start` is captured (`loop.py`, the snapshot `guard_handover_files_after_implementation` restores). Alignment still sees the same task id. The guard then treats the topic section as part of the file the agent must not touch. A write after that snapshot would be restored away as if the agent had edited the handover.
3. Compose reads the stored ids. It does not resolve a second time.
4. A parallel member is resolved once, before that member's prompt is built. The on-disk handover is the anchor task's. Each member's in-memory handover names only its own ids.
5. A cloud task is resolved once, before `build_brief`.

Resolve is a pure function of the task and the topic files. Same inputs, same ids.

### How a topic matches

Use `paths_overlap` from `src/cyclopsctl/tasks/paths.py`. Forward slashes. A topic matches when any of its paths overlaps any of the task's paths.

Rank the matches by how many of the task's paths overlap, then by id ascending. Take at most `topics_per_task` (default 2). Stop early when the next body would put the total over `topics_max_chars` (default 8,000). A body already over `topic_max_chars` is skipped and reported, and the next match may fill the slot.

Tags and the description are not a second way in when the task has paths. A tag of `task` must not attach a topic to every task.

When the task has no `paths`, match a topic whose tag appears as a whole token in the title, description, or details, or whose description shares two tokens with that text after the stopword list below. Rank by token score, then id. The same caps apply. This fallback exists so old tasks still get a topic. New tasks get paths from parse, and path overlap is the match that matters.

Log one line, without the bodies:

```text
Attached topics task=12 ids=desk,phases chars=2100+1800 dropped=cloud
```

`dropped` lists ids that matched and did not fit. It is not stored on the task.

## Facts

The store, the caps (12 facts, 6,000 characters), `cyclopsctl memory add`, the nudge, and runtime facts stay. Selection changes.

Rank, then apply the caps:

1. Tag `always`, newest id first, at most 4.
2. `source_task` is this task.
3. `source_task` is a dependency of this task.
4. A tag equals an attached topic id.
5. Token overlap with the title, description, and details.

Stopwords are dropped before the overlap score. The list is this frozenset, and tokens that are only digits:

```text
the, and, for, with, this, that, from, into, when, only, not, are, was,
were, you, your, have, has, had, will, can, all, any, its, per, via, than,
then, also, such, each, other, but, about
```

A fact tagged `auto` or `runtime` competes in steps 2 and 3 only. It does not ride token overlap into an unrelated task. Doctor warns when more than four facts are tagged `always`. The extras stay on disk and are not injected.

A fact whose normalized text is a substring of an attached topic body is not injected. The topic already said it. Normalization stays the one `memory.py` uses today (case, whitespace, trailing punctuation).

### Replacing a fact

`cyclopsctl memory add` gains `--supersedes <id>`, repeatable. The new line stores `"supersedes": [12]`. The old line stays, so the update-phase shrink check still passes. Any id listed in any fact's `supersedes` is never selected. An unknown id is a CLI error and writes nothing.

A fact is not deleted by the review agent either. Replacement is `--supersedes`.

## The cycle

For one local task the sequence is:

1. Cyclopsctl resolves topics, saves `topics` on the task, and makes the handover's id section match.
2. It builds the implementation prompt: policy, those bodies, facts, the handover. One agent, one send.
3. The agent implements. It does not edit `ai-context.md`, `ai-context/topics/`, docs, the handover, or facts. The handover's implementation rules say so, including the topics directory.
4. Cyclopsctl runs verification as it does today. Verify-fix is a follow-up on the same agent and does not reattach.
5. The update message goes to the same agent: the update handover, plus the id block from Same-session update. The agent updates docs and `docs/index.md`, edits a topic only in the cases that block allows, and may run `memory add`.
6. Cyclopsctl rewrites the topic-index block from frontmatter.
7. The existing ai-context checks run. Losing Rules, Implementation Phase Rules, or Update Phase Rules still fails the cycle. For a file in policy form, the 40% shrink check applies to the allowlisted text only, and only when that text was at least 80 lines. Deleting `## Architecture & Data Model`, `## Where Things Live`, or `## Project Memory` does not fail the cycle. Topic files are not under that shrink check.
8. The task commit stages the topic files with the other bookkeeping. See Commits.
9. Cyclopsctl writes the next handover and resolves topics for that next task.

A fact nudge, when it runs, is after step 5 and before step 6, on the same agent, and asks for facts only.

### Update instructions to change

The topic block is inserted by cyclopsctl into the update prompt. The templates still need a standing instruction so a hand-run update does the same work. Change these two together:

- `src/cyclopsctl/templates/update-handover-prompt.md`
- `src/cyclopsctl/templates/workflow-update-handover-prompt.md`

Step 1 stays the documentation step. Add the topic rules there, next to `memory add`. Do not add a second documentation step later in the file.

`workflow_gen.py` treats an `update-handover-prompt.md` that says to edit `ai-context.md` additively, or that never mentions `ai-context/topics/`, as stale. That is a new staleness reason for the update handover only. Do not add a staleness reason for `ai-context.md`. A refresh replaces a stale file from the template, and a project's policy file is hand-maintained.

No task edits the repo-root `update-handover-prompt.md`. After the phase, `cyclopsctl init --refresh-workflow` regenerates it from the changed template, because the new reason marks it stale. The refresh keeps the old file as a `.bak`.

Also change the policy templates so new projects ship a `## Start here` of at most 30 lines and the index markers, and do not ship `## Architecture & Data Model` or `## Where Things Live`:

- `src/cyclopsctl/templates/workflow-ai-context.md`
- `src/cyclopsctl/templates/ai-context.md`

The bundled Cursor rule under `src/cyclopsctl/templates/cursor-rules/cyclopsctl/` currently tells the update phase to edit `ai-context.md` additively and to run `tasks set-status`. Bring that section in line with the update handover: cyclopsctl sets status and commits; the agent updates docs, topics, and facts. The rule stays short. It does not contain topic bodies. No task edits `.cursor/rules/` in this repo. That directory is gitignored. A refresh does not overwrite a rule file that exists, so the operator copies the bundled rule over this repo's copy by hand after the phase.

Parse's prompt gains one line: do not paste project background into `details` when a topic or a doc already holds it, and do not emit `topics`. That line is there so the handover body is not a second copy of a topic.

## End of run

After the last cycle of a `run`, including a run that stops because the queue is empty, cyclopsctl always does the mechanical check and prints one line. `--dry-run` skips it. A run that completed no task skips the agent and prints `context review: no completed tasks`.

The mechanical check:

| Finding | What it means |
|---|---|
| `over-budget` | A topic file is over `topic_max_chars`, or the allowlisted policy is over `policy_max_chars`, or more than four facts are tagged `always` |
| `index` | The index block is missing or differs from the topic files |
| `invalid` | A topic file failed the frontmatter rules |
| `duplicate` | A fact's normalized text is a substring of a topic body, and the fact is not already superseded |
| `no-update` | A task cyclopsctl finished in this run had topics attached and had no update step. Attempt tasks and cloud tasks are this case. A normal local task that ran its update step is not |

When the finding list is empty, the line is `context review: clean` and no agent starts.

When the list is not empty and `[memory] review` is `auto` or `always`, one agent starts. `review = "off"` prints the findings and does not start an agent. `always` with an empty list still does not start an agent. There is nothing for it to do, and an empty review call is a wasted prompt.

The review prompt contains the findings, and for each `over-budget` or `invalid` topic the text of that file. For `no-update` it contains the task id, title, topic ids, and either the result path (cloud) or the diff stat of that attempt (capped at 40 lines). It does not contain the policy, the fact log, `docs/`, or the source tree. The instructions:

- Fix the findings listed. Reply `NONE` when a listed file is already right.
- Edit only files under `ai-context/topics/`. Replace a fact only with `cyclopsctl memory add --supersedes`.
- Do not edit `ai-context.md`, docs, source, handovers, or the task store.
- Do not create a topic that is a module index or a copy of a doc.

The review agent may change topic files and facts and nothing else. Cyclopsctl enforces that without reading the whole tree:

- Before the agent runs, it remembers the bytes of `ai-context.md`, both handover files, and `.cyclopsctl/tasks/tasks.json`. In a git worktree it also records `git status --porcelain -uall`, and remembers the bytes of each path that listing names, outside `ai-context/topics/`.
- After the agent, it writes back any remembered file whose bytes changed. In a git worktree it takes the listing again. A path outside `ai-context/topics/` that is newly listed is restored with `git checkout -- <path>` when it is tracked, and deleted when it is untracked.
- Outside a git worktree only the remembered files are protected. The prompt is the only guard for the rest.

Then it regenerates the topic index. The agent's edits to topic files and facts are kept. A review that throws, times out, or is cancelled logs the error, runs the same restore, and the run exits with the code the cycles already earned.

A project with no `ai-context.md` and no topic file has nothing to check. The line is `context review: clean`.

The review model is the Composer preset used for scores 1–5. The wall clock is `[memory] review_timeout_seconds` (default 600). It does not consume `--cycles`.

## Commits

`_is_bookkeeping` in `task_commit.py` also returns true for a path matching `ai-context/topics/<id>.md` with a valid id. Those paths are staged with the task commit the way `ai-context.md` is. Any other path under `ai-context/` stays a breach.

Implementation, including a worktree implementation, still must not edit those files. A worktree diff that contains one is a path breach, the same as any other path outside the task's `paths`. Maintenance happens on the main checkout in the update step.

Facts stay under `.cyclopsctl/` and are not committed.

When the review agent changes a topic file and `[git] commit_per_task` is true and a git identity is configured, cyclopsctl makes one commit after the review, message `Review project context`, containing only those topic files. No identity, or `commit_per_task` false, leaves the files in the worktree. The review does not commit anything else. A review that changes nothing does not commit.

## This repo

No task in this phase edits `ai-context.md` on this repo. The phase builds a command, and the operator runs it once after the phase is finished, with no run active:

```text
cyclopsctl memory migrate [--project-root PATH] [--yes]
```

| Case | Result |
|---|---|
| No `ai-context.md` | Exit 1. Write nothing |
| The file already has `## Start here` | Print `Already in policy form.` Exit 0. Write nothing |
| A run or an agent session is active | Exit 1, with the refusal `iteration stop` already uses |
| No terminal and no `--yes` | Exit 1. Write nothing |
| Otherwise | Print the plan, ask `Rewrite ai-context.md? [y/N]` unless `--yes`, then write |

The write, in one `write_atomic`:

- When the facts file does not exist yet, run the existing one-time import of `## Project Memory` first.
- Delete `## Architecture & Data Model`, `## Where Things Live`, and `## Project Memory`, each from its heading to the line before the next `##` heading.
- Insert the `## Start here` section the bundled `workflow-ai-context.md` ships, after `## Conventions`, or at the end when that heading is missing. It points at the handover, `docs/index.md`, `ai-context/topics/`, and `.cyclopsctl/memory/facts.jsonl`.
- Insert the topic-index markers, filled from the topic files that exist.
- Leave every other heading and sentence as it is.

The plan it prints names each deleted heading with its character count, and each remaining `##` heading that is outside the allowlist and will no longer be sent to agents. The command does not create a topic. A topic whose body is the deleted tables is the thing this phase removes. A topic is created later, by an update step, when a real area needs sentences that `docs/` does not already give the next agent.

On this repo, after the command, the allowlisted policy is under 8,000 characters, the rules, the prompt-selection section, the tech stack, and the conventions are unchanged, the module map remains `docs/index.md`, and doctor's context check is quiet on this file.

README's memory paragraph describes topics, the fact cap, and the migrate command in a few lines, in the update step of the task that adds the command. That is user-facing behavior.

## Config

Add the new keys to the existing `[memory]` table. Unknown keys and wrong types fail config load, as they do for the keys already there. `cyclopsctl.toml.example` ships them commented.

```toml
[memory]
nudge = true
nudge_min_complexity = 5
auto_runtime_facts = true
# Allowlisted ai-context.md. Over this, doctor warns. The text is still sent.
policy_max_chars = 8000
# One topic file, frontmatter included. Over this, the file is not inlined.
topic_max_chars = 4000
# How many matching topics a task receives.
topics_per_task = 2
# Sum of the inlined bodies.
topics_max_chars = 8000
# auto starts the review agent only when the mechanical check has findings.
# off prints findings and starts no agent. always is accepted and behaves as auto.
review = "auto"
review_timeout_seconds = 600
```

`policy_max_chars`, `topic_max_chars`, `topics_max_chars`, and `review_timeout_seconds` are integers of at least 1. `topics_per_task` is an integer from 1 to 5. `review` is `auto`, `always`, or `off`.

The old keys `ai_context`, `require_ai_context`, and `ai_context_max_chars` stay. `ai_context_max_chars` remains the 100,000 safety cut on the policy text.

## CLI

Under the existing `cyclopsctl memory` command:

| Command | What it does |
|---|---|
| `memory topics` | Print each topic id, description, paths, and character count. Name invalid files on stderr. Exit 0. |
| `memory topics --task <id>` | Print the ids that a selection would store, and any dropped or skipped ids. Do not write the task. |
| `memory add --supersedes <id>` | Append a fact that hides `<id>` from selection. |
| `memory migrate` | Put an old-form `ai-context.md` into policy form. See This repo. |

`memory list` and `memory list --task` stay. `memory list --task` uses the same rank as the prompt, including the topic-id tag step once `--task` has resolved that task's stored topics. It does not resolve from scratch and then disagree with the prompt. When the task has no stored topics yet, it resolves, prints, and does not save.

`tasks show` prints `topics: desk, phases` when the list is non-empty, in the plain view, the same way it prints paths. The JSON record includes the array. `tasks list` does not gain a column.

## Doctor

The existing ai-context size note stays for the 100,000-character cut. Add one informational check, `context`, that passes and lists:

- an `ai-context.md` in the old form, with the line `Run cyclopsctl memory migrate to send the short policy instead of the whole file.`
- allowlisted policy over `policy_max_chars`
- a topic over `topic_max_chars`, invalid, or sharing an id
- an index block that does not match the files
- a heading in `ai-context.md` that is not injected
- more than four `always` facts

A clean tree prints nothing for this check. Doctor does not start an agent and does not edit files.

## Tests

Pytest, with a fake agent where a prompt is asserted and no live model. The injection tests build the prompt string and assert on it.

- For a file with `## Start here`, allowlisted headings are in the implementation prompt. `## Architecture & Data Model`, `## Where Things Live`, `## Project Memory`, and an unknown `##` heading are not.
- For a file without `## Start here`, the implementation prompt's policy block is byte-for-byte what `compose_agent_prompt` produced before this phase, including an unknown `##` heading, and the file is not written by the index step.
- A project with no `ai-context.md` composes a prompt with no policy block and creates no file.
- `memory migrate` on a copy of the old template deletes the three headings, adds `## Start here` and the markers, and keeps an unknown heading's text in the file. A second run writes nothing. No terminal and no `--yes` writes nothing.
- `create_local_agent` called without `setting_sources` issues the same SDK call as before this phase. Called with `[]`, `LocalAgentOptions` receives the empty list.
- The staleness rule flags an update handover that says to edit `ai-context.md` additively. It adds no reason for `ai-context.md`.
- The review restore, in a temporary git repo, puts back a tracked source file the fake agent edited, deletes an untracked file it created outside `ai-context/topics/`, and does not read a file that neither listing names.
- A matching topic body appears once. The handover file does not contain a distinctive sentence from that body. The task JSON stores the id and not the body.
- A third path match is dropped. A file over `topic_max_chars` is named and is not in the prompt. The next matching file can still fill a slot.
- A task with `paths` does not pick up a topic that only shares a tag.
- The same-session update, verify-fix, and fact-nudge strings do not contain the topic body. The update string contains the id.
- Parallel main update is built with `attach_ai_context=True` for that task, and the body appears once in that new session's prompt.
- A worktree member's prompt contains its own topic and not its partner's.
- The cloud brief contains the body once and tells the agent not to open the file. Parse, replan, the iteration planner, path repair, and clean-main prompts contain no topic body.
- A runtime fact whose `source_task` is a different, non-dependency task is not selected. A fact listed in `supersedes` is not selected. The word "task" alone scores no overlap.
- A fact that repeats an attached topic sentence is not injected.
- Parse output that includes `topics` is stored without the key.
- In a policy-form file, deleting `## Where Things Live` does not raise `AiContextVerificationError`. Deleting `## Implementation Phase Rules` does. In an old-form file the shrink check behaves as it did before this phase.
- A changed `ai-context/topics/desk.md` is bookkeeping, not a breach. `ai-context/notes.md` is a breach.
- The review agent is not created when the check is clean. When it is created, a fake edit outside `ai-context/topics/` is restored, and a topic edit is kept.
- `memory topics --task` does not write `tasks.json`.

## Acceptance

On a fresh temporary project the first implementation prompt is the policy, no topic section, and whatever facts exist. After a topic file whose path overlaps the task, the next selection stores the id, the handover names it, and the prompt contains the body once.

`python -m pytest` passes, and a run on this repo before the migration composes the same policy block it composed before this phase.

Manual, once, after the phase is finished and with no run active: `cyclopsctl init --refresh-workflow`, copy the bundled Cursor rule over `.cursor/rules/cyclopsctl/agent-workflow.mdc`, then `cyclopsctl memory migrate`. On this repo the implementation prompt then no longer contains the module table or the where-things-live table, the allowlisted policy is under 8,000 characters, and `docs/index.md` is still the map. Commit the two changed files by hand.

A local cycle that changes a sentence the attached topic states ends with that topic file updated or with a fact, from the update step, and with the index block matching the files. A cycle that changes nothing in the topic leaves the topic file alone and still passes.

A run that only completes an attempt task or a cloud task, and that leaves an over-budget topic or a `no-update` finding, starts one review agent. A run whose check is clean starts none. Either way the process exit code is the one the cycles produced.
