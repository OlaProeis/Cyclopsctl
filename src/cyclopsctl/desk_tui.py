"""Rich terminal UI for the pipeline desk queue."""

from __future__ import annotations

import sys
import time
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.style import Style
from rich.table import Table
from rich.text import Text

from cyclopsctl.desk_queue import CyclesValue, ManualRun, QueueFile, Row, RowStatus, load_queue

_DESK_FABLE_PROMPT = "Use Fable on high-complexity tasks (complexity 9-10)?"

_CHECKOUT_BUSY_MSG = "checkout is busy"
_DELETE_REFUSED_STATUSES = frozenset({"setup", "running", "waiting"})
_SELECTABLE_STATUSES = frozenset(
    {"queued", "partial", "needs_operator", "stopped", "failed", "crashed"}
)


def propose_tag_name(project_root: Path, prd_path: Path) -> str:
    """Lazy wrapper so ``desk_tui`` import stays SDK-free but tests can patch this name."""
    from cyclopsctl.project_setup import propose_tag_name as _propose_tag_name

    return _propose_tag_name(project_root, prd_path)


def slugify_tag_name(name: str) -> str:
    from cyclopsctl.project_setup import slugify_tag_name as _slugify_tag_name

    return _slugify_tag_name(name)


def default_read_key() -> str | None:
    """Return the next key without blocking (Windows ``msvcrt`` only)."""
    if sys.platform != "win32":
        return None
    import msvcrt

    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        if not msvcrt.kbhit():
            return None
        code = msvcrt.getwch()
        if code == "H":
            return "up"
        if code == "P":
            return "down"
        return None
    if ch == " ":
        return " "
    return ch


@dataclass
class DeskSupervisorCallbacks:
    """Supervisor actions invoked from key dispatch (injected by ``desk.py``)."""

    add_row: Callable[[Row], None] = field(default_factory=lambda: lambda _row: None)
    delete_row: Callable[[str], None] = field(default_factory=lambda: lambda _row_id: None)
    start_all_queued: Callable[[], None] = field(default_factory=lambda: lambda: None)
    start_selection: Callable[[Sequence[str]], None] = field(
        default_factory=lambda: lambda _ids: None
    )
    stop_current: Callable[[str], None] = field(default_factory=lambda: lambda _run_id: None)
    quit: Callable[[], None] = field(default_factory=lambda: lambda: None)
    is_busy: Callable[[], bool] = field(default_factory=lambda: (lambda: False))

FOOTER_TEXT = (
    "a add  d del  s start-all  g start-sel  x stop  q quit | "
    "stop: x, Ctrl+C in phase window, or close phase window"
)
CURSOR_ROW_STYLE = Style(reverse=True)
SELECTED_BULLET = "•"
PRD_MAX_LEN = 40
EVENT_MAX_LEN = 60

_STATUS_COLOURS: dict[RowStatus, str] = {
    "completed": "green",
    "running": "yellow",
    "setup": "yellow",
    "waiting": "yellow",
    "failed": "red",
    "crashed": "red",
    "queued": "cyan",
    "needs_operator": "magenta",
}


def _truncate(value: str, max_len: int) -> str:
    if len(value) <= max_len:
        return value
    if max_len <= 1:
        return value[:max_len]
    return value[: max_len - 1] + "…"


def _routing_defaults(project_root: Path):
    from cyclopsctl.config import (
        _parse_routing_section,
        discover_config_path,
        load_effective_config,
    )
    from cyclopsctl.routing import RoutingConfig

    config_path = discover_config_path(None, project_root)
    file_cfg = load_effective_config(config_path, None)
    routing = _parse_routing_section(file_cfg, project_root)
    return routing if routing is not None else RoutingConfig()


def _store_prd_path(project_root: Path, prd_path: Path) -> str:
    try:
        return prd_path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return prd_path.as_posix()


def _resolve_prd_candidate(project_root: Path, answer: str) -> Path:
    raw = answer.strip()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (project_root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    return candidate


def _prompt_str(prompt: str, *, default: str, input_fn: Callable[[str], str]) -> str:
    raw = input_fn(f"{prompt} [{default}]: ").strip()
    return raw if raw else default


def _prompt_tier(prompt: str, *, default: str, input_fn: Callable[[str], str]) -> str:
    default_tier = default if default in {"standard", "fast"} else "standard"
    while True:
        raw = input_fn(f"{prompt} [standard/fast] [{default_tier}]: ").strip().lower()
        if not raw:
            return default_tier
        if raw in {"standard", "fast"}:
            return raw
        print("Enter standard or fast.", file=sys.stderr)


def _prompt_bool(prompt: str, *, default: bool, input_fn: Callable[[str], str]) -> bool:
    default_label = "Y/n" if default else "y/N"
    while True:
        raw = input_fn(f"{prompt} [{default_label}]: ").strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print("Answer y or n.", file=sys.stderr)


def _prompt_cycles(*, input_fn: Callable[[str], str]) -> CyclesValue:
    default = "all"
    while True:
        raw = input_fn(f"Cycles (positive integer or all) [{default}]: ").strip().lower()
        if not raw:
            return "all"
        if raw == "all":
            return "all"
        try:
            value = int(raw)
        except ValueError:
            print("Enter a positive integer or all.", file=sys.stderr)
            continue
        if value <= 0:
            print("Enter a positive integer or all.", file=sys.stderr)
            continue
        return value


def format_prd_display(prd: str, project_root: Path) -> str:
    """Return a project-relative PRD path, truncated for the table."""
    raw = Path(prd)
    display: str
    if raw.is_absolute():
        try:
            display = raw.relative_to(project_root).as_posix()
        except ValueError:
            display = raw.as_posix()
    else:
        display = raw.as_posix()
    return _truncate(display, PRD_MAX_LEN)


def format_routing(row: Row) -> str:
    summary = f"{row.composer_tier}/{row.grok_tier}"
    if row.fable_enabled:
        return f"{summary}+fable"
    return summary


def status_colour(status: RowStatus) -> str:
    return _STATUS_COLOURS.get(status, "white")


def format_manual_run_line(run: ManualRun) -> str:
    event = _truncate(run.last_event, EVENT_MAX_LEN)
    return f"{run.run_id}  {run.tag}  {run.status}  {event}"


def build_header(project_root: Path) -> Text:
    return Text(f"cyclopsctl pipeline desk – {project_root}", style="bold")


def build_footer() -> Text:
    return Text(FOOTER_TEXT, style="dim")


def build_queue_table(
    queue: QueueFile,
    *,
    project_root: Path,
    cursor_index: int,
    selected_ids: set[str],
) -> Table:
    table = Table(show_header=True, header_style="bold", expand=True, box=None)
    table.add_column("#", style="dim", no_wrap=True)
    table.add_column("Phase", overflow="ellipsis")
    table.add_column("PRD", overflow="ellipsis")
    table.add_column("Routing", overflow="ellipsis")
    table.add_column("Status", no_wrap=True)
    table.add_column("Event", overflow="ellipsis")

    for index, row in enumerate(queue.rows):
        is_cursor = index == cursor_index
        is_selected = row.id in selected_ids
        index_cell = f"{SELECTED_BULLET} {index + 1}" if is_selected else f"  {index + 1}"
        row_style = CURSOR_ROW_STYLE if is_cursor else Style()
        table.add_row(
            index_cell,
            row.title,
            format_prd_display(row.prd, project_root),
            format_routing(row),
            Text(row.status, style=status_colour(row.status)),
            _truncate(row.last_event, EVENT_MAX_LEN),
            style=row_style,
        )
    return table


def build_desk_renderable(
    queue: QueueFile,
    *,
    project_root: Path,
    cursor_index: int,
    selected_ids: set[str],
    inline_error: str | None = None,
) -> Group:
    parts: list[RenderableType] = [
        build_header(project_root),
        build_queue_table(
            queue,
            project_root=project_root,
            cursor_index=cursor_index,
            selected_ids=selected_ids,
        ),
    ]
    if queue.manual_runs:
        parts.append(Text("manual_runs", style="bold underline"))
        for run in queue.manual_runs:
            parts.append(Text(format_manual_run_line(run)))
    if inline_error:
        parts.append(Text(inline_error, style="bold red"))
    parts.append(build_footer())
    return Group(*parts)


class DeskTUI:
    """Queue table view; reloads ``queue.json`` on each ``redraw``."""

    def __init__(
        self,
        desk_dir: Path,
        project_root: Path,
        supervisor_callbacks: DeskSupervisorCallbacks | Any,
        tick_interval: float = 0.5,
        *,
        console: Console | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        read_key: Callable[[], str | None] | None = None,
        input_fn: Callable[[str], str] | None = None,
    ) -> None:
        self._desk_dir = desk_dir
        self._project_root = project_root.expanduser().resolve()
        self._callbacks = (
            supervisor_callbacks
            if isinstance(supervisor_callbacks, DeskSupervisorCallbacks)
            else DeskSupervisorCallbacks()
        )
        self._tick_interval = tick_interval
        self._console = console or Console()
        self._sleep = sleep_fn or time.sleep
        self._read_key = read_key if read_key is not None else default_read_key
        self._input = input_fn if input_fn is not None else input
        self._live: Live | None = None
        self.cursor_index = 0
        self.selected_ids: set[str] = set()
        self.inline_error: str | None = None
        self._last_renderable: RenderableType | None = None
        self._stop_after_quit = False

    @property
    def last_renderable(self) -> RenderableType | None:
        return self._last_renderable

    def _clamp_cursor(self, row_count: int) -> None:
        if row_count <= 0:
            self.cursor_index = 0
            return
        self.cursor_index = max(0, min(self.cursor_index, row_count - 1))

    def build_renderable(self, queue: QueueFile) -> Group:
        return build_desk_renderable(
            queue,
            project_root=self._project_root,
            cursor_index=self.cursor_index,
            selected_ids=self.selected_ids,
            inline_error=self.inline_error,
        )

    def _cursor_row(self, queue: QueueFile) -> Row | None:
        if not queue.rows:
            return None
        idx = max(0, min(self.cursor_index, len(queue.rows) - 1))
        return queue.rows[idx]

    def _move_cursor(self, queue: QueueFile, delta: int) -> None:
        if not queue.rows:
            return
        self.cursor_index = max(0, min(self.cursor_index + delta, len(queue.rows) - 1))

    def _toggle_selection(self, queue: QueueFile) -> None:
        row = self._cursor_row(queue)
        if row is None or row.status not in _SELECTABLE_STATUSES:
            return
        if row.id in self.selected_ids:
            self.selected_ids.discard(row.id)
        else:
            self.selected_ids.add(row.id)

    def _tag_task_counts(self, tag: str) -> tuple[int, int]:
        from cyclopsctl.tasks.store import TaskStore

        store = TaskStore(self._project_root, backend="native")
        tasks = store.get_tasks_for_tag(tag)
        total = len(tasks)
        pending = sum(1 for task in tasks if task.get("status") == "pending")
        return total, pending

    def _prompt_prd_path(self) -> Path:
        while True:
            try:
                answer = self._input("PRD path: ").strip()
            except KeyboardInterrupt:
                raise
            if not answer:
                print("PRD path is required.", file=sys.stderr)
                continue
            candidate = _resolve_prd_candidate(self._project_root, answer)
            if not candidate.is_file():
                print("PRD path must exist.", file=sys.stderr)
                continue
            return candidate

    def _prompt_phase_tag(self, queue: QueueFile, prd_path: Path) -> str:
        existing_tags = {row.tag for row in queue.rows}
        while True:
            default = propose_tag_name(self._project_root, prd_path)
            try:
                answer = _prompt_str("Phase name", default=default, input_fn=self._input)
            except KeyboardInterrupt:
                raise
            if not answer:
                print("Phase name is required.", file=sys.stderr)
                continue
            if slugify_tag_name(answer) != answer:
                print("Phase name must already be a slug (lowercase letters, digits, hyphens).", file=sys.stderr)
                continue
            if answer in existing_tags:
                print("Another row already uses that phase name.", file=sys.stderr)
                continue
            total, pending = self._tag_task_counts(answer)
            if total > 0:
                print(
                    f"Tag {answer!r} already has {total} task(s), {pending} pending.",
                    file=sys.stderr,
                )
                try:
                    if not _prompt_bool(
                        "Continue without parsing?",
                        default=False,
                        input_fn=self._input,
                    ):
                        continue
                except KeyboardInterrupt:
                    raise
            return answer

    def _collect_add_row(self, queue: QueueFile) -> Row | None:
        routing = _routing_defaults(self._project_root)
        prd_path = self._prompt_prd_path()
        tag = self._prompt_phase_tag(queue, prd_path)
        if self._tag_task_counts(tag)[0] == 0:
            from cyclopsctl.prd_capabilities import PrdCapabilityError, resolve_prd_capabilities

            try:
                resolve_prd_capabilities(
                    self._project_root,
                    prd_path,
                    tag=tag,
                    stdin_is_tty=True,
                    input_fn=self._input,
                )
            except PrdCapabilityError as exc:
                print(str(exc), file=sys.stderr)
                return None
        composer_tier = _prompt_tier(
            "Composer tier",
            default=routing.composer_tier,
            input_fn=self._input,
        )
        grok_tier = _prompt_tier(
            "Grok tier",
            default=routing.grok_tier,
            input_fn=self._input,
        )
        fable_enabled = _prompt_bool(
            _DESK_FABLE_PROMPT,
            default=routing.fable_enabled,
            input_fn=self._input,
        )
        cycles = _prompt_cycles(input_fn=self._input)
        stored_prd = _store_prd_path(self._project_root, prd_path)
        return Row(
            id=uuid.uuid4().hex,
            kind="orchestrator",
            status="queued",
            title=tag,
            prd=stored_prd,
            tag=tag,
            composer_tier=composer_tier,
            grok_tier=grok_tier,
            fable_enabled=fable_enabled,
            cycles=cycles,
        )

    def _begin_add_row(self, queue: QueueFile) -> None:
        live = self._live
        suspended = live is not None and live.is_started
        if suspended:
            live.stop()
        row: Row | None = None
        try:
            row = self._collect_add_row(queue)
        except KeyboardInterrupt:
            row = None
        finally:
            if suspended:
                live.start()
        if row is not None:
            self.inline_error = None
            self._callbacks.add_row(row)
        self.redraw()

    def _dispatch_key(self, key: str, queue: QueueFile) -> None:
        key_lower = key.lower() if len(key) == 1 else key
        if key_lower in ("up", "k"):
            self._move_cursor(queue, -1)
            return
        if key_lower in ("down", "j"):
            self._move_cursor(queue, 1)
            return
        if key == " ":
            self._toggle_selection(queue)
            return
        if key_lower == "a":
            self._begin_add_row(queue)
            return
        if key_lower == "d":
            row = self._cursor_row(queue)
            if row is None:
                return
            if row.status in _DELETE_REFUSED_STATUSES:
                self.inline_error = f"cannot delete row while {row.status}"
                return
            self.inline_error = None
            self._callbacks.delete_row(row.id)
            return
        if key_lower == "s":
            if self._callbacks.is_busy():
                self.inline_error = _CHECKOUT_BUSY_MSG
                return
            self.inline_error = None
            self._callbacks.start_all_queued()
            return
        if key_lower == "g":
            if self._callbacks.is_busy():
                self.inline_error = _CHECKOUT_BUSY_MSG
                return
            self.inline_error = None
            self._callbacks.start_selection(list(self.selected_ids))
            return
        if key_lower == "x":
            row = self._cursor_row(queue)
            if row is None:
                return
            target = row.run_id if row.run_id else row.id
            self._callbacks.stop_current(target)
            return
        if key_lower == "q":
            self._callbacks.quit()
            self._stop_after_quit = True
            return

    def poll_keys(self, queue: QueueFile | None = None) -> None:
        """Drain pending keys and dispatch without blocking."""
        if queue is None:
            queue = load_queue(self._desk_dir)
        while True:
            key = self._read_key()
            if key is None:
                break
            self._dispatch_key(key, queue)

    def tick(self) -> RenderableType:
        """One UI cycle: handle keys, reload queue, redraw."""
        queue = load_queue(self._desk_dir)
        self._clamp_cursor(len(queue.rows))
        self.poll_keys(queue)
        return self.redraw()

    def redraw(self) -> RenderableType:
        """Reload ``queue.json`` and render the layout."""
        queue = load_queue(self._desk_dir)
        self._clamp_cursor(len(queue.rows))
        renderable = self.build_renderable(queue)
        self._last_renderable = renderable
        if self._live is not None:
            self._live.update(renderable)
        elif self._console.record:
            self._console.print(renderable)
        return renderable

    def run_live(self, stop_event: threading.Event | None = None) -> None:
        """Show the queue with periodic ``redraw`` until ``stop_event`` is set."""
        refresh_rate = 1.0 / self._tick_interval if self._tick_interval > 0 else 2.0
        initial = self.redraw()
        with Live(
            initial,
            console=self._console,
            refresh_per_second=refresh_rate,
            screen=True,
        ) as live:
            self._live = live
            try:
                while stop_event is None or not stop_event.is_set():
                    self._sleep(self._tick_interval)
                    if stop_event is not None and stop_event.is_set():
                        break
                    self.tick()
                    if self._stop_after_quit:
                        if stop_event is not None:
                            stop_event.set()
                        break
            finally:
                self._live = None


__all__ = [
    "CURSOR_ROW_STYLE",
    "DeskSupervisorCallbacks",
    "DeskTUI",
    "FOOTER_TEXT",
    "build_desk_renderable",
    "build_footer",
    "build_header",
    "build_queue_table",
    "default_read_key",
    "format_manual_run_line",
    "format_prd_display",
    "format_routing",
    "status_colour",
]