"""Tests for subprocess_util UTF-8 and bytes helpers."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

from cyclopsctl.subprocess_util import run_bytes, run_text

_PACKAGE_SRC = Path(__file__).resolve().parents[1] / "src" / "cyclopsctl"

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


def _subprocess_run_calls_with_text_mode_no_encoding(
    path: Path,
) -> list[tuple[int, str]]:
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return []

    violations: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (
            isinstance(func, ast.Attribute)
            and func.attr == "run"
            and isinstance(func.value, ast.Name)
            and func.value.id == "subprocess"
        ):
            continue

        text_mode = False
        has_encoding = False
        for keyword in node.keywords:
            if keyword.arg in ("text", "universal_newlines") and isinstance(
                keyword.value, ast.Constant
            ):
                if keyword.value.value is True:
                    text_mode = True
            if keyword.arg == "encoding":
                has_encoding = True

        if text_mode and not has_encoding:
            violations.append((node.lineno, "subprocess.run(..., text=True) missing encoding="))

    return violations


def test_subprocess_run_text_mode_requires_utf8_encoding() -> None:
    """Every direct ``subprocess.run`` text decode must set ``encoding=``."""
    all_violations: list[str] = []
    for py_file in sorted(_PACKAGE_SRC.rglob("*.py")):
        for lineno, message in _subprocess_run_calls_with_text_mode_no_encoding(py_file):
            rel = py_file.relative_to(_PACKAGE_SRC.parent.parent)
            all_violations.append(f"{rel}:{lineno}: {message}")

    assert not all_violations, "UTF-8 subprocess violations:\n" + "\n".join(all_violations)