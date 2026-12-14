# Iteration mode (scored loop)

Iteration adds a measure → plan → implement loop on a tag: cyclopsctl runs a project command, stores a numeric **score**, and a planner agent may append the next **attempt** tasks from that number. The loop stays **off** unless the operator opts in. Product rules: `docs/archive/prd-iteration.md`.

Config keys and validation live in `docs/setup/iteration-config.md` (not repeated here).

## Turning the loop on

Before PRD parse, cyclopsctl scans the PRD for iteration signals (headings such as “Iteration”, phrases such as “score loop” or “leaderboard”). When the scan matches and there is no stored answer for this tag and PRD hash, it asks once:

```text
This PRD describes a scored loop (<evidence>). After the scaffold tasks, measure a command and add further tasks from the number? [y/N]:
```

Default is **no**. `--yes` on `launch` / `init` / `bootstrap` does not answer this question. Use **`--iterate`** or **`--no-iterate`** to force yes or no on non-interactive runs. Details: `docs/tasks/iteration-capability-prompt.md`, `docs/cli/iteration-capability-flags.md`. The choice is stored in `.cyclopsctl/tasks/capability-choices.json` (`allowIteration`).

When the loop is on, parse writes **scaffold** tasks (no `attempt` field) plus one **objective** for the tag. It does not write later attempts; those come from the planner.

## Objective (`.cyclopsctl/tasks/objectives.json`)

One objective per tag records:

- **measure** command and optional **check** (must exit 0 before later stages) and **screen** (runs after a passing check, before measure, into the same measure log)
- **direction** (`max` or `min`) and optional **target** score
- Caps copied at parse time when the PRD JSON omits them: **maxAttempts**, **plateau**, **maxFailures**, **confirmRuns** (default `1`), **minDelta** (default `0.0`), **maxCost** (default omitted / no budget stop); optional **deadline**
- **status** (`pending` → `running` → `done` or `stopped`), **measurements** (each may carry optional **cost** from measure stdout JSON), and **best** (winning score, tree sha, measurement index)

Schema and persistence: `docs/tasks/iteration-objectives.md`.

## What the run loop does

```
Scaffold tasks  →  full cycle (verify, update, commit as today)
        ↓
All scaffold done → measure (optional check → optional screen → measure) → score saved
        ↓
Candidate not strictly better than best (incl. minDelta margin)?  →  restore worktree from best tree (see below)
        ↓
Stop rule matched?  →  finished (exit 0, Task ID 0 handover)
        ↓
Else planner adds deferred attempt tasks → promote lowest ready → implement
        ↓
Repeat until finished, stopped, or operator interrupt (Ctrl+C does not restore)
```

`advance_iteration` owns measure, plan, promote, and stop evaluation. `run_cycles` calls it after each successful **attempt** task and when the queue is idle past phase and cloud holds, including when `--cycles` was spent on the scaffold (`docs/tasks/iteration-advance.md`, `docs/tasks/iteration-cycle-hook.md`). Launch defaults that cycle question to the pending scaffold count.

| Task kind | Verify / update / per-task commit |
|-----------|-----------------------------------|
| Scaffold (no `attempt`) | Normal cyclopsctl cycle |
| Attempt (`attempt` ≥ 1) | Skipped for that task |

One **measurement** runs after an entire attempt round (all tasks sharing the same `attempt` value), not after each task.

Measure logs: `.cyclopsctl/logs/iteration-measure-<n>.log` (confirmation-only reruns use `iteration-measure-<n>-confirm-<k>.log`). Audit trail: `.cyclopsctl/logs/iteration.jsonl` (`docs/tasks/iteration-audit-log.md`).

## Strict improvement, confirmation, and cost

**Strict improvement** uses `is_strict_improvement` with the objective's **minDelta**: for `max`, the score must exceed `best.score + minDelta`; for `min`, it must be below `best.score - minDelta`. The first ever measurement has no `best` and always counts as improving when it scores.

When **confirmRuns** is greater than `1` and the initial measure scores a strict improvement, cyclopsctl runs the **measure** command only `confirmRuns - 1` more times (check and screen are not repeated). If every run scores, the saved record's **score** is the **median** of all scored runs, **samples** lists them in order, and **cost** is the sum of each run's reported `cost` (`None` when no run reported one). Any failed confirmation yields `ok: false` with `confirm failed:` and does not update `best`. Detail: `docs/tasks/iteration-measure-confirm.md`.

Measure stdout may include a finite non-negative **cost** in the scored JSON; invalid or missing `cost` is stored as `None` and does not fail the measure. Cumulative **total_cost** across all measurements (success and failure) is compared to **maxCost** for the **budget** stop reason.

## Winning ref and kept tree

A strict improvement updates `best` and writes git ref `refs/cyclopsctl/best/<tag>` from a private index (porcelain). **`HEAD` does not move.**

After the first measurement, any result that is **not** a strict improvement restores project files to `best.tree` when it exists: in-tree files are reset, attempt-added files are removed; `.cyclopsctl`, secrets, `HEAD`, and the index are untouched. Ctrl+C and interrupt paths do not restore.

Implementation: `docs/tasks/iteration-winning-tree.md`, `docs/tasks/iteration-worktree-restore.md`.

## Automatic stop reasons

After each saved measurement, the **first** matching rule sets `status=done` and records `reason`:

| `reason` | When |
|----------|------|
| `attempts` | Measurement count ≥ `maxAttempts` (wins ties with other rules) |
| `failures` | Trailing failed measurements ≥ `maxFailures` |
| `target` | This measurement strictly improved `best` and the updated `best` meets `target` |
| `budget` | `maxCost` is set and `total_cost(measurements)` ≥ `maxCost` (sums `cost` on ok and failed records) |
| `plateau` | Enough successful non-improving scores in a row ≥ `plateau` (failures skipped) |
| `deadline` | Wall-clock deadline reached |
| `planner` | Two planner replies in a row added no valid tasks (“barren”) |
| `baseline_timeout` | Attempt 0 baseline `check` or `screen` still timed out after automatic timeout calibration escalation (`status=stopped`, no `maxFailures` burned) |

Precedence among automatic rules on each saved measurement is **attempts** → **failures** → **target** → **budget** → **plateau** → **deadline** (`matching_stop_reason` in `iteration_objectives.py`). Full streak math: `docs/tasks/iteration-stop-rules.md`.

`cyclopsctl iterate stop` sets `stopped` / `operator` instead. Detail and streak math: `docs/tasks/iteration-stop-rules.md`.

## Research and Lean track

Optional fields on the tag objective (from PRD parse JSON and `[iteration]` defaults when omitted) support verification-heavy loops:

| Field | Role |
|-------|------|
| **protectedPaths** / `protected_paths` | POSIX globs for assets that must not change between measure steps. On attempt ≥ 1, measure pre-checks the worktree against `best.tree` (or `baseline_tree` when no best yet); violations skip check, screen, and measure with `protected path modified:`. Not checked on the first measurement (`n == 0`). Detail: `docs/tasks/iteration-measure-stages.md`, `docs/tasks/iteration-protected-paths.md`. |
| **preservePaths** / `preserve_paths` | Globs kept across winning-tree restore and iteration commits; excluded from planner diffstat code counts (footer lists preserved artifact touches). Baseline tree snapshot at first measure omits these paths. |
| **checkTimeoutSeconds** / **screenTimeoutSeconds** | Per-stage wall clocks for check and screen only. Fallback: matching `[iteration]` keys, then `measure_timeout_seconds`. On Attempt 0 (baseline), a check/screen timeout below `measure_timeout_seconds` is probed once at an escalated timeout (`min(ceiling, max(3×, +60s))`); if the probe passes, the stage timeout is calibrated to `ceil(T_base × 1.5)` and saved without consuming `maxFailures`, and if it still times out the loop stops with `stopped` / `baseline_timeout`. Measure and confirm-on-win reruns always use `measure_timeout_seconds`. |
| **pivotAfter** / `pivot_after` | Plateau streak at which the planner prompt injects a stagnation-pivot section (`iteration-plan-hypothesis.md`). Should be `< plateau`. |
| **domain** | `default`, `research`, or `lean` — selects bundled planner domain guidance (`iteration-domain-prompts.md`) and implementation handover snippets. |

Measure stdout JSON may include **valid** (bool) and **constraints** (object of string → bool). Parsed values are stored on successful measurements. `valid: false` (or any `false` constraint) does not update `best`, skips confirm-on-win reruns, and still keeps `score`, `parts`, and the measure log. `cyclopsctl iterate status --format plain` prints `Latest validity: invalid (...)` when the latest ok measurement failed validity.

The planner may return **hypothesis** and **strategy** (optional strings, ≤ 500 chars). Valid pairs are copied to `.cyclopsctl/iteration-planner-meta.json` and onto the next measurement; implementation handovers read them (`iteration-plan-hypothesis.md`, `iteration-implementation-prompt.md`).

**Lean 4 workspaces:** use `cyclopsctl lean check` / `cyclopsctl lean measure` as check or measure commands (no `CURSOR_API_KEY`). Scoring and axiom rules: `docs/cli/lean-cli.md`. Doctor adds a Lean toolchain row when a `lakefile` exists: `docs/cli/doctor-lean-toolchain.md`.

TOML keys and validation: `docs/setup/iteration-config.md`.

## Operator CLI

No `CURSOR_API_KEY` required.

```bash
cyclopsctl iterate status [--tag TAG] [--format plain|json] [--project-root PATH]
cyclopsctl iterate stop   [--tag TAG] [--yes] [--project-root PATH]

cyclopsctl lean check  [--project-root PATH] [--lean-dir REL] [--format plain|json] ...
cyclopsctl lean measure [--project-root PATH] [--lean-dir REL] ...
```

| Command | Purpose |
|---------|---------|
| `iterate status` | Objective, caps, plateau/failure streaks, winning score, **Winning ref** when git has `refs/cyclopsctl/best/<tag>`; plain mode may show domain, path lists, pivot, configured/calibrated check/screen timeouts, latest failure kind, and latest validity |
| `iterate stop` | Confirm (or `--yes` on non-TTY), refuse while a run or agent session is active, defer attempt tasks, save `stopped`/`operator`, restore from `best.tree` when set |
| `lean check` / `lean measure` | Lake build, cheat scan, axiom audit (check), and progress JSON (measure) — see `docs/cli/lean-cli.md` |

`stop` on an already `done` or `stopped` objective is a no-op (exit 0). Guards and effects: `docs/tasks/iteration-operator-stop.md`, `docs/tasks/iteration-cli.md`.

## Deeper implementation map

| Topic | Doc |
|-------|-----|
| Measure / parse JSON score | `iteration-measure.md`, `iteration-measure-parse.md`, `iteration-measure-best.md` |
| Planner prompt and patch | `iteration-planner-prompt.md`, `iteration-plan-patch.md`, `iteration-planner-run.md` |
| Implementation handover section | `iteration-implementation-prompt.md` |
| Parse-time objective | `parse-prd-objective-validation.md`, `parse-prd-objective-persist.md` |

Acceptance test index: `docs/testing/iteration-loop-tests.md` and sibling `iteration-*-tests.md` under `docs/testing/`.