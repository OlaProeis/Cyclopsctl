# Parallel, commits, and parse-warnings operator surfaces

User-facing entry points for the parallel phase: **parse vagueness warnings**, **`[git] commit_per_task`**, the **single verification flake retry**, and **`[parallel] max_agents`** batches. Runtime detail lives under `docs/tasks/parse-prd-*.md`, `docs/tasks/local-task-*.md`, and `docs/runtime/orchestrator-verification.md`; this page maps **where operators read** without digging into implementation.

## Three layers (keep in sync)

| Surface | What operators learn |
|---------|----------------------|
| `README.md` | Parse warnings on stderr, one choice per gap (Enter leaves it, cancel discards the parse, `--yes` / non-TTY leaves them as written); per-task commit when `commit_per_task` is true (cyclopsctl commits, not agents); cloud publish commit unchanged; one flake retry before verify-fix; `max_agents` 2–3 with serial verify/update/commit/handover on main |
| `docs/setup/cli-configuration.md` | Wired `[git]` and `[parallel]` tables, skip-commit cases, cloud publish separate from per-task commit |
| `docs/setup/git-parallel-config.md` | TOML keys, wiring table, links to batch and commit modules |
| `.cursor/skills/cyclopsctl/SKILL.md` | **Per-task git commits** subsection (repo + `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md`) |

`cyclopsctl.toml.example` documents commented `[git]` and `[parallel]` blocks.

## Operator playbook (skill summary)

| Situation | What to know |
|-----------|----------------|
| Parse stopped after warnings | One question per gap on stderr. Enter or `y` leaves that sentence and saves. A number writes that answer into the PRD sentence and the matching tasks. `n` or Cancel discards the parse. `--yes` or a non-TTY leaves every warning as written |
| Agent tried to commit | Agents must not `git commit`; cyclopsctl owns per-task commits when `commit_per_task` is true |
| No commit after a green task | Missing `user.name` / `user.email`, empty stage, or red suite with `on_failure = continue` skips commit without failing the run |
| Path outside the task list | One agent repair, then cyclopsctl restores paths that task introduced and continues. A path that was already dirty when the task started still exits 1. The desk restarts an introduced path breach, a worktree path breach, or a batch that stopped early |
| Want no per-task commits | Set `[git] commit_per_task = false`; cloud pre-push publish is unchanged |
| Faster local throughput | `[parallel] max_agents` 2 or 3 batches non-overlapping path lists; implementation in worktrees; bookkeeping stays on main |

## Content tests

`tests/test_readme_docs.py` — `test_readme_documents_commit_per_task_and_parallel_agents` (README mentions `commit_per_task`, `max_agents`, parse stderr).

`tests/test_cyclopsctl_toml_example.py` — `test_operator_skill_copies_document_per_task_commits` (both SKILL copies: `commit_per_task`, cyclopsctl as committer, missing identity skips).

## Related hubs

- `docs/guides/user-documentation.md` — overall README / skill / test layout
- `docs/archive/prd-parallel.md` — phase PRD scope
- `docs/tasks/parse-prd-accepted-warnings.md` — parse warning accept path
- `docs/tasks/local-task-batch.md` — batch selection
- `docs/runtime/orchestrator-verification.md` — flake retry behavior