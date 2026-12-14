"""Tests for ``desk_tui`` queue display."""

from __future__ import annotations

import io
import sys
import threading
import re
from pathlib import Path

import pytest
from unittest.mock import MagicMock

from rich.console import Console

from cyclopsctl import desk_tui as desk_tui_mod
from cyclopsctl.desk_queue import ManualRun, QueueFile, Row, load_queue, save_queue
from cyclopsctl.desk_tui import (
    CURSOR_ROW_STYLE,
    DeskSupervisorCallbacks,
    DeskTUI,
    default_read_key,
    format_routing,
)


def _row(
    *,
    row_id: str,
    title: str,
    status: str = "queued",
    last_event: str = "",
    prd: str = "docs/sample-prd.md",
    fable_enabled: bool = True,
) -> Row:
    return Row(
        id=row_id,
        kind="orchestrator",
        status=status,  # type: ignore[arg-type]
        title=title,
        prd=prd,
        tag=title,
        composer_tier="standard",
        grok_tier="fast",
        fable_enabled=fable_enabled,
        cycles="all",
        last_event=last_event,
    )


def _two_row_queue() -> QueueFile:
    return QueueFile(
        rows=[
            _row(row_id="row-a", title="alpha", status="queued", last_event="registered"),
            _row(row_id="row-b", title="beta", status="running", last_event="cycle 2 impl"),
        ]
    )


def _desk_tui(desk_dir: Path, project_root: Path, *, width: int = 120) -> tuple[DeskTUI, Console]:
    console = Console(record=True, width=width)
    tui = DeskTUI(
        desk_dir,
        project_root,
        supervisor_callbacks={},
        console=console,
    )
    return tui, console


def test_redraw_shows_row_fields(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    root = tmp_path
    tui, console = _desk_tui(desk_dir, root)
    tui.redraw()
    text = console.export_text()
    assert "alpha" in text
    assert "beta" in text
    assert "queued" in text
    assert "running" in text
    assert "registered" in text
    assert "cycle 2 impl" in text


def test_cursor_row_highlight(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.cursor_index = 1
    tui.redraw()

    table = tui.last_renderable
    assert table is not None
    # Group wraps the table; walk children for the Table instance.
    children = getattr(table, "renderables", None) or ()
    queue_table = children[1]
    assert queue_table.rows[1].style == CURSOR_ROW_STYLE
    assert queue_table.rows[0].style != CURSOR_ROW_STYLE


def test_selected_row_bullet(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.selected_ids.add("row-a")
    tui.redraw()
    text = console.export_text()
    assert "•" in text
    assert "  2" in text or " 2 " in text


def test_footer_key_hints(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.redraw()
    flat = " ".join(console.export_text().split())
    for hint in (
        "a add",
        "d del",
        "s start-all",
        "g start-sel",
        "k skip",
        "x stop",
        "R reload",
        "q quit",
        "Ctrl+C in phase window",
        "close phase window",
    ):
        assert hint in flat


def test_reprint_loop_draws_the_queue_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())

    leaked = io.StringIO()
    shown = io.StringIO()
    monkeypatch.setattr(sys, "stdout", leaked)
    monkeypatch.setattr(desk_tui_mod, "_clear_console", lambda: None)
    monkeypatch.setattr(desk_tui_mod, "_hide_console_cursor", lambda: None)

    console = Console(file=shown, width=80, force_terminal=True, highlight=False)
    tui = DeskTUI(
        desk_dir,
        tmp_path,
        supervisor_callbacks={},
        console=console,
        sleep_fn=lambda _seconds: None,
        read_key=lambda: None,
    )
    stop = threading.Event()
    paints = {"n": 0}
    original = tui._picture

    def picture(renderable: object) -> str:
        paints["n"] += 1
        if paints["n"] >= 3:
            stop.set()
        return original(renderable)

    tui._picture = picture
    tui._run_reprint_loop(stop)

    assert leaked.getvalue() == ""
    assert shown.getvalue().count("pipeline desk") == 1


def test_redraw_picks_up_queue_change(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    queue = _two_row_queue()
    save_queue(desk_dir, queue)

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.redraw()
    assert load_queue(desk_dir).rows[0].last_event == "registered"
    assert "registered" in console.export_text()

    queue.rows[0].last_event = "updated after write"
    save_queue(desk_dir, queue)

    tui.redraw()
    assert load_queue(desk_dir).rows[0].last_event == "updated after write"

    fresh_console = Console(record=True, width=120)
    DeskTUI(desk_dir, tmp_path, {}, console=fresh_console).redraw()
    flat = re.sub(r"\s+", " ", fresh_console.export_text())
    assert "updated after write" in flat
    assert "registered" not in flat


def test_routing_summary_with_and_without_fable() -> None:
    with_fable = _row(row_id="a", title="t", fable_enabled=True)
    without_fable = _row(row_id="b", title="t", fable_enabled=False)
    assert format_routing(with_fable) == "standard/fast+fable"
    assert format_routing(without_fable) == "standard/fast"


class _SequenceReadKey:
    def __init__(self, keys: list[str | None]) -> None:
        self._keys = list(keys)

    def __call__(self) -> str | None:
        if not self._keys:
            return None
        return self._keys.pop(0)


def _tui_with_keys(
    desk_dir: Path,
    project_root: Path,
    keys: list[str | None],
    *,
    callbacks: DeskSupervisorCallbacks | None = None,
) -> DeskTUI:
    console = Console(record=True, width=120)
    return DeskTUI(
        desk_dir,
        project_root,
        callbacks or DeskSupervisorCallbacks(),
        console=console,
        read_key=_SequenceReadKey(keys),
    )


def test_key_navigation_up_down_and_j(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    tui = _tui_with_keys(desk_dir, tmp_path, ["down", None])
    tui.tick()
    assert tui.cursor_index == 1

    tui = _tui_with_keys(desk_dir, tmp_path, ["up", None])
    tui.cursor_index = 1
    tui.tick()
    assert tui.cursor_index == 0

    tui = _tui_with_keys(desk_dir, tmp_path, ["j", None])
    tui.tick()
    assert tui.cursor_index == 1


def test_cursor_clamps_at_bounds(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    tui = _tui_with_keys(desk_dir, tmp_path, ["up", None])
    tui.cursor_index = 0
    tui.tick()
    assert tui.cursor_index == 0

    tui = _tui_with_keys(desk_dir, tmp_path, ["down", None])
    tui.cursor_index = 1
    tui.tick()
    assert tui.cursor_index == 1


def test_space_toggles_selection_on_selectable_status_only(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    tui = _tui_with_keys(desk_dir, tmp_path, [" ", None])
    tui.tick()
    assert "row-a" in tui.selected_ids

    tui = _tui_with_keys(desk_dir, tmp_path, ["down", " ", None])
    tui.tick()
    assert tui.selected_ids == set()
    assert "row-b" not in tui.selected_ids


def test_delete_deletable_vs_running_inline_error(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    delete_row = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["d", None],
        callbacks=DeskSupervisorCallbacks(delete_row=delete_row),
    )
    tui.tick()
    delete_row.assert_called_once_with("row-a")

    delete_row_running = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["down", "d", None],
        callbacks=DeskSupervisorCallbacks(delete_row=delete_row_running),
    )
    tui.tick()
    assert tui.inline_error is not None
    delete_row_running.assert_not_called()


def test_start_all_asks_once_for_the_batch_model(tmp_path: Path) -> None:
    from cyclopsctl.desk_tui import prompt_batch_advanced_model

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())
    seen: list[str] = []
    prompts: list[str] = []

    def remember(model: str) -> None:
        seen.append(model)

    tui = DeskTUI(
        desk_dir,
        tmp_path,
        DeskSupervisorCallbacks(
            start_all_queued=MagicMock(),
            set_advanced_model=remember,
        ),
        console=Console(record=True, width=120),
        read_key=_SequenceReadKey(["s", None]),
        input_fn=lambda prompt: prompts.append(prompt) or "4",
    )
    tui.tick()
    assert prompts == ["Enter 1-4 [3]: "]
    assert seen == ["grok"]
    tui._callbacks.start_all_queued.assert_called_once()
    assert prompt_batch_advanced_model(tmp_path, lambda _prompt: "") == "fable"


def test_start_all_when_busy_vs_idle(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    start_all = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["s", None],
        callbacks=DeskSupervisorCallbacks(start_all_queued=start_all),
    )
    tui.tick()
    start_all.assert_called_once()

    start_all.reset_mock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["s", None],
        callbacks=DeskSupervisorCallbacks(
            start_all_queued=start_all,
            is_busy=lambda: True,
        ),
    )
    tui.tick()
    start_all.assert_not_called()
    assert tui.inline_error == "checkout is busy"


def test_start_selection_and_busy_guard(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())

    start_selection = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        [" ", "g", None],
        callbacks=DeskSupervisorCallbacks(start_selection=start_selection),
    )
    tui.tick()
    start_selection.assert_called_once_with(["row-a"])

    start_selection.reset_mock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["g", None],
        callbacks=DeskSupervisorCallbacks(
            start_selection=start_selection,
            is_busy=lambda: True,
        ),
    )
    tui.selected_ids.add("row-a")
    tui.tick()
    start_selection.assert_not_called()
    assert tui.inline_error == "checkout is busy"


def test_stop_current_uses_run_id_when_present(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    queue = _two_row_queue()
    queue.rows[1].run_id = "live-run-1"
    save_queue(desk_dir, queue)

    stop_current = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["down", "x", None],
        callbacks=DeskSupervisorCallbacks(stop_current=stop_current),
    )
    tui.tick()
    stop_current.assert_called_once_with("live-run-1")


def test_quit_callback(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())

    quit_fn = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["q", None],
        callbacks=DeskSupervisorCallbacks(quit=quit_fn),
    )
    tui.tick()
    quit_fn.assert_called_once()
    assert tui._stop_after_quit is True


def test_default_read_key_non_windows_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cyclopsctl.desk_tui.sys.platform", "linux")
    assert default_read_key() is None


class _SequenceInput:
    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if not self._lines:
            raise AssertionError(f"unexpected prompt: {prompt!r}")
        return self._lines.pop(0)


class _InterruptInput:
    def __call__(self, _prompt: str) -> str:
        raise KeyboardInterrupt()


def _desk_add_context(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path
    prd = root / "docs" / "sample-prd.md"
    prd.parent.mkdir(parents=True)
    prd.write_text("# PRD: Phase Nine\n", encoding="utf-8")
    desk_dir = root / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())
    return desk_dir, root, prd


def test_add_row_valid_sequence_calls_callback(tmp_path: Path) -> None:
    desk_dir, root, prd = _desk_add_context(tmp_path)
    assert prd.is_file()
    inputs = _SequenceInput(
        [
            "docs/sample-prd.md",
            "phase-nine",
            "standard",
            "fast",
            "5",
        ]
    )
    add_row = MagicMock()
    tui = DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row),
        console=Console(record=True, width=120),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=inputs,
    )
    tui.tick()
    add_row.assert_called_once()
    row = add_row.call_args[0][0]
    assert row.kind == "orchestrator"
    assert row.status == "queued"
    assert row.title == "phase-nine"
    assert row.tag == "phase-nine"
    assert row.prd == "docs/sample-prd.md"
    assert row.composer_tier == "standard"
    assert row.grok_tier == "fast"
    assert row.fable_enabled is True
    assert row.cycles == 5


def test_add_row_invalid_prd_reprompts(tmp_path: Path) -> None:
    desk_dir, root, _prd = _desk_add_context(tmp_path)
    inputs = _SequenceInput(
        [
            "missing.md",
            "docs/sample-prd.md",
            "phase-nine",
            "",
            "",
            "5",
        ]
    )
    add_row = MagicMock()
    tui = DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=inputs,
    )
    tui.tick()
    add_row.assert_called_once()
    assert add_row.call_args[0][0].cycles == 5
    assert any("PRD path:" in p for p in inputs.prompts)


def test_add_row_non_slug_tag_reprompts(tmp_path: Path) -> None:
    desk_dir, root, _prd = _desk_add_context(tmp_path)
    inputs = _SequenceInput(
        [
            "docs/sample-prd.md",
            "Not A Slug",
            "phase-nine",
            "",
            "",
            "",
            "all",
        ]
    )
    add_row = MagicMock()
    tui = DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=inputs,
    )
    tui.tick()
    add_row.assert_called_once()
    assert add_row.call_args[0][0].tag == "phase-nine"
    phase_prompts = [p for p in inputs.prompts if p.startswith("Phase name")]
    assert len(phase_prompts) >= 2


def test_add_row_existing_tag_y_continues_n_reprompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyclopsctl.tasks.store import TaskStore, save_tag_tasks

    desk_dir, root, _prd = _desk_add_context(tmp_path)
    store = TaskStore(root)
    store.ensure_native_layout()
    save_tag_tasks(
        store.tasks_path,
        [{"id": 1, "title": "t", "status": "pending"}],
        tag="phase-nine",
    )

    monkeypatch.setattr(
        "cyclopsctl.desk_tui.propose_tag_name",
        lambda _root, _prd: "phase-nine",
    )

    decline = _SequenceInput(
        [
            "docs/sample-prd.md",
            "",
            "n",
            "other-phase",
            "",
            "",
            "",
            "all",
        ]
    )
    add_row = MagicMock()
    tui = DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=decline,
    )
    tui.tick()
    assert decline.prompts.count("Continue without parsing? [y/N]: ") >= 1
    assert add_row.call_args[0][0].tag == "other-phase"

    accept = _SequenceInput(
        [
            "docs/sample-prd.md",
            "",
            "y",
            "",
            "",
            "",
            "all",
        ]
    )
    add_row_y = MagicMock()
    DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row_y),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=accept,
    ).tick()
    add_row_y.assert_called_once()
    assert add_row_y.call_args[0][0].tag == "phase-nine"


def test_add_row_cycles_rejects_invalid_accepts_all_and_five(tmp_path: Path) -> None:
    desk_dir, root, _prd = _desk_add_context(tmp_path)
    inputs_all = _SequenceInput(
        [
            "docs/sample-prd.md",
            "phase-nine",
            "",
            "",
            "abc",
            "0",
            "all",
        ]
    )
    add_row = MagicMock()
    tui = DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=inputs_all,
    )
    tui.tick()
    add_row.assert_called_once()
    assert add_row.call_args[0][0].cycles == "all"
    cycle_prompts = [p for p in inputs_all.prompts if p.startswith("Tasks")]
    assert len(cycle_prompts) >= 3

    inputs_five = _SequenceInput(
        [
            "docs/sample-prd.md",
            "phase-nine-b",
            "",
            "",
            "5",
        ]
    )
    add_row_five = MagicMock()
    DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row_five),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=inputs_five,
    ).tick()
    add_row_five.assert_called_once()
    assert add_row_five.call_args[0][0].cycles == 5


def test_add_row_ctrl_c_does_not_call_add_row(tmp_path: Path) -> None:
    desk_dir, root, _prd = _desk_add_context(tmp_path)
    add_row = MagicMock()
    live = MagicMock()
    live.is_started = True
    tui = DeskTUI(
        desk_dir,
        root,
        DeskSupervisorCallbacks(add_row=add_row),
        console=Console(record=True, width=120),
        read_key=_SequenceReadKey(["a", None]),
        input_fn=_InterruptInput(),
    )
    tui._live = live
    tui.tick()
    add_row.assert_not_called()
    live.stop.assert_called_once()
    live.start.assert_called_once()
    assert tui.last_renderable is not None


def _manual(run_id: str, status: str = "running") -> ManualRun:
    return ManualRun(
        run_id=run_id,
        argv=["run", "--cycles", "3"],
        cwd=".",
        tag="phase-9",
        cycles_requested=3,
        done_at_start=0,
        restarts_used=0,
        status=status,  # type: ignore[arg-type]
        last_event="cycle 1/3 · implementation",
    )


def test_empty_queue_shows_the_running_launch(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    run_id = "ab" * 16
    save_queue(desk_dir, QueueFile(manual_runs=[_manual(run_id)]))

    _tui, console = _desk_tui(desk_dir, tmp_path)
    _tui.redraw()
    text = console.export_text()
    assert "phase-9" in text
    assert "running" in text
    assert "cycle 1/3" in text
    assert "The launch in progress is listed below." in text
    assert "Press a to add one." not in text


def test_stop_key_stops_a_launch_when_no_phase_is_live(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    run_id = "cd" * 16
    save_queue(
        desk_dir,
        QueueFile(
            rows=[_row(row_id="row-a", title="alpha", status="queued")],
            manual_runs=[_manual(run_id)],
        ),
    )
    stop_current = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["x", None],
        callbacks=DeskSupervisorCallbacks(stop_current=stop_current),
    )
    tui.tick()
    stop_current.assert_called_once_with(run_id)


def test_busy_message_names_the_live_run(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())
    start_all = MagicMock()
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["s", None],
        callbacks=DeskSupervisorCallbacks(
            start_all_queued=start_all,
            is_busy=lambda: True,
            busy_message=lambda: "checkout is busy: phase-9 (abcd1234)",
        ),
    )
    tui.tick()
    start_all.assert_not_called()
    assert tui.inline_error == "checkout is busy: phase-9 (abcd1234)"


def test_k_skip_calls_toggle_skip_for_the_cursor_row(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, _two_row_queue())
    skipped: list[str] = []

    def toggle_skip(row_id: str) -> str:
        skipped.append(row_id)
        return "cannot skip row while running"

    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["down", "k", None],
        callbacks=DeskSupervisorCallbacks(toggle_skip=toggle_skip),
    )
    tui.tick()
    assert tui.cursor_index == 1
    assert skipped == ["row-b"]
    assert tui.inline_error == "cannot skip row while running"


def test_start_all_shows_hold_notice_without_starting(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(
        desk_dir,
        QueueFile(
            rows=[
                _row(row_id="row-a", title="done-tag", status="completed"),
                _row(row_id="row-b", title="hold-tag", status="stopped"),
                _row(row_id="row-c", title="later-tag", status="queued"),
            ]
        ),
    )
    start_all = MagicMock()
    prompts: list[str] = []
    tui = DeskTUI(
        desk_dir,
        tmp_path,
        DeskSupervisorCallbacks(start_all_queued=start_all),
        console=Console(record=True, width=120),
        read_key=_SequenceReadKey(["s", None]),
        input_fn=lambda prompt: prompts.append(prompt) or "",
    )
    tui.tick()
    start_all.assert_not_called()
    assert prompts == []
    assert tui.inline_error == (
        "Row #2 (hold-tag) is stopped; press g on it to resume, or k to skip it."
    )

    save_queue(
        desk_dir,
        QueueFile(
            rows=[
                _row(row_id="row-a", title="ops", status="needs_operator"),
                _row(row_id="row-b", title="next", status="queued"),
            ]
        ),
    )
    tui = _tui_with_keys(
        desk_dir,
        tmp_path,
        ["s", None],
        callbacks=DeskSupervisorCallbacks(start_all_queued=start_all),
    )
    tui.tick()
    start_all.assert_not_called()
    assert tui.inline_error == (
        "Row #1 (ops) is needs_operator; press g on it to resume, or k to skip it."
    )


def _write_tasks_json(project_root: Path) -> None:
    tasks = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    tasks.parent.mkdir(parents=True, exist_ok=True)
    tasks.write_text("{}\n", encoding="utf-8")


def test_upgrade_notice_absent_without_project_files(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.redraw()
    text = console.export_text()
    assert "Upgrade available" not in text
    assert "upgrade cyclopsctl" not in text


def test_upgrade_notice_absent_when_project_is_current(tmp_path: Path) -> None:
    from cyclopsctl.upgrade import stamp_project_metadata
    from cyclopsctl.workflow_gen import sync_installed_reference_files

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())
    _write_tasks_json(tmp_path)
    stamp_project_metadata(tmp_path)
    sync_installed_reference_files(tmp_path)

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.redraw()
    assert "Upgrade available" not in console.export_text()
    assert "needs stamp" not in console.export_text()


def test_upgrade_notice_on_legacy_layout(tmp_path: Path) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())
    _write_tasks_json(tmp_path)

    tui, console = _desk_tui(desk_dir, tmp_path)
    renderable = tui.redraw()
    text = console.export_text()
    assert "Upgrade available" in text
    notice = renderable.renderables[1]
    assert "Upgrade available" in notice.plain
    assert notice.style == "yellow"


def test_stale_code_banner_when_desk_sources_changed(tmp_path: Path) -> None:
    from cyclopsctl.desk_tui import STALE_CODE_NOTICE

    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile())

    tui, console = _desk_tui(desk_dir, tmp_path)
    tui.redraw()
    assert STALE_CODE_NOTICE not in console.export_text()

    tui = DeskTUI(
        desk_dir,
        tmp_path,
        DeskSupervisorCallbacks(code_changed_on_disk=lambda: True),
        console=console,
    )
    renderable = tui.redraw()
    assert STALE_CODE_NOTICE in console.export_text()
    notice = renderable.renderables[1]
    assert notice.plain == STALE_CODE_NOTICE
    assert notice.style == "yellow"


def test_reload_key_refuses_when_busy_and_reloads_when_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk_dir = tmp_path / ".cyclopsctl" / "desk"
    desk_dir.mkdir(parents=True)
    save_queue(desk_dir, QueueFile(rows=[_row(row_id="row-a", title="alpha")]))
    called: list[str] = []
    released: list[Path] = []

    def release_lock(path: Path) -> None:
        released.append(path)

    monkeypatch.setattr("cyclopsctl.tasks.lock.release_lock", release_lock)
    monkeypatch.setattr(desk_tui_mod.os, "execv", lambda *_args: called.append("exec"))

    tui = DeskTUI(
        desk_dir,
        tmp_path,
        DeskSupervisorCallbacks(is_busy=lambda: True),
        console=Console(record=True, width=120),
        read_key=_SequenceReadKey(["R", None]),
        reload_fn=lambda: called.append("reload"),
    )
    tui.tick()
    assert tui.inline_error == "checkout is busy"
    assert called == []
    assert released == []

    tui = DeskTUI(
        desk_dir,
        tmp_path,
        DeskSupervisorCallbacks(is_busy=lambda: False),
        console=Console(record=True, width=120),
        read_key=_SequenceReadKey(["R", None]),
        reload_fn=lambda: called.append("reload"),
    )
    tui.tick()
    assert tui.inline_error is None
    assert called == ["reload"]
    assert released == [desk_dir / "desk"]
    assert tui._stop_after_quit is True