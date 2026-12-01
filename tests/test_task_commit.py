"""Planner and local-cycle commit for which paths a task may stage."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from cyclopsctl.task_commit import commit_baseline_path, ensure_commit_baseline, plan_task_commit

_PATHS = ["src/cyclopsctl/task_commit.py"]


def test_preexisting_dirty_path_is_not_selected() -> None:
    dirty = " M src/cyclopsctl/task_commit.py\n"
    plan = plan_task_commit(
        dirty,
        dirty + " M src/cyclopsctl/other.py\n",
        ["src/cyclopsctl/other.py"],
        task_id=10,
        title="Plan which paths a local task may stage",
    )
    assert "src/cyclopsctl/task_commit.py" not in plan.stage_paths
    assert plan.stage_paths == ("src/cyclopsctl/other.py",)
    assert plan.breaches == ()


def test_clean_change_under_paths_is_selected() -> None:
    plan = plan_task_commit(
        "",
        " M src/cyclopsctl/task_commit.py\n",
        _PATHS,
        task_id=10,
        title="stage",
    )
    assert plan.stage_paths == ("src/cyclopsctl/task_commit.py",)
    assert plan.breaches == ()


def test_changelog_and_readme_selected_when_paths_nonempty() -> None:
    plan = plan_task_commit(
        "",
        " M CHANGELOG.md\n M README.md\n?? docs/tasks/task-commit.md\n M ai-context.md\n",
        _PATHS,
        task_id=10,
        title="stage",
    )
    assert plan.stage_paths == (
        "CHANGELOG.md",
        "README.md",
        "docs/tasks/task-commit.md",
        "ai-context.md",
    )
    assert plan.breaches == ()


def test_change_outside_paths_and_bookkeeping_is_breach() -> None:
    plan = plan_task_commit(
        "",
        " M src/cyclopsctl/loop.py\n",
        _PATHS,
        task_id=10,
        title="stage",
    )
    assert plan.stage_paths == ()
    assert plan.breaches == ("src/cyclopsctl/loop.py",)


def test_denylist_paths_are_neither_staged_nor_breaches() -> None:
    current = "\n".join(
        [
            " M .env",
            " M .env.local",
            " M .env.example",
            " M credentials.json",
            " M secrets/id_rsa",
            "?? keys/server.pem",
            "?? keys/server.key",
            " M .cyclopsctl/state/run.json",
            " M current-handover-prompt.md",
            " M update-handover-prompt.md",
            " M src/cyclopsctl/task_commit.py",
        ]
    )
    plan = plan_task_commit("", current, [], task_id=10, title="stage")
    assert plan.stage_paths == (".env.example", "src/cyclopsctl/task_commit.py")
    assert plan.breaches == ()


def test_empty_paths_stages_changes_outside_the_denylist() -> None:
    plan = plan_task_commit(
        "",
        " M src/cyclopsctl/loop.py\n M .env\n",
        [],
        task_id=10,
        title="stage",
    )
    assert plan.stage_paths == ("src/cyclopsctl/loop.py",)
    assert plan.breaches == ()


def test_subject_length_and_trailer() -> None:
    title = "Plan which paths\na local task may stage " + ("x" * 80)
    plan = plan_task_commit("", "", _PATHS, task_id=10, title=title)
    assert len(plan.subject) == 72
    assert plan.subject.startswith("task 10: Plan which paths a local task may stage ")
    assert "\n" not in plan.subject
    assert plan.body == "Cyclopsctl-Task: 10"


def test_rename_deletion_and_backslash_paths_differ_from_baseline() -> None:
    baseline = " M src\\old.py\n"
    current = "R  src/old.py -> src/cyclopsctl/task_commit.py\n D tests/test_task_commit.py\n"
    plan = plan_task_commit(
        baseline,
        current,
        ["src/cyclopsctl/task_commit.py", "tests/test_task_commit.py"],
        task_id=10,
        title="short",
    )
    assert plan.stage_paths == (
        "src/cyclopsctl/task_commit.py",
        "tests/test_task_commit.py",
    )
    assert "src/old.py" not in plan.stage_paths
    assert plan.subject == "task 10: short"


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def test_commit_baseline_writes_porcelain_on_first_call(tmp_path: Path) -> None:
    _git_init(tmp_path)
    tracked = tmp_path / "tracked.txt"
    tracked.write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    tracked.write_text("b\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("new\n", encoding="utf-8")

    result = ensure_commit_baseline(tmp_path, "master", 11)
    path = commit_baseline_path(tmp_path, "master", 11)
    assert result.baseline_path == path
    assert not result.reused
    assert not result.skip_commit
    assert path.is_file()
    contents = path.read_text(encoding="utf-8")
    assert "tracked.txt" in contents
    assert "new.txt" in contents


def test_commit_baseline_reuses_existing_file(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "first.txt").write_text("x\n", encoding="utf-8")

    first = ensure_commit_baseline(tmp_path, "my/tag", 11)
    original = first.baseline_path
    assert original is not None
    original_text = original.read_text(encoding="utf-8")

    (tmp_path / "second.txt").write_text("y\n", encoding="utf-8")

    second = ensure_commit_baseline(tmp_path, "my/tag", 11)
    assert second.reused
    assert second.baseline_path == original
    assert original.read_text(encoding="utf-8") == original_text


def _seed_commit_queue(root: Path) -> None:
    from cyclopsctl.tasks.store import save_tag_tasks

    tasks = [
        {
            "id": 12,
            "title": "Commit a verified local task",
            "status": "pending",
            "dependencies": [],
            "paths": ["src/app.py"],
        },
        {
            "id": 13,
            "title": "Next task",
            "status": "pending",
            "dependencies": [],
            "paths": ["src/next.py"],
        },
    ]
    path = root / ".cyclopsctl" / "tasks" / "tasks.json"
    save_tag_tasks(path, tasks, tag="master", merge=False)


def _commit_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git_init(root)
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 12\n\nImplement task 12.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    _seed_commit_queue(root)
    subprocess.run(["git", "add", "--", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    return root.resolve()


def _commit_config(root: Path, **extra):
    from cyclopsctl.config import build_run_config

    return build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "tag": "master",
            "plain": True,
            "commit_per_task": True,
            **extra,
        }
    )


def _run_commit_cycle(
    root: Path,
    cfg,
    *,
    breach: bool,
    verify_calls: list,
    on_implement=None,
    on_send=None,
):
    from cursor_sdk import ModelSelection, RunResult

    from cyclopsctl.loop import run_cycles
    from cyclopsctl.models import COMPOSER_MODEL_ID, ModelCapabilities
    from cyclopsctl.routing import ComplexityReport, ModelRouter
    from cyclopsctl.session import CycleSession

    class _FakeRun:
        def __init__(self, run_id: str, agent_id: str) -> None:
            self.id = run_id
            self.agent_id = agent_id

        def wait(self) -> RunResult:
            return RunResult(id=self.id, agent_id=self.agent_id, status="finished")

    class _WritingAgent:
        def __init__(self) -> None:
            self.agent_id = "agent-commit"
            self.sent: list[str] = []
            self.closed = False

        def send(self, prompt: str) -> _FakeRun:
            if on_send is not None:
                on_send(prompt, len(self.sent))
            elif not self.sent:
                if on_implement is not None:
                    on_implement()
                else:
                    (root / "src").mkdir(exist_ok=True)
                    (root / "src" / "app.py").write_text("app\n", encoding="utf-8")
                    (root / "CHANGELOG.md").write_text("log\n", encoding="utf-8")
                    (root / "README.md").write_text("read\n", encoding="utf-8")
                    if breach:
                        (root / "src" / "other.py").write_text("no\n", encoding="utf-8")
            self.sent.append(prompt)
            return _FakeRun(f"run-{len(self.sent)}", self.agent_id)

        def close(self) -> None:
            self.closed = True

    def session_factory(**kwargs) -> CycleSession:
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _WritingAgent(),
        )

    router = ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={3: 3, 4: 3, 12: 3, 13: 3}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )

    import cyclopsctl.loop as loop_mod

    original = loop_mod.run_verification_command

    def _verify(*_args, **_kwargs):
        verify_calls.append(1)
        raise AssertionError("verification must not run on a path breach")

    if breach:
        loop_mod.run_verification_command = _verify
    try:
        return run_cycles(
            cfg,
            router=router,
            session_factory=session_factory,
            sleep_fn=lambda _s: None,
        )
    finally:
        loop_mod.run_verification_command = original


def _head_message(root: Path) -> str:
    completed = subprocess.run(
        ["git", "log", "-1", "--format=%B"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _head_names(root: Path) -> list[str]:
    completed = subprocess.run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip() for line in completed.stdout.splitlines() if line.strip()]


def _task_status(root: Path, task_id: int) -> str:
    import json

    document = json.loads(
        (root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    for task in document["master"]["tasks"]:
        if task["id"] == task_id:
            return task["status"]
    raise AssertionError(f"missing task {task_id}")


def test_clean_change_under_paths_becomes_one_commit(tmp_path: Path) -> None:
    from cyclopsctl.task_commit import commit_baseline_path

    root = _commit_repo(tmp_path)
    result = _run_commit_cycle(
        root,
        _commit_config(root, verification_run_by="off"),
        breach=False,
        verify_calls=[],
    )
    assert result.completed_cycles == 1
    message = _head_message(root)
    assert message.startswith("task 12:")
    assert "Cyclopsctl-Task: 12" in message
    names = _head_names(root)
    assert "src/app.py" in names
    assert "CHANGELOG.md" in names
    assert "README.md" in names
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 13" in handover
    assert _task_status(root, 12) == "done"
    assert not commit_baseline_path(root, "master", 12).exists()


def test_path_breach_exits_before_verification_and_keeps_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from cyclopsctl.errors import exit_code_for
    from cyclopsctl.task_commit import PathBreachError, commit_baseline_path

    root = _commit_repo(tmp_path)
    calls: list[int] = []
    with pytest.raises(PathBreachError) as caught:
        _run_commit_cycle(
            root,
            _commit_config(
                root,
                verification_run_by="orchestrator",
                verification_command="python -c \"print('nope')\"",
            ),
            breach=True,
            verify_calls=calls,
        )
    assert caught.value.exit_code == 1
    assert exit_code_for(caught.value) == 1
    assert calls == []
    err = capsys.readouterr().err
    assert "src/other.py" in err
    assert err.count("path breach") == 1
    assert _head_message(root).strip() == "init"
    assert _task_status(root, 12) == "in-progress"
    assert commit_baseline_path(root, "master", 12).is_file()
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 12" in handover
    assert "# Task ID: 13" not in handover


def _assert_finished_without_commit(root: Path, task_id: int = 12) -> None:
    assert _head_message(root).strip() == "init"
    assert _task_status(root, task_id) == "done"
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 13" in handover
    assert not commit_baseline_path(root, "master", task_id).exists()


def test_missing_author_email_skips_commit_and_removes_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    root = _commit_repo(tmp_path)
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(empty))
    subprocess.run(
        ["git", "config", "--unset", "user.email"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    before = subprocess.run(
        ["git", "config", "--local", "--list"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    with caplog.at_level(logging.WARNING, logger="cyclopsctl.cycle"):
        result = _run_commit_cycle(
            root,
            _commit_config(root, verification_run_by="off"),
            breach=False,
            verify_calls=[],
        )
    assert result.completed_cycles == 1
    _assert_finished_without_commit(root)
    assert "git has no user.name or user.email; not committing." in caplog.text
    after = subprocess.run(
        ["git", "config", "--local", "--list"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert after == before


def test_no_file_changes_logs_and_does_not_commit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    root = _commit_repo(tmp_path)
    with caplog.at_level(logging.WARNING, logger="cyclopsctl.cycle"):
        result = _run_commit_cycle(
            root,
            _commit_config(root, verification_run_by="off"),
            breach=False,
            verify_calls=[],
            on_implement=lambda: None,
        )
    assert result.completed_cycles == 1
    _assert_finished_without_commit(root)
    assert "Task 12: no file changes to commit." in caplog.text


def test_failing_commit_keeps_baseline_and_later_attempt_commits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from cyclopsctl.errors import exit_code_for
    from cyclopsctl.task_commit import TaskCommitError

    root = _commit_repo(tmp_path)
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho hook-blocked >&2\nexit 1\n", encoding="utf-8", newline="\n")
    with pytest.raises(TaskCommitError) as caught:
        _run_commit_cycle(
            root,
            _commit_config(root, verification_run_by="off"),
            breach=False,
            verify_calls=[],
        )
    assert caught.value.exit_code == 1
    assert exit_code_for(caught.value) == 1
    assert "hook-blocked" in capsys.readouterr().err
    assert _head_message(root).strip() == "init"
    assert _task_status(root, 12) == "in-progress"
    assert commit_baseline_path(root, "master", 12).is_file()
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 12" in handover
    hook.unlink()
    result = _run_commit_cycle(
        root,
        _commit_config(root, verification_run_by="off"),
        breach=False,
        verify_calls=[],
    )
    assert result.completed_cycles == 1
    assert "src/app.py" in _head_names(root)
    assert _task_status(root, 12) == "done"
    assert not commit_baseline_path(root, "master", 12).exists()


def test_denylist_file_is_not_staged(tmp_path: Path) -> None:
    root = _commit_repo(tmp_path)

    def _write() -> None:
        (root / "src").mkdir(exist_ok=True)
        (root / "src" / "app.py").write_text("app\n", encoding="utf-8")
        (root / ".env").write_text("SECRET=1\n", encoding="utf-8")

    result = _run_commit_cycle(
        root,
        _commit_config(root, verification_run_by="off"),
        breach=False,
        verify_calls=[],
        on_implement=_write,
    )
    assert result.completed_cycles == 1
    names = _head_names(root)
    assert "src/app.py" in names
    assert ".env" not in names
    assert (root / ".env").is_file()


def test_red_suite_continue_does_not_commit_and_next_task_skips_those_files(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    fake_verification_runs,
) -> None:
    import logging

    root = _commit_repo(tmp_path)
    # Initial run and the one flake retry stay red; the next task's suite passes.
    fake_verification_runs.exit_codes = [1, 1, 0]
    writes = {"n": 0}

    def _write() -> None:
        writes["n"] += 1
        (root / "src").mkdir(exist_ok=True)
        if writes["n"] == 1:
            (root / "src" / "app.py").write_text("app\n", encoding="utf-8")
        else:
            (root / "src" / "next.py").write_text("next\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="cyclopsctl.cycle"):
        result = _run_commit_cycle(
            root,
            _commit_config(
                root,
                cycles=2,
                verification_run_by="orchestrator",
                verification_command="python -m pytest",
                verification_max_fix_attempts=0,
                verification_on_failure="continue",
            ),
            breach=False,
            verify_calls=[],
            on_implement=_write,
        )
    assert result.completed_cycles == 2
    assert "Task 12: verification failed; not committing." in caplog.text
    names = _head_names(root)
    assert "src/next.py" in names
    assert "src/app.py" not in names
    assert (root / "src" / "app.py").is_file()
    assert _task_status(root, 12) == "done"
    assert not commit_baseline_path(root, "master", 12).exists()


def test_non_repo_skips_commit_and_finishes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    root = tmp_path / "plain"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 12\n\nImplement task 12.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": []}',
        encoding="utf-8",
    )
    _seed_commit_queue(root)
    with caplog.at_level(logging.WARNING, logger="cyclopsctl.cycle"):
        result = _run_commit_cycle(
            root,
            _commit_config(root, verification_run_by="off"),
            breach=False,
            verify_calls=[],
            on_implement=lambda: (root / "src").mkdir(exist_ok=True)
            or (root / "src" / "app.py").write_text("app\n", encoding="utf-8"),
        )
    assert result.completed_cycles == 1
    assert _task_status(root, 12) == "done"
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 13" in handover
    assert not commit_baseline_path(root, "master", 12).exists()
    assert "not a git work tree" in caplog.text
    assert (root / "src" / "app.py").is_file()


def test_commit_per_task_false_keeps_finish_without_commit(tmp_path: Path) -> None:
    root = _commit_repo(tmp_path)
    result = _run_commit_cycle(
        root,
        _commit_config(root, verification_run_by="off", commit_per_task=False),
        breach=False,
        verify_calls=[],
    )
    assert result.completed_cycles == 1
    assert _head_message(root).strip() == "init"
    assert _task_status(root, 12) == "done"
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 13" in handover
    assert (root / "src" / "app.py").is_file()


def test_commit_baseline_non_repo_warns_and_writes_no_file(tmp_path: Path) -> None:
    warnings: list[str] = []
    result = ensure_commit_baseline(tmp_path, "master", 11, on_warning=warnings.append)
    assert result.skip_commit
    assert result.baseline_path is None
    assert not commit_baseline_path(tmp_path, "master", 11).exists()
    assert len(warnings) == 1
    assert "not a git work tree" in warnings[0]


def test_cargo_lock_staged_when_cargo_manifests_are_allowed() -> None:
    plan = plan_task_commit(
        "",
        " M Cargo.toml\n M shared/radar-types/Cargo.toml\n M Cargo.lock\n",
        ["Cargo.toml", "shared/radar-types/Cargo.toml"],
        task_id=1,
        title="Add radar types",
    )
    assert plan.stage_paths == (
        "Cargo.toml",
        "shared/radar-types/Cargo.toml",
        "Cargo.lock",
    )
    assert plan.breaches == ()


def test_cargo_lock_is_breach_for_source_only_paths() -> None:
    plan = plan_task_commit(
        "",
        " M shared/radar-types/src/lib.rs\n M Cargo.lock\n",
        ["shared/radar-types/src/lib.rs"],
        task_id=1,
        title="Add radar types",
    )
    assert plan.stage_paths == ("shared/radar-types/src/lib.rs",)
    assert plan.breaches == ("Cargo.lock",)


def test_package_lock_staged_beside_allowed_package_json() -> None:
    plan = plan_task_commit(
        "",
        " M frontend/ais-dashboard/package.json\n"
        " M frontend/ais-dashboard/package-lock.json\n",
        ["frontend/ais-dashboard/package.json"],
        task_id=1,
        title="dashboard deps",
    )
    assert plan.stage_paths == (
        "frontend/ais-dashboard/package.json",
        "frontend/ais-dashboard/package-lock.json",
    )
    assert plan.breaches == ()


def test_package_lock_is_breach_for_source_only_paths() -> None:
    plan = plan_task_commit(
        "",
        " M src/app.py\n M package-lock.json\n",
        ["src/app.py"],
        task_id=1,
        title="app",
    )
    assert plan.stage_paths == ("src/app.py",)
    assert plan.breaches == ("package-lock.json",)


def test_empty_paths_still_stages_unrelated_lockfile() -> None:
    plan = plan_task_commit("", " M Cargo.lock\n", [], task_id=1, title="open")
    assert plan.stage_paths == ("Cargo.lock",)
    assert plan.breaches == ()
    missing = plan_task_commit("", " M Cargo.lock\n", None, task_id=1, title="open")
    assert missing.stage_paths == ("Cargo.lock",)
    assert missing.breaches == ()


@pytest.mark.parametrize(
    ("manifest", "lockfile", "allowed"),
    [
        ("services/ais-fusion/Cargo.toml", "Cargo.lock", True),
        ("services/ais-fusion/Cargo.toml", "services/ais-fusion/Cargo.lock", False),
        ("pyproject.toml", "uv.lock", True),
        ("pyproject.toml", "poetry.lock", True),
        ("pyproject.toml", "Pipfile.lock", False),
        ("requirements.txt", "uv.lock", True),
        ("requirements.txt", "poetry.lock", True),
        ("lib/requirements.txt", "lib/uv.lock", True),
        ("Pipfile", "Pipfile.lock", True),
        ("Pipfile", "uv.lock", False),
        ("go.mod", "go.sum", True),
        ("services/api/go.mod", "services/api/go.sum", True),
        ("services/api/go.mod", "go.sum", False),
        ("composer.json", "composer.lock", True),
        ("Gemfile", "Gemfile.lock", True),
        ("frontend/ais-dashboard/package.json", "package-lock.json", False),
        ("frontend/ais-dashboard/package.json", "frontend/ais-dashboard/yarn.lock", True),
    ],
)
def test_manifest_allows_only_its_companion_lockfile(
    manifest: str,
    lockfile: str,
    allowed: bool,
) -> None:
    plan = plan_task_commit(
        "",
        f" M {lockfile}\n",
        [manifest],
        task_id=1,
        title="lock",
    )
    if allowed:
        assert plan.stage_paths == (lockfile,)
        assert plan.breaches == ()
    else:
        assert plan.stage_paths == ()
        assert plan.breaches == (lockfile,)


def test_worktree_and_land_follow_companion_lockfile_rule() -> None:
    from cyclopsctl.parallel_schedule import paths_to_land
    from cyclopsctl.task_commit import worktree_path_breaches

    cargo_paths = [
        "Cargo.toml",
        "shared/radar-types/Cargo.toml",
        "shared/radar-types/src/lib.rs",
    ]
    assert worktree_path_breaches(
        ["Cargo.lock", "shared/radar-types/src/lib.rs"],
        cargo_paths,
    ) == ()
    assert worktree_path_breaches(
        ["Cargo.lock"],
        ["shared/radar-types/src/lib.rs"],
    ) == ("Cargo.lock",)
    assert worktree_path_breaches(
        ["frontend/ais-dashboard/package-lock.json"],
        ["frontend/ais-dashboard/package.json"],
    ) == ()
    assert worktree_path_breaches(["Cargo.lock", "README.md"], ["Cargo.toml"]) == (
        "README.md",
    )
    assert worktree_path_breaches(["Cargo.lock"], None) == ("Cargo.lock",)
    assert worktree_path_breaches(["Cargo.lock"], []) == ("Cargo.lock",)

    assert paths_to_land(
        ["Cargo.lock", "frontend/ais-dashboard/package-lock.json", ".env", "README.md"],
        ["shared/radar-types/Cargo.toml", "frontend/ais-dashboard/package.json"],
    ) == ("Cargo.lock", "frontend/ais-dashboard/package-lock.json")
    assert paths_to_land(["Cargo.lock"], None) == ()
    assert paths_to_land(["Cargo.lock"], []) == ()
    assert paths_to_land(
        ["services/ais-fusion/Cargo.lock"],
        ["services/ais-fusion/Cargo.toml"],
    ) == ()


def test_new_file_beside_a_listed_file_is_still_a_breach() -> None:
    sibling = plan_task_commit(
        "",
        "?? services/radar-collector/src/stream.rs\n",
        ["services/radar-collector/src/lib.rs"],
        task_id=4,
        title="collector",
    )
    assert sibling.stage_paths == ()
    assert sibling.breaches == ("services/radar-collector/src/stream.rs",)

    other_crate = plan_task_commit(
        "",
        " M shared/radar-types/src/assemble.rs\n",
        ["services/radar-collector/src/lib.rs"],
        task_id=4,
        title="collector",
    )
    assert other_crate.breaches == ("shared/radar-types/src/assemble.rs",)


def test_done_dependency_owns_its_paths_and_a_nearer_task_wins() -> None:
    from cyclopsctl.task_commit import done_dependency_owners, split_breach_owners

    tasks = [
        {
            "id": 1,
            "status": "done",
            "dependencies": [],
            "paths": ["shared/radar-types/src/lib.rs"],
        },
        {
            "id": 3,
            "status": "done",
            "dependencies": ["1"],
            "paths": [
                "shared/radar-types/src/lib.rs",
                "shared/radar-types/src/assemble.rs",
            ],
        },
        {
            "id": 4,
            "status": "in-progress",
            "dependencies": ["3"],
            "paths": ["services/radar-collector/src/lib.rs"],
        },
        {
            "id": 5,
            "status": "pending",
            "dependencies": ["4"],
            "paths": ["services/radar-collector/src/tcp.rs"],
        },
    ]
    assert done_dependency_owners(tasks, 4) == {
        "shared/radar-types/src/lib.rs": 3,
        "shared/radar-types/src/assemble.rs": 3,
    }
    owned, other = split_breach_owners(
        (
            "shared/radar-types/src/assemble.rs",
            "services/radar-collector/src/stream.rs",
        ),
        done_dependency_owners(tasks, 4),
    )
    assert owned == {3: ("shared/radar-types/src/assemble.rs",)}
    assert other == ("services/radar-collector/src/stream.rs",)
    pending = plan_task_commit(
        "",
        " M services/radar-collector/src/tcp.rs\n",
        ["services/radar-collector/src/lib.rs"],
        task_id=4,
        title="collector",
    )
    assert pending.breaches == ("services/radar-collector/src/tcp.rs",)


def test_baseline_match_is_not_staged() -> None:
    porcelain = "?? shared/radar-types/src/lib.rs\n?? boot-no-storage.err\n M CHANGELOG.md\n"
    plan = plan_task_commit(
        porcelain,
        porcelain,
        ["shared/radar-types/src/lib.rs"],
        task_id=4,
        title="collector",
    )
    assert plan.stage_paths == ()
    assert plan.breaches == ()


def test_worktree_rejects_unlisted_sibling() -> None:
    from cyclopsctl.parallel_schedule import paths_to_land
    from cyclopsctl.task_commit import worktree_path_breaches

    assert worktree_path_breaches(
        ["services/radar-collector/src/stream.rs"],
        ["services/radar-collector/src/lib.rs"],
    ) == ("services/radar-collector/src/stream.rs",)
    assert paths_to_land(
        ["services/radar-collector/src/stream.rs"],
        ["services/radar-collector/src/lib.rs"],
    ) == ()


def test_baseline_directory_uses_store_tag_when_config_tag_unset(tmp_path: Path) -> None:
    from cyclopsctl.logging import CycleLogger
    from cyclopsctl.loop import (
        _ensure_commit_baseline_before_implementation,
        _local_commit_baseline,
    )
    from cyclopsctl.tasks.store import TaskStore
    from cyclopsctl.tasks.types import NextTaskResult

    root = _commit_repo(tmp_path)
    TaskStore(root).set_current_tag("radar")
    task = NextTaskResult(
        task_id="1",
        title="Add radar types",
        status="in-progress",
        priority="high",
        complexity=3,
        tag="radar",
    )
    unset = _commit_config(root, tag=None)
    _ensure_commit_baseline_before_implementation(
        unset,
        task=task,
        log=CycleLogger(),
        cycle_number=1,
    )
    radar_baseline = commit_baseline_path(root, "radar", 1)
    master_baseline = commit_baseline_path(root, "master", 1)
    assert radar_baseline.is_file()
    assert not master_baseline.exists()
    assert _local_commit_baseline(unset, task) == radar_baseline

    explicit_master = _commit_config(root, tag="master")
    _ensure_commit_baseline_before_implementation(
        explicit_master,
        task=task,
        log=CycleLogger(),
        cycle_number=1,
    )
    assert master_baseline.is_file()
    assert radar_baseline.is_file()
    assert master_baseline.resolve() != radar_baseline.resolve()
    assert _local_commit_baseline(explicit_master, task) == master_baseline
    assert _local_commit_baseline(unset, task) == radar_baseline


def test_path_repair_moves_the_extra_file_then_commits(tmp_path: Path) -> None:
    import json

    root = _commit_repo(tmp_path)

    def on_send(prompt: str, index: int) -> None:
        if index == 0:
            (root / "src").mkdir(exist_ok=True)
            (root / "src" / "app.py").write_text("app\n", encoding="utf-8")
            (root / "CHANGELOG.md").write_text("log\n", encoding="utf-8")
            (root / "README.md").write_text("read\n", encoding="utf-8")
            (root / "src" / "other.py").write_text("no\n", encoding="utf-8")
        elif "Path breach repair" in prompt:
            (root / "src" / "other.py").unlink()

    result = _run_commit_cycle(
        root,
        _commit_config(root, verification_run_by="off"),
        breach=False,
        verify_calls=[],
        on_send=on_send,
    )
    assert result.completed_cycles == 1
    names = _head_names(root)
    assert "src/app.py" in names
    assert "src/other.py" not in names
    record = json.loads(
        (root / ".cyclopsctl" / "logs" / "path-repair.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[-1]
    )
    assert record["action"] == "repaired"
    assert record["task_id"] == 12
    assert record["breach_paths"] == ["src/other.py"]


def test_dependency_breach_reopens_the_owner_then_that_task_commits(
    tmp_path: Path,
) -> None:
    import json

    from cyclopsctl.tasks.store import save_tag_tasks

    root = _commit_repo(tmp_path)
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 3,
                "title": "Assemble tracks",
                "status": "done",
                "dependencies": [],
                "paths": ["shared/radar-types/src/assemble.rs"],
            },
            {
                "id": 4,
                "title": "Publish tracks",
                "status": "pending",
                "dependencies": ["3"],
                "paths": ["services/radar-collector/src/lib.rs"],
            },
            {
                "id": 13,
                "title": "Next task",
                "status": "pending",
                "dependencies": [],
                "paths": ["src/next.py"],
            },
        ],
        tag="master",
        merge=False,
    )
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 4\n\nImplement task 4.\n",
        encoding="utf-8",
    )

    def on_send(prompt: str, index: int) -> None:
        if index != 0:
            return
        if "# Task ID: 4" in prompt:
            assemble = root / "shared/radar-types/src/assemble.rs"
            assemble.parent.mkdir(parents=True, exist_ok=True)
            assemble.write_text("epoch\n", encoding="utf-8")
            lib = root / "services/radar-collector/src/lib.rs"
            lib.parent.mkdir(parents=True, exist_ok=True)
            lib.write_text("lib\n", encoding="utf-8")
        elif "# Task ID: 3" in prompt:
            assemble = root / "shared/radar-types/src/assemble.rs"
            assemble.write_text("epoch fixed\n", encoding="utf-8")

    result = _run_commit_cycle(
        root,
        _commit_config(root, cycles=2, verification_run_by="off"),
        breach=False,
        verify_calls=[],
        on_send=on_send,
    )
    assert result.completed_cycles == 2
    assert result.outcomes[0].verification_result == "reopened"
    assert _task_status(root, 3) == "done"
    assert _task_status(root, 4) == "pending"
    message = _head_message(root)
    assert message.startswith("task 3:")
    names = _head_names(root)
    assert "shared/radar-types/src/assemble.rs" in names
    assert "services/radar-collector/src/lib.rs" not in names
    handover = (root / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 4" in handover
    record = json.loads(
        (root / ".cyclopsctl" / "logs" / "path-repair.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()[-1]
    )
    assert record["action"] == "reopened"
    assert record["task_id"] == 4
    assert record["reopened_task_ids"] == [3]
    assert "shared/radar-types/src/assemble.rs" in record["breach_paths"]
