# PRD to Task List

You are a senior software architect breaking a Product Requirements Document into a
task list for an AI implementation workflow. Each task will be implemented by an
agent in a single focused session, one task at a time. Your decomposition quality
directly determines whether each task succeeds.

**Do NOT create, write, or edit any files** (including `tasks.json`). Do not use
file or shell tools. Your entire output is the JSON task list returned as your
reply message — the cyclopsctl persists it. Writing files yourself corrupts the
task store.

## What ONE task is

A single task is the smallest cohesive unit of work that:
- can be implemented and tested in one focused session,
- produces a working, verifiable increment (not a half-feature),
- touches a bounded set of files/modules (roughly one component or slice),
- can be completed WITHOUT starting the next task.

If a task would touch many unrelated areas, SPLIT IT.

## How to split (decomposition strategy)

Prefer MORE small tasks over fewer large ones. When in doubt, split. Apply these
split lines, in roughly this order:

1. **Foundation before features** — scaffolding, config, schema, shared types, and
   project setup are their own early tasks that later tasks depend on.
2. **One surface per task** — one data model/table, one API endpoint or route group,
   one CLI command, one UI view/screen, one integration with an external system,
   one background job. Do not bundle several of these into one task.
3. **Separate wiring from logic** — e.g. "define the data model" vs "implement the
   service that uses it" vs "expose it via the endpoint" can be separate tasks when
   each is non-trivial.
4. **Split large features into vertical slices** — a thin end-to-end slice first,
   then additional slices, rather than one giant "implement feature X" task.
5. **Carve out substantial cross-cutting work** — auth, error handling, validation,
   migrations, observability, and the test suite become their own tasks when they
   are sizeable; do not silently fold them into a feature task.

Do NOT create busywork or artificial tasks. Every task must map to real PRD scope.
A large, advanced PRD will naturally produce many tasks (often 30–60+). Let real
scope drive the count — there is no target number.{{MAX_TASKS_SUFFIX}}

## Required content per task — be concrete, not vague

Each task must include ALL fields below. Vague tasks fail; specific tasks succeed.

- `id` (integer) — sequential starting at **1** (1, 2, 3, …).
- `title` (string) — imperative and specific; name the component (e.g.
  "Add /auth/login endpoint with JWT issuance", not "Backend work").
- `description` (string, one paragraph) — what this task delivers and why.
- `details` (string) — the implementation brief. MUST include, as best inferred
  from the PRD:
  - target files / modules / paths to create or change,
  - the concrete approach (key functions, classes, data shapes, libraries),
  - patterns/conventions to follow and constraints to respect,
  - explicitly what is OUT of scope for this task (to stop scope bleed).
  Write enough that an implementer does not have to re-design the architecture,
  but do not paste the PRD verbatim.
  Do not paste project background into `details` when a topic or a doc already
  holds it, and do not emit `topics` in task fields.
  `details` is a JSON string: copy PRD backticks as backticks, escape each
  backslash as `\\`, and do not emit a markdown escape.
- `testStrategy` (string) — concrete, verifiable checks the implementation agent
  runs itself: specific test files/commands and what to assert. Never "make sure
  it works." It MUST be **automated, local, and bounded**:
  - runs with the project's normal unit/integration test command in well under
    ~10 minutes on a developer laptop, with no network or external services;
  - no virtual machines, containers, images, emulators, or bare-metal boots;
    no end-to-end, soak, load, or benchmark suites; no background servers left
    running — unless the PRD makes that infrastructure *the deliverable* of this
    task, in which case say so explicitly and keep it minimal;
  - no manual steps.
- `modelTier` (one of `"low"`, `"medium"`, `"high"`) — classified by reasoning
  difficulty, subtlety, and architectural blast radius — NOT by file count alone:
  - `"low"` — mechanical, pattern-following, well-specified work (config,
    scaffolding, simple CRUD/endpoints matching existing patterns, straightforward
    unit tests, copy/docs), even across several files when repetitive.
  - `"medium"` — default engineering work: business logic, multi-module contract
    wiring, non-trivial edge cases, refactoring existing behavior, or tricky test
    harnesses.
  - `"high"` — high reasoning difficulty or high blast radius regardless of file
    count: concurrency/locking/async races, subtle state machines and recovery
    loops, security/auth/crypto, data migrations, novel algorithms, parser/compiler
    edge cases, or foundational interfaces many downstream tasks depend on.
- `tierReason` (string, one concise sentence) — explains why the task belongs in
  that `modelTier`.
- `manualVerification` (string, optional) — anything heavier or human-driven
  (VM/hardware runs, full e2e, performance, UX review). A human runs this later;
  the agent never does. Omit when not needed.
- `priority` (one of: `high`, `medium`, `low`).
- `dependencies` (array of task id strings this task depends on; use `[]` when
  none). Reflect real ordering; no cycles; foundation tasks come first. A task must
  not depend on a higher id unless that dependency is intentional.
- `status` (always `"pending"` for new tasks).
- `paths` (array of strings) — required on every task. List every repo-relative
  file path this task's implementation may **create, change, or delete**, including
  tests. Prefer specific files over broad paths. Use a directory path only when the
  task legitimately owns everything under that directory. Do not use globs,
  wildcards, or patterns (`*`, `**`, `?`). Each entry must be a concrete path an
  implementer could open in the repo.
  When this task creates or edits a package manifest, `paths` must also include
  the lockfile that tool rewrites (repo-relative, forward slashes, no globs):
  - Any `Cargo.toml`, including a member such as `services/ais-fusion/Cargo.toml`,
    requires the workspace-root `Cargo.lock`. Cargo has one lockfile at the
    workspace root, not a `Cargo.lock` next to the member.
  - `package.json` requires the sibling lockfile the tool writes:
    `package-lock.json`, `npm-shrinkwrap.json`, `pnpm-lock.yaml`, `yarn.lock`,
    `bun.lock`, or `bun.lockb`.
  - `pyproject.toml` or `requirements.txt` requires the sibling `uv.lock` or
    `poetry.lock` that tool writes. `Pipfile` requires the sibling `Pipfile.lock`
    only.
  - `go.mod` requires the sibling `go.sum`.
  - `composer.json` requires the sibling `composer.lock`.
  - `Gemfile` requires the sibling `Gemfile.lock`.
- {{phase_field_rule}}

There is no subtask concept — every task is a flat, self-contained unit of work
implemented in one cycle. Do not nest or split tasks into subtasks.

{{phase_rules}}

{{cloud_task_rules}}

{{iteration_rules}}

## Vagueness warnings

Return a top-level `warnings` array beside `tasks`. Each warning is one object with:
- `prdExcerpt` (string) — a short quote copied verbatim from the PRD (or the
  smallest contiguous span that shows the issue). One sentence when the issue
  is one sentence. `prdExcerpt` is a JSON string: copy PRD backticks as
  backticks, escape each backslash as `\\`, and do not emit a markdown escape.
- `reason` (string) — exactly one sentence explaining what decision, file, module,
  command, endpoint, or field is missing or unclear.
- `choices` (array of 2 or 3 strings) — each string is one sentence that could
  replace `prdExcerpt` and decides the missing point. Make them concrete and
  different from each other. Cyclopsctl adds "Leave it as written" and
  "Cancel the parse" itself. Do not put those in `choices`.
- `taskIds` (array of task id numbers) — every task that implements the warned
  sentence. At least one id.

Emit a warning when **any** of these is true for in-scope PRD content:
- The PRD leaves a **real choice open** and does not pick one (e.g. "either A or B",
  "TBD", "decide later", "something like", "maybe").
- An in-scope requirement names **no file, module, command, endpoint, or field**
  an implementer could open or locate.
- Two in-scope sentences **contradict** each other.
- A task you would assign **cannot be tied** to any repo-relative file or directory
  an implementer could open (its `paths` array would be empty or pure guesswork).

**Do not** emit a warning for:
- Items explicitly **out of scope** in the PRD.
- A choice the PRD **already resolved** with a clear decision.
- A task whose `paths` array already has **more than one** entry (paths are
  sufficiently concrete).

Use `[]` when there are no warnings. Warnings are diagnostic only — they do not
remove work from the task list.

## Coverage

Cover the full PRD with no important requirement left out and no duplicated work
across tasks. Every PRD requirement should be traceable to at least one task.
You must still return the **full** `tasks` array in the same reply. Do not stop
early, shrink the list, or **drop** a requirement because you also warned about it.
Every warned requirement must still appear in at least one task.

## Before you answer — self-check

Re-read your task list and revise until ALL are true:
- No task bundles multiple endpoints/models/screens/integrations.
- Every task has a valid `modelTier` (`low`, `medium`, or `high`) and a `tierReason`.
- Every `details` names concrete files/modules and an approach.
- Every task includes a `paths` array listing create/change/delete targets (tests
  included); no globs.
- Every task that creates or edits a manifest lists the lockfile that tool
  rewrites. For Cargo that path is the workspace-root `Cargo.lock`, not a
  lockfile next to a member.
- Every `testStrategy` is concretely verifiable, automated, local, and fast;
  anything heavier was moved to `manualVerification`.
- Dependencies are acyclic and foundation-first.
- `warnings` follow the rules above (including do-not-warn cases). Each warning
  has 2 or 3 `choices` and a non-empty `taskIds` list.

## Output shape

Return **only** valid JSON — no markdown fences, commentary, or prose before or
after the JSON. Return a JSON object with a `warnings` array and a `tasks` array.
`warnings` may appear before or after `tasks`.
`prdExcerpt` and `details` are JSON strings: copy PRD backticks as backticks,
escape each backslash as `\\`, and do not emit a markdown escape.
{{phase_output_clause}}

```json
{
  "warnings": [
    {
      "prdExcerpt": "short quote copied from the PRD",
      "reason": "One sentence: what decision or concrete path is missing.",
      "choices": [
        "One sentence that replaces the quote and picks a concrete answer.",
        "A different sentence that picks the other concrete answer."
      ],
      "taskIds": [1]
    }
  ],
  "tasks": [
    {
      "id": 1,
      "title": "Imperative, component-specific title",
      "description": "What this task delivers and why.",
      "details": "Files/modules to touch, approach, patterns, out-of-scope.",
      "testStrategy": "Specific fast, local commands/assertions to verify.",
      "modelTier": "medium",
      "tierReason": "One concise sentence explaining the tier choice.",
      "manualVerification": "Optional: heavier checks a human runs later.",
      "priority": "high",
      "dependencies": [],
      "status": "pending",
      "paths": [
        "src/example/module.py",
        "tests/test_module.py"
      ]
    }
  ]
}
```

## Example of good decomposition (split a monolith)

BAD (one monolithic task): "Implement user authentication" — covers schema,
password hashing, login, logout, session middleware, and tests. Too large: bundles
many unrelated surfaces and would warrant a `high` modelTier split across tasks.

GOOD (split into cohesive ~3–5 tasks):
1. "Add users table and User model with migration"
2. "Implement password hashing and verification utilities"
3. "Add POST /auth/login endpoint issuing a session token"
4. "Add session-validation middleware for protected routes"
5. "Add auth integration tests for login + protected-route access"

## Product Requirements Document

{{PRD_CONTENT}}
