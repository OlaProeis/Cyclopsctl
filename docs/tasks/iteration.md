# Iteration mode (scored loop)

Iteration adds a measure → plan → implement loop on a tag: cyclopsctl runs a project command, stores a numeric **score**, and a planner agent may append the next **attempt** tasks from that number. The loop stays **off** unless the operator opts in. Product rules: `docs/prd-iteration.md`.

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

- **measure** command (and optional **check** command that must succeed before measure runs)
- **direction** (`max` or `min`) and optional **target** score
- Caps copied at parse time: **maxAttempts**, **plateau**, **maxFailures**; optional **deadline**
- **status** (`pending` → `running` → `done` or `stopped`), **measurements**, and **best** (winning score, tree sha, measurement index)

Schema and persistence: `docs/tasks/iteration-objectives.md`.

## What the run loop does

```
Scaffold tasks  →  full cycle (verify, update, commit as today)
        ↓
All scaffold done → measure (optional check first) → score saved
        ↓
Loss or tie?  →  restore worktree from best tree (see below)
        ↓
Stop rule matched?  →  finished (exit 0, Task ID 0 handover)
        ↓
Else planner adds deferred attempt tasks → promote lowest ready → implement
        ↓
Repeat until finished, stopped, or operator interrupt (Ctrl+C does not restore)
```

`advance_iteration` owns measure, plan, promote, and stop evaluation. `run_cycles` calls it after each successful **attempt** task and when the queue is idle past phase and cloud holds (`docs/tasks/iteration-advance.md`, `docs/tasks/iteration-cycle-hook.md`).

| Task kind | Verify / update / per-task commit |
|-----------|-----------------------------------|
| Scaffold (no `attempt`) | Normal cyclopsctl cycle |
| Attempt (`attempt` ≥ 1) | Skipped for that task |

One **measurement** runs after an entire attempt round (all tasks sharing the same `attempt` value), not after each task.

Measure logs: `.cyclopsctl/logs/iteration-measure-<n>.log`. Audit trail: `.cyclopsctl/logs/iteration.jsonl` (`docs/tasks/iteration-audit-log.md`).

## Winning ref and kept tree

A **strictly better** score updates `best` and writes git ref `refs/cyclopsctl/best/<tag>` from a private index (porcelain). **`HEAD` does not move.**

After the first measurement, any result that is **not** a new best restores project files to `best.tree` when it exists: in-tree files are reset, attempt-added files are removed; `.cyclopsctl`, secrets, `HEAD`, and the index are untouched. Ctrl+C and interrupt paths do not restore.

Implementation: `docs/tasks/iteration-winning-tree.md`, `docs/tasks/iteration-worktree-restore.md`.

## Automatic stop reasons

After each saved measurement, the **first** matching rule sets `status=done` and records `reason`:

| `reason` | When |
|----------|------|
| `attempts` | Measurement count ≥ `maxAttempts` (wins ties with other rules) |
| `failures` | Trailing failed measurements ≥ `maxFailures` |
| `target` | This measurement strictly improved `best` and the new `best` meets `target` |
| `plateau` | Enough successful non-improving scores in a row ≥ `plateau` (failures skipped) |
| `deadline` | Wall-clock deadline reached |
| `planner` | Two planner replies in a row added no valid tasks (“barren”) |

`cyclopsctl iterate stop` sets `stopped` / `operator` instead. Detail and streak math: `docs/tasks/iteration-stop-rules.md`.

## Operator CLI

No `CURSOR_API_KEY` required.

```bash
cyclopsctl iterate status [--tag TAG] [--format plain|json] [--project-root PATH]
cyclopsctl iterate stop   [--tag TAG] [--yes] [--project-root PATH]
```

| Command | Purpose |
|---------|---------|
| `status` | Objective, caps, plateau/failure streaks, winning score, and **Winning ref** when git has `refs/cyclopsctl/best/<tag>` |
| `stop` | Confirm (or `--yes` on non-TTY), refuse while a run or agent session is active, defer attempt tasks, save `stopped`/`operator`, restore from `best.tree` when set |

`stop` on an already `done` or `stopped` objective is a no-op (exit 0). Guards and effects: `docs/tasks/iteration-operator-stop.md`, `docs/tasks/iteration-cli.md`.

## Deeper implementation map

| Topic | Doc |
|-------|-----|
| Measure / parse JSON score | `iteration-measure.md`, `iteration-measure-parse.md`, `iteration-measure-best.md` |
| Planner prompt and patch | `iteration-planner-prompt.md`, `iteration-plan-patch.md`, `iteration-planner-run.md` |
| Implementation handover section | `iteration-implementation-prompt.md` |
| Parse-time objective | `parse-prd-objective-validation.md`, `parse-prd-objective-persist.md` |

Acceptance test index: `docs/testing/iteration-loop-tests.md` and sibling `iteration-*-tests.md` under `docs/testing/`.