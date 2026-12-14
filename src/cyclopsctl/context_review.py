"""End-of-run mechanical check of topics, policy size, facts, and update steps."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cyclopsctl.memory import facts_path, load_facts, normalize_fact_text
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.prompt import extract_policy
from cyclopsctl.topics import (
    generate_topic_index_block,
    load_all_topics,
    read_topic_index,
    rewrite_topic_index_file,
)

logger = logging.getLogger(__name__)

_GUARDED_PATHS = (
    "ai-context.md",
    "current-handover-prompt.md",
    "update-handover-prompt.md",
    ".cyclopsctl/tasks/tasks.json",
)
_DIFF_STAT_LINE_CAP = 40
_TASK_ID_RE = re.compile(r"task (\S+)")
_OVER_BUDGET_TOPIC_RE = re.compile(r"topic (\S+) is ")

_ALWAYS_FACT_LIMIT = 4


@dataclass(frozen=True)
class Finding:
    kind: str
    detail: str


@dataclass(frozen=True)
class _Guard:
    snapshots: dict[str, bytes | None]
    porcelain_paths: frozenset[str]


def run_mechanical_check(
    project_root: Path,
    topics_dir: Path,
    ai_context_path: Path,
    config: Any,
    completed_task_records: list,
) -> list[Finding]:
    """Run the five mechanical context checks and return findings.

    When ``ai-context.md`` is absent and ``topics_dir`` has no files, there is
    nothing to review: print ``context review: clean`` and return ``[]``.
    """
    if not ai_context_path.is_file() and not _dir_has_files(topics_dir):
        print_review_line([])
        return []

    topics = load_all_topics(topics_dir)
    findings: list[Finding] = []

    for topic in topics:
        if topic.char_count > config.topic_max_chars:
            findings.append(
                Finding(
                    "over-budget",
                    f"topic {topic.id or topics_dir.name} is {topic.char_count} chars "
                    f"(limit {config.topic_max_chars})",
                )
            )

    if ai_context_path.is_file():
        text = ai_context_path.read_text(encoding="utf-8")
        policy = extract_policy(text, -1)
        if len(policy) > config.policy_max_chars:
            findings.append(
                Finding(
                    "over-budget",
                    f"allowlisted policy is {len(policy)} chars "
                    f"(limit {config.policy_max_chars})",
                )
            )
        expected = read_topic_index(generate_topic_index_block(topics))
        actual = read_topic_index(text)
        if actual is None or actual != expected:
            findings.append(
                Finding(
                    "index",
                    "topic index block is missing"
                    if actual is None
                    else "topic index block does not match topic files",
                )
            )
    elif topics:
        findings.append(Finding("index", "ai-context.md is missing"))

    for topic in topics:
        if topic.error is not None:
            label = topic.id or "topic"
            findings.append(Finding("invalid", f"{label}: {topic.error}"))

    findings.extend(_duplicate_findings(project_root, topics))
    if _always_fact_count(project_root) > _ALWAYS_FACT_LIMIT:
        findings.append(
            Finding(
                "over-budget",
                f"more than {_ALWAYS_FACT_LIMIT} facts are tagged always",
            )
        )

    for record in completed_task_records:
        topics_attached = _record_value(record, "topics")
        had_update = bool(_record_value(record, "had_update_step"))
        if topics_attached and not had_update:
            task_id = _record_value(record, "task_id")
            findings.append(
                Finding(
                    "no-update",
                    f"task {task_id} had topics attached and no update step",
                )
            )

    return findings


def print_review_line(findings: list[Finding]) -> None:
    """Print the single context-review summary line."""
    if not findings:
        print("context review: clean")
        return
    kinds = ", ".join(finding.kind for finding in findings)
    print(f"context review: {kinds}")


def _dir_has_files(topics_dir: Path) -> bool:
    if not topics_dir.is_dir():
        return False
    return any(path.is_file() for path in topics_dir.iterdir())


def _duplicate_findings(project_root: Path, topics: list) -> list[Finding]:
    facts = load_facts(facts_path(project_root))
    superseded = {item for fact in facts for item in fact.supersedes}
    bodies = [
        normalized
        for topic in topics
        if (normalized := normalize_fact_text(topic.body))
    ]
    if not bodies:
        return []
    findings: list[Finding] = []
    for fact in facts:
        if fact.id in superseded:
            continue
        key = normalize_fact_text(fact.text)
        if key and any(key in body for body in bodies):
            findings.append(
                Finding("duplicate", f"fact {fact.id} is already in a topic body")
            )
    return findings


def _always_fact_count(project_root: Path) -> int:
    facts = load_facts(facts_path(project_root))
    return sum(1 for fact in facts if "always" in {tag.lower() for tag in fact.tags})


def _record_value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record[name]
    return getattr(record, name)


def run_review_agent(
    findings: list[Finding],
    project_root: Path,
    topics_dir: Path,
    config: Any,
    is_git_worktree: bool,
    *,
    on_activity: Any = None,
    on_plan_update: Any = None,
    stop_requested: Any = None,
    on_agent_created: Any = None,
) -> bool:
    """Start one review agent when there is something to fix, then restore the guard.

    ``review == "off"`` prints the findings and does not start an agent.
    ``auto`` and ``always`` with an empty list return without starting.
    Agent errors, timeouts, and cancellations are logged and restored; they
    do not propagate. Returns ``True`` when no failure occurred.
    """
    if _review_mode(config) == "off":
        print_review_line(findings)
        return True
    if not findings:
        return True

    root = project_root.resolve()
    topics = topics_dir.resolve()
    prompt = _build_review_prompt(findings, root, topics, is_git_worktree)
    guard = _capture_guard(root, is_git_worktree)
    topics_before = _snapshot_tree(topics)
    try:
        _launch_review_agent(
            root,
            prompt,
            config,
            on_activity=on_activity,
            on_plan_update=on_plan_update,
            stop_requested=stop_requested,
            on_agent_created=on_agent_created,
        )
    except Exception as exc:
        logger.error("context review agent failed: %s", exc)
        _restore_guard(root, guard, is_git_worktree)
        return False
    _restore_guard(root, guard, is_git_worktree)
    rewrite_topic_index_file(root / "ai-context.md", topics)
    _commit_changed_topics(root, topics, topics_before, config, is_git_worktree)
    return True


def _review_mode(config: Any) -> str:
    if hasattr(config, "review"):
        return str(config.review)
    memory = getattr(config, "memory", None)
    if memory is not None and hasattr(memory, "review"):
        return str(memory.review)
    return "auto"


def _review_timeout_seconds(config: Any) -> int:
    if hasattr(config, "review_timeout_seconds"):
        return int(config.review_timeout_seconds)
    memory = getattr(config, "memory", None)
    if memory is not None and hasattr(memory, "review_timeout_seconds"):
        return int(memory.review_timeout_seconds)
    return 600


def _commit_per_task(config: Any) -> bool:
    if hasattr(config, "commit_per_task"):
        return bool(config.commit_per_task)
    git_cfg = getattr(config, "git", None)
    if git_cfg is not None and hasattr(git_cfg, "commit_per_task"):
        return bool(git_cfg.commit_per_task)
    return False


def _build_review_prompt(
    findings: list[Finding],
    project_root: Path,
    topics_dir: Path,
    is_git_worktree: bool,
) -> str:
    lines = [
        "Fix the findings listed below.",
        "Reply NONE when a listed file is already right.",
        "Edit only files under ai-context/topics/.",
        "Replace a fact only with `cyclopsctl memory add --supersedes`.",
        "Do not edit ai-context.md, docs, source, handovers, or the task store.",
        "Do not create a topic that is a module index or a copy of a doc.",
        "",
        "Findings:",
    ]
    for finding in findings:
        lines.append(f"- {finding.kind}: {finding.detail}")
        topic_file = _topic_file_for_finding(finding, topics_dir)
        if topic_file is not None:
            text = topic_file.read_text(encoding="utf-8")
            rel = topic_file.relative_to(project_root).as_posix()
            lines.append(f"Full text of {rel}:")
            lines.append(text.rstrip("\n"))
        if finding.kind == "no-update":
            lines.append(_no_update_context(finding, project_root, is_git_worktree))
    return "\n".join(lines) + "\n"


def _topic_file_for_finding(finding: Finding, topics_dir: Path) -> Path | None:
    if finding.kind not in {"over-budget", "invalid"}:
        return None
    topic_id: str | None = None
    if finding.kind == "over-budget":
        match = _OVER_BUDGET_TOPIC_RE.match(finding.detail)
        if match is not None:
            topic_id = match.group(1)
    else:
        topic_id = finding.detail.split(":", 1)[0].strip() or None
    if not topic_id:
        return None
    candidate = topics_dir / f"{topic_id}.md"
    if candidate.is_file():
        return candidate
    return None


def _no_update_context(finding: Finding, project_root: Path, is_git_worktree: bool) -> str:
    match = _TASK_ID_RE.search(finding.detail)
    task_id = match.group(1) if match is not None else ""
    task = _find_task(project_root, task_id) if task_id else None
    title = ""
    topic_ids: list[str] = []
    result_path = ""
    cloud = False
    if task is not None:
        title = str(task.get("title") or "")
        raw_topics = task.get("topics") or []
        if isinstance(raw_topics, list):
            topic_ids = [str(item) for item in raw_topics]
        cloud = task.get("executor") == "cloud"
        result_path = str(task.get("resultPath") or "")
    lines = [
        f"no-update task id: {task_id}",
        f"title: {title}",
        f"topic ids: {', '.join(topic_ids)}",
    ]
    if cloud:
        lines.append(f"result path: {result_path}")
    else:
        stat = _diff_stat(project_root) if is_git_worktree else ""
        lines.append("diff stat:")
        lines.append(stat or "(none)")
    return "\n".join(lines)


def _find_task(project_root: Path, task_id: str) -> dict[str, Any] | None:
    path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict):
        return None
    want = str(task_id)
    for body in document.values():
        if not isinstance(body, dict):
            continue
        tasks = body.get("tasks")
        if not isinstance(tasks, list):
            continue
        for task in tasks:
            if isinstance(task, dict) and str(task.get("id")) == want:
                return task
    return None


def _diff_stat(project_root: Path) -> str:
    completed = _run_git(project_root, ["git", "diff", "--stat"])
    if completed.returncode != 0:
        return ""
    rows = (completed.stdout or "").splitlines()
    return "\n".join(rows[:_DIFF_STAT_LINE_CAP])


def _launch_review_agent(
    project_root: Path,
    prompt: str,
    config: Any,
    *,
    on_activity: Any = None,
    on_plan_update: Any = None,
    stop_requested: Any = None,
    on_agent_created: Any = None,
) -> None:
    from cyclopsctl.models import COMPOSER_MODEL_ID
    from cyclopsctl.runner import RunBudget
    from cyclopsctl.sdk_bridge import ensure_bridge_timeout_covers
    from cursor_sdk import ModelSelection

    timeout = _review_timeout_seconds(config)
    ensure_bridge_timeout_covers(float(timeout))
    model = _review_model(config, composer_model_id=COMPOSER_MODEL_ID, selection_type=ModelSelection)
    agent = _create_review_agent(model=model, project_root=project_root)
    if on_agent_created is not None:
        agent_id = getattr(agent, "agent_id", "")
        if agent_id:
            on_agent_created(str(agent_id))
    budget = RunBudget(
        phase="context-review",
        deadline_seconds=float(timeout),
        idle_seconds=None,
    )
    send_kwargs: dict[str, Any] = {"budget": budget}
    if on_activity is not None:
        send_kwargs["on_activity"] = on_activity
    if on_plan_update is not None:
        send_kwargs["on_plan_update"] = on_plan_update
    if stop_requested is not None:
        send_kwargs["stop_requested"] = stop_requested
    _send_review_prompt(agent, prompt, **send_kwargs)


def _review_model(config: Any, *, composer_model_id: str, selection_type: type) -> Any:
    """Composer preset used for complexity scores 1–5.

    Fast tier is not resolved through a live model listing. When the routing
    tier asks for fast, log the standard-Composer fallback and use that id.
    """
    tier = "standard"
    routing = getattr(config, "routing", None)
    if routing is not None:
        tier = str(getattr(routing, "composer_tier", "standard") or "standard")
    normalized = tier.strip().lower()
    if normalized in {"", "standard"}:
        return selection_type(id=composer_model_id)
    if normalized == "fast":
        logger.warning(
            "Composer fast tier is not available on this account; "
            "falling back to standard Composer"
        )
        return selection_type(id=composer_model_id)
    return selection_type(id=tier.strip())


def _create_review_agent(*, model: Any, project_root: Path) -> Any:
    from cyclopsctl.sdk_bridge import create_local_agent

    return create_local_agent(
        model=model,
        project_root=project_root,
        setting_sources=[],
    )


def _send_review_prompt(
    agent: Any,
    prompt: str,
    *,
    budget: Any,
    on_activity: Any = None,
    on_plan_update: Any = None,
    stop_requested: Any = None,
) -> Any:
    from cyclopsctl.runner import send_and_wait

    extra: dict[str, Any] = {}
    if on_activity is not None:
        extra["on_activity"] = on_activity
    if on_plan_update is not None:
        extra["on_plan_update"] = on_plan_update
    if stop_requested is not None:
        extra["stop_requested"] = stop_requested
    return send_and_wait(agent, prompt, phase="context-review", budget=budget, **extra)


def _capture_guard(project_root: Path, is_git_worktree: bool) -> _Guard:
    snapshots: dict[str, bytes | None] = {}
    for rel in _GUARDED_PATHS:
        snapshots[rel] = _read_bytes(project_root / rel)
    listed: set[str] = set()
    if is_git_worktree:
        for rel, _status in _porcelain(project_root):
            listed.add(rel)
            if _is_under_topics(project_root, rel) or rel in snapshots:
                continue
            snapshots[rel] = _read_bytes(project_root / rel)
    return _Guard(snapshots=snapshots, porcelain_paths=frozenset(listed))


def _restore_guard(
    project_root: Path,
    guard: _Guard,
    is_git_worktree: bool,
) -> None:
    for rel, original in guard.snapshots.items():
        _write_back(project_root / rel, original)
    if not is_git_worktree:
        return
    for rel, status in _porcelain(project_root):
        if rel in guard.porcelain_paths or _is_under_topics(project_root, rel):
            continue
        if status == "??":
            _delete_path(project_root / rel)
        else:
            _run_git(project_root, ["git", "checkout", "--", rel])


def _commit_changed_topics(
    project_root: Path,
    topics_dir: Path,
    before: dict[str, bytes | None],
    config: Any,
    is_git_worktree: bool,
) -> None:
    if not is_git_worktree or not _commit_per_task(config):
        return
    after = _snapshot_tree(topics_dir)
    changed = _changed_topic_paths(project_root, before, after)
    if not changed:
        return
    from cyclopsctl.task_commit import (
        TaskCommitError,
        TaskCommitPlan,
        commit_staged_plan,
        git_author_ident_configured,
    )

    if not git_author_ident_configured(project_root):
        return
    plan = TaskCommitPlan(
        stage_paths=tuple(changed),
        breaches=(),
        subject="Review project context",
        body="Review project context",
    )
    try:
        completed = commit_staged_plan(project_root, plan)
    except TaskCommitError as exc:
        logger.error("context review commit failed: %s", exc)
        return
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        logger.error("context review commit failed: %s", detail or completed.returncode)


def _snapshot_tree(topics_dir: Path) -> dict[str, bytes | None]:
    snapshots: dict[str, bytes | None] = {}
    if not topics_dir.is_dir():
        return snapshots
    for path in topics_dir.rglob("*"):
        if path.is_file():
            snapshots[path.resolve().as_posix()] = path.read_bytes()
    return snapshots


def _changed_topic_paths(
    project_root: Path,
    before: dict[str, bytes | None],
    after: dict[str, bytes | None],
) -> list[str]:
    keys = set(before) | set(after)
    changed: list[str] = []
    root = project_root.resolve()
    for key in sorted(keys):
        if before.get(key) == after.get(key):
            continue
        path = Path(key)
        try:
            rel = path.resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        changed.append(rel)
    return changed


def _porcelain(project_root: Path) -> list[tuple[str, str]]:
    completed = _run_git(project_root, ["git", "status", "--porcelain", "-uall"])
    if completed.returncode != 0:
        return []
    listed: list[tuple[str, str]] = []
    for line in (completed.stdout or "").splitlines():
        if len(line) < 4:
            continue
        path = _porcelain_path(line)
        if path:
            listed.append((path, line[:2]))
    return listed


def _porcelain_path(line: str) -> str:
    path = line[3:].strip().strip('"')
    if " -> " in path:
        path = path.split(" -> ", 1)[1].strip().strip('"')
    return path.replace("\\", "/")


def _is_under_topics(project_root: Path, rel: str) -> bool:
    normalized = rel.replace("\\", "/").strip("/")
    if normalized == "ai-context/topics" or normalized.startswith("ai-context/topics/"):
        return True
    candidate = (project_root / normalized).resolve()
    topics = (project_root / "ai-context" / "topics").resolve()
    try:
        candidate.relative_to(topics)
    except ValueError:
        return False
    return True


def _read_bytes(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def _write_back(path: Path, original: bytes | None) -> None:
    if original is None:
        if path.is_file() or path.is_symlink():
            path.unlink()
        return
    current = _read_bytes(path)
    if current == original:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(original)


def _delete_path(path: Path) -> None:
    if path.is_file() or path.is_symlink():
        path.unlink()
        return
    if path.is_dir():
        import shutil

        shutil.rmtree(path)


def _run_git(project_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return run_text(
            args,
            cwd=str(project_root),
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.error("git command failed: %s", exc)
        return subprocess.CompletedProcess(args, 1, "", str(exc))
