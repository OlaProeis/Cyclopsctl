"""Load and validate tag-keyed ``.cyclopsctl/tasks/phases.json`` definitions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NATIVE_PHASES_JSON_REL = Path(".cyclopsctl/tasks/phases.json")

_PHASE_KEYS = frozenset({"name", "gate"})
_GATE_KEYS = frozenset(
    {
        "id",
        "mechanical",
        "timeoutMinutes",
        "human",
        "replan",
        "evidence",
        "protected",
    }
)
_TAG_ENTRY_KEYS = frozenset({"phases"})


class PhasesDefinitionError(Exception):
    """Raised when ``phases.json`` is invalid or fails validation."""


@dataclass(frozen=True)
class PhaseGate:
    id: str
    mechanical: str | None = None
    timeout_minutes: int = 30
    human: bool = False
    replan: bool = True
    evidence: tuple[str, ...] = ()
    protected: tuple[str, ...] = ()


@dataclass(frozen=True)
class PhaseDefinition:
    name: str
    gate: PhaseGate | None = None


@dataclass(frozen=True)
class PhasesConfig:
    tag: str
    phases: tuple[PhaseDefinition, ...]


def resolve_phases_json_path(project_root: Path) -> Path:
    """Return the phases.json path under the project root."""
    return (project_root / NATIVE_PHASES_JSON_REL).resolve()


def _read_phases_json(path: Path) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PhasesDefinitionError(f"unable to read phases file: {path}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PhasesDefinitionError(
            f"phases file contains invalid JSON: {path}: {exc}"
        ) from exc


def _require_non_empty_str(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PhasesDefinitionError(f"{label} must be a non-empty string")
    return value.strip()


def _parse_string_list(value: Any, *, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PhasesDefinitionError(f"{label} must be an array of strings")
    items: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise PhasesDefinitionError(
                f"{label}[{index}] must be a non-empty string"
            )
        items.append(item.strip())
    return tuple(items)


def _parse_gate(raw: dict[str, Any], *, tag: str, phase_name: str) -> PhaseGate:
    unknown = set(raw) - _GATE_KEYS
    if unknown:
        names = ", ".join(sorted(unknown))
        raise PhasesDefinitionError(
            f"tag {tag!r} phase {phase_name!r}: gate has unknown keys: {names}"
        )

    gate_id = _require_non_empty_str(raw.get("id"), label=f"gate id for phase {phase_name!r}")

    mechanical: str | None = None
    if "mechanical" in raw:
        mechanical = _require_non_empty_str(
            raw.get("mechanical"),
            label=f"gate.mechanical for phase {phase_name!r}",
        )

    timeout_minutes = 30
    if "timeoutMinutes" in raw:
        timeout = raw.get("timeoutMinutes")
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            raise PhasesDefinitionError(
                f"gate.timeoutMinutes for phase {phase_name!r} must be a positive integer"
            )
        timeout_minutes = timeout

    human = False
    if "human" in raw:
        human_val = raw.get("human")
        if not isinstance(human_val, bool):
            raise PhasesDefinitionError(
                f"gate.human for phase {phase_name!r} must be a boolean"
            )
        human = human_val

    replan = True
    if "replan" in raw:
        replan_val = raw.get("replan")
        if not isinstance(replan_val, bool):
            raise PhasesDefinitionError(
                f"gate.replan for phase {phase_name!r} must be a boolean"
            )
        replan = replan_val

    evidence = _parse_string_list(
        raw.get("evidence"),
        label=f"gate.evidence for phase {phase_name!r}",
    )
    protected = _parse_string_list(
        raw.get("protected"),
        label=f"gate.protected for phase {phase_name!r}",
    )

    return PhaseGate(
        id=gate_id,
        mechanical=mechanical,
        timeout_minutes=timeout_minutes,
        human=human,
        replan=replan,
        evidence=evidence,
        protected=protected,
    )


def _parse_phases_for_tag(raw_phases: Any, *, tag: str) -> tuple[PhaseDefinition, ...]:
    if not isinstance(raw_phases, list):
        raise PhasesDefinitionError(f"tag {tag!r}: phases must be an array")
    if not raw_phases:
        raise PhasesDefinitionError(f"tag {tag!r}: phases must not be empty")

    seen_names: set[str] = set()
    seen_gate_ids: set[str] = set()
    parsed: list[PhaseDefinition] = []

    for index, entry in enumerate(raw_phases):
        if not isinstance(entry, dict):
            raise PhasesDefinitionError(
                f"tag {tag!r}: phases[{index}] must be an object"
            )
        unknown = set(entry) - _PHASE_KEYS
        if unknown:
            names = ", ".join(sorted(unknown))
            raise PhasesDefinitionError(
                f"tag {tag!r}: phases[{index}] has unknown keys: {names}"
            )

        name = _require_non_empty_str(
            entry.get("name"),
            label=f"tag {tag!r} phases[{index}].name",
        )
        if name in seen_names:
            raise PhasesDefinitionError(
                f"tag {tag!r}: duplicate phase name {name!r}"
            )
        seen_names.add(name)

        gate: PhaseGate | None = None
        if "gate" in entry:
            gate_raw = entry.get("gate")
            if gate_raw is None:
                raise PhasesDefinitionError(
                    f"tag {tag!r} phase {name!r}: gate must be an object when present"
                )
            if not isinstance(gate_raw, dict):
                raise PhasesDefinitionError(
                    f"tag {tag!r} phase {name!r}: gate must be an object"
                )
            gate = _parse_gate(gate_raw, tag=tag, phase_name=name)
            if gate.id in seen_gate_ids:
                raise PhasesDefinitionError(
                    f"tag {tag!r}: duplicate gate id {gate.id!r}"
                )
            seen_gate_ids.add(gate.id)

        parsed.append(PhaseDefinition(name=name, gate=gate))

    # Last phase may have a gate; replan on that gate is ignored at runtime (no error).
    return tuple(parsed)


def _validate_phases_document(data: Any) -> dict[str, tuple[PhaseDefinition, ...]]:
    if not isinstance(data, dict):
        raise PhasesDefinitionError("phases document must be a JSON object")

    by_tag: dict[str, tuple[PhaseDefinition, ...]] = {}
    for tag_name, tag_data in data.items():
        tag = _require_non_empty_str(tag_name, label="phases document tag key")
        if not isinstance(tag_data, dict):
            raise PhasesDefinitionError(
                f"phases document entry for tag {tag!r} must be an object"
            )
        unknown = set(tag_data) - _TAG_ENTRY_KEYS
        if unknown:
            names = ", ".join(sorted(unknown))
            raise PhasesDefinitionError(
                f"tag {tag!r}: unknown keys: {names}"
            )
        by_tag[tag] = _parse_phases_for_tag(tag_data.get("phases"), tag=tag)
    return by_tag


def load_phases_definitions(project_root: Path, tag: str) -> PhasesConfig | None:
    """Load validated phase definitions for ``tag``, or ``None`` when unset.

    When ``phases.json`` is missing, returns ``None``. When the file exists,
    the full document is validated and ``None`` is returned if ``tag`` has no
    entry. Raises ``PhasesDefinitionError`` on invalid JSON or schema.
    """
    path = resolve_phases_json_path(project_root)
    if not path.is_file():
        return None

    document = _validate_phases_document(_read_phases_json(path))
    phases = document.get(tag)
    if phases is None:
        return None
    return PhasesConfig(tag=tag, phases=phases)