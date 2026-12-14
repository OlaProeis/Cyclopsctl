# User documentation layout

Scenario-first docs for operators and contributors.

| Document | Audience | Purpose |
|----------|----------|---------|
| `README.md` | End users | Install → init → launch quick start; advanced CLI reference |
| `docs/guides/testing-guide.md` | Developers / operators | Manual validation on fresh and existing repos; pytest pointers |
| `docs/guides/technical-brief.md` | AI agents | Module map, adoption flow, testing approach |

## README structure

1. **Quick start** — install, new project, existing project
2. **What the cyclopsctl does (and does not do)**
3. **Prerequisites**
4. **Advanced CLI reference** — includes `cyclopsctl tasks list` (table), filters, and CRUD
5. **How it works** — cycle diagram, task selection, handover verification
6. **Development and testing** — link to `docs/guides/testing-guide.md`

## When the README changes

The update phase edits `README.md` only when a completed task changes something that file is for: a user-facing feature, command, flag, or workflow, behavior the README already describes, or other information that belongs in the quick start or command reference. Bug fixes, internal refactors, and test-only work stay out of the README. Those still get one entry in `CHANGELOG.md`, which the update phase appends after every task.

## Phased operator surfaces

Phased tags are documented at three user-facing layers (kept in sync by cyclopsctl maintenance tasks):

| Surface | Role |
|---------|------|
| `README.md` | `cyclopsctl phases` command, phase-gates subsection, process exit **3–5**, `[phases]` in the TOML pointer, pre-parse `--phases` (default no) |
| `cyclopsctl.toml.example` | Commented `[phases]` table; links to `docs/tasks/phase-gates.md` |
| `.cursor/skills/cyclopsctl/SKILL.md` (+ template under `src/cyclopsctl/templates/skills/`) | `phases status` / `decide` / `reopen`, phased `tasks next` eligibility |

Technical hub for implementers and operators: `docs/tasks/phase-gates.md`. Cross-links from `docs/tasks/task-selection.md`, `tasks-cli.md`, `empty-queue-completion.md`, `parse-prd.md`, `docs/runtime/cycle-orchestration.md`, and `docs/setup/cli-configuration.md` (exit table + `[phases]` keys).

## Cloud operator surfaces

Cloud executor tasks are documented at the same three layers as phases, plus parser/CLI technical pages:

| Surface | Role |
|---------|------|
| `README.md` | **Cloud tasks** subsection, exit **6** in the exit table, `tasks` command rows for Executor / show lines, pre-parse `--mark-cloud` (default no; yes sets `[cloud] enabled = true`; `enabled = false` pauses) |
| `cyclopsctl.toml.example` | `[cloud]` table (`enabled`, `mark_tasks`, `max_tasks`, …) |
| `.cursor/skills/cyclopsctl/SKILL.md` (+ template) | Held cloud tasks, exit code 6, `set-status cancelled`, `mark_tasks = false`, commit/push for `needsRepo` |
| `docs/tasks/parse-prd.md` | `cloudAssessment`, four fields, marking enforcement, post-parse report |
| `docs/tasks/tasks-cli.md` | Executor column and cloud `show` lines |

Map and tests: `docs/guides/cloud-operator-surfaces.md`. Runtime hub: `docs/runtime/cloud-executor.md`.

## Pre-parse questions

Phase gates, cloud marking, and iteration stay off until the PRD asks. `README.md` (phase gates, cloud tasks, scored loop, `init` / `bootstrap` / `launch` flags), `prd.example.md` (wording that raises the question; `init` copies `src/cyclopsctl/templates/prd.example.md`, and doctor, launch, and run refresh that copy from the running install), and the operator skill document the prompt, the default no, and `--phases` / `--mark-cloud` / `--iterate` / `--no-iterate`. Yes on a cloud check sets `[cloud] enabled = true`. `--yes` does not answer. Technical detail: `docs/tasks/parse-prd.md`, `docs/setup/prd-example-template.md`.

Content tests: `tests/test_readme_docs.py`, `tests/test_cyclopsctl_toml_example.py` (including SKILL cloud section parity and `cloudAssessment` in `parse-prd.md`). Parallel phase surfaces (parse warnings, per-task commit, `max_agents`): `docs/guides/parallel-git-operator-surfaces.md`.

## Content checks

`tests/test_readme_docs.py` asserts README scenario sections, testing-guide link, advanced CLI coverage, and technical-brief module map completeness.
