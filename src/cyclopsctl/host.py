"""Host machine detection: physical memory, available memory, CPU count.

Resource defaults (``resources.py``) and the retry loop (``loop.py``) need
to know what the machine can actually take. Everything here is best-effort
and dependency-free: on failure the functions return ``None`` and callers
fall back to CPU-only heuristics.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from cyclopsctl.logging import CycleLogger

SleepFn = Callable[[float], None]

# Retry after a bridge death waits until this much of physical RAM is free
# again (the orphaned build tree has been killed and its pages reclaimed).
MEMORY_HEADROOM_MIN_FRACTION = 0.25
MEMORY_HEADROOM_MAX_WAIT_SECONDS = 300.0
MEMORY_HEADROOM_POLL_SECONDS = 5.0

logger = logging.getLogger(__name__)

GiB = 1024**3


@dataclass(frozen=True)
class MemoryStatus:
    """Snapshot of host memory in bytes."""

    total: int
    available: int

    @property
    def available_fraction(self) -> float:
        if self.total <= 0:
            return 0.0
        return self.available / self.total

    @property
    def total_gb(self) -> float:
        return self.total / GiB

    @property
    def available_gb(self) -> float:
        return self.available / GiB


if sys.platform == "win32":  # pragma: no cover - exercised only on Windows

    class _MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    def _memory_status_windows() -> MemoryStatus | None:
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            logger.debug("GlobalMemoryStatusEx failed (error %s)", ctypes.get_last_error())
            return None
        return MemoryStatus(total=int(status.ullTotalPhys), available=int(status.ullAvailPhys))

else:  # pragma: no cover - platform specific

    def _memory_status_windows() -> MemoryStatus | None:
        return None


def _memory_status_linux() -> MemoryStatus | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            fields: dict[str, int] = {}
            for line in handle:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts:
                    fields[key.strip()] = int(parts[0]) * 1024
    except (OSError, ValueError):
        return None
    total = fields.get("MemTotal")
    available = fields.get("MemAvailable", fields.get("MemFree"))
    if total is None or available is None:
        return None
    return MemoryStatus(total=total, available=available)


def _memory_status_sysconf() -> MemoryStatus | None:
    """Total from ``sysconf``; available unknown (reported as total)."""
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        pages = os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        return None
    if page <= 0 or pages <= 0:
        return None
    total = int(page) * int(pages)
    return MemoryStatus(total=total, available=total)


def memory_status() -> MemoryStatus | None:
    """Current host memory, or ``None`` when it cannot be determined."""
    if sys.platform == "win32":
        return _memory_status_windows()
    if sys.platform.startswith("linux"):
        status = _memory_status_linux()
        if status is not None:
            return status
    return _memory_status_sysconf()


def total_memory_bytes() -> int | None:
    status = memory_status()
    return status.total if status is not None else None


def available_memory_bytes() -> int | None:
    """Free-for-use memory now; ``None`` when unknown (never assume pressure)."""
    if sys.platform == "win32" or sys.platform.startswith("linux"):
        status = memory_status()
        return status.available if status is not None else None
    return None


def logical_cpus() -> int:
    return os.cpu_count() or 2


def format_host_summary() -> str:
    """One-line ``<cpus> CPUs / <ram> GB RAM`` for logs and the launch overview."""
    cpus = logical_cpus()
    status = memory_status()
    if status is None:
        return f"{cpus} CPUs / RAM unknown"
    return f"{cpus} CPUs / {status.total_gb:.0f} GB RAM ({status.available_gb:.0f} GB free)"


def wait_for_memory_headroom(
    *,
    log: CycleLogger,
    cycle_number: int,
    sleep_fn: SleepFn,
    min_fraction: float = MEMORY_HEADROOM_MIN_FRACTION,
    max_wait_seconds: float = MEMORY_HEADROOM_MAX_WAIT_SECONDS,
    poll_seconds: float = MEMORY_HEADROOM_POLL_SECONDS,
) -> bool:
    """Block until free RAM is above ``min_fraction`` or the wait times out.

    Returns ``True`` when headroom was reached (or cannot be measured, in which
    case pressure is never assumed) and ``False`` on timeout.
    """
    waited = 0.0
    while True:
        status = memory_status()
        if status is None:
            return True
        if status.available_fraction >= min_fraction:
            if waited > 0:
                log.log_warning(
                    "Memory headroom recovered; resuming retry",
                    cycle_number=cycle_number,
                    available_gb=round(status.available_gb, 1),
                    waited_seconds=int(waited),
                )
            return True
        if waited >= max_wait_seconds:
            log.log_warning(
                "Memory headroom did not recover within the wait budget",
                cycle_number=cycle_number,
                available_gb=round(status.available_gb, 1),
                total_gb=round(status.total_gb, 1),
                waited_seconds=int(waited),
            )
            return False
        if waited == 0:
            log.log_warning(
                "Host is low on memory after the agent run dropped; waiting for "
                "headroom before retrying",
                cycle_number=cycle_number,
                available_gb=round(status.available_gb, 1),
                total_gb=round(status.total_gb, 1),
                min_free_fraction=min_fraction,
            )
        sleep_fn(poll_seconds)
        waited += poll_seconds


__all__ = [
    "GiB",
    "MemoryStatus",
    "MEMORY_HEADROOM_MAX_WAIT_SECONDS",
    "MEMORY_HEADROOM_MIN_FRACTION",
    "MEMORY_HEADROOM_POLL_SECONDS",
    "SleepFn",
    "available_memory_bytes",
    "format_host_summary",
    "logical_cpus",
    "memory_status",
    "total_memory_bytes",
    "wait_for_memory_headroom",
]
