"""Cloud executor paths and per-task attempt records under ``.cyclopsctl/cloud/``."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

logger = logging.getLogger(__name__)

from cyclopsctl.config import DEFAULT_RETRY_BACKOFF_SECONDS, CloudConfig
from cyclopsctl.git_summary import _is_orchestrator_state_line
from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.backend import CloudBriefInjection, prepend_cloud_brief_context
from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR, default_result_path
from cyclopsctl.tasks.store import TaskStore
from cyclopsctl.verification import verification_command_from_handover

_DEPENDENCY_RESULT_MAX_CHARS = 20_000
_DEPENDENCY_CUT_NOTE = "[cut at 20000 characters]"
_NO_VERIFICATION_COMMAND = "No verification command is defined."


@dataclass(frozen=True)
class PreconditionFailure:
    """Cloud run blocked before any SDK call."""

    reason: str
    advice: str


CLOUD_DISABLED_REASON = "cloud executor is not enabled"
CLOUD_DISABLED_ADVICE = "set [cloud] enabled = true in cyclopsctl.toml"


def cloud_disabled_failure() -> PreconditionFailure:
    """Failure used when ``[cloud] enabled`` is false."""
    return PreconditionFailure(reason=CLOUD_DISABLED_REASON, advice=CLOUD_DISABLED_ADVICE)


@dataclass(frozen=True)
class PreconditionCheck:
    """One cloud precondition row for the run window."""

    name: str
    ok: bool
    detail: str = ""
    advice: str = ""


@dataclass(frozen=True)
class RepoInfo:
    """Git metadata collected when ``needsRepo`` preconditions pass."""

    head_sha: str
    repo_url: str
    published_paths: tuple[str, ...] = ()
    branch: str = ""


CURSOR_GITHUB_INTEGRATIONS = "https://cursor.com/dashboard?tab=integrations"
CLOUD_PUBLISH_WARNING = (
    "The project must be on GitHub. Before the cloud agent starts, this run "
    "commits and pushes outstanding project files so the agent sees the current "
    "code. Files under .cyclopsctl and .env stay uncommitted. Cursor sees the "
    "repository through the Cursor GitHub app, which must be granted access to "
    "a private repository."
)
_PUBLISH_COMMIT_MESSAGE = "Publish local work for the cloud agent."
_SECRET_FILENAMES = frozenset({"credentials.json", "id_rsa"})


def format_precondition_check(check: PreconditionCheck) -> str:
    """One operator line for a precondition row."""
    if check.ok:
        return check.name
    text = check.name
    if check.detail:
        text = f"{text}: {check.detail}"
    if check.advice:
        text = f"{text}; {check.advice}"
    return text


def format_precondition_summary(checks: Sequence[PreconditionCheck]) -> str:
    """Dry-run summary: ``preconditions: ok`` or the first failed row."""
    failed = next((check for check in checks if not check.ok), None)
    if failed is None:
        return "preconditions: ok"
    if failed.advice:
        return f"preconditions: {failed.detail}; {failed.advice}"
    return f"preconditions: {failed.detail}"


def _enabled_check(cloud_config: CloudConfig) -> PreconditionCheck:
    if cloud_config.is_configured():
        return PreconditionCheck(name="[cloud] enabled", ok=True)
    return PreconditionCheck(
        name="[cloud] enabled",
        ok=False,
        detail=CLOUD_DISABLED_REASON,
        advice=CLOUD_DISABLED_ADVICE,
    )


def _run_git_command(
    run_git: Callable[..., subprocess.CompletedProcess[str]],
    args: list[str],
    root: Path,
    *,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {"cwd": root, "capture_output": True, "text": True}
    if timeout is not None:
        kwargs["timeout"] = timeout
    if env is not None:
        kwargs["env"] = env
    try:
        return run_git(args, **kwargs)
    except OSError as exc:
        return subprocess.CompletedProcess(args, 127, "", str(exc))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "git timed out")


def _git_text(completed: subprocess.CompletedProcess[str]) -> str:
    return f"{completed.stderr or ''}\n{completed.stdout or ''}".lower()


def _repo_checks(
    project_root: Path,
    run_git: Callable[..., subprocess.CompletedProcess[str]],
    *,
    stop_on_failure: bool,
) -> tuple[list[PreconditionCheck], RepoInfo | None]:
    """Git checks for a ``needsRepo`` task.

    ``stop_on_failure`` matches ``check_preconditions``: the first blocking git
    result ends the walk. The dashboard list keeps going after a dirty tree so
    a missing push is visible in the same run.
    """
    root = project_root.resolve()
    checks: list[PreconditionCheck] = []
    origin = _run_git_command(run_git, ["git", "remote", "get-url", "origin"], root)
    if origin.returncode != 0:
        blob = _git_text(origin)
        if "not a git repository" in blob:
            checks.append(
                PreconditionCheck(
                    name="git repository",
                    ok=False,
                    detail="not a git repository",
                    advice="create a git repo, commit, and push, then run again",
                )
            )
            return checks, None
        if (
            origin.returncode == 127
            or "cannot find the file" in blob
            or "no such file or directory" in blob
        ):
            checks.append(
                PreconditionCheck(
                    name="git",
                    ok=False,
                    detail="git is not available",
                    advice="install git, then run again",
                )
            )
            return checks, None
        checks.append(
            PreconditionCheck(
                name="origin remote",
                ok=False,
                detail="no origin remote",
                advice="add an origin remote and push, then run again",
            )
        )
        return checks, None

    checks.append(PreconditionCheck(name="origin remote", ok=True))
    origin_url = (origin.stdout or "").strip()

    status = _run_git_command(
        run_git,
        ["git", "status", "--porcelain", "--untracked-files=all"],
        root,
    )
    if status.returncode == 0:
        dirty_lines = [
            line
            for line in (status.stdout or "").splitlines()
            if line.strip()
            and not _is_orchestrator_state_line(line)
            and not _is_secret_path(_porcelain_path(line))
        ]
        if dirty_lines:
            count = len(dirty_lines)
            noun = "change" if count == 1 else "changes"
            checks.append(
                PreconditionCheck(
                    name="working tree",
                    ok=False,
                    detail=f"{count} uncommitted {noun}",
                    advice="this run commits and pushes project files before the cloud agent",
                )
            )
            if stop_on_failure:
                return checks, None
        else:
            checks.append(PreconditionCheck(name="working tree", ok=True))

    branches = _run_git_command(
        run_git,
        ["git", "branch", "-r", "--contains", "HEAD"],
        root,
    )
    on_origin = branches.returncode == 0 and any(
        line.strip().startswith("origin/") for line in (branches.stdout or "").splitlines()
    )
    if not on_origin:
        checks.append(
            PreconditionCheck(
                name="HEAD on origin",
                ok=False,
                detail="HEAD is not on the remote",
                advice="this run pushes before the cloud agent",
            )
        )
        return checks, None

    head = _run_git_command(run_git, ["git", "rev-parse", "HEAD"], root)
    if head.returncode != 0:
        checks.append(
            PreconditionCheck(
                name="HEAD on origin",
                ok=False,
                detail="HEAD is not on the remote",
                advice="push, then run again",
            )
        )
        return checks, None

    checks.append(PreconditionCheck(name="HEAD on origin", ok=True))
    return checks, RepoInfo(
        head_sha=(head.stdout or "").strip(),
        repo_url=normalize_repo_url(origin_url),
        branch=_current_branch_name(run_git, root),
    )


def _current_branch_name(
    run_git: Callable[..., subprocess.CompletedProcess[str]],
    root: Path,
) -> str:
    """Current branch, or ``""`` when the checkout is detached or unknown."""
    shown = _run_git_command(run_git, ["git", "rev-parse", "--abbrev-ref", "HEAD"], root)
    if shown.returncode != 0:
        return ""
    name = (shown.stdout or "").strip()
    if not name or name == "HEAD":
        return ""
    return name


def _starting_ref(repo_info: RepoInfo) -> str:
    """Ref Cursor should clone.

    A full commit SHA is rejected with "Failed to verify existence of commit"
    even after GitHub has the commit. A branch name resolves to that same tip.
    """
    branch = repo_info.branch.strip()
    if branch and branch != "HEAD":
        return branch
    return repo_info.head_sha


def normalize_repo_url(url: str) -> str:
    """Rewrite SSH or credential-bearing remotes to a plain ``https://`` URL."""
    raw = url.strip()
    if raw.startswith("git@") and ":" in raw:
        host_path = raw[4:]
        host, _, repo_path = host_path.partition(":")
        repo_path = repo_path.removesuffix(".git")
        return f"https://{host}/{repo_path}"

    if raw.startswith("ssh://"):
        parsed = urlparse(raw)
        host = parsed.hostname or ""
        repo_path = (parsed.path or "").lstrip("/").removesuffix(".git")
        return f"https://{host}/{repo_path}"

    parsed = urlparse(raw)
    host = parsed.hostname or ""
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    repo_path = (parsed.path or "").removesuffix(".git")
    return urlunparse(("https", host, repo_path, "", "", ""))


def list_precondition_checks(
    task: Mapping[str, Any],
    cloud_config: CloudConfig,
    project_root: Path,
    *,
    run_git: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[PreconditionCheck]:
    """Every cloud precondition, including ones after the first failure.

    ``[cloud] enabled`` is always first. A ``needsRepo`` task also reports
    origin, a clean tree, and whether ``HEAD`` is on ``origin``, even when the
    executor is off. ``check_preconditions`` still stops at the first failure
    and does not run git until the executor is enabled.
    """
    checks = [_enabled_check(cloud_config)]
    if not bool(task.get("needsRepo")):
        return checks
    repo_checks, _repo = _repo_checks(project_root, run_git, stop_on_failure=False)
    checks.extend(repo_checks)
    return checks


def _git_failure_text(completed: subprocess.CompletedProcess[str]) -> str:
    text = " ".join((completed.stderr or completed.stdout or "").split())
    if len(text) > 180:
        text = text[:177] + "..."
    return text or f"git exited {completed.returncode}"


def _porcelain_path(line: str) -> str:
    path = line[3:].strip().strip('"')
    if " -> " in path:
        path = path.split(" -> ", 1)[1].strip().strip('"')
    return path.replace("\\", "/")


def _is_secret_path(path: str) -> bool:
    name = Path(path).name
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name in _SECRET_FILENAMES:
        return True
    return name.endswith((".pem", ".key"))


def _publishable_paths(status_stdout: str) -> list[str]:
    paths: list[str] = []
    for line in status_stdout.splitlines():
        if not line.strip() or _is_orchestrator_state_line(line):
            continue
        path = _porcelain_path(line)
        if not path or _is_secret_path(path):
            continue
        paths.append(path)
    return paths


def _is_github_origin(url: str) -> bool:
    host = (urlparse(normalize_repo_url(url)).hostname or "").lower()
    return host == "github.com" or host.endswith(".github.com")


def _push_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "Never"
    return env


def _head_is_on_origin(
    run_git: Callable[..., subprocess.CompletedProcess[str]],
    root: Path,
) -> bool:
    branches = _run_git_command(
        run_git,
        ["git", "branch", "-r", "--contains", "HEAD"],
        root,
    )
    return branches.returncode == 0 and any(
        line.strip().startswith("origin/") for line in (branches.stdout or "").splitlines()
    )


def publish_repo_for_cloud(
    project_root: Path,
    *,
    run_git: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> PreconditionFailure | RepoInfo:
    """Commit and push project files, then return the commit the cloud agent should use.

    ``.cyclopsctl`` and secret files such as ``.env`` are left uncommitted.
    A non-GitHub origin is a failure and is not pushed.
    """
    root = project_root.resolve()
    origin = _run_git_command(run_git, ["git", "remote", "get-url", "origin"], root)
    if origin.returncode != 0:
        checks, _repo = _repo_checks(root, run_git, stop_on_failure=True)
        for check in checks:
            if not check.ok:
                return PreconditionFailure(reason=check.detail, advice=check.advice)
        return PreconditionFailure(
            reason="no origin remote",
            advice="add an origin remote and push, then run again",
        )

    origin_url = (origin.stdout or "").strip()
    if not _is_github_origin(origin_url):
        return PreconditionFailure(
            reason="origin is not a GitHub repository",
            advice="add a GitHub origin and push, then run again",
        )

    status = _run_git_command(
        run_git,
        ["git", "status", "--porcelain", "--untracked-files=all"],
        root,
    )
    paths = _publishable_paths(status.stdout or "") if status.returncode == 0 else []
    on_origin = _head_is_on_origin(run_git, root)
    if paths:
        from cyclopsctl.task_commit import git_add_commands

        for add_args in git_add_commands(paths):
            added = _run_git_command(
                run_git,
                add_args,
                root,
                timeout=60,
            )
            if added.returncode != 0:
                return PreconditionFailure(
                    reason=f"could not stage project files: {_git_failure_text(added)}",
                    advice="fix the git error, then run again",
                )
        committed = _run_git_command(
            run_git,
            ["git", "commit", "-m", _PUBLISH_COMMIT_MESSAGE],
            root,
            timeout=60,
        )
        if committed.returncode != 0 and "nothing to commit" not in _git_failure_text(committed).lower():
            return PreconditionFailure(
                reason=f"could not commit project files: {_git_failure_text(committed)}",
                advice="fix the git error, then run again",
            )
    if paths or not on_origin:
        pushed = _run_git_command(
            run_git,
            ["git", "push", "-u", "origin", "HEAD"],
            root,
            timeout=120,
            env=_push_env(),
        )
        if pushed.returncode != 0:
            return PreconditionFailure(
                reason=f"could not push to GitHub: {_git_failure_text(pushed)}",
                advice="fix the git push error, then run again",
            )

    checks, repo = _repo_checks(root, run_git, stop_on_failure=True)
    for check in checks:
        if not check.ok:
            return PreconditionFailure(reason=check.detail, advice=check.advice)
    if repo is None:
        return PreconditionFailure(
            reason="HEAD is not on the remote",
            advice="push, then run again",
        )
    return RepoInfo(
        head_sha=repo.head_sha,
        repo_url=repo.repo_url,
        published_paths=tuple(paths),
        branch=repo.branch,
    )


def check_preconditions(
    task: Mapping[str, Any],
    cloud_config: CloudConfig,
    project_root: Path,
    *,
    run_git: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> PreconditionFailure | RepoInfo | None:
    """Return a failure, repo metadata on ``needsRepo`` success, or ``None`` when no git is required."""
    enabled = _enabled_check(cloud_config)
    if not enabled.ok:
        return PreconditionFailure(reason=enabled.detail, advice=enabled.advice)

    if not bool(task.get("needsRepo")):
        return None

    return publish_repo_for_cloud(project_root, run_git=run_git)


@dataclass(frozen=True)
class CloudPaths:
    """Relative paths under the project root for cloud briefs, results, and records."""

    project_root: Path
    tag: str

    def brief_path(self, task_id: int | str) -> str:
        return f".cyclopsctl/cloud/briefs/{self.tag}/{task_id}.md"

    def default_result_path(self, task_id: int | str) -> str:
        return f".cyclopsctl/cloud/results/{self.tag}/{task_id}.md"

    def record_path(self, task_id: int | str) -> str:
        return f".cyclopsctl/cloud/tasks/{self.tag}/{task_id}.json"


@dataclass
class CloudTaskRecord:
    """On-disk JSON state for a single cloud task attempt."""

    idempotency_key: str = ""
    started_at: str = ""
    commit: str | None = None
    agent_id: str = ""
    run_id: str = ""
    status: str = ""
    completed_at: str = ""
    last_error: str = ""
    branch: str = ""

    def is_open_attempt(self) -> bool:
        if not self.idempotency_key:
            return False
        return not self.completed_at and not self.last_error

    @classmethod
    def new_attempt(cls, commit: str | None = None) -> CloudTaskRecord:
        return cls(
            idempotency_key=str(uuid4()),
            started_at=datetime.now(timezone.utc).isoformat(),
            commit=commit,
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "idempotency_key": self.idempotency_key,
            "started_at": self.started_at,
            "agent_id": self.agent_id,
            "run_id": self.run_id,
            "status": self.status,
            "completed_at": self.completed_at,
            "last_error": self.last_error,
            "branch": self.branch,
        }
        if self.commit is not None:
            payload["commit"] = self.commit
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CloudTaskRecord:
        commit = data.get("commit")
        if commit is not None and not isinstance(commit, str):
            raise ValueError("commit must be a string when present")
        return cls(
            idempotency_key=_str_field(data, "idempotency_key"),
            started_at=_str_field(data, "started_at"),
            commit=commit,
            agent_id=_str_field(data, "agent_id"),
            run_id=_str_field(data, "run_id"),
            status=_str_field(data, "status"),
            completed_at=_str_field(data, "completed_at"),
            last_error=_str_field(data, "last_error"),
            branch=_str_field(data, "branch"),
        )


def _str_field(data: dict[str, Any], key: str) -> str:
    raw = data.get(key, "")
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ValueError(f"{key} must be a string")
    return raw


def load_record(path: Path) -> CloudTaskRecord | None:
    """Load a cloud task record from ``path``, or ``None`` when the file is absent."""
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("cloud task record must be a JSON object")
    return CloudTaskRecord.from_dict(data)


def save_record(path: Path, record: CloudTaskRecord) -> None:
    """Persist ``record`` to ``path`` with an atomic write."""
    write_atomic(path, json.dumps(record.to_dict(), indent=2) + "\n")


def write_result(path: Path, text: str) -> None:
    """Write cloud task result text to ``path`` (creates parent directories)."""
    write_atomic(path, text)


def write_brief(path: Path, text: str) -> None:
    """Write cloud brief markdown to ``path`` (creates parent directories)."""
    write_atomic(path, text)


def _task_index(store: TaskStore, tag: str) -> dict[int, dict[str, Any]]:
    index: dict[int, dict[str, Any]] = {}
    for record in store.load_tag_tasks(tag):
        raw_id = record.get("id")
        if isinstance(raw_id, bool):
            continue
        if isinstance(raw_id, int):
            index[raw_id] = record
        elif isinstance(raw_id, str) and raw_id.isdigit():
            index[int(raw_id)] = record
    return index


def _normalize_dependency_id(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


def _strip_text(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        return str(value).strip()
    return value.strip()


def _resolve_brief_verification_command(
    verification_command: str | None,
    project_root: Path,
) -> str:
    if verification_command is not None and verification_command.strip():
        return verification_command.strip()
    handover = project_root / "current-handover-prompt.md"
    from_handover = verification_command_from_handover(handover)
    if from_handover:
        return from_handover
    return _NO_VERIFICATION_COMMAND


def _dependency_result_text(
    project_root: Path,
    *,
    tag: str,
    dep: dict[str, Any],
) -> str:
    dep_id = dep.get("id")
    rel = dep.get("resultPath")
    if not isinstance(rel, str) or not rel.strip():
        rel = default_result_path(tag, dep_id if dep_id is not None else "?")
    path = project_root / rel
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    if len(text) > _DEPENDENCY_RESULT_MAX_CHARS:
        return text[:_DEPENDENCY_RESULT_MAX_CHARS] + "\n\n" + _DEPENDENCY_CUT_NOTE
    return text


def _is_done_cloud_task(record: dict[str, Any]) -> bool:
    if record.get("status") != "done":
        return False
    return record.get("executor") == CLOUD_EXECUTOR


def build_brief(
    task: Mapping[str, Any],
    store: TaskStore,
    cloud_paths: CloudPaths,
    *,
    commit: str | None = None,
    verification_command: str | None = None,
    readme_relpath: str = "README.md",
    brief_injection: CloudBriefInjection | None = None,
) -> str:
    """Assemble the markdown prompt for a cloud agent (no absolute local paths)."""
    root = cloud_paths.project_root.resolve()
    root_str = str(root)
    tag = cloud_paths.tag

    title = _strip_text(task.get("title")) or "Untitled task"
    description = _strip_text(task.get("description"))
    details = _strip_text(task.get("details"))
    test_strategy = _strip_text(task.get("testStrategy"))
    manual_verification = _strip_text(task.get("manualVerification"))

    parts: list[str] = [f"# {title}"]
    if description:
        parts.append(description)
    if details:
        parts.append(details)

    if test_strategy or manual_verification:
        parts.append("## What the result must show")
        if test_strategy:
            parts.append(test_strategy)
        if manual_verification:
            parts.append(manual_verification)

    if bool(task.get("needsRepo")):
        sha = (commit or "").strip()
        verify_cmd = _resolve_brief_verification_command(verification_command, root)
        parts.append("## Repository")
        parts.append(
            f"The repository is cloned at commit `{sha}`. "
            f"See `{readme_relpath}` for install steps."
        )
        parts.append(f"Verification command: {verify_cmd}")

    by_id = _task_index(store, tag)
    dep_blocks: list[str] = []
    for raw_dep in task.get("dependencies") or []:
        dep_id = _normalize_dependency_id(raw_dep)
        if dep_id is None:
            continue
        dep = by_id.get(dep_id)
        if dep is None or not _is_done_cloud_task(dep):
            continue
        dep_title = _strip_text(dep.get("title")) or f"Task {dep_id}"
        body = _dependency_result_text(root, tag=tag, dep=dep)
        dep_blocks.append(f"### {dep_title}\n\n{body}".rstrip())

    if dep_blocks:
        parts.append("## Results from earlier cloud tasks")
        parts.extend(dep_blocks)

    parts.append("## Rules")
    parts.append(
        "- Do not commit, push, or open a pull request.\n"
        "- Only the last message is kept, so it must be the complete report "
        "and start with a one-paragraph summary."
    )

    text = "\n\n".join(parts).strip() + "\n"
    if root_str in text:
        text = text.replace(root_str, "")
    if brief_injection is not None:
        text = prepend_cloud_brief_context(
            text,
            project_root=cloud_paths.project_root,
            tag=tag,
            task=task,
            injection=brief_injection,
        )
        if root_str in text:
            text = text.replace(root_str, "")
    return text


SdkFn = Callable[..., Any]
SleepFn = Callable[[float], None]
MonotonicFn = Callable[[], float]
StopRequestedFn = Callable[[], bool]


def _leave_cloud_run_running(record: CloudTaskRecord, logger: Any) -> None:
    run_id = (record.run_id or "").strip()
    if run_id:
        logger.info(
            "cloud run %s left running; the next run will reattach",
            run_id,
        )


@dataclass
class CloudSdk:
    """Injectable Cursor SDK operations for cloud agents.

    ``real`` is the only path that imports ``cursor_sdk``.
    """

    create_agent: SdkFn
    send: SdkFn
    get_run: SdkFn
    cancel_run: SdkFn
    resume_agent: SdkFn
    list_runs: SdkFn

    @classmethod
    def real(cls, client: Any) -> CloudSdk:
        """Bind SDK classmethods to ``client`` without importing at module load."""
        from cursor_sdk import Agent

        def create_agent(**kwargs: Any) -> Any:
            return Agent.create(client=client, **kwargs)

        def send(agent: Any, message: Any, *args: Any, **kwargs: Any) -> Any:
            return agent.send(message, *args, **kwargs)

        def get_run(run_id: str, options: Mapping[str, Any] | None = None) -> Any:
            return Agent.get_run(run_id, options, client=client)

        def cancel_run(run_id: str, *, agent_id: str | None = None) -> Any:
            return Agent.cancel_run(run_id, client=client, agent_id=agent_id)

        def resume_agent(agent_id: str, options: Mapping[str, Any] | None = None) -> Any:
            return Agent.resume(agent_id, options, client=client)

        def list_runs(agent_id: str, options: Mapping[str, Any] | None = None) -> Any:
            return Agent.list_runs(agent_id, options, client=client)

        return cls(
            create_agent=create_agent,
            send=send,
            get_run=get_run,
            cancel_run=cancel_run,
            resume_agent=resume_agent,
            list_runs=list_runs,
        )


def build_create_kwargs(
    task: Mapping[str, Any],
    tag: str,
    cloud_config: CloudConfig,
    record: CloudTaskRecord,
    repo_info: RepoInfo | None,
    *,
    repository_cls: Callable[..., Any] | None = None,
    cloud_options_cls: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Keyword arguments for ``Agent.create`` from a task and its attempt record."""
    if repository_cls is None or cloud_options_cls is None:
        from cursor_sdk import CloudAgentOptions, CloudRepository

        repository_cls = repository_cls or CloudRepository
        cloud_options_cls = cloud_options_cls or CloudAgentOptions

    if bool(task.get("needsRepo")):
        if repo_info is None:
            raise ValueError("needsRepo task requires repo_info")
        repos: list[Any] = [
            repository_cls(url=repo_info.repo_url, starting_ref=_starting_ref(repo_info))
        ]
    else:
        repos = []

    kwargs: dict[str, Any] = {
        "name": f"cyclopsctl {tag} task {task.get('id')}",
        "idempotency_key": record.idempotency_key,
        "model": (cloud_config.model or "").strip() or default_cloud_model(),
        "cloud": cloud_options_cls(
            repos=repos,
            auto_create_pr=False,
            work_on_current_branch=False,
        ),
        "setting_sources": [],
    }
    return kwargs


def default_cloud_model() -> Any:
    """Grok 4.7 at high effort, not the fast tier.

    ``Agent.create`` rejects a cloud agent that omits ``model``. A blank
    ``[cloud] model`` uses this selection. An explicit model string is passed
    through unchanged.
    """
    from cursor_sdk import ModelParameterValue, ModelSelection

    return ModelSelection(
        id="grok-4.7",
        params=(
            ModelParameterValue(id="effort", value="high"),
            ModelParameterValue(id="fast", value="false"),
        ),
    )


def _is_retryable_sdk_error(exc: BaseException) -> bool:
    if getattr(exc, "is_retryable", False):
        return True
    return type(exc).__name__ == "RateLimitError"


# Cursor checks ``starting_ref`` through its GitHub connection. github.com can
# already show the commit while that check still says the ref does not exist.
_COMMIT_VISIBLE_WAITS = (3.0, 5.0, 8.0, 10.0)


def _commit_not_visible(exc: BaseException) -> bool:
    text = str(exc).lower()
    return (
        "failed to verify existence of commit" in text
        or "failed to verify existence of branch" in text
    )


def _branch_not_visible(exc: BaseException) -> bool:
    return "failed to verify existence of branch" in str(exc).lower()


def _should_retry_ref(exc: BaseException, index: int) -> bool:
    """Retry only a commit SHA that GitHub may not have listed yet.

    A missing branch is answered immediately. ``main`` is not waiting on
    replication; Cursor's GitHub app cannot see the repository.
    """
    if _branch_not_visible(exc) or not _commit_not_visible(exc):
        return False
    return index < len((0.0, *_COMMIT_VISIBLE_WAITS)) - 1


def _github_access_message(repo_info: RepoInfo | None) -> str:
    """What to tell an operator when Cursor cannot see a ref git already has.

    GitHub answers an unauthorized app as if the branch did not exist. A
    private repository that ``git push`` can update still fails this check
    until the Cursor GitHub app is granted access.
    """
    if repo_info is not None:
        ref = _starting_ref(repo_info)
        target = f"{ref} on {repo_info.repo_url}" if ref else repo_info.repo_url
    else:
        target = "this repository"
    return (
        f"Error: Cursor cannot see {target}. The commit is on GitHub. "
        "A cloud agent reads the repository through the Cursor GitHub app. "
        "Grant this repository to that app at "
        f"{CURSOR_GITHUB_INTEGRATIONS}, then run again."
    )


def _retry_wait(exc: BaseException, backoff_seconds: Sequence[float], attempt: int) -> float:
    retry_after = getattr(exc, "retry_after", None)
    if retry_after is not None and retry_after != "":
        return float(retry_after)
    if not backoff_seconds:
        return 0.0
    index = min(attempt, len(backoff_seconds) - 1)
    return float(backoff_seconds[index])


def call_with_retry(
    fn: Callable[[], Any],
    *,
    deadline: float,
    backoff_seconds: Sequence[float],
    sleep: SleepFn,
    logger: Any,
    monotonic: MonotonicFn = time.monotonic,
) -> Any:
    """Call ``fn`` until it succeeds, the error is final, or ``deadline`` passes.

    ``deadline`` is a ``time.monotonic`` timestamp. Retryable errors (``is_retryable``
    or ``RateLimitError``) wait ``retry_after`` when set, otherwise the next
    ``backoff_seconds`` value.
    """
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as exc:
            if not _is_retryable_sdk_error(exc):
                raise
            if monotonic() >= deadline:
                raise
            wait = _retry_wait(exc, backoff_seconds, attempt)
            logger.warning(
                "cloud sdk call failed (%s); retrying in %s seconds",
                describe_sdk_error(exc, logger=logger),
                wait,
            )
            sleep(wait)
            attempt += 1


def describe_sdk_error(exc: BaseException, *, logger: Any | None = None) -> str:
    """Format an SDK error, appending ``help_url`` for a disconnected integration."""
    request_id = getattr(exc, "request_id", None)
    if request_id and logger is not None:
        logger.info("cloud sdk request_id=%s", request_id)
    message = str(exc)
    if type(exc).__name__ == "IntegrationNotConnectedError":
        help_url = getattr(exc, "help_url", None)
        if help_url:
            return f"{message} {help_url}"
    return message


_TERMINAL_RUN_STATUSES = frozenset({"finished", "error", "cancelled", "expired"})
# GetRun without this runtime looks in the local store and reports a cloud
# run id as "not found". The bridge also requires the cloud agent id.
_CLOUD_RUNTIME = "RUNTIME_CLOUD"


def _cloud_get_run_options(agent_id: str) -> dict[str, str]:
    options = {"runtime": _CLOUD_RUNTIME}
    if agent_id:
        options["agentId"] = agent_id
    return options


def _cloud_list_runs_options() -> dict[str, str]:
    return {"runtime": _CLOUD_RUNTIME}


@dataclass(frozen=True)
class CloudOutcome:
    """Typed result of one cloud attempt. Does not change task status."""

    kind: str
    result_text: str = ""
    run_id: str = ""
    agent_id: str = ""
    branch: str = ""
    error: str = ""


def _attr(obj: Any, *names: str) -> str:
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, Mapping):
        for name in names:
            raw = obj.get(name)
            if raw:
                return str(raw)
        return ""
    for name in names:
        raw = getattr(obj, name, None)
        if raw:
            return str(raw)
    return ""


def _run_branch(run: Any) -> str:
    return _attr(run, "branch", "git_branch", "branch_name", "pushed_branch")


def _apply_outcome(record: CloudTaskRecord, record_path: Path, outcome: CloudOutcome) -> CloudOutcome:
    if outcome.kind == "finished":
        record.completed_at = datetime.now(timezone.utc).isoformat()
        record.last_error = ""
        record.status = "finished"
    else:
        record.last_error = outcome.error
        record.completed_at = ""
        if not record.status or record.status == "running":
            record.status = "error"
    if outcome.branch:
        record.branch = outcome.branch
    if outcome.agent_id:
        record.agent_id = outcome.agent_id
    if outcome.run_id:
        record.run_id = outcome.run_id
    save_record(record_path, record)
    return outcome


def _remote_failure(
    record: CloudTaskRecord,
    record_path: Path,
    error: str,
    *,
    status: str = "",
) -> CloudOutcome:
    if status:
        record.status = status
    return _apply_outcome(
        record,
        record_path,
        CloudOutcome(
            kind="remote_failure",
            result_text="",
            run_id=record.run_id,
            agent_id=record.agent_id,
            branch=record.branch,
            error=error,
        ),
    )


def poll_run(
    record: CloudTaskRecord,
    record_path: Path,
    sdk: CloudSdk,
    cloud_config: CloudConfig,
    *,
    started_at: float,
    clock: MonotonicFn,
    sleep: SleepFn,
    logger: Any,
    on_activity: Callable[[str, float], None],
    backoff_seconds: Sequence[float] = DEFAULT_RETRY_BACKOFF_SECONDS,
    stop_requested: StopRequestedFn | None = None,
) -> CloudOutcome:
    """Poll ``record.run_id`` until a terminal status or ``timeout_seconds``.

    ``started_at`` is the ``clock`` reading when the attempt began. Exposed so a
    later reattach can resume the same deadline.
    """
    timeout_seconds = cloud_config.timeout_seconds
    deadline = started_at + timeout_seconds
    while True:
        if stop_requested is not None and stop_requested():
            _leave_cloud_run_running(record, logger)
            raise KeyboardInterrupt()
        elapsed = clock() - started_at
        if elapsed >= timeout_seconds:
            try:
                sdk.cancel_run(record.run_id, agent_id=record.agent_id or None)
            except Exception as exc:
                logger.warning(
                    "cloud cancel failed for run %s: %s",
                    record.run_id,
                    describe_sdk_error(exc, logger=logger),
                )
            record.status = "timeout"
            return _remote_failure(
                record,
                record_path,
                f"timed out after {timeout_seconds} s",
                status="timeout",
            )

        try:
            run = call_with_retry(
                lambda: sdk.get_run(
                    record.run_id,
                    _cloud_get_run_options(record.agent_id),
                ),
                deadline=deadline,
                backoff_seconds=backoff_seconds,
                sleep=sleep,
                logger=logger,
                monotonic=clock,
            )
        except KeyboardInterrupt:
            _leave_cloud_run_running(record, logger)
            raise
        except Exception as exc:
            return _remote_failure(
                record,
                record_path,
                describe_sdk_error(exc, logger=logger),
                status="error",
            )

        status = _attr(run, "status") or "running"
        branch = _run_branch(run)
        if branch:
            record.branch = branch
        if status not in _TERMINAL_RUN_STATUSES:
            record.status = status
            save_record(record_path, record)
            on_activity("running", clock() - started_at)
            try:
                sleep(cloud_config.poll_seconds)
            except KeyboardInterrupt:
                _leave_cloud_run_running(record, logger)
                raise
            continue

        record.status = status
        if status == "finished":
            result_text = _attr(run, "result", "result_text", "text")
            if result_text.strip():
                return _apply_outcome(
                    record,
                    record_path,
                    CloudOutcome(
                        kind="finished",
                        result_text=result_text,
                        run_id=record.run_id,
                        agent_id=record.agent_id,
                        branch=record.branch,
                        error="",
                    ),
                )
            return _remote_failure(
                record,
                record_path,
                "finished with an empty result",
                status="finished",
            )
        return _remote_failure(
            record,
            record_path,
            status,
            status=status,
        )


def _monotonic_started_at(record: CloudTaskRecord, clock: MonotonicFn) -> float:
    """Map the record's ISO ``started_at`` onto ``clock`` so the original deadline holds."""
    raw = (record.started_at or "").strip()
    if not raw:
        return clock()
    try:
        started = datetime.fromisoformat(raw)
    except ValueError:
        return clock()
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - started.astimezone(timezone.utc)).total_seconds()
    if age < 0:
        age = 0.0
    return clock() - age


def _clear_record(path: Path) -> None:
    if path.is_file():
        path.unlink()


def _iter_runs(listed: Any) -> list[Any]:
    if listed is None:
        return []
    if isinstance(listed, Mapping):
        raw = listed.get("runs", listed.get("items", []))
    elif isinstance(listed, (str, bytes)):
        return []
    elif isinstance(listed, Sequence):
        raw = listed
    else:
        raw = getattr(listed, "runs", None)
        if raw is None:
            raw = getattr(listed, "items", None)
    if not raw:
        return []
    return list(raw)


def _newest_run(listed: Any) -> Any | None:
    runs = [run for run in _iter_runs(listed) if _attr(run, "id", "run_id")]
    if not runs:
        return None
    return runs[-1]


def _read_or_rewrite_brief(
    task: Mapping[str, Any],
    tag: str,
    store: TaskStore,
    paths: CloudPaths,
    record: CloudTaskRecord,
    *,
    brief_injection: CloudBriefInjection | None = None,
) -> str:
    brief_path = paths.project_root / paths.brief_path(task.get("id"))
    if brief_path.is_file():
        return brief_path.read_text(encoding="utf-8")
    commit = record.commit if bool(task.get("needsRepo")) else None
    brief = build_brief(
        task,
        store,
        paths,
        commit=commit,
        brief_injection=brief_injection,
    )
    write_brief(brief_path, brief)
    return brief


def _repo_info_for_recorded_commit(
    task: Mapping[str, Any],
    paths: CloudPaths,
    record: CloudTaskRecord,
    run_git: Callable[..., subprocess.CompletedProcess[str]],
) -> RepoInfo | PreconditionFailure | None:
    if not bool(task.get("needsRepo")):
        return None
    commit = (record.commit or "").strip()
    if not commit:
        return PreconditionFailure(reason="recorded attempt has no commit", advice="")
    root = paths.project_root.resolve()
    origin = run_git(
        ["git", "remote", "get-url", "origin"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if origin.returncode != 0:
        return PreconditionFailure(reason="no origin remote", advice="")
    return RepoInfo(
        head_sha=commit,
        repo_url=normalize_repo_url(origin.stdout.strip()),
        branch=_current_branch_name(run_git, root),
    )


def _launch_saved_attempt(
    task: Mapping[str, Any],
    tag: str,
    store: TaskStore,
    cloud_config: CloudConfig,
    paths: CloudPaths,
    sdk: CloudSdk,
    record: CloudTaskRecord,
    record_path: Path,
    repo_info: RepoInfo | None,
    *,
    started_at: float,
    clock: MonotonicFn,
    sleep: SleepFn,
    logger: Any,
    on_activity: Callable[[str, float], None],
    backoff_seconds: Sequence[float],
    repository_cls: Callable[..., Any] | None,
    cloud_options_cls: Callable[..., Any] | None,
    reraise_gone: bool = False,
    stop_requested: StopRequestedFn | None = None,
    brief_injection: CloudBriefInjection | None = None,
) -> CloudOutcome:
    """Create an agent for an already-saved attempt, send the brief, and poll."""
    task_id = task.get("id")
    commit = repo_info.head_sha if repo_info is not None and bool(task.get("needsRepo")) else None
    deadline = started_at + cloud_config.timeout_seconds
    brief = build_brief(
        task,
        store,
        paths,
        commit=commit,
        brief_injection=brief_injection,
    )
    write_brief(paths.project_root / paths.brief_path(task_id), brief)

    def _fail(exc: BaseException) -> CloudOutcome:
        if reraise_gone and classify_agent_gone(exc):
            raise exc
        return _remote_failure(
            record,
            record_path,
            describe_sdk_error(exc, logger=logger),
            status="error",
        )

    waits = (0.0, *_COMMIT_VISIBLE_WAITS)
    sent: Any = None
    starting_ref = _starting_ref(repo_info) if repo_info is not None else (commit or "")
    for index, wait in enumerate(waits):
        if wait:
            logger.warning(
                "Cursor has not accepted %s yet; retrying in %s seconds",
                starting_ref,
                wait,
            )
            on_activity(
                "waiting · Cursor has not accepted the GitHub ref yet",
                max(0.0, clock() - started_at),
            )
            sleep(wait)
            record.idempotency_key = str(uuid4())
            record.agent_id = ""
            record.status = "starting"
            save_record(record_path, record)
        if stop_requested is not None and stop_requested():
            raise KeyboardInterrupt
        try:
            agent = call_with_retry(
                lambda: sdk.create_agent(
                    **build_create_kwargs(
                        task,
                        tag,
                        cloud_config,
                        record,
                        repo_info,
                        repository_cls=repository_cls,
                        cloud_options_cls=cloud_options_cls,
                    )
                ),
                deadline=deadline,
                backoff_seconds=backoff_seconds,
                sleep=sleep,
                logger=logger,
                monotonic=clock,
            )
        except Exception as exc:
            if _should_retry_ref(exc, index):
                continue
            if _commit_not_visible(exc):
                return _remote_failure(
                    record,
                    record_path,
                    _github_access_message(repo_info),
                    status="error",
                )
            return _fail(exc)

        record.agent_id = _attr(agent, "id", "agent_id")
        record.status = "created"
        save_record(record_path, record)

        try:
            sent = call_with_retry(
                lambda: sdk.send(agent, brief),
                deadline=deadline,
                backoff_seconds=backoff_seconds,
                sleep=sleep,
                logger=logger,
                monotonic=clock,
            )
            break
        except Exception as exc:
            if _should_retry_ref(exc, index):
                continue
            if _commit_not_visible(exc):
                return _remote_failure(
                    record,
                    record_path,
                    _github_access_message(repo_info),
                    status="error",
                )
            return _fail(exc)
    if sent is None:
        return _remote_failure(
            record,
            record_path,
            _github_access_message(repo_info),
            status="error",
        )

    record.run_id = _attr(sent, "id", "run_id")
    branch = _run_branch(sent)
    if branch:
        record.branch = branch
    record.status = "running"
    save_record(record_path, record)

    return poll_run(
        record,
        record_path,
        sdk,
        cloud_config,
        started_at=started_at,
        clock=clock,
        sleep=sleep,
        logger=logger,
        on_activity=on_activity,
        backoff_seconds=backoff_seconds,
        stop_requested=stop_requested,
    )


def _cancel_expired(
    record: CloudTaskRecord,
    record_path: Path,
    sdk: CloudSdk,
    cloud_config: CloudConfig,
    *,
    logger: Any,
) -> CloudOutcome:
    if record.run_id:
        try:
            sdk.cancel_run(record.run_id, agent_id=record.agent_id or None)
        except Exception as exc:
            logger.warning(
                "cloud cancel failed for run %s: %s",
                record.run_id,
                describe_sdk_error(exc, logger=logger),
            )
    record.status = "timeout"
    return _remote_failure(
        record,
        record_path,
        f"timed out after {cloud_config.timeout_seconds} s",
        status="timeout",
    )


def _continue_open_attempt(
    task: Mapping[str, Any],
    tag: str,
    store: TaskStore,
    cloud_config: CloudConfig,
    paths: CloudPaths,
    sdk: CloudSdk,
    record: CloudTaskRecord,
    record_path: Path,
    *,
    run_git: Callable[..., subprocess.CompletedProcess[str]],
    clock: MonotonicFn,
    sleep: SleepFn,
    logger: Any,
    on_activity: Callable[[str, float], None],
    backoff_seconds: Sequence[float],
    repository_cls: Callable[..., Any] | None,
    cloud_options_cls: Callable[..., Any] | None,
    stop_requested: StopRequestedFn | None = None,
    brief_injection: CloudBriefInjection | None = None,
) -> CloudOutcome | PreconditionFailure:
    started_at = _monotonic_started_at(record, clock)
    if clock() - started_at >= cloud_config.timeout_seconds:
        return _cancel_expired(record, record_path, sdk, cloud_config, logger=logger)

    if record.run_id:
        return poll_run(
            record,
            record_path,
            sdk,
            cloud_config,
            started_at=started_at,
            clock=clock,
            sleep=sleep,
            logger=logger,
            on_activity=on_activity,
            backoff_seconds=backoff_seconds,
            stop_requested=stop_requested,
        )

    deadline = started_at + cloud_config.timeout_seconds
    if record.agent_id:
        agent = call_with_retry(
            lambda: sdk.resume_agent(record.agent_id),
            deadline=deadline,
            backoff_seconds=backoff_seconds,
            sleep=sleep,
            logger=logger,
            monotonic=clock,
        )
        listed = call_with_retry(
            lambda: sdk.list_runs(record.agent_id, _cloud_list_runs_options()),
            deadline=deadline,
            backoff_seconds=backoff_seconds,
            sleep=sleep,
            logger=logger,
            monotonic=clock,
        )
        newest = _newest_run(listed)
        if newest is not None:
            record.run_id = _attr(newest, "id", "run_id")
            branch = _run_branch(newest)
            if branch:
                record.branch = branch
            record.status = "running"
            save_record(record_path, record)
            return poll_run(
                record,
                record_path,
                sdk,
                cloud_config,
                started_at=started_at,
                clock=clock,
                sleep=sleep,
                logger=logger,
                on_activity=on_activity,
                backoff_seconds=backoff_seconds,
                stop_requested=stop_requested,
            )
        brief = _read_or_rewrite_brief(
            task,
            tag,
            store,
            paths,
            record,
            brief_injection=brief_injection,
        )
        sent = call_with_retry(
            lambda: sdk.send(agent, brief),
            deadline=deadline,
            backoff_seconds=backoff_seconds,
            sleep=sleep,
            logger=logger,
            monotonic=clock,
        )
        record.run_id = _attr(sent, "id", "run_id")
        branch = _run_branch(sent)
        if branch:
            record.branch = branch
        record.status = "running"
        save_record(record_path, record)
        return poll_run(
            record,
            record_path,
            sdk,
            cloud_config,
            started_at=started_at,
            clock=clock,
            sleep=sleep,
            logger=logger,
            on_activity=on_activity,
            backoff_seconds=backoff_seconds,
            stop_requested=stop_requested,
        )

    recorded_repo = _repo_info_for_recorded_commit(task, paths, record, run_git)
    if isinstance(recorded_repo, PreconditionFailure):
        return recorded_repo
    return _launch_saved_attempt(
        task,
        tag,
        store,
        cloud_config,
        paths,
        sdk,
        record,
        record_path,
        recorded_repo,
        started_at=started_at,
        clock=clock,
        sleep=sleep,
        logger=logger,
        on_activity=on_activity,
        backoff_seconds=backoff_seconds,
        repository_cls=repository_cls,
        cloud_options_cls=cloud_options_cls,
        reraise_gone=True,
        stop_requested=stop_requested,
        brief_injection=brief_injection,
    )


def run_cloud_attempt(
    task: Mapping[str, Any],
    tag: str,
    store: TaskStore,
    cloud_config: CloudConfig,
    paths: CloudPaths,
    sdk: CloudSdk,
    repo_info: RepoInfo | None,
    *,
    clock: MonotonicFn,
    sleep: SleepFn,
    logger: Any,
    on_activity: Callable[[str, float], None],
    backoff_seconds: Sequence[float] = DEFAULT_RETRY_BACKOFF_SECONDS,
    repository_cls: Callable[..., Any] | None = None,
    cloud_options_cls: Callable[..., Any] | None = None,
    stop_requested: StopRequestedFn | None = None,
    brief_injection: CloudBriefInjection | None = None,
) -> CloudOutcome:
    """Start a fresh cloud attempt and poll it. Does not change task status.

    The attempt record is saved before any SDK call. ``agent_id`` and ``run_id``
    are saved as soon as each is known.
    """
    task_id = task.get("id")
    commit = repo_info.head_sha if repo_info is not None and bool(task.get("needsRepo")) else None
    record = CloudTaskRecord.new_attempt(commit)
    record_path = paths.project_root / paths.record_path(task_id)
    save_record(record_path, record)
    return _launch_saved_attempt(
        task,
        tag,
        store,
        cloud_config,
        paths,
        sdk,
        record,
        record_path,
        repo_info,
        started_at=clock(),
        clock=clock,
        sleep=sleep,
        logger=logger,
        on_activity=on_activity,
        backoff_seconds=backoff_seconds,
        repository_cls=repository_cls,
        cloud_options_cls=cloud_options_cls,
        stop_requested=stop_requested,
        brief_injection=brief_injection,
    )


def execute_cloud_task(
    task: Mapping[str, Any],
    tag: str,
    store: TaskStore,
    cloud_config: CloudConfig,
    paths: CloudPaths,
    sdk: CloudSdk,
    *,
    run_git: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    clock: MonotonicFn,
    sleep: SleepFn,
    logger: Any,
    on_activity: Callable[[str, float], None],
    backoff_seconds: Sequence[float] = DEFAULT_RETRY_BACKOFF_SECONDS,
    repository_cls: Callable[..., Any] | None = None,
    cloud_options_cls: Callable[..., Any] | None = None,
    stop_requested: StopRequestedFn | None = None,
    brief_injection: CloudBriefInjection | None = None,
) -> CloudOutcome | PreconditionFailure:
    """Reattach an open cloud attempt, or start one after preconditions pass.

    An open record (idempotency key, no ``completed_at`` or ``last_error``) skips
    ``check_preconditions``. A Cursor not-found error clears that record and a
    new attempt starts. Task status is left unchanged.
    """
    if not cloud_config.is_configured():
        return cloud_disabled_failure()

    record_path = paths.project_root / paths.record_path(task.get("id"))
    existing = load_record(record_path)
    if existing is not None and existing.is_open_attempt():
        try:
            return _continue_open_attempt(
                task,
                tag,
                store,
                cloud_config,
                paths,
                sdk,
                existing,
                record_path,
                run_git=run_git,
                clock=clock,
                sleep=sleep,
                logger=logger,
                on_activity=on_activity,
                backoff_seconds=backoff_seconds,
                repository_cls=repository_cls,
                cloud_options_cls=cloud_options_cls,
                stop_requested=stop_requested,
                brief_injection=brief_injection,
            )
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            if not classify_agent_gone(exc):
                return _remote_failure(
                    existing,
                    record_path,
                    describe_sdk_error(exc, logger=logger),
                    status="error",
                )
            _clear_record(record_path)

    checked = check_preconditions(task, cloud_config, paths.project_root, run_git=run_git)
    if isinstance(checked, PreconditionFailure):
        return checked
    repo_info = checked if isinstance(checked, RepoInfo) else None
    return run_cloud_attempt(
        task,
        tag,
        store,
        cloud_config,
        paths,
        sdk,
        repo_info,
        clock=clock,
        sleep=sleep,
        logger=logger,
        on_activity=on_activity,
        backoff_seconds=backoff_seconds,
        repository_cls=repository_cls,
        cloud_options_cls=cloud_options_cls,
        stop_requested=stop_requested,
        brief_injection=brief_injection,
    )


def classify_agent_gone(exc: BaseException) -> bool:
    """True when Cursor reports the recorded agent or run no longer exists."""
    if type(exc).__name__ in {"NotFoundError", "UnknownAgentError"}:
        return True
    status = getattr(exc, "status", None)
    if status == 404:
        return True
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code.lower() in {"not_found", "notfound"}:
        return True
    return "not found" in str(exc).lower()