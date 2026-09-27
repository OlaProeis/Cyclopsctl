"""Process-tree enumeration and descendant kill.

When the ``cursor-sdk-bridge`` dies on its own (OOM, killed by an agent
command), ``taskkill /T`` on its pid is a no-op — the pid is gone — and every
descendant (cursor-agent, shells, cargo/rustc/link.exe, node) is orphaned and
keeps consuming memory. Both Windows and POSIX keep the *parent pid* of an
orphan pointing at the dead process, so the tree can still be reconstructed
from a process snapshot and killed, as long as it happens before pid reuse.

Dependency-free: Toolhelp32 via ``ctypes`` on Windows, ``ps`` elsewhere.
"""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import subprocess
import sys
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    parent_pid: int
    name: str


if sys.platform == "win32":  # pragma: no cover - exercised only on Windows
    from ctypes import wintypes

    _TH32CS_SNAPPROCESS = 0x00000002
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    _PROCESS_TERMINATE = 0x0001
    _MAX_PATH = 260

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * _MAX_PATH),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.TerminateProcess.restype = wintypes.BOOL
    _kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _snapshot_windows() -> list[ProcessInfo]:
        handle = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if handle == _INVALID_HANDLE_VALUE or not handle:
            logger.debug("CreateToolhelp32Snapshot failed (error %s)", ctypes.get_last_error())
            return []
        entries: list[ProcessInfo] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(handle, ctypes.byref(entry))
            while ok:
                entries.append(
                    ProcessInfo(
                        pid=int(entry.th32ProcessID),
                        parent_pid=int(entry.th32ParentProcessID),
                        name=str(entry.szExeFile),
                    )
                )
                ok = _kernel32.Process32NextW(handle, ctypes.byref(entry))
        finally:
            _kernel32.CloseHandle(handle)
        return entries

    def _terminate_windows(pid: int) -> bool:
        process = _kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
        if not process:
            return False
        try:
            return bool(_kernel32.TerminateProcess(process, 1))
        finally:
            _kernel32.CloseHandle(process)

else:  # pragma: no cover - platform specific

    def _snapshot_windows() -> list[ProcessInfo]:
        return []

    def _terminate_windows(pid: int) -> bool:
        return False


def _snapshot_posix() -> list[ProcessInfo]:
    try:
        completed = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,comm="],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return []
    entries: list[ProcessInfo] = []
    for line in completed.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        entries.append(ProcessInfo(pid=pid, parent_pid=ppid, name=parts[2] if len(parts) > 2 else ""))
    return entries


def snapshot_processes() -> list[ProcessInfo]:
    """All processes on the host (empty list when enumeration fails)."""
    if sys.platform == "win32":
        return _snapshot_windows()
    return _snapshot_posix()


def descendant_pids(
    root_pid: int,
    processes: list[ProcessInfo] | None = None,
) -> list[ProcessInfo]:
    """Transitive children of ``root_pid`` (excluding the root), deepest last.

    Works even when ``root_pid`` has already exited: orphans keep the stale
    parent pid until they exit themselves.
    """
    entries = processes if processes is not None else snapshot_processes()
    children: dict[int, list[ProcessInfo]] = {}
    for info in entries:
        children.setdefault(info.parent_pid, []).append(info)
    result: list[ProcessInfo] = []
    frontier = [root_pid]
    seen = {root_pid}
    while frontier:
        current = frontier.pop(0)
        for child in children.get(current, ()):
            if child.pid in seen or child.pid == os.getpid():
                continue
            seen.add(child.pid)
            result.append(child)
            frontier.append(child.pid)
    return result


def _terminate_pid(pid: int) -> bool:
    if sys.platform == "win32":
        return _terminate_windows(pid)
    try:
        os.kill(pid, signal.SIGKILL)
        return True
    except (OSError, ProcessLookupError):
        return False


def kill_descendants(root_pid: int) -> list[ProcessInfo]:
    """Kill every transitive child of ``root_pid``; return what was signalled.

    Children are killed before their parents so a shell cannot respawn a
    build step in the window between the two kills. Never raises.
    """
    try:
        targets = descendant_pids(root_pid)
    except Exception:
        logger.debug("Process snapshot failed for pid %s", root_pid, exc_info=True)
        return []
    killed: list[ProcessInfo] = []
    for info in reversed(targets):
        try:
            if _terminate_pid(info.pid):
                killed.append(info)
        except Exception:
            logger.debug("Terminate failed for pid %s", info.pid, exc_info=True)
    if killed:
        logger.warning(
            "Killed %d orphaned process(es) under pid %s: %s",
            len(killed),
            root_pid,
            ", ".join(f"{p.name or '?'}({p.pid})" for p in killed[:12])
            + (" …" if len(killed) > 12 else ""),
        )
    return killed


def format_process_names(processes: list[ProcessInfo], *, limit: int = 8) -> str:
    """``cargo.exe(3), link.exe(2)`` style summary for logs."""
    counts: dict[str, int] = {}
    for info in processes:
        counts[info.name or "?"] = counts.get(info.name or "?", 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    parts = [f"{name}({count})" for name, count in ordered[:limit]]
    if len(ordered) > limit:
        parts.append("…")
    return ", ".join(parts)


__all__ = [
    "ProcessInfo",
    "descendant_pids",
    "format_process_names",
    "kill_descendants",
    "snapshot_processes",
]
