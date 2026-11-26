"""Snapshot and restore operator-owned phase JSON during agent cycles."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.phases.definitions import resolve_phases_json_path
from cyclopsctl.phases.state import resolve_phase_state_path


@dataclass(frozen=True)
class PhaseFilesSnapshot:
    """Byte content of ``phases.json`` and ``phase-state.json`` at cycle start."""

    phases: bytes | None
    phase_state: bytes | None


@dataclass(frozen=True)
class PhaseFilesGuardResult:
    """Outcome of comparing live phase files to the cycle-start snapshot."""

    phases_modified: bool
    phase_state_modified: bool
    phases_restored: bool
    phase_state_restored: bool


def capture_phase_files_snapshot(project_root: Path) -> PhaseFilesSnapshot:
    """Read phase definition and runtime files before an agent runs."""
    root = project_root.resolve()
    return PhaseFilesSnapshot(
        phases=_read_bytes(resolve_phases_json_path(root)),
        phase_state=_read_bytes(resolve_phase_state_path(root)),
    )


def guard_phase_files_after_agent_activity(
    project_root: Path,
    snapshot: PhaseFilesSnapshot,
) -> PhaseFilesGuardResult:
    """Detect agent edits to phase JSON and restore the cycle-start bytes."""
    root = project_root.resolve()
    phases_path = resolve_phases_json_path(root)
    phase_state_path = resolve_phase_state_path(root)

    phases_modified = _bytes_changed(phases_path, snapshot.phases)
    phase_state_modified = _bytes_changed(phase_state_path, snapshot.phase_state)

    phases_restored = False
    phase_state_restored = False
    if phases_modified:
        _restore_bytes(phases_path, snapshot.phases)
        phases_restored = True
    if phase_state_modified:
        _restore_bytes(phase_state_path, snapshot.phase_state)
        phase_state_restored = True

    return PhaseFilesGuardResult(
        phases_modified=phases_modified,
        phase_state_modified=phase_state_modified,
        phases_restored=phases_restored,
        phase_state_restored=phase_state_restored,
    )


def _read_bytes(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def _restore_bytes(path: Path, content: bytes | None) -> None:
    if content is None:
        if path.is_file():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _bytes_changed(path: Path, expected: bytes | None) -> bool:
    return _read_bytes(path) != expected


__all__ = [
    "PhaseFilesGuardResult",
    "PhaseFilesSnapshot",
    "capture_phase_files_snapshot",
    "guard_phase_files_after_agent_activity",
]