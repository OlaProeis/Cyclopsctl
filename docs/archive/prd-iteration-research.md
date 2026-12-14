# PRD: Scientific Research & Lean 4 Support for Iteration Mode

## Overview

Extend Cyclopsctl's scored iteration engine (`src/cyclopsctl/iteration*.py`) so it can safely and productively orchestrate **general mathematics, physics, and formal-verification (Lean 4) research loops**, while keeping existing engineering/benchmark iteration loops unchanged when the new controls are omitted:

- **Immutable verification harness (`protected_paths`):** block any attempt that modifies protected tests, benchmark oracles, scoring scripts, or Lean theorem statements before `check`/`measure` runs.
- **Persistent research artifacts (`preserve_paths`):** keep lab notebooks, counterexample dumps, and experiment telemetry on disk across `restore_winning_tree` reverts so failed hypotheses still accumulate scientific knowledge and feed external visualizers.
- **Hard validity constraints (`constraints` / `valid`):** let `measure` return structured mathematical/physical validity booleans (e.g. conservation laws, exact-arithmetic checks, counterexample survival, axiom cleanliness); a candidate that violates a constraint still records full diagnostics (`parts`, `constraints`, `log`) for the planner, but is strictly blocked from updating `best`.
- **Hypothesis memory, stagnation-escape pivots & domain guidance (`hypothesis`, `strategy`, `pivot_after`, `domain`):** capture structured hypothesis metadata per attempt in the experiment ledger, inject a mandatory strategy-pivot / falsification directive when `plateau_streak >= pivot_after` (before hard `plateau` terminates the loop), and provide opt-in `"research"` and `"lean"` prompt addenda.
- **Separate stage timeouts (`check_timeout_seconds`, `screen_timeout_seconds`):** allow fast failure on lint/unit/axiom checks without capping long numerical physics sweeps or `lake build` measure runs.
- **First-class Lean 4 verification & scoring (`cyclopsctl lean check`, `cyclopsctl lean measure`, `cyclopsctl doctor`):** built-in Lean 4 + Lake wrapper that enforces zero-cheat axiom audits (`sorryAx`, `Lean.ofReduceBool`, `Lean.trustCompiler`, custom `axiom`, `native_decide`, `@[extern]`/`implemented_by`), guards statement integrity, and outputs Cyclopsctl's standard `{ "score", "parts", "constraints" }` JSON contract for smooth `sorry` burn-down loops.

This document is a **phase PRD** that layers cleanly on `docs/prd-iteration-v2.md` (`screen`, `confirm_runs`, `min_delta`, `cost`/`max_cost`). Implement `docs/prd-iteration-v2.md` first (or merge its schema keys alongside this PRD) on a Cyclopsctl tag via `cyclopsctl launch --prd docs/prd-iteration-research.md`.

## Problem

When Cyclopsctl's current iteration engine runs open-ended math, physics, or formal-proof experiments, five concrete failure modes appear:

1. **Reward hacking and oracle drift:** an attempt agent can edit `measure.py`, weaken a counterexample test, relax tolerances, or rewrite a Lean theorem statement into `True` to inflate `score`. Prompts alone do not stop optimization pressure.
2. **Knowledge amnesia on revert:** `restore_winning_tree` in `src/cyclopsctl/iteration_tree.py` deletes every file created or changed by a non-winning attempt. In scientific research, failed attempts produce vital outputs (counterexamples, phase diagrams, failed derivations, parameter sweeps) that both future agents and human dashboards need to keep.
3. **Binary crash vs. invalid conjecture:** today, `measure` must either emit a score (risking promoting an unphysical or non-rigorous result) or exit non-zero (losing structured `parts` diagnostics). Research loops need a middle ground: a scored diagnostic run with `constraints` where invalid attempts teach the planner *why* they failed without ever becoming `best`.
4. **Local-optimum hill climbing:** restoring `best.tree` on every loss encourages the planner to tweak constants on the same formula until `plateau` kills the run, rather than pivoting to a structurally different representation or writing an adversarial falsification test.
5. **No native Lean 4 guardrails:** formal math loops need `lake build`, strict axiom auditing (blocking `sorryAx` and kernel-bypass cheats), immutable statement verification, and granular progress metrics (`sorry` count, verified lemmas) rather than brittle ad-hoc shell scripts per repo.

## Goals

- Zero behavior change for existing `cyclopsctl.toml` files, existing `.cyclopsctl/tasks/objectives.json` files, and non-research iteration loops when the new keys are omitted.
- Before `check`, `screen`, or `measure` executes, Cyclopsctl verifies that no path matching `protected_paths` differs from the baseline tree (`best.tree` when present, else `HEAD` / initial scaffold tree); any breach records `ok: false` (`error = "protected path modified: <paths>"`), skips all commands, and restores the winning tree.
- `restore_winning_tree` leaves paths matching `preserve_paths` untouched on disk (never reverting or deleting them), and `commit_winning_tree` / `capture_pre_planner_diffstat` exclude `preserve_paths` from code diffs so winning snapshots stay clean while preserved experiment telemetry persists across the entire run.
- `parse_measure_stdout` parses optional `"constraints"` (dict of `str -> bool`) and optional `"valid"` (`bool`); if `valid is False` or any constraint is `False`, the measurement stores `constraints`, `parts`, and `log`, marks `valid = False`, never updates `best` or `refs/cyclopsctl/best/<tag>`, counts toward `plateau` (not `failures`, since the harness ran cleanly), and restores the winning tree.
- Planner replies accept optional `"hypothesis"` (string) and `"strategy"` (`"exploit" | "explore" | "falsify" | "formalize"`), stored in `.cyclopsctl/logs/iteration-ledger.jsonl` and surfaced in the attempt implementation prompt.
- When `pivot_after` is configured and `plateau_streak >= pivot_after`, `iterate-prompt.md` injects a clear **Stagnation pivot required** section instructing the planner to switch to `"explore"` or `"falsify"` and avoid incremental parameter tweaks.
- Separate `check_timeout_seconds` and `screen_timeout_seconds` bound the `check` and `screen` stages independently of `measure_timeout_seconds`.
- `cyclopsctl lean check` and `cyclopsctl lean measure` provide reusable, zero-cheat Lean 4 verification and progress scoring for any Lean 4 / Lake project, and `cyclopsctl doctor` reports Lean toolchain readiness whenever `lakefile.lean` or `lakefile.toml` is present.
- All Cyclopsctl unit tests use injected runners, temp git repos, clocks, and fakes — no live API calls, network access, or installed Lean toolchain required to pass `pytest`.

## Non-goals

- Embedding a Lean 4 runtime, Python CAS, or physics simulator inside Cyclopsctl itself (projects bring their own Lean/Python/C++/Rust toolchains).
- Parallel beam search, multi-tree MAP-Elites archives, or concurrent worktree tournaments (single winning tree `refs/cyclopsctl/best/<tag>` remains the core model).
- Project-specific math heuristics (e.g., hard-coding `abc`, shtukas, or tensor geometry into Cyclopsctl). Every feature here must apply broadly to math, physics, formal methods, and scientific computing.
- Changing `objectives.json` `version` from `1`. All schema additions remain strictly optional and backward-compatible.
- Automatically installing `elan` / `lake` / Mathlib during runs (`doctor` diagnoses missing tools and prints install instructions).

## Rollout safety

- Every new `[iteration]` config key defaults to an inert value (`protected_paths = []`, `preserve_paths = []`, `check_timeout_seconds = None`, `screen_timeout_seconds = None`, `pivot_after = None`, `domain = "default"`).
- Every new `objectives.json` key (`protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, `domain`, measurement `valid`, `constraints`, `hypothesis`, `strategy`) is optional on load and omitted from `to_dict()` when at its default / `None`.
- `cyclopsctl iterate status` plain output only prints the new lines when configured / non-default.
- `cyclopsctl doctor` runs the Lean toolchain check **only** when `lakefile.lean` or `lakefile.toml` exists in the project root (zero noise for non-Lean projects).

---

## Config (`[iteration]`)

Extend `IterationConfig` and `parse_iteration_config` in `src/cyclopsctl/iteration_config.py` with six optional keys:

| Key | Type & validation | Default |
|---|---|---|
| `protected_paths` | List of relative POSIX glob patterns (`<= 50` entries, no `..`, no absolute paths, no empty strings) | `()` |
| `preserve_paths` | List of relative POSIX glob patterns (`<= 50` entries, no `..`, no absolute paths, no empty strings; must not overlap `.git` or `.cyclopsctl`) | `()` |
| `check_timeout_seconds` | Optional integer `>= 1` (reject bool; when `None`, falls back to `measure_timeout_seconds`) | `None` |
| `screen_timeout_seconds` | Optional integer `>= 1` (reject bool; when `None`, falls back to `measure_timeout_seconds`) | `None` |
| `pivot_after` | Optional integer `>= 1` (reject bool; when set, should be `< plateau` or logged as a config warning) | `None` |
| `domain` | Literal `"default" \| "research" \| "lean"` | `"default"` |

Validation rule: `protected_paths` and `preserve_paths` must not share an identical pattern (reject with `IterationConfigError`).

Update `cyclopsctl.toml.example` under `[iteration]` with commented examples for all six keys.

Config values are copied onto the objective at parse time (PRD values win when stated; otherwise `[iteration]` config defaults). Editing `cyclopsctl.toml` later does not mutate an already-persisted objective.

---

## Objective & measurement schema (`objectives.json`)

Keep `OBJECTIVES_VERSION = 1`.

### Objective optional keys

Add to `_OBJECTIVE_KEYS` in `src/cyclopsctl/iteration_objectives.py` (optional on load; omitted from `to_dict()` when at default / `None`):

| JSON key | Python attribute | Validation | Default when absent |
|---|---|---|---|
| `protectedPaths` | `protected_paths: list[str]` | List of valid relative POSIX globs | `[]` |
| `preservePaths` | `preserve_paths: list[str]` | List of valid relative POSIX globs | `[]` |
| `checkTimeoutSeconds` | `check_timeout_seconds: int \| None` | Integer `>= 1` (reject bool, reject `null`) | `None` |
| `screenTimeoutSeconds` | `screen_timeout_seconds: int \| None` | Integer `>= 1` (reject bool, reject `null`) | `None` |
| `pivotAfter` | `pivot_after: int \| None` | Integer `>= 1` (reject bool, reject `null`) | `None` |
| `domain` | `domain: Literal["default", "research", "lean"]` | One of `"default"`, `"research"`, `"lean"` | `"default"` |
| `baselineTree` | `baseline_tree: str \| None` | Non-empty git tree sha captured after scaffold finishes (used as `protected_paths` baseline before first `best` exists) | `None` |

### Measurement optional keys

Add optional fields to `Measurement` (accepted on load when absent; omitted from `to_dict()` when `None` / default):

| JSON key | Python attribute | Allowed on | Validation |
|---|---|---|---|
| `valid` | `valid: bool` | `ok: true` | Boolean (default `True` when absent; omitted from `to_dict()` when `True`) |
| `constraints` | `constraints: dict[str, bool] \| None` | `ok: true` and `ok: false` | Dict of non-empty `str -> bool` (`<= 50` entries) |
| `hypothesis` | `hypothesis: str \| None` | `ok: true` and `ok: false` | Single-line or trimmed string (`<= 500` chars) copied from the attempt's planner metadata |
| `strategy` | `strategy: Literal["exploit", "explore", "falsify", "formalize"] \| None` | `ok: true` and `ok: false` | Valid strategy literal |

---

## Protected paths & preserved paths (`iteration_tree.py`)

### Path matching helper

Add `matches_iteration_patterns(rel_path: str, patterns: Sequence[str]) -> bool` using normalized POSIX paths (`PurePosixPath`) with recursive glob support (`**` matches zero or more directories, `*` matches within one segment, trailing `/` treated as prefix `/**`).

### Protected-path integrity guard (`verify_protected_paths`)

1. When the scaffold finishes and the first baseline measurement begins, snapshot the current worktree (excluding `.cyclopsctl`, secrets, and `preserve_paths`) into `objective.baseline_tree` (via git `write-tree` on a temporary index, without moving `HEAD`).
2. Before running `check`, `screen`, or `measure` on any attempt (`n >= 1`, i.e., after the baseline measurement):
   - Compare the worktree against `reference_tree = objective.best.tree if objective.best and objective.best.tree else objective.baseline_tree`.
   - Collect all changed, deleted, or untracked worktree paths (using the same porcelain logic as `capture_pre_planner_diffstat`).
   - Filter to paths matching `objective.protected_paths`.
   - If any protected path changed, was deleted, or was added:
     - Do **not** run `check`, `screen`, or `measure`.
     - Return a failed `IterationMeasureRun` with `error = f"protected path modified: {', '.join(violations[:5])}"` (with `(+N more)` if > 5).
     - Record the failed measurement (`ok: false`), log the full violation list to `.cyclopsctl/logs/iteration-measure-<n>.log`, and let `advance_iteration` restore the winning tree as usual.
   - Note: on the very first baseline measurement (`n == 0`, immediately after scaffold completion), protected paths are not flagged because `baseline_tree` is being established from the scaffold itself.

### Preserved artifacts across reverts (`preserve_paths`)

Update `commit_winning_tree`, `restore_winning_tree`, and `capture_pre_planner_diffstat`:

1. **`restore_winning_tree(..., preserve_paths=...)`:**
   - Never delete untracked files matching `preserve_paths`.
   - Never overwrite or reset modified files matching `preserve_paths` when restoring from `best.tree`.
   - Preserve `.cyclopsctl`, secret paths, and `preserve_paths` uniformly through one clean predicate `_is_retained_on_restore(rel_path, preserve_paths)`.
2. **`commit_winning_tree(..., preserve_paths=...)`:**
   - Strip `preserve_paths` from the temporary winning index (just like `_strip_denied`), so winning git snapshots hold clean source code and never bloat git objects with multi-megabyte experiment dumps or append-only logs.
3. **`capture_pre_planner_diffstat(..., preserve_paths=...)`:**
   - Omit `preserve_paths` from the code diffstat so the planner sees actual code/proof diffs cleanly, and append a one-line footer when preserved files were touched (e.g. `Preserved artifacts updated: experiments/runs/attempt-4.json, research/journal.jsonl`).

---

## Validity constraints & measurement flow (`iteration_measure.py`)

### Stage timeouts

In `run_iteration_measure`:

- `check` runs with `objective.check_timeout_seconds or config.check_timeout_seconds or config.measure_timeout_seconds`.
- `screen` runs with `objective.screen_timeout_seconds or config.screen_timeout_seconds or config.measure_timeout_seconds`.
- `measure` runs with `config.measure_timeout_seconds`.

### Constraint & validity parsing (`parse_measure_stdout` / `parse_measure_payload`)

Extend the winning JSON object parser to read two optional fields:

- `"constraints"`: optional JSON object mapping non-empty string keys to strict JSON booleans (`isinstance(v, bool)` — reject ints/strings). Invalid entries are ignored rather than crashing the parse.
- `"valid"`: optional strict JSON boolean (`True` or `False`).

Compute effective validity:

```python
effective_valid = (
    (parsed_valid is not False)
    and all(constraints.values())
)
```

Behavior when `ok is True` and `effective_valid is False`:

1. The measurement is stored with `ok=True`, `score=<numeric>`, `valid=False`, `constraints=<dict>`, `parts=<dict>`, and `log=<rel>`.
2. `is_strict_improvement` **must** return `False` (or `apply_iteration_measurement` checks `measurement.valid` before calling `is_strict_improvement`), so an invalid attempt **never** updates `best`, **never** triggers confirmation runs (`confirm_runs`), **never** triggers the `target` stop rule, and **always** restores the winning tree.
3. Stop rules:
   - `failure_streak`: an `ok=True, valid=False` measurement resets the runner failure streak (the harness worked; the scientific hypothesis failed a mathematical/physical constraint).
   - `plateau_streak`: counts as a non-improving attempt toward `plateau` and `pivot_after`.
4. The planner receives `valid: false` and the full `constraints` map + `parts` + `log` tail, so it can inspect *which* constraint failed (e.g. `{"energy_conserved": false, "counterexample_free": false}`) and learn directly from it.

---

## Hypothesis tracking, pivots & research domain prompts (`iteration_plan.py`, `prompt.py`)

### Planner JSON reply additions

In `iterate-prompt.md` and `parse_iteration_plan_reply`:

Allow two optional top-level fields alongside `"summary"` and `"ops"`:

```json
{
  "summary": "one line",
  "hypothesis": "Replace Euclidean norm weighting with p-adic Ostrowski balance to tighten abc residual.",
  "strategy": "explore",
  "ops": [ ... ]
}
```

- `"hypothesis"`: optional string (`<= 500` chars).
- `"strategy"`: optional literal in `{"exploit", "explore", "falsify", "formalize"}`.
- Both remain strictly optional so legacy or simple planner replies continue to pass validation unchanged.
- Store `hypothesis` and `strategy` on the attempt's planned ledger entry (`.cyclopsctl/logs/iteration-ledger.jsonl`) and attach them to the resulting `Measurement` when that attempt finishes measuring.
- Surface `hypothesis` and `strategy` in `render_iteration_implementation_section` (`prompt.py`) so the implementation agent knows the exact conjecture and falsification intent of the current round.

### Stagnation-escape pivot injection (`pivot_after`)

In `render_iteration_planner_prompt`:

Compute current `current_plateau = plateau_streak(objective.measurements, objective.best)`. When `objective.pivot_after is not None and current_plateau >= objective.pivot_after`:

Inject a dedicated `## Stagnation pivot required` section into `iterate-prompt.md` stating:
- How many consecutive non-improving attempts occurred (`current_plateau` of `objective.plateau`).
- A directive to set `"strategy": "explore"` or `"falsify"`: do **not** make incremental constant tweaks to the previous failed approach; propose a structurally different mathematical/physical representation, or construct a targeted counterexample/diagnostic experiment to understand why the current optimum is stuck.

### Opt-in domain guidance (`domain`)

Add two focused template snippets under `src/cyclopsctl/templates/`:

- `iteration-domain-research.md` (included in planner and attempt implementation prompts when `domain == "research"`):
  - Prefer exact arithmetic (`fractions.Fraction`, `int`, symbolic verification) over floating-point approximations when testing number-theoretic or algebraic claims; for numerical physics, verify dimensional consistency, conservation laws, and convergence with step size.
  - Include adversarial edge-case / counterexample tests before scoring.
  - Record concise findings, counterexamples, and dead ends in any configured `preserve_paths` artifact so failed attempts remain visible across restores.
  - Never modify `protected_paths`.
- `iteration-domain-lean.md` (included when `domain == "lean"`):
  - Never weaken theorem statements, add `axiom`, use `sorry` in completed targets, or invoke kernel-bypass tactics (`native_decide`, `@[extern]`, `implemented_by`, `Lean.ofReduceBool`).
  - Decompose hard goals into reusable, proved helper lemmas that compile cleanly so each round reduces remaining `sorry` count measurably.
  - Inspect exact Lean compiler errors and `#print axioms` diagnostics before proposing the next tactic strategy.

---

## First-class Lean 4 support (`lean.py`, `lean_cli.py`, `doctor.py`)

Add native Lean 4 / Lake verification and scoring commands so any Lean 4 project can plug directly into Cyclopsctl's `check` and `measure` stages without writing brittle per-project audit scripts.

### CLI subcommands (`cyclopsctl lean ...`)

Register `add_lean_subparser(subparsers)` in `src/cyclopsctl/cli.py` (no `CURSOR_API_KEY` required):

#### 1. `cyclopsctl lean check`

```bash
cyclopsctl lean check \
  [--project-root PATH] \
  [--lean-dir REL_PATH] \
  [--target TARGET ...] \
  [--theorem MODULE.DECL ...] \
  [--allow-sorry] \
  [--allow-native-decide] \
  [--format plain|json]
```

Steps executed in order:
1. Locate the Lake workspace (`project_root / lean_dir`, default `.`; requires `lakefile.lean` or `lakefile.toml`).
2. Run `lake build [targets...]` using `subprocess_util` with timeout handling and interrupt support. Fail non-zero on build error.
3. **Static source cheat scan** across all `.lean` files under the Lean workspace (excluding `.lake/`):
   - Flag custom `axiom ` declarations, `@[extern`, `implemented_by`, `unsafe def`/`unsafe theorem`, `opaque ` (unless `--allow-opaque` is passed), and `native_decide` (unless `--allow-native-decide`).
   - Flag `sorry` / `admit` unless `--allow-sorry` is passed.
4. **Kernel axiom audit** (when `--theorem` declarations are given, or auto-discovered from `--statements-dir`):
   - Generate a temporary audit file in `.cyclopsctl/tmp/lean-audit.lean` that imports the target modules and emits `#print axioms <decl>` for every target theorem.
   - Run `lake env lean <audit_file>` and parse the axioms reported for each declaration.
   - Allowed axioms: `propext`, `Classical.choice`, `Quot.sound` (standard Lean 4 foundations).
   - Forbidden axioms: `sorryAx` (unless `--allow-sorry`), `Lean.ofReduceBool`, `Lean.trustCompiler`, or any unrecognized/custom axiom.
5. Exit `0` iff build succeeded and zero forbidden items/axioms were found; otherwise exit non-zero with a clear plain or JSON violation report.

#### 2. `cyclopsctl lean measure`

```bash
cyclopsctl lean measure \
  [--project-root PATH] \
  [--lean-dir REL_PATH] \
  [--target TARGET ...] \
  [--statements-dir REL_PATH] \
  [--theorem MODULE.DECL ...] \
  [--allow-native-decide]
```

Computes a deterministic, continuous progress score for Lean iteration loops and prints a single JSON object to stdout matching Cyclopsctl's measure contract:

- Runs `lake build` (on specified targets or workspace default).
- Counts across workspace `.lean` files (excluding `.lake/`):
  - `targets_total`: number of declared target theorems (from `--theorem` or `--statements-dir`).
  - `targets_proved`: target theorems that compile with **only** standard axioms (`propext`, `Classical.choice`, `Quot.sound`) — no `sorryAx`, no cheat axioms.
  - `lemmas_proved`: non-target `theorem`/`lemma` declarations in proof modules whose body contains no `sorry`/`admit` and pass static cheat scan.
  - `sorry_count`: total remaining `sorry`/`admit` tokens in proof modules.
  - `cheat_violations`: count of forbidden constructs (`axiom`, `Lean.ofReduceBool`, `Lean.trustCompiler`, `@[extern]`, `implemented_by`, `native_decide` unless allowed).
- Scoring formula (transparent and monotonic for `direction = "max"`):
  - Always compute `score = 100.0 * targets_proved + 5.0 * lemmas_proved - 2.0 * sorry_count` and omit the `--normalize` flag.
- Emits JSON:
  ```json
  {
    "score": 115.0,
    "valid": true,
    "constraints": {
      "build_ok": true,
      "no_cheat_axioms": true,
      "no_forbidden_syntax": true
    },
    "parts": {
      "targets_total": 5,
      "targets_proved": 1,
      "lemmas_proved": 4,
      "sorry_count": 2,
      "cheat_violations": 0
    }
  }
  ```
- If `cheat_violations > 0` or forbidden axioms appear, `valid` is set to `false` and `constraints.no_cheat_axioms` / `constraints.no_forbidden_syntax` is `false` (blocking `best` promotion while giving the planner exact diagnostics).

#### 3. `cyclopsctl doctor` Lean toolchain check

In `src/cyclopsctl/doctor.py`:
- Triggered **only** when `lakefile.lean` or `lakefile.toml` exists in the project root (or in a `lean/` subdirectory).
- Checks:
  - `elan` on `PATH` (optional warning if missing while `lake`/`lean` exist).
  - `lake` and `lean --version` executable and matching `lean-toolchain` when present.
  - `.lake/packages/mathlib` cache presence note (informational warning if Mathlib is referenced in `lakefile.*` but `.lake/` has not been fetched yet, suggesting `lake exe cache get`).

---

## PRD parsing (`parse_prd.py` & `iteration-parse-rules.md`)

Allow optional keys on the parsed `objective` JSON object when iteration is enabled (copy only when stated in the PRD; do not invent):

- `protectedPaths`: optional list of relative POSIX glob strings.
- `preservePaths`: optional list of relative POSIX glob strings.
- `checkTimeoutSeconds`: optional integer `>= 1`.
- `screenTimeoutSeconds`: optional integer `>= 1`.
- `pivotAfter`: optional integer `>= 1`.
- `domain`: optional `"default" | "research" | "lean"`.

Reject `null` and invalid types with the existing single repair retry. Update `src/cyclopsctl/templates/iteration-parse-rules.md` to document these keys and show a research/Lean example.

---

## Operator CLI & prompts

### `cyclopsctl iterate status`

In `format_iterate_status_plain` (`src/cyclopsctl/iteration_cli.py`), append lines only when set / non-default:

- `Domain: <objective.domain>` (when `!= "default"`)
- `Protected paths: <n> pattern(s)` (when non-empty)
- `Preserve paths: <n> pattern(s)` (when non-empty)
- `Pivot after: <objective.pivot_after>` (when set)
- `Latest validity: invalid (<failed constraint names>)` (when latest `ok=True` measurement has `valid=False`)

`--format json` emits the full `objective.to_dict()`.

### Attempt implementation prompt (`prompt.py`)

In `render_iteration_implementation_section`:
- Print `Protected paths (DO NOT MODIFY): ...` when `objective.protected_paths` is non-empty.
- Print `Preserved artifact paths (persist across reverts): ...` when `objective.preserve_paths` is non-empty.
- Print `Current hypothesis: ...` and `Strategy: ...` when present on the current attempt's planner metadata.
- Append `iteration-domain-research.md` or `iteration-domain-lean.md` when `domain` is `"research"` or `"lean"`.

### Experiment ledger (`iteration_plan.py`)

Extend ledger rows in `.cyclopsctl/logs/iteration-ledger.jsonl` with optional `valid`, `constraints`, `hypothesis`, and `strategy` so both the planner prompt and external research visualizers can read the complete hypothesis history directly from one JSONL file.

---

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/iteration_config.py` | Add `protected_paths`, `preserve_paths`, `check_timeout_seconds`, `screen_timeout_seconds`, `pivot_after`, `domain` to `IterationConfig` and parser |
| `src/cyclopsctl/iteration_objectives.py` | Optional objective & measurement fields (`protectedPaths`, `preservePaths`, `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter`, `domain`, `baselineTree`, `valid`, `constraints`, `hypothesis`, `strategy`); enforce `valid` gate on `best` update and stop-rule streaks |
| `src/cyclopsctl/iteration_tree.py` | `matches_iteration_patterns`, `verify_protected_paths`, `snapshot_baseline_tree`, and `preserve_paths` retention across `restore_winning_tree` / `commit_winning_tree` |
| `src/cyclopsctl/iteration_measure.py` | Protected-path pre-check, per-stage timeouts (`check`/`screen`/`measure`), `valid` & `constraints` parsing |
| `src/cyclopsctl/iteration.py` | Capture `baseline_tree` on first measurement, wire protected-path guard, pass `preserve_paths` to commit/restore/diffstat, attach attempt `hypothesis`/`strategy` to measurements |
| `src/cyclopsctl/iteration_plan.py` | Parse optional `hypothesis`/`strategy`, record in ledger, inject stagnation-pivot section when `plateau_streak >= pivot_after`, append domain template, omit `preserve_paths` from code diffstat |
| `src/cyclopsctl/iteration_cli.py` | Conditional plain-status lines for new research fields & validity constraints |
| `src/cyclopsctl/prompt.py` | Surface protected/preserve paths, hypothesis/strategy, and domain guidance in `render_iteration_implementation_section` |
| `src/cyclopsctl/lean.py` | Lean 4 / Lake runner, static cheat scanner, `#print axioms` auditor, and `sorry`/lemma/target progress scorer |
| `src/cyclopsctl/lean_cli.py` & `src/cyclopsctl/cli.py` | `cyclopsctl lean check` and `cyclopsctl lean measure` CLI subcommands |
| `src/cyclopsctl/doctor.py` | Conditional Lean 4 / Lake / Mathlib readiness check |
| `src/cyclopsctl/tasks/parse_prd.py` & `templates/iteration-parse-rules.md` | Validate and persist new optional PRD objective fields |
| `src/cyclopsctl/templates/iterate-prompt.md`, `iteration-domain-research.md`, `iteration-domain-lean.md` | Planner pivot block, hypothesis schema, and opt-in domain prompt addenda |
| `cyclopsctl.toml.example` | Document new commented `[iteration]` keys |
| `prd.example.md` & `src/cyclopsctl/templates/prd.example.md` | Identical updates under `### Iteration (scored loop)` with fenced research & Lean PRD examples |
| `.cursor/skills/cyclopsctl/SKILL.md` & `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` | Aligned updates to **Iteration mode (scored loop)** and Lean CLI commands (`{{PROJECT_ROOT}}` in template, `.` in repo copy) |

---

## Tests

Pytest only. All tests use injected command runners, temp git repositories, clocks, and fake agents — no live API calls, no network access, and no system Lean 4 installation required.

- `tests/test_iteration_objectives.py`:
  - Legacy v1 `objectives.json` loads unchanged with inert defaults (`protected_paths=[]`, `preserve_paths=[]`, `domain="default"`, `valid=True`).
  - Round-trip save/load of all new objective and measurement fields.
  - Validation rejects invalid globs (`../escape`, absolute paths), overlapping `protectedPaths`/`preservePaths`, invalid `domain`/`strategy`, non-bool `constraints` values, non-positive timeouts/`pivotAfter`.
  - `valid=False` measurement never updates `best`, never triggers `target`, resets `failure_streak`, and increments `plateau_streak`.
- `tests/test_iteration_tree.py`:
  - `matches_iteration_patterns` covers `*`, `**`, prefix directories, nested files, Windows/POSIX path normalization.
  - `verify_protected_paths` detects modified, deleted, and newly added files matching `protected_paths`, and passes when only unprotected files changed.
  - `restore_winning_tree` with `preserve_paths` restores normal code changes and deletes normal untracked files while leaving preserved modified/untracked artifacts completely intact on disk.
  - `commit_winning_tree` excludes `preserve_paths` from the committed winning tree.
- `tests/test_iteration_measure.py`:
  - Protected-path violation fails immediately with `"protected path modified: ..."` and skips `check`, `screen`, and `measure`.
  - Separate `check_timeout_seconds` and `screen_timeout_seconds` are forwarded to the respective stage runners.
  - `parse_measure_stdout` parses `constraints` and `valid`; any `False` constraint forces `effective_valid = False` while retaining `score`, `parts`, and `log`.
- `tests/test_iteration_plan.py` & `tests/test_iteration_prompt.py`:
  - Planner accepts optional `hypothesis` and `strategy` (and remains compatible when omitted), stores them in the ledger, and forwards them to the attempt implementation prompt.
  - When `plateau_streak >= pivot_after`, planner prompt includes the `Stagnation pivot required` directive; when below, it is omitted.
  - `domain="research"` and `domain="lean"` append the corresponding guidance templates; `domain="default"` leaves prompt text identical to today.
  - Diffstat omits `preserve_paths` and appends the preserved-artifacts summary line when touched.
- `tests/test_lean.py` & `tests/test_lean_cli.py`:
  - Static scanner detects `sorry`, `admit`, `axiom`, `native_decide`, `@[extern]`, `implemented_by`, `unsafe`, ignores comments/strings appropriately, and respects `--allow-sorry` / `--allow-native-decide`.
  - `#print axioms` output parser accepts `{propext, Classical.choice, Quot.sound}` and rejects `sorryAx`, `Lean.ofReduceBool`, `Lean.trustCompiler`, and custom axioms.
  - `cyclopsctl lean check` exits 0 on clean mocked `lake build` + clean axioms, and exits non-zero on build failure or cheat axioms.
  - `cyclopsctl lean measure` emits valid JSON with accurate `score`, `parts`, `constraints`, and `valid=false` on cheat violations.
- `tests/test_doctor.py`:
  - Lean check is skipped when no `lakefile.*` exists, passes when mocked `lake`/`lean` succeed, and reports actionable failure/warnings when `lake` is missing or Mathlib cache is absent.
- `tests/test_iteration_parse.py`, `tests/test_iteration_cli.py`, `tests/test_config.py`, `tests/test_cyclopsctl_toml_example.py`:
  - Parse/config/status coverage for all six new keys, plus synced `SKILL.md` template vs repo copy check.
- `tests/test_init_scaffold.py`, `tests/test_reference_sync.py`, `tests/test_readme_docs.py`:
  - `prd.example.md` matches `src/cyclopsctl/templates/prd.example.md` byte-for-byte, still scans as a plain PRD (all new research/Lean examples remain inside fenced blocks), and `README.md` / `docs/index.md` cover `cyclopsctl lean`.

## Acceptance

```bash
python -m pytest tests/test_iteration_objectives.py tests/test_iteration_tree.py tests/test_iteration_measure.py tests/test_iteration_plan.py tests/test_iteration_loop.py tests/test_iteration_parse.py tests/test_iteration_cli.py tests/test_iteration_prompt.py tests/test_lean.py tests/test_lean_cli.py tests/test_doctor.py tests/test_config.py tests/test_cyclopsctl_toml_example.py tests/test_init_scaffold.py tests/test_reference_sync.py tests/test_readme_docs.py
```

Full `python -m pytest` passes.

## Documentation & operator templates

Update in the same phase:

- **`prd.example.md` and `src/cyclopsctl/templates/prd.example.md` (keep byte-for-byte identical):** extend the `### Iteration (scored loop)` section with concise **fenced** examples showing how to declare v2 + research/Lean loop settings (`screen`, `confirm_runs`, `min_delta`, `max_cost`, `protected_paths`, `preserve_paths`, `pivot_after`, `domain`, and `cyclopsctl lean check` / `cyclopsctl lean measure`). Keep every example strictly inside markdown fences so `prd.example.md` continues to scan as a plain PRD (`phases off, cloud marking off, iteration off`).
- **`.cursor/skills/cyclopsctl/SKILL.md` and `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` (keep aligned: `.` in committed copy, `{{PROJECT_ROOT}}` in template):** extend **Iteration mode (scored loop)** to note `protected_paths` / `preserve_paths` / validity `constraints` / `pivot_after` / `domain` and add `cyclopsctl lean check` and `cyclopsctl lean measure` to the operator command table (no `CURSOR_API_KEY` required).
- `docs/guides/iteration-operator-surfaces.md` and `README.md` — add `cyclopsctl lean check` / `cyclopsctl lean measure` to the command table and keep the three operator surfaces in sync.
- `docs/tasks/iteration.md` — document `protected_paths`, `preserve_paths`, `constraints`/`valid`, `hypothesis`/`strategy`, `pivot_after`, `domain`, and per-stage timeouts.
- `docs/setup/iteration-config.md` and `docs/setup/cli-configuration.md` — document the six new `[iteration]` TOML keys.
- `docs/cli/lean-cli.md` — new operator doc for `cyclopsctl lean check` and `cyclopsctl lean measure`, linked from `docs/index.md` and `README.md`.
- `docs/cli/doctor-cli.md` — document the conditional Lean 4 toolchain diagnostic row.
