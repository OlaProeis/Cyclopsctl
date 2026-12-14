"""Batch planning for non-overlapping local tasks."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cyclopsctl.host import MemoryStatus
from cyclopsctl.loop import _plan_and_mark_local_batch
from cyclopsctl.parallel_schedule import (
    PARALLEL_PHASE_IMPLEMENTING,
    DirtyMainCheckoutError,
    ParallelWorktreeError,
    compose_parallel_worktree_implementation_prompt,
    ensure_clean_main_for_multi_task_batch,
    ensure_parallel_worktrees_for_batch,
    parallel_record_path,
    parallel_worktree_path,
    plan_local_batch,
    render_clean_main_checkout_prompt,
)
from cyclopsctl.prompt import HandoverTestBudget
from cyclopsctl.phases.definitions import PhaseDefinition, PhasesConfig
from cyclopsctl.phases.selection import PhasesContext
from cyclopsctl.tasks.cli import get_task_by_id
from cyclopsctl.tasks.store import save_tag_tasks


def _task(
    task_id: int,
    paths: list[str] | None,
    *,
    status: str = "pending",
    dependencies: list[int] | None = None,
    executor: str | None = None,
    phase: str | None = None,
) -> dict:
    task: dict = {
        "id": task_id,
        "title": f"task {task_id}",
        "status": status,
        "dependencies": dependencies or [],
    }
    if paths is not None:
        task["paths"] = paths
    if executor is not None:
        task["executor"] = executor
    if phase is not None:
        task["phase"] = phase
    return task


def _plan(**kwargs):
    defaults = {
        "max_agents": 2,
        "cycles_remaining": 3,
        "pinned": False,
    }
    defaults.update(kwargs)
    tasks = defaults.pop("tasks")
    anchor_id = defaults.pop("anchor_id")
    return plan_local_batch(tasks, anchor_id=anchor_id, **defaults)


def test_overlap_is_skipped_and_later_task_is_taken() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/a.py"]),
        _task(3, ["tests/test_b.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1)
    assert plan.task_ids == (1, 3)
    assert plan.slots_used == 2
    assert "skip 2: paths overlap 1" in plan.log_lines
    assert "batch: 1, 3" in plan.log_lines


def test_unsatisfied_dependency_stops_the_walk() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"], dependencies=[9]),
        _task(9, ["src/dep.py"], status="pending"),
        _task(3, ["tests/test_c.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1, max_agents=3)
    assert plan.task_ids == (1,)
    assert any(line == "stop 2: dependencies" for line in plan.log_lines)


def test_done_dependency_does_not_stop_the_walk() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"], dependencies=[9]),
        _task(9, ["src/dep.py"], status="done"),
        _task(3, ["tests/test_c.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1, max_agents=3)
    assert plan.task_ids == (1, 2, 3)


def test_cloud_task_stops_the_walk() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"], executor="cloud"),
        _task(3, ["tests/test_c.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1, max_agents=3)
    assert plan.task_ids == (1,)
    assert "stop 2: cloud task" in plan.log_lines


def test_phase_outside_current_stops_the_walk() -> None:
    tasks = [
        _task(1, ["src/a.py"], phase="G0"),
        _task(2, ["src/b.py"], phase="G9"),
        _task(3, ["tests/test_c.py"], phase="G0"),
    ]
    phases = PhasesContext(
        config=PhasesConfig(tag="master", phases=(PhaseDefinition(name="G0"),)),
    )
    plan = _plan(tasks=tasks, anchor_id=1, max_agents=3, phases_ctx=phases)
    assert plan.task_ids == (1,)
    assert "stop 2: phase" in plan.log_lines


def test_pinned_task_caps_the_batch() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1, pinned=True)
    assert plan.task_ids == (1,)
    assert plan.slots_used == 1
    assert "running one at a time: pinned task" in plan.log_lines


def test_max_agents_caps_the_batch() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1, max_agents=1, cycles_remaining=3)
    assert plan.task_ids == (1,)
    assert "running one at a time: max_agents" in plan.log_lines


def test_cycles_one_is_a_batch_of_one_and_members_consume_a_slot() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"]),
        _task(3, ["tests/c.py"]),
    ]
    one = _plan(tasks=tasks, anchor_id=1, max_agents=3, cycles_remaining=1)
    assert one.task_ids == (1,)
    assert one.slots_used == 1
    assert "running one at a time: cycles" in one.log_lines

    two = _plan(tasks=tasks, anchor_id=1, max_agents=3, cycles_remaining=2)
    assert two.task_ids == (1, 2)
    assert two.slots_used == 2


def test_low_free_memory_keeps_a_batch_of_one() -> None:
    tasks = [
        _task(1, ["src/a.py"]),
        _task(2, ["src/b.py"]),
    ]
    reads = {"count": 0}

    def memory_status():
        reads["count"] += 1
        return MemoryStatus(total=100, available=10)

    plan = _plan(
        tasks=tasks,
        anchor_id=1,
        max_agents=3,
        memory_status_fn=memory_status,
    )
    assert plan.task_ids == (1,)
    assert reads["count"] == 1
    assert "not enough free memory for a second agent" in plan.log_lines


def test_cloud_anchor_and_missing_paths_are_batches_of_one() -> None:
    cloud = [_task(1, ["src/a.py"], executor="cloud"), _task(2, ["src/b.py"])]
    assert _plan(tasks=cloud, anchor_id=1).task_ids == (1,)
    assert "running one at a time: cloud task" in _plan(tasks=cloud, anchor_id=1).log_lines

    missing = [_task(1, None), _task(2, ["src/b.py"])]
    plan = _plan(tasks=missing, anchor_id=1)
    assert plan.task_ids == (1,)
    assert "running one at a time: no path list" in plan.log_lines

    root = [_task(1, ["."]), _task(2, ["src/b.py"])]
    assert _plan(tasks=root, anchor_id=1).log_lines == (
        "running one at a time: no path list",
    )


def test_run_cycles_marks_every_batch_member_in_progress(tmp_path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    tasks = [
        {
            "id": 1,
            "title": "anchor",
            "description": "d",
            "status": "pending",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/a.py"],
        },
        {
            "id": 2,
            "title": "partner",
            "description": "d",
            "status": "pending",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/b.py"],
        },
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    warnings: list[str] = []
    log = SimpleNamespace(log_warning=lambda message, **_context: warnings.append(message))
    config = SimpleNamespace(
        project_root=tmp_path,
        tag="master",
        parallel=SimpleNamespace(max_agents=2),
        pinned_task_id=None,
        dry_run=False,
    )
    _plan_and_mark_local_batch(
        config,
        anchor_id=1,
        cycles_remaining=2,
        log=log,
        cycle_number=1,
    )
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "in-progress"
    assert "batch: 1, 2" in warnings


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


def _git_commit_all(repo: Path, message: str = "init") -> None:
    subprocess.run(["git", "add", "--", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", message],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _worktree_count(repo: Path) -> int:
    completed = subprocess.run(
        ["git", "worktree", "list"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return len([line for line in (completed.stdout or "").splitlines() if line.strip()])


def _save_two_task_store(repo: Path) -> None:
    tasks = [
        {
            "id": 1,
            "title": "anchor",
            "description": "d",
            "status": "pending",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/a.py"],
        },
        {
            "id": 2,
            "title": "partner",
            "description": "d",
            "status": "pending",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/b.py"],
        },
    ]
    save_tag_tasks(repo / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")


def test_dirty_file_outside_denylist_blocks_a_two_task_batch(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    (tmp_path / "src" / "dirt.py").write_text("dirty\n", encoding="utf-8")
    _save_two_task_store(tmp_path)

    with patch("cyclopsctl.parallel_schedule.ensure_parallel_worktrees_for_batch") as worktrees:
        with pytest.raises(DirtyMainCheckoutError) as caught:
            _plan_and_mark_local_batch(
                SimpleNamespace(
                    project_root=tmp_path,
                    tag="master",
                    parallel=SimpleNamespace(max_agents=2),
                    pinned_task_id=None,
                    dry_run=False,
                ),
                anchor_id=1,
                cycles_remaining=2,
                log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
                cycle_number=1,
            )
        assert caught.value.paths == ("src/dirt.py",)
        worktrees.assert_not_called()

    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "pending"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "pending"
    assert _worktree_count(tmp_path) == 1


def test_recovery_that_clears_dirt_allows_the_batch(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    dirt = tmp_path / "src" / "dirt.py"
    dirt.write_text("dirty\n", encoding="utf-8")
    _save_two_task_store(tmp_path)
    seen: list[tuple[tuple[int, ...], tuple[str, ...]]] = []

    def recover(task_ids: tuple[int, ...], paths: tuple[str, ...]) -> None:
        seen.append((task_ids, paths))
        dirt.unlink()

    with patch("cyclopsctl.parallel_schedule.ensure_parallel_worktrees_for_batch") as worktrees:
        _plan_and_mark_local_batch(
            SimpleNamespace(
                project_root=tmp_path,
                tag="master",
                parallel=SimpleNamespace(max_agents=2),
                pinned_task_id=None,
                dry_run=False,
            ),
            anchor_id=1,
            cycles_remaining=2,
            log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
            cycle_number=1,
            recover_fn=recover,
        )
        worktrees.assert_called_once()

    assert seen == [((1, 2), ("src/dirt.py",))]
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "in-progress"


def test_recovery_that_leaves_dirt_still_blocks_the_batch(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    (tmp_path / "src" / "dirt.py").write_text("dirty\n", encoding="utf-8")
    _save_two_task_store(tmp_path)
    calls: list[tuple[str, ...]] = []

    def recover(_task_ids: tuple[int, ...], paths: tuple[str, ...]) -> None:
        calls.append(paths)

    with patch("cyclopsctl.parallel_schedule.ensure_parallel_worktrees_for_batch") as worktrees:
        with pytest.raises(DirtyMainCheckoutError) as caught:
            _plan_and_mark_local_batch(
                SimpleNamespace(
                    project_root=tmp_path,
                    tag="master",
                    parallel=SimpleNamespace(max_agents=2),
                    pinned_task_id=None,
                    dry_run=False,
                ),
                anchor_id=1,
                cycles_remaining=2,
                log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
                cycle_number=1,
                recover_fn=recover,
            )
        assert caught.value.paths == ("src/dirt.py",)
        worktrees.assert_not_called()

    assert calls == [("src/dirt.py",)]
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "pending"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "pending"


def test_clean_main_prompt_names_paths_and_forbids_push() -> None:
    prompt = render_clean_main_checkout_prompt(
        ("pytest-tmp-hold/hold", "src/dirt.py"),
        (5, 6),
    )
    assert "pytest-tmp-hold/hold" in prompt
    assert "src/dirt.py" in prompt
    assert "5, 6" in prompt
    assert "Do not push." in prompt
    assert "current-handover-prompt.md" in prompt
    assert ".cyclopsctl/" in prompt


def test_failed_clean_main_agent_is_closed_and_does_not_raise(tmp_path: Path) -> None:
    from cyclopsctl.budget import BudgetConfig
    from cyclopsctl.loop import _recover_dirty_main_checkout

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "dirt.py").write_text("dirty\n", encoding="utf-8")
    warnings: list[str] = []

    class Session:
        def __init__(self) -> None:
            self.closed = False
            self.prompt = ""

        def start_implementation(self, prompt: str) -> None:
            self.prompt = prompt
            raise RuntimeError("bridge down")

        def close(self) -> None:
            self.closed = True

    session = Session()
    _recover_dirty_main_checkout(
        SimpleNamespace(
            project_root=tmp_path,
            cycles=10,
            budget=BudgetConfig(update_timeout_minutes=20),
        ),
        task_ids=(5, 6),
        paths=("src/dirt.py",),
        model_router=SimpleNamespace(
            route=lambda _task_id, min_tier=None: SimpleNamespace(model="composer")
        ),
        make_session=lambda **_kwargs: session,
        log=SimpleNamespace(
            log_warning=lambda message, **_kwargs: warnings.append(message),
            begin_clean_main_dashboard=lambda *_args, **_kwargs: None,
        ),
        cycle_number=4,
    )

    assert session.closed
    assert "src/dirt.py" in session.prompt
    assert "clean-main agent failed" in warnings
    assert "main checkout still dirty after cleanup agent" in warnings


def test_denylist_only_dirt_does_not_block_multi_task_batch(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    (tmp_path / ".cyclopsctl").mkdir(parents=True)
    (tmp_path / ".cyclopsctl" / "state.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / "current-handover-prompt.md").write_text("handover\n", encoding="utf-8")
    _save_two_task_store(tmp_path)

    _plan_and_mark_local_batch(
        SimpleNamespace(
            project_root=tmp_path,
            tag="master",
            parallel=SimpleNamespace(max_agents=2),
            pinned_task_id=None,
            dry_run=False,
        ),
        anchor_id=1,
        cycles_remaining=2,
        log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
        cycle_number=1,
    )

    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "in-progress"


def test_worktree_paths_sit_outside_the_project_root(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    _save_two_task_store(tmp_path)

    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")

    root = tmp_path.resolve()
    for task_id in (1, 2):
        worktree = parallel_worktree_path(root, task_id).resolve()
        assert worktree.is_dir()
        assert root not in worktree.parents and worktree != root
        assert (root / ".cyclopsctl") not in worktree.parents
        record_path = parallel_record_path(root, "master", task_id)
        payload = json.loads(record_path.read_text(encoding="utf-8"))
        assert payload["phase"] == PARALLEL_PHASE_IMPLEMENTING
        assert "baselineCommit" in payload
        assert payload["taskId"] == task_id
        assert payload["worktreePath"] == worktree.as_posix()


def test_second_batch_schedule_reuses_existing_worktrees(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    _save_two_task_store(tmp_path)

    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    first_count = _worktree_count(tmp_path)

    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    assert _worktree_count(tmp_path) == first_count


def test_sibling_worktree_inside_foreign_repo_exits_before_agents(tmp_path: Path) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    _git_init(outer)
    (outer / "readme.md").write_text("outer\n", encoding="utf-8")
    _git_commit_all(outer)

    inner = outer / "project"
    inner.mkdir()
    _git_init(inner)
    (inner / "src").mkdir()
    (inner / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (inner / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(inner)
    save_tag_tasks(
        inner / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            {
                "id": 1,
                "title": "anchor",
                "description": "d",
                "status": "pending",
                "dependencies": [],
                "priority": "high",
                "paths": ["src/a.py"],
            },
            {
                "id": 2,
                "title": "partner",
                "description": "d",
                "status": "pending",
                "dependencies": [],
                "priority": "high",
                "paths": ["src/b.py"],
            },
        ],
        tag="master",
    )

    with pytest.raises(ParallelWorktreeError):
        _plan_and_mark_local_batch(
            SimpleNamespace(
                project_root=inner,
                tag="master",
                parallel=SimpleNamespace(max_agents=2),
                pinned_task_id=None,
                dry_run=False,
            ),
            anchor_id=1,
            cycles_remaining=2,
            log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
            cycle_number=1,
        )

    assert get_task_by_id(inner, "1", tag="master").task.status == "pending"
    assert get_task_by_id(inner, "2", tag="master").task.status == "pending"
    assert _worktree_count(inner) == 1


def test_batch_of_one_skips_dirty_main_check(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    (tmp_path / "src" / "dirt.py").write_text("dirty\n", encoding="utf-8")
    _save_two_task_store(tmp_path)

    ensure_clean_main_for_multi_task_batch(tmp_path, (1,))

    with (
        patch("cyclopsctl.parallel_schedule.ensure_clean_main_for_multi_task_batch") as clean,
        patch("cyclopsctl.parallel_schedule.ensure_parallel_worktrees_for_batch") as worktrees,
    ):
        _plan_and_mark_local_batch(
            SimpleNamespace(
                project_root=tmp_path,
                tag="master",
                parallel=SimpleNamespace(max_agents=1),
                pinned_task_id=None,
                dry_run=False,
            ),
            anchor_id=1,
            cycles_remaining=2,
            log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
            cycle_number=1,
        )
        clean.assert_not_called()
        worktrees.assert_not_called()

    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "pending"


def test_parallel_agents_receive_per_task_compose_prompts(tmp_path: Path) -> None:
    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    anchor_marker = "ANCHOR_ONLY_ON_DISK_HANDOVER_BODY"
    (tmp_path / "current-handover-prompt.md").write_text(
        f"# Task ID: 1\n\n{anchor_marker}\n",
        encoding="utf-8",
    )
    (tmp_path / "ai-context.md").write_text("# AI Context\nrules\n", encoding="utf-8")
    tasks = [
        {
            "id": 1,
            "title": "anchor task",
            "description": "anchor desc",
            "details": "anchor details",
            "testStrategy": "pytest tests/test_a.py",
            "status": "in-progress",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/a.py"],
        },
        {
            "id": 2,
            "title": "partner task",
            "description": "partner desc",
            "details": "partner details",
            "testStrategy": "pytest tests/test_b.py",
            "status": "in-progress",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/b.py"],
        },
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    worktree_one = parallel_worktree_path(tmp_path, 1)
    worktree_two = parallel_worktree_path(tmp_path, 2)
    worktree_one.mkdir(parents=True)
    worktree_two.mkdir(parents=True)
    budget = HandoverTestBudget(test_timeout_minutes=15)
    ai_context = tmp_path / "ai-context.md"
    on_disk = (tmp_path / "current-handover-prompt.md").read_text(encoding="utf-8")

    anchor_prompt, _ = compose_parallel_worktree_implementation_prompt(
        main_project_root=tmp_path,
        worktree_root=worktree_one,
        task_id=1,
        ai_context_path=ai_context,
        tag="master",
        test_budget=budget,
        attach_ai_context=False,
    )
    partner_prompt, _ = compose_parallel_worktree_implementation_prompt(
        main_project_root=tmp_path,
        worktree_root=worktree_two,
        task_id=2,
        ai_context_path=ai_context,
        tag="master",
        test_budget=budget,
        attach_ai_context=False,
    )

    assert "# Task ID: 1" in anchor_prompt
    assert "`src/a.py`" in anchor_prompt
    assert "Do **not** commit." in anchor_prompt
    assert "names a different task, ignore it." in anchor_prompt
    assert str(worktree_one.resolve()) in anchor_prompt
    assert "anchor details" in anchor_prompt
    assert "pytest tests/test_a.py" in anchor_prompt

    assert "# Task ID: 2" in partner_prompt
    assert "`src/b.py`" in partner_prompt
    assert "Do **not** commit." in partner_prompt
    assert "names a different task, ignore it." in partner_prompt
    assert str(worktree_two.resolve()) in partner_prompt
    assert "partner details" in partner_prompt
    assert "pytest tests/test_b.py" in partner_prompt

    assert partner_prompt.strip() != on_disk.strip()
    assert anchor_marker not in partner_prompt
    assert partner_prompt.index("# Task ID: 2") < partner_prompt.index("partner details")


def _passing_result(log_path: Path):
    from cyclopsctl.verification import VerificationResult

    return VerificationResult(
        command="python -m pytest",
        exit_code=0,
        duration_seconds=0.1,
        log_path=log_path,
        output_tail="ok",
    )


def _failing_result(log_path: Path):
    from cyclopsctl.verification import VerificationResult

    return VerificationResult(
        command="python -m pytest",
        exit_code=1,
        duration_seconds=0.1,
        log_path=log_path,
        output_tail="fail",
    )


class _ScriptedAgent:
    def __init__(self, task_id: int, *, hold: bool = False) -> None:
        self.task_id = task_id
        self.hold = hold
        self.cancelled = False
        self.fix_prompts: list[str] = []
        self._release = __import__("threading").Event()

    def wait(self) -> None:
        if not self.hold:
            return
        self._release.wait(timeout=5)

    def cancel(self) -> None:
        self.cancelled = True
        self._release.set()

    def run_verify_fix(self, prompt: str) -> None:
        self.fix_prompts.append(prompt)


def test_worktree_verification_uses_pythonpath_and_ready_to_land(tmp_path: Path) -> None:
    import os
    import threading

    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_READY_TO_LAND,
        load_parallel_record,
        run_parallel_worktree_batch,
        worktree_subprocess_env,
    )

    worktrees = {}
    for task_id in (1, 2):
        worktree = parallel_worktree_path(tmp_path, task_id)
        (worktree / "src").mkdir(parents=True)
        worktrees[task_id] = worktree
        record = parallel_record_path(tmp_path, "master", task_id)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "worktreePath": worktree.resolve().as_posix(),
                    "taskId": task_id,
                    "phase": PARALLEL_PHASE_IMPLEMENTING,
                }
            ),
            encoding="utf-8",
        )

    calls: list[dict] = []
    active = {"n": 0}
    gate = threading.Lock()
    updates: list[int] = []
    applies: list[int] = []
    first_verified = threading.Event()
    held: dict[int, _ScriptedAgent] = {}

    def run_command(command, *, project_root, log_path, env, **_kwargs):
        with gate:
            assert active["n"] == 0
            active["n"] += 1
        try:
            calls.append(
                {
                    "command": command,
                    "cwd": Path(project_root),
                    "env": dict(env),
                    "log": Path(log_path),
                }
            )
            if len(calls) == 1:
                first_verified.set()
            return _passing_result(Path(log_path))
        finally:
            with gate:
                active["n"] -= 1

    def start_agent(task_id: int, worktree: Path) -> _ScriptedAgent:
        assert worktree == worktrees[task_id]
        handle = _ScriptedAgent(task_id, hold=(task_id == 2))
        held[task_id] = handle
        if task_id == 2:

            def _release_after_first() -> None:
                assert first_verified.wait(timeout=5)
                handle._release.set()

            threading.Thread(target=_release_after_first, daemon=True).start()
        return handle

    outcomes = run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(1, 2),
        cycle_number=4,
        command="python -m pytest",
        on_failure="stop",
        start_agent=start_agent,
        base_env={"PYTHONPATH": "EXISTING"},
        run_command=run_command,
        apply_fn=applies.append,
        update_fn=updates.append,
        max_fix_attempts=0,
    )

    assert updates == []
    assert applies == []
    assert [item.task_id for item in outcomes] == [1, 2]
    assert all(item.ready_to_land and not item.skip_commit for item in outcomes)
    assert [call["cwd"] for call in calls] == [worktrees[1].resolve(), worktrees[2].resolve()]
    for task_id, call in zip((1, 2), calls):
        expected = worktree_subprocess_env(worktrees[task_id], {"PYTHONPATH": "EXISTING"})
        assert call["env"]["PYTHONPATH"] == expected["PYTHONPATH"]
        parts = call["env"]["PYTHONPATH"].split(os.pathsep)
        assert parts[0] == str((worktrees[task_id].resolve() / "src"))
        assert parts[1] == str(worktrees[task_id].resolve())
        assert parts[2] == "EXISTING"
        assert call["log"] == (
            tmp_path / ".cyclopsctl" / "logs" / f"verify-task-{task_id}-cycle-4.log"
        )
        record = load_parallel_record(tmp_path, "master", task_id)
        assert record is not None
        assert record["phase"] == PARALLEL_PHASE_READY_TO_LAND
        assert "skipCommit" not in record


def test_stop_on_verification_failure_does_not_apply(tmp_path: Path) -> None:
    from cyclopsctl.verification import VerificationFailedError
    from cyclopsctl.parallel_schedule import load_parallel_record, run_parallel_worktree_batch

    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    for task_id in (1, 2):
        worktree = parallel_worktree_path(tmp_path, task_id)
        worktree.mkdir(parents=True)
        record = parallel_record_path(tmp_path, "master", task_id)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "worktreePath": worktree.resolve().as_posix(),
                    "taskId": task_id,
                    "phase": PARALLEL_PHASE_IMPLEMENTING,
                }
            ),
            encoding="utf-8",
        )

    applies: list[int] = []
    updates: list[int] = []
    handles: dict[int, _ScriptedAgent] = {}

    def start_agent(task_id: int, _worktree: Path) -> _ScriptedAgent:
        handle = _ScriptedAgent(task_id, hold=(task_id == 2))
        handles[task_id] = handle
        return handle

    def run_command(command, *, project_root, log_path, env, **_kwargs):
        return _failing_result(Path(log_path))

    with pytest.raises(VerificationFailedError):
        run_parallel_worktree_batch(
            project_root=tmp_path,
            tag="master",
            task_ids=(1, 2),
            cycle_number=1,
            command="python -m pytest",
            on_failure="stop",
            start_agent=start_agent,
            run_command=run_command,
            apply_fn=applies.append,
            update_fn=updates.append,
            max_fix_attempts=0,
        )

    assert applies == []
    assert updates == []
    assert handles[2].cancelled
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "in-progress"
    for task_id in (1, 2):
        record = load_parallel_record(tmp_path, "master", task_id)
        assert record is not None
        assert record["phase"] == PARALLEL_PHASE_IMPLEMENTING


def test_interrupt_cancels_parallel_agents_without_landing(tmp_path: Path) -> None:
    import threading

    from cyclopsctl.interrupt import RunInterruptedError
    from cyclopsctl.parallel_schedule import load_parallel_record, run_parallel_worktree_batch

    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    for task_id in (1, 2):
        worktree = parallel_worktree_path(tmp_path, task_id)
        worktree.mkdir(parents=True)
        record = parallel_record_path(tmp_path, "master", task_id)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "worktreePath": worktree.resolve().as_posix(),
                    "taskId": task_id,
                    "phase": PARALLEL_PHASE_IMPLEMENTING,
                }
            ),
            encoding="utf-8",
        )

    handles: dict[int, _ScriptedAgent] = {}
    agents_started = threading.Event()
    stop = threading.Event()

    def start_agent(task_id: int, worktree: Path) -> _ScriptedAgent:
        assert parallel_worktree_path(tmp_path, task_id) == worktree
        handle = _ScriptedAgent(task_id, hold=True)
        handles[task_id] = handle
        if len(handles) == 2:
            agents_started.set()
        return handle

    def stop_requested() -> bool:
        return stop.is_set()

    def _wait_for_agents_then_interrupt() -> None:
        assert agents_started.wait(timeout=5)
        stop.set()

    threading.Thread(target=_wait_for_agents_then_interrupt, daemon=True).start()

    with patch(
        "cyclopsctl.parallel_schedule.land_ready_worktrees",
    ) as land_mock, patch(
        "cyclopsctl.parallel_schedule.finish_landed_tasks",
    ) as finish_mock:
        try:
            run_parallel_worktree_batch(
                project_root=tmp_path,
                tag="master",
                task_ids=(1, 2),
                cycle_number=7,
                command="python -m pytest",
                on_failure="stop",
                start_agent=start_agent,
                verification_due=False,
                stop_requested=stop_requested,
            )
        except RunInterruptedError as exc:
            interrupt_exc = exc
        else:
            pytest.fail("expected RunInterruptedError")
            interrupt_exc = None  # unreachable

        land_mock.assert_not_called()
        finish_mock.assert_not_called()

    assert interrupt_exc is not None
    assert interrupt_exc.exit_code == 130
    assert handles[1].cancelled and handles[2].cancelled
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "in-progress"
    for task_id in (1, 2):
        worktree = parallel_worktree_path(tmp_path, task_id)
        assert worktree.is_dir()
        record = load_parallel_record(tmp_path, "master", task_id)
        assert record is not None
        assert record["phase"] == PARALLEL_PHASE_IMPLEMENTING


def test_worktree_changelog_edit_parks_with_breach(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_PARKED,
        PARALLEL_PHASE_READY_TO_LAND,
        PARALLEL_PARK_REASON_BREACH,
        load_parallel_record,
        run_parallel_worktree_batch,
    )

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("log\n", encoding="utf-8")
    _git_commit_all(tmp_path)

    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")

    worktree_one = parallel_worktree_path(tmp_path, 1)
    worktree_two = parallel_worktree_path(tmp_path, 2)
    (worktree_one / "src" / "a.py").write_text("changed\n", encoding="utf-8")
    (worktree_one / "CHANGELOG.md").write_text("breach\n", encoding="utf-8")
    (worktree_two / "src" / "b.py").write_text("ok\n", encoding="utf-8")

    applies: list[int] = []
    updates: list[int] = []
    verify_calls: list[int] = []

    def start_agent(task_id: int, _worktree: Path) -> _ScriptedAgent:
        return _ScriptedAgent(task_id)

    def run_command(command, *, project_root, log_path, env, **_kwargs):
        verify_calls.append(int(Path(project_root).name))
        return _passing_result(Path(log_path))

    def task_paths_for(task_id: int) -> list[str] | None:
        task = next(item for item in tasks if item["id"] == task_id)
        return task["paths"]

    outcomes = run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(1, 2),
        cycle_number=3,
        command="python -m pytest",
        on_failure="stop",
        start_agent=start_agent,
        run_command=run_command,
        apply_fn=applies.append,
        update_fn=updates.append,
        task_paths_for=task_paths_for,
        max_fix_attempts=0,
    )

    assert applies == []
    assert updates == []
    assert verify_calls == [2]
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "in-progress"

    record_one = load_parallel_record(tmp_path, "master", 1)
    assert record_one is not None
    assert record_one["phase"] == PARALLEL_PHASE_PARKED
    assert record_one["reason"] == PARALLEL_PARK_REASON_BREACH
    assert record_one["breachPaths"] == ["CHANGELOG.md"]

    record_two = load_parallel_record(tmp_path, "master", 2)
    assert record_two is not None
    assert record_two["phase"] == PARALLEL_PHASE_READY_TO_LAND

    by_id = {item.task_id: item for item in outcomes}
    assert not by_id[1].ready_to_land
    assert by_id[2].ready_to_land


def test_worktree_handover_edit_is_reverted_and_does_not_park(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_READY_TO_LAND,
        load_parallel_record,
        run_parallel_worktree_batch,
    )

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "update-handover-prompt.md").write_text("update body\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    tasks = [_task(1, ["src/a.py"], status="in-progress")]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("changed\n", encoding="utf-8")
    (worktree / "update-handover-prompt.md").write_text("agent rewrote handover\n", encoding="utf-8")
    (worktree / "update-handover-prompt.md.bak").write_text("backup\n", encoding="utf-8")
    verify_calls: list[int] = []

    def run_command(command, *, project_root, log_path, env, **_kwargs):
        verify_calls.append(int(Path(project_root).name))
        return _passing_result(Path(log_path))

    run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(1,),
        cycle_number=1,
        command="python -m pytest",
        on_failure="continue",
        start_agent=lambda task_id, _path: _ScriptedAgent(task_id),
        run_command=run_command,
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
        max_fix_attempts=0,
    )

    assert verify_calls == [1]
    assert (worktree / "update-handover-prompt.md").read_text(encoding="utf-8") == "update body\n"
    assert not (worktree / "update-handover-prompt.md.bak").exists()
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == PARALLEL_PHASE_READY_TO_LAND


def test_parked_handover_breach_resumes_into_verification(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        load_parallel_record,
        resume_parallel_record,
        write_parallel_record_phase,
    )

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "update-handover-prompt.md").write_text("update body\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    save_tag_tasks(
        tmp_path / ".cyclopsctl" / "tasks" / "tasks.json",
        [_task(1, ["src/a.py"], status="in-progress")],
        tag="master",
    )
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("changed\n", encoding="utf-8")
    (worktree / "update-handover-prompt.md").write_text("agent rewrote handover\n", encoding="utf-8")
    (worktree / "update-handover-prompt.md.bak").write_text("backup\n", encoding="utf-8")
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase="parked",
        worktree_path=worktree,
        extra={
            "reason": "breach",
            "breachPaths": ["update-handover-prompt.md", "update-handover-prompt.md.bak"],
        },
    )
    waited: list[int] = []

    class _Agent:
        def wait(self) -> None:
            waited.append(1)

        def cancel(self) -> None:
            return None

        def run_verify_fix(self, _prompt: str) -> None:
            return None

    def run_command(command, *, project_root, log_path, env, **_kwargs):
        return _passing_result(Path(log_path))

    kind = resume_parallel_record(
        tmp_path,
        tag="master",
        task_id=1,
        status="in-progress",
        start_agent=lambda _task_id, _path: _Agent(),
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=lambda _task_id: ["src/a.py"],
        update_body="update body\n",
        command="python -m pytest",
        on_failure="continue",
        verification_due=True,
        run_command=run_command,
    )

    assert kind == "verify"
    assert waited == []
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "changed\n"
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "done"
    assert load_parallel_record(tmp_path, "master", 1) is None


def test_release_parallel_record_deletes_only_the_record(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        load_parallel_record,
        release_parallel_record,
        write_parallel_record_phase,
    )

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase="parked",
        worktree_path=worktree,
        extra={"reason": "breach", "breachPaths": ["update-handover-prompt.md"]},
    )

    assert release_parallel_record(tmp_path, "master", 1) is True
    assert load_parallel_record(tmp_path, "master", 1) is None
    assert worktree.is_dir()
    assert release_parallel_record(tmp_path, "master", 1) is False


def test_worktree_diff_within_paths_is_not_a_breach(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_READY_TO_LAND,
        load_parallel_record,
        run_parallel_worktree_batch,
    )

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "only.py").write_text("x\n", encoding="utf-8")
    _git_commit_all(tmp_path)

    tasks = [
        _task(5, ["src/only.py"], status="in-progress"),
        _task(6, ["src/other.py"], status="in-progress"),
    ]
    (tmp_path / "src" / "other.py").write_text("z\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (5, 6), tag="master")
    worktree = parallel_worktree_path(tmp_path, 5)
    (worktree / "src" / "only.py").write_text("y\n", encoding="utf-8")

    verify_ran = {"n": 0}

    def start_agent(_task_id: int, _worktree: Path) -> _ScriptedAgent:
        return _ScriptedAgent(_task_id)

    def run_command(command, *, project_root, log_path, env, **_kwargs):
        verify_ran["n"] += 1
        return _passing_result(Path(log_path))

    outcomes = run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(5,),
        cycle_number=1,
        command="python -m pytest",
        on_failure="stop",
        start_agent=start_agent,
        run_command=run_command,
        task_paths_for=lambda task_id: tasks[0]["paths"] if task_id == 5 else ["src/b.py"],
        max_fix_attempts=0,
    )

    assert verify_ran["n"] == 1
    assert outcomes[0].ready_to_land
    record = load_parallel_record(tmp_path, "master", 5)
    assert record is not None
    assert record["phase"] == PARALLEL_PHASE_READY_TO_LAND


def _mark_ready(repo: Path, task_id: int) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_READY_TO_LAND,
        write_parallel_record_phase,
    )

    write_parallel_record_phase(
        repo,
        tag="master",
        task_id=task_id,
        phase=PARALLEL_PHASE_READY_TO_LAND,
        worktree_path=parallel_worktree_path(repo, task_id),
    )


def test_clean_apply_puts_only_task_paths_on_main(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import PARALLEL_PHASE_READY_TO_LAND, land_ready_worktrees, load_parallel_record

    _git_init(tmp_path)
    subprocess.run(
        ["git", "config", "core.autocrlf", "false"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("base-a\n", encoding="utf-8")
    (src / "b.py").write_text("base-b\n", encoding="utf-8")
    (src / "gone.py").write_text("gone\n", encoding="utf-8")
    (tmp_path / "current-handover-prompt.md").write_text("handover\n", encoding="utf-8")
    _git_commit_all(tmp_path)

    paths = ["src/a.py", "src/gone.py", "src/fresh.py", "current-handover-prompt.md"]
    tasks = [
        _task(1, paths, status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    (worktree / "src" / "gone.py").unlink()
    (worktree / "src" / "fresh.py").write_text("fresh\n", encoding="utf-8")
    (worktree / "src" / "b.py").write_text("not-this-task\n", encoding="utf-8")
    (worktree / "current-handover-prompt.md").write_text("denied\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)

    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(2, 1),
        task_paths_for=lambda task_id: paths if task_id == 1 else ["src/b.py"],
    )

    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "landed-a\n"
    assert not (tmp_path / "src" / "gone.py").exists()
    assert (tmp_path / "src" / "fresh.py").read_text(encoding="utf-8") == "fresh\n"
    assert (tmp_path / "src" / "b.py").read_text(encoding="utf-8") == "base-b\n"
    assert (tmp_path / "current-handover-prompt.md").read_text(encoding="utf-8") == "handover\n"
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == PARALLEL_PHASE_READY_TO_LAND
    assert worktree.is_dir()
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"


def test_apply_conflict_parks_and_restores_head(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PARK_REASON_CONFLICT,
        PARALLEL_PHASE_PARKED,
        PARALLEL_PHASE_READY_TO_LAND,
        land_ready_worktrees,
        load_parallel_record,
    )

    _git_init(tmp_path)
    subprocess.run(
        ["git", "config", "core.autocrlf", "false"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("base\n", encoding="utf-8")
    (src / "b.py").write_text("base-b\n", encoding="utf-8")
    _git_commit_all(tmp_path)

    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")

    (tmp_path / "src" / "a.py").write_text("main-edit\n", encoding="utf-8")
    _git_commit_all(tmp_path, "main moves a")

    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("worktree-edit\n", encoding="utf-8")
    worktree_two = parallel_worktree_path(tmp_path, 2)
    (worktree_two / "src" / "b.py").write_text("landed-b\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    _mark_ready(tmp_path, 2)

    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1, 2),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )

    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "main-edit\n"
    assert (tmp_path / "src" / "b.py").read_text(encoding="utf-8") == "landed-b\n"
    assert worktree.is_dir()
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == PARALLEL_PHASE_PARKED
    assert record["reason"] == PARALLEL_PARK_REASON_CONFLICT
    assert record["conflictPaths"] == ["src/a.py"]
    other = load_parallel_record(tmp_path, "master", 2)
    assert other is not None
    assert other["phase"] == PARALLEL_PHASE_READY_TO_LAND
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"
    assert "src/a.py" in capsys.readouterr().err


def _prepare_two_task_repo(tmp_path: Path) -> None:
    _git_init(tmp_path)
    subprocess.run(
        ["git", "config", "core.autocrlf", "false"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("base-a\n", encoding="utf-8")
    (src / "b.py").write_text("base-b\n", encoding="utf-8")
    (tmp_path / "update-handover-prompt.md").write_text("update body\n", encoding="utf-8")
    (tmp_path / "current-handover-prompt.md").write_text("# Task ID: 99\n", encoding="utf-8")
    _git_commit_all(tmp_path)


def test_finish_on_main_commits_each_task_and_clears_it(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_UPDATE_MAIN_LINE,
        finish_landed_tasks,
        land_ready_worktrees,
        load_parallel_record,
        parallel_record_path,
        write_parallel_record_phase,
    )
    from cyclopsctl.task_commit import commit_baseline_path as baseline_path

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 1) / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    (parallel_worktree_path(tmp_path, 2) / "src" / "b.py").write_text("landed-b\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase="ready-to-land",
        worktree_path=parallel_worktree_path(tmp_path, 1),
        extra={"flakeRetry": True},
    )
    _mark_ready(tmp_path, 2)
    prompts: list[str] = []

    def update_fn(task_id: int, prompt: str) -> None:
        prompts.append(prompt)
        changelog = tmp_path / "CHANGELOG.md"
        previous = changelog.read_text(encoding="utf-8") if changelog.exists() else ""
        changelog.write_text(previous + f"task {task_id}\n", encoding="utf-8")

    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1, 2),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )
    finish_landed_tasks(
        tmp_path,
        tag="master",
        task_ids=(2, 1),
        update_body=(tmp_path / "update-handover-prompt.md").read_text(encoding="utf-8"),
        update_fn=update_fn,
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )

    assert len(prompts) == 2
    assert all("update body" in prompt and PARALLEL_UPDATE_MAIN_LINE in prompt for prompt in prompts)
    log = subprocess.run(
        ["git", "log", "--pretty=format:%s", "-2"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    subjects = log.stdout.splitlines()
    assert any(line.startswith("task 1:") for line in subjects)
    assert any(line.startswith("task 2:") for line in subjects)
    first = subprocess.run(
        ["git", "show", "--name-only", "--pretty=format:", "HEAD~1"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    second = subprocess.run(
        ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "src/a.py" in first.stdout
    assert "src/b.py" not in first.stdout
    assert "src/b.py" in second.stdout
    assert "src/a.py" not in second.stdout
    assert not parallel_worktree_path(tmp_path, 1).exists()
    assert not parallel_worktree_path(tmp_path, 2).exists()
    assert not parallel_record_path(tmp_path, "master", 1).exists()
    assert not parallel_record_path(tmp_path, "master", 2).exists()
    assert not baseline_path(tmp_path, "master", 1).exists()
    assert not baseline_path(tmp_path, "master", 2).exists()
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "done"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "done"
    handover = (tmp_path / "current-handover-prompt.md").read_text(encoding="utf-8")
    assert "# Task ID: 99" not in handover
    facts = (tmp_path / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "immediate rerun" in facts
    assert load_parallel_record(tmp_path, "master", 1) is None


def test_skipped_red_commit_is_not_staged_by_the_next_task(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import finish_landed_tasks, land_ready_worktrees
    from cyclopsctl.parallel_schedule import write_parallel_record_phase

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 1) / "src" / "a.py").write_text("red-a\n", encoding="utf-8")
    (parallel_worktree_path(tmp_path, 2) / "src" / "b.py").write_text("ok-b\n", encoding="utf-8")
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase="ready-to-land",
        worktree_path=parallel_worktree_path(tmp_path, 1),
        extra={"skipCommit": True},
    )
    _mark_ready(tmp_path, 2)
    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1, 2),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )
    finish_landed_tasks(
        tmp_path,
        tag="master",
        task_ids=(1, 2),
        update_body="update body\n",
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )
    shown = subprocess.run(
        ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "src/b.py" in shown.stdout
    assert "src/a.py" not in shown.stdout
    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "src/a.py" in status.stdout
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "done"


def test_parked_sibling_finishes_the_ready_task_then_exits(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_PARKED,
        ParallelBatchIncompleteError,
        finish_landed_tasks,
        land_ready_worktrees,
        write_parallel_record_phase,
    )

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 2) / "src" / "b.py").write_text("ok-b\n", encoding="utf-8")
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase=PARALLEL_PHASE_PARKED,
        worktree_path=parallel_worktree_path(tmp_path, 1),
        extra={"reason": "conflict"},
    )
    _mark_ready(tmp_path, 2)
    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1, 2),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )
    with pytest.raises(ParallelBatchIncompleteError) as raised:
        finish_landed_tasks(
            tmp_path,
            tag="master",
            task_ids=(1, 2),
            update_body="update body\n",
            update_fn=lambda _task_id, _prompt: None,
            task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
        )
    assert raised.value.exit_code == 1
    assert raised.value.parked == (1,)
    assert not parallel_worktree_path(tmp_path, 2).exists()
    assert parallel_worktree_path(tmp_path, 1).exists()
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "done"
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "in-progress"


class _ResumeAgent:
    def wait(self) -> None:
        return None

    def cancel(self) -> None:
        return None

    def run_verify_fix(self, _prompt: str) -> None:
        return None


def test_in_progress_anchor_is_a_batch_of_one() -> None:
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"]),
    ]
    plan = _plan(tasks=tasks, anchor_id=1)
    assert plan.task_ids == (1,)
    assert plan.log_lines == ("running one at a time: in-progress task",)


def _save_resume_task(repo: Path) -> None:
    save_tag_tasks(
        repo / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            _task(1, ["src/a.py"], status="in-progress"),
            _task(2, ["src/b.py"], status="pending"),
        ],
        tag="master",
    )


def test_ready_to_land_resume_applies_without_an_agent(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import resume_parallel_record

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    agents: list[Path] = []

    kind = resume_parallel_record(
        tmp_path,
        tag="master",
        task_id=1,
        status="in-progress",
        start_agent=lambda task_id, path: agents.append(path) or _ResumeAgent(),
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
        update_body="update body\n",
    )

    assert kind == "apply"
    assert agents == []
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "landed-a\n"
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "done"


def test_breach_resume_starts_one_agent_in_the_existing_worktree(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_IMPLEMENTING,
        load_parallel_record,
        resume_parallel_record,
        write_parallel_record_phase,
    )

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    before = load_parallel_record(tmp_path, "master", 1)
    assert before is not None
    baseline = before["baselineCommit"]
    worktree = parallel_worktree_path(tmp_path, 1)
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase="parked",
        worktree_path=worktree,
        extra={"reason": "breach", "breachPaths": ["CHANGELOG.md"]},
    )
    (worktree / "src" / "a.py").write_text("from-worktree\n", encoding="utf-8")
    seen: list[tuple[str, str]] = []

    def start_agent(task_id: int, path: Path) -> _ResumeAgent:
        record = load_parallel_record(tmp_path, "master", task_id)
        assert record is not None
        seen.append((record["phase"], record["baselineCommit"]))
        assert path.resolve() == worktree.resolve()
        return _ResumeAgent()

    kind = resume_parallel_record(
        tmp_path,
        tag="master",
        task_id=1,
        status="in-progress",
        start_agent=start_agent,
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
        update_body="update body\n",
    )

    assert kind == "implement"
    assert seen == [(PARALLEL_PHASE_IMPLEMENTING, baseline)]
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "from-worktree\n"


def test_crlf_main_checkout_lands_the_worktree_diff(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import land_ready_worktrees, load_parallel_record

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    main_file = tmp_path / "src" / "a.py"
    main_file.write_bytes(b"base-a\r\n")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)

    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1,),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )

    landed = main_file.read_text(encoding="utf-8")
    assert "landed-a" in landed
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == "ready-to-land"


def test_second_land_of_an_applied_diff_is_not_a_conflict(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import land_ready_worktrees, load_parallel_record

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    paths = lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"]
    land_ready_worktrees(tmp_path, tag="master", task_ids=(1,), task_paths_for=paths)
    land_ready_worktrees(tmp_path, tag="master", task_ids=(1,), task_paths_for=paths)

    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "landed-a\n"
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == "ready-to-land"


def test_finish_one_member_ignores_another_records_paths(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.parallel_schedule import finish_landed_tasks, land_ready_worktrees

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 1) / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    other = parallel_worktree_path(tmp_path, 2) / "src" / "b.py"
    other.write_text("from-task-2\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    _mark_ready(tmp_path, 2)
    paths = lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"]
    land_ready_worktrees(tmp_path, tag="master", task_ids=(1, 2), task_paths_for=paths)

    finish_landed_tasks(
        tmp_path,
        tag="master",
        task_ids=(1,),
        update_body="update body\n",
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=paths,
    )

    assert "path breach" not in capsys.readouterr().err
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "landed-a\n"
    assert (tmp_path / "src" / "b.py").read_text(encoding="utf-8") == "from-task-2\n"
    assert get_task_by_id(tmp_path, "1", tag="master").task.status == "done"
    assert get_task_by_id(tmp_path, "2", tag="master").task.status == "pending"


def test_conflict_resume_retries_apply_once_then_exits(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PARK_REASON_CONFLICT,
        PARALLEL_PHASE_PARKED,
        ParallelBatchIncompleteError,
        load_parallel_record,
        resume_parallel_record,
        write_parallel_record_phase,
    )

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (tmp_path / "src" / "a.py").write_text("main-edit\n", encoding="utf-8")
    _git_commit_all(tmp_path, "main moves a")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("worktree-edit\n", encoding="utf-8")
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase=PARALLEL_PHASE_PARKED,
        worktree_path=worktree,
        extra={"reason": PARALLEL_PARK_REASON_CONFLICT, "conflictPaths": ["src/a.py"]},
    )
    agents: list[int] = []

    def forbid_update(_task_id: int, _prompt: str) -> None:
        raise AssertionError("conflict resume must not update")

    with pytest.raises(ParallelBatchIncompleteError) as raised:
        resume_parallel_record(
            tmp_path,
            tag="master",
            task_id=1,
            status="in-progress",
            start_agent=lambda task_id, _path: agents.append(task_id) or _ResumeAgent(),
            update_fn=forbid_update,
            task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
            update_body="update body\n",
        )

    assert raised.value.exit_code == 1
    assert raised.value.parked == (1,)
    assert agents == []
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == PARALLEL_PHASE_PARKED
    assert record["reason"] == PARALLEL_PARK_REASON_CONFLICT
    assert worktree.is_dir()
    err = capsys.readouterr().err
    assert err.count("Task 1: apply conflict:") == 1
    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "main-edit\n"


def test_missing_worktree_deletes_the_record_and_uses_main(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import load_parallel_record, resume_parallel_record

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(worktree)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    assert not worktree.exists()
    mains: list[Path] = []

    kind = resume_parallel_record(
        tmp_path,
        tag="master",
        task_id=1,
        status="in-progress",
        start_agent=lambda *_args: (_ for _ in ()).throw(AssertionError("no worktree agent")),
        run_main=lambda: mains.append(tmp_path),
    )

    assert kind == "main"
    assert mains == [tmp_path]
    assert load_parallel_record(tmp_path, "master", 1) is None
    assert not parallel_record_path(tmp_path, "master", 1).exists()


def _seed_implementing_record(tmp_path: Path, task_id: int, *, phase: str) -> Path:
    worktree = parallel_worktree_path(tmp_path, task_id)
    (worktree / "src").mkdir(parents=True, exist_ok=True)
    record = parallel_record_path(tmp_path, "master", task_id)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(
        json.dumps(
            {
                "worktreePath": worktree.resolve().as_posix(),
                "taskId": task_id,
                "phase": phase,
            }
        ),
        encoding="utf-8",
    )
    return worktree


def test_phase_hook_emits_implementing_before_wait_then_verify(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_IMPLEMENTING,
        run_parallel_worktree_batch,
    )

    _seed_implementing_record(tmp_path, 1, phase=PARALLEL_PHASE_IMPLEMENTING)
    events: list[tuple[str, str, str]] = []
    waited = {"done": False}

    class _Agent(_ScriptedAgent):
        def wait(self) -> None:
            super().wait()
            waited["done"] = True

    def on_phase(task_id: str, phase: str, detail: str) -> None:
        events.append((task_id, phase, detail, waited["done"]))

    run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(1,),
        cycle_number=4,
        command="python -m pytest",
        on_failure="continue",
        start_agent=lambda task_id, _path: _Agent(task_id),
        run_command=lambda command, *, project_root, log_path, env, **_kwargs: _passing_result(
            Path(log_path)
        ),
        on_phase=on_phase,
    )

    assert events[0][:3] == ("1", "implementing", "")
    assert events[0][3] is False
    phases = [event[1] for event in events]
    assert phases.index("implementing") < phases.index("waiting to verify")
    assert phases.index("waiting to verify") < phases.index("verifying")
    assert events[phases.index("waiting to verify")][3] is True
    verifying = next(event for event in events if event[1] == "verifying")
    assert verifying[2] == "verify-task-1-cycle-4.log"
    assert events[-1][:3] == ("1", "ready-to-land", "")
    assert "update" not in phases


def test_ready_to_land_member_does_not_emit_implementing(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        PARALLEL_PHASE_READY_TO_LAND,
        run_parallel_worktree_batch,
    )

    _seed_implementing_record(tmp_path, 1, phase=PARALLEL_PHASE_READY_TO_LAND)
    events: list[tuple[str, str, str]] = []

    def start_agent(task_id: int, _path: Path) -> _ScriptedAgent:
        raise AssertionError(f"agent started for {task_id}")

    run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(1,),
        cycle_number=1,
        command="python -m pytest",
        on_failure="continue",
        start_agent=start_agent,
        run_command=lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("verified")),
        on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
    )

    assert events == [("1", "ready-to-land", "")]


def test_parked_breach_emits_breach_and_path(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import run_parallel_worktree_batch

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text("log\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    save_tag_tasks(
        tmp_path / ".cyclopsctl" / "tasks" / "tasks.json",
        [
            _task(1, ["src/a.py"], status="in-progress"),
            _task(2, ["src/b.py"], status="in-progress"),
        ],
        tag="master",
    )
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path, "paths")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "CHANGELOG.md").write_text("breach\n", encoding="utf-8")
    events: list[tuple[str, str, str]] = []

    run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(1, 2),
        cycle_number=2,
        command="python -m pytest",
        on_failure="continue",
        start_agent=lambda task_id, _path: _ScriptedAgent(task_id),
        run_command=lambda command, *, project_root, log_path, env, **_kwargs: _passing_result(
            Path(log_path)
        ),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
        on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
    )

    task_one = [event for event in events if event[0] == "1"]
    assert ("1", "parked", "breach\nCHANGELOG.md") in task_one
    assert "implementing" in [event[1] for event in task_one]
    assert "verifying" not in [event[1] for event in task_one]


def test_failed_suite_continue_emits_verify_failed(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import run_parallel_worktree_batch

    _seed_implementing_record(tmp_path, 3, phase="implementing")
    events: list[tuple[str, str, str]] = []
    fixes: list[str] = []

    class _Agent(_ScriptedAgent):
        def run_verify_fix(self, prompt: str) -> None:
            fixes.append(prompt)
            super().run_verify_fix(prompt)

    run_parallel_worktree_batch(
        project_root=tmp_path,
        tag="master",
        task_ids=(3,),
        cycle_number=5,
        command="python -m pytest",
        on_failure="continue",
        start_agent=lambda task_id, _path: _Agent(task_id),
        run_command=lambda command, *, project_root, log_path, env, **_kwargs: _failing_result(
            Path(log_path)
        ),
        max_fix_attempts=1,
        on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
    )

    phases = [event[1] for event in events]
    assert "verify-fix" in phases
    assert phases.index("verifying") < phases.index("verify-fix")
    assert events[-1] == ("3", "ready-to-land", "verify-failed")
    assert fixes


def test_land_conflict_emits_parked_and_not_update(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import PARALLEL_PHASE_PARKED, land_ready_worktrees

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (tmp_path / "src" / "a.py").write_text("main-edit\n", encoding="utf-8")
    _git_commit_all(tmp_path, "main moves a")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("worktree-edit\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    events: list[tuple[str, str, str]] = []

    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1,),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
        on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
    )

    assert events == [("1", PARALLEL_PHASE_PARKED, "conflict\nsrc/a.py")]
    assert "update" not in [event[1] for event in events]


def test_finish_landing_phases_update_then_done(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import finish_landed_tasks, land_ready_worktrees

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 1) / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    paths = lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"]
    land_ready_worktrees(tmp_path, tag="master", task_ids=(1,), task_paths_for=paths)
    events: list[tuple[str, str, str]] = []

    finish_landed_tasks(
        tmp_path,
        tag="master",
        task_ids=(1,),
        update_body="update body\n",
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=paths,
        on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
    )

    assert events == [("1", "update", ""), ("1", "done", "")]


def test_finish_skip_commit_emits_done_not_committing(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import finish_landed_tasks, land_ready_worktrees
    from cyclopsctl.parallel_schedule import write_parallel_record_phase

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 1) / "src" / "a.py").write_text("red-a\n", encoding="utf-8")
    write_parallel_record_phase(
        tmp_path,
        tag="master",
        task_id=1,
        phase="ready-to-land",
        worktree_path=parallel_worktree_path(tmp_path, 1),
        extra={"skipCommit": True},
    )
    paths = lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"]
    land_ready_worktrees(tmp_path, tag="master", task_ids=(1,), task_paths_for=paths)
    events: list[tuple[str, str, str]] = []

    finish_landed_tasks(
        tmp_path,
        tag="master",
        task_ids=(1,),
        update_body="update body\n",
        update_fn=lambda _task_id, _prompt: None,
        task_paths_for=paths,
        on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
    )

    assert events == [("1", "update", ""), ("1", "done", "not committing")]


def test_finish_raises_update_failed_then_next_member_updates(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import ParallelBatchIncompleteError, finish_landed_tasks, land_ready_worktrees

    _prepare_two_task_repo(tmp_path)
    tasks = [
        _task(1, ["src/a.py"], status="in-progress"),
        _task(2, ["src/b.py"], status="in-progress"),
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    (parallel_worktree_path(tmp_path, 1) / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    (parallel_worktree_path(tmp_path, 2) / "src" / "b.py").write_text("landed-b\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)
    _mark_ready(tmp_path, 2)
    paths = lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"]
    land_ready_worktrees(tmp_path, tag="master", task_ids=(1, 2), task_paths_for=paths)
    events: list[tuple[str, str, str]] = []

    def update_fn(task_id: int, _prompt: str) -> None:
        if task_id == 1:
            raise RuntimeError("update blew up")

    with pytest.raises(ParallelBatchIncompleteError) as raised:
        finish_landed_tasks(
            tmp_path,
            tag="master",
            task_ids=(1, 2),
            update_body="update body\n",
            update_fn=update_fn,
            task_paths_for=paths,
            on_phase=lambda task_id, phase, detail: events.append((task_id, phase, detail)),
        )

    assert raised.value.failed == (1,)
    assert events == [
        ("1", "update", ""),
        ("1", "update", "failed"),
        ("2", "update", ""),
        ("2", "done", ""),
    ]


def test_clean_land_without_on_phase_matches_prior_behavior(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import land_ready_worktrees, load_parallel_record

    _prepare_two_task_repo(tmp_path)
    _save_resume_task(tmp_path)
    ensure_parallel_worktrees_for_batch(tmp_path, (1, 2), tag="master")
    worktree = parallel_worktree_path(tmp_path, 1)
    (worktree / "src" / "a.py").write_text("landed-a\n", encoding="utf-8")
    _mark_ready(tmp_path, 1)

    land_ready_worktrees(
        tmp_path,
        tag="master",
        task_ids=(1,),
        task_paths_for=lambda task_id: ["src/a.py"] if task_id == 1 else ["src/b.py"],
    )

    assert (tmp_path / "src" / "a.py").read_text(encoding="utf-8") == "landed-a\n"
    record = load_parallel_record(tmp_path, "master", 1)
    assert record is not None
    assert record["phase"] == "ready-to-land"


def _write_topic(root: Path, topic_id: str, paths: str, body: str) -> None:
    folder = root / "ai-context" / "topics"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{topic_id}.md").write_text(
        "\n".join(
            [
                "---",
                f"id: {topic_id}",
                f"description: topic {topic_id}",
                f"paths: {paths}",
                "tags: parallel",
                "---",
                body,
                "",
            ]
        ),
        encoding="utf-8",
    )


class _FakePromptAgent:
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.setting_sources: list[str] | None = None

    def receive(self, prompt: str, *, attach_ai_context: bool, setting_sources: list[str]) -> None:
        assert attach_ai_context is True
        assert setting_sources == []
        self.setting_sources = setting_sources
        self.prompts.append(prompt)


def test_parallel_members_attach_only_their_own_topics(tmp_path: Path) -> None:
    from cyclopsctl.parallel_schedule import (
        compose_parallel_main_update_prompt,
        run_loop_setting_sources,
    )
    from cyclopsctl.tasks.store import TaskStore

    _git_init(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("a\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("b\n", encoding="utf-8")
    _git_commit_all(tmp_path)
    on_disk = "# Task ID: 1\n\nANCHOR_HANDOVER\n"
    (tmp_path / "current-handover-prompt.md").write_text(on_disk, encoding="utf-8")
    (tmp_path / "ai-context.md").write_text("# AI Context\nrules\n", encoding="utf-8")
    _write_topic(tmp_path, "member-a", "src/a.py", "UNIQUE_BODY_A")
    _write_topic(tmp_path, "member-b", "src/b.py", "UNIQUE_BODY_B")
    tasks = [
        {
            "id": 1,
            "title": "anchor task",
            "description": "anchor desc",
            "details": "anchor details",
            "testStrategy": "pytest tests/test_a.py",
            "status": "in-progress",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/a.py"],
        },
        {
            "id": 2,
            "title": "partner task",
            "description": "partner desc",
            "details": "partner details",
            "testStrategy": "pytest tests/test_b.py",
            "status": "in-progress",
            "dependencies": [],
            "priority": "high",
            "paths": ["src/b.py"],
        },
    ]
    save_tag_tasks(tmp_path / ".cyclopsctl" / "tasks" / "tasks.json", tasks, tag="master")
    budget = HandoverTestBudget(test_timeout_minutes=15)
    ai_context = tmp_path / "ai-context.md"
    worktree_one = parallel_worktree_path(tmp_path, 1)
    worktree_two = parallel_worktree_path(tmp_path, 2)
    worktree_one.mkdir(parents=True)
    worktree_two.mkdir(parents=True)

    anchor_prompt, _ = compose_parallel_worktree_implementation_prompt(
        main_project_root=tmp_path,
        worktree_root=worktree_one,
        task_id=1,
        ai_context_path=ai_context,
        tag="master",
        test_budget=budget,
    )
    partner_prompt, _ = compose_parallel_worktree_implementation_prompt(
        main_project_root=tmp_path,
        worktree_root=worktree_two,
        task_id=2,
        ai_context_path=ai_context,
        tag="master",
        test_budget=budget,
    )

    member_a = _FakePromptAgent()
    member_b = _FakePromptAgent()
    sources = run_loop_setting_sources()
    member_a.receive(anchor_prompt, attach_ai_context=True, setting_sources=sources)
    member_b.receive(partner_prompt, attach_ai_context=True, setting_sources=sources)

    assert member_a.prompts[0].count("UNIQUE_BODY_A") == 1
    assert "UNIQUE_BODY_B" not in member_a.prompts[0]
    assert "member-a" in member_a.prompts[0]
    assert "member-b" not in member_a.prompts[0]
    assert "## Attached topics" in member_a.prompts[0]

    assert member_b.prompts[0].count("UNIQUE_BODY_B") == 1
    assert "UNIQUE_BODY_A" not in member_b.prompts[0]
    assert "member-b" in member_b.prompts[0]
    assert "member-a" not in member_b.prompts[0]

    stored = {task["id"]: task.get("topics") for task in TaskStore(tmp_path).load_tag_tasks("master")}
    assert stored[1] == ["member-a"]
    assert stored[2] == ["member-b"]
    assert (tmp_path / "current-handover-prompt.md").read_text(encoding="utf-8") == on_disk

    seen: list[tuple[int, bool]] = []

    def _compose(update_body: str, **kwargs):
        seen.append((kwargs["task_id"], kwargs["attach_ai_context"]))
        return compose_parallel_main_update_prompt(update_body, **kwargs)

    updater = _FakePromptAgent()

    def update_fn(task_id: int, prompt: str) -> None:
        updater.receive(prompt, attach_ai_context=True, setting_sources=sources)

    _mark_ready(tmp_path, 1)
    with patch(
        "cyclopsctl.parallel_schedule.compose_parallel_main_update_prompt",
        side_effect=_compose,
    ):
        from cyclopsctl.parallel_schedule import finish_landed_tasks

        finish_landed_tasks(
            tmp_path,
            tag="master",
            task_ids=(1,),
            update_body="# Update\n\nbookkeeping\n",
            update_fn=update_fn,
            task_paths_for=lambda _task_id: ["src/a.py"],
            commit_per_task=False,
        )

    assert seen == [(1, True)]
    assert len(updater.prompts) == 1
    assert updater.prompts[0].count("UNIQUE_BODY_A") == 1
    assert "UNIQUE_BODY_B" not in updater.prompts[0]
    assert "member-a" in updater.prompts[0]
    assert "## Topics for this task" in updater.prompts[0]
