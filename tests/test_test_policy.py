"""Tests for the handover test policy: budget block, manual verification, test cmd."""

from __future__ import annotations

from pathlib import Path

from cyclopsctl.bootstrap import (
    DEFAULT_VERIFICATION_COMMAND,
    _verification_command_from_existing_handover,
    write_next_handover,
)
from cyclopsctl.budget import BudgetConfig
from cyclopsctl.prompt import (
    MANUAL_VERIFICATION_HEADING,
    TEST_BUDGET_HEADING,
    HandoverTestBudget,
    render_synced_handover,
    render_test_budget_block,
)
from cyclopsctl.resources import ResourcesConfig
from cyclopsctl.tasks.cli import get_task_show_detail
from cyclopsctl.tasks.parse_prd import validate_parsed_tasks
from cyclopsctl.tasks.store import save_tag_tasks
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult, TaskShowDetail


def _task(**overrides) -> TaskShowDetail:
    base = dict(
        task_id="4",
        title="Add thing",
        description="Do the thing.",
        details="Files: src/thing.py",
        test_strategy="cargo test -p thing",
        priority="high",
        dependencies=(),
        status="pending",
        complexity=5,
    )
    base.update(overrides)
    return TaskShowDetail(**base)


def test_budget_block_defaults_mention_policy_and_limits():
    lines = render_test_budget_block("cargo test")
    text = "\n".join(lines)
    assert lines[0] == TEST_BUDGET_HEADING
    # Default: cyclopsctl owns the full run, the agent never starts it.
    assert "**Do not run the full `cargo test`**" in text
    assert "cyclopsctl runs it once after your implementation" in text
    assert "targeted tests only" in text
    assert "within **15 minutes**" in text
    assert "Never** build VMs" in text
    assert "120 minutes total or 30 minutes without activity" in text


def test_budget_block_agent_owned_verification_allows_one_full_run():
    budget = HandoverTestBudget(orchestrator_runs_verification=False)
    text = "\n".join(render_test_budget_block("cargo test", budget))
    assert "`cargo test` **at most once**" in text
    assert "Do not run the full" not in text


def test_budget_from_configs_reflects_verification_owner():
    from cyclopsctl.verification import VerificationConfig

    agent_owned = HandoverTestBudget.from_configs(
        verification=VerificationConfig(run_by="agent")
    )
    assert agent_owned.orchestrator_runs_verification is False
    default = HandoverTestBudget.from_configs()
    assert default.orchestrator_runs_verification is True


def test_budget_block_from_configs_reflects_overrides():
    budget = HandoverTestBudget.from_configs(
        BudgetConfig(
            test_timeout_minutes=None,
            implementation_timeout_minutes=45,
            idle_timeout_minutes=None,
        ),
        ResourcesConfig(max_build_jobs=3, max_test_threads=1, node_max_old_space_mb=None),
    )
    text = "\n".join(render_test_budget_block("pytest", budget))
    assert "must finish within" not in text
    assert "cancels this run after 45 minutes total;" in text
    assert "**3**" in text and "CARGO_BUILD_JOBS" in text
    assert "**1** threads" in text


def test_synced_handover_includes_budget_and_manual_verification(tmp_path: Path):
    text = render_synced_handover(
        task=_task(manual_verification="Boot the image on the lab board and check LEDs."),
        project_name="Proj",
        project_root=tmp_path,
        tech_stack="Rust",
        branch="main",
        verification_command="cargo test",
    )
    assert TEST_BUDGET_HEADING in text
    assert MANUAL_VERIFICATION_HEADING in text
    assert "Boot the image on the lab board" in text
    assert "**Do not run them.**" in text
    # Manual verification sits after the test strategy and before the budget block.
    assert text.index("### Test Strategy") < text.index(MANUAL_VERIFICATION_HEADING)
    assert text.index(MANUAL_VERIFICATION_HEADING) < text.index(TEST_BUDGET_HEADING)
    assert text.index(TEST_BUDGET_HEADING) < text.index("## Verification")


def test_synced_handover_omits_manual_section_when_absent(tmp_path: Path):
    text = render_synced_handover(
        task=_task(),
        project_name="Proj",
        project_root=tmp_path,
        tech_stack="Rust",
        branch="main",
    )
    assert MANUAL_VERIFICATION_HEADING not in text
    assert TEST_BUDGET_HEADING in text


def test_parse_prd_keeps_manual_verification_only_when_present():
    tasks = validate_parsed_tasks(
        [
            {
                "id": 1,
                "title": "A",
                "status": "pending",
                "testStrategy": "pytest tests/a",
                "manualVerification": "  Run on the VM.  ",
            },
            {"id": 2, "title": "B", "status": "pending", "manualVerification": ""},
        ]
    )
    assert tasks[0]["manualVerification"] == "Run on the VM."
    assert "manualVerification" not in tasks[1]


def test_show_detail_exposes_manual_verification(tmp_path: Path):
    path = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    path.parent.mkdir(parents=True)
    save_tag_tasks(
        path,
        [
            {
                "id": 1,
                "title": "A",
                "status": "pending",
                "dependencies": [],
                "manualVerification": "Check on hardware.",
            },
            {"id": 2, "title": "B", "status": "pending", "dependencies": []},
        ],
        tag="master",
        merge=False,
    )
    assert get_task_show_detail(tmp_path, "1").manual_verification == "Check on hardware."
    assert get_task_show_detail(tmp_path, "2").manual_verification is None


def test_verification_command_read_from_existing_handover(tmp_path: Path):
    handover = tmp_path / "current-handover-prompt.md"
    assert _verification_command_from_existing_handover(handover) is None
    handover.write_text(
        "# Task ID: 3\n\n## Verification\n\n```bash\ncargo test --workspace\n```\n\n## Next\n",
        encoding="utf-8",
    )
    assert _verification_command_from_existing_handover(handover) == "cargo test --workspace"


def test_write_next_handover_preserves_project_test_command(tmp_path: Path):
    (tmp_path / ".cyclopsctl" / "reports").mkdir(parents=True)
    report = tmp_path / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    handover = tmp_path / "current-handover-prompt.md"
    handover.write_text(
        "# Task ID: 3\n\n## Verification\n\n```bash\ncargo test --workspace\n```\n",
        encoding="utf-8",
    )

    def _next(_root, tag=None, exclude_task_ids=None):
        return NextTaskLookup.from_task(
            NextTaskResult(
                task_id="4", title="T", status="pending", priority="high", complexity=4, tag="m"
            )
        )

    text, task_id = write_next_handover(
        project_root=tmp_path,
        current_handover=handover,
        complexity_report=report,
        tag=None,
        get_next_task_fn=_next,
        branch="main",
    )
    assert task_id == 4
    assert "```bash\ncargo test --workspace\n```" in text
    assert DEFAULT_VERIFICATION_COMMAND not in text
    assert TEST_BUDGET_HEADING in text
