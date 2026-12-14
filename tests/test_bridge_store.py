"""Tests for reading run error codes from the bridge's local agent store."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from cyclopsctl import bridge_store
from cyclopsctl.bridge_store import (
    configure_bridge_state_root,
    is_backend_rejection_code,
    is_provider_content_refusal_code,
    lookup_run_error_code,
)

AUTH_ERROR = "Authentication error If you are logged in, try logging out and back in."


def _make_index_db(path: Path, rows: list[tuple[str, str, str | None]]) -> Path:
    """Create a minimal ``index.db`` with the bridge's ``runs`` table shape."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE runs (run_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, "
        "turn_number INTEGER NOT NULL, status TEXT NOT NULL, error_code TEXT, "
        "result TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    for run_id, status, code in rows:
        con.execute(
            "INSERT INTO runs VALUES (?, 'agent-1', 1, ?, ?, NULL, 't', 't')",
            (run_id, status, code),
        )
    con.commit()
    con.close()
    return path


@pytest.fixture(autouse=True)
def _reset_state_root():
    configure_bridge_state_root(None)
    yield
    configure_bridge_state_root(None)


def test_lookup_reads_error_code_from_configured_state_root(tmp_path: Path):
    state_root = tmp_path / "state"
    _make_index_db(
        state_root / "index.db",
        [("run-ok", "FINISHED", None), ("run-bad", "ERROR", AUTH_ERROR)],
    )
    configure_bridge_state_root(state_root)
    assert lookup_run_error_code("run-bad", home=tmp_path / "nohome") == AUTH_ERROR
    assert lookup_run_error_code("run-ok", home=tmp_path / "nohome") is None
    assert lookup_run_error_code("run-missing", home=tmp_path / "nohome") is None
    assert lookup_run_error_code(None) is None


def test_lookup_falls_back_to_home_agent_stores(tmp_path: Path):
    home = tmp_path / "home"
    _make_index_db(
        home / ".cursor" / "projects" / "g-proj" / "sdk-agent-store" / "abc" / "index.db",
        [("run-x", "ERROR", "[resource_exhausted] Error")],
    )
    assert lookup_run_error_code("run-x", home=home) == "[resource_exhausted] Error"


def test_lookup_survives_missing_or_broken_store(tmp_path: Path):
    configure_bridge_state_root(tmp_path / "does-not-exist")
    assert lookup_run_error_code("run-x", home=tmp_path / "nohome") is None
    broken = tmp_path / "broken" / "index.db"
    broken.parent.mkdir()
    broken.write_text("not a database", encoding="utf-8")
    configure_bridge_state_root(broken.parent)
    assert lookup_run_error_code("run-x", home=tmp_path / "nohome") is None
    # Wrong schema (no runs table) is also just "unknown".
    other = tmp_path / "other" / "index.db"
    other.parent.mkdir()
    con = sqlite3.connect(other)
    con.execute("CREATE TABLE unrelated (x TEXT)")
    con.commit()
    con.close()
    configure_bridge_state_root(other.parent)
    assert lookup_run_error_code("run-x", home=tmp_path / "nohome") is None


def test_lookup_never_writes_to_the_store(tmp_path: Path):
    index_db = _make_index_db(tmp_path / "s" / "index.db", [("run-1", "ERROR", "x")])
    before = index_db.read_bytes()
    assert lookup_run_error_code("run-1", state_root=tmp_path / "s", home=tmp_path / "nohome") == "x"
    assert index_db.read_bytes() == before


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (AUTH_ERROR, True),
        ("[resource_exhausted] Error", True),
        ("UNAUTHENTICATED: token expired", True),
        ("Connection stalled", False),  # mid-run transport drop: continue, don't resend
        ("[internal] Stream closed with error code NGHTTP2_INTERNAL_ERROR", False),
        ("WritableIterable is closed", False),
        ("", False),
        (None, False),
    ],
)
def test_is_backend_rejection_code(code: str | None, expected: bool):
    assert is_backend_rejection_code(code) is expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (
            "Unauthorized request. The provider refused to serve this request based on the content",
            True,
        ),
        ("content policy", True),
        ("blocked by safety", True),
        ("CONTENT FILTER triggered", True),
        (AUTH_ERROR, False),
        ("Connection stalled", False),
        ("[internal] Stream closed with error code NGHTTP2_INTERNAL_ERROR", False),
        ("", False),
        (None, False),
    ],
)
def test_is_provider_content_refusal_code(code: str | None, expected: bool):
    assert is_provider_content_refusal_code(code) is expected


def test_state_root_is_configured_from_bridge_discovery(monkeypatch, tmp_path: Path):
    """The bridge's discovery line carries ``stateRoot``; the bootstrap records it."""
    from cyclopsctl import sdk_bridge
    from tests.test_sdk_bridge import READY_LINE, _FakeProcess

    import cursor_sdk._client
    import cursor_sdk._connect

    ready = READY_LINE.replace('"stateRoot":"/tmp/state"', f'"stateRoot":"{tmp_path.as_posix()}"')
    monkeypatch.setattr(sdk_bridge, "_terminate_process", lambda _p: None)
    monkeypatch.setattr(cursor_sdk._connect, "post_bridge_shutdown", lambda *a, **k: None)
    monkeypatch.setattr(cursor_sdk._client, "close_default_client", lambda: None)
    bridge = sdk_bridge.launch_bridge_for_windows(
        tmp_path,
        resolve_bridge_path=lambda: "bridge.exe",
        popen=lambda *a, **k: _FakeProcess(stderr_text=ready),
        install_client=lambda **_k: object(),
    )
    try:
        assert bridge_store.bridge_state_root() == tmp_path
    finally:
        bridge.close()
