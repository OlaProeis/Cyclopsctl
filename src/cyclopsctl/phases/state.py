"""Tag-keyed ``.cyclopsctl/tasks/phase-state.json`` persistence."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.lock import task_store_lock

NATIVE_PHASE_STATE_JSON_REL = Path(".cyclopsctl/tasks/phase-state.json")

GateLifecycle = Literal["pending", "waiting", "passed", "failed"]
GateWaitingFor = Literal["decision", "protected"]
GateReplanOutcome = Literal["pending", "applied", "unchanged", "rejected"]

_GATE_LIFECYCLES = frozenset({"pending", "waiting", "passed", "failed"})
_GATE_WAITING_FOR = frozenset({"decision", "protected"})
_GATE_REPLAN_OUTCOMES = frozenset({"pending", "applied", "unchanged", "rejected"})

_TAG_ENTRY_KEYS = frozenset({"gates", "phases"})


class PhaseStateError(Exception):
    """Base error for phase-state storage operations."""


class PhaseStateCorruptError(PhaseStateError):
    """Raised when phase-state JSON is invalid or fails schema validation."""


@dataclass
class GateRuntimeState:
    """Runtime fields persisted per gate id."""

    state: GateLifecycle = "pending"
    reason: str | None = None
    waiting_for: GateWaitingFor | None = None
    evaluated_at: str | None = None
    exit_code: int | None = None
    log_path: str | None = None
    skipped_task_ids: tuple[int, ...] = ()
    decision: str | None = None
    note: str | None = None
    deferred_task_ids: tuple[int, ...] = ()
    protected_hashes: dict[str, str] = field(default_factory=dict)
    replan: GateReplanOutcome | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"state": self.state}
        if self.reason is not None:
            payload["reason"] = self.reason
        if self.waiting_for is not None:
            payload["waitingFor"] = self.waiting_for
        if self.evaluated_at is not None:
            payload["evaluatedAt"] = self.evaluated_at
        if self.exit_code is not None:
            payload["exitCode"] = self.exit_code
        if self.log_path is not None:
            payload["logPath"] = self.log_path
        if self.skipped_task_ids:
            payload["skippedTaskIds"] = list(self.skipped_task_ids)
        if self.decision is not None:
            payload["decision"] = self.decision
        if self.note is not None:
            payload["note"] = self.note
        if self.deferred_task_ids:
            payload["deferredTaskIds"] = list(self.deferred_task_ids)
        if self.protected_hashes:
            payload["protectedHashes"] = dict(sorted(self.protected_hashes.items()))
        if self.replan is not None:
            payload["replan"] = self.replan
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, gate_id: str) -> GateRuntimeState:
        raw_state = data.get("state", "pending")
        if raw_state not in _GATE_LIFECYCLES:
            raise PhaseStateCorruptError(
                f"gate {gate_id!r}: state must be pending, waiting, passed, or failed"
            )
        waiting_for = data.get("waitingFor")
        if waiting_for is not None and waiting_for not in _GATE_WAITING_FOR:
            raise PhaseStateCorruptError(
                f"gate {gate_id!r}: waitingFor must be decision or protected"
            )
        replan = data.get("replan")
        if replan is not None and replan not in _GATE_REPLAN_OUTCOMES:
            raise PhaseStateCorruptError(
                f"gate {gate_id!r}: replan must be pending, applied, unchanged, or rejected"
            )
        exit_code = data.get("exitCode")
        if exit_code is not None and not isinstance(exit_code, int):
            raise PhaseStateCorruptError(f"gate {gate_id!r}: exitCode must be an integer")
        return cls(
            state=raw_state,
            reason=_optional_str(data.get("reason")),
            waiting_for=waiting_for,
            evaluated_at=_optional_str(data.get("evaluatedAt")),
            exit_code=exit_code,
            log_path=_optional_str(data.get("logPath")),
            skipped_task_ids=_parse_int_list(
                data.get("skippedTaskIds"), label=f"gate {gate_id!r} skippedTaskIds"
            ),
            decision=_optional_str(data.get("decision")),
            note=_optional_str(data.get("note")),
            deferred_task_ids=_parse_int_list(
                data.get("deferredTaskIds"), label=f"gate {gate_id!r} deferredTaskIds"
            ),
            protected_hashes=_parse_string_map(
                data.get("protectedHashes"), label=f"gate {gate_id!r} protectedHashes"
            ),
            replan=replan,
        )


@dataclass
class PhaseCounterState:
    """Per-phase counters (for example stuck replan cap)."""

    stuck_replans: int = 0

    def to_dict(self) -> dict[str, Any]:
        if self.stuck_replans == 0:
            return {}
        return {"stuckReplans": self.stuck_replans}

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, phase_name: str) -> PhaseCounterState:
        raw = data.get("stuckReplans", 0)
        if not isinstance(raw, int) or raw < 0:
            raise PhaseStateCorruptError(
                f"phase {phase_name!r}: stuckReplans must be a non-negative integer"
            )
        return cls(stuck_replans=raw)


@dataclass
class PhaseTagState:
    """Runtime state for a single tag."""

    tag: str
    gates: dict[str, GateRuntimeState] = field(default_factory=dict)
    phases: dict[str, PhaseCounterState] = field(default_factory=dict)

    def gate_state(self, gate_id: str) -> GateRuntimeState:
        """Return stored gate state, defaulting to ``pending`` when absent."""
        return self.gates.get(gate_id, GateRuntimeState())

    def to_tag_dict(self) -> dict[str, Any]:
        gates_payload = {
            gate_id: gate.to_dict() for gate_id, gate in sorted(self.gates.items())
        }
        phases_payload: dict[str, Any] = {}
        for name, counter in sorted(self.phases.items()):
            entry = counter.to_dict()
            if entry:
                phases_payload[name] = entry
        payload: dict[str, Any] = {}
        if gates_payload:
            payload["gates"] = gates_payload
        if phases_payload:
            payload["phases"] = phases_payload
        return payload


def resolve_phase_state_path(project_root: Path) -> Path:
    """Return the phase-state.json path under the project root."""
    return (project_root / NATIVE_PHASE_STATE_JSON_REL).resolve()


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PhaseStateCorruptError("expected a string value")
    stripped = value.strip()
    return stripped or None


def _parse_int_list(value: Any, *, label: str) -> tuple[int, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PhaseStateCorruptError(f"{label} must be a list of integers")
    out: list[int] = []
    for index, item in enumerate(value):
        if not isinstance(item, int):
            raise PhaseStateCorruptError(
                f"{label}[{index}] must be an integer, got {type(item).__name__}"
            )
        out.append(item)
    return tuple(out)


def _parse_string_map(value: Any, *, label: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise PhaseStateCorruptError(f"{label} must be an object")
    out: dict[str, str] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            raise PhaseStateCorruptError(f"{label} keys must be non-empty strings")
        if not isinstance(raw, str):
            raise PhaseStateCorruptError(f"{label}[{key!r}] must be a string")
        out[key.strip()] = raw
    return out


def _read_json_file(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PhaseStateCorruptError(f"unable to read phase-state file: {path}") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PhaseStateCorruptError(
            f"phase-state file contains invalid JSON: {path}: {exc}"
        ) from exc


def _validate_document(data: Any) -> dict[str, PhaseTagState]:
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise PhaseStateCorruptError("phase-state document must be a JSON object")
    by_tag: dict[str, PhaseTagState] = {}
    for tag_name, tag_data in data.items():
        tag = _require_non_empty_str(tag_name, label="phase-state tag key")
        if not isinstance(tag_data, dict):
            raise PhaseStateCorruptError(
                f"phase-state entry for tag {tag!r} must be an object"
            )
        unknown = set(tag_data) - _TAG_ENTRY_KEYS
        if unknown:
            names = ", ".join(sorted(unknown))
            raise PhaseStateCorruptError(f"tag {tag!r}: unknown keys: {names}")

        gates: dict[str, GateRuntimeState] = {}
        raw_gates = tag_data.get("gates", {})
        if raw_gates is None:
            raw_gates = {}
        if not isinstance(raw_gates, dict):
            raise PhaseStateCorruptError(f"tag {tag!r}: gates must be an object")
        for gate_id, gate_data in raw_gates.items():
            gid = _require_non_empty_str(gate_id, label=f"tag {tag!r} gate id")
            if not isinstance(gate_data, dict):
                raise PhaseStateCorruptError(f"gate {gid!r} must be an object")
            gates[gid] = GateRuntimeState.from_dict(gate_data, gate_id=gid)

        phases: dict[str, PhaseCounterState] = {}
        raw_phases = tag_data.get("phases", {})
        if raw_phases is None:
            raw_phases = {}
        if not isinstance(raw_phases, dict):
            raise PhaseStateCorruptError(f"tag {tag!r}: phases must be an object")
        for phase_name, phase_data in raw_phases.items():
            pname = _require_non_empty_str(phase_name, label=f"tag {tag!r} phase name")
            if not isinstance(phase_data, dict):
                raise PhaseStateCorruptError(f"phase {pname!r} must be an object")
            phases[pname] = PhaseCounterState.from_dict(phase_data, phase_name=pname)

        by_tag[tag] = PhaseTagState(tag=tag, gates=gates, phases=phases)
    return by_tag


def _require_non_empty_str(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PhaseStateCorruptError(f"{label} must be a non-empty string")
    return value.strip()


def _serialize_document(by_tag: dict[str, PhaseTagState]) -> str:
    payload: dict[str, Any] = {}
    for tag in sorted(by_tag):
        tag_payload = by_tag[tag].to_tag_dict()
        if tag_payload:
            payload[tag] = tag_payload
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def load_phase_state(path: Path, tag: str) -> PhaseTagState:
    """Load runtime phase state for ``tag``, with empty defaults when unset."""
    normalized = tag.strip()
    if not normalized:
        raise PhaseStateError("tag name must be non-empty")
    data = _read_json_file(path)
    document = _validate_document(data)
    stored = document.get(normalized)
    if stored is None:
        return PhaseTagState(tag=normalized)
    return PhaseTagState(
        tag=normalized,
        gates=dict(stored.gates),
        phases=dict(stored.phases),
    )


def save_phase_state(
    path: Path,
    state: PhaseTagState,
    *,
    merge: bool = True,
) -> None:
    """Persist ``state`` for its tag under an advisory lock and atomic write."""
    tag = state.tag.strip()
    if not tag:
        raise PhaseStateError("tag name must be non-empty")

    with task_store_lock(path):
        if merge and path.is_file():
            data = _read_json_file(path)
            document = _validate_document(data)
        else:
            document = {}

        document[tag] = PhaseTagState(
            tag=tag,
            gates=dict(state.gates),
            phases=dict(state.phases),
        )
        write_atomic(path, _serialize_document(document))


__all__ = [
    "GateLifecycle",
    "GateReplanOutcome",
    "GateRuntimeState",
    "GateWaitingFor",
    "NATIVE_PHASE_STATE_JSON_REL",
    "PhaseCounterState",
    "PhaseStateCorruptError",
    "PhaseStateError",
    "PhaseTagState",
    "load_phase_state",
    "resolve_phase_state_path",
    "save_phase_state",
]