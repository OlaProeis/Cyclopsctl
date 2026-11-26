"""Append-only JSONL audit log for gate and stuck replan attempts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

REPLAN_LOG_REL = Path(".cyclopsctl/logs/replan.jsonl")

ReplanKind = Literal["gate", "stuck"]
ReplanOutcome = Literal["applied", "unchanged", "rejected"]

_KINDS: frozenset[str] = frozenset({"gate", "stuck"})
_OUTCOMES: frozenset[str] = frozenset({"applied", "unchanged", "rejected"})


class ReplanLogError(ValueError):
    """Invalid replan log fields."""


def resolve_replan_log_path(project_root: Path) -> Path:
    """``.cyclopsctl/logs/replan.jsonl`` under *project_root*."""
    return (project_root.resolve() / REPLAN_LOG_REL).resolve()


def append_replan_log(
    project_root: Path,
    *,
    tag: str,
    kind: ReplanKind,
    raw_patch: Any,
    outcome: ReplanOutcome,
    gate_id: str | None = None,
    phase: str | None = None,
    agent_id: str | None = None,
    run_id: str | None = None,
    rejection_reason: str | None = None,
    timestamp: datetime | None = None,
    log_path: Path | None = None,
) -> dict[str, Any]:
    """Append one JSON line describing a replan attempt.

    *kind* ``gate`` requires *gate_id*; ``stuck`` requires *phase*. When
    *outcome* is ``rejected``, *rejection_reason* should be set.
    """
    if kind not in _KINDS:
        raise ReplanLogError(f"replan kind must be gate or stuck (got: {kind!r})")
    if outcome not in _OUTCOMES:
        raise ReplanLogError(
            f"replan outcome must be applied, unchanged, or rejected (got: {outcome!r})"
        )
    tag_name = tag.strip()
    if not tag_name:
        raise ReplanLogError("replan log tag must be a non-empty string")

    gate = _optional_text(gate_id)
    phase_name = _optional_text(phase)
    if kind == "gate":
        if gate is None:
            raise ReplanLogError("gate replan log requires gate_id")
    else:
        if phase_name is None:
            raise ReplanLogError("stuck replan log requires phase")

    ts = timestamp or datetime.now(timezone.utc)
    record: dict[str, Any] = {
        "time": ts.isoformat(),
        "tag": tag_name,
        "kind": kind,
        "raw_patch": raw_patch,
        "outcome": outcome,
    }
    if gate is not None:
        record["gate_id"] = gate
    if phase_name is not None:
        record["phase"] = phase_name
    agent = _optional_text(agent_id)
    if agent is not None:
        record["agent_id"] = agent
    run = _optional_text(run_id)
    if run is not None:
        record["run_id"] = run
    reason = _optional_text(rejection_reason)
    if reason is not None:
        record["rejection_reason"] = reason

    path = log_path or resolve_replan_log_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, default=str, sort_keys=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    return record


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ReplanLogError("replan log text fields must be strings")
    stripped = value.strip()
    return stripped or None