# Orchestrator-owned verification and host-pressure recovery

Overnight runs on large projects (a Bevy/Rust workspace with ~20 integration test binaries) were failing for one compound reason: every implementation agent ran the full `cargo test` two to four times per cycle (10–12 min each), the update agent ran it again, the exported `CARGO_BUILD_JOBS` was *higher* than the project's own `.cargo/config.toml`, and when RAM ran out the local `cursor-sdk-bridge` node process died (`ReadError: [WinError 10054]`). The retry then relaunched the bridge but left the old cargo/rustc/link.exe tree running, so the fresh agent started a second build on an already exhausted host and the bridge died again until the retry budget was gone.

This document covers the pieces that close that loop.

## `[verification]` — cyclopsctl runs the full suite

| Setting | Default | CLI | Meaning |
|---------|---------|-----|---------|
| `run_by` | `"orchestrator"` | `--verification-run-by` | `orchestrator`: cyclopsctl runs the suite once per cycle; `agent`: legacy behaviour (agent runs it at most once); `off`: nobody runs it |
| `command` | handover `## Verification` block | `--verification-command` | Full verification command |
| `every_n_cycles` | `1` | — | Only run on every Nth cycle |
| `timeout_minutes` | `30` | `--verification-timeout-minutes` | Kill the run after this long; `0` disables |
| `max_fix_attempts` | `1` | — | Same-agent fix follow-ups after a red run |
| `on_failure` | `"continue"` | — | `continue`: task still marked done, runtime fact records the red suite; `stop`: raise `VerificationFailedError` |
| `flake_retry` | `true` | — | Strict bool; `false` skips the immediate flake repeat (see `verification-waste-cuts.md`) |
| `escalate_new_regressions` | `true` | — | Strict bool; one `run_recovery` for new regressions under `on_failure = "continue"` (`in-cycle-regression.md`) |
| `mode` | `"targeted"` | — | `"targeted"` or `"full"`; tier scheduling fields below (`verification-tiers.md`) |
| `targeted_command` | `""` | — | Targeted-cycle command; empty uses `command` / handover block |
| `full_every_n_cycles` | `5` | — | Full suite every N cycles in targeted mode (≥ 0) |
| `full_on_tag_complete` | `true` | — | Full suite when the tag queue empties (targeted mode) |

Two-tier key semantics and validation are documented in `verification-tiers.md`. Per-cycle planning and execution live in `cycle_verification.py` (re-exported from `loop.py`); see `cycle-verification.md`.

## Two-tier verification (`mode = "targeted"`)

With `run_by = "orchestrator"` (default), each cycle after implementation calls `resolve_verification_plan` (`verification.py`) using:

- the task's declared `paths` and the porcelain diff for the cycle;
- `verification_tier_state["completed_since_full"]` (incremented after a targeted or docs-only skip, reset to `0` after a full run).

| Tier | When | Command |
|------|------|---------|
| **Targeted** | `mode = "targeted"` and no full-suite trigger fired | Auto-derived or templated narrow command (below) |
| **Full** | `mode = "full"`, or `completed_since_full + 1 >= full_every_n_cycles` when that value is `> 0`, or production changes with no matching tests | Full `command` / handover `## Verification` |
| **Skip** | Only bookkeeping docs changed (`docs/`, root markdown, valid `ai-context/topics/<id>.md`) | No subprocess; counter still increments toward the next periodic full run |

**Auto-mapping** inspects the full verification command to detect `pytest`, `cargo test`, `go test`, or `jest`/`vitest`, then resolves test files from task paths plus changed files (companion tests, `tests/test_<module>.py` heuristics, crate-local tests, etc.). A non-empty `targeted_command` overrides: without `{files}` the template runs verbatim; with `{files}` the placeholder is replaced by the resolved file list (pytest capped at 200 paths). When production source changed but zero tests match, the plan **falls back to full** rather than skipping silently.

**Periodic and tag-final full runs:** `full_every_n_cycles = 0` disables only the periodic trigger; `full_on_tag_complete = true` still schedules a full suite before the tag can close green when the last cycle was not already full (`_run_tag_final_verification` in `cycle_verification.py`). Dashboard suite labels distinguish targeted, full, and tag-final runs (`format_suite_step_label` in `tui.py`).

Flow inside `_run_single_cycle` (`loop.py`):

1. Implementation phase finishes; handover guard and state snapshot run as before.
2. `_run_orchestrator_verification` resolves the command (`[verification] command`, else `bootstrap._verification_command_from_existing_handover`) and calls `verification.run_verification_command`:
   - `shell=True` subprocess at `BELOW_NORMAL_PRIORITY_CLASS` (`os.nice(10)` on POSIX) so the desktop stays usable, with `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW` on Windows so the build has its own hidden console and cannot be stalled by a frozen operator terminal;
   - assigned to a memory-capped Job Object when `[resources] max_memory_gb` is set (same cap and per-process cap as the agent tree);
   - stdout/stderr to `.cyclopsctl/logs/verify-cycle-N.log` (`-fixK` suffix for re-runs). `unique_verification_log_path` appends `-r2`, `-r3`, … when the file already exists, so a retried cycle never overwrites the log of the attempt that caused the retry; only the last 6 000 characters are kept in memory;
   - polled every 2 s so an operator Ctrl-C (`RunInterruptController.stop_requested`) kills the tree instead of waiting; on timeout the tree is killed with `taskkill /T` (own hidden console, 30 s bound) + `process_tree.kill_descendants`.
   - Before/after the run `CycleLogger.log_suite_start` / `log_suite_result` emit `suite_start` / `suite_result` JSONL events (command, attempt, timeout, log path, verdict, elapsed, `run_kind`). `RichCycleLogger` maps them onto the dashboard step **Full verification (cyclopsctl) · running 4m 35s · verify-cycle-N.log** (hidden until the suite starts; `OPTIONAL_STEPS`), so a 30-minute `cargo test` is visibly alive rather than a stuck "Snapshot handover". Flake and fix re-runs use distinct step labels (`flake re-run`, `fix #N re-run`); see `verification-run-kind.md`. A red run leaves the step running through the `verify-fix` follow-up and the re-run; `log_handover_snapshot("before")` closes it when the cycle continues red.
3. Green → `state.json` phase `verify`, event `verification passed`; the update phase follows.
4. A finished non-zero exit (no timeout, interrupt, or launch error) may run once more before any fix agent when `flake_retry` is true and the failure signature is new or unknown relative to `prior_red_signature` from the previous verified cycle (`verification-waste-cuts.md`). The repeat writes `.cyclopsctl/logs/verify-cycle-N-flake.log` (`-r2` when that name exists, same suffix rule as `unique_verification_log_path`) with `run_kind="flake"`. The dashboard suite step shows **flake re-run**, not a `-fixN` attempt. A pass skips `run_verify_fix` and records a runtime fact tagged `verification` and `flaky`: `Task <id>: verification failed once and passed on an immediate rerun with no agent fix.` A second failure is what the fix loop sees. The re-run after a fix attempt is not flake-retried. `run_by` `agent` and `off` never enter this function. Cloud cycles do not call it.
5. Red after that repeat → `build_verification_fix_prompt` (task id, attempt N/M, `result.describe()`, log path, output tail; optional `new_failures` / `preexisting_failures` sections — see `verification-failure-signatures.md`) is sent on the **same agent** via `CycleSession.run_verify_fix(...)`. `BudgetConfig.phase_timeout_minutes` treats `verify-fix` like `implementation` so the fix gets the long budget. The fix round gets the same recovery as implementation: instant-rejection resend with backoff and one same-agent continue (`VERIFY_FIX_RUN_ERROR_CONTINUE_PROMPT`) after an empty-detail drop. The suite is re-run after each fix unless `worktree_contents_changed_since` is `False` for the fix turn (`verification-waste-cuts.md`).
   - **A dead fix agent is not fatal.** If the follow-up still raises `AgentRunError` (bridge stream drop such as `WritableIterable is closed`, budget breach, backend refusal), `_run_orchestrator_verification` logs `Verification fix agent run failed; cyclopsctl keeps the cycle going …`, records a runtime fact (`verification`, `drop` tags), re-runs the suite to capture whatever state the agent left, and then applies `on_failure` as usual. Only an operator interrupt propagates. Before this, a 44-minute fix round that dropped ended the whole overnight run with exit code 2 even though the implementation was finished and `on_failure = "continue"` was set.
6. Still red after `max_fix_attempts` → runtime fact (`verification`, `failing` tags), then `continue` or `stop`.

The handover renders the matching rule: with `run_by = "orchestrator"`, `render_test_budget_block` / `implementation_rules` say **"Do not run the full `<cmd>` — cyclopsctl runs it once after your implementation"**; with `agent`, the old "at most once" wording is kept (`HandoverTestBudget.orchestrator_runs_verification`). The bundled `ai-context` / `update-handover` templates and the cursor rule were reworded the same way.

## Host detection (`host.py`) and derived defaults

`host.memory_status()` (`GlobalMemoryStatusEx` on Windows, `/proc/meminfo` on Linux, `sysconf` fallback) and `logical_cpus()` feed:

- `resources.default_build_jobs()` = `min(cpus // 2, RAM / 3 GB)`, at least 1 (32 CPUs / 32 GB → 10, not 16).
- `resources.project_build_jobs_limit()` reads `.cargo/config.toml` `[build] jobs`; `effective_build_jobs` never exceeds it, because the exported `CARGO_BUILD_JOBS` would otherwise *override* the project author's lower limit.
- `resources.default_max_memory_gb()` = 65 % of RAM on Windows hosts with ≥ 8 GB, else `None`; `max_memory_gb = 0` disables. `max_process_memory_bytes` (half the cap) becomes `JOB_OBJECT_LIMIT_PROCESS_MEMORY` so one runaway `link.exe` dies before starving the tree.
- The run-start log line now reads `Host: 32 CPUs / 32 GB RAM (18 GB free); run budgets: …; resource caps: …; verification: …`.

## Bridge death handling (`sdk_bridge.py`, `process_tree.py`, `loop.py`)

- `_terminate_process`: when the bridge has **already exited**, `taskkill /T` on its pid is a no-op, so it calls `process_tree.kill_descendants(pid)`. Orphans keep the dead parent pid (Toolhelp32 `th32ParentProcessID` / `ps -o ppid`), so cursor-agent, shells, cargo, rustc and link.exe are found and killed deepest-first. `recover_managed_bridge` → `bridge.close()` therefore reaps the old build tree before launching a new bridge.
- `_BRIDGE_CONNECT_FAILURE_HINTS` now includes `readerror`, `forcibly closed`, `10054`, `connection reset`, `remoteprotocolerror`.
- `_run_cycle_with_retry` counts bridge deaths per cycle:
  - each death records a runtime fact (`bridge`, `resources` tags) with the host summary;
  - after recovery it calls `host.wait_for_memory_headroom` (imported in `loop` as `_wait_for_memory_headroom`) — polls `memory_status()` every 5 s until ≥ 25 % of RAM is free, bounded at 5 min, never blocks when memory is unknown;
  - after `MAX_BRIDGE_DEATHS_PER_CYCLE` (2) it raises `_host_pressure_error(exc)` — the original `AgentRunError` rewrapped with an actionable message (lower caps, let cyclopsctl own verification, task is still pending) instead of starting agent #3.
- When the failed attempt left edits on disk (`exc.work_in_progress`), the retry prompt is prefixed with `_resume_after_drop_note`: inspect `git status`/`git diff --stat`, continue from that state, targeted tests only.

## Stale template refresh at launch (`launcher.py`, `workflow_gen.py`)

`run_launch` calls `refresh_stale_workflow_at_launch` right after `prepare_launch_workspace`. New `ai-context.md` staleness reasons: `lowest numeric`, `**DO:** Rewrite current-handover-prompt.md`, and `ai_context_rules_run_full_tests` (a test command mentioned in the rules blocks without a negation or a targeted/cyclopsctl-runs hint). `refresh_stale_workflow_files` uses `merge_ai_context_rules` for `ai-context.md`: only `## Rules (DO NOT UPDATE)` … up to `## Conventions` is replaced; conventions, architecture and project memory are preserved verbatim. Backups (`<file>.bak`) and the foreign-file guard are unchanged.

## Durable logs

`config._resolve_cycle_log` defaults `cycle_log` to `.cyclopsctl/logs/cycles.jsonl` (`""` disables). `cli._run_command` also installs a `logging.FileHandler` for the `cyclopsctl` logger at `.cyclopsctl/logs/cyclopsctl.log` (INFO+) and `sdk_bridge.configure_bridge_log_path(.cyclopsctl/logs/bridge.log)`, which receives every bridge stderr line and the bridge exit code. `compose_agent_prompt` logs the composed prompt size and warns above 60 000 characters; `doctor.check_ai_context_size` flags an `ai-context.md` above the truncation limit.

`prompt.load_ai_context` now strips every `## Project Memory` section (`memory.strip_project_memory_section` removes all occurrences, not only the first) **before** applying `ai_context_max_chars`. Previously a long memory log in the middle of the file counted against the limit and pushed later sections (e.g. "Where Things Live") past the cut. Facts reach the prompt through `.cyclopsctl/memory/facts.jsonl` selection instead. The doctor size check measures the stripped length, i.e. what is actually attached.

## Modules

| Module | Role |
|--------|------|
| `verification.py` | `VerificationConfig`, `parse_verification_config`, `run_verification_command`, `VerificationResult`, `build_verification_fix_prompt`, `VerificationFailedError`, `extract_failure_signature`, `extract_failing_test_files` (see `verification-failure-signatures.md`) |
| `host.py` | `memory_status`, resource summary helpers, memory-headroom constants and `wait_for_memory_headroom` (see `host-headroom.md`) |
| `process_tree.py` | `snapshot_processes`, `descendant_pids`, `kill_descendants` |
| `loop.py` | `_run_orchestrator_verification` (waste cuts, `run_kind`), `verification_baseline` in `_run_cycle_loop`, `_host_pressure_error` (`is_host_pressure`), `_resume_after_drop_note`, bridge-death counting and headroom wait import in `_run_cycle_with_retry` |
| `resources.py` | RAM-aware `default_build_jobs`, `default_max_memory_gb`, `project_build_jobs_limit`, `max_process_memory_bytes` |
| `job_object.py` | `JOB_OBJECT_LIMIT_PROCESS_MEMORY` via `max_process_memory_bytes` |
| `sdk_bridge.py` | orphan sweep in `_terminate_process`, `configure_bridge_log_path`, `_append_bridge_log` |
| `workflow_gen.py` | `ai_context_rules_span`, `ai_context_rules_run_full_tests`, `merge_ai_context_rules` |
| `launcher.py` | `refresh_stale_workflow_at_launch` |

## Tests

- `tests/test_verification_tiers.py` — two-tier defaults, `resolve_verification_plan` triggers, tag-final gate, invalid tier keys
- `tests/test_verification.py` — config parsing, real subprocess runner (pass/fail/timeout/interrupt/launch error), loop wiring (single run, bounded fix follow-up, `on_failure`, `run_by = "agent"`, handover wording)
- `tests/test_flake_retry.py` — ordinary exit 1 then 0 skips the fix agent and records the flaky fact; exit 1 twice calls the fix agent and does not flake-retry the post-fix re-run; zero-edit verify-fix skips post-fix re-run; timeout, interrupt, and launch failure do not repeat; `-flake-r2` when the flake log exists; `flake_retry = false`; `agent` and `off` do not retry
- `tests/test_verification.py` (loop section) — cross-cycle flake skip when failure signatures match; flake re-enabled when a new test id fails
- `tests/test_host_process.py` — memory status, descendant discovery after parent exit, real orphan kill
- `tests/test_retry.py` — `10054` classification, two-deaths stop, memory-headroom wait, resume note
- `tests/test_workflow_staleness.py` — legacy `ai-context.md` reasons, rules-only merge, launch refresh
- `tests/test_resources.py` — RAM-bounded jobs, `.cargo/config.toml` clamp, default memory cap
- `tests/test_sdk_bridge.py` — orphan sweep for a dead bridge, bridge log, per-process cap plumbing

`tests/conftest.py` stubs `loop.run_verification_command` for every test unless marked `real_verification`, so loop tests never spawn a nested pytest.
