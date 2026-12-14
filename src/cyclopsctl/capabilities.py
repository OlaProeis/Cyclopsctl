"""Derive queue capability needs from the task store and phase definitions."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

from cyclopsctl.config import CloudConfig
from cyclopsctl.phases.definitions import load_phases_definitions
from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR
from cyclopsctl.tasks.store import TaskStore, TaskStoreNotFoundError

_TERMINAL_STATUSES = frozenset({"done", "cancelled"})


class _CapabilitiesConfig(Protocol):
    """Minimal config surface for :func:`check_queue_capabilities`."""

    cloud: CloudConfig


@dataclass(frozen=True)
class QueueCapabilities:
    """Counts and flags describing what a tag's queue still needs."""

    cloud_tasks: int
    cloud_tasks_needing_repo: int
    cloud_configured: bool
    has_origin_remote: bool | None
    phase_count: int
    gate_count: int
    gates_without_mechanical: int


def _remaining_tasks(tasks: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    out: list[Mapping[str, Any]] = []
    for task in tasks:
        status = task.get("status", "pending")
        if not isinstance(status, str):
            continue
        if status.strip().lower() in _TERMINAL_STATUSES:
            continue
        out.append(task)
    return out


def _phase_gate_counts(project_root: Path, tag: str) -> tuple[int, int, int]:
    config = load_phases_definitions(project_root, tag)
    if config is None:
        return 0, 0, 0

    phase_count = len(config.phases)
    gate_count = 0
    without_mechanical = 0
    for phase in config.phases:
        gate = phase.gate
        if gate is None:
            continue
        gate_count += 1
        mechanical = gate.mechanical
        if mechanical is None or not str(mechanical).strip():
            without_mechanical += 1
    return phase_count, gate_count, without_mechanical


def check_queue_capabilities(
    store: TaskStore,
    tag: str,
    config: _CapabilitiesConfig,
    project_root: Path,
    *,
    run_git: Callable[..., Any] = subprocess.run,
) -> QueueCapabilities:
    """Inspect remaining tasks and phase files for the tag's queue needs."""
    resolved_root = project_root.resolve()
    try:
        raw_tasks = store.load_tag_tasks(tag)
    except TaskStoreNotFoundError:
        raw_tasks = []
    tasks = _remaining_tasks(raw_tasks)

    cloud_tasks = 0
    cloud_tasks_needing_repo = 0
    for task in tasks:
        if task.get("executor") != CLOUD_EXECUTOR:
            continue
        cloud_tasks += 1
        if bool(task.get("needsRepo")):
            cloud_tasks_needing_repo += 1

    cloud_configured = config.cloud.is_configured()

    has_origin_remote: bool | None = None
    if cloud_tasks_needing_repo > 0:
        result = run_git(
            ["git", "remote", "get-url", "origin"],
            cwd=resolved_root,
            capture_output=True,
            text=True,
        )
        has_origin_remote = result.returncode == 0

    phase_count, gate_count, gates_without_mechanical = _phase_gate_counts(
        resolved_root, tag
    )

    return QueueCapabilities(
        cloud_tasks=cloud_tasks,
        cloud_tasks_needing_repo=cloud_tasks_needing_repo,
        cloud_configured=cloud_configured,
        has_origin_remote=has_origin_remote,
        phase_count=phase_count,
        gate_count=gate_count,
        gates_without_mechanical=gates_without_mechanical,
    )


def format_capabilities(caps: QueueCapabilities) -> str:
    """Return a one-line capability report, or ``""`` when nothing is needed."""
    if caps.cloud_tasks == 0 and caps.phase_count == 0:
        return ""

    segments: list[str] = []

    if caps.cloud_tasks > 0:
        task_word = "task" if caps.cloud_tasks == 1 else "tasks"
        cloud_line = f"cloud agent ({caps.cloud_tasks} {task_word}"
        if caps.cloud_tasks_needing_repo > 0:
            cloud_line += (
                f", {caps.cloud_tasks_needing_repo} need the repository"
            )
        cloud_line += ")"

        if not caps.cloud_configured:
            cloud_line += " - [cloud] is not enabled."
        elif caps.cloud_tasks_needing_repo > 0 and caps.has_origin_remote is False:
            cloud_line += " - no origin remote"
        elif caps.cloud_configured and (
            caps.has_origin_remote is True or caps.has_origin_remote is None
        ):
            cloud_line += " - ready"

        segments.append(cloud_line)

    if caps.phase_count > 0:
        segments.append(
            f"Phases ({caps.phase_count}, {caps.gate_count} gates, "
            f"{caps.gates_without_mechanical} without a check)."
        )

    return "Queue needs: " + " ".join(segments)


def report_queue_capabilities_line(
    caps: QueueCapabilities,
    *,
    console: Callable[[str], None],
    log_info: Callable[[str], None],
) -> None:
    """Print a formatted capability line to the console and the run log."""
    line = format_capabilities(caps)
    if not line:
        return
    console(line)
    log_info(line)


class _CloudAssessmentLike(Protocol):
    useful: bool
    reason: str


def format_parse_outcome_lines(
    caps: QueueCapabilities,
    assessment: _CloudAssessmentLike | None,
    tasks: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Build operator lines for a successful PRD parse (capability, assessment, cloud tasks)."""
    lines: list[str] = []
    cap_line = format_capabilities(caps)
    if cap_line:
        lines.append(cap_line)
    if assessment is not None:
        lines.append(
            f"Cloud assessment: useful={assessment.useful} - {assessment.reason}"
        )
    for task in sorted(tasks, key=lambda row: int(row["id"])):
        if task.get("executor") != CLOUD_EXECUTOR:
            continue
        task_id = task.get("id")
        title = str(task.get("title", ""))
        reason = str(task.get("executorReason", ""))
        lines.append(f"  task {task_id}: {title} - {reason}")
    return lines


def report_parse_outcome(
    console: Callable[[str], None],
    caps: QueueCapabilities,
    assessment: _CloudAssessmentLike | None,
    tasks: Sequence[Mapping[str, Any]],
) -> None:
    """Print parse outcome to the console and the cyclopsctl logger."""
    for line in format_parse_outcome_lines(caps, assessment, tasks):
        console(line)
        logger.info(line)