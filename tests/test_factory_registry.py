"""Tests for factory registry self-filter and fingerprint helpers."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from cyclopsctl.factory.github import Snapshot, SnapshotItem

from cyclopsctl.factory.registry import (
    RegistryError,
    apply_snapshot,
    fingerprint,
    load_registry,
    self_ignore_reason,
    update_registry,
)
from cyclopsctl.state import RegistryBusy, lock_path_for, release_lock, try_lock

_LOGIN = "factory-bot"


def _issue(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "kind": "issue",
        "number": 1,
        "title": "Hello",
        "body": "",
        "author": "someone",
        "labels": [],
        "headRefName": None,
        "baseRefName": None,
        "isDraft": False,
    }
    base.update(overrides)
    return base


def _pull(**overrides: object) -> dict[str, object]:
    base = _issue()
    base.update({"kind": "pull", "headRefName": "main", "baseRefName": "master"})
    base.update(overrides)
    return base


def test_self_ignore_author_matches_ignore_authors_list() -> None:
    item = _issue(author="bot-account")
    assert (
        self_ignore_reason(item, _LOGIN, ["bot-account"], ignore_self=True) == "author"
    )


def test_self_ignore_author_matches_login_when_ignore_self_true() -> None:
    item = _issue(author=_LOGIN)
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=True) == "author"


def test_self_ignore_author_skips_login_when_ignore_self_false() -> None:
    item = _issue(author=_LOGIN)
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) is None


def test_self_ignore_branch_on_pull_even_when_ignore_self_false() -> None:
    item = _pull(author=_LOGIN, headRefName="factory/12-fix")
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) == "branch"


def test_self_ignore_label_cyclopsctl_factory() -> None:
    item = _issue(labels=["bug", "cyclopsctl-factory"])
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) == "label"


def test_self_ignore_body_job_line_full_line() -> None:
    item = _issue(body="Cyclopsctl-Factory-Job: 12\n")
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) == "body"


def test_self_ignore_body_mid_sentence_does_not_match() -> None:
    item = _issue(body="see Cyclopsctl-Factory-Job: 12 for details")
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) is None


def test_fingerprint_changes_when_title_changes() -> None:
    a = _issue(title="A")
    b = _issue(title="B")
    assert fingerprint(a) != fingerprint(b)


def test_fingerprint_stable_when_untracked_key_changes() -> None:
    a = _issue(number=1, url="https://example/1")
    b = _issue(number=99, url="https://example/99")
    assert fingerprint(a) == fingerprint(b)


def test_self_ignore_login_authored_issue_returns_none_without_other_rules() -> None:
    item = _issue(author=_LOGIN)
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) is None


def test_self_ignore_works_on_snapshot_item_dataclass() -> None:
    item = SnapshotItem(
        kind="issue",
        number=7,
        title="t",
        url="u",
        body="Cyclopsctl-Factory-Job: 3",
        bodyTruncated=False,
        author="x",
        labels=[],
        createdAt="",
        updatedAt="",
        headRefName=None,
        baseRefName=None,
        isDraft=False,
    )
    assert self_ignore_reason(item, _LOGIN, [], ignore_self=False) == "body"
    assert isinstance(fingerprint(item), str) and len(fingerprint(item)) == 64


_NOW = "2026-12-01T12:00:00Z"
_LATER = "2026-12-01T13:00:00Z"


def _snapshot_item(**overrides: object) -> SnapshotItem:
    raw = _issue(**overrides)
    kind = str(raw["kind"])
    return SnapshotItem(
        kind=kind,
        number=int(raw["number"]),  # type: ignore[arg-type]
        title=str(raw.get("title", "")),
        url=str(raw.get("url", "")),
        body=str(raw.get("body", "")),
        bodyTruncated=bool(raw.get("bodyTruncated", False)),
        author=str(raw.get("author", "")),
        labels=list(raw.get("labels", [])),  # type: ignore[arg-type]
        createdAt=str(raw.get("createdAt", "")),
        updatedAt=str(raw.get("updatedAt", "")),
        headRefName=raw.get("headRefName") if kind == "pull" else None,  # type: ignore[arg-type]
        baseRefName=raw.get("baseRefName") if kind == "pull" else None,  # type: ignore[arg-type]
        isDraft=bool(raw.get("isDraft", False)) if kind == "pull" else False,
    )


def _snapshot(
    *,
    issues: list[SnapshotItem] | None = None,
    pulls: list[SnapshotItem] | None = None,
    issues_fetched: bool = True,
    pulls_fetched: bool = True,
    issues_truncated: bool = False,
    pulls_truncated: bool = False,
) -> Snapshot:
    return Snapshot(
        issues=list(issues or []),
        pulls=list(pulls or []),
        issues_fetched=issues_fetched,
        pulls_fetched=pulls_fetched,
        issues_truncated=issues_truncated,
        pulls_truncated=pulls_truncated,
    )


def test_apply_snapshot_baseline_null_registry() -> None:
    snapshot = _snapshot(
        issues=[
            _snapshot_item(number=1, title="One"),
            _snapshot_item(number=2, title="Two"),
        ],
        pulls=[_snapshot_item(kind="pull", number=3, title="Self", author=_LOGIN)],
    )
    registry, events = apply_snapshot(None, snapshot, _NOW, login=_LOGIN)
    assert registry["bootstrapped"] is True
    items = registry["items"]
    assert items["issue:1"]["disposition"] == "baseline"
    assert items["issue:2"]["disposition"] == "baseline"
    assert items["issue:1"]["origin"] == "external"
    assert items["issue:1"]["state"] == "open"
    assert items["issue:1"]["firstSeenAt"] == _NOW
    assert items["pull:3"]["disposition"] == "ignored"
    assert items["pull:3"]["ignoreReason"] == "author"
    assert items["pull:3"]["origin"] == "factory"
    assert events == [
        {"type": "baseline", "issues": 2, "pulls": 1, "ignored": 1, "truncated": False}
    ]


def test_apply_snapshot_opened_and_updated_keeps_baseline_disposition() -> None:
    first = _snapshot(issues=[_snapshot_item(number=1, title="One")])
    registry, _events = apply_snapshot(None, first, _NOW, login=_LOGIN)
    second = _snapshot(
        issues=[
            _snapshot_item(number=1, title="Renamed"),
            _snapshot_item(number=4, title="New"),
        ]
    )
    registry, events = apply_snapshot(registry, second, _LATER, login=_LOGIN)
    assert registry["items"]["issue:1"]["disposition"] == "baseline"
    assert registry["items"]["issue:1"]["title"] == "Renamed"
    assert registry["items"]["issue:1"]["firstSeenAt"] == _NOW
    assert registry["items"]["issue:1"]["lastSeenAt"] == _LATER
    assert registry["items"]["issue:4"]["disposition"] == "open"
    assert [(event["type"], event["id"]) for event in events] == [
        ("updated", "issue:1"),
        ("opened", "issue:4"),
    ]


def test_apply_snapshot_absent_item_closed_and_kept() -> None:
    first = _snapshot(
        issues=[
            _snapshot_item(number=1, title="One"),
            _snapshot_item(number=2, title="Two"),
        ]
    )
    registry, _events = apply_snapshot(None, first, _NOW, login=_LOGIN)
    second = _snapshot(issues=[_snapshot_item(number=1, title="One")])
    registry, events = apply_snapshot(registry, second, _LATER, login=_LOGIN)
    closed = registry["items"]["issue:2"]
    assert closed["state"] == "closed"
    assert closed["disposition"] == "closed"
    assert closed["lastSeenAt"] == _LATER
    assert "issue:2" in registry["items"]
    assert events == [
        {
            "at": _LATER,
            "type": "closed",
            "id": "issue:2",
            "kind": "issue",
            "number": 2,
            "title": "Two",
            "reason": None,
        }
    ]


def test_apply_snapshot_reopened_closed_item() -> None:
    first = _snapshot(issues=[_snapshot_item(number=2, title="Two")])
    registry, _events = apply_snapshot(None, first, _NOW, login=_LOGIN)
    closed_snap = _snapshot(issues=[])
    registry, _events = apply_snapshot(registry, closed_snap, _LATER, login=_LOGIN)
    again = _snapshot(issues=[_snapshot_item(number=2, title="Two again")])
    registry, events = apply_snapshot(registry, again, "2026-12-01T14:00:00Z", login=_LOGIN)
    item = registry["items"]["issue:2"]
    assert item["disposition"] == "open"
    assert item["state"] == "open"
    assert item["origin"] == "external"
    assert item["ignoreReason"] is None
    assert [(event["type"], event["id"]) for event in events] == [("opened", "issue:2")]


def test_apply_snapshot_disposition_ignored_author() -> None:
    registry, _events = apply_snapshot(None, _snapshot(), _NOW, login=_LOGIN)
    snapshot = _snapshot(issues=[_snapshot_item(number=8, author=_LOGIN, title="Mine")])
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    item = registry["items"]["issue:8"]
    assert item["disposition"] == "ignored"
    assert item["ignoreReason"] == "author"
    assert item["origin"] == "factory"
    assert events[0]["type"] == "ignored"
    assert events[0]["reason"] == "author"


def test_apply_snapshot_disposition_ignored_label() -> None:
    registry, _events = apply_snapshot(None, _snapshot(), _NOW, login=_LOGIN)
    snapshot = _snapshot(
        issues=[_snapshot_item(number=8, labels=["cyclopsctl-factory"], title="Labeled")]
    )
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    item = registry["items"]["issue:8"]
    assert item["disposition"] == "ignored"
    assert item["ignoreReason"] == "label"
    assert item["origin"] == "factory"
    assert events[0]["reason"] == "label"


def test_apply_snapshot_disposition_ignored_branch() -> None:
    registry, _events = apply_snapshot(None, _snapshot(), _NOW, login=_LOGIN)
    snapshot = _snapshot(
        pulls=[_snapshot_item(kind="pull", number=12, headRefName="factory/12-fix", title="PR")]
    )
    registry, events = apply_snapshot(
        registry, snapshot, _LATER, login=_LOGIN, ignore_self=False
    )
    item = registry["items"]["pull:12"]
    assert item["disposition"] == "ignored"
    assert item["ignoreReason"] == "branch"
    assert item["origin"] == "factory"
    assert events[0]["reason"] == "branch"


def test_apply_snapshot_disposition_ignored_body() -> None:
    registry, _events = apply_snapshot(None, _snapshot(), _NOW, login=_LOGIN)
    snapshot = _snapshot(
        issues=[_snapshot_item(number=8, body="Cyclopsctl-Factory-Job: 12\n", title="Job")]
    )
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    item = registry["items"]["issue:8"]
    assert item["disposition"] == "ignored"
    assert item["ignoreReason"] == "body"
    assert item["origin"] == "factory"
    assert events[0]["reason"] == "body"


def test_apply_snapshot_ignore_self_false_author_stays_open() -> None:
    registry, _events = apply_snapshot(None, _snapshot(), _NOW, login=_LOGIN)
    snapshot = _snapshot(issues=[_snapshot_item(number=8, author=_LOGIN, title="Mine")])
    registry, events = apply_snapshot(
        registry, snapshot, _LATER, login=_LOGIN, ignore_self=False
    )
    item = registry["items"]["issue:8"]
    assert item["disposition"] == "open"
    assert item["ignoreReason"] is None
    assert item["origin"] == "external"
    assert events[0]["type"] == "opened"
    assert events[0]["reason"] is None


def test_apply_snapshot_operator_ignore_reason_survives() -> None:
    registry, _events = apply_snapshot(
        None,
        _snapshot(issues=[_snapshot_item(number=5, title="Keep", author="human")]),
        _NOW,
        login=_LOGIN,
    )
    registry["items"]["issue:5"]["disposition"] = "ignored"
    registry["items"]["issue:5"]["ignoreReason"] = "operator"
    registry["items"]["issue:5"]["origin"] = "external"
    snapshot = _snapshot(issues=[_snapshot_item(number=5, title="Keep", author="human")])
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    item = registry["items"]["issue:5"]
    assert item["disposition"] == "ignored"
    assert item["ignoreReason"] == "operator"
    assert item["origin"] == "external"
    assert events == []


def test_apply_snapshot_preserved_class_and_talk_state() -> None:
    registry, _events = apply_snapshot(
        None,
        _snapshot(issues=[_snapshot_item(number=5, title="Keep")]),
        _NOW,
        login=_LOGIN,
    )
    registry["items"]["issue:5"]["class"] = "bug"
    registry["items"]["issue:5"]["talkState"] = {"phase": "ask"}
    snapshot = _snapshot(issues=[_snapshot_item(number=5, title="Renamed")])
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    item = registry["items"]["issue:5"]
    assert item["class"] == "bug"
    assert item["talkState"] == {"phase": "ask"}
    assert item["disposition"] == "baseline"
    assert [event["type"] for event in events] == ["updated"]


def test_apply_snapshot_fingerprint_stable_emits_no_updated() -> None:
    snapshot = _snapshot(issues=[_snapshot_item(number=5, title="Same")])
    registry, _events = apply_snapshot(None, snapshot, _NOW, login=_LOGIN)
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    assert events == []
    assert registry["items"]["issue:5"]["lastSeenAt"] == _LATER
    assert registry["items"]["issue:5"]["disposition"] == "baseline"


def test_apply_snapshot_watch_false_does_not_close_issues() -> None:
    registry, _events = apply_snapshot(
        None,
        _snapshot(issues=[_snapshot_item(number=5, title="Stay")]),
        _NOW,
        login=_LOGIN,
    )
    snapshot = _snapshot(issues=[], issues_fetched=False, pulls=[])
    registry, events = apply_snapshot(registry, snapshot, _LATER, login=_LOGIN)
    item = registry["items"]["issue:5"]
    assert item["state"] == "open"
    assert item["disposition"] == "baseline"
    assert events == []


def test_RegistryBusy_is_importable() -> None:
    assert issubclass(RegistryBusy, Exception)


def test_lock_path_for_appends_lock_suffix(tmp_path: Path) -> None:
    anchor = tmp_path / ".cyclopsctl" / "factory" / "registry"
    assert lock_path_for(anchor) == anchor.with_name("registry.lock")


def test_try_lock_reentrant_and_exclusive_across_threads(tmp_path: Path) -> None:
    name = "registry"
    held = threading.Event()
    release = threading.Event()
    holder_done = threading.Event()
    results: dict[str, bool] = {}
    errors: list[BaseException] = []

    def holder() -> None:
        try:
            results["a"] = try_lock(name, tmp_path, timeout_ms=1000, retry_ms=20)
            results["a_reentrant"] = try_lock(name, tmp_path, timeout_ms=0, retry_ms=0)
            held.set()
            assert release.wait(timeout=5)
            release_lock(name, tmp_path)
        except BaseException as exc:
            errors.append(exc)
        finally:
            holder_done.set()

    def contender() -> None:
        try:
            assert held.wait(timeout=5)
            results["b_busy"] = try_lock(name, tmp_path, timeout_ms=80, retry_ms=20)
            release.set()
            assert holder_done.wait(timeout=5)
            results["b_after"] = try_lock(name, tmp_path, timeout_ms=1000, retry_ms=20)
            if results["b_after"]:
                release_lock(name, tmp_path)
        except BaseException as exc:
            errors.append(exc)
            release.set()

    threads = [
        threading.Thread(target=holder),
        threading.Thread(target=contender),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert errors == []
    assert results["a"] is True
    assert results["a_reentrant"] is True
    assert results["b_busy"] is False
    assert results["b_after"] is True
    release_lock(name, tmp_path)


def _write_registry(project_root: Path, payload: dict) -> Path:
    path = project_root / ".cyclopsctl" / "factory" / "registry.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def _read_registry(project_root: Path) -> dict:
    return json.loads(
        (project_root / ".cyclopsctl" / "factory" / "registry.json").read_text(
            encoding="utf-8"
        )
    )


def test_load_registry_missing_returns_none(tmp_path: Path) -> None:
    assert load_registry(tmp_path) is None


def test_load_registry_invalid_version_raises(tmp_path: Path) -> None:
    _write_registry(tmp_path, {"version": 2, "items": {}})
    with pytest.raises(RegistryError, match="version"):
        load_registry(tmp_path)


def test_update_registry_sequential_keys_persist_both(tmp_path: Path) -> None:
    _write_registry(
        tmp_path,
        {
            "version": 1,
            "repo": "o/r",
            "login": _LOGIN,
            "bootstrapped": True,
            "items": {"issue:1": {"kind": "issue", "number": 1}},
        },
    )

    def add_alpha(doc: dict | None) -> list[dict]:
        assert doc is not None
        doc["items"]["issue:1"]["alpha"] = 1
        return [{"type": "touch", "which": "alpha"}]

    def add_beta(doc: dict | None) -> list[dict]:
        assert doc is not None
        doc["items"]["issue:1"]["beta"] = 2
        return [{"type": "touch", "which": "beta"}]

    update_registry(
        tmp_path, add_alpha, now=_NOW, login=_LOGIN, detected_repo="o/r"
    )
    update_registry(tmp_path, add_beta, now=_NOW, login=_LOGIN, detected_repo="o/r")
    item = _read_registry(tmp_path)["items"]["issue:1"]
    assert item["alpha"] == 1
    assert item["beta"] == 2


def test_update_registry_nested_raises_runtime_error_lock_still_held(
    tmp_path: Path,
) -> None:
    _write_registry(
        tmp_path,
        {
            "version": 1,
            "repo": "o/r",
            "login": _LOGIN,
            "bootstrapped": True,
            "items": {},
        },
    )
    nested_error: list[BaseException] = []
    contender_ready = threading.Event()
    contender_blocked: list[bool] = []

    def outer_mutate(doc: dict | None) -> list[dict]:
        assert doc is not None
        try:
            update_registry(
                tmp_path,
                lambda _inner: [],
                now=_NOW,
                login=_LOGIN,
                detected_repo="o/r",
            )
        except RuntimeError as exc:
            nested_error.append(exc)

        def contender() -> None:
            contender_ready.set()
            contender_blocked.append(
                try_lock("registry", tmp_path, timeout_ms=120, retry_ms=20)
            )

        thread = threading.Thread(target=contender)
        thread.start()
        assert contender_ready.wait(timeout=5)
        thread.join(timeout=5)
        assert contender_blocked == [False]

        doc["outer"] = True
        return []

    update_registry(
        tmp_path, outer_mutate, now=_NOW, login=_LOGIN, detected_repo="o/r"
    )
    assert len(nested_error) == 1
    assert _read_registry(tmp_path)["outer"] is True


def test_update_registry_mutate_raises_leaves_bytes_and_releases_lock(
    tmp_path: Path,
) -> None:
    path = _write_registry(
        tmp_path,
        {
            "version": 1,
            "repo": "o/r",
            "login": _LOGIN,
            "bootstrapped": True,
            "items": {},
        },
    )
    before = path.read_bytes()

    def blow_up(_doc: dict | None) -> list[dict]:
        raise ValueError("mutate failed")

    with pytest.raises(ValueError, match="mutate failed"):
        update_registry(
            tmp_path, blow_up, now=_NOW, login=_LOGIN, detected_repo="o/r"
        )
    assert path.read_bytes() == before
    assert try_lock("registry", tmp_path, timeout_ms=0, retry_ms=0) is True
    release_lock("registry", tmp_path)


def test_update_registry_registry_busy_when_lock_held_past_timeout(
    tmp_path: Path,
) -> None:
    held = threading.Event()
    release_other = threading.Event()
    done = threading.Event()

    def holder() -> None:
        assert try_lock("registry", tmp_path, timeout_ms=1000, retry_ms=20)
        held.set()
        assert release_other.wait(timeout=15)
        release_lock("registry", tmp_path)
        done.set()

    thread = threading.Thread(target=holder)
    thread.start()
    assert held.wait(timeout=5)

    def noop(_doc: dict | None) -> list[dict]:
        return []

    try:
        with pytest.raises(RegistryBusy):
            update_registry(
                tmp_path, noop, now=_NOW, login=_LOGIN, detected_repo="o/r"
            )
    finally:
        release_other.set()
    thread.join(timeout=15)
    assert done.is_set()


def test_update_registry_events_jsonl_appends_newline_terminated_lines(
    tmp_path: Path,
) -> None:
    _write_registry(
        tmp_path,
        {
            "version": 1,
            "repo": "o/r",
            "login": _LOGIN,
            "bootstrapped": True,
            "items": {},
        },
    )

    def emit(_doc: dict | None) -> list[dict]:
        return [{"type": "demo", "at": _NOW}, {"type": "second"}]

    returned = update_registry(
        tmp_path, emit, now=_NOW, login=_LOGIN, detected_repo="o/r"
    )
    assert returned == [{"type": "demo", "at": _NOW}, {"type": "second"}]
    log_path = tmp_path / ".cyclopsctl" / "factory" / "events.jsonl"
    text = log_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) == 2
    assert text.endswith("\n")
    assert json.loads(lines[0]) == {"type": "demo", "at": _NOW}
    assert json.loads(lines[1]) == {"type": "second"}