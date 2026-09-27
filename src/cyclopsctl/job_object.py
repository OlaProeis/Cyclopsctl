"""Windows Job Object: hard memory ceiling + deterministic tree kill.

Environment caps (``resources.py``) are cooperative; a tool that ignores
``CARGO_BUILD_JOBS`` or a runaway linker can still exhaust RAM. On Windows a
Job Object gives a real ceiling: the bridge process is assigned to a job with
``JOB_OBJECT_LIMIT_JOB_MEMORY`` so the *whole* tree (bridge → agent → shell →
cargo/node/pytest) shares one committed-memory budget, and
``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` kills every member when the handle
closes — replacing best-effort ``taskkill /T``.

Nothing here runs on non-Windows platforms; ``assign_memory_capped_job``
returns ``None`` and callers fall back to env caps only.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# winnt.h
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001


def is_supported() -> bool:
    return sys.platform == "win32"


if sys.platform == "win32":  # pragma: no cover - exercised only on Windows CI
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _kernel32.SetInformationJobObject.restype = wintypes.BOOL
    _kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.TerminateJobObject.restype = wintypes.BOOL
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


@dataclass(eq=False)
class JobHandle:
    """Owns a Windows job object handle; closing it kills all members."""

    handle: int
    max_memory_bytes: int
    _closed: bool = False

    def terminate(self, exit_code: int = 1) -> None:
        """Kill every process in the job immediately (idempotent)."""
        if self._closed or not is_supported():
            return
        try:
            _kernel32.TerminateJobObject(self.handle, exit_code)
        except Exception:  # pragma: no cover - defensive
            logger.debug("TerminateJobObject failed", exc_info=True)

    def close(self) -> None:
        """Release the handle. With KILL_ON_JOB_CLOSE this ends the tree."""
        if self._closed:
            return
        self._closed = True
        if not is_supported():
            return
        try:
            _kernel32.CloseHandle(self.handle)
        except Exception:  # pragma: no cover - defensive
            logger.debug("CloseHandle(job) failed", exc_info=True)


def assign_memory_capped_job(
    pid: int,
    max_memory_bytes: int,
    *,
    max_process_memory_bytes: int | None = None,
) -> JobHandle | None:
    """Put ``pid`` (and all its future children) in a job capped at ``max_memory_bytes``.

    ``max_process_memory_bytes`` additionally caps any single member so one
    runaway linker or test binary is killed before it starves the tree.

    Returns ``None`` (after logging) when unsupported or when any Win32 call
    fails, so callers degrade to environment caps only. Nested jobs are
    supported from Windows 8 on, so this works even when cyclopsctl itself
    runs inside another job (IDE terminals, CI runners).
    """
    if not is_supported():
        return None
    if max_memory_bytes <= 0:
        return None

    job = _kernel32.CreateJobObjectW(None, None)
    if not job:
        logger.warning("CreateJobObject failed (error %s); memory cap not applied", ctypes.get_last_error())
        return None

    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    flags = JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    info.JobMemoryLimit = max_memory_bytes
    if max_process_memory_bytes is not None and 0 < max_process_memory_bytes <= max_memory_bytes:
        flags |= JOB_OBJECT_LIMIT_PROCESS_MEMORY
        info.ProcessMemoryLimit = max_process_memory_bytes
    info.BasicLimitInformation.LimitFlags = flags
    ok = _kernel32.SetInformationJobObject(
        job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
    )
    if not ok:
        logger.warning(
            "SetInformationJobObject failed (error %s); memory cap not applied",
            ctypes.get_last_error(),
        )
        _kernel32.CloseHandle(job)
        return None

    process = _kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
    if not process:
        logger.warning(
            "OpenProcess(%s) failed (error %s); memory cap not applied", pid, ctypes.get_last_error()
        )
        _kernel32.CloseHandle(job)
        return None
    try:
        assigned = _kernel32.AssignProcessToJobObject(job, process)
    finally:
        _kernel32.CloseHandle(process)
    if not assigned:
        logger.warning(
            "AssignProcessToJobObject(%s) failed (error %s); memory cap not applied",
            pid,
            ctypes.get_last_error(),
        )
        _kernel32.CloseHandle(job)
        return None

    logger.info(
        "Assigned pid %s to a job object capped at %.1f GB (per process %s)",
        pid,
        max_memory_bytes / (1024**3),
        "off"
        if max_process_memory_bytes is None
        else f"{max_process_memory_bytes / (1024**3):.1f} GB",
    )
    return JobHandle(handle=job, max_memory_bytes=max_memory_bytes)


__all__ = ["JobHandle", "assign_memory_capped_job", "is_supported"]
