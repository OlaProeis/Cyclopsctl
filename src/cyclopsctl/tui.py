"""Rich live terminal dashboard for cyclopsctl runs."""

from __future__ import annotations

import io
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Protocol, TextIO

from rich.console import Console, Group, RenderableType
from rich.control import Control
from rich.panel import Panel
from rich.progress import BarColumn, Progress, TaskProgressColumn, TextColumn
from rich.segment import ControlType, Segment, Segments
from rich.style import Style
from rich.table import Table
from rich.text import Text

from cyclopsctl.doctor import render_diagnostics_rich
from cyclopsctl.interrupt import RunInterruptController
from cyclopsctl.logging import CycleLogRecord, CycleLogger, _iso_timestamp
from cyclopsctl.runner import (
    ActivityCallback,
    DEFAULT_ACTIVITY_PROSE_DISPLAY_MAX_LEN,
    PlanUpdateCallback,
    is_prose_activity_line,
    merge_prose_activity,
    truncate_activity_text,
)
from cyclopsctl.tasks.types import NextTaskResult

DEFAULT_ACTIVITY_BUFFER_SIZE = 8
DEFAULT_ACTIVITY_MAX_VISUAL_LINES = 10
DEFAULT_AGENT_PLAN_MAX_VISIBLE = 12
DEFAULT_QUEUE_STRIP_UPCOMING_CAP = 5
ACTIVITY_REFRESH_INTERVAL_SECONDS = 0.25
ACTIVITY_PANEL_HORIZONTAL_PADDING = 6

# Phases where an SDK agent run is actively in progress and may go silent
# for long stretches (e.g. a slow test suite). A heartbeat reassures the
# user that cyclopsctl has not hung during these windows.
ACTIVE_RUN_PHASES = frozenset({"implementation", "verify-fix", "update", "cloud"})
# Split panes use their own phase names. Heartbeat stays off for waiting,
# ready-to-land, parked, and done.
PANE_HEARTBEAT_PHASES = frozenset({"implementing", "verifying", "verify-fix", "update"})
HEARTBEAT_IDLE_THRESHOLD_SECONDS = 15.0
HEARTBEAT_REFRESH_PER_SECOND = 2


def format_elapsed_short(seconds: float) -> str:
    """Render a duration as a compact human string (``45s``, ``3m 20s``, ``1h 5m``)."""
    total = int(max(0.0, seconds))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class AgentPlanItemStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


STEP_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("resolve", "Resolve next task"),
    ("implementation", "Implementation"),
    ("suite", "Full verification (cyclopsctl)"),
    ("snapshot", "Snapshot handover"),
    ("update", "Update phase"),
    ("verify", "Verify handover"),
    ("cloud_preconditions", "Cloud preconditions"),
    ("cloud_agent", "Cloud agent"),
    ("cloud_result", "Write result"),
)

# Steps that only exist for some runs; hidden while nothing has happened.
OPTIONAL_STEPS: frozenset[str] = frozenset({"suite"})
LOCAL_CYCLE_STEPS: frozenset[str] = frozenset(
    {"implementation", "snapshot", "update", "verify"}
)
CLOUD_CYCLE_STEPS: frozenset[str] = frozenset(
    {"cloud_preconditions", "cloud_agent", "cloud_result"}
)


def _step_icon(status: StepStatus) -> str:
    if status is StepStatus.DONE:
        return "[green]✓[/green]"
    if status is StepStatus.FAILED:
        return "[red]✗[/red]"
    if status is StepStatus.RUNNING:
        return "[yellow]●[/yellow]"
    return "[dim]○[/dim]"


def _parse_agent_plan_status(raw: str) -> AgentPlanItemStatus:
    normalized = raw.strip().lower().replace("-", "_")
    for status in AgentPlanItemStatus:
        if normalized == status.value:
            return status
    return AgentPlanItemStatus.PENDING


def _agent_plan_icon(status: AgentPlanItemStatus | str) -> str:
    resolved = status if isinstance(status, AgentPlanItemStatus) else _parse_agent_plan_status(status)
    if resolved is AgentPlanItemStatus.COMPLETED:
        return "[green]✓[/green]"
    if resolved is AgentPlanItemStatus.IN_PROGRESS:
        return "[yellow]●[/yellow]"
    if resolved is AgentPlanItemStatus.CANCELLED:
        return "[dim strike]✗[/dim strike]"
    return "[dim]○[/dim]"


@dataclass
class AgentPlanItem:
    id: str
    content: str
    status: AgentPlanItemStatus = AgentPlanItemStatus.PENDING


@dataclass
class AgentPlanState:
    """Composer TodoWrite plan items for the current cycle."""

    items: list[AgentPlanItem] = field(default_factory=list)

    def clear(self) -> None:
        self.items.clear()

    def apply_todo_write(
        self,
        todos: Sequence[Mapping[str, Any]],
        *,
        merge: bool,
    ) -> None:
        parsed: list[AgentPlanItem] = []
        for raw in todos:
            todo_id = str(raw.get("id", "")).strip()
            if not todo_id:
                continue
            content = str(raw.get("content", "")).strip()
            status = _parse_agent_plan_status(str(raw.get("status", "pending")))
            parsed.append(AgentPlanItem(id=todo_id, content=content, status=status))

        if not merge:
            self.items = parsed
            return

        by_id = {item.id: item for item in self.items}
        order = [item.id for item in self.items]
        for item in parsed:
            if item.id in by_id:
                by_id[item.id] = item
                order.remove(item.id)
                order.append(item.id)
            else:
                by_id[item.id] = item
                order.append(item.id)
        self.items = [by_id[item_id] for item_id in order]


@dataclass(frozen=True)
class TaskQueueSnapshot:
    """Queue strip inputs captured from ``TaskBackend.list_pending()`` at cycle start."""

    completed_ids: tuple[int, ...]
    current_task_id: int
    pending_ids: tuple[int, ...]
    total_pending: int
    upcoming_cap: int = DEFAULT_QUEUE_STRIP_UPCOMING_CAP


def build_task_queue_snapshot(
    pending_tasks: Sequence[NextTaskResult],
    *,
    current_task_id: int,
    completed_ids: Sequence[int] = (),
    upcoming_cap: int = DEFAULT_QUEUE_STRIP_UPCOMING_CAP,
) -> TaskQueueSnapshot:
    """Build a queue snapshot from backend pending tasks and session context."""
    pending_ids = tuple(task.numeric_id for task in pending_tasks)
    return TaskQueueSnapshot(
        completed_ids=tuple(sorted(completed_ids)),
        current_task_id=current_task_id,
        pending_ids=pending_ids,
        total_pending=len(pending_ids),
        upcoming_cap=upcoming_cap,
    )


def _upcoming_pending_ids(
    pending_ids: Sequence[int],
    current_task_id: int,
    cap: int,
) -> list[int]:
    if cap <= 0:
        return []
    try:
        start = pending_ids.index(current_task_id) + 1
    except ValueError:
        start = 0
    return list(pending_ids[start : start + cap])


@dataclass
class TaskQueueStripState:
    """Session-local queue strip state for Rich and plain rendering."""

    completed_ids: list[int] = field(default_factory=list)
    current_task_id: int | None = None
    pending_ids: list[int] = field(default_factory=list)
    total_pending: int = 0
    upcoming_cap: int = DEFAULT_QUEUE_STRIP_UPCOMING_CAP

    def apply_snapshot(self, snapshot: TaskQueueSnapshot) -> None:
        self.completed_ids = list(snapshot.completed_ids)
        self.current_task_id = snapshot.current_task_id
        self.pending_ids = list(snapshot.pending_ids)
        self.total_pending = snapshot.total_pending
        self.upcoming_cap = snapshot.upcoming_cap

    def mark_task_completed(self, task_id: int) -> None:
        if task_id not in self.completed_ids:
            self.completed_ids.append(task_id)
            self.completed_ids.sort()
        if self.current_task_id == task_id:
            self.current_task_id = None
        if task_id in self.pending_ids:
            self.pending_ids.remove(task_id)
            self.total_pending = len(self.pending_ids)


def _queue_strip_currents(
    state: TaskQueueStripState,
    current_ids: Sequence[int] | None,
) -> list[int]:
    """Current markers: one id for the single-task strip, or every parallel member."""
    if current_ids is None:
        if state.current_task_id is None:
            return []
        return [state.current_task_id]
    return list(current_ids)


def _queue_strip_upcoming(
    state: TaskQueueStripState,
    currents: Sequence[int],
    *,
    multiple: bool,
) -> list[int]:
    if not currents:
        return list(state.pending_ids[: state.upcoming_cap])
    if not multiple:
        return _upcoming_pending_ids(
            state.pending_ids,
            currents[0],
            state.upcoming_cap,
        )
    skip = set(currents)
    indexes = [
        state.pending_ids.index(task_id)
        for task_id in currents
        if task_id in state.pending_ids
    ]
    start = (max(indexes) + 1) if indexes else 0
    upcoming: list[int] = []
    for task_id in state.pending_ids[start:]:
        if task_id in skip:
            continue
        upcoming.append(task_id)
        if len(upcoming) >= state.upcoming_cap:
            break
    return upcoming


def format_queue_strip_line(
    state: TaskQueueStripState,
    *,
    current_ids: Sequence[int] | None = None,
) -> str:
    """Render the queue strip as a plain one-line summary."""
    currents = _queue_strip_currents(state, current_ids)
    if not currents and not state.completed_ids and not state.pending_ids:
        return ""

    parts: list[str] = ["Queue:"]
    for task_id in state.completed_ids:
        parts.append(f"[✓{task_id}]")
    for task_id in currents:
        parts.append(f"[●{task_id}]")
    upcoming = _queue_strip_upcoming(
        state,
        currents,
        multiple=current_ids is not None,
    )
    for task_id in upcoming:
        parts.append(f"[{task_id}]")

    shown_pending = len(currents) + len(upcoming)
    if state.total_pending > shown_pending:
        parts.append("…")
    if state.total_pending > 0:
        parts.append(f"({state.total_pending} pending)")
    return " ".join(parts)


def render_queue_strip_section(
    state: TaskQueueStripState,
    *,
    current_ids: Sequence[int] | None = None,
) -> RenderableType | None:
    """Build the Rich queue strip, or ``None`` when there is nothing to show."""
    line = format_queue_strip_line(state, current_ids=current_ids)
    if not line:
        return None

    currents = _queue_strip_currents(state, current_ids)
    upcoming = _queue_strip_upcoming(
        state,
        currents,
        multiple=current_ids is not None,
    )

    text = Text("Queue:", style="bold")
    text.append(" ")
    for task_id in state.completed_ids:
        text.append("[", style="dim")
        text.append("✓", style="green")
        text.append(f"{task_id}", style="green")
        text.append("] ", style="dim")
    for task_id in currents:
        text.append("[", style="bold")
        text.append("●", style="yellow bold")
        text.append(f"{task_id}", style="yellow bold")
        text.append("] ", style="bold")
    for task_id in upcoming:
        text.append(f"[{task_id}] ", style="dim")

    shown_pending = len(currents) + len(upcoming)
    if state.total_pending > shown_pending:
        text.append("… ", style="dim")
    if state.total_pending > 0:
        text.append(f"({state.total_pending} pending)", style="dim")
    return text


# Side-by-side panes share the row at this console width and above.
PARALLEL_PANE_ROW_MIN_WIDTH = 110


@dataclass(frozen=True)
class ParallelPaneMember:
    """One batch member shown in a split-dashboard pane."""

    id: int
    title: str
    model: str


def _append_activity_to_buffer(
    activity_lines: list[str],
    line: str,
    *,
    max_lines: int = DEFAULT_ACTIVITY_BUFFER_SIZE,
) -> None:
    if not line:
        return
    if (
        activity_lines
        and is_prose_activity_line(line)
        and is_prose_activity_line(activity_lines[-1])
    ):
        activity_lines[-1] = merge_prose_activity(
            activity_lines[-1],
            line,
        )
    else:
        activity_lines.append(line)
    overflow = len(activity_lines) - max_lines
    if overflow > 0:
        del activity_lines[:overflow]


@dataclass
class ParallelPaneState:
    """Mutable phase, detail, idle clock, activity, and plan for one split pane."""

    phase: str = "implementing"
    detail: str = ""
    log_name: str = ""
    last_activity_monotonic: float | None = None
    phase_started_monotonic: float | None = None
    verify_started_monotonic: float | None = None
    activity_lines: list[str] = field(default_factory=list)
    agent_plan: AgentPlanState = field(default_factory=AgentPlanState)


def _coerce_parallel_member(raw: ParallelPaneMember | Mapping[str, Any]) -> ParallelPaneMember:
    if isinstance(raw, ParallelPaneMember):
        return raw
    return ParallelPaneMember(
        id=int(raw["id"]),
        title=str(raw.get("title", "")),
        model=str(raw.get("model", "")),
    )


@dataclass(frozen=True)
class PlanItemSnapshot:
    """Immutable copy of one TodoWrite plan item."""

    id: str
    content: str
    status: str = AgentPlanItemStatus.PENDING.value


@dataclass(frozen=True)
class PaneSnapshot:
    """Immutable copy of one split-dashboard pane and its member metadata."""

    member_id: int
    member_title: str
    member_model: str
    phase: str = "implementing"
    detail: str = ""
    log_name: str = ""
    last_activity_monotonic: float | None = None
    phase_started_monotonic: float | None = None
    verify_started_monotonic: float | None = None
    activity_lines: tuple[str, ...] = ()
    agent_plan_items: tuple[PlanItemSnapshot, ...] = ()


@dataclass(frozen=True)
class DashboardSnapshot:
    """Deeply immutable copy of RunDashboardState for lock-free Rich rendering."""

    cycle_number: int = 0
    total_cycles: int = 0
    next_task_id: int | None = None
    next_task_title: str = ""
    model_id: str = ""
    phase: str = "idle"
    agent_id: str = ""
    run_id: str = ""
    impl_status: str = ""
    update_status: str = ""
    verification_result: str = ""
    verification_detail: str = ""
    cloud_cycle: bool = False
    cloud_checks: tuple[tuple[bool, str], ...] = ()
    operator_warnings: tuple[str, ...] = ()
    activity_lines: tuple[str, ...] = ()
    agent_plan_items: tuple[PlanItemSnapshot, ...] = ()
    queue_completed_ids: tuple[int, ...] = ()
    queue_current_task_id: int | None = None
    queue_pending_ids: tuple[int, ...] = ()
    queue_total_pending: int = 0
    queue_upcoming_cap: int = DEFAULT_QUEUE_STRIP_UPCOMING_CAP
    step_status: tuple[tuple[str, str], ...] = ()
    last_activity_monotonic: float | None = None
    phase_started_monotonic: float | None = None
    complexity_warning: str = ""
    suite_command: str = ""
    suite_log_name: str = ""
    suite_attempt: int = 0
    suite_run_kind: str = "initial"
    suite_tier: str = "full"
    suite_targeted_files: int = 0
    suite_started_monotonic: float | None = None
    suite_result: str = ""
    maintenance_anomaly_kind: str = ""
    maintenance_completed_cycles: int = 0
    context_review_findings: str = ""
    context_review_completed_cycles: int = 0
    context_review_step_status: str = StepStatus.RUNNING.value
    parallel_active: bool = False
    parallel_completed_cycles: int = 0
    parallel_verification_due: bool = False
    parallel_panes: tuple[PaneSnapshot, ...] = ()
    clean_main_task_ids: tuple[int, ...] = ()
    clean_main_completed_cycles: int = 0

    @property
    def suite_seen(self) -> bool:
        return bool(self.suite_command)


def _snapshot_cloud_checks(checks: Sequence[Any]) -> tuple[tuple[bool, str], ...]:
    if not checks:
        return ()
    from cyclopsctl.cloud_executor import format_precondition_check

    result: list[tuple[bool, str]] = []
    for check in checks:
        ok = bool(getattr(check, "ok", False))
        if ok:
            text = str(getattr(check, "name", ""))
        else:
            text = str(format_precondition_check(check))
        result.append((ok, text))
    return tuple(result)


@dataclass
class RunDashboardState:
    """Mutable dashboard state updated by RichCycleLogger."""

    _lock: threading.RLock = field(
        default_factory=threading.RLock,
        init=False,
        repr=False,
        compare=False,
    )
    cycle_number: int = 0
    total_cycles: int = 0
    next_task_id: int | None = None
    next_task_title: str = ""
    # Human-readable label from ``format_model_display_name`` (TUI/logs), not the SDK id.
    model_id: str = ""
    phase: str = "idle"
    agent_id: str = ""
    run_id: str = ""
    impl_status: str = ""
    update_status: str = ""
    verification_result: str = ""
    verification_detail: str = ""
    cloud_cycle: bool = False
    cloud_checks: list[Any] = field(default_factory=list)
    operator_warnings: list[str] = field(default_factory=list)
    activity_lines: list[str] = field(default_factory=list)
    agent_plan: AgentPlanState = field(default_factory=AgentPlanState)
    queue_strip: TaskQueueStripState = field(default_factory=TaskQueueStripState)
    step_status: dict[str, StepStatus] = field(
        default_factory=lambda: {key: StepStatus.PENDING for key, _ in STEP_DEFINITIONS}
    )
    last_activity_monotonic: float | None = None
    phase_started_monotonic: float | None = None
    complexity_warning: str = ""
    # Orchestrator-owned verification (full suite) for the current cycle.
    suite_command: str = ""
    suite_log_name: str = ""
    suite_attempt: int = 0
    suite_run_kind: str = "initial"
    suite_tier: str = "full"
    suite_targeted_files: int = 0
    suite_started_monotonic: float | None = None
    suite_result: str = ""
    maintenance_anomaly_kind: str = ""
    maintenance_completed_cycles: int = 0
    context_review_findings: str = ""
    context_review_completed_cycles: int = 0
    context_review_step_status: StepStatus = StepStatus.RUNNING
    # Split batch view. Inactive until begin_parallel; render stays single-column.
    parallel_active: bool = False
    parallel_members: list[ParallelPaneMember] = field(default_factory=list)
    parallel_completed_cycles: int = 0
    parallel_verification_due: bool = False
    parallel_queue: TaskQueueSnapshot | None = None
    parallel_panes: dict[int, ParallelPaneState] = field(default_factory=dict)
    clean_main_task_ids: list[int] = field(default_factory=list)
    clean_main_completed_cycles: int = 0

    def snapshot(self) -> DashboardSnapshot:
        """Return a deeply immutable snapshot of the current dashboard state."""
        with self._lock:
            plan_items = tuple(
                PlanItemSnapshot(
                    id=str(item.id),
                    content=str(item.content),
                    status=item.status.value
                    if isinstance(item.status, AgentPlanItemStatus)
                    else str(item.status),
                )
                for item in self.agent_plan.items
            )
            panes: list[PaneSnapshot] = []
            for member in self.parallel_members:
                pane = self.parallel_panes.get(member.id)
                if pane is None:
                    panes.append(
                        PaneSnapshot(
                            member_id=int(member.id),
                            member_title=str(member.title),
                            member_model=str(member.model),
                        )
                    )
                else:
                    pane_plan = tuple(
                        PlanItemSnapshot(
                            id=str(item.id),
                            content=str(item.content),
                            status=item.status.value
                            if isinstance(item.status, AgentPlanItemStatus)
                            else str(item.status),
                        )
                        for item in pane.agent_plan.items
                    )
                    panes.append(
                        PaneSnapshot(
                            member_id=int(member.id),
                            member_title=str(member.title),
                            member_model=str(member.model),
                            phase=str(pane.phase),
                            detail=str(pane.detail),
                            log_name=str(pane.log_name),
                            last_activity_monotonic=pane.last_activity_monotonic,
                            phase_started_monotonic=pane.phase_started_monotonic,
                            verify_started_monotonic=pane.verify_started_monotonic,
                            activity_lines=tuple(str(line) for line in pane.activity_lines),
                            agent_plan_items=pane_plan,
                        )
                    )
            steps = tuple(
                (
                    str(key),
                    status.value if isinstance(status, StepStatus) else str(status),
                )
                for key, status in self.step_status.items()
            )
            return DashboardSnapshot(
                cycle_number=int(self.cycle_number),
                total_cycles=int(self.total_cycles),
                next_task_id=None if self.next_task_id is None else int(self.next_task_id),
                next_task_title=str(self.next_task_title),
                model_id=str(self.model_id),
                phase=str(self.phase),
                agent_id=str(self.agent_id),
                run_id=str(self.run_id),
                impl_status=str(self.impl_status),
                update_status=str(self.update_status),
                verification_result=str(self.verification_result),
                verification_detail=str(self.verification_detail),
                cloud_cycle=bool(self.cloud_cycle),
                cloud_checks=_snapshot_cloud_checks(self.cloud_checks),
                operator_warnings=tuple(str(w) for w in self.operator_warnings),
                activity_lines=tuple(str(line) for line in self.activity_lines),
                agent_plan_items=plan_items,
                queue_completed_ids=tuple(int(i) for i in self.queue_strip.completed_ids),
                queue_current_task_id=(
                    None
                    if self.queue_strip.current_task_id is None
                    else int(self.queue_strip.current_task_id)
                ),
                queue_pending_ids=tuple(int(i) for i in self.queue_strip.pending_ids),
                queue_total_pending=int(self.queue_strip.total_pending),
                queue_upcoming_cap=int(self.queue_strip.upcoming_cap),
                step_status=steps,
                last_activity_monotonic=self.last_activity_monotonic,
                phase_started_monotonic=self.phase_started_monotonic,
                complexity_warning=str(self.complexity_warning),
                suite_command=str(self.suite_command),
                suite_log_name=str(self.suite_log_name),
                suite_attempt=int(self.suite_attempt),
                suite_run_kind=str(self.suite_run_kind),
                suite_tier=str(self.suite_tier),
                suite_targeted_files=int(self.suite_targeted_files),
                suite_started_monotonic=self.suite_started_monotonic,
                suite_result=str(self.suite_result),
                maintenance_anomaly_kind=str(self.maintenance_anomaly_kind),
                maintenance_completed_cycles=int(self.maintenance_completed_cycles),
                context_review_findings=str(self.context_review_findings),
                context_review_completed_cycles=int(self.context_review_completed_cycles),
                context_review_step_status=(
                    self.context_review_step_status.value
                    if isinstance(self.context_review_step_status, StepStatus)
                    else str(self.context_review_step_status)
                ),
                parallel_active=bool(self.parallel_active),
                parallel_completed_cycles=int(self.parallel_completed_cycles),
                parallel_verification_due=bool(self.parallel_verification_due),
                parallel_panes=tuple(panes),
                clean_main_task_ids=tuple(int(i) for i in self.clean_main_task_ids),
                clean_main_completed_cycles=int(self.clean_main_completed_cycles),
            )

    def set_total_cycles(self, total_cycles: int) -> None:
        """Update the displayed task budget (e.g. after a replan adds tasks)."""
        with self._lock:
            self.total_cycles = int(total_cycles)

    def begin_clean_main(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        task_ids: Sequence[int],
    ) -> None:
        """Single-column view while the dirty-checkout cleanup agent runs."""
        with self._lock:
            self.cycle_number = cycle_number
            self.total_cycles = total_cycles
            self.clean_main_completed_cycles = completed_cycles
            self.clean_main_task_ids = [int(task_id) for task_id in task_ids]
            self.phase = "clean-main"
            now = time.monotonic()
            self.begin_active_phase(now)

    def begin_maintenance(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        anomaly_kind: str,
    ) -> None:
        """Single-column view while the run-health maintenance agent runs."""
        with self._lock:
            self.cycle_number = cycle_number
            self.total_cycles = total_cycles
            self.maintenance_completed_cycles = completed_cycles
            self.maintenance_anomaly_kind = anomaly_kind
            self.phase = "maintenance"
            self.clear_activity()
            self.clear_agent_plan()
            now = time.monotonic()
            self.begin_active_phase(now)

    def begin_context_review(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        findings_summary: str,
        *,
        model_id: str = "",
    ) -> None:
        """Single-column view while the end-of-run context review agent runs."""
        with self._lock:
            self.parallel_active = False
            self.cycle_number = cycle_number
            self.total_cycles = total_cycles
            self.context_review_completed_cycles = completed_cycles
            self.context_review_findings = findings_summary
            self.context_review_step_status = StepStatus.RUNNING
            self.phase = "context-review"
            if model_id:
                self.model_id = model_id
            self.agent_id = ""
            self.run_id = ""
            self.impl_status = ""
            self.update_status = ""
            self.verification_result = ""
            self.verification_detail = ""
            self.clear_suite()
            self.clear_activity()
            self.clear_agent_plan()
            now = time.monotonic()
            self.begin_active_phase(now)

    def set_context_review_agent(self, agent_id: str) -> None:
        """Record the active context review agent id on the dashboard."""
        with self._lock:
            self.agent_id = agent_id

    def end_context_review(self, *, ok: bool = True) -> None:
        """Mark the end-of-run context review step done or failed."""
        with self._lock:
            self.context_review_step_status = StepStatus.DONE if ok else StepStatus.FAILED
            self.end_active_phase()

    def begin_parallel(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        members: Sequence[ParallelPaneMember | Mapping[str, Any]],
        queue: TaskQueueSnapshot | None,
        verification_due: bool,
    ) -> None:
        """Turn on the split layout for one batch. Progress stays at ``completed_cycles``."""
        with self._lock:
            self.parallel_active = True
            self.cycle_number = cycle_number
            self.total_cycles = total_cycles
            self.parallel_completed_cycles = completed_cycles
            self.parallel_members = [_coerce_parallel_member(member) for member in members]
            self.parallel_verification_due = verification_due
            self.parallel_panes = {
                member.id: ParallelPaneState() for member in self.parallel_members
            }
            self.parallel_queue = queue
            if queue is not None:
                self.queue_strip.apply_snapshot(queue)
            self.clean_main_task_ids = []
            self.clean_main_completed_cycles = 0
            self.clear_activity()
            self.clear_agent_plan()

    def end_parallel(self) -> None:
        """Clear batch panes and restore the idle single-column dashboard."""
        with self._lock:
            self.parallel_active = False
            self.parallel_members = []
            self.parallel_completed_cycles = 0
            self.parallel_verification_due = False
            self.parallel_panes = {}
            self.parallel_queue = None
            self.cycle_number = 0
            self.total_cycles = 0
            self.next_task_id = None
            self.next_task_title = ""
            self.model_id = ""
            self.phase = "idle"
            self.queue_strip = TaskQueueStripState()

    def begin_suite(
        self,
        *,
        command: str,
        log_name: str,
        attempt: int,
        run_kind: str = "initial",
        tier: str = "full",
        targeted_files: int = 0,
        now: float,
    ) -> None:
        """Mark the start of a cyclopsctl-run verification command."""
        with self._lock:
            self.suite_command = command
            self.suite_log_name = log_name
            self.suite_attempt = attempt
            self.suite_run_kind = run_kind
            self.suite_tier = tier
            self.suite_targeted_files = targeted_files
            self.suite_started_monotonic = now
            self.suite_result = ""

    def end_suite(self, result: str) -> None:
        with self._lock:
            self.suite_started_monotonic = None
            self.suite_result = result

    def clear_suite(self) -> None:
        with self._lock:
            self.suite_command = ""
            self.suite_log_name = ""
            self.suite_attempt = 0
            self.suite_run_kind = "initial"
            self.suite_tier = "full"
            self.suite_targeted_files = 0
            self.suite_started_monotonic = None
            self.suite_result = ""

    @property
    def suite_seen(self) -> bool:
        """True once cyclopsctl-run verification started in this cycle."""
        with self._lock:
            return bool(self.suite_command)

    def note_activity(self, now: float) -> None:
        """Record the monotonic time of the most recent agent activity."""
        with self._lock:
            self.last_activity_monotonic = now

    def begin_active_phase(self, now: float) -> None:
        """Mark the start of an active SDK run phase for heartbeat tracking."""
        with self._lock:
            self.phase_started_monotonic = now
            self.last_activity_monotonic = now

    def end_active_phase(self) -> None:
        """Clear heartbeat tracking once an active run phase finishes."""
        with self._lock:
            self.phase_started_monotonic = None
            self.last_activity_monotonic = None

    def set_member_phase(self, task_id: int, phase: str, detail: str = "") -> None:
        """Set one pane's phase and the detail string for that transition.

        ``detail`` is one string. Parked is ``breach`` or ``conflict``, a newline,
        then one repo-relative path per line. Verifying passes only the log file
        name. ``done`` passes ``not committing`` or empty. Update failure passes
        ``failed``. ``ready-to-land`` with ``verify-failed`` keeps the verification
        step failed while the phase stays ``ready-to-land``.
        """
        with self._lock:
            pane = self.parallel_panes.get(int(task_id))
            if pane is None:
                return
            now = time.monotonic()
            pane.phase = phase
            pane.detail = detail
            pane.last_activity_monotonic = now
            pane.phase_started_monotonic = now
            if phase == "verifying" and detail:
                pane.log_name = detail
            if phase in {"verifying", "verify-fix"}:
                pane.verify_started_monotonic = now

    def clear_activity(self) -> None:
        with self._lock:
            self.activity_lines.clear()

    def clear_agent_plan(self) -> None:
        with self._lock:
            self.agent_plan.clear()

    def append_activity(
        self,
        line: str,
        *,
        max_lines: int = DEFAULT_ACTIVITY_BUFFER_SIZE,
    ) -> None:
        with self._lock:
            _append_activity_to_buffer(self.activity_lines, line, max_lines=max_lines)

    def append_member_activity(self, task_id: int, line: str) -> None:
        """Record one activity line inside a split pane; never touches the single-column buffer."""
        with self._lock:
            if not self.parallel_active:
                return
            pane = self.parallel_panes.get(int(task_id))
            if pane is None:
                return
            _append_activity_to_buffer(pane.activity_lines, line)
            pane.last_activity_monotonic = time.monotonic()

    def set_member_plan(
        self,
        task_id: int,
        plan: Sequence[Mapping[str, Any]],
        *,
        merge: bool,
    ) -> None:
        """Apply a TodoWrite plan inside one split pane; never touches the shared plan list."""
        with self._lock:
            if not self.parallel_active:
                return
            pane = self.parallel_panes.get(int(task_id))
            if pane is None:
                return
            pane.agent_plan.apply_todo_write(plan, merge=merge)
            pane.last_activity_monotonic = time.monotonic()

    def reset_steps(self) -> None:
        with self._lock:
            for key, _ in STEP_DEFINITIONS:
                self.step_status[key] = StepStatus.PENDING

    def set_step(self, key: str, status: StepStatus) -> None:
        with self._lock:
            if key in self.step_status:
                self.step_status[key] = status

    def mark_interrupted(self) -> None:
        with self._lock:
            self.phase = "interrupted"
            for key, _ in STEP_DEFINITIONS:
                if self.step_status[key] is StepStatus.RUNNING:
                    self.step_status[key] = StepStatus.PENDING


@dataclass
class RichCycleLogger(CycleLogger):
    """CycleLogger that drives a Rich live dashboard instead of plain text logs."""

    state: RunDashboardState = field(default_factory=RunDashboardState)
    on_update: Callable[[], None] | None = field(default=None, repr=False)
    suppress_plain_logs: bool = True
    activity_refresh_interval: float = ACTIVITY_REFRESH_INTERVAL_SECONDS
    _last_activity_refresh: float = field(
        default=-ACTIVITY_REFRESH_INTERVAL_SECONDS,
        init=False,
        repr=False,
    )
    _monotonic: Callable[[], float] = field(default=time.monotonic, repr=False)

    def _refresh(self) -> None:
        if self.on_update is not None:
            self.on_update()

    def note_run_warning(self, message: str) -> None:
        """Keep one operator warning on the dashboard until a cloud check list replaces it."""
        text = message.strip()
        if not text:
            return
        changed = False
        with self.state._lock:
            if text not in self.state.operator_warnings:
                self.state.operator_warnings.append(text)
                changed = True
        if changed:
            self._refresh()

    def note_cloud_checks(self, checks: Sequence[Any]) -> None:
        """Show every cloud precondition, with failures as yellow warnings."""
        from cyclopsctl.cloud_executor import format_precondition_check

        with self.state._lock:
            self.state.cloud_checks = list(checks)
            failed = [check for check in checks if not getattr(check, "ok", False)]
            self.state.operator_warnings = [format_precondition_check(check) for check in failed]
            if failed:
                self.state.set_step("cloud_preconditions", StepStatus.FAILED)
                first = failed[0]
                detail = str(getattr(first, "detail", "") or "")
                advice = str(getattr(first, "advice", "") or "")
                self.state.verification_detail = f"{detail}; {advice}" if advice else detail
            else:
                self.state.set_step("cloud_preconditions", StepStatus.DONE)
                self.state.set_step("cloud_agent", StepStatus.RUNNING)
                self.state.verification_detail = ""
        self._refresh()

    def append_activity(self, line: str) -> None:
        """Record one agent activity line and refresh the dashboard when due."""
        now = self._monotonic()
        with self.state._lock:
            self.state.append_activity(line)
            self.state.note_activity(now)
        self._maybe_refresh_activity(now=now)

    def apply_plan_update(
        self,
        todos: Sequence[Mapping[str, Any]],
        merge: bool,
    ) -> None:
        """Apply a TodoWrite update and refresh the dashboard when due."""
        now = self._monotonic()
        with self.state._lock:
            self.state.agent_plan.apply_todo_write(todos, merge=merge)
            self.state.note_activity(now)
        self._maybe_refresh_activity(now=now)

    def _maybe_refresh_activity(self, *, now: float | None = None) -> None:
        now = self._monotonic() if now is None else now
        if now - self._last_activity_refresh < self.activity_refresh_interval:
            return
        self._last_activity_refresh = now
        self._refresh()

    def _emit(self, message: str, *, payload: dict[str, Any] | None = None) -> None:
        if not self.suppress_plain_logs:
            self._logger.info(message)
        if self.jsonl_path is not None and payload is not None:
            self._append_jsonl(payload)

    def log_cycle_start(
        self,
        *,
        cycle_number: int,
        total_cycles: int,
        next_task_id: int,
        next_task_title: str,
        model_id: str,
        handover_task_id: int | None,
        timestamp: Any = None,
        queue_snapshot: TaskQueueSnapshot | None = None,
    ) -> Any:
        now = self._monotonic()
        with self.state._lock:
            self.state.cycle_number = cycle_number
            self.state.total_cycles = total_cycles
            self.state.next_task_id = next_task_id
            self.state.next_task_title = next_task_title
            # ``model_id`` is already a display string when sent from ``loop.log_cycle_start``.
            self.state.model_id = model_id
            self.state.agent_id = ""
            self.state.run_id = ""
            self.state.impl_status = ""
            self.state.update_status = ""
            self.state.verification_result = ""
            self.state.verification_detail = ""
            self.state.cloud_checks = []
            self.state.cloud_cycle = model_id == "cloud"
            self.state.clear_suite()
            self.state.clear_activity()
            self.state.clear_agent_plan()
            if queue_snapshot is not None:
                self.state.queue_strip.apply_snapshot(queue_snapshot)
            self._last_activity_refresh = -self.activity_refresh_interval
            self.state.reset_steps()
            self.state.set_step("resolve", StepStatus.DONE)
            if model_id == "cloud":
                self.state.phase = "cloud"
                self.state.set_step("cloud_preconditions", StepStatus.RUNNING)
                self.state.begin_active_phase(now)
            else:
                self.state.phase = "implementation"
                self.state.set_step("implementation", StepStatus.RUNNING)
                self.state.begin_active_phase(now)
        self._refresh()
        return super().log_cycle_start(
            cycle_number=cycle_number,
            total_cycles=total_cycles,
            next_task_id=next_task_id,
            next_task_title=next_task_title,
            model_id=model_id,
            handover_task_id=handover_task_id,
            timestamp=timestamp,
            queue_snapshot=queue_snapshot,
        )

    def log_run_complete(
        self,
        *,
        cycle_number: int,
        total_cycles: int,
        phase: str,
        agent_id: str,
        run_id: str,
        status: str,
        timestamp: Any = None,
    ) -> None:
        with self.state._lock:
            self.state.agent_id = agent_id
            self.state.run_id = run_id
            if phase == "implementation":
                self.state.phase = "snapshot"
                self.state.impl_status = status
                self.state.set_step("implementation", StepStatus.DONE)
                self.state.set_step("snapshot", StepStatus.RUNNING)
            elif phase == "verify-fix":
                # The agent's fix follow-up is done; cyclopsctl re-runs the suite next.
                self.state.phase = "verification"
            elif phase == "maintenance":
                self.state.impl_status = status
            elif phase == "update":
                self.state.phase = "verify"
                self.state.update_status = status
                self.state.set_step("update", StepStatus.DONE)
            self.state.end_active_phase()
        self._refresh()
        super().log_run_complete(
            cycle_number=cycle_number,
            total_cycles=total_cycles,
            phase=phase,
            agent_id=agent_id,
            run_id=run_id,
            status=status,
            timestamp=timestamp,
        )

    def log_suite_start(
        self,
        *,
        cycle_number: int,
        command: str,
        attempt: int,
        log_path: Path,
        timeout_minutes: int,
        run_kind: str = "initial",
        tier: str = "full",
        targeted_files: int = 0,
        timestamp: Any = None,
    ) -> None:
        # Verification runs between implementation and the handover snapshot,
        # so undo the "snapshot next" guess made when implementation finished.
        now = self._monotonic()
        with self.state._lock:
            self.state.phase = "verification"
            self.state.set_step("snapshot", StepStatus.PENDING)
            self.state.set_step("suite", StepStatus.RUNNING)
            self.state.begin_suite(
                command=command,
                log_name=log_path.name,
                attempt=attempt,
                run_kind=run_kind,
                tier=tier,
                targeted_files=targeted_files,
                now=now,
            )
            self.state.end_active_phase()
        self._refresh()
        super().log_suite_start(
            cycle_number=cycle_number,
            command=command,
            attempt=attempt,
            log_path=log_path,
            timeout_minutes=timeout_minutes,
            run_kind=run_kind,
            timestamp=timestamp,
        )

    def log_suite_result(
        self,
        *,
        cycle_number: int,
        attempt: int,
        passed: bool,
        detail: str,
        log_path: Path,
        elapsed_seconds: float | None = None,
        run_kind: str = "initial",
        expect_fix: bool = False,
        timestamp: Any = None,
    ) -> None:
        now = self._monotonic()
        with self.state._lock:
            self.state.end_suite(detail)
            if passed:
                self.state.set_step("suite", StepStatus.DONE)
                self.state.phase = "snapshot"
                self.state.set_step("snapshot", StepStatus.RUNNING)
            elif expect_fix:
                # Stays RUNNING while a fix follow-up + re-run may follow; the
                # step label shows the failure so the operator sees what is going on.
                self.state.phase = "verify-fix"
                self.state.begin_active_phase(now)
            else:
                # Flake re-run or other orchestrator retry; keep the verification phase.
                self.state.phase = "verification"
        self._refresh()
        super().log_suite_result(
            cycle_number=cycle_number,
            attempt=attempt,
            passed=passed,
            detail=detail,
            log_path=log_path,
            elapsed_seconds=elapsed_seconds,
            run_kind=run_kind,
            expect_fix=expect_fix,
            timestamp=timestamp,
        )

    def log_handover_snapshot(
        self,
        *,
        cycle_number: int,
        total_cycles: int,
        label: str,
        path: Path,
        task_id: int | None,
        content_hash: str,
        missing: bool,
        captured_at: Any = None,
        timestamp: Any = None,
    ) -> None:
        now = self._monotonic()
        with self.state._lock:
            if label == "before":
                # Verification that ended red with no fix budget left still hands
                # over to the update phase ([verification] on_failure = "continue").
                if self.state.step_status.get("suite") is StepStatus.RUNNING:
                    self.state.set_step("suite", StepStatus.DONE)
                self.state.phase = "update"
                self.state.set_step("update", StepStatus.RUNNING)
                self.state.begin_active_phase(now)
            elif label == "after":
                self.state.set_step("snapshot", StepStatus.DONE)
                self.state.set_step("verify", StepStatus.RUNNING)
                self.state.phase = "verify"
        self._refresh()
        super().log_handover_snapshot(
            cycle_number=cycle_number,
            total_cycles=total_cycles,
            label=label,
            path=path,
            task_id=task_id,
            content_hash=content_hash,
            missing=missing,
            captured_at=captured_at,
            timestamp=timestamp,
        )

    def log_verification_result(
        self,
        *,
        cycle_number: int,
        total_cycles: int,
        result: str,
        before_task_id: int | None,
        after_task_id: int | None,
        before_hash: str,
        after_hash: str,
        timestamp: Any = None,
    ) -> None:
        with self.state._lock:
            self.state.verification_result = result
            self.state.phase = "complete"
            self.state.set_step("verify", StepStatus.DONE)
            if before_task_id is not None and result.lower() in {"passed", "pass", "ok", "success"}:
                self.state.queue_strip.mark_task_completed(before_task_id)
        self._refresh()
        super().log_verification_result(
            cycle_number=cycle_number,
            total_cycles=total_cycles,
            result=result,
            before_task_id=before_task_id,
            after_task_id=after_task_id,
            before_hash=before_hash,
            after_hash=after_hash,
            timestamp=timestamp,
        )

    def log_cycle(self, record: CycleLogRecord) -> None:
        if record.model_id == "cloud":
            with self.state._lock:
                self.state.phase = "complete"
                self.state.verification_result = record.verification_result
                self.state.agent_id = record.agent_id
                self.state.run_id = record.impl_run_id
                self.state.impl_status = record.impl_status
                self.state.end_active_phase()
                if record.verification_result == "cloud":
                    self.state.set_step("cloud_preconditions", StepStatus.DONE)
                    self.state.set_step("cloud_agent", StepStatus.DONE)
                    self.state.set_step("cloud_result", StepStatus.DONE)
                    self.state.operator_warnings = []
                elif record.verification_result == "PreconditionFailure":
                    self.state.set_step("cloud_preconditions", StepStatus.FAILED)
                elif record.verification_result == "remote_failure":
                    self.state.set_step("cloud_preconditions", StepStatus.DONE)
                    self.state.set_step("cloud_agent", StepStatus.FAILED)
                    if self.state.verification_detail:
                        self.state.operator_warnings = [self.state.verification_detail]
        self._refresh()
        super().log_cycle(record)

    def note_parallel_phase(self, task_id: int, phase: str, detail: str = "") -> None:
        line = f"parallel pane task={task_id} phase={phase}"
        if self.jsonl_path is not None:
            self._append_jsonl(
                {
                    "event": "warning",
                    "timestamp": _iso_timestamp(),
                    "message": line,
                }
            )
        if not self.suppress_plain_logs:
            self._logger.warning(line)
        self.state.set_member_phase(task_id, phase, detail)
        self._refresh()

    def begin_parallel_dashboard(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        members: Sequence[ParallelPaneMember | Mapping[str, Any]],
        queue: TaskQueueSnapshot | None,
        verification_due: bool,
    ) -> None:
        self.state.begin_parallel(
            cycle_number,
            total_cycles,
            completed_cycles,
            members,
            queue,
            verification_due,
        )
        self._refresh()

    def end_parallel_dashboard(self) -> None:
        self.state.end_parallel()
        self._refresh()

    def begin_clean_main_dashboard(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        task_ids: Sequence[int],
    ) -> None:
        self.state.begin_clean_main(
            cycle_number,
            total_cycles,
            completed_cycles,
            task_ids,
        )
        self._refresh()

    def begin_maintenance_dashboard(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        anomaly_kind: str,
    ) -> None:
        self.state.begin_maintenance(
            cycle_number,
            total_cycles,
            completed_cycles,
            anomaly_kind,
        )
        self._refresh()

    def begin_context_review_dashboard(
        self,
        cycle_number: int,
        total_cycles: int,
        completed_cycles: int,
        findings_summary: str,
        *,
        model_id: str = "",
    ) -> None:
        self.state.begin_context_review(
            cycle_number,
            total_cycles,
            completed_cycles,
            findings_summary,
            model_id=model_id,
        )
        self._refresh()

    def set_context_review_agent(self, agent_id: str) -> None:
        self.state.set_context_review_agent(agent_id)
        self._refresh()

    def end_context_review_dashboard(self, *, ok: bool = True) -> None:
        self.state.end_context_review(ok=ok)
        self._refresh()


def _plain_cycle_logger_note_parallel_phase(
    self: CycleLogger,
    task_id: int,
    phase: str,
    detail: str = "",
) -> None:
    del detail
    self._logger.warning(f"parallel pane task={task_id} phase={phase}")


def _plain_cycle_logger_parallel_dashboard_noop(
    self: CycleLogger,
    *args: Any,
    **kwargs: Any,
) -> None:
    return None


CycleLogger.note_parallel_phase = _plain_cycle_logger_note_parallel_phase  # type: ignore[method-assign]
CycleLogger.begin_parallel_dashboard = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]
CycleLogger.end_parallel_dashboard = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]
CycleLogger.begin_clean_main_dashboard = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]
CycleLogger.begin_maintenance_dashboard = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]
CycleLogger.begin_context_review_dashboard = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]
CycleLogger.set_context_review_agent = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]
CycleLogger.end_context_review_dashboard = _plain_cycle_logger_parallel_dashboard_noop  # type: ignore[method-assign]


def activity_panel_content_width(console_width: int) -> int:
    """Return usable text width inside the dashboard activity panel."""
    return max(20, console_width - ACTIVITY_PANEL_HORIZONTAL_PADDING)


def format_activity_for_display(line: str, *, width: int) -> str:
    """Render one logical activity entry with width-aware prose wrapping."""
    if is_prose_activity_line(line):
        truncated = truncate_activity_text(
            line,
            max_len=DEFAULT_ACTIVITY_PROSE_DISPLAY_MAX_LEN,
        )
        return textwrap.fill(
            truncated,
            width=width,
            break_long_words=False,
            break_on_hyphens=False,
        )
    return line


def render_activity_visual_lines(
    activity_lines: Sequence[str],
    *,
    width: int,
    max_visual_lines: int = DEFAULT_ACTIVITY_MAX_VISUAL_LINES,
) -> list[str]:
    """Wrap activity entries and crop to a fixed visual height for stable Live layout."""
    if max_visual_lines <= 0:
        return []
    wrapped: list[str] = []
    for line in activity_lines:
        formatted = format_activity_for_display(line, width=width)
        wrapped.extend(formatted.splitlines() or [""])
    if len(wrapped) > max_visual_lines:
        wrapped = wrapped[-max_visual_lines:]
    while len(wrapped) < max_visual_lines:
        wrapped.append("")
    return wrapped


def _render_agent_plan_items(
    items: Sequence[PlanItemSnapshot | AgentPlanItem],
    *,
    max_visible: int = DEFAULT_AGENT_PLAN_MAX_VISIBLE,
) -> RenderableType | None:
    if not items:
        return None

    visible = items[:max_visible]
    overflow = len(items) - len(visible)

    plan = Table(show_header=False, box=None, padding=(0, 1))
    plan.add_column(width=2)
    plan.add_column()
    for item in visible:
        plan.add_row(_agent_plan_icon(item.status), item.content or item.id)
    if overflow > 0:
        plan.add_row("", f"[dim]+{overflow} more[/dim]")

    return Group(Text("Agent plan", style="bold"), plan)


def render_agent_plan_section(
    state: AgentPlanState,
    *,
    max_visible: int = DEFAULT_AGENT_PLAN_MAX_VISIBLE,
) -> RenderableType | None:
    """Build the Agent plan section, or ``None`` when no todos are present."""
    return _render_agent_plan_items(state.items, max_visible=max_visible)


def render_idle_heartbeat(
    *,
    phase: str,
    active_phases: frozenset[str],
    last_activity_monotonic: float | None,
    phase_started_monotonic: float | None,
    now: float | None = None,
    idle_threshold: float = HEARTBEAT_IDLE_THRESHOLD_SECONDS,
) -> Text | None:
    """Build a 'still running' line when ``phase`` is active and has gone quiet."""
    if phase not in active_phases:
        return None
    if last_activity_monotonic is None:
        return None
    current = time.monotonic() if now is None else now
    idle = current - last_activity_monotonic
    if idle < idle_threshold:
        return None
    message = f"still running - no new activity for {format_elapsed_short(idle)}"
    if phase_started_monotonic is not None:
        elapsed = current - phase_started_monotonic
        message += f" ({format_elapsed_short(elapsed)} elapsed)"
    return Text.assemble(("\u23f3 ", "yellow"), (message, "yellow"))


def render_heartbeat(
    state: RunDashboardState | DashboardSnapshot,
    *,
    now: float | None = None,
    idle_threshold: float = HEARTBEAT_IDLE_THRESHOLD_SECONDS,
) -> Text | None:
    """Build a 'still running' heartbeat line when an active run has gone quiet.

    Returns ``None`` unless the dashboard is in an active SDK run phase and no
    new activity has arrived for at least ``idle_threshold`` seconds. This keeps
    a slow-but-alive run (e.g. a long test suite) from looking hung.
    """
    snapshot = state.snapshot() if isinstance(state, RunDashboardState) else state
    active_phases = ACTIVE_RUN_PHASES
    if snapshot.phase in {"clean-main", "maintenance", "context-review"}:
        active_phases = ACTIVE_RUN_PHASES | frozenset({snapshot.phase})
    return render_idle_heartbeat(
        phase=snapshot.phase,
        active_phases=active_phases,
        last_activity_monotonic=snapshot.last_activity_monotonic,
        phase_started_monotonic=snapshot.phase_started_monotonic,
        now=now,
        idle_threshold=idle_threshold,
    )


def format_suite_step_label(
    state: RunDashboardState | DashboardSnapshot,
    *,
    now: float | None = None,
) -> str:
    """Label for the cyclopsctl-run verification step.

    Distinguishes ``Targeted verification (<N> file(s))``,
    ``Full verification (cyclopsctl)``, and ``Tag-final full verification``.
    A running suite shows its elapsed time and log file so a long
    ``cargo test`` never looks like a hung orchestrator; a finished one shows
    its verdict.
    """
    snapshot = state.snapshot() if isinstance(state, RunDashboardState) else state
    tier = snapshot.suite_tier.strip().lower()
    run_kind = snapshot.suite_run_kind.strip().lower()
    if tier == "targeted" or run_kind == "targeted":
        file_count = max(0, snapshot.suite_targeted_files)
        label = f"Targeted verification ({file_count} file(s))"
    elif tier in {"tag-final", "tag_final"} or run_kind in {"tag-final", "tag_final"}:
        label = "Tag-final full verification"
    else:
        label = "Full verification (cyclopsctl)"
    if run_kind == "flake":
        label += " · flake re-run"
    elif run_kind == "fix":
        label += f" · fix #{snapshot.suite_attempt} re-run"
    if snapshot.suite_started_monotonic is not None:
        current = time.monotonic() if now is None else now
        label += f" · running {format_elapsed_short(current - snapshot.suite_started_monotonic)}"
    elif snapshot.suite_result:
        label += f" · {snapshot.suite_result}"
    if snapshot.suite_log_name:
        label += f" · {snapshot.suite_log_name}"
    return label


def _render_cloud_checks_snapshot(
    checks: Sequence[tuple[bool, str]],
) -> RenderableType | None:
    if not checks:
        return None
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column(width=2)
    table.add_column()
    for ok, text in checks:
        if ok:
            table.add_row("[green]✓[/green]", Text(text))
        else:
            table.add_row("[red]✗[/red]", Text(text, style="yellow"))
    return Group(Text("Cloud checks", style="bold"), table)


def render_cloud_check_section(checks: Sequence[Any]) -> RenderableType | None:
    """Build the cloud precondition list, or ``None`` when there is nothing to show."""
    return _render_cloud_checks_snapshot(_snapshot_cloud_checks(checks))


def _queue_strip_state_from_snapshot(snapshot: DashboardSnapshot) -> TaskQueueStripState:
    return TaskQueueStripState(
        completed_ids=list(snapshot.queue_completed_ids),
        current_task_id=snapshot.queue_current_task_id,
        pending_ids=list(snapshot.queue_pending_ids),
        total_pending=snapshot.queue_total_pending,
        upcoming_cap=snapshot.queue_upcoming_cap,
    )


def _dashboard_content_width(console_width: int) -> int:
    """Inner width of the outer dashboard panel (border plus default padding)."""
    return max(20, console_width - 4)


def _parked_detail(detail: str) -> tuple[str, list[str]]:
    """Split a parked detail into reason and repo-relative paths."""
    lines = detail.splitlines()
    if not lines:
        return "", []
    reason = lines[0].strip()
    paths = [line.strip() for line in lines[1:] if line.strip()]
    return reason, paths


def _pane_phase_text(pane: PaneSnapshot) -> Text:
    text = Text(pane.phase)
    if pane.phase == "parked":
        reason, paths = _parked_detail(pane.detail)
        if reason:
            text.append(f" · {reason}")
        for path in paths:
            text.append(f"\n{path}")
    elif pane.phase == "verifying" and pane.log_name:
        text.append(f" · {pane.log_name}")
    elif pane.phase == "done" and pane.detail == "not committing":
        text.append(" · not committing")
    return text


def _pane_suite_label(pane: PaneSnapshot, *, now: float | None) -> str:
    """Running verification label: elapsed since this pane entered the suite, plus the log name."""
    label = "Full verification (cyclopsctl)"
    if pane.phase in {"verifying", "verify-fix"} and pane.verify_started_monotonic is not None:
        current = time.monotonic() if now is None else now
        label += f" · running {format_elapsed_short(current - pane.verify_started_monotonic)}"
    if pane.log_name:
        label += f" · {pane.log_name}"
    return label


def _pane_step_rows(
    pane: PaneSnapshot,
    *,
    verification_due: bool,
    now: float | None,
) -> list[tuple[StepStatus, str]]:
    """Implementation, optional verification, and optional update for one pane."""
    impl = StepStatus.RUNNING if pane.phase == "implementing" else StepStatus.DONE
    rows: list[tuple[StepStatus, str]] = [(impl, "Implementation")]

    reason, _paths = _parked_detail(pane.detail) if pane.phase == "parked" else ("", [])
    show_suite = verification_due and pane.phase != "implementing"
    if show_suite:
        if pane.phase == "waiting to verify":
            suite = StepStatus.PENDING
        elif pane.phase in {"verifying", "verify-fix"}:
            suite = StepStatus.RUNNING
        elif pane.phase == "parked" and reason == "breach":
            suite = StepStatus.FAILED
        elif pane.phase == "ready-to-land" and pane.detail == "verify-failed":
            suite = StepStatus.FAILED
        else:
            suite = StepStatus.DONE
        rows.append((suite, _pane_suite_label(pane, now=now)))

    show_update = pane.phase in {"ready-to-land", "update", "done"} or (
        pane.phase == "parked" and reason == "conflict"
    )
    if show_update:
        if pane.phase == "update" and pane.detail == "failed":
            update = StepStatus.FAILED
        elif pane.phase == "update":
            update = StepStatus.RUNNING
        elif pane.phase == "done":
            update = StepStatus.DONE
        else:
            update = StepStatus.PENDING
        rows.append((update, "Update"))
    return rows


def _parallel_pane_heading(pane: PaneSnapshot, inner_width: int) -> Text:
    heading = Text(no_wrap=True, overflow="ellipsis")
    heading.append(f"Task {pane.member_id} — ", style="bold")
    heading.append(pane.member_title, style="bold")
    heading.truncate(max(inner_width, 4), overflow="ellipsis")
    return heading


def _render_parallel_pane(
    pane: PaneSnapshot,
    pane_width: int,
    *,
    verification_due: bool,
    now: float | None,
) -> Panel:
    inner_width = max(8, pane_width - 4)
    meta = Table.grid(padding=(0, 2))
    meta.add_column(style="dim", no_wrap=True)
    meta.add_column(overflow="ellipsis")
    meta.add_row("Model", pane.member_model or "—")
    meta.add_row("Phase", _pane_phase_text(pane))

    steps = Table(show_header=False, box=None, padding=(0, 1))
    steps.add_column(width=2)
    steps.add_column(overflow="fold")
    for status, label in _pane_step_rows(pane, verification_due=verification_due, now=now):
        steps.add_row(_step_icon(status), label)

    parts: list[RenderableType] = [
        _parallel_pane_heading(pane, inner_width),
        meta,
        Text(""),
        Text("Steps", style="bold"),
        steps,
    ]
    agent_plan = _render_agent_plan_items(pane.agent_plan_items)
    if agent_plan is not None:
        parts.extend([Text(""), agent_plan])
    if pane.activity_lines:
        activity = Text()
        for visual_line in render_activity_visual_lines(
            pane.activity_lines,
            width=inner_width,
            max_visual_lines=DEFAULT_ACTIVITY_BUFFER_SIZE,
        ):
            if visual_line:
                activity.append(visual_line)
                activity.append("\n")
        if activity.plain:
            parts.extend([Text(""), Text("Recent activity", style="bold"), activity])
    heartbeat = render_idle_heartbeat(
        phase=pane.phase,
        active_phases=PANE_HEARTBEAT_PHASES,
        last_activity_monotonic=pane.last_activity_monotonic,
        phase_started_monotonic=pane.phase_started_monotonic,
        now=now,
    )
    if heartbeat is not None:
        parts.extend([Text(""), heartbeat])
    return Panel(Group(*parts), border_style="cyan", width=pane_width)


def _render_parallel_panes(
    snapshot: DashboardSnapshot,
    console_width: int,
    *,
    now: float | None,
) -> RenderableType:
    """One bordered pane per member: stacked below 110 columns, equal width at 110+."""
    pane_snapshots = snapshot.parallel_panes
    if not pane_snapshots:
        return Text("")
    content_width = _dashboard_content_width(console_width)
    stack = console_width < PARALLEL_PANE_ROW_MIN_WIDTH
    count = len(pane_snapshots)
    pane_width = content_width if stack else max(12, content_width // count)
    panes = [
        _render_parallel_pane(
            pane,
            pane_width,
            verification_due=snapshot.parallel_verification_due,
            now=now,
        )
        for pane in pane_snapshots
    ]
    if stack or count == 1:
        return Group(*panes)
    row = Table.grid(expand=True, padding=(0, 0))
    for _ in panes:
        row.add_column(ratio=1, width=pane_width)
    row.add_row(*panes)
    return row


def _render_parallel_dashboard(
    snapshot: DashboardSnapshot,
    *,
    console_width: int | None,
    now: float | None = None,
) -> RenderableType:
    """Split header, shared progress, warnings, queue strip, and empty panes."""
    ids = ", ".join(str(pane.member_id) for pane in snapshot.parallel_panes)
    header = Text.assemble(
        ("Cursor Cyclopsctl", "bold"),
        ("  ·  ", "dim"),
        (f"Cycle {snapshot.cycle_number}/{snapshot.total_cycles}", "cyan"),
        ("  ·  ", "dim"),
        (f"Tasks {ids}", "bold"),
    )

    progress = Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=32),
        TaskProgressColumn(),
        expand=True,
    )
    completed = max(0, snapshot.parallel_completed_cycles)
    progress.add_task(
        "Overall progress",
        total=max(snapshot.total_cycles, 1),
        completed=min(completed, max(snapshot.total_cycles, 0)),
    )

    sections: list[RenderableType] = [progress, Text("")]
    if snapshot.complexity_warning:
        sections.extend([Text(snapshot.complexity_warning, style="yellow"), Text("")])
    if snapshot.operator_warnings:
        for warning in snapshot.operator_warnings:
            sections.append(Text(warning, style="yellow"))
        sections.append(Text(""))
    member_ids = [pane.member_id for pane in snapshot.parallel_panes]
    queue_strip = render_queue_strip_section(
        _queue_strip_state_from_snapshot(snapshot),
        current_ids=member_ids,
    )
    if queue_strip is not None:
        sections.extend([queue_strip, Text("")])
    width = 80 if console_width is None else console_width
    sections.append(_render_parallel_panes(snapshot, width, now=now))
    return Panel(Group(*sections), title=header, border_style="blue")


def render_dashboard(
    state: RunDashboardState | DashboardSnapshot,
    *,
    console_width: int | None = None,
    now: float | None = None,
) -> RenderableType:
    """Build the Rich renderable for the current dashboard state from an immutable snapshot."""
    snapshot = state.snapshot() if isinstance(state, RunDashboardState) else state
    if snapshot.parallel_active:
        return _render_parallel_dashboard(snapshot, console_width=console_width, now=now)
    clean_main = snapshot.phase == "clean-main"
    maintenance = snapshot.phase == "maintenance"
    context_review = snapshot.phase == "context-review"
    if clean_main:
        ids = ", ".join(str(task_id) for task_id in snapshot.clean_main_task_ids)
        header = Text.assemble(
            ("Cursor Cyclopsctl", "bold"),
            ("  ·  ", "dim"),
            (f"Cycle {snapshot.cycle_number}/{snapshot.total_cycles}", "cyan"),
            ("  ·  ", "dim"),
            (f"Tasks {ids}", "bold"),
        )
    elif maintenance:
        header = Text.assemble(
            ("Cursor Cyclopsctl", "bold"),
            ("  ·  ", "dim"),
            (f"Cycle {snapshot.cycle_number}/{snapshot.total_cycles}", "cyan"),
            ("  ·  ", "dim"),
            ("Run-health maintenance", "bold"),
        )
    elif context_review:
        header = Text.assemble(
            ("Cursor Cyclopsctl", "bold"),
            ("  ·  ", "dim"),
            (f"Cycle {snapshot.cycle_number}/{snapshot.total_cycles}", "cyan"),
            ("  ·  ", "dim"),
            ("Context review", "bold"),
        )
    else:
        header = Text.assemble(
            ("Cursor Cyclopsctl", "bold"),
            ("  ·  ", "dim"),
            (f"Cycle {snapshot.cycle_number}/{snapshot.total_cycles}", "cyan"),
        )

    progress = Progress(
        TextColumn("[progress.description]{task.description}"),
        BarColumn(bar_width=32),
        TaskProgressColumn(),
        expand=True,
    )
    if clean_main:
        completed = max(0, snapshot.clean_main_completed_cycles)
    elif maintenance:
        completed = max(0, snapshot.maintenance_completed_cycles)
    elif context_review:
        completed = max(0, snapshot.context_review_completed_cycles)
    else:
        completed = max(0, snapshot.cycle_number - 1)
        if snapshot.phase == "complete":
            completed = snapshot.cycle_number
    progress.add_task(
        "Overall progress",
        total=max(snapshot.total_cycles, 1),
        completed=min(completed, max(snapshot.total_cycles, 0)),
    )

    task_line = Text()
    if clean_main:
        ids = ", ".join(str(task_id) for task_id in snapshot.clean_main_task_ids)
        task_line.append(f"Tasks {ids}", style="bold")
    elif maintenance:
        task_line.append("Between-cycle maintenance", style="bold")
        if snapshot.maintenance_anomaly_kind:
            task_line.append(f" · {snapshot.maintenance_anomaly_kind}", style="dim")
    elif context_review:
        task_line.append("End-of-run context review", style="bold")
        if snapshot.context_review_findings:
            task_line.append(f" · {snapshot.context_review_findings}", style="dim")
    elif snapshot.next_task_id is not None:
        task_line.append(f"Task {snapshot.next_task_id}", style="bold")
        if snapshot.next_task_title:
            task_line.append(f" — {snapshot.next_task_title}", style="dim")

    meta = Table.grid(padding=(0, 2))
    meta.add_column(style="dim")
    meta.add_column()
    meta.add_row("Model", snapshot.model_id or "—")
    meta.add_row("Phase", snapshot.phase or "idle")
    if snapshot.agent_id:
        meta.add_row("Agent", snapshot.agent_id)
    if snapshot.run_id:
        meta.add_row("Run", snapshot.run_id)
    if snapshot.impl_status and not (
        snapshot.cloud_cycle and snapshot.impl_status == snapshot.verification_result
    ):
        meta.add_row("Impl status", snapshot.impl_status)
    if snapshot.update_status:
        meta.add_row("Update status", snapshot.update_status)
    if snapshot.verification_result:
        shown = snapshot.verification_result
        if snapshot.verification_detail:
            shown = f"{shown}: {snapshot.verification_detail}"
        meta.add_row("Verification", shown)
    if snapshot.suite_seen:
        meta.add_row("Suite", snapshot.suite_command)

    step_status_map = {
        key: StepStatus(value) if value in StepStatus._value2member_map_ else StepStatus.PENDING
        for key, value in snapshot.step_status
    }
    steps = Table(show_header=False, box=None, padding=(0, 1))
    steps.add_column(width=2)
    steps.add_column()
    if clean_main:
        steps.add_row(_step_icon(StepStatus.RUNNING), "Clean main checkout")
    elif maintenance:
        steps.add_row(_step_icon(StepStatus.RUNNING), "Run-health maintenance agent")
    elif context_review:
        review_status = (
            StepStatus(snapshot.context_review_step_status)
            if snapshot.context_review_step_status in StepStatus._value2member_map_
            else StepStatus.RUNNING
        )
        steps.add_row(_step_icon(review_status), "End-of-run context review agent")
    else:
        for key, label in STEP_DEFINITIONS:
            if key in OPTIONAL_STEPS and not snapshot.suite_seen:
                continue
            if snapshot.cloud_cycle and key in LOCAL_CYCLE_STEPS:
                continue
            if not snapshot.cloud_cycle and key in CLOUD_CYCLE_STEPS:
                continue
            status = step_status_map.get(key, StepStatus.PENDING)
            if key == "suite":
                label = format_suite_step_label(snapshot, now=now)
            steps.add_row(_step_icon(status), label)

    sections: list[RenderableType] = [
        progress,
        Text(""),
    ]
    if snapshot.complexity_warning:
        sections.extend(
            [
                Text(snapshot.complexity_warning, style="yellow"),
                Text(""),
            ]
        )
    if snapshot.operator_warnings:
        for warning in snapshot.operator_warnings:
            sections.append(Text(warning, style="yellow"))
        sections.append(Text(""))
    heartbeat = render_heartbeat(snapshot, now=now)
    if heartbeat is not None:
        sections.extend([heartbeat, Text("")])
    queue_strip = render_queue_strip_section(_queue_strip_state_from_snapshot(snapshot))
    if queue_strip is not None:
        sections.append(queue_strip)
        sections.append(Text(""))
    if clean_main or maintenance or context_review or snapshot.next_task_id is not None:
        sections.extend([task_line, Text(""), meta, Text("")])
    else:
        sections.extend(
            [Text("Waiting for next task…", style="dim"), Text(""), meta, Text("")]
        )
    cloud_checks = _render_cloud_checks_snapshot(snapshot.cloud_checks)
    if cloud_checks is not None:
        sections.append(cloud_checks)
        sections.append(Text(""))
    sections.extend(
        [
            Text("Steps", style="bold"),
            steps,
        ]
    )
    agent_plan = _render_agent_plan_items(snapshot.agent_plan_items)
    if agent_plan is not None:
        sections.extend([Text(""), agent_plan])

    if snapshot.activity_lines:
        activity_width = activity_panel_content_width(console_width or 80)
        activity = Text()
        for visual_line in render_activity_visual_lines(
            snapshot.activity_lines,
            width=activity_width,
        ):
            activity.append(visual_line)
            activity.append("\n")
        sections.extend(
            [
                Text(""),
                Text("Recent activity", style="bold"),
                activity,
            ]
        )

    body = Group(*sections)
    return Panel(body, title=header, border_style="blue")


def activity_callback_for_logger(logger: CycleLogger | None) -> ActivityCallback | None:
    """Return an activity sink for Rich mode, or ``None`` for plain logging."""
    if isinstance(logger, RichCycleLogger):
        return logger.append_activity
    return None


def plan_callback_for_logger(logger: CycleLogger | None) -> PlanUpdateCallback | None:
    """Return a TodoWrite plan sink for Rich mode, or ``None`` for plain logging."""
    if isinstance(logger, RichCycleLogger):
        return logger.apply_plan_update
    return None


def use_rich_display(*, plain: bool = False) -> bool:
    """Return True when the Rich live dashboard should be used."""
    return not plain and sys.stderr.isatty()


def _line_signature(
    line: list[Segment],
) -> tuple[tuple[str, Style | None, tuple[Any, ...] | None], ...]:
    """Identity of one rendered line, ignoring object identity."""
    signature: list[tuple[str, Style | None, tuple[Any, ...] | None]] = []
    for text, style, control in line:
        if text == "\n":
            continue
        control_key = None if not control else tuple(control)
        signature.append((text, style, control_key))
    return tuple(signature)


def _frames_equal(previous: list[list[Segment]], current: list[list[Segment]]) -> bool:
    if len(previous) != len(current):
        return False
    return all(
        _line_signature(before) == _line_signature(after)
        for before, after in zip(previous, current)
    )


def _rows_to_update(
    previous: list[list[Segment]] | None,
    current: list[list[Segment]],
) -> list[tuple[int, list[Segment]]]:
    """Line indexes whose text changed, plus rows to blank when the panel shrinks."""
    old = previous or []
    rows: list[tuple[int, list[Segment]]] = []
    for index in range(max(len(old), len(current))):
        if index >= len(current):
            rows.append((index, []))
        elif index >= len(old) or _line_signature(old[index]) != _line_signature(
            current[index]
        ):
            rows.append((index, current[index]))
    return rows


def _visible_segments(line: list[Segment]) -> list[Segment]:
    return [segment for segment in line if segment.text != "\n"]


def _ansi_place_line(row: int, line: list[Segment]) -> list[Segment]:
    """Jump to a screen row, clear that row, and write it.

    Relative cursor-up is not usable here. The legacy Windows console treats
    "move up N" as a single cell, so a refresh walked off the panel and left
    the middle blank while the same text was painted at the top and bottom.
    """
    placed = [
        Control((ControlType.CURSOR_MOVE_TO, 0, row)).segment,
        Control((ControlType.ERASE_IN_LINE, 2)).segment,
    ]
    placed.extend(_visible_segments(line))
    return placed


def _enable_windows_vt(console: Console) -> None:
    """Turn on VT processing so absolute cursor moves reach the console.

    A stock ``python.exe`` console leaves VT off. Rich then uses its legacy
    cursor API, which moves up only one cell no matter the requested count.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetConsoleMode.restype = wintypes.BOOL
        kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.SetConsoleMode.restype = wintypes.BOOL
        kernel.GetStdHandle.argtypes = [wintypes.DWORD]
        kernel.GetStdHandle.restype = wintypes.HANDLE
        handles: list[int] = []
        try:
            handles.append(msvcrt.get_osfhandle(console.file.fileno()))
        except (OSError, AttributeError, ValueError):
            pass
        for standard in (-11, -12):
            handle = kernel.GetStdHandle(standard)
            if handle:
                handles.append(int(handle))
        enabled = False
        for handle in handles:
            mode = wintypes.DWORD()
            if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
                continue
            if kernel.SetConsoleMode(handle, mode.value | 0x0004):
                enabled = True
        if enabled:
            console.legacy_windows = False
    except (OSError, AttributeError, ValueError):
        return


def _crop_plain(text: str, width: int) -> str:
    cropped = Text(text)
    cropped.truncate(max(1, width), overflow="crop")
    return cropped.plain


class _LineRedirect(io.TextIOBase):
    """Buffer stdout/stderr and keep the latest line on the dashboard."""

    def __init__(self, display: "DashboardDisplay", underlying: TextIO) -> None:
        self._display = display
        self._underlying = underlying
        self._buffer: list[str] = []

    @property
    def rich_proxied_file(self) -> TextIO:
        return self._underlying

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if not isinstance(text, str):
            raise TypeError(f"write() argument must be str, not {type(text).__name__}")
        written = len(text)
        if not text:
            return 0
        buffer = self._buffer
        lines: list[str] = []
        while text:
            line, newline, text = text.partition("\n")
            if newline:
                lines.append("".join(buffer) + line)
                buffer.clear()
            else:
                buffer.append(line)
                break
        if lines:
            self._display.inject_above("\n".join(lines))
        return written

    def flush(self) -> None:
        if not self._buffer:
            return
        pending = "".join(self._buffer)
        self._buffer.clear()
        self._display.inject_above(pending)

    def fileno(self) -> int:
        return self._underlying.fileno()

    def isatty(self) -> bool:
        return self._underlying.isatty()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._underlying, name)


class _DashboardRefreshThread(threading.Thread):
    """Tick the dashboard so seconds counters move while the agent is quiet."""

    def __init__(self, display: "DashboardDisplay", refresh_per_second: float) -> None:
        super().__init__(name="cyclopsctl-dashboard", daemon=True)
        self._display = display
        self._interval = 1.0 / refresh_per_second
        self._done = threading.Event()

    def request_stop(self) -> None:
        self._done.set()

    def run(self) -> None:
        while not self._done.wait(self._interval):
            try:
                self._display.refresh()
            except Exception:
                self._done.set()
                return


class DashboardDisplay:
    """In-place dashboard that rewrites a line only when that line changed.

    ``rich.live.Live`` erases the whole region on every refresh. The seconds
    counters need a tick, but the rest of the panel does not, and an identical
    frame does not need to be written at all.
    """

    def __init__(
        self,
        *,
        console: Console,
        get_renderable: Callable[[], RenderableType],
        refresh_per_second: float = HEARTBEAT_REFRESH_PER_SECOND,
        redirect_stdio: bool = True,
        on_disable: Callable[[Exception], None] | None = None,
    ) -> None:
        self._console = console
        self._get_renderable = get_renderable
        self._refresh_per_second = refresh_per_second
        self._redirect_stdio = redirect_stdio
        self._on_disable = on_disable
        self._lock = threading.RLock()
        self._lines: list[list[Segment]] | None = None
        self._started = False
        self._disabled = False
        self._thread: _DashboardRefreshThread | None = None
        self._saved_stdout: TextIO | None = None
        self._saved_stderr: TextIO | None = None
        self._note = ""

    @property
    def live_disabled(self) -> bool:
        """True once a repaint error disabled Live rendering."""
        with self._lock:
            return self._disabled

    def __enter__(self) -> "DashboardDisplay":
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.stop()

    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._disabled = False
            if self._redirect_stdio:
                self._install_proxies()
        try:
            _enable_windows_vt(self._console)
            self._console.show_cursor(False)
            self.refresh()
            if self._refresh_per_second > 0 and not self.live_disabled:
                thread = _DashboardRefreshThread(self, self._refresh_per_second)
                self._thread = thread
                thread.start()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        with self._lock:
            if not self._started:
                return
            self._started = False
            thread = self._thread
            self._thread = None
        try:
            if thread is not None:
                thread.request_stop()
                if thread is not threading.current_thread():
                    thread.join(timeout=2)
        finally:
            try:
                self._flush_proxies()
            finally:
                with self._lock:
                    self._restore_proxies()
                try:
                    self._console.show_cursor(True)
                except Exception:
                    pass

    def refresh(self) -> None:
        """Redraw changed lines. No terminal write when the frame is unchanged."""
        with self._lock:
            if not self._started or self._disabled:
                return
            self._repaint()

    def inject_above(self, text: str) -> None:
        """Keep the latest external print as the last dashboard row."""
        with self._lock:
            message_lines = _message_lines(text)
            if not message_lines:
                return
            if not self._started or self._disabled:
                self._write_fallback(text)
                return
            width = max(1, self._console.width - 1)
            self._note = _crop_plain(message_lines[-1], width)
            self._repaint()

    def _write_fallback(self, text: str) -> None:
        stream = self._saved_stderr or self._console.file or sys.stderr
        payload = text if text.endswith("\n") else text + "\n"
        try:
            stream.write(payload)
            stream.flush()
        except Exception:
            pass

    def _disable_live_on_error(self, exc: Exception) -> None:
        if self._disabled:
            return
        self._disabled = True
        thread = self._thread
        if thread is not None:
            thread.request_stop()
        self._restore_proxies()
        try:
            self._console.show_cursor(True)
        except Exception:
            pass
        self._write_fallback(
            f"[cyclopsctl] Live dashboard disabled after render error "
            f"({type(exc).__name__}: {exc}); falling back to plain stderr."
        )
        if self._on_disable is not None:
            try:
                self._on_disable(exc)
            except Exception:
                pass

    def _repaint(self) -> None:
        if self._disabled:
            return
        try:
            lines = self._render_lines()
            previous = self._lines
            if previous is not None and _frames_equal(previous, lines):
                return
            rows = _rows_to_update(previous, lines)
            if self._console.legacy_windows:
                self._repaint_legacy(previous is None, rows)
            else:
                self._repaint_ansi(previous is None, rows)
            self._lines = lines
        except Exception as exc:
            self._disable_live_on_error(exc)

    def _repaint_ansi(self, first: bool, rows: list[tuple[int, list[Segment]]]) -> None:
        segments: list[Segment] = []
        if first:
            segments.append(Control(ControlType.CLEAR).segment)
            segments.append(Control(ControlType.HOME).segment)
        for row, line in rows:
            segments.extend(_ansi_place_line(row, line))
        self._write(segments)

    def _repaint_legacy(self, first: bool, rows: list[tuple[int, list[Segment]]]) -> None:
        """Place rows with the console API when VT cursor codes are unavailable."""
        try:
            from rich._win32_console import (
                GetConsoleScreenBufferInfo,
                GetStdHandle,
                LegacyWindowsTerm,
                WindowsCoordinates,
            )
        except (ImportError, OSError):
            self._repaint_ansi(first, rows)
            return
        try:
            term = LegacyWindowsTerm(self._console.file)
            handle = GetStdHandle()
            info = GetConsoleScreenBufferInfo(handle)
        except (OSError, ValueError):
            self._repaint_ansi(first, rows)
            return
        top = int(info.srWindow.Top)
        if first:
            height = int(info.srWindow.Bottom) - top + 1
            width = int(info.dwSize.X)
            from rich._win32_console import FillConsoleOutputAttribute, FillConsoleOutputCharacter

            origin = WindowsCoordinates(row=top, col=0)
            FillConsoleOutputCharacter(handle, " ", width * height, origin)
            FillConsoleOutputAttribute(handle, int(info.wAttributes), width * height, origin)
        for row, line in rows:
            term.move_cursor_to(WindowsCoordinates(row=top + row, col=0))
            term.erase_line()
            term.move_cursor_to(WindowsCoordinates(row=top + row, col=0))
            self._write(_visible_segments(line))

    def _render_lines(self) -> list[list[Segment]]:
        # One column short of the terminal so a full line cannot wrap and
        # push the cursor onto the next row.
        width = max(1, self._console.width - 1)
        options = self._console.options.update(width=width)
        renderable: RenderableType = self._get_renderable()
        if self._note:
            renderable = Group(renderable, Text(self._note, style="dim"))
        lines = self._console.render_lines(
            renderable,
            options,
            pad=False,
            new_lines=False,
        )
        max_height = max(1, self._console.height - 1)
        if len(lines) > max_height:
            lines = lines[: max_height - 1]
            lines.append([Segment("…", Style(dim=True))])
        return lines

    def _insert_messages(self, message_lines: list[str]) -> None:
        height = len(self._lines or [])
        segments = _cursor_to_first_line(height)
        segments.append(Segment(f"\x1b[{len(message_lines)}L"))
        for line in message_lines:
            segments.append(Segment(line))
            segments.append(Segment.line())
        if height > 1:
            segments.append(Control((ControlType.CURSOR_DOWN, height - 1)).segment)
        self._write(segments)

    def _rewrite_below_messages(self, message_lines: list[str]) -> None:
        """Legacy consoles have no insert-line. Rewrite once, then track again."""
        height = len(self._lines or [])
        segments = _cursor_to_first_line(height)
        for index in range(height):
            segments.extend(_paint_line_segments([]))
            if index + 1 < height:
                segments.append(Control((ControlType.CURSOR_DOWN, 1)).segment)
        if height > 1:
            segments.append(Control((ControlType.CURSOR_UP, height - 1)).segment)
        for line in message_lines:
            segments.append(Segment(line))
            segments.append(Segment.line())
        if self._lines:
            segments.extend(_initial_segments(self._lines))
        self._write(segments)

    def _write(self, segments: list[Segment]) -> None:
        if not segments:
            return
        self._console.print(
            Segments(segments),
            end="",
            crop=False,
            soft_wrap=True,
            overflow="ignore",
        )

    def _flush_proxies(self) -> None:
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, _LineRedirect) and stream._display is self:
                stream.flush()

    def _install_proxies(self) -> None:
        if self._saved_stdout is not None or self._saved_stderr is not None:
            return
        self._saved_stdout = sys.stdout
        self._saved_stderr = sys.stderr
        sys.stdout = _LineRedirect(self, sys.stdout)  # type: ignore[assignment]
        sys.stderr = _LineRedirect(self, sys.stderr)  # type: ignore[assignment]

    def _restore_proxies(self) -> None:
        if self._saved_stdout is not None:
            sys.stdout = self._saved_stdout
            self._saved_stdout = None
        if self._saved_stderr is not None:
            sys.stderr = self._saved_stderr
            self._saved_stderr = None


def _message_lines(text: str) -> list[str]:
    if text == "":
        return []
    lines = text.splitlines()
    if not lines:
        return [""]
    return lines


@contextmanager
def managed_cycle_display(
    *,
    plain: bool = False,
    jsonl_path: Path | None = None,
    interrupt: RunInterruptController | None = None,
) -> Iterator[CycleLogger]:
    """Yield a cycle logger, optionally wrapped in the live dashboard."""
    if plain or not sys.stderr.isatty():
        yield CycleLogger(jsonl_path=jsonl_path)
        return

    state = RunDashboardState()
    console = Console(stderr=True)
    rich_logger = RichCycleLogger(state=state, jsonl_path=jsonl_path)
    live: DashboardDisplay | None = None
    live_stopped = False

    def stop_live() -> None:
        nonlocal live_stopped
        if live_stopped:
            return
        live_stopped = True
        state.mark_interrupted()
        rich_logger._refresh()
        if live is not None:
            live.stop()

    if interrupt is not None:
        interrupt.add_callback(stop_live)

    def dashboard_renderable() -> RenderableType:
        # Match DashboardDisplay, which renders one column short of the
        # terminal so a full-width line cannot wrap the cursor down.
        width = max(1, console.width - 1)
        return render_dashboard(
            state.snapshot(),
            console_width=width,
            now=time.monotonic(),
        )

    def _on_live_disable(_exc: Exception) -> None:
        rich_logger.suppress_plain_logs = False

    with DashboardDisplay(
        console=console,
        get_renderable=dashboard_renderable,
        refresh_per_second=HEARTBEAT_REFRESH_PER_SECOND,
        on_disable=_on_live_disable,
    ) as live_ctx:
        live = live_ctx
        rich_logger.on_update = live_ctx.refresh
        try:
            yield rich_logger
        finally:
            if interrupt is not None and interrupt.stop_requested:
                stop_live()


SUMMARY_TITLE = "Run summary"
SUMMARY_COLUMNS = (
    "Cycle",
    "Task ID",
    "Title",
    "Model",
    "Duration",
    "Verification",
)
SUMMARY_TITLE_MAX_LEN = 40


SUMMARY_SKIPPED_TITLE = "Skipped tasks (--resume)"


class RunSummaryOutcome(Protocol):
    """Minimal outcome shape consumed by post-run summary rendering."""

    cycle_number: int
    task_id: int
    task_title: str
    model_id: str
    duration_seconds: float
    verification_result: str


def _outcome_agent_id(outcome: RunSummaryOutcome) -> str:
    agent_id = getattr(outcome, "agent_id", "") or ""
    return agent_id or "—"


def _outcome_impl_run_id(outcome: RunSummaryOutcome) -> str:
    run_id = getattr(outcome, "impl_run_id", "") or ""
    return run_id or "—"


def _outcome_git_summary(outcome: RunSummaryOutcome) -> str | None:
    return getattr(outcome, "git_diff_summary", None)


def _summary_columns_for_outcomes(outcomes: list[RunSummaryOutcome]) -> tuple[str, ...]:
    columns = list(SUMMARY_COLUMNS)
    if any(_outcome_agent_id(outcome) != "—" for outcome in outcomes):
        columns.extend(["Agent ID", "Run ID"])
    if any(_outcome_git_summary(outcome) for outcome in outcomes):
        columns.append("Git changes")
    return tuple(columns)


def _format_git_summary_cell(summary: str | None, *, max_len: int = 40) -> str:
    if not summary:
        return "—"
    first_line = summary.splitlines()[0]
    return _truncate_title(first_line, max_len=max_len)


def format_duration(seconds: float) -> str:
    """Format a cycle duration for human-readable summary output."""
    if seconds < 0:
        seconds = 0.0
    if seconds < 60:
        if seconds >= 10:
            return f"{seconds:.1f}s"
        return f"{seconds:.2f}s"
    minutes, secs = divmod(int(seconds), 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def _truncate_title(title: str, *, max_len: int = SUMMARY_TITLE_MAX_LEN) -> str:
    if len(title) <= max_len:
        return title
    if max_len <= 1:
        return title[:max_len]
    return title[: max_len - 1] + "…"


def outcome_verification_label(outcome: RunSummaryOutcome) -> str:
    """Verification cell, including a cloud hold reason when one was recorded."""
    result = outcome.verification_result
    detail = str(getattr(outcome, "verification_detail", "") or "")
    if detail and detail not in result:
        return f"{result}: {detail}"
    return result


def _verification_style(result: str) -> str:
    from rich.markup import escape

    normalized = result.split(":", 1)[0].strip().lower()
    if normalized in {"passed", "pass", "ok", "success"}:
        return "[green]passed[/green]"
    if normalized in {"failed", "fail", "error"}:
        return "[red]failed[/red]"
    if normalized in {"interrupted", "interrupt"}:
        return "[yellow]interrupted[/yellow]"
    if normalized == "reopened":
        return "[yellow]reopened[/yellow]"
    if normalized == "recovered":
        return "[cyan]recovered[/cyan]"
    if normalized == "dry-run":
        return "[cyan]dry-run[/cyan]"
    if normalized in {"preconditionfailure", "remote_failure"}:
        return f"[yellow]{escape(result)}[/yellow]"
    return escape(result)


def render_summary_table(outcomes: list[RunSummaryOutcome]) -> Table:
    """Build a Rich table summarizing completed cycle outcomes."""
    columns = _summary_columns_for_outcomes(outcomes)
    table = Table(title=SUMMARY_TITLE, show_header=True, show_lines=False)
    for column in columns:
        table.add_column(
            column,
            overflow="ellipsis",
            no_wrap=column in {"Cycle", "Task ID", "Duration", "Agent ID", "Run ID"},
        )
    for outcome in outcomes:
        row = [
            str(outcome.cycle_number),
            str(outcome.task_id),
            _truncate_title(outcome.task_title),
            outcome.model_id,
            format_duration(outcome.duration_seconds),
            _verification_style(outcome_verification_label(outcome)),
        ]
        if "Agent ID" in columns:
            row.extend([_outcome_agent_id(outcome), _outcome_impl_run_id(outcome)])
        if "Git changes" in columns:
            row.append(_format_git_summary_cell(_outcome_git_summary(outcome)))
        table.add_row(*row)
    return table


def format_plain_summary(outcomes: list[RunSummaryOutcome]) -> str:
    """Render cycle outcomes as a plain ASCII table or structured log lines."""
    if not outcomes:
        return ""

    headers = list(_summary_columns_for_outcomes(outcomes))
    rows: list[list[str]] = []
    for outcome in outcomes:
        row = [
            str(outcome.cycle_number),
            str(outcome.task_id),
            _truncate_title(outcome.task_title),
            outcome.model_id,
            format_duration(outcome.duration_seconds),
            outcome_verification_label(outcome),
        ]
        if "Agent ID" in headers:
            row.extend([_outcome_agent_id(outcome), _outcome_impl_run_id(outcome)])
        if "Git changes" in headers:
            row.append(_format_git_summary_cell(_outcome_git_summary(outcome)))
        rows.append(row)
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows))
        for index in range(len(headers))
    ]

    def _format_row(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells))

    lines = [SUMMARY_TITLE, _format_row(headers), _format_row(["-" * width for width in widths])]
    lines.extend(_format_row(row) for row in rows)
    return "\n".join(lines)


def render_launch_menu() -> RenderableType:
    """Build a Rich panel listing launcher entry actions."""
    menu = Table(show_header=False, box=None, padding=(0, 1))
    menu.add_column(width=2, style="cyan", no_wrap=True)
    menu.add_column()
    from cyclopsctl.launcher import LAUNCH_ACTION_LABELS, LaunchAction

    for index, action in enumerate(LaunchAction, start=1):
        menu.add_row(str(index), LAUNCH_ACTION_LABELS[action])
    return Panel(
        menu,
        title="[bold]Choose an action[/bold]",
        border_style="green",
    )


def format_launch_menu_plain() -> str:
    """Render launcher entry actions as plain text."""
    from cyclopsctl.launcher import LAUNCH_ACTION_LABELS, LaunchAction

    lines = ["Choose an action:", ""]
    for index, action in enumerate(LaunchAction, start=1):
        lines.append(f"  {index}. {LAUNCH_ACTION_LABELS[action]}")
    return "\n".join(lines)


def print_launch_menu(
    *,
    plain: bool = False,
    stderr_is_tty: bool | None = None,
) -> None:
    """Print the launcher action menu."""
    use_rich = not plain and (
        stderr_is_tty if stderr_is_tty is not None else sys.stderr.isatty()
    )
    if use_rich:
        Console(stderr=True).print(render_launch_menu())
        return
    print(format_launch_menu_plain(), file=sys.stderr)


def render_launch_overview(status: object) -> RenderableType:
    """Build a Rich panel summarizing pre-run launcher status."""
    from cyclopsctl.launcher import format_launch_summary_line

    overview = Table.grid(padding=(0, 2))
    overview.add_column(style="dim", no_wrap=True)
    overview.add_column()
    overview.add_row("Summary", format_launch_summary_line(status))
    overview.add_row("Project root", str(status.config.project_root))
    active_tag = getattr(status, "active_tag", None) or getattr(status.config, "tag", None)
    if active_tag:
        overview.add_row("Active tag", active_tag)
    if getattr(status, "profile_names", ()):
        overview.add_row("Profiles", ", ".join(status.profile_names))
    overview.add_row("Composer tier", getattr(status, "default_composer_tier", "standard"))
    overview.add_row("Grok tier", getattr(status, "default_grok_tier", "standard"))
    advanced = getattr(status, "default_advanced_model", "") or ""
    if advanced:
        overview.add_row("Advanced model", advanced)
    else:
        overview.add_row(
            "Fable enabled",
            "yes" if getattr(status, "default_fable_enabled", True) else "no",
        )
    if status.handover_task_id is not None:
        overview.add_row("Handover task", str(status.handover_task_id))
    else:
        overview.add_row("Handover task", "—")
    if status.next_task is not None and status.next_task.found and status.next_task.task is not None:
        task = status.next_task.task
        overview.add_row("Backend next", f"#{task.task_id} — {task.title}")
    elif status.next_task is not None and not status.next_task.found:
        overview.add_row("Backend next", "queue empty")
    elif status.next_task_error:
        overview.add_row("Backend next", status.next_task_error)
    else:
        overview.add_row("Backend next", "—")
    if status.pending_count is not None:
        overview.add_row("Pending tasks", str(status.pending_count))
    overview.add_row("Suggested cycles", str(status.suggested_cycles))
    overview.add_row(
        "Resume available",
        "yes" if status.resume_available else "no",
    )

    sections: list[RenderableType] = [overview, Text(""), render_diagnostics_rich(status.checks)]
    body = Group(*sections)
    return Panel(body, title="[bold]Cyclopsctl launch[/bold]", border_style="cyan")


def format_launch_overview_plain(status: object) -> str:
    """Render launcher status as plain text."""
    from cyclopsctl.doctor import format_diagnostics_plain
    from cyclopsctl.launcher import format_launch_summary_line

    lines = [
        "Cyclopsctl launch",
        "",
        format_launch_summary_line(status),
        "",
        f"Project root: {status.config.project_root}",
    ]
    active_tag = getattr(status, "active_tag", None) or getattr(status.config, "tag", None)
    if active_tag:
        lines.append(f"Active tag: {active_tag}")
    profile_names = getattr(status, "profile_names", ())
    if profile_names:
        lines.append(f"Profiles: {', '.join(profile_names)}")
    lines.append(f"Composer tier: {getattr(status, 'default_composer_tier', 'standard')}")
    lines.append(f"Grok tier: {getattr(status, 'default_grok_tier', 'standard')}")
    advanced = getattr(status, "default_advanced_model", "") or ""
    if advanced:
        lines.append(f"Advanced model: {advanced}")
    else:
        fable_enabled = getattr(status, "default_fable_enabled", True)
        lines.append(f"Fable enabled: {'yes' if fable_enabled else 'no'}")
    if status.handover_task_id is not None:
        lines.append(f"Handover task ID: {status.handover_task_id}")
    if status.next_task is not None and status.next_task.found and status.next_task.task is not None:
        task = status.next_task.task
        lines.append(f"Backend next: #{task.task_id} — {task.title}")
    elif status.next_task is not None and not status.next_task.found:
        lines.append("Backend next: queue empty")
    elif status.next_task_error:
        lines.append(f"Backend next: {status.next_task_error}")
    if status.pending_count is not None:
        lines.append(f"Pending tasks: {status.pending_count}")
    lines.extend(
        [
            f"Suggested cycles: {status.suggested_cycles}",
            f"Resume available: {'yes' if status.resume_available else 'no'}",
            "",
            format_diagnostics_plain(status.checks),
        ]
    )
    return "\n".join(lines)


def print_launch_status(
    status: object,
    *,
    plain: bool = False,
    stderr_is_tty: bool | None = None,
) -> None:
    """Print launcher diagnostics and project summary."""
    use_rich = not plain and (
        stderr_is_tty if stderr_is_tty is not None else sys.stderr.isatty()
    )
    if use_rich:
        console = Console(stderr=True)
        console.print(render_launch_overview(status))
        return
    print(format_launch_overview_plain(status), file=sys.stderr)


class RunSummarySkipped(Protocol):
    """Minimal skipped-task shape consumed by post-run summary rendering."""

    task_id: int
    task_title: str


def render_skipped_tasks_table(skipped_tasks: list[RunSummarySkipped]) -> Table:
    """Build a Rich table summarizing resume-skipped tasks."""
    table = Table(title=SUMMARY_SKIPPED_TITLE, show_header=True, show_lines=False)
    table.add_column("Task ID", no_wrap=True)
    table.add_column("Title", overflow="ellipsis")
    for skipped in skipped_tasks:
        table.add_row(str(skipped.task_id), _truncate_title(skipped.task_title))
    return table


def format_plain_skipped_summary(skipped_tasks: list[RunSummarySkipped]) -> str:
    """Render skipped tasks as plain text lines."""
    if not skipped_tasks:
        return ""
    lines = [SUMMARY_SKIPPED_TITLE]
    for skipped in skipped_tasks:
        lines.append(f"  {skipped.task_id}: {_truncate_title(skipped.task_title)}")
    return "\n".join(lines)


def print_run_summary(
    outcomes: list[RunSummaryOutcome],
    *,
    skipped_tasks: list[RunSummarySkipped] | None = None,
    plain: bool = False,
    stderr_is_tty: bool | None = None,
) -> None:
    """Print the post-run summary after the live dashboard has stopped."""
    skipped = skipped_tasks or []
    if not outcomes and not skipped:
        return
    use_rich = not plain and (
        stderr_is_tty if stderr_is_tty is not None else sys.stderr.isatty()
    )
    if use_rich:
        console = Console(stderr=True)
        if outcomes:
            console.print(render_summary_table(outcomes))
        if skipped:
            console.print(render_skipped_tasks_table(skipped))
        return
    if outcomes:
        print(format_plain_summary(outcomes), file=sys.stderr)
    if skipped:
        plain_skipped = format_plain_skipped_summary(skipped)
        if plain_skipped:
            print(plain_skipped, file=sys.stderr)
