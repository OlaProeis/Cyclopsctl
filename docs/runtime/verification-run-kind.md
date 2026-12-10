# Verification run kinds and maintenance dashboard

Orchestrator-owned verification can run more than once per cycle: an initial full suite, one immediate flake repeat, then post–verify-fix re-runs. The Rich dashboard and JSONL cycle log label each kind distinctly so operators can tell a flake retry from a fix attempt, and so the UI does not jump to `verify-fix` before a fix agent actually starts.

## `run_kind` on suite events

`CycleLogger.log_suite_start` and `log_suite_result` accept `run_kind: str = "initial"` (`"initial"` | `"flake"` | `"fix"`). Both emit `"run_kind"` on `suite_start` and `suite_result` JSONL payloads.

`_run_orchestrator_verification` in `loop.py` sets:

| Run | `attempt` | `run_kind` | Log name pattern |
|-----|-----------|------------|------------------|
| First suite | `0` | `initial` | `verify-cycle-N.log` |
| Flake repeat | `1` | `flake` | `verify-cycle-N-flake.log` |
| After verify-fix | `1…max_fix_attempts` | `fix` | `verify-cycle-N-fixK.log` |

## Rich dashboard labels

`RunDashboardState.suite_run_kind` feeds `format_suite_step_label`:

- `initial` → `Full verification (cyclopsctl)`
- `flake` → `Full verification (cyclopsctl) · flake re-run`
- `fix` → `Full verification (cyclopsctl) · fix #{attempt} re-run`

Running time and log file name still append when applicable.

## `expect_fix` and phase timing

`RichCycleLogger.log_suite_result` takes `expect_fix: bool = False`. When the suite fails:

- `expect_fix=True` → `state.phase` becomes `verify-fix` (fix follow-up next).
- `expect_fix=False` → phase stays `verification` (e.g. flake retry about to start).

`loop.py` sets `expect_fix` after each run: ordinary first failures stay on `verification` until the flake repeat; failures after the flake repeat or after a fix re-run set `expect_fix` when another fix attempt may follow.

## Between-cycle maintenance view

`RunDashboardState.begin_maintenance` and `RichCycleLogger.begin_maintenance_dashboard` switch to phase `maintenance`: single-column layout (like `clean-main`), header **Run-health maintenance**, task line with anomaly kind, one step **Run-health maintenance agent**, and stall heartbeat while the maintenance agent runs. Loop wiring that calls `begin_maintenance_dashboard` is added in later verification-health tasks.

Tests: `tests/test_logging.py`, `tests/test_tui.py`, `tests/test_flake_retry.py`.