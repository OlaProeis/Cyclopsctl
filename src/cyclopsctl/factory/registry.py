"""Factory registry helpers: self-filter, fingerprinting, and snapshot apply."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from collections.abc import Callable
from dataclasses import is_dataclass
from pathlib import Path

from cyclopsctl.factory.git_repo import detect_repo
from cyclopsctl.factory.github import Snapshot
from cyclopsctl.state import RegistryBusy, release_lock, try_lock, write_atomic

_FACTORY_LABEL = "cyclopsctl-factory"
_FACTORY_BRANCH_PREFIX = "factory/"
_BODY_JOB_LINE = re.compile(r"^Cyclopsctl-Factory-Job: [0-9]+$")

_FINGERPRINT_KEYS = (
    "title",
    "body",
    "labels",
    "headRefName",
    "baseRefName",
    "isDraft",
    "author",
)

_LISTEN_CONTENT_KEYS = (
    "kind",
    "number",
    "title",
    "url",
    "body",
    "bodyTruncated",
    "author",
    "labels",
    "headRefName",
    "baseRefName",
    "isDraft",
    "createdAt",
    "updatedAt",
)

_FILTER_REASONS = frozenset({"author", "label", "branch", "body"})

_EMPTY_REGISTRY: dict[str, object] = {
    "version": 1,
    "repo": "",
    "login": "",
    "bootstrapped": False,
    "items": {},
}

_update_registry_active = threading.local()


class RegistryError(Exception):
    """The factory registry document is missing, invalid, or incompatible."""


def _registry_path(project_root: Path) -> Path:
    return project_root / ".cyclopsctl" / "factory" / "registry.json"


def _events_path(project_root: Path) -> Path:
    return project_root / ".cyclopsctl" / "factory" / "events.jsonl"


def load_registry(project_root: Path) -> dict | None:
    """Load and validate ``registry.json``, or return ``None`` when absent."""
    path = _registry_path(project_root)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RegistryError(f"invalid registry JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise RegistryError("registry document must be a JSON object")
    if payload.get("version") != 1:
        raise RegistryError("registry version must be 1")
    return payload


def update_registry(
    project_root: Path,
    mutate: Callable[[dict | None], list[dict] | tuple[dict, list[dict]]],
    *,
    now: str,
    login: str,
    detected_repo: str | None = None,
) -> list[dict]:
    """Hold the registry lock, apply ``mutate``, persist, and append events."""
    del now  # reserved for callers; login/error events may add timestamps later
    if getattr(_update_registry_active, "value", False):
        raise RuntimeError("nested update_registry call")
    _update_registry_active.value = True
    acquired = False
    try:
        if not try_lock("registry", project_root, timeout_ms=5000, retry_ms=50):
            raise RegistryBusy()
        acquired = True
        try:
            loaded = load_registry(project_root)
            repo_slug = detected_repo
            if repo_slug is None:
                owner, repo = detect_repo(project_root)
                repo_slug = f"{owner}/{repo}"

            if loaded is not None:
                stored_repo = loaded.get("repo")
                if (
                    isinstance(stored_repo, str)
                    and stored_repo
                    and stored_repo != repo_slug
                ):
                    raise RegistryError(f"registry is for {stored_repo}")

            prefix_events: list[dict] = []
            mutate_input: dict | None
            if loaded is None:
                mutate_input = None
            else:
                working = copy.deepcopy(loaded)
                previous_login = working.get("login")
                if not isinstance(previous_login, str):
                    previous_login = ""
                if previous_login != login:
                    prefix_events.append({"type": "login", "login": login})
                    working["login"] = login
                mutate_input = working

            try:
                raw = mutate(mutate_input)
            except Exception:
                release_lock("registry", project_root)
                acquired = False
                raise

            if isinstance(raw, tuple):
                document, mutate_events = raw
            else:
                mutate_events = raw
                if mutate_input is not None:
                    document = mutate_input
                else:
                    document = copy.deepcopy(_EMPTY_REGISTRY)
                    document["login"] = login
                    document["repo"] = repo_slug

            if loaded is None:
                if not isinstance(document.get("repo"), str) or not document.get("repo"):
                    document["repo"] = repo_slug
                if not isinstance(document.get("login"), str):
                    document["login"] = login
                elif not document.get("login"):
                    document["login"] = login

            events = prefix_events + list(mutate_events)
            registry_path = _registry_path(project_root)
            registry_path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(registry_path, json.dumps(document, indent=2))

            events_path = _events_path(project_root)
            events_path.parent.mkdir(parents=True, exist_ok=True)
            with events_path.open("a", encoding="utf-8") as handle:
                for event in events:
                    handle.write(json.dumps(event, separators=(",", ":")) + "\n")

            release_lock("registry", project_root)
            acquired = False
            return events
        except Exception:
            if acquired:
                release_lock("registry", project_root)
                acquired = False
            raise
    finally:
        _update_registry_active.value = False


def _field(item: object, name: str, default: object = None) -> object:
    if isinstance(item, dict):
        return item.get(name, default)
    if is_dataclass(item):
        return getattr(item, name, default)
    return getattr(item, name, default)


def self_ignore_reason(
    item: object,
    login: str,
    ignore_authors: list[str],
    *,
    ignore_self: bool = True,
) -> str | None:
    """Return the first matching self-ignore reason, or None if not ignored."""
    author = _field(item, "author", "")
    if isinstance(author, str) and author:
        if author in ignore_authors:
            return "author"
        if ignore_self and author == login:
            return "author"

    labels = _field(item, "labels", [])
    if isinstance(labels, list):
        for label in labels:
            if label == _FACTORY_LABEL:
                return "label"

    kind = _field(item, "kind", "")
    head_ref = _field(item, "headRefName", None)
    if kind == "pull" and isinstance(head_ref, str) and head_ref.startswith(
        _FACTORY_BRANCH_PREFIX
    ):
        return "branch"

    body = _field(item, "body", "")
    if isinstance(body, str):
        for line in body.splitlines():
            if _BODY_JOB_LINE.fullmatch(line):
                return "body"

    return None


def fingerprint(item: object) -> str:
    """Sha256 hex digest of the tracked snapshot fields on ``item``."""
    payload = {key: _field(item, key) for key in _FINGERPRINT_KEYS}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _content_fields(item: object) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key in _LISTEN_CONTENT_KEYS:
        value = _field(item, key)
        if key == "labels":
            value = list(value) if isinstance(value, list) else []
        fields[key] = value
    return fields


def _item_id(item: object) -> str:
    return f"{_field(item, 'kind')}:{_field(item, 'number')}"


def _event(
    now: str,
    event_type: str,
    item: dict[str, object],
    item_id: str,
    reason: str | None,
) -> dict[str, object]:
    return {
        "at": now,
        "type": event_type,
        "id": item_id,
        "kind": item.get("kind"),
        "number": item.get("number"),
        "title": item.get("title"),
        "reason": reason,
    }


def _blank_item(content: dict[str, object], now: str, digest: str) -> dict[str, object]:
    stored = dict(content)
    stored["firstSeenAt"] = now
    stored["lastSeenAt"] = now
    stored["state"] = "open"
    stored["fingerprint"] = digest
    return stored


def _refresh_item(
    previous: dict[str, object],
    content: dict[str, object],
    now: str,
    digest: str,
) -> dict[str, object]:
    stored = dict(previous)
    stored.update(content)
    stored["firstSeenAt"] = previous.get("firstSeenAt", now)
    stored["lastSeenAt"] = now
    stored["state"] = "open"
    stored["fingerprint"] = digest
    return stored


def _previous_fingerprint(previous: dict[str, object]) -> str:
    stored = previous.get("fingerprint")
    if isinstance(stored, str):
        return stored
    return fingerprint(previous)


def apply_snapshot(
    registry: dict | None,
    snapshot: Snapshot,
    now: str,
    *,
    login: str | None = None,
    ignore_authors: list[str] | None = None,
    ignore_self: bool = True,
) -> tuple[dict, list[dict]]:
    """Merge ``snapshot`` into a registry document and return events.

    ``registry`` is not mutated. ``login``, ``ignore_authors``, and ``ignore_self``
    feed ``self_ignore_reason``. Login-change detection is left to the caller.
    """
    if registry is None:
        document: dict[str, object] = copy.deepcopy(_EMPTY_REGISTRY)
    else:
        document = copy.deepcopy(registry)
        document.setdefault("items", {})

    if login is not None:
        document["login"] = login
    effective_login = document.get("login")
    if not isinstance(effective_login, str):
        effective_login = ""
    authors = list(ignore_authors) if ignore_authors is not None else []

    items = document["items"]
    if not isinstance(items, dict):
        items = {}
        document["items"] = items

    bootstrapped = bool(document.get("bootstrapped"))
    events: list[dict[str, object]] = []
    seen: set[str] = set()

    incoming: list[object] = []
    if snapshot.issues_fetched:
        incoming.extend(snapshot.issues)
    if snapshot.pulls_fetched:
        incoming.extend(snapshot.pulls)

    for source in incoming:
        item_id = _item_id(source)
        seen.add(item_id)
        content = _content_fields(source)
        digest = fingerprint(source)
        reason = self_ignore_reason(
            source,
            effective_login,
            authors,
            ignore_self=ignore_self,
        )
        previous = items.get(item_id)
        if not isinstance(previous, dict):
            stored = _blank_item(content, now, digest)
            if reason is not None:
                stored["disposition"] = "ignored"
                stored["ignoreReason"] = reason
                stored["origin"] = "factory"
            elif bootstrapped:
                stored["disposition"] = "open"
                stored["ignoreReason"] = None
                stored["origin"] = "external"
            else:
                stored["disposition"] = "baseline"
                stored["ignoreReason"] = None
                stored["origin"] = "external"
            items[item_id] = stored
            if bootstrapped:
                event_type = "ignored" if reason is not None else "opened"
                events.append(_event(now, event_type, stored, item_id, reason))
            continue

        stored = _refresh_item(previous, content, now, digest)
        old_digest = _previous_fingerprint(previous)
        previous_disposition = previous.get("disposition")
        previous_reason = previous.get("ignoreReason")
        was_closed = previous.get("state") == "closed" or previous_disposition == "closed"
        filter_event: str | None = None

        if reason is not None:
            stored["disposition"] = "ignored"
            stored["ignoreReason"] = reason
            stored["origin"] = "factory"
            if was_closed or previous_disposition != "ignored":
                filter_event = "ignored"
        elif previous_reason == "operator":
            stored["disposition"] = "ignored"
        elif was_closed or previous_reason in _FILTER_REASONS:
            stored["disposition"] = "open"
            stored["ignoreReason"] = None
            stored["origin"] = "external"
            filter_event = "opened"

        items[item_id] = stored
        if filter_event is not None:
            event_reason = reason if filter_event == "ignored" else None
            events.append(_event(now, filter_event, stored, item_id, event_reason))
        fingerprint_changed = old_digest != digest
        if fingerprint_changed and filter_event is None:
            events.append(_event(now, "updated", stored, item_id, None))
        elif (
            fingerprint_changed
            and filter_event is not None
            and not was_closed
        ):
            events.append(_event(now, "updated", stored, item_id, None))

    for item_id, stored in list(items.items()):
        if not isinstance(stored, dict) or item_id in seen:
            continue
        if stored.get("state") != "open":
            continue
        kind = stored.get("kind")
        fetched = (kind == "issue" and snapshot.issues_fetched) or (
            kind == "pull" and snapshot.pulls_fetched
        )
        if not fetched:
            continue
        stored["state"] = "closed"
        stored["disposition"] = "closed"
        stored["lastSeenAt"] = now
        if bootstrapped:
            events.append(_event(now, "closed", stored, str(item_id), None))

    if not bootstrapped:
        ignored = sum(
            1
            for item_id in seen
            if isinstance(items.get(item_id), dict)
            and items[item_id].get("disposition") == "ignored"
        )
        document["bootstrapped"] = True
        return document, [
            {
                "type": "baseline",
                "issues": len(snapshot.issues) if snapshot.issues_fetched else 0,
                "pulls": len(snapshot.pulls) if snapshot.pulls_fetched else 0,
                "ignored": ignored,
                "truncated": bool(snapshot.issues_truncated or snapshot.pulls_truncated),
            }
        ]

    events.sort(key=lambda event: str(event.get("id", "")))
    return document, events