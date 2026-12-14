# End-of-run mechanical context check

`run_mechanical_check` in `context_review.py` inspects topics, the allowlisted policy, facts, and completed-task records after a run. It returns `Finding(kind, detail)` values. `run_review_agent` can start one Composer review from those findings. Both run from `loop.py` at the end of a successful `run_cycles` (see **Run loop** below).

`config` is a `[memory]` object (`topic_max_chars`, `policy_max_chars`). Each completed-task record is a mapping or object with `task_id`, `topics`, and `had_update_step`.

| Kind | When |
|------|------|
| `over-budget` | A topic file's `char_count` exceeds `topic_max_chars`, **or** `extract_policy(text, -1)` is longer than `policy_max_chars`, **or** more than four facts are tagged `always` |
| `index` | `ai-context.md` has no topic-index block, or `read_topic_index` does not match `generate_topic_index_block` of the loaded topics. Missing `ai-context.md` while topic files exist is also `index` |
| `invalid` | `load_all_topics` returned a file with `error` set |
| `duplicate` | A fact whose id is not in any `supersedes` list has `normalize_fact_text` text that is a substring of any topic body (same normalization as fact selection) |
| `no-update` | A completed record has a non-empty `topics` list and `had_update_step` is false |

`print_review_line` prints `context review: clean` when the list is empty, otherwise `context review:` plus the finding kinds, comma-separated, in list order (kinds are not deduped).

When `ai-context.md` is not a file and `topics_dir` contains no files, `run_mechanical_check` prints `context review: clean` itself and returns `[]` without reading facts or completed records.

## Review agent

`run_review_agent(findings, project_root, topics_dir, config, is_git_worktree)` returns without an agent when `config.review` is `off` (it still prints the findings) or when `review` is `auto` or `always` and `findings` is empty. `config` may be a flat object (`review`, `review_timeout_seconds`, `commit_per_task`) or a `CyclopsctlConfig` (`memory` and `git`).

The prompt lists every finding. An `over-budget` or `invalid` finding that names a topic file includes that file's full text. A `no-update` finding includes the task id, and when `tasks.json` has that id, the title, topic ids, and either `resultPath` (executor `cloud`) or `git diff --stat` capped at 40 lines. Instructions: fix the findings, reply `NONE` when a file is already right, edit only `ai-context/topics/`, replace a fact only with `cyclopsctl memory add --supersedes`, and do not edit `ai-context.md`, docs, source, handovers, or the task store.

The agent is `create_local_agent` with `setting_sources=[]` and the standard Composer id used for complexity 1–5 (`composer-2.5`). A routing `composer_tier` of `fast` logs the usual fast-tier warning and still uses that standard id, without a live model listing. The wall clock is `review_timeout_seconds` (`RunBudget` phase `context-review`).

Before the agent, cyclopsctl snapshots the bytes of `ai-context.md`, both handover files, and `.cyclopsctl/tasks/tasks.json`. In a git worktree it also runs `git status --porcelain -uall` and snapshots every listed path that is not under `ai-context/topics/`. After the agent, any snapshotted file whose bytes changed is written back. A path outside `ai-context/topics/` that appears only in the second status is restored with `git checkout --` when tracked and deleted when untracked. Topic edits are kept. Then `rewrite_topic_index_file` runs on `ai-context.md`.

An exception, timeout, or cancellation is logged, the same restore runs, and the function returns. It does not re-raise.

When a file under `ai-context/topics/` changed, `commit_per_task` is true, the tree is a git worktree, and `git var GIT_AUTHOR_IDENT` succeeds, `commit_staged_plan` makes one commit with subject `Review project context` containing only those topic paths. No topic change means no commit.

## Run loop

After `_run_cycle_loop` returns normally, `run_cycles` calls `_run_end_context_review` before returning `RunLoopResult`. This step does **not** consume `--cycles`.

| Condition | Behavior |
|-----------|----------|
| `--dry-run` | Skip entirely (no printed line) |
| No completed outcomes this run (`reopened` cycles excluded) | Print `context review: no completed tasks`; no mechanical check or agent |
| Otherwise | Build completed-task records from `RunLoopResult.outcomes`: `task_id`, persisted `topics` from the task store, and `had_update_step` (true when the cycle sent an update run: local implement/update; false for cloud and iteration-attempt cycles) |

Then: `run_mechanical_check` → `print_review_line`. When findings are non-empty and `[memory] review` is `auto` or `always`, `run_review_agent` runs inside try/except; failures are logged and do not change the run exit code. With `review = off`, only `print_review_line` runs (via the mechanical path above; `run_review_agent` is not called).

`is_git_worktree` is true when the run’s `project_root` is a linked git worktree (`git rev-parse --git-dir` ≠ `--git-common-dir`), so the review agent restores paths outside `ai-context/topics/` the same way as in parallel worktrees.

Interrupted or failed runs that raise out of `run_cycles` before the loop returns do not run context review.

## Tests

- `tests/test_context_review.py` — mechanical check, review agent, guards
- `tests/test_loop.py`, `tests/test_desk.py` — end-of-line output and review-agent errors preserving CLI exit 0
