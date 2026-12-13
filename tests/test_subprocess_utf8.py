"""Tests for subprocess_util UTF-8 and bytes helpers."""

from __future__ import annotations

import sys

from cyclopsctl.subprocess_util import run_bytes, run_text

_UTF8_SAMPLE = "…—•→"


def test_run_text_decodes_utf8_punctuation() -> None:
    # Child must write UTF-8 bytes; ``print`` uses the Windows console encoding.
    payload = _UTF8_SAMPLE.encode("utf-8")
    completed = run_text(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(" + repr(payload) + ")",
        ],
    )
    assert completed.returncode == 0
    assert completed.stdout == _UTF8_SAMPLE
    assert isinstance(completed.stdout, str)


def test_run_text_stdout_stderr_never_none() -> None:
    completed = run_text([sys.executable, "-c", "pass"])
    assert completed.stdout is not None
    assert completed.stderr is not None
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_run_text_replaces_invalid_utf8_in_child_output() -> None:
    completed = run_text(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'ok\\xff\\xfe'); sys.stdout.buffer.flush()",
        ],
    )
    assert completed.returncode == 0
    assert completed.stdout.startswith("ok")
    assert "\ufffd" in completed.stdout


def test_run_bytes_returns_raw_bytes() -> None:
    payload = _UTF8_SAMPLE.encode("utf-8")
    completed = run_bytes(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(" + repr(payload) + ")",
        ],
    )
    assert completed.returncode == 0
    assert completed.stdout == payload
    assert isinstance(completed.stdout, bytes)


def test_run_bytes_preserves_non_utf8_sequences() -> None:
    raw = b"prefix\xff\xfepostfix"
    completed = run_bytes(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(" + repr(raw) + ")",
        ],
    )
    assert completed.returncode == 0
    assert completed.stdout == raw
    assert b"\xff" in completed.stdout


def test_run_bytes_stdout_stderr_never_none() -> None:
    completed = run_bytes([sys.executable, "-c", "pass"])
    assert completed.stdout is not None
    assert completed.stderr is not None
    assert completed.stdout == b""
    assert completed.stderr == b""


def test_run_text_with_input_text() -> None:
    completed = run_text(
        [sys.executable, "-c", "import sys; print(sys.stdin.read(), end='')"],
        input_text=_UTF8_SAMPLE,
    )
    assert completed.returncode == 0
    assert completed.stdout == _UTF8_SAMPLE


def test_run_bytes_with_input_bytes() -> None:
    payload = b"stdin \xff bytes"
    completed = run_bytes(
        [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
        input_bytes=payload,
    )
    assert completed.returncode == 0
    assert completed.stdout == payload