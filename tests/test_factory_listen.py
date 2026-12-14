"""Factory listener: config loader and related behavior."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

import pytest

from cyclopsctl.factory.config import FactoryConfigError, ListenConfig, load_listen_config
from cyclopsctl.factory.github import GhError, fetch_snapshot, get_login
from cyclopsctl.factory.listen import ListenerBusy, listen_loop, listen_once, take_listener_lock
from cyclopsctl.factory.registry import RegistryError
from cyclopsctl.state import release_lock, try_lock


def _write_config(project_root: Path, payload: object) -> Path:
    path = project_root / ".cyclopsctl" / "factory" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_config_missing_file_returns_defaults(tmp_path: Path) -> None:
    cfg = load_listen_config(tmp_path)
    assert cfg == ListenConfig(
        intervalSeconds=14400,
        watchIssues=True,
        watchPulls=True,
        openLimit=200,
        ignoreSelf=True,
        ignoreAuthors=[],
    )


def test_config_missing_file_does_not_create_config_json(tmp_path: Path) -> None:
    config_path = tmp_path / ".cyclopsctl" / "factory" / "config.json"
    assert not config_path.exists()
    load_listen_config(tmp_path)
    assert not config_path.exists()


def test_config_interval_seconds_below_minimum_raises(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        {"version": 1, "listen": {"intervalSeconds": 30}},
    )
    with pytest.raises(FactoryConfigError):
        load_listen_config(tmp_path)


def test_config_unknown_listen_key_raises_naming_key(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        {"version": 1, "listen": {"foo": 1}},
    )
    with pytest.raises(FactoryConfigError, match="foo"):
        load_listen_config(tmp_path)


def test_config_ignores_extra_top_level_keys(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        {
            "version": 1,
            "floor": {},
            "scout": {"repos": []},
            "setupComplete": True,
            "listen": {"intervalSeconds": 120},
        },
    )
    cfg = load_listen_config(tmp_path)
    assert cfg.intervalSeconds == 120
    assert cfg.watchIssues is True


def test_config_both_watch_flags_false_raises(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        {"version": 1, "listen": {"watchIssues": False, "watchPulls": False}},
    )
    with pytest.raises(FactoryConfigError, match="Watch issues or pull requests."):
        load_listen_config(tmp_path)


def test_config_open_limit_zero_raises(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        {"version": 1, "listen": {"openLimit": 0}},
    )
    with pytest.raises(FactoryConfigError):
        load_listen_config(tmp_path)


def test_config_ignore_authors_empty_string_raises(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        {"version": 1, "listen": {"ignoreAuthors": [""]}},
    )
    with pytest.raises(FactoryConfigError):
        load_listen_config(tmp_path)


def _sample_issue_row(*, number: int = 1) -> dict[str, object]:
    return {
        "number": number,
        "title": "Crash",
        "body": "details",
        "author": {"login": "alice"},
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-02T00:00:00Z",
        "labels": [{"name": "bug"}, {"name": "triage"}],
        "url": "https://github.com/acme/widget/issues/1",
    }


def test_get_login_empty_stdout_raises_gh_error() -> None:
    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "", "")

    with pytest.raises(GhError, match="gh auth login"):
        get_login(gh_runner)


def test_fetch_snapshot_open_limit_one_sets_issues_truncated() -> None:
    payload = json.dumps([_sample_issue_row()])

    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "issue":
            return subprocess.CompletedProcess(argv, 0, payload, "")
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    config = ListenConfig(openLimit=1, watchPulls=False)
    snapshot = fetch_snapshot("acme", "widget", config, gh_runner=gh_runner)
    assert snapshot.issues_truncated is True
    assert len(snapshot.issues) == 1


def test_fetch_snapshot_watch_issues_false_skips_issue_gh_runner() -> None:
    calls: list[list[str]] = []

    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    config = ListenConfig(watchIssues=False, watchPulls=True, openLimit=10)
    snapshot = fetch_snapshot("acme", "widget", config, gh_runner=gh_runner)
    assert snapshot.issues_fetched is False
    assert snapshot.issues == []
    assert all(call[0] != "issue" for call in calls)


def test_fetch_snapshot_invalid_json_raises_gh_error() -> None:
    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "not-json", "")

    config = ListenConfig(watchPulls=False)
    with pytest.raises(GhError):
        fetch_snapshot("acme", "widget", config, gh_runner=gh_runner)


def test_fetch_snapshot_duplicate_numbers_raises_gh_error() -> None:
    payload = json.dumps(
        [_sample_issue_row(number=1), _sample_issue_row(number=1)]
    )

    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, payload, "")

    config = ListenConfig(watchPulls=False)
    with pytest.raises(GhError, match="duplicate"):
        fetch_snapshot("acme", "widget", config, gh_runner=gh_runner)


def test_fetch_snapshot_string_number_raises_gh_error() -> None:
    row = _sample_issue_row()
    row["number"] = "12"
    payload = json.dumps([row])

    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, payload, "")

    config = ListenConfig(watchPulls=False)
    with pytest.raises(GhError):
        fetch_snapshot("acme", "widget", config, gh_runner=gh_runner)


def test_fetch_snapshot_passes_open_limit_in_gh_argv() -> None:
    captured: list[list[str]] = []

    def gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
        captured.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    config = ListenConfig(openLimit=1, watchPulls=False)
    fetch_snapshot("acme", "widget", config, gh_runner=gh_runner)
    assert captured
    issue_argv = captured[0]
    limit_idx = issue_argv.index("--limit")
    assert issue_argv[limit_idx + 1] == "1"


def _git_ok(project_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    del project_root
    if args[:1] == ["rev-parse"]:
        return subprocess.CompletedProcess(args, 0, "true\n", "")
    return subprocess.CompletedProcess(args, 0, "https://github.com/acme/widget.git\n", "")


def _gh_login_and(
    body_for_list,
) -> object:
    def gh(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[:1] == ["api"]:
            return subprocess.CompletedProcess(argv, 0, "octocat\n", "")
        outcome = body_for_list(argv) if callable(body_for_list) else body_for_list
        return outcome if isinstance(outcome, subprocess.CompletedProcess) else subprocess.CompletedProcess(
            argv, 0, outcome, ""
        )

    return gh


def _registry_lock_free(project_root: Path) -> bool:
    found: dict[str, bool] = {}

    def probe() -> None:
        found["free"] = try_lock("registry", project_root, timeout_ms=0, retry_ms=0)
        if found["free"]:
            release_lock("registry", project_root)

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    return found["free"]


def test_listen_once_writes_registry_and_baseline(tmp_path: Path) -> None:
    def lists(argv: list[str]) -> subprocess.CompletedProcess[str]:
        assert _registry_lock_free(tmp_path)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    result = listen_once(
        tmp_path,
        now=lambda: "2026-12-01T00:00:00Z",
        gh=_gh_login_and(lists),
        git=_git_ok,
    )
    registry = json.loads((tmp_path / ".cyclopsctl" / "factory" / "registry.json").read_text(encoding="utf-8"))
    assert registry["repo"] == "acme/widget"
    assert registry["bootstrapped"] is True
    lines = (tmp_path / ".cyclopsctl" / "factory" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["type"] == "baseline"
    assert result.events[0]["type"] == "baseline"


def test_listen_once_gh_failure_before_registry_writes_nothing(tmp_path: Path) -> None:
    def lists(argv: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 1, "", "gh down\n")

    with pytest.raises(GhError, match="gh down"):
        listen_once(
            tmp_path,
            now=lambda: "2026-12-01T00:00:00Z",
            gh=_gh_login_and(lists),
            git=_git_ok,
        )
    assert not (tmp_path / ".cyclopsctl" / "factory" / "registry.json").exists()


def test_listen_loop_second_poll_error_keeps_registry_and_appends_error(tmp_path: Path) -> None:
    state = {"fail": False}

    def lists(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if state["fail"]:
            return subprocess.CompletedProcess(argv, 1, "", "gh down\nsecond line")
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    registry_path = tmp_path / ".cyclopsctl" / "factory" / "registry.json"
    saved: dict[str, bytes] = {}

    def sleep(seconds: float) -> None:
        del seconds
        if state["fail"]:
            raise KeyboardInterrupt
        saved["bytes"] = registry_path.read_bytes()
        state["fail"] = True

    with pytest.raises(KeyboardInterrupt):
        listen_loop(
            tmp_path,
            1,
            now=lambda: "2026-12-01T00:00:00Z",
            gh=_gh_login_and(lists),
            git=_git_ok,
            clock=lambda: 0.0,
            sleep=sleep,
        )
    assert registry_path.read_bytes() == saved["bytes"]
    events = [
        json.loads(line)
        for line in (tmp_path / ".cyclopsctl" / "factory" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert events[-1]["type"] == "error"
    assert "gh down" in events[-1]["message"]
    assert "\n" not in events[-1]["message"]


def test_listen_once_repo_mismatch_does_not_call_gh(tmp_path: Path) -> None:
    registry = tmp_path / ".cyclopsctl" / "factory" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"version": 1, "repo": "other/repo", "login": "octocat", "bootstrapped": True, "items": {}}),
        encoding="utf-8",
    )

    def gh(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"gh invoked: {argv}")

    with pytest.raises(RegistryError, match="other/repo"):
        listen_once(tmp_path, now=lambda: "2026-12-01T00:00:00Z", gh=gh, git=_git_ok)


def test_take_listener_lock_raises_when_clock_elapses(tmp_path: Path) -> None:
    started = threading.Event()
    release = threading.Event()

    def holder() -> None:
        assert try_lock("listener", tmp_path, timeout_ms=0, retry_ms=0)
        started.set()
        release.wait()
        release_lock("listener", tmp_path)

    thread = threading.Thread(target=holder)
    thread.start()
    assert started.wait(timeout=5)
    clock = {"t": 0.0}

    def sleep(seconds: float) -> None:
        clock["t"] += seconds

    with pytest.raises(ListenerBusy, match="factory listener already running"):
        take_listener_lock(tmp_path, clock=lambda: clock["t"], sleep=sleep)
    assert clock["t"] >= 2.0
    release.set()
    thread.join(timeout=5)


def test_take_listener_lock_proceeds_when_released_at_300ms(tmp_path: Path) -> None:
    started = threading.Event()
    let_go = threading.Event()
    dropped = threading.Event()

    def holder() -> None:
        assert try_lock("listener", tmp_path, timeout_ms=0, retry_ms=0)
        started.set()
        let_go.wait()
        release_lock("listener", tmp_path)
        dropped.set()

    thread = threading.Thread(target=holder)
    thread.start()
    assert started.wait(timeout=5)
    clock = {"t": 0.0}

    def sleep(seconds: float) -> None:
        clock["t"] += seconds
        if clock["t"] >= 0.3:
            let_go.set()
            assert dropped.wait(timeout=5)

    take_listener_lock(tmp_path, clock=lambda: clock["t"], sleep=sleep)
    assert clock["t"] >= 0.3
    release_lock("listener", tmp_path)

    listen_once(
        tmp_path,
        now=lambda: "2026-12-01T00:00:00Z",
        gh=_gh_login_and("[]"),
        git=_git_ok,
    )
    assert (tmp_path / ".cyclopsctl" / "factory" / "registry.json").is_file()
    thread.join(timeout=5)