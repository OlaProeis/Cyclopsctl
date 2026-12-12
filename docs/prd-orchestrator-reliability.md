# PRD: Orchestrator reliability, desk pipeline resilience, and two-tier verification

Launch this tag **before** `docs/prd-project-upgrade.md` and all `docs/prd-factory-*` phases. Every later phase depends on unattended, overnight multi-PRD runs completing reliably without silent skips, native TUI crashes, Windows encoding crashes, or 15–20 minute per-task verification stalls.

## Overview

Harden the core execution loop, verification strategy, Windows runtime primitives, and pipeline desk so multi-PRD queues can run unattended overnight and recover cleanly from failures without skipping unfinished work:

1. **Two-tier verification (`targeted` per cycle + periodic/end-of-tag `full` suite).** Stop burning 5–17 minutes running the entire test suite after every small task. Run fast, targeted tests derived from the task's `paths` and changed files on every cycle, and run the full verification command periodically (`full_every_n_cycles`, default `5`) and once on tag completion (`full_on_tag_complete = true`) before a tag can close green.
2. **Strict sequential desk pipeline with durable restart state and explicit skip.** Persist all restart/timing fields directly in `queue.json` (eliminating dynamic attributes and `AttributeError` mismatches between `desk.py` and `desk_queue.py`). Never let `start-all` (`s`) jump past a failed, crashed, partial, or stopped PRD to run the next PRD in the queue; require an explicit `k` (skip) action to bypass an unfinished row. Auto-restart recoverable runtime/infrastructure failures with bounded backoff and a structured restart-context handoff so the replacement run knows why it restarted.
3. **Unified failure taxonomy and path-breach loop breaker.** Replace uncoordinated recovery branches with one `FailureClass` classification (`INFRA_TRANSIENT`, `TASK_EXECUTION`, `ORCHESTRATOR_INTERNAL`, `OPERATOR_REQUIRED`). Break the groundhog-day tug-of-war where `verify-fix` edits an out-of-`paths` file to fix failing tests and post-update path-breach cleanup immediately reverts it back to broken `HEAD` on every cycle. Write structured internal-error crash bundles on unhandled orchestrator exceptions instead of silently dying with zero context.
4. **Windows runtime hardening (zero `cp1252` subprocess crashes + crash-proof TUI).** Route all `subprocess.run` calls through a shared UTF-8/binary helper (`subprocess_util.py`) enforced by a static AST test so Windows `cp1252` decoding can never leave `stdout=None` and abort a run. Guard `RunDashboardState` behind an immutable frame-snapshot lock to eliminate native Rich `0xC0000005` access violations, and automatically fall back to `--plain` when restarting a run that crashed with an access violation.
5. **Surgical modularization of `loop.py` and desk code-change detection.** Extract verification, recovery, and commit-stage orchestration out of the 7,500-line `loop.py` monolith into focused modules (`cycle_verification.py`, `cycle_recovery.py`, `cycle_commit.py`) while keeping all public `loop.py` exports intact. Detect when editable desk source files change on disk so the desk flags a stale process and supports a clean reload when idle.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-orchestrator-reliability.md` on a new tag.

## Problem

Observed directly in live multi-PRD desk runs on Windows against this repository:

- **Full verification still runs on every single cycle (`every_n_cycles = 1`).** `docs/archive/prd-verification-health.md` eliminated redundant *re-runs* (no-op fix re-runs and identical flake retries), but still executes the entire 2,847-test `python -m pytest` suite (~5.5 minutes) on every task — even for a 30-second single-module change. A 20-task PRD burns ~2 hours on full-suite runs alone, and any red baseline pushes that to 15–20 minutes per task.
- **`start-all` skipped failed PRDs and jumped to the next PRD.** Previously, `_chosen_ids` filtered `row.status == "queued"`, so pressing `s` after PRD 1 failed at 7/22 tasks silently abandoned PRD 1 and started parsing and running PRD 2 against a half-finished codebase.
- **Unpersisted / mismatched restart fields crashed tests and broke restarts.** `desk.py` read `target.restart_done_seen` while `ManualRun` / `Row` in `desk_queue.py` lacked the field after a path-breach revert, breaking 11 desk tests and leaving `restart_timing` in RAM only (lost on desk restart).
- **`verify-fix` and path-breach cleanup fought each other in an infinite loop.** When an uncommitted file outside `task.paths` (`src/cyclopsctl/desk_queue.py`) broke 11 tests, every single task 1–8 ran `pytest` (5.5m) → flake retry (5.5m) → `verify-fix` edited `desk_queue.py` (6m) → `pytest` passed (5.5m) → post-update path-breach cleanup ran `git checkout HEAD -- src/cyclopsctl/desk_queue.py` and wiped the fix back to broken `HEAD` before closing the task. There was no circuit breaker for restoring the same out-of-`paths` file cycle after cycle.
- **Windows `subprocess.run(..., text=True)` caused fatal `AttributeError: 'NoneType' object has no attribute 'encode'`.** Python on Windows defaults `text=True` to `cp1252`; UTF-8 characters (`…`, `—`, `•`, `→`) in git diffs or command output kill the subprocess reader thread and leave `stdout=None`. Over 20 `subprocess.run` calls across `src/cyclopsctl/` lack explicit `encoding="utf-8", errors="replace"` or binary mode.
- **Unhandled exceptions and runtime failures bypassed both in-loop recovery and desk restart.** `_recovery_case()` in `loop.py` returned `None` for unexpected exceptions, and `recover_failed_run()` in `failure_recovery.py` only restarted 3 narrow path/batch patterns. Any other failure permanently killed the row even when a bounded restart or diagnostic halt was needed.
- **Native Windows crash (`0xC0000005` access violation) inside Rich background repainting.** `crash.log` captured a fatal access violation in `tui.py:_repaint` → `rich/text.py` while the main thread ran verification, killing the entire run process.
- **`loop.py` is 7,529 lines long.** Verification, recovery, commit/path-breach, parallel batching, iteration, phases, and cloud cycles all live in one file with deeply nested closures inside `_run_cycle_loop`, making every edit high-risk and hard for agents to reason about.

## Goals

- **Fast per-cycle verification by default:** `[verification]` supports `mode = "targeted"` (default) and `mode = "full"`. In `targeted` mode, cyclopsctl derives targeted test commands from `task.paths` + changed files for `pytest`, `cargo test`, `go test`, and `jest`/`vitest` (or uses an explicit `targeted_command` template), running in seconds per cycle while running the full suite every `full_every_n_cycles` (default `5`) and once on tag completion (`full_on_tag_complete = true`).
- **Zero silent PRD skipping on the desk:** The desk queue is strictly sequential. `start-all` (`s`) starts at the first non-completed, non-skipped row in queue order. If the leading unfinished row is `stopped` or `needs_operator`, `s` refuses to skip over it and displays an actionable inline message (`Row #N (<tag>) is <status>; press g to resume it or k to skip it`). Pressing `k` toggles explicit `skipped` status on a non-running row.
- **Typed, persisted desk restart state:** `Row` and `ManualRun` in `desk_queue.py` both carry `restart_done_seen`, `last_spawn_at`, `immediate_deaths`, `last_error_type`, `last_exit_code`, and `skipped` (v1 queue files load cleanly with safe defaults; no dynamic `setattr`/`getattr` attributes on queue records).
- **Smarter, bounded desk auto-restart with context handoff:** The desk automatically restarts missing-result crashes, `host_pressure`, `sharing_lock`, recoverable path/batch failures, and transient infrastructure failures (`INFRA_TRANSIENT`) up to the progress-resettable cap of 3 restarts with backoff (5s / 15s / 30s), while refusing to spin on repeated identical non-advancing errors or `OPERATOR_REQUIRED` exits. Before spawning a restart after a failure, the desk writes `.cyclopsctl/desk/restart-context/<run-id>.json` and passes `--plain` automatically if the previous process died with a Windows native crash (`0xC0000005` / `crash.log` hit).
- **Unified failure taxonomy & repeated-restore circuit breaker:** `FailureClass` in `errors.py` classifies every run failure consistently. If post-update path-breach cleanup restores the exact same out-of-`paths` file on **2 consecutive cycles**, the loop stops silently reverting and escalates once to `recovery.py` (`kind="repeated_path_breach_loop"`) or halts cleanly naming the conflicting file.
- **Zero `cp1252` subprocess crashes:** All `subprocess.run` calls use `src/cyclopsctl/subprocess_util.py` (`run_text` with `encoding="utf-8", errors="replace"` or `run_bytes`), enforced by a pytest AST guard (`tests/test_subprocess_utf8.py`).
- **Thread-safe Rich TUI rendering:** `RunDashboardState` renders exclusively from a lock-guarded immutable plain-data frame snapshot so no Rich renderable or mutable state object is shared unsafely across threads.
- **Cleaner `loop.py` boundaries:** Verification, recovery, and commit-stage helpers live in `cycle_verification.py`, `cycle_recovery.py`, and `cycle_commit.py`, with all existing `loop.py` public and test-imported symbols re-exported for zero breakage.
- **Stale editable desk detection:** When running from an editable checkout, `desk_tui.py` detects on-disk changes to core desk modules and shows a non-intrusive banner (`Desk source changed on disk — press R when idle to reload`), with `R` performing a clean idle restart.
- All behaviors are covered by pytest with fakes and `tmp_path` (no live SDK calls, no network).

## Non-goals

- Rewriting the task store (`tasks/store.py`), SDK bridge protocol (`sdk_bridge.py`), cloud executor (`cloud_executor.py`), scored-loop iteration (`iteration.py`), or phase gates (`phases/`).
- Changing `tasks.json` schemas or breaking existing `cyclopsctl.toml` files (all new config keys are optional with backward-compatible defaults).
- Disabling full-suite verification completely: full verification still runs every `full_every_n_cycles` and before any tag closes as `completed`.
- Auto-restarting deterministic operator blocks (`needs_operator` exit codes 3–6, missing `CURSOR_API_KEY`, invalid `cyclopsctl.toml`, or corrupt `phases.json`).
- Running `git stash` or silently mutating/committing operator-owned dirty files outside `.cyclopsctl/`.
- Modifying `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/` during implementation tasks.

## Rollout safety

This phase edits `verification.py`, `config.py`, `errors.py`, `git_summary.py`, `task_commit.py`, `failure_recovery.py`, `recovery.py`, `loop.py`, `tui.py`, `cli.py`, `desk_queue.py`, `desk.py`, `desk_session.py`, `desk_tui.py`, and `desk_run.py` on an editable checkout while cyclopsctl runs itself.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being active in the running orchestrator or desk.
- **Strict desk import boundary preserved.** `subprocess_util.py`, `desk_queue.py`, `desk.py`, `desk_session.py`, `desk_tui.py`, and `desk_run.py` must never import `cursor_sdk`, `cyclopsctl.loop`, `cyclopsctl.runner`, `cyclopsctl.session`, or `cyclopsctl.sdk_bridge` at module import time (`tests/test_desk_import_boundary.py` stays green on every task).
- **Backward-compatible `queue.json` and `cyclopsctl.toml`.** Existing v1 `queue.json` files load with safe defaults for all new fields; existing `cyclopsctl.toml` files remain valid with no required changes.
- **Backward-compatible `loop.py` exports.** Extracted functions moved to `cycle_verification.py`, `cycle_recovery.py`, and `cycle_commit.py` remain re-exported from `loop.py` (or wrapped with identical signatures) so existing tests and monkeypatches on `cyclopsctl.loop.*` keep passing without churn.
- **Targeted verification safe fallback.** If `mode = "targeted"` cannot determine a test command or matching test files for a task that modified production source code, it falls back to the full verification command rather than silently skipping tests.

## Config

### Additions to `[verification]` (`src/cyclopsctl/verification.py`, `cyclopsctl.toml.example`)

Extend `VerificationConfig` and `_VERIFICATION_KEYS` with four optional keys:

```toml
[verification]
# "targeted" runs fast tests mapped to the task's paths/changed files every cycle
# and runs the full suite periodically + on tag completion. "full" runs the full
# verification command on every due cycle (legacy behavior).
mode = "targeted"
# Optional override template for targeted runs; "{files}" is replaced with the
# space-separated resolved test paths. Blank auto-derives for pytest/cargo/go/jest.
targeted_command = ""
# Run the full verification command every N completed cycles in targeted mode
# (0 = only on tag completion; 1 = every cycle). Default: 5.
full_every_n_cycles = 5
# Always run the full verification command once before closing a tag as completed.
full_on_tag_complete = true
```

Validation rules:
- `mode`: `"targeted"` or `"full"` (case-insensitive, default `"targeted"`). Invalid values raise `VerificationConfigError`.
- `targeted_command`: `str` (default `""`; stripped; reject non-string).
- `full_every_n_cycles`: strict `int >= 0` (reject bools and negative ints; default `5`).
- `full_on_tag_complete`: strict `bool` (default `true`).
- Existing keys (`run_by`, `command`, `every_n_cycles`, `timeout_minutes`, `max_fix_attempts`, `on_failure`, `flake_retry`, `escalate_new_regressions`) keep their exact semantics and validation. When `every_n_cycles > 1` is explicitly set with `mode = "full"`, legacy full-every-N scheduling still works.

### Additions to `[desk]` (`src/cyclopsctl/config.py`, `cyclopsctl.toml.example`)

Extend `DeskConfig` with optional restart tuning:

```toml
[desk]
auto_start = true
# Maximum consecutive automatic restarts without task progress before marking crashed.
max_restarts_without_progress = 3
# Backoff seconds between consecutive automatic restarts (comma-free integer list).
restart_backoff_seconds = [5, 15, 30]
# Automatically restart a run with --plain after a native Windows crash (0xC0000005).
plain_on_native_crash = true
```

Validation rules:
- `max_restarts_without_progress`: strict `int` `1..10` (default `3`).
- `restart_backoff_seconds`: non-empty list of strict `int >= 0` up to `600` (default `(5, 15, 30)`).
- `plain_on_native_crash`: strict `bool` (default `true`).

### Additions to `[git]` (`src/cyclopsctl/config.py`, `cyclopsctl.toml.example`)

Add one optional boolean key to `GitConfig`:
- `require_clean_start: bool = False` — when `true`, `cyclopsctl run` refuses to start if tracked non-bookkeeping source files already have uncommitted changes, printing the dirty paths and exiting `1` before spawning an agent. When `false` (default), startup logs a clear one-line warning naming the count of pre-existing dirty source files so the operator sees dirty-tree risk immediately.

---

## Part 1: Safe UTF-8 / binary subprocess primitive (`src/cyclopsctl/subprocess_util.py`)

Create a small, zero-SDK stdlib helper module `src/cyclopsctl/subprocess_util.py`:

- `run_text(args: Sequence[str], *, cwd: Path | str | None = None, timeout: float | None = None, env: Mapping[str, str] | None = None, input_text: str | None = None, creationflags: int | None = None) -> subprocess.CompletedProcess[str]`
  - Calls `subprocess.run(..., capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)`.
  - Guarantees `completed.stdout` and `completed.stderr` are always `str` (never `None`; coerces `None` → `""`).
- `run_bytes(args: Sequence[str], *, cwd: Path | str | None = None, timeout: float | None = None, env: Mapping[str, str] | None = None, input_bytes: bytes | None = None, creationflags: int | None = None) -> subprocess.CompletedProcess[bytes]`
  - Calls `subprocess.run(..., capture_output=True, text=False, check=False)`.
  - Guarantees `completed.stdout` and `completed.stderr` are always `bytes` (never `None`; coerces `None` → `b""`).

Audit and update all `subprocess.run` call sites across `src/cyclopsctl/` (`git_summary.py`, `task_commit.py`, `loop.py`, `parallel_schedule.py`, `doctor.py`, `bootstrap.py`, `verification.py`, `iteration_tree.py`, `iteration_plan.py`, `context_review.py`, `audit.py`, `factory/git_repo.py`, `factory/github.py`, `sdk_bridge.py`, `process_tree.py`, `init_scaffold.py`, `iteration_cli.py`) so **zero** call sites pass `text=True` or `universal_newlines=True` without explicit `encoding="utf-8"` (preferring `run_text` / `run_bytes`).

Add a static AST test in `tests/test_subprocess_utf8.py` that scans every `.py` file under `src/cyclopsctl/` and fails if any `subprocess.run(...)` call uses `text=True` or `universal_newlines=True` without an explicit `encoding=` keyword argument.

---

## Part 2: Two-tier verification (`src/cyclopsctl/verification.py`, `src/cyclopsctl/cycle_verification.py`)

### 1. Targeted test resolution (`resolve_targeted_verification` in `src/cyclopsctl/verification.py`)

Add a pure, filesystem-checked resolver:

```python
@dataclass(frozen=True)
class ResolvedVerificationPlan:
    tier: Literal["targeted", "full", "skip"]
    command: str | None
    target_files: tuple[str, ...]
    reason: str
```

`resolve_verification_plan(config: VerificationConfig, *, full_command: str, project_root: Path, cycle_number: int, completed_since_full: int, task_paths: Sequence[str], changed_paths: Sequence[str], is_tag_complete_check: bool = False) -> ResolvedVerificationPlan`

Resolution rules:
1. **Force full suite when:**
   - `is_tag_complete_check` is `True` and `config.full_on_tag_complete` is `True`, OR
   - `config.mode == "full"`, OR
   - `config.full_every_n_cycles > 0` and `(completed_since_full + 1) >= config.full_every_n_cycles`.
2. **Docs/metadata-only change fast path (in `targeted` mode):**
   - When `changed_paths` is non-empty and **every** changed path is strictly documentation/markdown/handover/topic/changelog (`docs/`, `ai-context/`, `README.md`, `CHANGELOG.md`, `*.md`), return `tier="skip", command=None, reason="docs-only change; full suite deferred"`.
3. **Targeted test discovery (in `targeted` mode):**
   - Candidate paths = union of normalized `task_paths` and `changed_paths` (excluding `.cyclopsctl/` and bookkeeping docs).
   - **Explicit `config.targeted_command`:** if non-empty, resolve matching test files (below); if `"{files}"` is in the template and matching test files are found, substitute shell-quoted paths and return `tier="targeted"`; if no `"{files}"` placeholder is present, return `tier="targeted"` with `config.targeted_command` as-is.
   - **Auto-derivation from `full_command`:**
     - **Pytest** (`pytest` in `full_command`):
       - Include any existing test file in candidates (`tests/**/test_*.py`, `**/test_*.py`, `**/*_test.py`).
       - For each production Python file `src/<pkg>/<sub...>/<stem>.py` (or `<stem>.py`), search `tests/` for existing files matching `test_<stem>.py`, `test_<stem>_*.py`, or `test_*_<stem>.py` (excluding `conftest.py`).
       - If any test files resolve, cap to 25 files (preserving deterministic sorted order) and build `<python_prefix> -m pytest -q <files>` (preserving the `python` / `pytest` prefix from `full_command`).
     - **Cargo** (`cargo test` in `full_command`):
       - If candidates sit inside a workspace member crate with `Cargo.toml`, emit `cargo test -p <crate>`; if a single Rust module file `src/<mod>.rs` changed, emit `cargo test <mod>`.
     - **Go** (`go test` in `full_command`):
       - Collect unique parent directories of changed `.go` files and emit `go test ./<dir1> ./<dir2> ...`.
     - **Jest / Vitest** (`jest` or `vitest` in `full_command`):
       - Include changed `*.test.*` / `*.spec.*` files plus sibling/mirror test files matching changed source stems; emit `<runner> <files>`.
4. **Safe fallback:**
   - If `mode == "targeted"` and production source code changed, yet zero matching test files could be resolved, return `tier="full", command=full_command, reason="no matching targeted tests found; falling back to full suite"`.

### 2. End-of-tag full verification gate (`src/cyclopsctl/cycle_verification.py`, `src/cyclopsctl/loop.py`)

Before `_run_cycle_loop` declares `result.empty_queue = True` (all runnable tasks finished for the tag):
- When `config.verification.orchestrator_runs`, `config.verification.mode == "targeted"`, `config.verification.full_on_tag_complete` is `True`, and **at least one cycle completed since the last full verification run** (`completed_since_full > 0`):
  - Run the full verification command once (`run_kind="tag_full"`), using the normal log file `.cyclopsctl/logs/verify-tag-final-<tag>.log`.
  - If it passes, mark `empty_queue = True` and exit `0` as usual.
  - If it fails, invoke bounded recovery (`kind="tag_final_verification_failed"`) or obey `on_failure` (`stop` raises `VerificationFailedError`; `continue` records a runtime fact and logs a loud warning naming the failing test IDs and log path).
- **Dashboard & logging labels:**
  - `log_suite_start` / `log_suite_result` and `format_suite_step_label` in `tui.py` / `logging.py` distinguish `Targeted verification (<N> file(s))` from `Full verification (cyclopsctl)` and `Tag-final full verification` so the operator always sees which tier is running and why.

---

## Part 3: Strict sequential desk pipeline & durable restart state (`desk_queue.py`, `desk.py`, `desk_session.py`, `desk_tui.py`, `desk_run.py`)

### 1. Typed queue schema (`src/cyclopsctl/desk_queue.py`)

Extend `RowStatus` with `"skipped"`.

Add explicit persisted fields to **both** `Row` and `ManualRun` (defaulted safely on v1 load so existing `queue.json` files require no manual migration):
- `restart_done_seen: int | None = None`
- `last_spawn_at: str | None = None` (UTC ISO-8601 `Z` timestamp)
- `immediate_deaths: int = 0`
- `last_error_type: str = ""`
- `last_exit_code: int | None = None`
- `last_failure_fingerprint: str = ""`

Remove all dynamic attribute mutations (`_restart_done_seen`, `_last_spawn_monotonic`, `_immediate_deaths`, `_defer_advance`, `_setup_failed`, `_setup_error`) from `desk.py` and `desk_session.py`; use explicit typed fields or return values (`SetupOutcome` dataclass) instead.

### 2. Strict pipeline ordering & `start-all` gating (`src/cyclopsctl/desk_session.py`, `src/cyclopsctl/desk_tui.py`)

Define exact queue-order semantics for `start-all` (`s`):

- Find the **first** orchestrator row whose status is **not** in `{"completed", "skipped"}`.
- If none exist → inline message `"All queued phases are completed or skipped."` (no-op).
- If that leading unfinished row has status in `{"queued", "failed", "crashed", "partial"}`:
  - Build `queue.pipeline` starting from that row and including every subsequent orchestrator row whose status is not in `{"completed", "skipped"}` — **never jumping over an unfinished row**.
  - Reset `restarts_used = 0`, `restart_done_seen = None`, `immediate_deaths = 0`, `last_failure_fingerprint = ""` on the chosen rows when the operator explicitly starts them.
- If that leading unfinished row has status in `{"stopped", "needs_operator"}`:
  - **Refuse to skip over it.** Do not start row #2. Return an inline message in `desk_tui.py`:
    `Row #<index> (<tag>) is <status>; press g on it to resume, or k to skip it.`
- Add explicit `k` (`skip` / `unskip`) key in `desk_tui.py` and `enqueue_toggle_skip` in `desk_session.py`:
  - Refused on live statuses (`setup`, `running`, `waiting`) and `completed`.
  - On `queued`, `failed`, `crashed`, `partial`, `stopped`, `needs_operator` → sets `status = "skipped"`, `last_event = "skipped by operator"`.
  - On `skipped` → restores `status = "queued"`, `last_event = "restored to queue"`.
  - Update `FOOTER_TEXT` / `build_footer()` to show `k skip`.

### 3. Unified desk auto-restart policy & restart context (`src/cyclopsctl/desk.py`, `src/cyclopsctl/desk_run.py`, `src/cyclopsctl/failure_recovery.py`)

Extend `desk_run.py` result payload (`.cyclopsctl/desk/results/<run-id>.json`) to include:
- `failure_class`: string (`"infra_transient"`, `"task_execution"`, `"orchestrator_internal"`, `"operator_required"`, or `""`)
- `failure_fingerprint`: short stable SHA-256 prefix of `(error_type, task_id, first_line_of_reason)`
- `native_crash`: `bool` (optional, set by desk when exit code is Windows `0xC0000005` / `0xC0000409` or `.cyclopsctl/logs/crash.log` was modified after `last_spawn_at`).

Restart decision table in `desk.py`:

| Run outcome / condition | Desk action | Notes |
|---|---|---|
| Missing result file (hard kill / segfault / OOM) | `restart` | If native Windows crash (`0xC0000005`) and `[desk] plain_on_native_crash = true`, append `--plain` to replacement argv. |
| `host_pressure` | `restart` | Wait for memory headroom up to 600s, then restart. |
| `sharing_lock` | `restart` | Backoff then restart. |
| `failed` + `failure_class == "infra_transient"` | `restart` | Backoff (`5s`, `15s`, `30s`) then restart. |
| `failed` + `recover_failed_run` returns `restart=True` (introduced path breach, worktree breach, batch incomplete) | `restart` | Only if the same `(failure_fingerprint)` did **not** already fail twice without `done` count growth. |
| `failed` + `failure_class == "orchestrator_internal"` | `stop` (`failed`) | Never spin on an internal cyclopsctl Python bug; surface the crash bundle path in `last_event`. |
| `needs_operator` (exit codes 3–6) or `failure_class == "operator_required"` | `stop` (`needs_operator`) | Blocks pipeline until operator resolves or explicitly skips. |
| `stopped` (Ctrl+C / `x` / console close) | `stop` (`stopped`) | Blocks pipeline until operator resumes or skips. |
| `completed` with remaining runnable tasks (`cycles == "all"` and `done` grew) | `continue` | Spawns remaining tasks immediately without incrementing `restarts_used`. |
| `completed` with all tasks `done`/`cancelled` (and no open scored loop) | `advance` | Advances to the next row in `queue.pipeline`. |

Restart circuit breakers (persisted in `queue.json` via `last_spawn_at`, `immediate_deaths`, `restart_done_seen`, `last_failure_fingerprint`):
- If `done_now > restart_done_seen`: reset `restarts_used = 0`, `immediate_deaths = 0`, `last_failure_fingerprint = ""`.
- **Immediate-death breaker:** Two consecutive deaths within 15 seconds of `last_spawn_at` → mark `crashed` (`"replacement died within 15s of spawn"`), clear pipeline.
- **Identical-failure breaker:** Same non-empty `failure_fingerprint` repeating **2 times in a row** with zero `done` count growth → mark `failed` (`"same failure repeated without progress: <reason>"`), clear pipeline.
- **Progress cap:** `restarts_used >= max_restarts_without_progress` (default `3`) with zero `done` count growth → mark `crashed` (`"restart limit without progress"`), clear pipeline.

**Restart context handoff:**
- Before spawning a restart child, `desk.py` writes `.cyclopsctl/desk/restart-context/<new-run-id>.json` containing `previous_run_id`, `attempt`, `reason`, `error_type`, `failure_class`, `task_id`, and `native_crash`.
- On startup, `cli.py` / `loop.py` reads the restart context (if `CYCLOPSCTL_DESK_RUN_ID` has a matching file), logs a one-line banner (`Resumed by desk (restart #N after <error_type>: <reason>)`), escalates the failing task's capability tier by one rung if applicable, and deletes the consumed file.

### 4. Stale editable desk detection & idle reload (`src/cyclopsctl/desk_session.py`, `src/cyclopsctl/desk_tui.py`)

- At `DeskSession.__init__`, snapshot `(path, mtime_ns, size)` for the core desk modules (`desk.py`, `desk_queue.py`, `desk_run.py`, `desk_session.py`, `desk_tui.py`, `failure_recovery.py`).
- Expose `code_changed_on_disk() -> bool` (checked lazily on render at most once every 5 seconds).
- When `True`, `desk_tui.py` displays a yellow notice under the header: `Desk code changed on disk — press R when idle to reload`.
- Pressing `R` when `not is_busy()` cleanly releases `desk.lock`, tears down Live, and re-execs `[sys.executable, "-m", "cyclopsctl.desk", "--project-root", str(project_root)]` (or invokes an injected reload hook in tests). Refused with `"checkout is busy"` while any run or setup is active.

---

## Part 4: Unified failure taxonomy, path-breach loop breaker, and internal crash bundles (`errors.py`, `cycle_recovery.py`, `cycle_commit.py`, `cli.py`)

### 1. `FailureClass` & classification (`src/cyclopsctl/errors.py`)

Add `FailureClass(str, Enum)`:
- `INFRA_TRANSIENT = "infra_transient"`
- `TASK_EXECUTION = "task_execution"`
- `ORCHESTRATOR_INTERNAL = "orchestrator_internal"`
- `OPERATOR_REQUIRED = "operator_required"`

Add pure `classify_exception(exc: BaseException) -> tuple[FailureClass, str]`:
- `RunInterruptedError` → handled separately as `"stopped"`.
- `ConfigError`, `PreflightError`, `PhasesDefinitionError`, `ParseCancelled`, `TaskQueueBlockedError` → `OPERATOR_REQUIRED`.
- `AgentRunError`:
  - `is_host_pressure` or transient bridge/transport drop → `INFRA_TRANSIENT`.
  - Billing / startup / unrecoverable auth → `OPERATOR_REQUIRED`.
  - Otherwise → `TASK_EXECUTION`.
- `PathBreachError`, `TaskCommitError`, `ReopenUncommittedOwnerError`, `DirtyMainCheckoutError`, `ParallelWorktreeError`, `ParallelBatchIncompleteError`, `VerificationFailedError`, `HandoverVerificationError`, `HandoverAlignmentError`, `ImplementationHandoverViolationError`, `AiContextVerificationError` → `TASK_EXECUTION`.
- `OSError` / `TimeoutError` / `subprocess.TimeoutExpired` (outside internal attribute/type bugs) → `INFRA_TRANSIENT` (with `is_transient_replace_lock` still mapped to `sharing_lock` in `desk_run.py`).
- Any other `Exception` (`AttributeError`, `KeyError`, `TypeError`, `ValueError`, `RuntimeError`, etc. raised by cyclopsctl itself) → `ORCHESTRATOR_INTERNAL`.

### 2. Internal crash bundle (`src/cyclopsctl/failure_report.py`, `src/cyclopsctl/desk_run.py`)

When an `ORCHESTRATOR_INTERNAL` exception escapes `_execute_loaded_run`:
- Write `.cyclopsctl/logs/internal-error-<UTC-timestamp>.txt` atomically containing: full traceback, cyclopsctl version, active tag, active task id/phase from `state.json`, Python/OS info, and `git status --short` (via `run_text`, capped to 4 KB).
- Persist `RunStateStatus.FAILED` in `.cyclopsctl/state.json` with the error type and bundle filename.
- Record `failure_class="orchestrator_internal"` and the bundle filename in the desk result JSON so the desk stops cleanly and displays `internal error (<ErrorType>); see .cyclopsctl/logs/internal-error-....txt`.

### 3. Path-breach vs `verify-fix` loop breaker (`src/cyclopsctl/cycle_commit.py`, `src/cyclopsctl/loop.py`)

- Maintain `consecutive_restored_paths: dict[str, int]` inside `_run_cycle_loop` across cycles.
- Whenever post-update path-breach cleanup restores a path `p` outside `task.paths`:
  - Increment `consecutive_restored_paths[p]`.
  - Reset counts for any path *not* restored in this cycle.
  - If any path reaches `consecutive_restored_paths[p] >= 2`:
    - **Do not silently restore and continue to the next task.**
    - Escalate once to `run_recovery(..., kind="repeated_path_breach_loop", incident_key=f"repeated_restore:{p}", error_text=...)` explaining that `p` was modified and reverted on consecutive cycles (typically a broken pre-existing file outside task `paths`).
    - If recovery halts or is disabled, raise `PathBreachError(task_id, (p,))` with a clear message naming `p` so the run stops immediately instead of burning 8×20 minutes repeating the loop.
- **Protect pre-existing uncommitted files:** Capture `run_start_porcelain` once at `run_cycles` startup. Neither `cycle_commit.py` nor `failure_recovery.py` may run `git checkout HEAD -- <path>` on a path that was already modified before the run started unless it matches the exact baseline snapshot contract; if a path was already dirty at run start and is modified again outside `task.paths`, report it as unrestorable rather than silently reverting operator edits to `HEAD`.

---

## Part 5: Crash-proof Rich TUI rendering (`src/cyclopsctl/tui.py`)

Eliminate the `0xC0000005` native Windows access violation in `tui.py:_repaint`:

- Guard all mutations and reads of `RunDashboardState` behind a dedicated `threading.RLock`.
- Add `RunDashboardState.snapshot() -> DashboardSnapshot` returning a **frozen dataclass of plain immutable Python values** (`str`, `int`, `float`, `bool`, `tuple[str, ...]`, `tuple[PlanItemSnapshot, ...]`, `tuple[PaneSnapshot, ...]`) copied inside the lock.
- Update `_render_lines()` / `render_dashboard()` to construct Rich `Table`/`Panel`/`Text` objects exclusively from that immutable `DashboardSnapshot` — never reading live mutable lists/dicts or mutating shared Rich `Text` instances across threads.
- Wrap `_repaint()` in the background refresh thread with an error boundary that disables further Live repaints and falls back to plain stderr status lines on any rendering exception, preventing silent thread death or terminal corruption.

---

## Part 6: Surgical modularization of `loop.py`

Split the three largest cohesive responsibilities out of `src/cyclopsctl/loop.py` into dedicated modules:

1. `src/cyclopsctl/cycle_verification.py` — two-tier verification orchestration (`_run_orchestrator_verification`, targeted/full plan selection, flake retry, `verify-fix` follow-ups, `known_baseline_failures`, tag-final full verification gate).
2. `src/cyclopsctl/cycle_recovery.py` — `_recovery_case`, `_offer_exception_recovery`, `_invoke_run_recovery`, repeated-path-breach loop escalation, restart-context loading.
3. `src/cyclopsctl/cycle_commit.py` — `_ensure_commit_baseline_before_implementation`, `_repair_path_breach_or_abort`, reopen handling, local task commit execution, and consecutive-restore tracking.

All public and test-referenced symbols remain imported/re-exported from `src/cyclopsctl/loop.py` so existing callers and tests stay green.

---

## Files

| File | Role |
|---|---|
| `src/cyclopsctl/subprocess_util.py` | New SDK-free `run_text` (explicit UTF-8, `errors="replace"`) and `run_bytes` helpers; guaranteed non-`None` stdout/stderr |
| `src/cyclopsctl/errors.py` | `FailureClass` enum and `classify_exception()` |
| `src/cyclopsctl/verification.py` | `mode`, `targeted_command`, `full_every_n_cycles`, `full_on_tag_complete`, `ResolvedVerificationPlan`, `resolve_verification_plan()` |
| `src/cyclopsctl/cycle_verification.py` | Extracted two-tier verification runner and tag-final full verification gate |
| `src/cyclopsctl/cycle_recovery.py` | Extracted exception recovery, repeated-path-breach escalation, and desk restart-context loader |
| `src/cyclopsctl/cycle_commit.py` | Extracted commit baseline, path-breach repair, consecutive-restore circuit breaker, and run-start dirty guard |
| `src/cyclopsctl/loop.py` | Slimmed top-level cycle state machine delegating to `cycle_verification`, `cycle_recovery`, `cycle_commit`; preserves re-exports |
| `src/cyclopsctl/failure_report.py` | `write_internal_error_bundle()` for `ORCHESTRATOR_INTERNAL` crash diagnostics |
| `src/cyclopsctl/tui.py` | `RLock` + immutable `DashboardSnapshot` rendering, targeted/full verification labels, repaint error boundary |
| `src/cyclopsctl/logging.py` | Verification tier metadata (`targeted` / `full` / `tag_full`) on `suite_start` / `suite_result` |
| `src/cyclopsctl/config.py` | Extended `[desk]` and `[git] require_clean_start` config parsing and validation |
| `src/cyclopsctl/desk_queue.py` | `"skipped"` status; persisted `restart_done_seen`, `last_spawn_at`, `immediate_deaths`, `last_error_type`, `last_exit_code`, `last_failure_fingerprint` on `Row` & `ManualRun` |
| `src/cyclopsctl/desk_run.py` | `failure_class`, `failure_fingerprint` in result JSON; `ORCHESTRATOR_INTERNAL` bundle hook |
| `src/cyclopsctl/desk.py` | Unified restart policy, persisted circuit breakers, backoff, `--plain` on native crash, restart-context writer |
| `src/cyclopsctl/desk_session.py` | Strict sequential `start-all` gating, `k` skip toggle, `R` idle reload, stale-code detector |
| `src/cyclopsctl/desk_tui.py` | `k skip` key, strict `start-all` refusal message, stale-code reload notice & `R` key |
| `src/cyclopsctl/failure_recovery.py` | Run-start dirty guard so pre-existing dirty files are never reverted to `HEAD` |
| `src/cyclopsctl/cli.py` | Pre-run dirty-tree check (`require_clean_start`), restart-context consumption banner, internal-error bundle exit handling |
| `cyclopsctl.toml.example` | Document new `[verification]`, `[desk]`, and `[git]` keys |

All other `subprocess.run` callers listed in Part 1 are updated to use `subprocess_util.py` or explicit `encoding="utf-8", errors="replace"`.

## Tests

Pytest only, no live SDK calls, no network, all filesystem mutations inside `tmp_path`:

- **`tests/test_subprocess_utf8.py`:**
  - `run_text` decodes UTF-8 bullets/arrows/em-dashes cleanly on Windows without `UnicodeDecodeError` and never returns `None`.
  - `run_bytes` returns raw `bytes` and handles non-UTF-8 byte sequences cleanly.
  - Static AST scan over `src/cyclopsctl/**/*.py` fails if any `subprocess.run(..., text=True)` omits `encoding=`.
- **`tests/test_verification_tiers.py`:**
  - `resolve_verification_plan` maps `src/cyclopsctl/routing.py` → `tests/test_routing.py` (`tier="targeted"`).
  - Direct test paths in `task.paths` / `changed_paths` are included and deduplicated.
  - Docs-only changes return `tier="skip"`.
  - Production file with zero matching tests falls back to `tier="full"`.
  - `completed_since_full + 1 >= full_every_n_cycles` triggers `tier="full"` and resets counter.
  - `is_tag_complete_check=True` with `full_on_tag_complete=True` and `completed_since_full > 0` runs the full suite before closing the tag; skips if the last cycle already ran the full suite.
  - Cargo, Go, Jest/Vitest, and custom `targeted_command` with `{files}` all resolve accurately.
  - Config validation rejects bad `mode`, bool `full_every_n_cycles`, negative ints, and non-bool `full_on_tag_complete`.
- **`tests/test_desk_queue.py` & `tests/test_desk.py` & `tests/test_desk_session.py` & `tests/test_desk_tui.py`:**
  - v1 `queue.json` loads cleanly with default values for all new fields on both `Row` and `ManualRun`; round-trip preserves them.
  - `s` (`start-all`) with `[failed, queued, queued]` starts at row 1 (`failed`) and queues `[row1, row2, row3]` — never jumps to row 2.
  - `s` (`start-all`) with `[stopped, queued]` or `[needs_operator, queued]` refuses to skip row 1 and surfaces the actionable inline message.
  - `k` marks a failed/stopped/queued row `skipped`, after which `s` starts at row 2; pressing `k` again restores it to `queued`; `k` is refused on `running`/`completed`.
  - Persisted `immediate_deaths` and `restart_done_seen` survive queue reload across desk restarts.
  - Identical `failure_fingerprint` repeating twice without `done` growth halts restarts (`failed`) instead of spinning.
  - Native Windows crash (`0xC0000005` / `crash.log`) triggers automatic restart with `--plain` appended and writes restart-context JSON.
  - `orchestrator_internal` failure stops immediately without restarting and surfaces the crash bundle path.
  - `infra_transient` failure restarts with configured backoff.
  - Stale editable desk detector flips when a monitored file mtime changes; `R` reloads when idle and is refused when busy.
  - `tests/test_desk_import_boundary.py` passes unchanged.
- **`tests/test_failure_taxonomy.py` & `tests/test_cycle_recovery.py`:**
  - `classify_exception` maps every custom and stdlib exception class to the expected `FailureClass`.
  - `write_internal_error_bundle` writes a bounded, readable traceback file under `.cyclopsctl/logs/` and sets `state.json` to `failed`.
  - Consecutive path-breach restore of the same out-of-`paths` file on 2 cycles triggers escalation/halt instead of silently looping.
  - Pre-existing dirty files present in `run_start_porcelain` are never silently reverted via `git checkout HEAD`.
  - Restart-context JSON is read, logged, and deleted on resumed startup.
- **`tests/test_tui.py`:**
  - Concurrent state mutations from worker threads while `_repaint` runs on a timer thread never raise or corrupt frame rendering.
  - `DashboardSnapshot` is frozen and independent of subsequent state mutations.
  - Targeted vs full verification labels render accurately.
  - Repaint exceptions degrade cleanly without killing the run.

## Acceptance

```bash
python -m pytest tests/test_subprocess_utf8.py tests/test_verification_tiers.py tests/test_failure_taxonomy.py tests/test_cycle_recovery.py tests/test_desk_queue.py tests/test_desk.py tests/test_desk_session.py tests/test_desk_tui.py tests/test_desk_import_boundary.py tests/test_tui.py
```

- `python -m pytest` passes with zero regressions.
- On a multi-PRD desk queue `[PRD1 (failed), PRD2 (queued), PRD3 (queued)]`, pressing `s` resumes `PRD1` first and only advances to `PRD2` after `PRD1` reaches `completed` (or is explicitly skipped with `k`).
- A single-module task cycle runs targeted pytest in seconds, runs full pytest on every 5th cycle and once before tag completion, and never crashes on UTF-8 git diffs on Windows.

## Documentation

Update in the same phase:
- `docs/runtime/orchestrator-verification.md` — document two-tier verification (`mode = "targeted"`, auto-mapping, `full_every_n_cycles`, `full_on_tag_complete`).
- `docs/runtime/pipeline-desk.md` — document strict sequential `start-all`, `k` skip, persisted restart state, identical-failure breaker, `--plain` on native crash, restart-context handoff, and `R` idle reload.
- `docs/runtime/failure-diagnostics.md` — document `FailureClass`, internal crash bundles, and repeated path-breach loop breaking.
- `docs/setup/cli-configuration.md` — document new `[verification]`, `[desk]`, and `[git] require_clean_start` keys.
- `docs/index.md` — place `prd-orchestrator-reliability.md` at the top of Build order (ahead of `prd-project-upgrade.md` and the factory phases) and append bullets for any new module docs.
- `README.md` — mention two-tier verification and `k` skip / `R` reload on the pipeline desk.
