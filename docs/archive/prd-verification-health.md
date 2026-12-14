# PRD: Verification efficiency, regression prevention, and bounded run-health maintenance

Launch this tag after `docs/archive/prd-recovery-hardening.md` (and `docs/archive/prd-run-recovery.md`). It depends on `src/cyclopsctl/verification.py`, `src/cyclopsctl/task_commit.py`, `src/cyclopsctl/loop.py`, `src/cyclopsctl/recovery.py`, `src/cyclopsctl/git_summary.py`, and `src/cyclopsctl/tui.py`, and is independent of the factory phases so every future operator run and factory job inherits it.

## Overview

Harden verification so regressions are stopped **as they appear**, wasted full-suite re-runs are eliminated, and a bounded orchestrator **run-health maintenance** subsystem repairs any persistent verification degradation mid-run without polluting `tasks.json` or cutting test coverage:

1. **Deterministic verification waste cuts and truthful dashboard labels.** Skip the post-fix verification re-run when `verify-fix` made no content changes on disk, skip the automatic flake retry when a cycle fails with the exact same failure signature that already survived a flake retry in the prior cycle, expose `[verification] flake_retry`, and label initial, flake, and post-fix verification runs distinctly in logs and the TUI.
2. **In-cycle regression prevention.** Stop breaking the baseline while tasks run:
   - Exempt verified test/fixture edits made during single-task `verify-fix` from post-update path-breach reverts (and include them in the task's commit plan), so valid cross-file test updates are kept instead of silently undone.
   - Track `known_baseline_failures` across cycles to separate **new regressions introduced by the current task** from **pre-existing baseline failures** — focusing `verify-fix` on new failures, escalating unresolved new regressions to `recovery.py` even under `on_failure = "continue"`, and skipping redundant `verify-fix` turns when 100% of failures are pre-existing.
3. **Pure run-health telemetry and anomaly triggers.** Track per-cycle verification health inside `_run_cycle_loop` and trigger maintenance only on multi-cycle anomalies — persistent red baseline failures, relative verification duration regressions or repeated timeouts, and chronic flakiness — never on raw duration alone so legitimately large, steady suites are left untouched.
4. **Bounded orchestrator maintenance agent with mechanical test-integrity enforcement.** Between cycles, deploy a dedicated maintenance agent outside `tasks.json` (never spending `--tasks` budget) with a private-index pre-maintenance snapshot, a mechanical post-fix verification gate that **rejects and reverts** any edit that drops test counts, increases skipped/ignored tests, weakens test configuration, or fails to improve the anomaly, and a standalone maintenance commit when clean.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-verification-health.md` on a new tag.

## Problem

Observed directly in live runs against this repository:

- **Path-breach revert undid valid `verify-fix` test updates.** When Task 9 changed the CLI completion banner in `src/cyclopsctl/cli.py`, its `paths` listed only `cli.py` and `tests/test_cli_tasks_flag.py`. Verification caught stale banner assertions in `tests/test_e2e.py` and `tests/test_loop.py`, and Task 9's `verify-fix` agent fixed both files. Immediately after the update phase, `_repair_path_breach_or_abort` (`src/cyclopsctl/loop.py`) saw those two test files were outside Task 9's `paths` and **reverted both fixes back to broken** (`Task 9: restored tests/test_e2e.py, tests/test_loop.py outside the task paths and continued`).
- **`on_failure = "continue"` silently baked new regressions into the baseline.** When Task 6 introduced 20+ new failures across `tests/test_cloud_cycle.py` and `tests/test_iteration_loop.py` (including a real budget bug in `loop.py`), `verify-fix` cleared most of them in its single attempt and left 6 failing. Because `[verification] on_failure = "continue"` is the default, `VerificationFailedError` was never raised, `recovery.py` never ran, Task 6 was marked `done` with its commit skipped, and every subsequent task inherited a broken, dirty tree.
- **Every subsequent task burned 3× full verification (~17 minutes) for ~1 minute of agent work.** Once 11 tests were red, `_run_orchestrator_verification` ran:
  1. Initial verification (~340s) → exit 1.
  2. Unconditional flake retry (~340s) → exit 1 with the identical 11 failures.
  3. `verify-fix` agent (~35s) → followed the prompt rule to ignore pre-existing failures and made zero edits.
  4. Unconditional post-fix re-run (~340s) → exit 1 with the identical 11 failures.
- **Misleading dashboard labels.** Both the flake retry and the first fix re-run passed `attempt=1` (`re-run #1` shown twice), and `RichCycleLogger.log_suite_result` flipped `state.phase = "verify-fix"` before the flake retry even started.
- **No mid-run safety net for baseline rot, slowdowns, or chronic flakes.** Beyond red baselines, unattended runs can also degrade from sudden verification slowdowns (hanging fixtures, leaked subprocesses, runaway retry sleeps) or chronic flaky tests — while large repositories with steadily slow suites (e.g., 10–20 minute Rust/C++ builds) must **not** be disturbed or "sped up" by deleting or skipping tests.

## Goals

- A `verify-fix` turn that leaves working-tree contents unchanged skips the redundant post-fix suite re-run immediately.
- A cycle whose initial verification fails with the exact same normalized failure signature as the previous cycle's post-flake failure skips the redundant flake retry (and `[verification] flake_retry = false` disables flake retries entirely).
- Logs and the Rich dashboard clearly distinguish initial verification, flake re-run, and fix re-run `#N` without prematurely flipping the phase to `verify-fix`.
- Verified test/fixture edits made during single-task `verify-fix` (that improve or pass verification without weakening tests) are preserved through post-update path-breach checks and staged into the task's commit rather than reverted.
- New regressions introduced by a task are explicitly separated from pre-existing baseline failures in `verify-fix` prompts, and unresolved new regressions escalate to `recovery.py` (even under `on_failure = "continue"`) instead of silently closing the task with a broken suite.
- Tasks with zero new failures (100% pre-existing baseline failures) skip redundant flake retries and `verify-fix` turns immediately, handing baseline cleanup to the between-cycles maintenance subsystem.
- A pure `RunHealthMonitor` tracks verification outcomes across cycles and fires only on concrete multi-cycle anomalies (`persistent_red_suite`, `verify_slowdown`, `chronic_flake`), never on a stable slow baseline.
- Maintenance runs are owned by the orchestrator between cycles: they never add or modify tasks in `tasks.json`, never spend `--tasks` budget, and are bounded by per-run caps, cooldowns, and per-signature suppression.
- A mechanical post-maintenance verification gate guarantees that maintenance **never** passes by cutting tests, adding skips/xfails/ignores, or weakening runner config; any violation or non-improvement restores the exact pre-maintenance working tree (preserving pre-existing uncommitted work from prior tasks) and continues the normal run without halting.
- When maintenance returns `"no_safe_fix"` (for example, a legitimately large project with no safe optimization), any stray edits are reverted, the trigger is suppressed for the remainder of the run, and normal tasks continue uninterrupted.
- All new behavior is covered by pytest with fake agents and temporary git repos (no live SDK calls).

## Non-goals

- Adding maintenance tasks to `.cyclopsctl/tasks/tasks.json` or altering `cyclopsctl tasks` CLI schemas.
- Counting maintenance runs against `--tasks` / `cycles` or `RunLoopResult.completed_tasks`.
- Exempting non-test source edits outside `task.paths` from path-breach / dependency-reopen rules during `verify-fix`, or relaxing path-breach isolation in parallel worktree batches.
- Automatically altering `[verification] command` in `cyclopsctl.toml` or weakening pytest/cargo/jest runner flags.
- Halting the run when maintenance returns `"no_safe_fix"`, hits its cap, or fails its mechanical gate (normal task execution continues under existing `[verification]` and `[recovery]` rules).
- Running maintenance during `--dry-run`, for cloud tasks, for scored-loop attempt tasks (which skip verification), or when `verification.run_by != "orchestrator"`.
- Replacing `src/cyclopsctl/recovery.py` or changing exit-code triage for blocking failures (exits 1, 2, 4, 5).
- Editing `ai-context.md`, `update-handover-prompt.md`, or `.cursor/rules/` in implementation tasks.

## Rollout safety

This phase edits `verification.py`, `task_commit.py`, `git_summary.py`, `config.py`, `loop.py`, `logging.py`, `tui.py`, `cli.py`, and adds `maintenance.py` and `templates/maintenance-prompt.md` on an editable checkout while cyclopsctl runs itself.

- **A running process keeps the code it imported at startup.** No task in this phase may depend on an earlier task of this same phase being live in the running orchestrator.
- **Backward-compatible config.** `[verification] flake_retry` and `[verification] escalate_new_regressions` default to `true`. `[maintenance]` is optional with safe defaults (`enabled = true`). Existing `cyclopsctl.toml` files remain valid with zero required edits.
- **Opt-out switches.** `[maintenance] enabled = false` or CLI `--no-maintenance` (on `run` and `launch`, forwarded to `run`) disables the between-cycles maintenance subsystem while keeping Part 1's waste cuts and Part 2's in-cycle prevention active. `[verification] escalate_new_regressions = false` disables recovery escalation for new regressions under `on_failure = "continue"`.
- **Zero-API-key test isolation.** Matching `_recovery_should_invoke` in `loop.py`, neither new-regression recovery escalation nor maintenance starts a real SDK agent when `api_key` is missing and no fake runner is injected, so existing unit tests remain isolated and fast.

## Config

### Additions to `[verification]` (`src/cyclopsctl/verification.py`)

Add two optional boolean keys to `VerificationConfig` and `_VERIFICATION_KEYS`:

- `flake_retry`: strict bool (default `true`). When `false`, `_run_orchestrator_verification` never runs the immediate flake repeat.
- `escalate_new_regressions`: strict bool (default `true`). When `true` and `[recovery] enabled = true`, unresolved **new** verification failures introduced by the current task escalate once to `run_recovery` before closing the task, even when `on_failure = "continue"`.

### New `[maintenance]` table (`src/cyclopsctl/config.py` and `cyclopsctl.toml.example`)

Add `MaintenanceConfig` and `parse_maintenance_config` on `CyclopsctlConfig.maintenance`. Unknown keys and wrong types raise `ConfigError`, matching `[recovery]` and `[verification]`.

```toml
[maintenance]
# Run a bounded orchestrator maintenance agent between cycles on persistent
# verification rot, relative slowdowns, or chronic flakes (outside tasks.json).
enabled = true
# Maximum maintenance agent runs per cyclopsctl invocation.
max_runs_per_invocation = 2
# Minimum normal completed cycles between maintenance runs.
cooldown_tasks = 5
# Consecutive red cycles with overlapping failures before triggering.
persistent_red_threshold = 2
# Relative duration multiplier vs rolling median for slowdown detection.
slowdown_ratio = 2.0
# Minimum absolute slowdown increase (seconds) required alongside slowdown_ratio.
slowdown_min_delta_seconds = 120
# Consecutive slow cycles (or timeouts in one run) before triggering.
slowdown_consecutive = 2
# Flake-recovered cycles out of the last 4 cycles before triggering.
chronic_flake_count = 3
# Blank uses the Grok standard preset. Explicit model id is validated like [recovery].
model = ""
# Wall-clock timeout in seconds for one maintenance agent run.
timeout_seconds = 900
```

Validation rules:
- `enabled`: strict bool (default `true`).
- `max_runs_per_invocation`: int `1..10` (default `2`).
- `cooldown_tasks`: int `0..50` (default `5`).
- `persistent_red_threshold`: int `2..10` (default `2`).
- `slowdown_ratio`: float `>= 1.25` and `<= 10.0` (default `2.0`; reject bools and non-finite floats).
- `slowdown_min_delta_seconds`: int `>= 0` (default `120`).
- `slowdown_consecutive`: int `2..10` (default `2`).
- `chronic_flake_count`: int `2..4` (default `3`).
- `model`: str (default `""`).
- `timeout_seconds`: int `>= 30` (default `900`).

Add `--no-maintenance` to `run` and `launch` in `src/cyclopsctl/cli.py` (forwarded from `launch` to `run`, overriding `[maintenance] enabled`).

## Part 1: Deterministic verification efficiency and truthful labels

### 1. Content-aware worktree digest (`src/cyclopsctl/git_summary.py`)

`capture_worktree_fingerprint` currently hashes only `git status --porcelain` paths/flags, so editing an already-dirty file produces an identical fingerprint.

Add `capture_worktree_content_digest(project_root: Path, *, run_fn: RunFn | None = None) -> str | None` and `worktree_contents_changed_since(project_root: Path, before_digest: str | None, *, run_fn: RunFn | None = None) -> bool | None`:

- Returns `None` if `project_root` is not a git worktree or git fails (callers treat `None` conservatively as "may have changed").
- Combines in deterministic sorted order (excluding `.cyclopsctl/` lines via `_is_orchestrator_state_line`):
  1. `git rev-parse HEAD` (or `"UNBORN"` if unborn).
  2. Filtered `git status --porcelain --untracked-files=all`.
  3. Raw bytes of `git diff --no-ext-diff` and `git diff --cached --no-ext-diff` (excluding `.cyclopsctl/`).
  4. For each untracked file outside `.cyclopsctl/`, its repo-relative path plus SHA-256 of its file bytes (or `"MISSING"` if vanished).
- Returns a SHA-256 hex digest.

### 2. Failure signature extraction and skipping redundant re-runs (`src/cyclopsctl/verification.py` and `src/cyclopsctl/loop.py`)

Add pure helpers in `src/cyclopsctl/verification.py`:

- `extract_failure_signature(output_tail: str, *, log_path: Path | None = None) -> tuple[str | None, tuple[str, ...]]`:
  - Reads the full log when `log_path` exists (capped at the last 256 KB) or falls back to `output_tail`.
  - Extracts normalized failing test identifiers for common runners:
    - Pytest: lines matching `^FAILED\s+([^\s-]+)` (e.g. `tests/test_loop.py::test_cli_run_empty_queue_exits_zero`).
    - Cargo test: lines matching `^test\s+(\S+)\s+\.\.\.\s+FAILED$`.
    - Go test: lines matching `^---\s+FAIL:\s+(\S+)`.
    - Jest / Vitest: lines matching `^\s*(?:FAIL|×|✕)\s+(.+)$`.
  - Returns `(signature_sha256, sorted_unique_test_ids)`. When no structured failing test IDs match, returns `(None, ())` so unknown formats remain conservative and never falsely suppress a flake retry.
- `extract_failing_test_files(failed_tests: Sequence[str]) -> tuple[str, ...]`:
  - Extracts normalized forward-slash repo-relative test file paths from runner IDs where a file path is present (e.g., `tests/test_e2e.py::test_foo[param]` → `tests/test_e2e.py`, Jest `FAIL src/foo.test.ts` → `src/foo.test.ts`).

Update `_run_orchestrator_verification` in `src/cyclopsctl/loop.py`:

1. **Skip unchanged post-fix re-run:** Capture `before_fix_digest = capture_worktree_content_digest(config.project_root)` right before `session.run_verify_fix(...)`. After the fix agent completes (and after `_raise_if_interrupted`), check `changed = worktree_contents_changed_since(config.project_root, before_fix_digest)`. When `changed is False`:
   - Log a warning: `"Verification fix attempt made no working-tree changes; skipping redundant suite re-run."` (with `cycle_number`, `task_id`, `attempt`).
   - `break` out of the fix loop immediately without calling `_run(attempt)`.
2. **Skip repeating deterministic flake retry:** Maintain per-run verification baseline state (`prior_red_signature` and `known_baseline_failures`) in `_run_cycle_loop`:
   - Only run the flake repeat when `verification.flake_retry` is `True`, `ordinary_failure` is `True`, **and** the current failure signature is `None` or differs from the signature already confirmed deterministic on the immediately preceding verified cycle.
   - When skipped due to matching the prior cycle's deterministic failure signature, log a warning naming the count of matching failures and skipping the flake repeat.
   - If the suite passes, clear both `prior_red_signature` and `known_baseline_failures`. If it finishes red, update them from the final verification result.

### 3. Distinct verification run kinds in logs and TUI (`src/cyclopsctl/logging.py`, `src/cyclopsctl/tui.py`, `src/cyclopsctl/loop.py`)

Add optional `run_kind: str = "initial"` (`"initial"` | `"flake"` | `"fix"`) to `CycleLogger.log_suite_start`, `CycleLogger.log_suite_result`, `RichCycleLogger`, and `RunDashboardState` (keeping default `"initial"` for full backward compatibility):

- Include `"run_kind": run_kind` in `suite_start` and `suite_result` JSONL payloads.
- In `format_suite_step_label`:
  - `run_kind == "initial"` → `Full verification (cyclopsctl)`
  - `run_kind == "flake"` → `Full verification (cyclopsctl) · flake re-run`
  - `run_kind == "fix"` → `Full verification (cyclopsctl) · fix #{attempt} re-run`
- In `RichCycleLogger.log_suite_result`: do **not** flip `state.phase` to `"verify-fix"` when a flake retry is about to run; keep `state.phase = "verification"` until `_run_orchestrator_verification` actually begins a `verify-fix` agent turn (controlled via an explicit `expect_fix: bool = False` flag).

## Part 2: In-cycle regression prevention

### 1. Preserve verified `verify-fix` test/fixture edits (`src/cyclopsctl/task_commit.py`, `src/cyclopsctl/verification.py`, `src/cyclopsctl/loop.py`)

Add optional `extra_allowed_paths: Sequence[str] = ()` to `plan_task_commit(...)` in `src/cyclopsctl/task_commit.py`:

- Normalized entries in `extra_allowed_paths` are unioned with `task_paths` for `_is_allowed(...)` checks (while still respecting `_is_denied(...)` and never granting access to `.env`, `.cyclopsctl/`, or handover files).
- Add pure helper `is_test_or_fixture_path(path: str, *, failing_test_files: Collection[str] = ()) -> bool` in `src/cyclopsctl/task_commit.py`:
  - Returns `True` when `path` is in `failing_test_files`, sits under a standard test directory (`tests/`, `test/`, `__tests__/`, `spec/`), or matches a standard test filename (`*_test.py`, `test_*.py`, `*_test.go`, `*.test.*`, `*.spec.*`).
  - Returns `False` for denied paths and non-test production source files.

In `_run_orchestrator_verification` and `_run_single_cycle` (`src/cyclopsctl/loop.py`, single-task local cycles only — never parallel worktrees):

1. Right before `session.run_verify_fix(...)`, capture the pre-fix porcelain snapshot (`before_fix_porcelain`) and pre-fix metrics (`before_fix_metrics = parse_verification_metrics(...)`).
2. After the post-fix verification re-run completes, compute `fix_changed_paths` (paths whose porcelain status/content changed during the `verify-fix` turn).
3. If the post-fix re-run **passed** OR **strictly reduced** `failed` count with zero new failing test IDs, **and** passes the non-weakening check (no drop in `total`, no increase in `skipped`/`filtered_out`, and no newly added skip/ignore directives in the `verify-fix` diff):
   - Any path in `fix_changed_paths` matching `is_test_or_fixture_path(path, failing_test_files=...)` is added to `verify_fix_allowed_paths` for this cycle.
4. Pass `extra_allowed_paths=verify_fix_allowed_paths` into `_repair_path_breach_or_abort` (post-update) and `_commit_local_task` so valid cross-file test updates (e.g., `tests/test_e2e.py`, `tests/test_loop.py`, `tests/fixtures/...`) are **kept and committed with the task** instead of reverted as path breaches.
5. Non-test production files modified outside `task.paths` remain subject to the normal path-breach / dependency-reopen rules.

### 2. Separate new regressions from pre-existing baseline failures (`src/cyclopsctl/verification.py`, `src/cyclopsctl/loop.py`)

Track `known_baseline_failures: set[str]` in `_run_cycle_loop` (cleared whenever a verified cycle passes; updated to remaining `failed_tests` when a cycle ends red under `on_failure = "continue"`):

1. **Zero new failures (`bool(failed_tests)` and `set(failed_tests) <= known_baseline_failures`):**
   - Every failure in this cycle was already failing before this task started.
   - Skip both the flake retry and `verify-fix` on this cycle immediately, log a warning (`"Verification failed with N pre-existing baseline failure(s) and 0 new regressions; skipping verify-fix."`), and let the between-cycles maintenance monitor record the red cycle.
2. **New regressions introduced (`new_failures = sorted(set(failed_tests) - known_baseline_failures)` is non-empty):**
   - Extend `build_verification_fix_prompt` in `src/cyclopsctl/verification.py` with optional `new_failures: Sequence[str] = ()` and `preexisting_failures: Sequence[str] = ()`:
     - When `new_failures` is non-empty, list them under **New failures introduced by this task (fix these)** before the log tail, and list any `preexisting_failures` separately under **Pre-existing baseline failures (leave alone)**.
     - Explicitly note that updating failing test/fixture files under `tests/` to match this task's intentional behavior change is allowed during `verify-fix`.
3. **Escalate unresolved new regressions to `recovery.py`:**
   - If `new_failures` is **still non-empty** after `verify-fix` completes (and `config.verification.escalate_new_regressions` is `True`, `_recovery_should_invoke(recovery_state)` is `True`, and `config.verification.on_failure == "continue"`):
     - Invoke `run_recovery(...)` once with `kind="new_verification_regression"`, `exit_code=2`, `incident_key=f"regression:{task.numeric_id}"`, `affected_task_ids=(task.numeric_id,)`, `failure_log_path=result.log_path`, and `error_text` naming the unresolved `new_failures`.
     - If recovery returns `"resolved"` or `"widen_paths"`, re-run verification once (capturing any test/fixture edits into `verify_fix_allowed_paths` when non-weakening).
     - If recovery returns `"halt"` or `"capped"` (or fails), fall back cleanly to `on_failure = "continue"` (record the runtime fact and continue; never abort a `continue` run unexpectedly).

## Part 3: Pure run-health telemetry and anomaly triggers (`src/cyclopsctl/maintenance.py`)

Create a new module `src/cyclopsctl/maintenance.py` with a pure, I/O-free monitoring layer and parser layer.

### Verification metrics parser

`VerificationMetrics` (frozen dataclass):
- `runner: str` (`"pytest"` | `"cargo"` | `"go"` | `"jest"` | `"unknown"`)
- `total: int | None` (total collected/executed tests; `None` if unparseable)
- `passed: int | None`
- `failed: int | None`
- `skipped: int | None` (includes pytest `skipped + xfailed`, cargo `ignored`, go `SKIP`, jest `skipped + todo`, so converting a failing test into `@pytest.mark.xfail` or `#[ignore]` cannot slip past the gate)
- `filtered_out: int` (default `0`; captures cargo `X filtered out` or pytest deselected counts)
- `failed_tests: tuple[str, ...]`
- `failure_signature: str | None`

`parse_verification_metrics(text: str) -> VerificationMetrics`:
- Parses summary lines from:
  - **pytest**: summary line (`N failed, M passed, K skipped, J xfailed, E errors, D deselected` in any order; `total = passed + failed + skipped + xfailed + errors`, `skipped = skipped + xfailed`, `filtered_out = deselected`), plus `collected N items` when present.
  - **cargo test**: sums all `test result: (ok|FAILED). P passed; F failed; I ignored; M measured; X filtered out` blocks (`total = sum(P + F + I)`, `skipped = sum(I)`, `filtered_out = sum(X)`).
  - **go test**: counts `--- PASS:`, `--- FAIL:`, `--- SKIP:` lines (`total = pass + fail + skip`, `skipped = skip`).
  - **jest / vitest**: parses `Tests: ...` summary line (`passed`, `failed`, `skipped`/`todo`, `total`).
  - Fallback: `runner="unknown"`, counts `None`, `filtered_out=0`, `failed_tests=()`.

### Pure `RunHealthMonitor`

`CycleVerificationSample` (frozen dataclass):
- `cycle_number: int`
- `task_id: int`
- `passed: bool`
- `timed_out: bool`
- `initial_duration_seconds: float`
- `suite_runs: int`
- `flake_recovered: bool`
- `commit_skipped_red: bool`
- `metrics: VerificationMetrics`
- `log_path: Path | None`

`HealthAnomaly` (frozen dataclass):
- `kind: str` (`"persistent_red_suite"` | `"verify_slowdown"` | `"chronic_flake"`)
- `trigger_key: str` (stable dedup key, e.g. `f"persistent_red:{sig[:12]}"`, `"verify_slowdown"`, `"chronic_flake"`)
- `summary: str`
- `evidence: dict[str, Any]` (recent durations, baseline median, overlapping failing tests, recent log paths)

`RunHealthMonitor` (in `maintenance.py`, configured from `MaintenanceConfig`):
- Maintains rolling history of `CycleVerificationSample`, `runs_used: int`, `cycles_since_last_run: int`, and `suppressed_keys: set[str]`.
- `record(sample: CycleVerificationSample) -> HealthAnomaly | None`:
  1. Appends `sample` and increments `cycles_since_last_run`.
  2. Returns `None` if `not config.enabled`, `runs_used >= config.max_runs_per_invocation`, or `cycles_since_last_run < config.cooldown_tasks` (when `runs_used > 0`).
  3. Evaluates triggers in priority order (skipping any whose `trigger_key` is in `suppressed_keys`):
     - **`persistent_red_suite`**: Last `persistent_red_threshold` (default 2) recorded cycles all have `not passed` and either share at least one failing test ID in `metrics.failed_tests` (or identical non-empty `failure_signature`), OR all had `commit_skipped_red = True`. Key: `f"persistent_red:{shared_sig}"`.
     - **`verify_slowdown`**:
       - Timeout sub-rule: at least `slowdown_consecutive` (default 2) recorded cycles in this run had `timed_out = True`; OR
       - Relative regression sub-rule: at least 3 prior non-timed-out samples exist to form a baseline rolling median `baseline_median` (computed from samples prior to the current consecutive slow streak), and the last `slowdown_consecutive` (default 2) cycles each satisfy `initial_duration_seconds >= baseline_median * slowdown_ratio` **and** `(initial_duration_seconds - baseline_median) >= slowdown_min_delta_seconds`.
       - A steadily slow repo (e.g., 900s every cycle → ratio `1.0×`) never triggers.
     - **`chronic_flake`**: Among the last 4 recorded cycles (requiring at least 4 samples), at least `chronic_flake_count` (default 3) have `flake_recovered = True`.
  4. Returns the first unsuppressed `HealthAnomaly` (or `None`).
- `mark_attempted(trigger_key: str, *, resolved: bool) -> None`:
  - Increments `runs_used`, resets `cycles_since_last_run = 0`.
  - If `not resolved`, adds `trigger_key` to `suppressed_keys` so the same unfixable condition is never retried in the same run.

## Part 4: Bounded maintenance subsystem (`src/cyclopsctl/maintenance.py` and `src/cyclopsctl/templates/maintenance-prompt.md`)

### Pre-maintenance snapshot and dirty-tree-safe rollback

Because `persistent_red_suite` frequently triggers after tasks skipped committing (leaving pre-existing uncommitted work on disk), maintenance must **never** run `git checkout -- .` or `git clean -fd`.

Implement `capture_maintenance_snapshot(project_root: Path)` and `restore_maintenance_snapshot(project_root: Path, snapshot)` in `maintenance.py` (following the private-index pattern of `src/cyclopsctl/iteration_tree.py`):
- Uses a temporary `GIT_INDEX_FILE` initialized from `HEAD` (when present) plus porcelain entries (excluding `.cyclopsctl/` and secret paths) to `git write-tree`, recording the exact pre-maintenance worktree tree SHA and the set of pre-existing dirty/untracked paths.
- `diff_maintenance_changes(project_root, snapshot)` compares the current worktree against `snapshot` to produce the exact list of paths created, modified, or deleted **by the maintenance agent** (ignoring pre-existing dirty files the agent did not touch).
- `restore_maintenance_snapshot(project_root, snapshot)` restores the worktree back to `snapshot`'s tree SHA (leaving `HEAD`, the operator's git index, `.cyclopsctl/`, secret paths, and all pre-existing uncommitted task work intact, while reverting every edit and removing every file introduced by the maintenance agent).
- If `project_root` is not a git worktree (or snapshot capture fails), maintenance skips safely without invoking an agent and logs a warning.

### Maintenance prompt and JSON contract (`src/cyclopsctl/templates/maintenance-prompt.md`)

Render `{{ maintenance_json }}` containing:
- `anomaly_kind`, `trigger_key`, `summary`, `evidence`
- `verification_command`, `before_metrics` (`total`, `passed`, `failed`, `skipped`, `filtered_out`, `failed_tests`)
- `pre_existing_dirty_paths` (capped list so the agent knows what came from prior tasks)
- Last 150 lines of the latest failing/slow verification log

Strict prompt rules:
- **Allowed:** Fix stale or broken tests, fix real bugs causing persistent failures, eliminate leaked fixtures/timers/subprocesses or genuine test bottlenecks, stabilize flaky tests.
- **Forbidden:**
  - Never delete tests, comment out assertions, add `@pytest.mark.skip` / `xfail` / `#[ignore]` / `.skip()`, or narrow test discovery/filter flags (`pyproject.toml`, `pytest.ini`, `cyclopsctl.toml`, `Cargo.toml` test targets).
  - Never edit `.cyclopsctl/` (including `tasks.json` and `phases/`), `.env`, `current-handover-prompt.md`, or `update-handover-prompt.md`.
  - If the suite is simply a large, healthy project with no safe speedup (or if fixing requires product decisions / deleting tests), make no edits and return `"no_safe_fix"`.
- Reply with only one JSON object (one repair turn if malformed, matching `_recovery_exchange`):

```json
{
  "action": "fixed",
  "diagnosis": "Updated 6 stale completed_cycles assertions and 2 banner assertions after task-budget migration."
}
```

- `action`: `"fixed"` or `"no_safe_fix"`.
- `diagnosis`: non-empty string, 1 to 500 characters.

### Mechanical test-integrity gate (`evaluate_maintenance_gate` & shared `detect_test_weakening_in_diff`)

After the maintenance agent returns (with `.cyclopsctl/phases/` and `tasks.json` byte-snapshot guards enforced identically to `recovery.py`):

1. If `action == "no_safe_fix"`, restore `snapshot` (discarding any stray edits), log outcome `"no_safe_fix"`, suppress `trigger_key`, and return.
2. Compute `changed_paths = diff_maintenance_changes(project_root, snapshot)`.
   - If any changed path is forbidden (`.cyclopsctl/`, `.env`, handover files, `cyclopsctl.toml`), reject with reason `"forbidden_path_modified"` and restore `snapshot`.
   - If `changed_paths` is empty, reject with reason `"no_changes"` and return.
   - Run `detect_test_weakening_in_diff(...)` (shared with Part 2's `verify-fix` check): reject added lines that weaken test-runner config (`addopts`, `norecursedirs`, `testpaths` narrowing in `pyproject.toml`/`pytest.ini`/`setup.cfg`) or introduce new skip/ignore directives (`@pytest.mark.skip`, `@pytest.mark.xfail`, `pytest.skip(`, `#[ignore]`, `.skip(`, `t.Skip(`) inside test files; if detected, reject with reason `"test_weakening_detected"` and restore `snapshot`.
3. Re-run `config.verification`'s command once via `run_verification_command` (log: `.cyclopsctl/logs/maintenance-verify-<n>.log`) and parse `after_metrics = parse_verification_metrics(...)`.
4. Enforce non-regression rules:
   - **Never fewer tests:** If `before_metrics.total is not None` and (`after_metrics.total is None` or `after_metrics.total < before_metrics.total`), reject (`"test_count_decreased"`) and restore `snapshot`.
   - **Never more skips/ignores/filtered tests:** If `before_metrics.skipped is not None` and (`after_metrics.skipped is None` or `after_metrics.skipped > before_metrics.skipped`), reject (`"skipped_tests_increased"`) and restore `snapshot`. Same if `after_metrics.filtered_out > before_metrics.filtered_out`.
   - **Unknown runner guard:** If `before_metrics.runner == "unknown"` and `anomaly.kind == "verify_slowdown"`, require no deleted test files and no test-line count decrease; otherwise reject (`"unverifiable_test_integrity"`).
   - **Anomaly-specific improvement check:**
     - `persistent_red_suite`: must pass (`after.passed`) OR strictly reduce `after_metrics.failed < before_metrics.failed` with zero new failing test IDs not present in `before_metrics.failed_tests` (requiring `after.passed` when `before_metrics.failed is None`).
     - `verify_slowdown`: must pass (`after.passed`) and either clear a prior timeout or achieve `after.duration_seconds <= before_duration * 0.80` (at least 20% faster).
     - `chronic_flake`: must pass (`after.passed`) on the first run with no flake retry.
5. **On gate pass:**
   - Keep the edits on disk.
   - If `config.git.commit_per_task` is enabled and `git_author_ident_configured(project_root)` is true, commit `changed_paths` with subject `chore(cyclopsctl): <truncated diagnosis>` and trailer `Cyclopsctl-Maintenance: <anomaly.kind>` **only** when none of `changed_paths` overlap `snapshot.pre_existing_dirty_paths` (so pre-existing uncommitted task work is never mixed into the maintenance commit; if overlap exists, keep the verified fix on disk and log `"maintenance verified on disk; commit skipped due to pre-existing dirty overlap"`).
   - Clear `prior_red_signature` and `known_baseline_failures` if `after.passed` (or update `known_baseline_failures` to remaining failures if partially reduced) so the next normal cycle gets fresh verification state.
6. **On gate rejection or agent error (non-interrupt):**
   - Restore `snapshot`, suppress `trigger_key`, log rejection reason, and continue the run normally.
   - `RunInterruptedError` (Ctrl+C / desk stop) propagates immediately without restoring or suppressing.

## Part 5: Loop wiring, logging, and operator visibility

1. **Loop hook (`src/cyclopsctl/loop.py`):**
   - Instantiate `RunHealthMonitor(config.maintenance)` at the start of `_run_cycle_loop`.
   - After each normal local cycle with orchestrator verification (excluding `--dry-run`, cloud tasks, scored-loop attempts, and `"reopened"` turns), feed a `CycleVerificationSample` to `monitor.record(...)`.
   - If an anomaly fires and `_maintenance_should_invoke(...)` is true (enabled, not dry-run, and `api_key` present or `run_maintenance_fn` injected):
     - Emit `CycleLogger` warning `"Starting maintenance agent (...)"` and persist `phase="maintenance"` in `RunStateTracker`.
     - Run `run_maintenance(...)`.
     - Call `monitor.mark_attempted(anomaly.trigger_key, resolved=(outcome.status == "applied"))`.
     - Increment `result.maintenance_runs += 1` (without touching `tasks_remaining` or `result.completed_tasks`).
     - Emit `CycleLogger` warning with outcome (`applied`, `no_safe_fix`, `rejected`, `capped`, `error`) and diagnosis.
2. **Audit log & facts (`src/cyclopsctl/maintenance.py`):**
   - Append one JSON line per attempt to `.cyclopsctl/logs/maintenance.jsonl` (`time`, `tag`, `anomaly_kind`, `trigger_key`, `status`, `rejection_reason`, `diagnosis`, `before_metrics`, `after_metrics`, `changed_paths`, `committed`, `agent_id`, `run_id`).
   - Record one runtime fact via `record_runtime_fact(..., extra_tags=("maintenance",))`.
3. **CLI & TUI (`src/cyclopsctl/cli.py`, `src/cyclopsctl/tui.py`, `src/cyclopsctl/loop.py`):**
   - Add `maintenance_runs: int = 0` on `RunLoopResult`.
   - Include `maintenance_runs` in the post-run stderr banner parenthetical when non-zero (alongside `reopen_attempts` / `recovery_attempts`).
   - Show `maintenance` phase cleanly in `RichCycleLogger` (without breaking existing cycle steps or summary table).

## Files

| File | Role |
|---|---|
| `src/cyclopsctl/git_summary.py` | `capture_worktree_content_digest`, `worktree_contents_changed_since` |
| `src/cyclopsctl/verification.py` | `flake_retry` and `escalate_new_regressions` config flags, `extract_failure_signature`, `extract_failing_test_files`, `new_failures`/`preexisting_failures` sections in `build_verification_fix_prompt` |
| `src/cyclopsctl/task_commit.py` | `extra_allowed_paths` on `plan_task_commit`, `is_test_or_fixture_path` |
| `src/cyclopsctl/config.py` | `MaintenanceConfig`, `parse_maintenance_config`, `--no-maintenance` wiring |
| `src/cyclopsctl/maintenance.py` | `VerificationMetrics`, `parse_verification_metrics`, `detect_test_weakening_in_diff`, `RunHealthMonitor`, `HealthAnomaly`, private-index snapshot/restore, `evaluate_maintenance_gate`, `run_maintenance`, `maintenance.jsonl` logger |
| `src/cyclopsctl/templates/maintenance-prompt.md` | Prompt for the bounded run-health maintenance agent |
| `src/cyclopsctl/loop.py` | Unchanged-tree fix skip, deterministic failure-signature flake skip, `verify_fix_allowed_paths` preservation, `known_baseline_failures` regression split & `recovery.py` escalation, `run_kind` logging, between-cycles `RunHealthMonitor` + `run_maintenance` hook, `RunLoopResult.maintenance_runs` |
| `src/cyclopsctl/logging.py` | Optional `run_kind` on `log_suite_start` / `log_suite_result` |
| `src/cyclopsctl/tui.py` | Distinct flake vs. fix re-run step labels, accurate `verify-fix` phase timing, `maintenance` phase display |
| `src/cyclopsctl/cli.py` | `--no-maintenance` on `run` and `launch`, banner count for `maintenance_runs` |
| `cyclopsctl.toml.example` | Document `[verification] flake_retry`, `escalate_new_regressions`, and commented `[maintenance]` table |

## Tests

Pytest only, with fake agents and temporary git repos (no live SDK calls):

- **Content-aware digest (`tests/test_verification.py` / `tests/test_git_summary.py`):** Modifying an already-dirty tracked file changes `capture_worktree_content_digest`; leaving all files untouched keeps it identical; `.cyclopsctl/` writes are ignored.
- **Verification waste cuts (`tests/test_flake_retry.py`, `tests/test_verification.py`):**
  - `verify-fix` agent making zero edits skips the post-fix re-run.
  - `verify-fix` agent editing an already-dirty file **does** trigger the post-fix re-run.
  - Identical `FAILED ...` signature on Cycle 2 skips the flake retry; a new failing test ID re-enables the flake retry; `[verification] flake_retry = false` disables flake retries.
- **In-cycle regression prevention (`tests/test_task_commit.py`, `tests/test_verification.py`, `tests/test_maintenance_loop.py`):**
  - `verify-fix` updating a failing test file outside `task.paths` (e.g., `tests/test_e2e.py`) passes post-update path-breach checks and is included in the task's git commit when verification passes without weakening tests.
  - `verify-fix` attempting to add `@pytest.mark.skip` or editing an unrelated non-test production file outside `task.paths` is **not** granted `verify_fix_allowed_paths`.
  - When Cycle 2 has 0 new failures (all failures already in `known_baseline_failures`), both flake retry and `verify-fix` are skipped immediately.
  - When a task introduces new failing test IDs that remain red after `verify-fix` under `on_failure = "continue"`, `run_recovery` is invoked with `kind="new_verification_regression"` and `incident_key=f"regression:{task_id}"`; when recovery resolves it, verification re-runs and the task commits cleanly; when recovery halts/caps, `on_failure = "continue"` still continues without aborting the run.
- **Dashboard & logging labels (`tests/test_tui.py`, `tests/test_logging.py`):** `run_kind="flake"` renders `flake re-run`, `run_kind="fix"` renders `fix #1 re-run`, and `log_suite_result` does not prematurely switch `state.phase` to `"verify-fix"` before a flake retry.
- **Metrics parsing (`tests/test_maintenance.py`):** `parse_verification_metrics` parses pytest (`passed`/`failed`/`skipped`/`xfailed`/`deselected`), cargo test (multi-binary totals + `ignored` + `filtered out`), go test, jest/vitest, and unknown output safely.
- **Health monitor triggers (`tests/test_maintenance.py`):**
  - Steady slow suite (e.g., 600s × 10 cycles) never triggers `verify_slowdown`.
  - Relative slowdown (`2.0×` median AND `+120s` for 2 consecutive cycles) and 2 timeouts trigger `verify_slowdown`.
  - 2 consecutive red cycles with overlapping failing tests trigger `persistent_red_suite`; unrelated single-cycle failures do not.
  - 3 of 4 flake-recovered cycles trigger `chronic_flake`.
  - Cooldown, `max_runs_per_invocation`, and per-key suppression after unresolved attempts all hold strictly.
- **Mechanical gate & dirty-tree rollback (`tests/test_maintenance.py`):**
  - Decreasing `total` test count, increasing `skipped`/`xfailed`/`ignored`/`filtered_out`, adding `@pytest.mark.skip`, modifying `cyclopsctl.toml`/`pyproject.toml` filters, or failing to improve the anomaly all reject and restore the exact pre-maintenance snapshot **without** clobbering pre-existing uncommitted task files.
  - `"no_safe_fix"` reverts stray edits, suppresses `trigger_key`, and exits cleanly.
  - Passing fix on a clean subset commits only maintenance's changed paths with `Cyclopsctl-Maintenance:` trailer; passing fix overlapping a pre-existing dirty file keeps the fix on disk and skips commit safely.
  - Unauthorized edits to `tasks.json` or `.cyclopsctl/phases/` are restored.
- **Loop integration & CLI (`tests/test_maintenance_loop.py`, `tests/test_config.py`):**
  - Simulated 2-cycle pre-existing red baseline skips `verify-fix` on Cycle 2, triggers maintenance after Cycle 2, repairs the broken tests without touching `tasks.json` or spending `--tasks`, logs `.cyclopsctl/logs/maintenance.jsonl`, and Cycle 3 passes verification on the first run and commits cleanly.
  - `[maintenance]` and new `[verification]` config validation reject unknown keys and invalid ranges; `--no-maintenance` disables maintenance while keeping Parts 1 and 2 active.

## Acceptance

- `python -m pytest` passes with zero regressions across existing verification, task-commit, loop, TUI, logging, config, and CLI tests.
- Replaying a Task 9–style banner change (where `tests/test_e2e.py` is outside `task.paths`) lets `verify-fix` update `tests/test_e2e.py`, keeps the fix past the post-update path-breach check, and commits it with Task 9 on a green suite.
- Replaying a Task 6–style regression (new failures left red after `verify-fix` under `on_failure = "continue"`) escalates to `recovery.py` before closing the task, repairing the regression before it can poison subsequent tasks.
- Replaying a 3-task run on an already-broken baseline skips redundant re-runs on Cycles 1–2, triggers `persistent_red_suite` maintenance after Cycle 2, passes the mechanical test-integrity gate, and leaves Cycle 3 green and committed.
- Replaying a steady 10-minute suite never triggers maintenance; replaying a maintenance agent that tries to cheat by adding `@pytest.mark.skip` or deleting a test is mechanically rejected, reverted without losing prior uncommitted work, and the run continues safely.
