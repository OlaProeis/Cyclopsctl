"""GitHub CLI integration: login detection and issue/PR snapshots."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

from cyclopsctl.factory.config import ListenConfig
from cyclopsctl.subprocess_util import run_text

GhRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]

_BODY_CHAR_LIMIT = 20_000

_ISSUE_JSON_FIELDS = (
    "number,title,body,author,createdAt,updatedAt,labels,url"
)
_PULL_JSON_FIELDS = (
    "number,title,body,author,createdAt,updatedAt,labels,url,"
    "headRefName,baseRefName,isDraft"
)

_GH_NOT_FOUND = (
    "gh was not found on PATH. Install GitHub CLI and run gh auth login."
)


class GhError(Exception):
    """``gh`` invocation failed or returned unusable data."""


@dataclass
class SnapshotItem:
    kind: str
    number: int
    title: str
    url: str
    body: str
    bodyTruncated: bool
    author: str
    labels: list[str]
    createdAt: str
    updatedAt: str
    headRefName: str | None
    baseRefName: str | None
    isDraft: bool


@dataclass
class Snapshot:
    issues: list[SnapshotItem]
    pulls: list[SnapshotItem]
    issues_fetched: bool
    pulls_fetched: bool
    issues_truncated: bool
    pulls_truncated: bool


def _default_gh_runner(argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GH_PROMPT_DISABLED": "1"}
    return run_text(
        ["gh", *argv],
        env=env,
    )


def _gh_error_from_process(proc: subprocess.CompletedProcess[str]) -> GhError:
    for line in proc.stderr.splitlines():
        stripped = line.strip()
        if stripped:
            return GhError(stripped)
    return GhError(proc.stderr.strip() or "gh failed")


def _run_gh_json(
    argv: list[str], *, gh_runner: GhRunner
) -> list[object]:
    try:
        proc = gh_runner(argv)
    except FileNotFoundError as exc:
        raise GhError(_GH_NOT_FOUND) from exc
    if proc.returncode != 0:
        raise _gh_error_from_process(proc)
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GhError("invalid JSON from gh") from exc
    if not isinstance(parsed, list):
        raise GhError("invalid JSON from gh")
    return parsed


def _normalize_body(raw: object) -> tuple[str, bool]:
    if raw is None:
        return "", False
    text = raw if isinstance(raw, str) else str(raw)
    if len(text) <= _BODY_CHAR_LIMIT:
        return text, False
    return text[:_BODY_CHAR_LIMIT], True


def _normalize_labels(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    names: list[str] = []
    for item in raw:
        if isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str):
                names.append(name)
    return sorted(names)


def _normalize_author(raw: object) -> str:
    if isinstance(raw, dict):
        login = raw.get("login")
        if isinstance(login, str):
            return login
    return ""


def _parse_number(raw: object) -> int:
    if type(raw) is not int or raw <= 0:
        raise GhError("invalid issue or pull number")
    return raw


def _rows_to_items(rows: list[object], *, kind: str) -> list[SnapshotItem]:
    seen: set[int] = set()
    items: list[SnapshotItem] = []
    for row in rows:
        if not isinstance(row, dict):
            raise GhError("invalid row from gh")
        number = _parse_number(row.get("number"))
        if number in seen:
            raise GhError("duplicate number in gh list")
        seen.add(number)
        body, body_truncated = _normalize_body(row.get("body"))
        if kind == "issue":
            head_ref: str | None = None
            base_ref: str | None = None
            is_draft = False
        else:
            head_raw = row.get("headRefName")
            base_raw = row.get("baseRefName")
            head_ref = head_raw if isinstance(head_raw, str) else None
            base_ref = base_raw if isinstance(base_raw, str) else None
            is_draft = bool(row.get("isDraft"))
        title = row.get("title")
        url = row.get("url")
        created = row.get("createdAt")
        updated = row.get("updatedAt")
        items.append(
            SnapshotItem(
                kind=kind,
                number=number,
                title=title if isinstance(title, str) else "",
                url=url if isinstance(url, str) else "",
                body=body,
                bodyTruncated=body_truncated,
                author=_normalize_author(row.get("author")),
                labels=_normalize_labels(row.get("labels")),
                createdAt=created if isinstance(created, str) else "",
                updatedAt=updated if isinstance(updated, str) else "",
                headRefName=head_ref,
                baseRefName=base_ref,
                isDraft=is_draft,
            )
        )
    return items


def get_login(gh_runner: GhRunner | None = None) -> str:
    """Return the authenticated GitHub login via ``gh api user``."""
    runner = gh_runner if gh_runner is not None else _default_gh_runner
    try:
        proc = runner(["api", "user", "--jq", ".login"])
    except FileNotFoundError as exc:
        raise GhError(_GH_NOT_FOUND) from exc
    if proc.returncode != 0:
        raise _gh_error_from_process(proc)
    login = proc.stdout.strip()
    if not login:
        raise GhError("gh auth login")
    return login


def fetch_snapshot(
    owner: str,
    repo: str,
    config: ListenConfig,
    *,
    gh_runner: GhRunner | None = None,
) -> Snapshot:
    """Fetch open issues and pull requests for ``owner/repo``."""
    runner = gh_runner if gh_runner is not None else _default_gh_runner
    repo_slug = f"{owner}/{repo}"
    limit = str(config.openLimit)

    issues: list[SnapshotItem] = []
    pulls: list[SnapshotItem] = []
    issues_fetched = False
    pulls_fetched = False
    issues_truncated = False
    pulls_truncated = False

    if config.watchIssues:
        issue_argv = [
            "issue",
            "list",
            "--repo",
            repo_slug,
            "--state",
            "open",
            "--limit",
            limit,
            "--json",
            _ISSUE_JSON_FIELDS,
        ]
        issue_rows = _run_gh_json(issue_argv, gh_runner=runner)
        issues = _rows_to_items(issue_rows, kind="issue")
        issues_fetched = True
        if len(issue_rows) == config.openLimit:
            issues_truncated = True
            print(
                f"issue list truncated at {config.openLimit}",
                file=sys.stderr,
            )

    if config.watchPulls:
        pull_argv = [
            "pr",
            "list",
            "--repo",
            repo_slug,
            "--state",
            "open",
            "--limit",
            limit,
            "--json",
            _PULL_JSON_FIELDS,
        ]
        pull_rows = _run_gh_json(pull_argv, gh_runner=runner)
        pulls = _rows_to_items(pull_rows, kind="pull")
        pulls_fetched = True
        if len(pull_rows) == config.openLimit:
            pulls_truncated = True
            print(
                f"pull list truncated at {config.openLimit}",
                file=sys.stderr,
            )

    return Snapshot(
        issues=issues,
        pulls=pulls,
        issues_fetched=issues_fetched,
        pulls_fetched=pulls_fetched,
        issues_truncated=issues_truncated,
        pulls_truncated=pulls_truncated,
    )


# Production runner used as the default for ``listen_once``.
default_gh_runner = _default_gh_runner