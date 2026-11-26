"""Content hashes for gate ``protected`` paths at cycle boundaries.

Cycle-start recording is invoked from ``loop.py`` (task 22 — agent guard and phase
JSON snapshot/restore). Gate evaluation consumes :func:`check_gate_protected_files`
from ``phases.evaluate`` (task 15) before any mechanical command runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.phases.definitions import PhaseGate, PhasesConfig
from cyclopsctl.phases.state import GateRuntimeState, PhaseTagState
from cyclopsctl.project_setup import sha256_file

PROTECTED_VIOLATION_PREFIX = "protected file changed: "


@dataclass(frozen=True)
class ProtectedFileViolation:
    """A protected path is missing or no longer matches its recorded hash."""

    path: str
    reason: str

    @classmethod
    def for_path(cls, rel_path: str) -> ProtectedFileViolation:
        normalized = rel_path.replace("\\", "/")
        return cls(path=normalized, reason=f"{PROTECTED_VIOLATION_PREFIX}{normalized}")


def _normalize_rel_path(rel_path: str) -> str:
    return rel_path.replace("\\", "/").lstrip("./")


def _resolve_protected_path(project_root: Path, rel_path: str) -> Path:
    normalized = _normalize_rel_path(rel_path)
    return (project_root / normalized).resolve()


def _hash_file_if_exists(project_root: Path, rel_path: str) -> str | None:
    path = _resolve_protected_path(project_root, rel_path)
    if not path.is_file():
        return None
    return sha256_file(path)


def refresh_protected_hashes(
    project_root: Path,
    *,
    gate: PhaseGate,
    gate_runtime: GateRuntimeState,
) -> None:
    """Replace recorded hashes with the current content of existing protected files.

    Missing files are dropped from ``protectedHashes`` so the next evaluation
    treats them as absent rather than as a stale digest.
    """
    refreshed: dict[str, str] = {}
    for rel_path in gate.protected:
        key = _normalize_rel_path(rel_path)
        digest = _hash_file_if_exists(project_root, rel_path)
        if digest is None:
            continue
        refreshed[key] = digest
    gate_runtime.protected_hashes = refreshed


def record_missing_protected_hashes(
    project_root: Path,
    *,
    gate: PhaseGate,
    gate_runtime: GateRuntimeState,
) -> bool:
    """Hash existing ``gate.protected`` files that have no entry in ``protectedHashes``.

    Mutates ``gate_runtime`` in place. Returns ``True`` when at least one hash was added.
    """
    changed = False
    for rel_path in gate.protected:
        key = _normalize_rel_path(rel_path)
        if key in gate_runtime.protected_hashes:
            continue
        digest = _hash_file_if_exists(project_root, rel_path)
        if digest is None:
            continue
        gate_runtime.protected_hashes[key] = digest
        changed = True
    return changed


def record_protected_hashes_for_config(
    project_root: Path,
    phases_config: PhasesConfig,
    tag_state: PhaseTagState,
) -> bool:
    """Record missing hashes for every gate on ``phases_config`` that lists protected paths."""
    changed = False
    for phase in phases_config.phases:
        gate = phase.gate
        if gate is None or not gate.protected:
            continue
        runtime = tag_state.gates.setdefault(gate.id, GateRuntimeState())
        if record_missing_protected_hashes(project_root, gate=gate, gate_runtime=runtime):
            changed = True
    return changed


def record_protected_hashes_at_cycle_start(
    project_root: Path,
    phases_config: PhasesConfig,
    tag_state: PhaseTagState,
) -> bool:
    """Cycle-start hook: snapshot hashes for newly seen protected files.

    Call from ``loop.py`` at the start of each agent task cycle immediately after
    phase-state is loaded (wired in task 22).
    """
    return record_protected_hashes_for_config(project_root, phases_config, tag_state)


def check_gate_protected_files(
    project_root: Path,
    *,
    gate: PhaseGate,
    gate_runtime: GateRuntimeState,
) -> ProtectedFileViolation | None:
    """Gate-evaluation step 1: record missing hashes, then detect drift or absence.

    Returns a violation when a protected file is missing or its content changed since
    the recorded hash. Does not run mechanical checks or subprocesses.
    """
    if not gate.protected:
        return None

    record_missing_protected_hashes(project_root, gate=gate, gate_runtime=gate_runtime)

    for rel_path in gate.protected:
        key = _normalize_rel_path(rel_path)
        path = _resolve_protected_path(project_root, rel_path)
        if not path.is_file():
            return ProtectedFileViolation.for_path(key)

        recorded = gate_runtime.protected_hashes.get(key)
        current = sha256_file(path)
        if recorded is None:
            gate_runtime.protected_hashes[key] = current
            continue
        if current != recorded:
            return ProtectedFileViolation.for_path(key)

    return None


def apply_protected_violation(
    gate_runtime: GateRuntimeState,
    violation: ProtectedFileViolation,
) -> None:
    """Set gate runtime fields for a protected-file violation (no mechanical verdict)."""
    gate_runtime.state = "waiting"
    gate_runtime.waiting_for = "protected"
    gate_runtime.reason = violation.reason


__all__ = [
    "PROTECTED_VIOLATION_PREFIX",
    "ProtectedFileViolation",
    "apply_protected_violation",
    "check_gate_protected_files",
    "record_missing_protected_hashes",
    "refresh_protected_hashes",
    "record_protected_hashes_at_cycle_start",
    "record_protected_hashes_for_config",
]