# Two-tier verification configuration

Cyclopsctl can alternate **targeted** verification (fast, task-scoped) with periodic **full** suite runs so overnight cycles spend less time on redundant full builds while still catching integration regressions. This document covers the `[verification]` keys that describe that schedule. **Parsing and validation** live in `verification.py`. Choosing targeted, full, or skip for a cycle is `resolve_verification_plan` (`verification-plan.md`); the cycle loop does not call it yet.

## Keys

| Setting | Default | Meaning |
|---------|---------|---------|
| `mode` | `"targeted"` | `"targeted"` enables two-tier scheduling fields below; `"full"` keeps legacy behaviour where every orchestrator verification uses the full `command` (case-insensitive). |
| `targeted_command` | `""` | Shell command for targeted cycles. Empty string means fall back to `command` or the handover `## Verification` block (same resolution as today). Must be a TOML string (not a number or bool). |
| `full_every_n_cycles` | `5` | In `mode = "targeted"`, run the full `command` every N cycles (integer ≥ 0; bools rejected). `0` disables the periodic full run (tag-complete behaviour may still apply). |
| `full_on_tag_complete` | `true` | When `mode = "targeted"`, run full verification once the tag's task queue has no runnable work left. Strict bool. |

Existing keys are unchanged and apply alongside these:

- `every_n_cycles` still gates whether the orchestrator runs verification at all on a given cycle (`VerificationConfig.due`). With `mode = "full"`, values greater than `1` behave as before.
- `command`, `timeout_minutes`, `flake_retry`, `escalate_new_regressions`, `run_by`, `on_failure`, and `max_fix_attempts` keep their prior semantics.

CLI overrides use the same `verification_<key>` pattern as other `[verification]` fields where wired in `config.py` (the four tier keys are file-config today).

## Validation

`parse_verification_config` rejects:

- Unknown keys (strict allowlist `_VERIFICATION_KEYS`).
- `mode` outside `targeted` / `full`.
- Non-string `targeted_command`.
- Non-integer, negative, or boolean `full_every_n_cycles`.
- Non-boolean `full_on_tag_complete`.

Constants: `DEFAULT_VERIFICATION_MODE`, `DEFAULT_VERIFICATION_TARGETED_COMMAND`, `DEFAULT_VERIFICATION_FULL_EVERY_N_CYCLES`, `DEFAULT_VERIFICATION_FULL_ON_TAG_COMPLETE`.

## Example

```toml
[verification]
run_by = "orchestrator"
command = "python -m pytest"
mode = "targeted"
targeted_command = "python -m pytest tests/test_foo.py"
full_every_n_cycles = 5
full_on_tag_complete = true
every_n_cycles = 1
```

Commented defaults and field descriptions also appear in `cyclopsctl.toml.example`.

## Modules and tests

| Module | Role |
|--------|------|
| `verification.py` | `VerificationConfig` fields, `parse_verification_config`, `VERIFICATION_MODE_CHOICES`, `resolve_verification_plan` (`verification-plan.md`) |

| Test module | Coverage |
|-------------|----------|
| `tests/test_verification_tiers.py` | Defaults, valid tier keys, invalid `mode` / `full_every_n_cycles` / `full_on_tag_complete` / `targeted_command`, `every_n_cycles` with `mode = "full"` |

Related: `orchestrator-verification.md` (orchestrator run flow), `verification-waste-cuts.md` (flake and digest skips after a run is scheduled).