"""Console / terminal isolation helpers.

Why this exists: an orchestrator run that lives inside an IDE's integrated
terminal (Cursor, VS Code) shares that terminal's console with every process
it spawns. When the IDE's renderer crashes or reloads, nothing reads the
terminal anymore; on Windows (ConPTY) the console fills up and **every
process attached to it blocks on its next console interaction** - the
dashboard thread, the build the orchestrator is trying to kill, and the
orchestrator itself. The run freezes silently until the window is reopened.

Two defences, both used by ``launch`` / ``run``:

* child processes that never need the operator's console (verification
  command, SDK bridge, ``taskkill``) are spawned with ``CREATE_NO_WINDOW`` so
  they get their own hidden console instead of sharing ours;
* when ``launch`` detects an IDE terminal it starts ``run`` in a **new console
  window** (``CREATE_NEW_CONSOLE``) that survives an IDE crash.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping

CONSOLE_MODES: tuple[str, ...] = ("auto", "new-window", "inherit")
DEFAULT_CONSOLE_MODE = "auto"

# Set by ``launch`` on the ``run`` child it opens in its own window. Tells the
# child that it is not inside an IDE terminal (even though ``TERM_PROGRAM`` is
# inherited) and that it should pause before the window closes.
OWN_CONSOLE_ENV = "CYCLOPSCTL_OWN_CONSOLE"

_IDE_TERM_PROGRAMS: frozenset[str] = frozenset({"vscode"})
_CURSOR_MARKERS: tuple[str, ...] = ("CURSOR_TRACE_ID", "CURSOR_AGENT")
_VSCODE_MARKERS: tuple[str, ...] = ("VSCODE_PID", "VSCODE_INJECTION", "VSCODE_GIT_IPC_HANDLE")
# Every environment variable the detection looks at (tests scrub these so a
# suite run from an IDE terminal never opens real console windows).
IDE_ENV_VARIABLES: tuple[str, ...] = (
    "TERM_PROGRAM",
    *_CURSOR_MARKERS,
    *_VSCODE_MARKERS,
    OWN_CONSOLE_ENV,
)


def ide_terminal_name(env: Mapping[str, str] | None = None) -> str | None:
    """``"Cursor"`` / ``"VS Code"`` when running in an IDE terminal, else ``None``.

    Returns ``None`` when ``OWN_CONSOLE_ENV`` is set: that process runs in a
    window cyclopsctl opened itself, even though the IDE variables leaked
    through the environment.
    """
    source = env if env is not None else os.environ
    if source.get(OWN_CONSOLE_ENV, "").strip() == "1":
        return None
    term_program = source.get("TERM_PROGRAM", "").strip().lower()
    in_ide = term_program in _IDE_TERM_PROGRAMS or any(
        key in source for key in (*_CURSOR_MARKERS, *_VSCODE_MARKERS)
    )
    if not in_ide:
        return None
    if any(key in source for key in _CURSOR_MARKERS):
        return "Cursor"
    return "VS Code"


def running_in_ide_terminal(env: Mapping[str, str] | None = None) -> bool:
    return ide_terminal_name(env) is not None


def own_console(env: Mapping[str, str] | None = None) -> bool:
    """True inside a console window that ``launch`` opened for this run."""
    source = env if env is not None else os.environ
    return source.get(OWN_CONSOLE_ENV, "").strip() == "1"


def should_run_in_new_console(
    mode: str | None,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> bool:
    """Decide whether ``launch`` should start ``run`` in its own window.

    ``auto`` (default): only on Windows and only inside an IDE terminal.
    ``new-window``: always on Windows. ``inherit``: never. Other platforms
    never detach (no equivalent of ``CREATE_NEW_CONSOLE``).
    """
    resolved = (mode or DEFAULT_CONSOLE_MODE).strip().lower()
    if resolved not in CONSOLE_MODES:
        raise ValueError(f"unknown console mode {mode!r}; expected one of {', '.join(CONSOLE_MODES)}")
    current_platform = platform if platform is not None else sys.platform
    if current_platform != "win32" or resolved == "inherit":
        return False
    if resolved == "new-window":
        return True
    return running_in_ide_terminal(env)


def detached_console_popen_kwargs(*, platform: str | None = None) -> dict[str, int]:
    """``creationflags`` giving a Windows child its own hidden console.

    Empty on other platforms. Combine with the caller's own flags via ``|``
    (see :func:`merge_creationflags`).
    """
    current_platform = platform if platform is not None else sys.platform
    if current_platform != "win32":
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": flag} if flag else {}


def new_console_popen_kwargs(*, platform: str | None = None) -> dict[str, int]:
    """``creationflags`` opening a visible new console window (Windows only)."""
    current_platform = platform if platform is not None else sys.platform
    if current_platform != "win32":
        return {}
    flag = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    return {"creationflags": flag} if flag else {}


def merge_creationflags(*kwarg_sets: Mapping[str, int]) -> dict[str, int]:
    """OR together the ``creationflags`` of several Popen kwarg dicts."""
    flags = 0
    for kwargs in kwarg_sets:
        flags |= int(kwargs.get("creationflags", 0))
    return {"creationflags": flags} if flags else {}


def format_ide_terminal_warning(name: str) -> str:
    return (
        f"Running inside the {name} integrated terminal. If {name} crashes, reloads or "
        "updates while this run is active, the terminal stops being read and every process "
        "attached to it freezes silently (the run looks stuck with no error). Use "
        "`cyclopsctl launch` (opens its own console window) or start the run from a "
        "standalone terminal."
    )


def format_new_console_notice(pid: int, name: str | None) -> str:
    where = f"the {name} terminal" if name else "an IDE terminal"
    return (
        f"Run started in its own console window (pid {pid}) because cyclopsctl was launched "
        f"from {where}: an editor crash or reload can no longer freeze it. This terminal "
        "only waits for the run to finish; use the run window (or Ctrl+C there) to stop it."
    )


def format_detached_notice(pid: int) -> str:
    return (
        f"Detached: the run continues in its own console window (pid {pid}). "
        "Close that window or press Ctrl+C in it to stop the run."
    )


def print_operator_line(message: str) -> None:
    """Write a one-line operator message to the process console (stderr)."""
    print(message, file=sys.stderr)


__all__ = [
    "CONSOLE_MODES",
    "DEFAULT_CONSOLE_MODE",
    "IDE_ENV_VARIABLES",
    "OWN_CONSOLE_ENV",
    "detached_console_popen_kwargs",
    "format_detached_notice",
    "format_ide_terminal_warning",
    "format_new_console_notice",
    "ide_terminal_name",
    "merge_creationflags",
    "new_console_popen_kwargs",
    "own_console",
    "print_operator_line",
    "running_in_ide_terminal",
    "should_run_in_new_console",
]
