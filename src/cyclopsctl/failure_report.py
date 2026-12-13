"""Actionable failure diagnostics for ``AgentRunError`` (agent run failures).

When an agent run ends with ``result.status == "error"`` the Cursor SDK often
returns an empty ``result``. The user is then left with only an agent id and a
run id. This module turns that into an actionable report by resolving the local
Cursor transcript on disk and summarizing the known failure context.
"""

from __future__ import annotations

import json
import os
import platform
import sys
import traceback
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cyclopsctl.bridge_store import is_backend_rejection_code
from cyclopsctl.runner import AgentRunError, looks_like_productive_run_drop
from cyclopsctl.state import (
    STATE_VERSION,
    RunStateStatus,
    default_state_path,
    read_state,
    write_atomic,
)
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.version import get_package_version

CURSOR_PROJECTS_DIRNAME = "projects"
AGENT_TRANSCRIPTS_DIRNAME = "agent-transcripts"

_NO_DETAIL = "(SDK returned no detail)"
_NO_TRANSCRIPT = "(local transcript not found)"

DEFAULT_TRANSCRIPT_TAIL = 8
_TOOL_DETAIL_KEYS = (
    "command",
    "path",
    "file_path",
    "target_file",
    "pattern",
    "glob_pattern",
    "query",
    "description",
)


def encode_project_slug(project_root: str | os.PathLike[str]) -> str:
    """Map a filesystem path to the Cursor ``.cursor/projects/<slug>`` name.

    Empirically: the absolute path has its drive ``:`` removed, path separators
    replaced with ``-``, the drive letter lowercased, and remaining case
    preserved. Examples (Windows):

    - ``g:\\DEV\\CursorOrchestrator`` -> ``g-DEV-CursorOrchestrator``
    - ``G:\\GAMEDESIGN\\test2`` -> ``g-GAMEDESIGN-test2``
    """
    abspath = os.path.abspath(os.fspath(project_root))
    drive, rest = os.path.splitdrive(abspath)
    drive_part = drive.replace(":", "").replace("\\", "-").replace("/", "-")
    rest_part = rest.replace("\\", "-").replace("/", "-")
    slug = f"{drive_part}{rest_part}"
    while "--" in slug:
        slug = slug.replace("--", "-")
    slug = slug.strip("-")
    if drive_part and slug:
        slug = slug[0].lower() + slug[1:]
    return slug


def _cursor_projects_dir(home: Path | None) -> Path:
    base = home if home is not None else Path.home()
    return base / ".cursor" / CURSOR_PROJECTS_DIRNAME


def _find_project_dir(projects_dir: Path, slug: str) -> Path | None:
    """Locate the project dir, tolerating drive-letter case differences."""
    direct = projects_dir / slug
    if direct.is_dir():
        return direct
    if not projects_dir.is_dir():
        return None
    slug_lower = slug.lower()
    for child in projects_dir.iterdir():
        if child.is_dir() and child.name.lower() == slug_lower:
            return child
    return None


def resolve_transcript_path(
    project_root: str | os.PathLike[str],
    agent_id: str | None,
    *,
    home: Path | None = None,
) -> Path | None:
    """Return the local Cursor JSONL transcript path for ``agent_id`` if present.

    Looks under ``<home>/.cursor/projects/<slug>/agent-transcripts/<agent_id>/
    <agent_id>.jsonl``. Returns ``None`` when ``agent_id`` is missing or no file
    exists on disk.
    """
    if not agent_id:
        return None
    projects_dir = _cursor_projects_dir(home)
    slug = encode_project_slug(project_root)
    project_dir = _find_project_dir(projects_dir, slug)
    if project_dir is None:
        return None
    candidate = (
        project_dir / AGENT_TRANSCRIPTS_DIRNAME / agent_id / f"{agent_id}.jsonl"
    )
    return candidate if candidate.is_file() else None


def _truncate(text: str, max_len: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1] + "…"


def _tool_use_detail(payload: object) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in _TOOL_DETAIL_KEYS:
        value = payload.get(key)
        if value:
            return _truncate(str(value), 100)
    return ""


def summarize_transcript_tail(
    transcript_path: str | os.PathLike[str],
    *,
    max_entries: int = DEFAULT_TRANSCRIPT_TAIL,
) -> list[str]:
    """Return human-readable lines describing the agent's last actions.

    Reads the local Cursor JSONL transcript and extracts the most recent
    assistant tool invocations (and any non-redacted prose) so a failure with
    an empty SDK ``result`` still shows what the agent was doing. Tool *results*
    are not present in the export, so this is a best-effort action trail.
    """
    try:
        raw = Path(transcript_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    entries: list[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict) or record.get("role") == "user":
            continue
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type")
            if block_type == "tool_use":
                name = str(block.get("name") or "tool")
                detail = _tool_use_detail(block.get("input"))
                entries.append(f"{name}{(': ' + detail) if detail else ''}")
            elif block_type == "text":
                text = " ".join(str(block.get("text") or "").split())
                if text and text != "[REDACTED]":
                    entries.append(f'"{_truncate(text, 160)}"')

    return entries[-max_entries:]


def format_failure_report(
    exc: AgentRunError,
    *,
    project_root: str | os.PathLike[str],
    home: Path | None = None,
) -> str:
    """Build a multi-line, actionable failure report for stderr.

    Includes the phase, agent/run ids, SDK detail (or an explicit "no detail"),
    the resolved local transcript path when it exists on disk, and the agent's
    last actions parsed from that transcript.
    """
    phase = exc.phase or "agent"
    header = f"Agent run failed during {phase} (kind={exc.kind.value}, exit {exc.exit_code})"
    lines = [header]

    if exc.agent_id:
        lines.append(f"  agent:      {exc.agent_id}")
    if exc.run_id:
        lines.append(f"  run:        {exc.run_id}")

    detail = (exc.result_detail or "").strip()
    lines.append(f"  detail:     {detail or _NO_DETAIL}")

    bridge_code = (getattr(exc, "bridge_error_code", None) or "").strip()
    if bridge_code:
        lines.append(f"  bridge:     {bridge_code}")
        if is_backend_rejection_code(bridge_code):
            lines.append(
                "              (the Cursor backend refused the run before the agent "
                "started; check login / API key / usage limits)"
            )

    diagnostic = (getattr(exc, "diagnostic_detail", None) or "").strip()
    if diagnostic:
        lines.append(f"  context:    {diagnostic}")

    instant_retries = int(getattr(exc, "instant_retries", 0) or 0)
    if instant_retries:
        lines.append(
            f"  recovery:   same prompt resent {instant_retries}x after instant rejections"
        )
    if getattr(exc, "same_agent_continued", False):
        lines.append("  recovery:   same-agent continue already attempted")
        if looks_like_productive_run_drop(exc):
            lines.append(
                "              (dropped mid-work; not retrying a fresh agent)"
            )

    transcript = resolve_transcript_path(project_root, exc.agent_id, home=home)
    lines.append(f"  transcript: {transcript if transcript is not None else _NO_TRANSCRIPT}")

    if transcript is not None:
        tail = summarize_transcript_tail(transcript)
        if tail:
            lines.append("  last activity (from transcript):")
            lines.extend(f"    - {entry}" for entry in tail)

    return "\n".join(lines)


_GIT_STATUS_MAX_BYTES = 4096
_INTERNAL_ERROR_LOG_PREFIX = "internal-error-"


def _utc_bundle_filename_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _cap_utf8_bytes(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    truncated = encoded[:max_bytes]
    while truncated and (truncated[-1] & 0xC0) == 0x80:
        truncated = truncated[:-1]
    suffix = b"\n...(git status truncated)\n"
    budget = max_bytes - len(suffix)
    if budget < 1:
        return truncated.decode("utf-8", errors="replace")
    body = encoded[:budget]
    while body and (body[-1] & 0xC0) == 0x80:
        body = body[:-1]
    return body.decode("utf-8", errors="replace") + suffix.decode("ascii")


def _default_git_status_short(project_root: Path) -> str:
    completed = run_text(
        ["git", "status", "--short"],
        cwd=str(project_root),
    )
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    combined = stdout
    if stderr.strip():
        combined = f"{stdout.rstrip()}\n{stderr}".rstrip() + "\n"
    if completed.returncode not in (0, 1):
        combined = f"{combined}(git status exited {completed.returncode})\n"
    return combined


def _resolve_run_context(
    state_path: Path,
    *,
    tag: str,
    task_id: str,
    phase: str,
) -> tuple[str, str, str]:
    resolved_tag = tag.strip()
    resolved_task_id = task_id.strip()
    resolved_phase = phase.strip()
    if resolved_tag and resolved_task_id and resolved_phase:
        return resolved_tag, resolved_task_id, resolved_phase

    result = read_state(state_path)
    if result.state is not None:
        state = result.state
        if not resolved_tag and state.tag:
            resolved_tag = state.tag
        if not resolved_task_id and state.task_id is not None:
            resolved_task_id = str(state.task_id)
        if not resolved_phase:
            resolved_phase = state.phase or ""
    return resolved_tag, resolved_task_id, resolved_phase


def _build_internal_error_bundle_text(
    exc: BaseException,
    *,
    project_root: Path,
    tag: str,
    task_id: str,
    phase: str,
    git_status: str,
) -> str:
    tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
    sections = [
        "cyclopsctl internal error",
        f"version: {get_package_version()}",
        f"project_root: {project_root.resolve()}",
        f"tag: {tag or '(unknown)'}",
        f"task_id: {task_id or '(unknown)'}",
        f"phase: {phase or '(unknown)'}",
        f"error_type: {type(exc).__name__}",
        "",
        "python:",
        f"  executable: {sys.executable}",
        f"  version: {platform.python_version()}",
        f"  platform: {platform.platform()}",
        "",
        "traceback:",
        "".join(tb_lines).rstrip(),
        "",
        "git status --short:",
        git_status.rstrip() or "(empty)",
        "",
    ]
    return "\n".join(sections)


def _load_state_object(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _persist_internal_error_failed_state(
    state_path: Path,
    *,
    project_root: Path,
    exc: BaseException,
    bundle_name: str,
    tag: str,
    task_id: str,
    phase: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    data = _load_state_object(state_path)
    data.setdefault("version", STATE_VERSION)
    data.setdefault("cycle_number", 0)
    data.setdefault("total_cycles", 0)
    data["phase"] = phase or str(data.get("phase") or "unknown")
    data["status"] = RunStateStatus.FAILED.value
    data["updated_at"] = now
    data["project_root"] = str(project_root.resolve())
    data["last_event"] = (
        f"internal error ({type(exc).__name__}); see .cyclopsctl/logs/{bundle_name}"
    )
    data["error_type"] = type(exc).__name__
    data["internal_error_bundle"] = bundle_name
    if tag:
        data["tag"] = tag
    if task_id:
        try:
            data["task_id"] = int(task_id)
        except ValueError:
            data["task_id"] = task_id
    write_atomic(state_path, json.dumps(data, indent=2, sort_keys=True))


def write_internal_error_bundle(
    project_root: Path,
    exc: BaseException,
    *,
    tag: str = "",
    task_id: str = "",
    phase: str = "",
    git_status_fn: Callable[[Path], str] | None = None,
    now_fn: Callable[[], str] | None = None,
) -> Path:
    """Write a crash bundle for an unhandled orchestrator-internal exception.

    Creates ``.cyclopsctl/logs/internal-error-<UTC-timestamp>.txt`` atomically,
    updates ``.cyclopsctl/state.json`` to ``failed`` with ``error_type`` and
    ``internal_error_bundle`` fields.
    """
    root = project_root.resolve()
    logs_dir = root / ".cyclopsctl" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_fn() if now_fn is not None else _utc_bundle_filename_timestamp()
    bundle_name = f"{_INTERNAL_ERROR_LOG_PREFIX}{stamp}.txt"
    bundle_path = logs_dir / bundle_name

    state_path = default_state_path(root)
    resolved_tag, resolved_task_id, resolved_phase = _resolve_run_context(
        state_path,
        tag=tag,
        task_id=task_id,
        phase=phase,
    )
    git_fn = git_status_fn if git_status_fn is not None else _default_git_status_short
    git_status = _cap_utf8_bytes(git_fn(root), _GIT_STATUS_MAX_BYTES)
    content = _build_internal_error_bundle_text(
        exc,
        project_root=root,
        tag=resolved_tag,
        task_id=resolved_task_id,
        phase=resolved_phase,
        git_status=git_status,
    )
    write_atomic(bundle_path, content)
    _persist_internal_error_failed_state(
        state_path,
        project_root=root,
        exc=exc,
        bundle_name=bundle_name,
        tag=resolved_tag,
        task_id=resolved_task_id,
        phase=resolved_phase,
    )
    return bundle_path


__all__ = [
    "encode_project_slug",
    "format_failure_report",
    "resolve_transcript_path",
    "summarize_transcript_tail",
    "write_internal_error_bundle",
]
