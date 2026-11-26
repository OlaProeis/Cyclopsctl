# Phased Math queue fixtures

Reusable pytest helpers that mimic the **Math** research queue shape from `docs/archive/prd-math.md` without touching `G:\DEV\Math`: four phases (`orient`, `calibrate`, `discover`, `close`), gates **G0–G2**, and **115** tasks (41 / 36 / 24 / 14).

## Layout

| Path | Role |
|------|------|
| `tests/fixtures/phased_math_queue/factory.py` | Build tasks, `phases.json`, empty `phase-state.json`, and fake gate scripts |
| `tests/fixtures/phased_math_queue/__init__.py` | Public exports |
| `tests/test_phased_fixtures.py` | Self-test: counts, `validate_phased_tasks`, gate script hooks |

## Task shape

- Sequential integer ids **1–115**; each phase is a linear dependency chain.
- The first task in **calibrate**, **discover**, and **close** depends on the last task of the previous phase (no cross-phase edges into a later phase).
- Default status is `pending`; optional `mutate_tasks` callback can adjust the list before write (acceptance scenarios in tasks 31–34).

## `install_phased_math_queue`

Writes under a caller-supplied `project_root`:

- `.cyclopsctl/tasks/tasks.json` (tag default `master`)
- `.cyclopsctl/tasks/phases.json` — G0 on orient, G1 on calibrate, G2 on discover; **close** has no gate
- `.cyclopsctl/tasks/phase-state.json` — `{}` (empty document; per-tag state loads with default gates)
- `scripts/gate_g0.py`, `gate_g1.py`, `gate_g2.py` — minimal `sys.exit(<code>)` scripts

Mechanical commands use `sys.executable` so Windows and CI agree.

## `GateScriptHooks`

Configures fake gate behavior for acceptance tests:

- Per-gate exit codes (`g0_exit_code`, …)
- `human` and `replan` flags per gate
- `extra_mechanical` — override the command string for a gate id

## Pytest fixtures (`tests/conftest.py`)

- **`phased_math_queue`** — full tree under `tmp_path / "phased-math"`; returns `PhasedMathQueueFixture`
- **`phased_math_queue_factory`** — callable `(parent, subdir=..., **install_kwargs) -> PhasedMathQueueFixture`

Helpers such as `build_math_shaped_tasks()` and `load_installed_phases_config()` work without writing disk when tests only need in-memory data.

## Self-test

```bash
pytest tests/test_phased_fixtures.py -q
```

## Related

- `docs/testing/phased-acceptance-unattended.md` — scenario 1 integration test (`test_phase_acceptance_unattended.py`) on this fixture
- `docs/archive/prd-math.md` — acceptance scenarios (unattended run, failed G1, human G0, stuck cap) that consume these fixtures in tasks 31–34; scenario docs: `phased-acceptance-unattended.md`, `phased-acceptance-negative.md`, `phased-acceptance-human.md`, `phased-acceptance-stuck-cap.md`
- `docs/tasks/phases-validation.md` — compact Math-shaped validation sample in `tests/test_phases_validation.py` (nine tasks, not the full 115)