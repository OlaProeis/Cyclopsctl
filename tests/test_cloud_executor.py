"""Tests for cloud executor paths and per-task attempt records (task 12)."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest

from cyclopsctl.cloud_executor import (
    CloudPaths,
    CloudSdk,
    CloudTaskRecord,
    PreconditionFailure,
    RepoInfo,
    build_brief,
    build_create_kwargs,
    call_with_retry,
    check_preconditions,
    list_precondition_checks,
    classify_agent_gone,
    describe_sdk_error,
    execute_cloud_task,
    load_record,
    normalize_repo_url,
    run_cloud_attempt,
    save_record,
    write_brief,
    write_result,
)
from cyclopsctl.config import CloudConfig
from cyclopsctl.tasks.store import TaskStore, ensure_native_layout, save_tag_tasks


def test_cloud_paths_relative_layout(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    paths = CloudPaths(project_root=root, tag="v1")
    assert paths.brief_path(7) == ".cyclopsctl/cloud/briefs/v1/7.md"
    assert paths.default_result_path(7) == ".cyclopsctl/cloud/results/v1/7.md"
    assert paths.record_path(7) == ".cyclopsctl/cloud/tasks/v1/7.json"


def test_save_and_load_record_round_trips_every_field(tmp_path: Path) -> None:
    record = CloudTaskRecord(
        idempotency_key="idem-1",
        started_at="2026-01-02T03:04:05+00:00",
        commit="abc123",
        agent_id="agent-9",
        run_id="run-9",
        status="running",
        completed_at="2026-01-02T03:05:00+00:00",
        last_error="",
        branch="feature/cloud",
    )
    path = tmp_path / "record.json"
    save_record(path, record)
    loaded = load_record(path)
    assert loaded == record


def test_load_record_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_record(tmp_path / "missing.json") is None


def test_is_open_attempt_fresh_and_closed() -> None:
    fresh = CloudTaskRecord.new_attempt(commit="deadbeef")
    assert fresh.is_open_attempt() is True

    with_completed = CloudTaskRecord.new_attempt()
    with_completed.completed_at = "2026-01-01T00:00:00+00:00"
    assert with_completed.is_open_attempt() is False

    with_error = CloudTaskRecord.new_attempt()
    with_error.last_error = "remote failed"
    assert with_error.is_open_attempt() is False


def test_write_result_creates_directories_and_text(tmp_path: Path) -> None:
    result_path = tmp_path / "nested" / "out" / "7.md"
    text = "# Cloud result\n\nAll good.\n"
    write_result(result_path, text)
    assert result_path.is_file()
    assert result_path.read_text(encoding="utf-8") == text


def _fake_run_git(responses: dict[tuple[str, ...], Any]):
    """Build a ``run_git`` stub keyed by git argument tuples (after ``git``)."""

    def run_git(args: list[str], **_kwargs: Any) -> Any:
        key = tuple(args[1:] if args and args[0] == "git" else args)
        if key not in responses:
            raise AssertionError(f"unexpected git invocation: {args!r}")
        return responses[key]

    return run_git


def test_check_preconditions_non_needs_repo_enabled_no_git(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run_git(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        raise AssertionError("git should not run")

    result = check_preconditions(
        {"id": 1, "executor": "cloud"},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=run_git,
    )
    assert result is None
    assert calls == []


def test_check_preconditions_not_configured() -> None:
    failure = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=False),
        Path("."),
        run_git=_fake_run_git({}),
    )
    assert isinstance(failure, PreconditionFailure)
    assert failure.reason == "cloud executor is not enabled"
    assert failure.advice == "set [cloud] enabled = true in cyclopsctl.toml"


def _ready_repo_git(sha: str | None = None) -> Any:
    commit = sha if sha is not None else "a" * 40
    return _fake_run_git(
        {
            ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                [], 0, "git@github.com:org/repo.git", ""
            ),
            ("status", "--porcelain", "--untracked-files=all"): subprocess.CompletedProcess(
                [], 0, "", ""
            ),
            ("branch", "-r", "--contains", "HEAD"): subprocess.CompletedProcess(
                [], 0, "  origin/main\n", ""
            ),
            ("rev-parse", "HEAD"): subprocess.CompletedProcess([], 0, commit + "\n", ""),
            ("rev-parse", "--abbrev-ref", "HEAD"): subprocess.CompletedProcess(
                [], 0, "main\n", ""
            ),
        }
    )


def test_list_precondition_checks_reports_ready_repo_when_cloud_disabled(
    tmp_path: Path,
) -> None:
    checks = list_precondition_checks(
        {"id": 3, "needsRepo": True},
        CloudConfig(enabled=False),
        tmp_path,
        run_git=_ready_repo_git(),
    )
    by_name = {check.name: check for check in checks}
    assert by_name["[cloud] enabled"].ok is False
    assert "cyclopsctl.toml" in by_name["[cloud] enabled"].advice
    assert by_name["origin remote"].ok is True
    assert by_name["working tree"].ok is True
    assert by_name["HEAD on origin"].ok is True


def test_check_preconditions_not_a_git_repository(tmp_path: Path) -> None:
    failure = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [],
                    128,
                    "",
                    "fatal: not a git repository (or any of the parent directories): .git\n",
                ),
            }
        ),
    )
    assert isinstance(failure, PreconditionFailure)
    assert failure.reason == "not a git repository"
    assert "commit, and push" in failure.advice


def test_list_precondition_checks_keeps_going_after_a_dirty_tree(tmp_path: Path) -> None:
    checks = list_precondition_checks(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [], 0, "git@github.com:org/repo.git", ""
                ),
                ("status", "--porcelain", "--untracked-files=all"): subprocess.CompletedProcess(
                    [], 0, " M src/a.py\n", ""
                ),
                ("branch", "-r", "--contains", "HEAD"): subprocess.CompletedProcess(
                    [], 0, "  upstream/main\n", ""
                ),
            }
        ),
    )
    by_name = {check.name: check for check in checks}
    assert by_name["[cloud] enabled"].ok is True
    assert by_name["working tree"].ok is False
    assert by_name["working tree"].detail == "1 uncommitted change"
    assert "commits and pushes" in by_name["working tree"].advice
    assert by_name["HEAD on origin"].ok is False
    assert by_name["HEAD on origin"].detail == "HEAD is not on the remote"


def test_check_preconditions_no_origin_remote(tmp_path: Path) -> None:
    failure = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [], 1, "", ""
                ),
            }
        ),
    )
    assert isinstance(failure, PreconditionFailure)
    assert failure.reason == "no origin remote"
    assert failure.advice == "add an origin remote and push, then run again"


def test_check_preconditions_publishes_project_files_and_skips_secrets(tmp_path: Path) -> None:
    sha = "b" * 40
    calls: list[list[str]] = []
    status_calls = {"n": 0}

    def run_git(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        command = args[1] if len(args) > 1 else ""
        if command == "remote":
            return subprocess.CompletedProcess(args, 0, "git@github.com:org/repo.git\n", "")
        if command == "status":
            status_calls["n"] += 1
            if status_calls["n"] == 1:
                porcelain = " M src/a.py\n?? src/b.py\n M .env\n M .cyclopsctl/tasks/tasks.json\n"
            else:
                porcelain = " M .env\n M .cyclopsctl/tasks/tasks.json\n"
            return subprocess.CompletedProcess(args, 0, porcelain, "")
        if command == "add":
            assert "src/a.py" in args
            assert "src/b.py" in args
            assert ".env" not in args
            assert not any(".cyclopsctl" in part for part in args)
            return subprocess.CompletedProcess(args, 0, "", "")
        if command == "commit":
            assert "Publish local work for the cloud agent." in args
            return subprocess.CompletedProcess(args, 0, "", "")
        if command == "push":
            return subprocess.CompletedProcess(args, 0, "", "")
        if command == "branch":
            return subprocess.CompletedProcess(args, 0, "  origin/main\n", "")
        if command == "rev-parse":
            if "--abbrev-ref" in args:
                return subprocess.CompletedProcess(args, 0, "main\n", "")
            return subprocess.CompletedProcess(args, 0, sha + "\n", "")
        raise AssertionError(args)

    result = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=run_git,
    )
    assert isinstance(result, RepoInfo)
    assert result.head_sha == sha
    assert result.branch == "main"
    assert result.published_paths == ("src/a.py", "src/b.py")
    assert any(args[1] == "push" for args in calls)


def test_check_preconditions_refuses_a_non_github_origin(tmp_path: Path) -> None:
    calls: list[str] = []

    def run_git(args: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(args[1])
        if args[1] == "remote":
            return subprocess.CompletedProcess(args, 0, "https://gitlab.com/org/repo.git\n", "")
        raise AssertionError(args)

    failure = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=run_git,
    )
    assert isinstance(failure, PreconditionFailure)
    assert failure.reason == "origin is not a GitHub repository"
    assert calls == ["remote"]


def test_check_preconditions_dirty_only_under_cyclopsctl(tmp_path: Path) -> None:
    porcelain = " M .cyclopsctl/tasks/tasks.json\n"
    sha = "a" * 40
    result = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [], 0, "https://github.com/org/repo.git", ""
                ),
                ("status", "--porcelain", "--untracked-files=all"): subprocess.CompletedProcess(
                    [], 0, porcelain, ""
                ),
                ("branch", "-r", "--contains", "HEAD"): subprocess.CompletedProcess(
                    [], 0, "  origin/main\n", ""
                ),
                ("rev-parse", "HEAD"): subprocess.CompletedProcess([], 0, sha + "\n", ""),
                ("rev-parse", "--abbrev-ref", "HEAD"): subprocess.CompletedProcess(
                    [], 0, "main\n", ""
                ),
            }
        ),
    )
    assert isinstance(result, RepoInfo)
    assert result.head_sha == sha
    assert result.branch == "main"
    assert result.repo_url == "https://github.com/org/repo"


def test_check_preconditions_push_failure_holds(tmp_path: Path) -> None:
    failure = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [], 0, "git@github.com:org/repo.git", ""
                ),
                ("status", "--porcelain", "--untracked-files=all"): subprocess.CompletedProcess(
                    [], 0, "", ""
                ),
                ("branch", "-r", "--contains", "HEAD"): subprocess.CompletedProcess(
                    [], 0, "  upstream/main\n", ""
                ),
                ("push", "-u", "origin", "HEAD"): subprocess.CompletedProcess(
                    [], 1, "", "Authentication failed\n"
                ),
            }
        ),
    )
    assert isinstance(failure, PreconditionFailure)
    assert "could not push to GitHub" in failure.reason
    assert "Authentication failed" in failure.reason


def test_check_preconditions_needs_repo_pass(tmp_path: Path) -> None:
    sha = "f" * 40
    result = check_preconditions(
        {"id": 1, "needsRepo": True},
        CloudConfig(enabled=True),
        tmp_path,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [], 0, "git@github.com:org/repo.git", ""
                ),
                ("status", "--porcelain", "--untracked-files=all"): subprocess.CompletedProcess(
                    [], 0, "", ""
                ),
                ("branch", "-r", "--contains", "HEAD"): subprocess.CompletedProcess(
                    [], 0, "  origin/main\n", ""
                ),
                ("rev-parse", "HEAD"): subprocess.CompletedProcess([], 0, sha + "\n", ""),
                ("rev-parse", "--abbrev-ref", "HEAD"): subprocess.CompletedProcess(
                    [], 0, "main\n", ""
                ),
            }
        ),
    )
    assert isinstance(result, RepoInfo)
    assert len(result.head_sha) == 40
    assert result.branch == "main"
    assert result.repo_url == "https://github.com/org/repo"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("git@github.com:org/repo.git", "https://github.com/org/repo"),
        ("ssh://git@github.com/org/repo.git", "https://github.com/org/repo"),
        (
            "https://user:token@github.com/org/repo.git",
            "https://github.com/org/repo",
        ),
        ("https://github.com/org/repo.git", "https://github.com/org/repo"),
    ],
)
def test_normalize_repo_url(raw: str, expected: str) -> None:
    assert normalize_repo_url(raw) == expected


def _init_task_store(root: Path, tag: str, tasks: list[dict[str, Any]]) -> TaskStore:
    ensure_native_layout(root)
    save_tag_tasks(root / ".cyclopsctl/tasks/tasks.json", tasks, tag=tag)
    return TaskStore(root)


def test_build_brief_plain_task_no_absolute_paths(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    task: dict[str, Any] = {
        "id": 1,
        "title": "Plain title",
        "description": "Desc body",
        "details": "Detail body",
        "testStrategy": "Run pytest tests/foo.py",
        "dependencies": [],
        "status": "pending",
    }
    store = _init_task_store(root, tag, [task])
    paths = CloudPaths(project_root=root, tag=tag)
    brief = build_brief(task, store, paths)
    assert brief.startswith("# Plain title")
    assert "Desc body" in brief
    assert "Detail body" in brief
    assert "Run pytest tests/foo.py" in brief
    assert "## Rules" in brief
    assert "Do not commit, push, or open a pull request" in brief
    assert "one-paragraph summary" in brief
    assert str(root) not in brief


def test_build_brief_needs_repo_verification_command(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    sha = "b" * 40
    task: dict[str, Any] = {
        "id": 1,
        "title": "Repo task",
        "description": "Needs clone",
        "details": "",
        "testStrategy": "pytest -q",
        "needsRepo": True,
        "dependencies": [],
        "status": "pending",
    }
    store = _init_task_store(root, tag, [dict(task)])
    paths = CloudPaths(project_root=root, tag=tag)
    brief = build_brief(
        task,
        store,
        paths,
        commit=sha,
        verification_command="python -m pytest",
    )
    assert sha in brief
    assert "README.md" in brief
    assert "Verification command: python -m pytest" in brief
    assert "## Repository" in brief


def test_build_brief_needs_repo_without_verification_command(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    sha = "c" * 40
    task: dict[str, Any] = {
        "id": 1,
        "title": "Repo task",
        "description": "Needs clone",
        "testStrategy": "pytest -q",
        "needsRepo": True,
        "dependencies": [],
        "status": "pending",
    }
    store = _init_task_store(root, tag, [dict(task)])
    paths = CloudPaths(project_root=root, tag=tag)
    brief = build_brief(task, store, paths, commit=sha)
    assert "No verification command is defined." in brief


def test_build_brief_truncates_done_cloud_dependency_result(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    big = "x" * 25_000
    result_rel = ".cyclopsctl/cloud/results/v1/2.md"
    result_path = root / result_rel
    write_result(result_path, big)
    dep: dict[str, Any] = {
        "id": 2,
        "title": "Earlier cloud",
        "description": "",
        "executor": "cloud",
        "executorReason": "needs remote",
        "status": "done",
    }
    task: dict[str, Any] = {
        "id": 3,
        "title": "Follow-on",
        "description": "Uses prior result",
        "testStrategy": "read output",
        "dependencies": [2],
        "status": "pending",
    }
    store = _init_task_store(root, tag, [dep, task])
    paths = CloudPaths(project_root=root, tag=tag)
    brief = build_brief(task, store, paths)
    assert "## Results from earlier cloud tasks" in brief
    assert "### Earlier cloud" in brief
    assert brief.count("x") == 20_000
    assert "[cut at 20000 characters]" in brief


def test_build_brief_ignores_done_local_dependency(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    local_dep: dict[str, Any] = {
        "id": 2,
        "title": "Local predecessor",
        "description": "",
        "status": "done",
    }
    task: dict[str, Any] = {
        "id": 3,
        "title": "Cloud follow-on",
        "description": "d",
        "testStrategy": "t",
        "executor": "cloud",
        "executorReason": "remote",
        "dependencies": [2],
        "status": "pending",
    }
    store = _init_task_store(root, tag, [local_dep, task])
    paths = CloudPaths(project_root=root, tag=tag)
    brief = build_brief(task, store, paths)
    assert "## Results from earlier cloud tasks" not in brief
    assert "Local predecessor" not in brief


def test_write_brief_atomic_markdown(tmp_path: Path) -> None:
    brief_path = tmp_path / "briefs" / "1.md"
    text = "# Brief\n\nBody.\n"
    write_brief(brief_path, text)
    assert brief_path.read_text(encoding="utf-8") == text


def test_cloud_executor_import_guard_subprocess() -> None:
    script = """
import sys
import cyclopsctl.cloud_executor
bad = [name for name in sys.modules if name == "cursor_sdk" or name.startswith("cursor_sdk.")]
assert not bad, bad
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        cwd=str(Path(__file__).resolve().parents[1]),
    )


class _RetryableError(Exception):
    def __init__(self, message: str = "retry", *, retry_after: float | None = None, request_id: str = "") -> None:
        super().__init__(message)
        self.is_retryable = True
        self.retry_after = retry_after
        self.request_id = request_id


class _FinalError(Exception):
    def __init__(self, message: str = "final") -> None:
        super().__init__(message)
        self.is_retryable = False


class IntegrationNotConnectedError(Exception):
    def __init__(self, message: str, *, help_url: str, request_id: str = "") -> None:
        super().__init__(message)
        self.help_url = help_url
        self.request_id = request_id
        self.is_retryable = False


class _CloudOptions:
    def __init__(self, *, repos: list[Any], auto_create_pr: bool, work_on_current_branch: bool) -> None:
        self.repos = repos
        self.auto_create_pr = auto_create_pr
        self.work_on_current_branch = work_on_current_branch


class _CloudRepo:
    def __init__(self, *, url: str, starting_ref: str) -> None:
        self.url = url
        self.starting_ref = starting_ref


class _Log:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.infos: list[str] = []

    def warning(self, message: str, *args: Any) -> None:
        self.warnings.append(message % args if args else message)

    def info(self, message: str, *args: Any) -> None:
        self.infos.append(message % args if args else message)


def _create_kwargs(task: dict[str, Any], *, model: str = "") -> dict[str, Any]:
    record = CloudTaskRecord(idempotency_key="key-1")
    repo = RepoInfo(head_sha="a" * 40, repo_url="https://github.com/acme/widget")
    return build_create_kwargs(
        task,
        "demo",
        CloudConfig(model=model),
        record,
        repo if task.get("needsRepo") else None,
        repository_cls=_CloudRepo,
        cloud_options_cls=_CloudOptions,
    )


def test_build_create_kwargs_needs_repo() -> None:
    kwargs = _create_kwargs({"id": 7, "needsRepo": True}, model="composer-2")
    assert kwargs["name"] == "cyclopsctl demo task 7"
    assert kwargs["idempotency_key"] == "key-1"
    assert kwargs["model"] == "composer-2"
    cloud = kwargs["cloud"]
    assert cloud.auto_create_pr is False
    assert cloud.work_on_current_branch is False
    assert len(cloud.repos) == 1
    assert cloud.repos[0].url == "https://github.com/acme/widget"
    assert cloud.repos[0].starting_ref == "a" * 40


def test_build_create_kwargs_uses_the_branch_name() -> None:
    record = CloudTaskRecord(idempotency_key="key-1")
    repo = RepoInfo(
        head_sha="a" * 40,
        repo_url="https://github.com/acme/widget",
        branch="main",
    )
    kwargs = build_create_kwargs(
        {"id": 7, "needsRepo": True},
        "demo",
        CloudConfig(model="composer-2"),
        record,
        repo,
        repository_cls=_CloudRepo,
        cloud_options_cls=_CloudOptions,
    )
    assert kwargs["cloud"].repos[0].starting_ref == "main"


def test_build_create_kwargs_blank_model_uses_grok_high() -> None:
    kwargs = _create_kwargs({"id": 3, "needsRepo": False}, model="  ")
    assert kwargs["cloud"].repos == []
    model = kwargs["model"]
    assert model.id == "grok-4.7"
    assert {("effort", "high"), ("fast", "false")} <= {(param.id, param.value) for param in model.params}


def test_call_with_retry_uses_retry_after_then_succeeds() -> None:
    calls = {"n": 0}
    slept: list[float] = []
    log = _Log()

    def fn() -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise _RetryableError(retry_after=2.5, request_id="req-9")
        return "ok"

    result = call_with_retry(
        fn,
        deadline=100.0,
        backoff_seconds=(5, 15),
        sleep=slept.append,
        logger=log,
        monotonic=lambda: 0.0,
    )
    assert result == "ok"
    assert calls["n"] == 2
    assert slept == [2.5]
    assert any("req-9" in line for line in log.infos)


def test_call_with_retry_non_retryable_is_final() -> None:
    calls = {"n": 0}
    slept: list[float] = []

    def fn() -> None:
        calls["n"] += 1
        raise _FinalError("nope")

    with pytest.raises(_FinalError, match="nope"):
        call_with_retry(
            fn,
            deadline=100.0,
            backoff_seconds=(5,),
            sleep=slept.append,
            logger=_Log(),
            monotonic=lambda: 0.0,
        )
    assert calls["n"] == 1
    assert slept == []


def test_call_with_retry_stops_at_deadline() -> None:
    calls = {"n": 0}
    clock = {"now": 0.0}

    def fn() -> None:
        calls["n"] += 1
        raise _RetryableError(retry_after=1)

    def sleep(seconds: float) -> None:
        clock["now"] += seconds

    with pytest.raises(_RetryableError):
        call_with_retry(
            fn,
            deadline=0.5,
            backoff_seconds=(5,),
            sleep=sleep,
            logger=_Log(),
            monotonic=lambda: clock["now"],
        )
    assert calls["n"] == 2


def test_describe_sdk_error_includes_help_url() -> None:
    exc = IntegrationNotConnectedError("provider missing", help_url="https://cursor.com/help")
    assert "https://cursor.com/help" in describe_sdk_error(exc)


class _ScriptedRun:
    def __init__(self, status: str, result: str = "", *, branch: str = "", run_id: str = "run-1") -> None:
        self.id = run_id
        self.status = status
        self.result = result
        self.branch = branch


class _FakeAgent:
    def __init__(self, agent_id: str = "agent-1") -> None:
        self.id = agent_id


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _attempt_task() -> dict[str, Any]:
    return {
        "id": 7,
        "title": "Cloud attempt",
        "description": "Do the work",
        "details": "Details",
        "testStrategy": "pytest -q",
        "dependencies": [],
        "status": "pending",
        "executor": "cloud",
        "executorReason": "needs a clean machine",
    }


def _run_attempt(
    tmp_path: Path,
    *,
    script: list[Any],
    timeout_seconds: int = 100,
    poll_seconds: int = 5,
    model: str = "composer",
    cancel_error: BaseException | None = None,
    create_error: BaseException | None = None,
) -> tuple[Any, CloudTaskRecord, dict[str, Any], list[str], list[tuple[str, float]]]:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    task = _attempt_task()
    store = _init_task_store(root, tag, [dict(task)])
    paths = CloudPaths(project_root=root, tag=tag)
    clock = _FakeClock()
    created: dict[str, Any] = {}
    cancels: list[str] = []
    activity: list[tuple[str, float]] = []
    pending = list(script)

    def create_agent(**kwargs: Any) -> _FakeAgent:
        created.update(kwargs)
        if create_error is not None:
            raise create_error
        record_path = root / paths.record_path(task["id"])
        saved = load_record(record_path)
        assert saved is not None
        assert saved.agent_id == ""
        assert saved.idempotency_key
        return _FakeAgent()

    def send(agent: _FakeAgent, brief: str) -> _ScriptedRun:
        assert agent.id == "agent-1"
        assert brief.startswith("# Cloud attempt")
        return _ScriptedRun("running", run_id="run-1")

    def get_run(run_id: str, options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        assert run_id == "run-1"
        assert options == {"runtime": "RUNTIME_CLOUD", "agentId": "agent-1"}
        item = pending.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def cancel_run(run_id: str, *, agent_id: str | None = None) -> None:
        assert agent_id == "agent-1"
        cancels.append(run_id)
        if cancel_error is not None:
            raise cancel_error

    sdk = CloudSdk(
        create_agent=create_agent,
        send=send,
        get_run=get_run,
        cancel_run=cancel_run,
        resume_agent=lambda *_a, **_k: None,
        list_runs=lambda *_a, **_k: [],
    )
    outcome = run_cloud_attempt(
        task,
        tag,
        store,
        CloudConfig(enabled=True, model=model, timeout_seconds=timeout_seconds, poll_seconds=poll_seconds),
        paths,
        sdk,
        None,
        clock=clock,
        sleep=clock.sleep,
        logger=_Log(),
        on_activity=lambda kind, elapsed: activity.append((kind, elapsed)),
        repository_cls=_CloudRepo,
        cloud_options_cls=_CloudOptions,
    )
    loaded = load_record(root / paths.record_path(task["id"]))
    assert loaded is not None
    assert store.load_tag_tasks(tag)[0]["status"] == "pending"
    return outcome, loaded, created, cancels, activity


def test_run_cloud_attempt_polls_until_finished(tmp_path: Path) -> None:
    outcome, record, created, cancels, activity = _run_attempt(
        tmp_path,
        script=[
            _ScriptedRun("running"),
            _ScriptedRun("running"),
            _ScriptedRun("finished", "suite passed", branch="cloud/task-7"),
        ],
    )
    assert outcome.kind == "finished"
    assert outcome.result_text == "suite passed"
    assert outcome.run_id == "run-1"
    assert outcome.agent_id == "agent-1"
    assert outcome.branch == "cloud/task-7"
    assert outcome.error == ""
    assert record.agent_id == "agent-1"
    assert record.run_id == "run-1"
    assert record.completed_at
    assert record.last_error == ""
    assert record.branch == "cloud/task-7"
    assert cancels == []
    assert [kind for kind, _elapsed in activity] == ["running", "running"]
    assert created["model"] == "composer"
    assert "model" in created


@pytest.mark.parametrize(
    ("status", "result", "expected"),
    [
        ("error", "boom", "error"),
        ("cancelled", "", "cancelled"),
        ("expired", "", "expired"),
        ("finished", "", "finished with an empty result"),
    ],
)
def test_run_cloud_attempt_terminal_remote_failures(
    tmp_path: Path,
    status: str,
    result: str,
    expected: str,
) -> None:
    outcome, record, _created, cancels, _activity = _run_attempt(
        tmp_path,
        script=[_ScriptedRun(status, result)],
    )
    assert outcome.kind == "remote_failure"
    assert expected in outcome.error
    assert record.last_error == outcome.error
    assert record.completed_at == ""
    assert cancels == []


def test_run_cloud_attempt_timeout_cancels_once(tmp_path: Path) -> None:
    outcome, record, _created, cancels, _activity = _run_attempt(
        tmp_path,
        script=[_ScriptedRun("running") for _ in range(10)],
        timeout_seconds=10,
        poll_seconds=5,
    )
    assert outcome.kind == "remote_failure"
    assert outcome.error == "timed out after 10 s"
    assert cancels == ["run-1"]
    assert record.last_error == "timed out after 10 s"


def test_run_cloud_attempt_failed_cancel_keeps_timeout(tmp_path: Path) -> None:
    outcome, record, _created, cancels, _activity = _run_attempt(
        tmp_path,
        script=[_ScriptedRun("running") for _ in range(10)],
        timeout_seconds=10,
        poll_seconds=5,
        cancel_error=_FinalError("cancel down"),
    )
    assert outcome.kind == "remote_failure"
    assert outcome.error == "timed out after 10 s"
    assert cancels == ["run-1"]
    assert record.last_error == outcome.error


def test_cloud_create_retries_until_github_lists_the_commit(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    task = _attempt_task()
    store = _init_task_store(root, tag, [dict(task)])
    paths = CloudPaths(project_root=root, tag=tag)
    clock = _FakeClock()
    calls = {"create": 0}
    keys: list[str] = []

    def create_agent(**kwargs: Any) -> _FakeAgent:
        calls["create"] += 1
        keys.append(kwargs["idempotency_key"])
        if calls["create"] < 3:
            raise RuntimeError(
                "invalid_argument: [validation_error] Failed to verify existence "
                "of commit 'abc' in repository org/repo. Please ensure the commit SHA is correct."
            )
        return _FakeAgent()

    def send(_agent: _FakeAgent, _brief: str) -> _ScriptedRun:
        return _ScriptedRun("finished", "suite passed", run_id="run-1")

    sdk = CloudSdk(
        create_agent=create_agent,
        send=send,
        get_run=lambda _run_id, _options=None: _ScriptedRun(
            "finished", "suite passed", run_id="run-1"
        ),
        cancel_run=lambda *_a, **_k: None,
        resume_agent=lambda *_a, **_k: None,
        list_runs=lambda *_a, **_k: [],
    )
    outcome = run_cloud_attempt(
        task,
        tag,
        store,
        CloudConfig(enabled=True, model="composer", timeout_seconds=100, poll_seconds=5),
        paths,
        sdk,
        None,
        clock=clock,
        sleep=clock.sleep,
        logger=_Log(),
        on_activity=lambda *_a: None,
        repository_cls=_CloudRepo,
        cloud_options_cls=_CloudOptions,
    )
    assert outcome.kind == "finished"
    assert calls["create"] == 3
    assert len(set(keys)) == 3
    assert clock.now == 3 + 5


def test_branch_verification_failure_points_at_the_github_app(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    task = _attempt_task()
    task["needsRepo"] = True
    store = _init_task_store(root, tag, [dict(task)])
    paths = CloudPaths(project_root=root, tag=tag)
    clock = _FakeClock()
    calls = {"create": 0}

    def create_agent(**_kwargs: Any) -> _FakeAgent:
        calls["create"] += 1
        return _FakeAgent()

    def send(_agent: _FakeAgent, _brief: str) -> _ScriptedRun:
        raise RuntimeError(
            "invalid_argument: [validation_error] Failed to verify existence of "
            "branch 'main' in repository OlaProeis/test. Please ensure the branch "
            "name is correct."
        )

    sdk = CloudSdk(
        create_agent=create_agent,
        send=send,
        get_run=lambda _run_id, _options=None: _ScriptedRun("finished"),
        cancel_run=lambda *_a, **_k: None,
        resume_agent=lambda *_a, **_k: None,
        list_runs=lambda *_a, **_k: [],
    )
    outcome = run_cloud_attempt(
        task,
        tag,
        store,
        CloudConfig(enabled=True, model="composer", timeout_seconds=100, poll_seconds=5),
        paths,
        sdk,
        RepoInfo(
            head_sha="a" * 40,
            repo_url="https://github.com/OlaProeis/test",
            branch="main",
        ),
        clock=clock,
        sleep=clock.sleep,
        logger=_Log(),
        on_activity=lambda *_a: None,
        repository_cls=_CloudRepo,
        cloud_options_cls=_CloudOptions,
    )
    assert outcome.kind == "remote_failure"
    assert calls["create"] == 1
    assert clock.now == 0
    assert outcome.error.startswith("Error: Cursor cannot see ")
    assert "https://github.com/OlaProeis/test" in outcome.error
    assert "Cursor GitHub app" in outcome.error
    assert "https://cursor.com/dashboard?tab=integrations" in outcome.error
    assert "Failed to verify existence" not in outcome.error


def test_run_cloud_attempt_create_failure_has_no_agent_id(tmp_path: Path) -> None:
    outcome, record, created, cancels, _activity = _run_attempt(
        tmp_path,
        script=[],
        create_error=_FinalError("provider missing"),
        model="   ",
    )
    assert outcome.kind == "remote_failure"
    assert "provider missing" in outcome.error
    assert record.agent_id == ""
    assert record.run_id == ""
    assert record.last_error == outcome.error
    assert cancels == []
    assert created["model"].id == "grok-4.7"


def test_run_cloud_attempt_retryable_poll_then_finished(tmp_path: Path) -> None:
    outcome, record, _created, _cancels, _activity = _run_attempt(
        tmp_path,
        script=[_RetryableError("slow"), _ScriptedRun("finished", "recovered")],
        timeout_seconds=100,
        poll_seconds=5,
    )
    assert outcome.kind == "finished"
    assert outcome.result_text == "recovered"
    assert record.completed_at
    assert record.run_id == "run-1"


def test_classify_agent_gone() -> None:
    class NotFoundError(Exception):
        pass

    assert classify_agent_gone(NotFoundError("missing"))
    assert classify_agent_gone(_FinalError("agent not found"))
    assert not classify_agent_gone(_FinalError("denied"))


def _execute_open(
    tmp_path: Path,
    record: CloudTaskRecord,
    sdk: CloudSdk,
    *,
    needs_repo: bool = False,
    run_git: Any = None,
    timeout_seconds: int = 100,
) -> tuple[Any, CloudTaskRecord]:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "v1"
    task = _attempt_task()
    if needs_repo:
        task["needsRepo"] = True
    store = _init_task_store(root, tag, [dict(task)])
    paths = CloudPaths(project_root=root, tag=tag)
    save_record(root / paths.record_path(task["id"]), record)
    clock = _FakeClock()
    if run_git is None:
        def run_git(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError("git should not run")

    outcome = execute_cloud_task(
        task,
        tag,
        store,
        CloudConfig(enabled=True, model="composer", timeout_seconds=timeout_seconds, poll_seconds=5),
        paths,
        sdk,
        run_git=run_git,
        clock=clock,
        sleep=clock.sleep,
        logger=_Log(),
        on_activity=lambda *_a: None,
        repository_cls=_CloudRepo,
        cloud_options_cls=_CloudOptions,
    )
    loaded = load_record(root / paths.record_path(task["id"]))
    assert loaded is not None
    assert store.load_tag_tasks(tag)[0]["status"] == "pending"
    return outcome, loaded


def _counting_sdk(
    *,
    get_run: Any,
    create_agent: Any | None = None,
    send: Any | None = None,
    resume_agent: Any | None = None,
    list_runs: Any | None = None,
    cancel_run: Any | None = None,
) -> tuple[CloudSdk, dict[str, int]]:
    counts = {"create": 0, "send": 0, "resume": 0, "cancel": 0}

    def _create(**kwargs: Any) -> _FakeAgent:
        counts["create"] += 1
        if create_agent is not None:
            return create_agent(**kwargs)
        return _FakeAgent()

    def _send(agent: Any, brief: str) -> _ScriptedRun:
        counts["send"] += 1
        if send is not None:
            return send(agent, brief)
        return _ScriptedRun("running", run_id="run-1")

    def _resume(agent_id: str) -> _FakeAgent:
        counts["resume"] += 1
        if resume_agent is not None:
            return resume_agent(agent_id)
        return _FakeAgent(agent_id)

    def _cancel(run_id: str, *, agent_id: str | None = None) -> None:
        counts["cancel"] += 1
        if cancel_run is not None:
            cancel_run(run_id, agent_id=agent_id)

    sdk = CloudSdk(
        create_agent=_create,
        send=_send,
        get_run=get_run,
        cancel_run=_cancel,
        resume_agent=_resume,
        list_runs=list_runs if list_runs is not None else (lambda *_a, **_k: []),
    )
    return sdk, counts


def test_execute_cloud_task_reattach_run_id_skips_git_and_create(tmp_path: Path) -> None:
    def get_run(run_id: str, _options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        assert run_id == "run-open"
        return _ScriptedRun("finished", "already done", run_id="run-open")

    sdk, counts = _counting_sdk(get_run=get_run)
    record = CloudTaskRecord(
        idempotency_key="key-open",
        started_at=datetime.now(timezone.utc).isoformat(),
        agent_id="agent-1",
        run_id="run-open",
    )
    outcome, loaded = _execute_open(
        tmp_path,
        record,
        sdk,
        needs_repo=True,
        run_git=_fake_run_git(
            {
                ("remote", "get-url", "origin"): subprocess.CompletedProcess(
                    [], 0, "https://github.com/acme/widget", ""
                ),
                ("status", "--porcelain", "--untracked-files=all"): subprocess.CompletedProcess(
                    [], 0, " M src/app.py\n", ""
                ),
            }
        ),
    )
    assert outcome.kind == "finished"
    assert outcome.result_text == "already done"
    assert counts == {"create": 0, "send": 0, "resume": 0, "cancel": 0}
    assert loaded.idempotency_key == "key-open"
    assert loaded.completed_at


def test_execute_cloud_task_agent_id_sends_when_no_runs(tmp_path: Path) -> None:
    def get_run(run_id: str, _options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        assert run_id == "run-1"
        return _ScriptedRun("finished", "sent", run_id="run-1")

    sdk, counts = _counting_sdk(get_run=get_run, list_runs=lambda *_a, **_k: [])
    record = CloudTaskRecord(
        idempotency_key="key-agent",
        started_at=datetime.now(timezone.utc).isoformat(),
        agent_id="agent-1",
    )
    outcome, _loaded = _execute_open(tmp_path, record, sdk)
    assert outcome.kind == "finished"
    assert counts["resume"] == 1
    assert counts["send"] == 1
    assert counts["create"] == 0


def test_execute_cloud_task_idempotency_key_recreates_with_same_key(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def create_agent(**kwargs: Any) -> _FakeAgent:
        seen.update(kwargs)
        return _FakeAgent()

    def get_run(run_id: str, _options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        return _ScriptedRun("finished", "created", run_id=run_id)

    sdk, counts = _counting_sdk(get_run=get_run, create_agent=create_agent)
    record = CloudTaskRecord(
        idempotency_key="key-fixed",
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    outcome, loaded = _execute_open(tmp_path, record, sdk)
    assert outcome.kind == "finished"
    assert counts["create"] == 1
    assert seen["idempotency_key"] == "key-fixed"
    assert loaded.idempotency_key == "key-fixed"


def test_execute_cloud_task_missing_agent_starts_new_attempt(tmp_path: Path) -> None:
    class NotFoundError(Exception):
        pass

    def resume_agent(_agent_id: str) -> None:
        raise NotFoundError("agent not found")

    def get_run(run_id: str, _options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        return _ScriptedRun("finished", "fresh", run_id=run_id)

    sdk, counts = _counting_sdk(get_run=get_run, resume_agent=resume_agent)
    record = CloudTaskRecord(
        idempotency_key="key-gone",
        started_at=datetime.now(timezone.utc).isoformat(),
        agent_id="agent-missing",
    )
    outcome, loaded = _execute_open(tmp_path, record, sdk)
    assert outcome.kind == "finished"
    assert counts["create"] == 1
    assert counts["resume"] == 1
    assert loaded.idempotency_key != "key-gone"


def test_execute_cloud_task_last_error_starts_new_attempt(tmp_path: Path) -> None:
    def get_run(run_id: str, _options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        return _ScriptedRun("finished", "again", run_id=run_id)

    sdk, counts = _counting_sdk(get_run=get_run)
    record = CloudTaskRecord(
        idempotency_key="key-failed",
        started_at=datetime.now(timezone.utc).isoformat(),
        agent_id="agent-1",
        run_id="run-old",
        last_error="remote failed",
    )
    outcome, loaded = _execute_open(tmp_path, record, sdk)
    assert outcome.kind == "finished"
    assert counts["create"] == 1
    assert counts["resume"] == 0
    assert loaded.idempotency_key != "key-failed"
    assert loaded.last_error == ""


def test_execute_cloud_task_expired_attempt_cancels_once(tmp_path: Path) -> None:
    def get_run(_run_id: str, _options: Mapping[str, Any] | None = None) -> _ScriptedRun:
        raise AssertionError("expired attempt must not poll")

    cancelled: list[str] = []

    def cancel_run(run_id: str, *, agent_id: str | None = None) -> None:
        assert agent_id == "agent-1"
        cancelled.append(run_id)

    sdk, counts = _counting_sdk(get_run=get_run, cancel_run=cancel_run)
    started = datetime.now(timezone.utc) - timedelta(seconds=30)
    record = CloudTaskRecord(
        idempotency_key="key-old",
        started_at=started.isoformat(),
        agent_id="agent-1",
        run_id="run-old",
    )
    outcome, loaded = _execute_open(tmp_path, record, sdk, timeout_seconds=10)
    assert outcome.kind == "remote_failure"
    assert outcome.error == "timed out after 10 s"
    assert cancelled == ["run-old"]
    assert counts["cancel"] == 1
    assert counts["create"] == 0
    assert counts["send"] == 0
    assert loaded.last_error == outcome.error