# Phase definitions (`phases.json`)

Tag-keyed phase and gate **definitions** for the phase-gates PRD (`docs/archive/prd-math.md`). This module is read-only load/validation. Runtime gate state lives in `phase-state.json` — see `docs/tasks/phase-state.md`.

## Layout

```text
.cyclopsctl/tasks/phases.json   # tag-keyed, same shape as tasks.json keys
```

Example (one tag):

```json
{
  "master": {
    "phases": [
      { "name": "orient", "gate": { "id": "G0", "mechanical": "python scripts/gate_g0.py" } },
      { "name": "calibrate", "gate": { "id": "G1" } },
      { "name": "close" }
    ]
  }
}
```

Field semantics match `docs/archive/prd-math.md` (gate defaults: `timeoutMinutes` 30, `human` false, `replan` true; `replan` on the last phase is accepted but ignored at runtime).

## Module

`src/cyclopsctl/phases/definitions.py`:

| API | Purpose |
|-----|---------|
| `resolve_phases_json_path` | Project-root path to `phases.json` |
| `load_phases_definitions(project_root, tag)` | Returns `PhasesConfig` or `None` when the file or tag entry is missing; validates the **entire** document when the file exists |
| `PhasesConfig` / `PhaseDefinition` / `PhaseGate` | Parsed, immutable dataclasses |
| `PhasesDefinitionError` | Invalid JSON, unknown keys, duplicates, or bad types |

Validation rules: non-empty unique phase `name` and gate `id` per tag; only documented keys on tag entries (`phases`), phases (`name`, `gate`), and gates; non-empty strings where required; boolean and list types for gate options.

## Startup

`cli.py` calls `load_phases_definitions` before the SDK bridge when `phases.json` exists, for the run tag (`--tag` or `TaskStore.current_tag()`). Invalid definitions fail the run with `PhasesDefinitionError` (included in `KNOWN_RUN_ERRORS`). Tags with no entry in the file behave as non-phased (no error). When the tag has phases, the same startup hook also validates task `phase` membership and cross-phase dependencies — see `docs/tasks/phases-validation.md`.

## Tests

`tests/test_phases_definitions.py` — valid multi-phase document, duplicate name/id, unknown gate keys, empty names, missing file and unknown tag.