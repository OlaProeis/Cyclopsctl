"""One factory poll and the listener loop around it."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cyclopsctl.factory.config import load_listen_config
from cyclopsctl.factory.git_repo import detect_repo
from cyclopsctl.factory.github import fetch_snapshot, get_login
from cyclopsctl.factory.registry import (
    RegistryError,
    apply_snapshot,
    load_registry,
    update_registry,
)
from cyclopsctl.state import release_lock, try_lock

_LISTENER_TIMEOUT_MS = 2000
_LISTENER_RETRY_MS = 50
_ERROR_MESSAGE_LIMIT = 300


class ListenerBusy(Exception):
    """Another process already holds the factory listener lock."""


@dataclass
class ListenResult:
    events: list[dict]
    issues_truncated: bool
    pulls_truncated: bool


def _registry_path(project_root: Path) -> Path:
    return project_root / ".cyclopsctl" / "factory" / "registry.json"


def _stored_repo(project_root: Path) -> str | None:
    loaded = load_registry(project_root)
    if loaded is None:
        return None
    stored = loaded.get("repo")
    if isinstance(stored, str) and stored:
        return stored
    return None


def listen_once(
    project_root: Path,
    *,
    now: Callable[[], str],
    gh=None,
    git=None,
) -> ListenResult:
    """Detect the checkout, fetch GitHub, then apply the snapshot under the registry lock."""
    owner, repo = detect_repo(project_root, git_runner=git)
    repo_slug = f"{owner}/{repo}"
    config = load_listen_config(project_root)
    stored = _stored_repo(project_root)
    if stored is not None and stored != repo_slug:
        raise RegistryError(f"registry is for {stored}")

    login = get_login(gh)
    snapshot = fetch_snapshot(owner, repo, config, gh_runner=gh)
    stamp = now()

    def mutate(document: dict | None) -> tuple[dict, list[dict]]:
        return apply_snapshot(
            document,
            snapshot,
            stamp,
            login=login,
            ignore_authors=list(config.ignoreAuthors),
            ignore_self=config.ignoreSelf,
        )

    events = update_registry(
        project_root,
        mutate,
        now=stamp,
        login=login,
        detected_repo=repo_slug,
    )
    return ListenResult(
        events=events,
        issues_truncated=snapshot.issues_truncated,
        pulls_truncated=snapshot.pulls_truncated,
    )


def take_listener_lock(
    project_root: Path,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    """Hold the listener lock, retrying for two seconds on the injected clock."""
    start = clock()
    deadline = start + (_LISTENER_TIMEOUT_MS / 1000.0)
    retry_s = _LISTENER_RETRY_MS / 1000.0
    while True:
        if try_lock(
            "listener",
            project_root,
            timeout_ms=0,
            retry_ms=0,
        ):
            return
        now_s = clock()
        if now_s - start >= (_LISTENER_TIMEOUT_MS / 1000.0) or now_s >= deadline:
            raise ListenerBusy("factory listener already running")
        remaining = deadline - now_s
        sleep(retry_s if retry_s < remaining else remaining)


def _error_message(exc: BaseException) -> str:
    text = str(exc).replace("\n", " ")
    return text[:_ERROR_MESSAGE_LIMIT]


def _append_error_event(project_root: Path, message: str, now: Callable[[], str]) -> None:
    loaded = load_registry(project_root)
    login = ""
    detected: str | None = None
    if isinstance(loaded, dict):
        stored_login = loaded.get("login")
        if isinstance(stored_login, str):
            login = stored_login
        stored_repo = loaded.get("repo")
        if isinstance(stored_repo, str) and stored_repo:
            detected = stored_repo
    stamp = now()
    event = {"at": stamp, "type": "error", "message": message}

    def mutate(document: dict | None) -> list[dict]:
        del document
        return [event]

    update_registry(
        project_root,
        mutate,
        now=stamp,
        login=login,
        detected_repo=detected,
    )


def _sleep_interval(interval_seconds: int, sleep: Callable[[float], None]) -> None:
    remaining = float(interval_seconds)
    while remaining > 0:
        step = 1.0 if remaining >= 1.0 else remaining
        sleep(step)
        remaining -= step


def listen_loop(
    project_root: Path,
    interval_seconds: int,
    *,
    now: Callable[[], str],
    gh,
    git,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> None:
    """Poll until Ctrl+C. Recover from poll errors once a registry file exists."""
    take_listener_lock(project_root, clock=clock, sleep=sleep)
    try:
        while True:
            try:
                listen_once(project_root, now=now, gh=gh, git=git)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                if not _registry_path(project_root).is_file():
                    raise
                print(str(exc), file=sys.stderr)
                _append_error_event(project_root, _error_message(exc), now)
            _sleep_interval(interval_seconds, sleep)
    except KeyboardInterrupt:
        release_lock("listener", project_root)
        raise
    finally:
        release_lock("listener", project_root)


_DISPOSITION_ORDER = ("baseline", "open", "ignored")


def _kind_disposition_counts(document: dict, kind: str) -> dict[str, int]:
    counts = {key: 0 for key in _DISPOSITION_ORDER}
    items = document.get("items")
    if not isinstance(items, dict):
        return counts
    for item in items.values():
        if not isinstance(item, dict) or item.get("kind") != kind:
            continue
        if item.get("state") != "open":
            continue
        disposition = item.get("disposition")
        if disposition in counts:
            counts[disposition] += 1
    return counts


def _format_kind_summary(label: str, counts: dict[str, int]) -> str:
    total = sum(counts.values())
    if total == 0:
        return f"{label}: 0 (0 baseline)"
    parts = ", ".join(f"{counts[key]} {key}" for key in _DISPOSITION_ORDER)
    return f"{label}: {total} ({parts})"


def format_factory_status_plain(document: dict) -> str:
    """Human-readable registry summary for ``cyclopsctl factory status``."""
    repo = document.get("repo", "")
    login = document.get("login", "")
    bootstrapped = document.get("bootstrapped", False)
    lines = [
        f"repo: {repo}",
        f"login: {login}",
        f"bootstrapped: {bootstrapped}",
        _format_kind_summary("issues", _kind_disposition_counts(document, "issue")),
        _format_kind_summary("pulls", _kind_disposition_counts(document, "pull")),
    ]
    return "\n".join(lines)


def status_factory(project_root: Path, fmt: str) -> int:
    """Print factory registry status. Returns a process exit code."""
    document = load_registry(project_root)
    if document is None:
        print("no registry")
        return 1
    if fmt == "json":
        print(json.dumps(document, indent=2))
        return 0
    print(format_factory_status_plain(document))
    return 0


def validate_cli_interval_seconds(interval: int | None) -> str | None:
    """Return a usage error message when ``interval`` is invalid."""
    if interval is None:
        return None
    if interval <= 0:
        return "interval must be a positive integer >= 60 seconds"
    if interval < 60:
        return "interval must be >= 60 seconds"
    return None
