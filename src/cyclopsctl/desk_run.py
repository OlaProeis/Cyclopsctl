"""Run-side desk integration: eligibility, run id, lock, and registration."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
import _thread
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.config import CyclopsctlConfig
from cyclopsctl.state import is_transient_replace_lock, write_atomic
from cyclopsctl.tasks.lock import release_lock, task_store_lock, try_lock

logger = logging.getLogger(__name__)

_SW_SHOWMINNOACTIVE = 7

ResultOutcome = Literal[
    "completed",
    "needs_operator",
    "stopped",
    "failed",
    "host_pressure",
    "sharing_lock",
]

_OPERATOR_EXIT_CODES = frozenset({3, 4, 5, 6})
_INTERRUPT_EXIT_CODE = 130
_DEFAULT_FAILURE_EXIT_CODE = 2

ENV_NO_DESK = "CYCLOPSCTL_NO_DESK"
ENV_DESK_RUN_ID = "CYCLOPSCTL_DESK_RUN_ID"

_STOP_POLL_SECONDS = 1.0
_CTRL_CLOSE_EVENT = 2
_FAILURE_FINGERPRINT_HEX_LEN = 16
_console_handler_refs: list[object] = []


def _desk_liveness_anchor(desk_dir: Path) -> Path:
    """Path for ``try_lock``; the sidecar file is ``desk_dir/desk.lock``."""
    return desk_dir / "desk"


def _desk_spawn_popen_kwargs() -> dict[str, Any]:
    """Open a new minimized console that does not steal focus (Windows only)."""
    if sys.platform != "win32":
        return {}
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    create_new_process_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    flags = create_new_console | create_new_process_group
    startupinfo = subprocess.STARTUPINFO()
    startf = getattr(subprocess, "STARTF_USESHOWWINDOW", 0)
    startupinfo.dwFlags |= startf
    startupinfo.wShowWindow = _SW_SHOWMINNOACTIVE
    kwargs: dict[str, Any] = {"startupinfo": startupinfo}
    if flags:
        kwargs["creationflags"] = flags
    return kwargs


def ensure_desk_running(
    project_root: Path,
    desk_dir: Path,
    popen: Callable[..., subprocess.Popen[Any]] | None = None,
) -> None:
    """Start the pipeline desk in a minimized console when it is not already running."""
    if sys.platform != "win32":
        return

    anchor = _desk_liveness_anchor(desk_dir)
    if not try_lock(anchor):
        return
    release_lock(anchor)

    command = [
        sys.executable,
        "-m",
        "cyclopsctl.desk",
        "--project-root",
        str(project_root),
    ]
    spawn = popen or subprocess.Popen
    try:
        spawn(
            command,
            cwd=str(project_root),
            **_desk_spawn_popen_kwargs(),
        )
    except OSError as exc:
        logger.warning("could not start pipeline desk: %s", exc)


def is_desk_integration_on(config: CyclopsctlConfig, dry_run: bool) -> bool:
    """Return whether this process should register with the pipeline desk."""
    if sys.platform != "win32":
        return False
    if dry_run:
        return False
    if os.environ.get(ENV_NO_DESK) == "1":
        return False
    if not config.desk.auto_start:
        return False
    if ENV_DESK_RUN_ID in os.environ:
        return True
    return sys.stdin.isatty() and sys.stdout.isatty()


def generate_run_id() -> str:
    """Return a new desk run identifier (32-char hex, no dashes)."""
    return uuid.uuid4().hex


def run_lock_anchor(desk_dir: Path, run_id: str) -> Path:
    """Path passed to ``task_store_lock``; the lock file is ``<run-id>.lock`` alongside."""
    return desk_dir / "runs" / run_id


def registration_path(desk_dir: Path, run_id: str) -> Path:
    return desk_dir / "runs" / f"{run_id}.json"


def _utc_started_at() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


@contextmanager
def take_run_lock(desk_dir: Path, run_id: str) -> Iterator[None]:
    """Hold an exclusive run lock for the desk run's lifetime."""
    with task_store_lock(run_lock_anchor(desk_dir, run_id)):
        yield


def write_registration(
    desk_dir: Path,
    run_id: str,
    argv: Sequence[str],
    cwd: str,
    project_root: str,
    tag: str,
    cycles_requested: int,
    done_at_start: int,
    state_file: str | None,
    *,
    run_start_porcelain: str = "",
) -> Path:
    """Write the one-shot registration JSON for ``run_id``."""
    path = registration_path(desk_dir, run_id)
    payload: dict[str, Any] = {
        "run_id": run_id,
        "pid": os.getpid(),
        "argv": list(argv),
        "cwd": cwd,
        "project_root": project_root,
        "tag": tag,
        "cycles_requested": cycles_requested,
        "done_at_start": done_at_start,
        "state_file": state_file,
        "started_at": _utc_started_at(),
    }
    if run_start_porcelain:
        payload["run_start_porcelain"] = run_start_porcelain
    write_atomic(path, json.dumps(payload, indent=2) + "\n")
    return path


def result_path(desk_dir: Path, run_id: str) -> Path:
    return desk_dir / "results" / f"{run_id}.json"


def failure_fingerprint(error_type: str, task_id: int | None, reason: str) -> str:
    """Short stable SHA-256 prefix of ``(error_type, task_id, first_line_of_reason)``.

    Empty when all three inputs are blank so a clean result does not look like a
    repeated failure. ``task_id`` is JSON ``null`` when it is missing.
    """
    first_line = reason.splitlines()[0] if reason else ""
    if not error_type and not first_line:
        return ""
    material = json.dumps(
        [error_type, task_id, first_line],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:_FAILURE_FINGERPRINT_HEX_LEN]


def write_result_once(
    desk_dir: Path,
    run_id: str,
    outcome: ResultOutcome,
    exit_code: int,
    cycles_finished: int,
    cycles_requested: int,
    tag: str,
    task_id: int | None,
    error_type: str,
    reason: str,
    *,
    failure_class: str = "",
    failure_fingerprint: str = "",
    internal_error_bundle: str = "",
    tasks_added: int = 0,
) -> bool:
    """Write ``desk_dir/results/<run-id>.json`` once; return False if it already exists."""
    path = result_path(desk_dir, run_id)
    if path.exists():
        return False
    payload: dict[str, Any] = {
        "run_id": run_id,
        "outcome": outcome,
        "exit_code": exit_code,
        "cycles_finished": cycles_finished,
        "cycles_requested": cycles_requested,
        "tag": tag,
        "task_id": task_id,
        "error_type": error_type,
        "reason": reason,
    }
    if tasks_added > 0:
        payload["tasks_added"] = int(tasks_added)
    if failure_class or failure_fingerprint or internal_error_bundle:
        payload["failure_class"] = failure_class
        payload["failure_fingerprint"] = failure_fingerprint
    if internal_error_bundle:
        payload["internal_error_bundle"] = internal_error_bundle
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    owned_fd: int | None = fd
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            owned_fd = None
            handle.write(json.dumps(payload, indent=2) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return True
    except Exception:
        if owned_fd is not None:
            os.close(owned_fd)
        path.unlink(missing_ok=True)
        raise


def _exit_code_for_exception(exc: BaseException) -> int:
    code = getattr(exc, "exit_code", None)
    if isinstance(code, int):
        return code
    return _DEFAULT_FAILURE_EXIT_CODE


def map_run_command_result(
    exit_code: int,
    exception: BaseException | None,
) -> tuple[ResultOutcome, str, str]:
    """Map a ``_run_command`` exit to desk ``outcome``, ``error_type``, and ``reason``."""
    if exception is not None:
        if (
            type(exception).__name__ == "RunInterruptedError"
            and type(exception).__module__.startswith("cyclopsctl.")
        ):
            return "stopped", "", ""
        if getattr(exception, "is_host_pressure", False):
            return (
                "host_pressure",
                type(exception).__name__,
                str(exception),
            )
        if is_transient_replace_lock(exception):
            return (
                "sharing_lock",
                type(exception).__name__,
                str(exception),
            )
    if exit_code == _INTERRUPT_EXIT_CODE:
        return "stopped", "", ""
    if exit_code == 0:
        return "completed", "", ""
    if exit_code in _OPERATOR_EXIT_CODES:
        reason = str(exception) if exception is not None else ""
        error_type = type(exception).__name__ if exception is not None else ""
        return "needs_operator", error_type, reason
    error_type = type(exception).__name__ if exception is not None else ""
    reason = str(exception) if exception is not None else ""
    return "failed", error_type, reason


def _classify_caught(exc: Exception) -> tuple[str, str]:
    """Lazy import: ``errors`` pulls in the run loop, which desk must not load at import."""
    from cyclopsctl.errors import classify_exception

    failure_class, classified_reason = classify_exception(exc)
    return failure_class.value, classified_reason


def _project_root_from_desk_dir(desk_dir: Path) -> Path:
    """``.cyclopsctl/desk`` → project root."""
    return desk_dir.parent.parent


def _write_orchestrator_bundle(
    desk_dir: Path,
    exc: BaseException,
    *,
    tag: str,
    task_id: int | None,
) -> str:
    """Write the crash bundle and return its filename. Empty string if the write fails."""
    from cyclopsctl.failure_report import write_internal_error_bundle

    try:
        bundle = write_internal_error_bundle(
            _project_root_from_desk_dir(desk_dir),
            exc,
            tag=tag,
            task_id="" if task_id is None else str(task_id),
        )
    except Exception:
        logger.exception("could not write internal error bundle")
        return ""
    return bundle.name


def _internal_error_reason(exc: BaseException, bundle_name: str) -> str:
    return (
        f"internal error ({type(exc).__name__}); see .cyclopsctl/logs/{bundle_name}"
    )


@dataclass
class RunOutcomeReport:
    """Mutable carrier populated by ``_execute_loaded_run`` for ``run_with_result``.

    Lets CLI handlers return integer exit codes while still passing the caught
    exception, completed cycle count, active task id, reason, or already-written
    internal-error bundle filename to desk result emission.
    """

    exception: BaseException | None = None
    cycles_finished: int | None = None
    cycles_requested: int | None = None
    tasks_added: int = 0
    task_id: int | None = None
    internal_error_bundle: str = ""
    reason: str = ""


def _failure_fields(
    desk_dir: Path,
    outcome: ResultOutcome,
    error_type: str,
    reason: str,
    task_id: int | None,
    tag: str,
    caught: BaseException | None,
    *,
    existing_bundle: str = "",
) -> tuple[str, str, str, str]:
    """Return ``(reason, failure_class, failure_fingerprint, bundle_filename)``.

    ``sharing_lock`` and ``stopped`` stay on the outcome and are not passed to
    ``classify_exception``. The fingerprint uses the pre-bundle reason so a
    timestamped crash-log name does not change it.
    """
    failure_class = ""
    bundle_name = ""
    fingerprint_reason = reason
    if outcome == "host_pressure":
        failure_class = "infra_transient"
    elif outcome in ("sharing_lock", "stopped", "completed"):
        failure_class = ""
    elif isinstance(caught, Exception):
        failure_class, classified_reason = _classify_caught(caught)
        if not fingerprint_reason:
            fingerprint_reason = classified_reason
        if failure_class == "orchestrator_internal":
            bundle_name = existing_bundle or _write_orchestrator_bundle(
                desk_dir,
                caught,
                tag=tag,
                task_id=task_id,
            )
            if bundle_name:
                reason = _internal_error_reason(caught, bundle_name)
    elif outcome == "needs_operator":
        failure_class = "operator_required"
    fingerprint = failure_fingerprint(error_type, task_id, fingerprint_reason)
    return reason, failure_class, fingerprint, bundle_name


def run_with_result(
    desk_dir: Path | None,
    run_id: str | None,
    fn: Callable[..., int],
    **kwargs: object,
) -> int:
    """Run ``fn`` and write a one-shot desk result when ``desk_dir`` and ``run_id`` are set."""
    if desk_dir is None or run_id is None:
        return fn(**kwargs)

    cycles_finished = int(kwargs.pop("cycles_finished", 0))
    cycles_requested = int(kwargs.pop("cycles_requested", 0))
    tag = str(kwargs.pop("tag", ""))
    task_id_raw = kwargs.pop("task_id", None)
    task_id = int(task_id_raw) if task_id_raw is not None else None
    raw_report = kwargs.get("outcome_report")
    report = raw_report if isinstance(raw_report, RunOutcomeReport) else None

    exit_code = 0
    caught: BaseException | None = None
    try:
        exit_code = fn(**kwargs)
    except BaseException as exc:
        logger.exception("cyclopsctl run ended with an exception")
        caught = exc
        exit_code = _exit_code_for_exception(exc)

    tasks_added = 0
    if report is not None:
        if caught is None and report.exception is not None:
            caught = report.exception
        if report.cycles_finished is not None:
            cycles_finished = int(report.cycles_finished)
        if report.cycles_requested is not None:
            cycles_requested = int(report.cycles_requested)
        if report.tasks_added > 0:
            tasks_added = int(report.tasks_added)
        if report.task_id is not None:
            task_id = int(report.task_id)

    outcome, error_type, reason = map_run_command_result(exit_code, caught)
    if not reason and report is not None and report.reason:
        reason = report.reason
    reason, failure_class, fingerprint, bundle_name = _failure_fields(
        desk_dir,
        outcome,
        error_type,
        reason,
        task_id,
        tag,
        caught,
        existing_bundle=report.internal_error_bundle if report is not None else "",
    )
    write_result_once(
        desk_dir,
        run_id,
        outcome,
        exit_code,
        cycles_finished,
        cycles_requested,
        tag,
        task_id,
        error_type,
        reason,
        failure_class=failure_class,
        failure_fingerprint=fingerprint,
        internal_error_bundle=bundle_name,
        tasks_added=tasks_added,
    )
    return exit_code


def stop_request_path(desk_dir: Path, run_id: str) -> Path:
    """Path the desk writes to ask this run to stop."""
    return desk_dir / "stop" / run_id


def start_stop_watcher(
    desk_dir: Path,
    run_id: str,
    interrupt_fn: Callable[[], None] | None = None,
) -> threading.Thread:
    """Poll ``desk_dir/stop/<run-id>`` once a second and deliver one interrupt."""
    path = stop_request_path(desk_dir, run_id)

    def _watch() -> None:
        while True:
            if path.is_file():
                if interrupt_fn is not None:
                    interrupt_fn()
                else:
                    _thread.interrupt_main(signal.SIGINT)
                return
            time.sleep(_STOP_POLL_SECONDS)

    thread = threading.Thread(
        target=_watch,
        name=f"cyclopsctl-desk-stop-{run_id}",
        daemon=True,
    )
    thread.start()
    return thread


def install_console_close_handler(desk_dir: Path, run_id: str) -> None:
    """On Windows, write a one-shot ``stopped`` result when the console is closed."""
    if sys.platform != "win32":
        return

    import ctypes
    from ctypes import wintypes

    def _on_console_ctrl(ctrl_type: int) -> bool:
        if int(ctrl_type) == _CTRL_CLOSE_EVENT:
            write_result_once(
                desk_dir,
                run_id,
                "stopped",
                _INTERRUPT_EXIT_CODE,
                0,
                0,
                "",
                None,
                "",
                "",
            )
            return True
        return False

    handler_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)
    callback = handler_type(_on_console_ctrl)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(callback, True)
    _console_handler_refs.append(callback)


__all__ = [
    "ENV_DESK_RUN_ID",
    "ENV_NO_DESK",
    "ResultOutcome",
    "RunOutcomeReport",
    "ensure_desk_running",
    "failure_fingerprint",
    "generate_run_id",
    "is_desk_integration_on",
    "map_run_command_result",
    "registration_path",
    "result_path",
    "run_lock_anchor",
    "install_console_close_handler",
    "run_with_result",
    "start_stop_watcher",
    "stop_request_path",
    "take_run_lock",
    "write_registration",
    "write_result_once",
]