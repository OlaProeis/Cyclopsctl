# PRD: Resilient scored-loop controls (iteration v2)

## Overview

Extend Cyclopsctl's scored iteration engine with opt-in controls for **noisy benchmarks** and **expensive evaluations**, while keeping fast deterministic loops identical to today when those settings are omitted:

- **Confirmation runs (`confirm_runs`):** re-run `measure` on candidate winners and take the median score before updating `best` or `refs/cyclopsctl/best/<tag>`, preventing a single lucky spike from locking in an unbeatable high-water mark.
- **Minimum improvement threshold (`min_delta`):** require a candidate to beat `best` by more than `min_delta` before promoting it, avoiding churn from measurement jitter.
- **Two-stage screening (`screen`):** optional cheap screening command run after `check` and before `measure` so obviously weak attempts stop before paying for a full evaluation.
- **Spend cap (`cost` / `max_cost`):** optional numeric `cost` field parsed from measure JSON output, accumulated across measurements, with a `"budget"` stop rule when cumulative cost reaches `max_cost`.

This document is a **phase PRD**. It builds on `docs/archive/prd-iteration.md` and the Section 1 planner/diagnostics fixes already in `src/cyclopsctl/iteration*.py` (pre-restore diffstat forwarding, cross-attempt experiment ledger, 100-key `parts` retention with `best` vs `latest` deltas, 200-line log tail, and read-only planner tools). Implement it on a new tag with `cyclopsctl launch --prd docs/prd-iteration-v2.md`.

## Problem

What the iteration subsystem does today:

- `is_strict_improvement` in `src/cyclopsctl/iteration_objectives.py` accepts any `score > best.score` (or `<` for `min`) from a single run of `measure`. On noisy benchmarks (Windows wall-clock perf runs, stochastic tests, or LLM-judged evals), one lucky spike locks in `best` and causes subsequent genuinely stronger attempts to revert until `plateau` stops the loop.
- `run_iteration_measure` in `src/cyclopsctl/iteration_measure.py` supports one `check` command before `measure`. There is no distinct fast screening stage between unit-test correctness (`check`) and a slow full evaluation (`measure`).
- `parse_measure_stdout` parses `score`, `parts`, and `log`, but ignores any reported evaluation cost. `[iteration]` has wall-clock and attempt caps (`max_attempts`, `plateau`, `max_failures`, `deadline`), but no spend cap for paid model or compute evaluations.
- `objectives.json` uses strict key allowlists (`_OBJECTIVE_KEYS`, `_MEASUREMENT_OK_KEYS`, `_MEASUREMENT_FAIL_KEYS`, `_REASONS`), so any new fields must be explicitly validated and remain strictly optional on load for existing v1 files.

## Goals

- Existing `cyclopsctl.toml` files, existing `.cyclopsctl/tasks/objectives.json` files, and existing tests continue working unchanged with zero behavior change when the new keys are omitted.
- With `confirm_runs > 1`, only measurements that pass the initial improvement check (or establish the first `best`) run additional confirmation runs; losing attempts pay for only 1 measure run.
- Confirmed measurements use the median of all run scores, store `samples` on the `Measurement`, and update `best` + `refs/cyclopsctl/best/<tag>` only if the confirmed score still beats `best` by `min_delta`.
- When `screen` is configured on an objective, `check` → `screen` → `measure` executes in order; a failing or timed-out `screen` records `ok: false` (`screen failed` / `screen timed out`) and skips `measure`.
- When `measure` emits a finite non-negative numeric `cost` in its winning JSON object, Cyclopsctl records it on the `Measurement`, sums costs across confirmation runs, and stops with `status: "done"` / `reason: "budget"` once cumulative cost reaches `maxCost`.
- `parse_prd`, `iterate status`, and the attempt implementation prompt surface the new fields only when configured/non-default.
- All tests use injected runners, clocks, and fakes—no live API calls or network access.

## Non-goals

- Parallel hypothesis branching, worktree tournaments, or beam/Pareto search.
- Changing how `refs/cyclopsctl/best/<tag>` or `restore_winning_tree` works.
- Provider-specific billing or token-price lookup tables inside Cyclopsctl (the project's `measure` command reports its own numeric `cost` in arbitrary units).
- Requiring `cost` in measure output when `max_cost` is unset (or failing a measurement when `cost` is absent).
- Changing `objectives.json` `version` from `1`. All additions are backward-compatible optional fields.
- Adding CLI flags to `cyclopsctl run` for these keys; `[iteration]` TOML and PRD objective fields are the configuration surface.

## Rollout safety

- Every new `[iteration]` config key defaults to an inert value (`confirm_runs = 1`, `min_delta = 0.0`, `max_cost = None`).
- Every new `objectives.json` key (`screen`, `confirmRuns`, `minDelta`, `maxCost`, `samples`, `cost`) is optional on load and omitted on save when equal to its default / `None`.
- `cyclopsctl iterate status` plain output adds lines for the new fields only when set / non-default, preserving existing output formatting for legacy objectives.
- No changes outside `src/cyclopsctl/iteration*.py`, `src/cyclopsctl/tasks/parse_prd.py`, `src/cyclopsctl/prompt.py`, `src/cyclopsctl/templates/iteration-parse-rules.md`, `cyclopsctl.toml.example`, tests, and docs.

## Config (`[iteration]`)

Extend `IterationConfig` and `parse_iteration_config` in `src/cyclopsctl/iteration_config.py` with three optional keys:

| Key | Type & validation | Default |
|---|---|---|
| `confirm_runs` | Integer `>= 1` (reject bool, float, string, `< 1`) | `1` |
| `min_delta` | Finite float `>= 0.0` (accept int or float; reject bool, NaN/inf, `< 0`) | `0.0` |
| `max_cost` | Optional finite float `> 0.0` (accept int or float; reject bool, NaN/inf, `<= 0`; omitted means no budget cap) | `None` |

Update `cyclopsctl.toml.example` under the commented `[iteration]` table to document `confirm_runs`, `min_delta`, and `max_cost`.

`confirm_runs`, `min_delta`, and `max_cost` are copied onto the objective at parse time (PRD value wins when present; otherwise config default). Later edits to `cyclopsctl.toml` do not mutate an already-persisted objective.

## Objective & measurement schema (`objectives.json`)

Keep `OBJECTIVES_VERSION = 1`.

### Objective optional keys

Add to `_OBJECTIVE_KEYS` in `src/cyclopsctl/iteration_objectives.py` (all optional on load; omitted from `to_dict()` when at default / `None`):

| JSON key | Python attribute | Validation | Default when absent |
|---|---|---|---|
| `screen` | `screen: str \| None` | Non-empty single-line string, `<= 400` chars, no `\n`/`\r` (reject `null`, same rule as `check`) | `None` |
| `confirmRuns` | `confirm_runs: int` | Integer `>= 1` (reject bool) | `1` |
| `minDelta` | `min_delta: float` | Finite number `>= 0` (reject bool) | `0.0` |
| `maxCost` | `max_cost: float \| None` | Finite number `> 0` (reject bool, reject `null`) | `None` |

### Measurement optional keys

Add optional fields to `Measurement` (accepted on load when absent; omitted from `to_dict()` when `None`):

| JSON key | Python attribute | Allowed on | Validation |
|---|---|---|---|
| `samples` | `samples: list[int \| float] \| None` | `ok: true` | Non-empty list of finite numbers (reject bools, empty list, non-list) |
| `cost` | `cost: float \| None` | `ok: true` and `ok: false` | Finite number `>= 0` (reject bools, negatives) |

### Stop reasons

Add `"budget"` to `ObjectiveReason`, `_REASONS`, and `_STOP_REASONS`.

## Measurement & confirmation flow

### Stage order (`run_iteration_measure`)

In `src/cyclopsctl/iteration_measure.py`, run up to three stages in order, each bounded by `config.measure_timeout_seconds`:

1. **`check`** (when `objective.check` is set): non-zero exit records `error = "check failed"`; timeout records `error = "check failed"` (preserving existing `CHECK_FAILED` behavior); interrupt returns `interrupted=True`. On failure, `screen` and `measure` do not run.
2. **`screen`** (when `objective.screen` is set): runs with its own `measure_timeout_seconds` deadline and logs to `.cyclopsctl/logs/iteration-measure-<n>.log` (appending or recording stage output). Timeout records `error = "screen timed out"`; non-zero exit records `error = "screen failed"`; interrupt returns `interrupted=True`. On failure, `measure` does not run.
3. **`measure`**: runs and parses the last JSON object containing a finite numeric `score`.

### Cost parsing (`parse_measure_stdout`)

Extend `parse_measure_stdout` (or add a backward-compatible helper `parse_measure_payload` while keeping `parse_measure_stdout` intact if callers unpack 5-tuples) to extract optional `"cost"` from the winning scored JSON object:

- Accept finite `int` or `float` `>= 0` (not `bool`).
- Missing, `null`, negative, boolean, non-numeric, or non-finite `"cost"` yields `cost = None` and does **not** fail the measurement.

### Confirm-on-win (`confirm_runs > 1`)

Confirmation runs live inside `run_iteration_measure` (or a dedicated helper called by `advance_iteration` before committing the winning tree):

1. Run `measure` once (after `check` and `screen` succeed).
2. If that run fails, times out, has no valid score, or is interrupted: return immediately (no extra runs).
3. If `objective.confirm_runs <= 1`: done (exact current behavior; `samples` stays `None`).
4. Check whether the initial score `s0` passes `is_strict_improvement(objective.direction, s0, objective.best, min_delta=objective.min_delta)`.
   - If **false** (losing or within `min_delta` jitter): do **not** run confirmation runs. Record the single score as-is (`samples = None`).
   - If **true** (new baseline when `best is None`, or candidate winner): execute `objective.confirm_runs - 1` additional runs of `measure` (skipping `check` and `screen`, which already passed for this unchanged worktree), logging each to `.cyclopsctl/logs/iteration-measure-<n>-confirm-<k>.log`.
     - Interrupt on any confirmation run: return `interrupted=True` (caller writes no measurement and does not restore).
     - Failure, timeout, or missing score on any confirmation run: record `ok: false` with `error = f"confirm failed: {err}"`, keeping any accumulated `cost` from completed runs, and do not update `best`.
     - All `confirm_runs` succeed: compute `confirmed_score = statistics.median(samples)` (as `float`), set `Measurement.score = confirmed_score`, `Measurement.samples = list(samples)`, `Measurement.cost = sum_of_reported_costs` (or `None` if no run reported a cost), and keep `parts` / `log` from the final confirmation run (or median-closest run—use the **last** confirmation run for simplicity and determinism).
5. `apply_iteration_measurement` then evaluates `is_strict_improvement(..., min_delta=objective.min_delta)` on the confirmed median score. Only if it still strictly improves over `best` by `min_delta` does `best` update and `refs/cyclopsctl/best/<tag>` move.

## Improvement & stop-rule precedence

### `is_strict_improvement`

```python
def is_strict_improvement(
    direction: ObjectiveDirection,
    score: int | float,
    best: BestRecord | None,
    *,
    min_delta: float = 0.0,
) -> bool:
    if best is None:
        return True
    if direction == "max":
        return score > best.score + min_delta
    return score < best.score - min_delta
```

When `min_delta == 0.0` (default), this is identical to current behavior.

### `total_cost`

```python
def total_cost(measurements: list[Measurement]) -> float:
    return sum(float(m.cost) for m in measurements if m.cost is not None)
```

### `matching_stop_reason` order

Evaluate in this exact order; first match wins:

1. `attempts`: `len(objective.measurements) >= objective.max_attempts`
2. `failures`: `failure_streak(objective.measurements) >= objective.max_failures`
3. `target`: `best_improved and target_met(objective)`
4. `budget`: `objective.max_cost is not None and total_cost(objective.measurements) >= objective.max_cost`
5. `plateau`: `plateau_streak(objective.measurements, objective.best) >= objective.plateau`
6. `deadline`: `objective.deadline is not None and deadline_reached(objective.deadline, moment)`

Notes:
- `target` beats `budget` when the winning measurement meets the goal on the final unit of budget.
- `budget` beats `plateau` and `deadline` so a spent budget stops immediately without launching another paid attempt.
- A failed measurement that still recorded `cost` contributes to `total_cost`.

## PRD parsing (`parse_prd.py` & `iteration-parse-rules.md`)

Allow four new optional keys on the parsed `objective` object when iteration is enabled:

- `screen`: optional single-line command (`<= 400` chars), copy only if stated in the PRD.
- `confirmRuns`: optional integer `>= 1`, copy only if stated in the PRD (else defaults from `[iteration] confirm_runs`).
- `minDelta`: optional finite number `>= 0`, copy only if stated in the PRD (else defaults from `[iteration] min_delta`).
- `maxCost`: optional finite number `> 0`, copy only if stated in the PRD (else defaults from `[iteration] max_cost`).

Reject `null` for `screen`, `confirmRuns`, `minDelta`, and `maxCost`. Update `src/cyclopsctl/templates/iteration-parse-rules.md` to document these four optional keys with the same "copy only when stated in the PRD; do not invent" rules.

## Operator CLI & prompts

### `cyclopsctl iterate status`

In `format_iterate_status_plain` (`src/cyclopsctl/iteration_cli.py`), append lines only when non-default / set:

- `Screen: <objective.screen>` (when `objective.screen is not None`)
- `Confirm runs: <objective.confirm_runs>` (when `objective.confirm_runs > 1`)
- `Min delta: <objective.min_delta>` (when `objective.min_delta > 0`)
- `Total cost: <total_cost>` and `Max cost: <objective.max_cost>` (show `Total cost` whenever any measurement has `cost is not None` or `max_cost is not None`; show `Max cost` when `objective.max_cost is not None`)

`--format json` continues emitting `objective.to_dict()`.

### Attempt implementation prompt (`prompt.py`)

In `render_iteration_implementation_section`, include only when set / non-default:

- `Screen command: \`<screen>\``
- `Confirm runs: <n> (median score must beat best)`
- `Minimum improvement (min_delta): <d>`
- `Budget: <spent> / <max_cost>`

### Experiment ledger (`iteration_plan.py`)

Include `samples` and `cost` on a ledger row when present on that `Measurement`, so the planner can see measurement variance and per-attempt cost alongside `score` and `parts`.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/iteration_config.py` | Add `confirm_runs`, `min_delta`, `max_cost` to `IterationConfig` and parser |
| `src/cyclopsctl/iteration_objectives.py` | Optional `screen`, `confirmRuns`, `minDelta`, `maxCost`, `samples`, `cost`; `min_delta` on `is_strict_improvement`; `total_cost`; `"budget"` stop reason |
| `src/cyclopsctl/iteration_measure.py` | `screen` stage, optional `cost` parsing, confirm-on-win runner & median aggregation |
| `src/cyclopsctl/iteration.py` | Wire confirmation + `min_delta` + `budget` stop into `_measure_and_maybe_plan` (commit winning tree only after confirmation passes) |
| `src/cyclopsctl/iteration_plan.py` | Surface `samples` and `cost` on experiment ledger entries when present |
| `src/cyclopsctl/iteration_cli.py` | Conditional plain-status lines for `screen`, `confirm_runs`, `min_delta`, `total_cost` / `max_cost` |
| `src/cyclopsctl/prompt.py` | Conditional lines in `render_iteration_implementation_section` |
| `src/cyclopsctl/tasks/parse_prd.py` & `templates/iteration-parse-rules.md` | Validate and persist optional `screen`, `confirmRuns`, `minDelta`, `maxCost` |
| `cyclopsctl.toml.example` | Document commented `confirm_runs`, `min_delta`, `max_cost` under `[iteration]` |

## Tests

Pytest only. Injected command runners, clocks, and fake agents. No network or live Cursor SDK calls.

- `tests/test_iteration_objectives.py`:
  - Legacy v1 `objectives.json` (without any new keys) loads with defaults (`screen=None`, `confirm_runs=1`, `min_delta=0.0`, `max_cost=None`).
  - Round-trip save/load with `screen`, `confirmRuns`, `minDelta`, `maxCost`, `samples`, `cost`, and `reason="budget"`.
  - Validation rejects invalid values (`confirmRuns=0`, `minDelta=-0.1`, `maxCost=0`, `maxCost=-1`, `cost=-0.5`, `samples=[]`, `screen=None`, booleans).
  - `is_strict_improvement` with `min_delta` for both `max` and `min`, and when `best is None`.
  - Stop-rule precedence: `attempts` > `failures` > `target` > `budget` > `plateau` > `deadline`.
- `tests/test_iteration_measure.py`:
  - `screen` failure skips `measure` and records `screen failed`; `screen` timeout records `screen timed out`; `check` failure skips `screen` and `measure`.
  - `cost` parsed when finite `>= 0`; ignored when missing, negative, boolean, or non-finite.
  - `confirm_runs=3` on a losing candidate runs `measure` only once (`samples is None`).
  - `confirm_runs=3` on a winning candidate runs `measure` 3 times, records `samples`, computes median, sums `cost`, and rejects `best` update when the median drops below `best + min_delta`.
  - Confirmation run failure records `ok: false` (`confirm failed: ...`) and leaves `best` unchanged; confirmation interrupt raises `RunInterruptedError` and writes no measurement.
- `tests/test_iteration_parse.py`:
  - Parses optional `screen`, `confirmRuns`, `minDelta`, `maxCost`; rejects invalid values with one repair retry; copies `[iteration]` TOML defaults when omitted from the PRD.
- `tests/test_iteration_cli.py`:
  - `iterate status` omits new lines on default objectives and prints them when configured.
- `tests/test_iteration_prompt.py` and `tests/test_iteration_plan.py`:
  - Implementation section shows configured `screen`/`confirm_runs`/`min_delta`/`max_cost`; ledger includes `samples` and `cost` when present.
- `tests/test_config.py` / `tests/test_cyclopsctl_toml_example.py`:
  - `[iteration]` config parses and validates `confirm_runs`, `min_delta`, `max_cost`.

## Acceptance

```bash
python -m pytest tests/test_iteration_objectives.py tests/test_iteration_measure.py tests/test_iteration_parse.py tests/test_iteration_plan.py tests/test_iteration_loop.py tests/test_iteration_cli.py tests/test_iteration_prompt.py tests/test_config.py tests/test_cyclopsctl_toml_example.py
```

Full `python -m pytest` passes.

## Documentation

Update in the same phase:

- `docs/tasks/iteration.md` — add `screen`, `confirm_runs`, `min_delta`, and `cost`/`max_cost` (`budget` stop reason).
- `docs/setup/iteration-config.md` and `docs/setup/cli-configuration.md` — document the three new `[iteration]` TOML keys.
- `docs/tasks/iteration-objectives.md` and `docs/tasks/iteration-measure.md` — document the optional schema fields, confirmation median rule, and `budget` stop precedence.
- `docs/index.md` — add a bullet if any new doc file is created.
