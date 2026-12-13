"""Stdlib subprocess helpers with explicit UTF-8 text decoding."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from typing import Any


def _coerce_text_completed(
    completed: subprocess.CompletedProcess[str],
) -> subprocess.CompletedProcess[str]:
    stdout = "" if completed.stdout is None else completed.stdout
    stderr = "" if completed.stderr is None else completed.stderr
    if stdout is completed.stdout and stderr is completed.stderr:
        return completed
    return subprocess.CompletedProcess(
        completed.args,
        completed.returncode,
        stdout,
        stderr,
    )


def _coerce_bytes_completed(
    completed: subprocess.CompletedProcess[bytes],
) -> subprocess.CompletedProcess[bytes]:
    stdout = b"" if completed.stdout is None else completed.stdout
    stderr = b"" if completed.stderr is None else completed.stderr
    if stdout is completed.stdout and stderr is completed.stderr:
        return completed
    return subprocess.CompletedProcess(
        completed.args,
        completed.returncode,
        stdout,
        stderr,
    )


def run_text(
    args: Sequence[str] | str,
    *,
    cwd: str | None = None,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
    creationflags: int | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess and decode stdout/stderr as UTF-8 with replacement."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "check": False,
    }
    if cwd is not None:
        kwargs["cwd"] = cwd
    if timeout is not None:
        kwargs["timeout"] = timeout
    if env is not None:
        kwargs["env"] = dict(env)
    if input_text is not None:
        kwargs["input"] = input_text
    if creationflags is not None:
        kwargs["creationflags"] = creationflags

    completed = subprocess.run(args, **kwargs)
    return _coerce_text_completed(completed)


def run_bytes(
    args: Sequence[str] | str,
    *,
    cwd: str | None = None,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
    creationflags: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a subprocess and return raw stdout/stderr bytes."""
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": False,
        "check": False,
    }
    if cwd is not None:
        kwargs["cwd"] = cwd
    if timeout is not None:
        kwargs["timeout"] = timeout
    if env is not None:
        kwargs["env"] = dict(env)
    if input_bytes is not None:
        kwargs["input"] = input_bytes
    if creationflags is not None:
        kwargs["creationflags"] = creationflags

    completed = subprocess.run(args, **kwargs)
    return _coerce_bytes_completed(completed)