"""Tests for task 2: CLI configuration and argument parsing."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from cyclopsctl.cli import main
from cyclopsctl.config import (
    DEFAULT_CONFIG_FILENAME,
    CloudConfig,
    ConfigError,
    DeskConfig,
    MemoryConfig,
    PhasesRunConfig,
    build_doctor_config,
    build_run_config,
    build_status_config,
    discover_config_path,
    load_doctor_config,
    load_launch_config,
    load_run_config,
    parse_cloud_config,
    parse_desk_config,
    parse_git_config,
    parse_memory_config,
    parse_parallel_config,
    parse_phases_run_config,
    parse_maintenance_config,
    parse_recovery_config,
    GitConfig,
    MaintenanceConfig,
    ParallelConfig,
    RecoveryConfig,
    resolve_project_root,
)
from cyclopsctl.iteration_config import (
    IterationConfig,
    IterationConfigError,
    parse_iteration_config,
)
from cyclopsctl.routing import RoutingConfigError, parse_routing_config
from cyclopsctl.tasks.models import resolve_replan_model


@pytest.fixture
def project_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        "{}", encoding="utf-8"
    )
    return root.resolve()


def _base_cli(root: Path) -> dict:
    return {
        "cycles": 3,
        "project_root": root,
        "first_prompt": root / "prompts" / "first.md",
        "current_handover": root / "current-handover-prompt.md",
        "update_handover": root / "update-handover-prompt.md",
    }


def test_memory_config_new_keys_default_when_absent():
    cfg = parse_memory_config({}, {})
    assert cfg == MemoryConfig()
    assert cfg.nudge_min_tier == "medium"
    assert cfg.policy_max_chars == 8000
    assert cfg.topic_max_chars == 4000
    assert cfg.topics_per_task == 2
    assert cfg.topics_max_chars == 8000
    assert cfg.review == "auto"
    assert cfg.review_timeout_seconds == 600


def test_memory_config_new_keys_load_from_toml():
    cfg = parse_memory_config(
        {},
        {
            "memory": {
                "policy_max_chars": 9000,
                "topic_max_chars": 3000,
                "topics_per_task": 5,
                "topics_max_chars": 7000,
                "review": "off",
                "review_timeout_seconds": 120,
            }
        },
    )
    assert cfg.policy_max_chars == 9000
    assert cfg.topic_max_chars == 3000
    assert cfg.topics_per_task == 5
    assert cfg.topics_max_chars == 7000
    assert cfg.review == "off"
    assert cfg.review_timeout_seconds == 120


@pytest.mark.parametrize(
    "section",
    [
        {"policy_max_chars": "big"},
        {"topics_per_task": 0},
        {"topics_per_task": 6},
        {"review": "bad"},
        {"review_timeout_seconds": 0},
    ],
)
def test_memory_config_rejects_invalid_new_keys(section: dict):
    with pytest.raises(ConfigError):
        parse_memory_config({}, {"memory": section})


def test_build_run_config_valid_cli(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.cycles == 3
    assert cfg.project_root == project_tree
    assert cfg.first_prompt.name == "first.md"
    assert cfg.default_model == "composer-2.5"
    assert cfg.complexity_report.name == "complexity-report.json"
    assert cfg.ai_context == (project_tree / "ai-context.md").resolve()
    assert cfg.require_ai_context is False
    assert cfg.ai_context_max_chars == 100_000


def test_missing_cycles_raises(project_tree: Path):
    cli = _base_cli(project_tree)
    del cli["cycles"]
    with pytest.raises(ConfigError, match="cycles"):
        build_run_config(cli)


def test_relative_project_root_resolves_against_cwd(project_tree: Path, monkeypatch):
    monkeypatch.chdir(project_tree)
    cli = _base_cli(project_tree)
    cli["project_root"] = Path(".")
    cfg = build_run_config(cli)
    assert cfg.project_root == project_tree


def test_missing_project_root_defaults_to_cwd(project_tree: Path, monkeypatch):
    monkeypatch.chdir(project_tree)
    cli = _base_cli(project_tree)
    del cli["project_root"]
    cfg = build_run_config(cli)
    assert cfg.project_root == project_tree


def test_resolve_project_root_none_uses_cwd(project_tree: Path, monkeypatch):
    monkeypatch.chdir(project_tree)
    assert resolve_project_root(None) == project_tree


def test_build_doctor_config_defaults_project_root_to_cwd(project_tree: Path, monkeypatch):
    monkeypatch.chdir(project_tree)
    cfg = build_doctor_config({})
    assert cfg.project_root == project_tree


def test_build_status_config_defaults_project_root_to_cwd(project_tree: Path, monkeypatch):
    monkeypatch.chdir(project_tree)
    cfg = build_status_config({})
    assert cfg.project_root == project_tree


def test_missing_first_prompt_allowed_at_config_load(project_tree: Path):
    cli = _base_cli(project_tree)
    cli["first_prompt"] = project_tree / "missing.md"
    cfg = build_run_config(cli)
    assert cfg.first_prompt == (project_tree / "missing.md").resolve()


def test_config_file_with_cli_override(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 9
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            tag = "master"
            default_model = "composer-2.5"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(
        config_path=toml_path,
        cycles=2,
        project_root=None,
        first_prompt=None,
        current_handover=None,
        update_handover=None,
    )
    assert cfg.cycles == 2
    assert cfg.tag == "master"


def test_discover_config_path_prefers_explicit_then_project_root(project_tree: Path, tmp_path):
    explicit = tmp_path / "elsewhere.toml"
    assert discover_config_path(explicit, project_tree) == explicit
    assert discover_config_path(None, project_tree) is None
    toml_path = project_tree / DEFAULT_CONFIG_FILENAME
    toml_path.write_text("cycles = 1\n", encoding="utf-8")
    assert discover_config_path(None, project_tree) == toml_path
    # A directory of that name is not a config file.
    toml_path.unlink()
    toml_path.mkdir()
    assert discover_config_path(None, project_tree) is None


def test_project_root_toml_is_loaded_without_config_flag(project_tree: Path):
    """The overnight bug: [resources]/[verification] were ignored unless --config was passed."""
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            """
            cycles = 4
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [resources]
            max_build_jobs = 3
            max_memory_gb = 6

            [verification]
            run_by = "orchestrator"
            command = "cargo test"
            timeout_minutes = 12
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.cycles == 4
    assert cfg.resources.max_build_jobs == 3
    assert cfg.resources.max_memory_gb == 6
    assert cfg.verification.command == "cargo test"
    assert cfg.verification.timeout_minutes == 12
    assert cfg.verification.flake_retry is True
    assert cfg.verification.escalate_new_regressions is True
    assert cfg.config_path == (project_tree / DEFAULT_CONFIG_FILENAME).resolve()
    # CLI flags still win over the discovered file.
    assert load_run_config(project_root=project_tree, cycles=1).cycles == 1


def test_project_root_toml_loads_verification_flake_flags(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            """
            cycles = 1
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [verification]
            flake_retry = false
            escalate_new_regressions = false
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.verification.flake_retry is False
    assert cfg.verification.escalate_new_regressions is False


def test_no_project_root_toml_means_defaults_and_no_config_path(project_tree: Path):
    cfg = load_run_config(
        project_root=project_tree,
        cycles=2,
        first_prompt=project_tree / "prompts" / "first.md",
        current_handover=project_tree / "current-handover-prompt.md",
        update_handover=project_tree / "update-handover-prompt.md",
    )
    assert cfg.config_path is None
    assert cfg.verification.command is None


def test_launch_and_doctor_loaders_discover_project_root_toml(project_tree: Path):
    from cyclopsctl.config import load_doctor_config, load_launch_config, load_status_config

    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        'first_prompt = "prompts/first.md"\ntag = "night"\nstate_file = "custom-state.json"\n',
        encoding="utf-8",
    )
    assert load_launch_config(project_root=project_tree).tag == "night"
    assert load_doctor_config(project_root=project_tree).tag == "night"
    status = load_status_config(project_root=project_tree)
    assert status.state_file is not None and status.state_file.name == "custom-state.json"


def test_plain_from_toml_when_cli_flag_not_set(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 1
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            plain = true
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path)
    assert cfg.plain is True


def test_cli_plain_overrides_toml(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 1
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            plain = false
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path, plain=True)
    assert cfg.plain is True


def test_strict_handover_defaults_false(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.strict_handover is False


def test_task_source_defaults_handover(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.task_source == "handover"
    assert cfg.pinned_task_id is None


def test_task_source_from_toml(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 1
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            task_source = "sequential"
            task_id = 12
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path)
    assert cfg.task_source == "sequential"
    assert cfg.pinned_task_id == 12


def test_strict_handover_from_toml(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 1
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            strict_handover = true
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path)
    assert cfg.strict_handover is True


def test_cli_strict_handover_overrides_toml(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 1
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            strict_handover = false
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path, strict_handover=True)
    assert cfg.strict_handover is True


def test_relative_paths_in_toml_resolve_to_project_root(project_tree: Path, tmp_path: Path):
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text(
        textwrap.dedent(
            f"""
            cycles = 1
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(config_path=toml_path)
    assert cfg.first_prompt == (project_tree / "prompts" / "first.md").resolve()


def test_default_complexity_report_under_project_root(project_tree: Path):
    cli = _base_cli(project_tree)
    cfg = build_run_config(cli)
    assert cfg.complexity_report == (
        project_tree / ".cyclopsctl/reports/complexity-report.json"
    ).resolve()


def test_cli_run_valid_args(project_tree: Path, monkeypatch):
    from unittest.mock import patch

    from cyclopsctl.loop import RunLoopResult

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")

    with patch("cyclopsctl.cli.run_cycles") as mock_run:
        mock_run.return_value = RunLoopResult(completed_cycles=1)
        code = main(
            [
                "run",
                "--cycles",
                "1",
                "--project-root",
                str(project_tree),
                "--first-prompt",
                str(project_tree / "prompts" / "first.md"),
                "--current-handover",
                str(project_tree / "current-handover-prompt.md"),
                "--update-handover",
                str(project_tree / "update-handover-prompt.md"),
            ]
        )
    assert code == 0
    mock_run.assert_called_once()


def test_cli_run_missing_required_exits_nonzero(project_tree: Path):
    code = main(
        [
            "run",
            "--project-root",
            str(project_tree),
        ]
    )
    assert code == 2


def test_require_ai_context_missing_file_raises(project_tree: Path):
    cli = _base_cli(project_tree)
    cli["require_ai_context"] = True
    with pytest.raises(ConfigError, match="ai-context not found"):
        build_run_config(cli)


def test_custom_ai_context_path_resolves(project_tree: Path):
    custom = project_tree / "docs" / "context.md"
    custom.parent.mkdir()
    custom.write_text("# Custom\n", encoding="utf-8")
    cli = _base_cli(project_tree)
    cli["ai_context"] = Path("docs/context.md")
    cfg = build_run_config(cli)
    assert cfg.ai_context == custom.resolve()


def test_retry_defaults_transient(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.retry_on == "transient"
    assert cfg.retry_transient_enabled is True
    assert cfg.retry_max_attempts == 3
    assert cfg.retry_backoff_seconds == (5, 15)


def test_retry_off_from_cli(project_tree: Path):
    cli = _base_cli(project_tree)
    cli["retry_on"] = "off"
    cfg = build_run_config(cli)
    assert cfg.retry_on == "off"
    assert cfg.retry_transient_enabled is False


def test_retry_on_transient_from_cli(project_tree: Path):
    cli = _base_cli(project_tree)
    cli["retry_on"] = "transient"
    cli["retry_max_attempts"] = 4
    cli["retry_backoff_seconds"] = "10,20,30"
    cfg = build_run_config(cli)
    assert cfg.retry_on == "transient"
    assert cfg.retry_transient_enabled is True
    assert cfg.retry_max_attempts == 4
    assert cfg.retry_backoff_seconds == (10, 20, 30)


def test_invalid_retry_on_raises(project_tree: Path):
    cli = _base_cli(project_tree)
    cli["retry_on"] = "always"
    with pytest.raises(ConfigError, match="retry-on"):
        build_run_config(cli)


def test_parse_phases_run_config_defaults():
    cfg = parse_phases_run_config({}, {})
    assert cfg == PhasesRunConfig()


def test_parse_phases_run_config_reads_phases_section():
    file_cfg = {
        "phases": {
            "replan_on_stuck": False,
            "max_stuck_replans": 5,
            "max_new_tasks": 20,
            "replan_model": "composer-2.5",
        }
    }
    cfg = parse_phases_run_config({}, file_cfg)
    assert cfg.replan_on_stuck is False
    assert cfg.max_stuck_replans == 5
    assert cfg.max_new_tasks == 20
    assert cfg.replan_model == "composer-2.5"


def test_build_run_config_includes_phases_defaults(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.phases == PhasesRunConfig()


def test_load_run_config_merges_phases_from_toml(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [phases]
            replan_on_stuck = false
            max_stuck_replans = 1
            max_new_tasks = 4
            replan_model = "custom-replan"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.phases.replan_on_stuck is False
    assert cfg.phases.max_stuck_replans == 1
    assert cfg.phases.max_new_tasks == 4
    assert cfg.phases.replan_model == "custom-replan"


def test_phases_replan_model_resolves_explicit_id():
    selection = resolve_replan_model("my-replan-model")
    assert selection.id == "my-replan-model"


def test_phases_replan_model_resolves_auto_like_parse_model():
    from cursor_sdk import SDKModel

    def list_models(**_kwargs):
        return [
            SDKModel(id="composer-2.5", display_name="Composer", description=""),
        ]

    selection = resolve_replan_model("auto", list_models=list_models)
    assert selection.id == "composer-2.5"


def test_parse_iteration_config_defaults():
    cfg = parse_iteration_config({}, {})
    assert cfg == IterationConfig()
    assert cfg.confirm_runs == 1
    assert cfg.min_delta == 0.0
    assert cfg.max_cost is None
    assert cfg.protected_paths == ()
    assert cfg.preserve_paths == ()
    assert cfg.check_timeout_seconds is None
    assert cfg.screen_timeout_seconds is None
    assert cfg.pivot_after is None
    assert cfg.domain == "default"


def test_parse_iteration_config_reads_section():
    file_cfg = {
        "iteration": {
            "max_attempts": 5,
            "plateau": 3,
            "max_failures": 4,
            "max_new_tasks": 8,
            "measure_timeout_seconds": 120,
            "plan_timeout_seconds": 240,
            "model": "composer-2.5",
            "confirm_runs": 2,
            "min_delta": 0.5,
            "max_cost": 250.0,
        }
    }
    cfg = parse_iteration_config({}, file_cfg)
    assert cfg.max_attempts == 5
    assert cfg.plateau == 3
    assert cfg.max_failures == 4
    assert cfg.max_new_tasks == 8
    assert cfg.measure_timeout_seconds == 120
    assert cfg.plan_timeout_seconds == 240
    assert cfg.model == "composer-2.5"
    assert cfg.confirm_runs == 2
    assert cfg.min_delta == 0.5
    assert cfg.max_cost == 250.0


def test_parse_iteration_config_reads_research_keys():
    file_cfg = {
        "iteration": {
            "protected_paths": ["tests/**", "oracle/*.py"],
            "preserve_paths": ["docs/runs/**"],
            "check_timeout_seconds": 90,
            "screen_timeout_seconds": 45,
            "pivot_after": 1,
            "domain": "research",
        }
    }
    cfg = parse_iteration_config({}, file_cfg)
    assert cfg.protected_paths == ("tests/**", "oracle/*.py")
    assert cfg.preserve_paths == ("docs/runs/**",)
    assert cfg.check_timeout_seconds == 90
    assert cfg.screen_timeout_seconds == 45
    assert cfg.pivot_after == 1
    assert cfg.domain == "research"


def test_parse_iteration_config_warns_when_pivot_after_ge_plateau(caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="cyclopsctl.iteration_config")
    cfg = parse_iteration_config(
        {},
        {"iteration": {"plateau": 2, "pivot_after": 2}},
    )
    assert cfg.pivot_after == 2
    assert cfg.plateau == 2
    assert any("pivot_after" in record.message for record in caplog.records)


def test_parse_iteration_config_accepts_int_for_float_fields():
    cfg = parse_iteration_config(
        {},
        {"iteration": {"min_delta": 1, "max_cost": 10}},
    )
    assert cfg.min_delta == 1.0
    assert cfg.max_cost == 10.0


def test_build_run_config_includes_iteration_defaults(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.iteration == IterationConfig()


def test_load_run_config_merges_iteration_from_toml(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [iteration]
            max_attempts = 3
            plateau = 2
            max_failures = 2
            max_new_tasks = 3
            measure_timeout_seconds = 600
            plan_timeout_seconds = 900
            model = "auto"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.iteration == IterationConfig()


@pytest.mark.parametrize(
    ("toml_body", "match"),
    [
        ("max_attempts = 0", "max_attempts must be >= 1"),
        ("plateau = -1", "plateau must be >= 1"),
        ('max_failures = "two"', "max_failures must be an integer"),
        ("max_new_tasks = true", "max_new_tasks must be an integer"),
        ("measure_timeout_seconds = 0", "measure_timeout_seconds must be >= 1"),
        ('model = ""', "model must be a non-empty string"),
        ("confirm_runs = 0", "confirm_runs must be >= 1"),
        ("confirm_runs = true", "confirm_runs must be an integer"),
        ("min_delta = -0.1", "min_delta must be >= 0.0"),
        ("min_delta = true", "min_delta must be a float"),
        ('min_delta = "small"', "min_delta must be a float"),
        ("max_cost = 0", "max_cost must be > 0.0"),
        ("max_cost = -1", "max_cost must be > 0.0"),
        ("max_cost = true", "max_cost must be a float"),
        ("extra = 1", "unknown iteration key"),
        (
            'protected_paths = ["../secret"]',
            "must not contain '..' segments",
        ),
        ('protected_paths = ["/abs/path"]', "no leading /"),
        ("protected_paths = [1]", "non-empty relative POSIX glob"),
        (
            "protected_paths = ["
            + ", ".join(f'"p{i}/x"' for i in range(51))
            + "]",
            "at most 50 entries",
        ),
        ('preserve_paths = [".git"]', "must not overlap .git"),
        ('preserve_paths = [".cyclopsctl/logs"]', "must not overlap"),
        (
            'protected_paths = ["shared/**"]\npreserve_paths = ["shared/**"]',
            "share identical pattern",
        ),
        ("check_timeout_seconds = 0", "check_timeout_seconds must be >= 1"),
        ("check_timeout_seconds = true", "check_timeout_seconds must be an integer"),
        ("screen_timeout_seconds = 0", "screen_timeout_seconds must be >= 1"),
        ("pivot_after = 0", "pivot_after must be >= 1"),
        ("pivot_after = true", "pivot_after must be an integer"),
        ('domain = "math"', "must be one of: default, research, lean"),
    ],
)
def test_iteration_invalid_toml_raises(
    toml_body: str, match: str, project_tree: Path
):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [iteration]
            {toml_body}
            """
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=match):
        load_run_config(project_root=project_tree)


@pytest.mark.parametrize(
    ("key", "raw", "match"),
    [
        ("min_delta", float("nan"), "finite float"),
        ("min_delta", float("inf"), "finite float"),
        ("max_cost", float("nan"), "finite float"),
        ("max_cost", float("inf"), "finite float"),
    ],
)
def test_parse_iteration_config_rejects_non_finite_floats(
    key: str, raw: float, match: str
) -> None:
    with pytest.raises(IterationConfigError, match=match):
        parse_iteration_config({}, {"iteration": {key: raw}})


def test_parse_desk_config_defaults_without_section():
    cfg = parse_desk_config({}, {})
    assert cfg == DeskConfig()
    assert cfg.auto_start is True


def test_parse_desk_config_reads_auto_start_false():
    cfg = parse_desk_config({}, {"desk": {"auto_start": False}})
    assert cfg.auto_start is False


def test_parse_desk_config_restart_policy_defaults():
    cfg = parse_desk_config({}, {})
    assert cfg.max_restarts_without_progress == 3
    assert cfg.restart_backoff_seconds == (5, 15, 30)
    assert cfg.plain_on_native_crash is True


def test_parse_desk_config_reads_restart_policy_overrides():
    cfg = parse_desk_config(
        {},
        {
            "desk": {
                "max_restarts_without_progress": 5,
                "restart_backoff_seconds": [0, 600],
                "plain_on_native_crash": False,
            }
        },
    )
    assert cfg.max_restarts_without_progress == 5
    assert cfg.restart_backoff_seconds == (0, 600)
    assert cfg.plain_on_native_crash is False


@pytest.mark.parametrize(
    ("toml_body", "match"),
    [
        ("max_restarts_without_progress = 0", "max_restarts_without_progress must be between 1 and 10"),
        ("max_restarts_without_progress = 11", "max_restarts_without_progress must be between 1 and 10"),
        ("max_restarts_without_progress = true", "max_restarts_without_progress must be an integer"),
        ("restart_backoff_seconds = []", "restart_backoff_seconds must be non-empty"),
        ("restart_backoff_seconds = [601]", "restart_backoff_seconds values must be between 0 and 600"),
        ("restart_backoff_seconds = [true]", "restart_backoff_seconds must be a list of integers"),
        ("bogus = 1", "unknown desk key"),
    ],
)
def test_desk_invalid_toml_raises(
    toml_body: str, match: str, project_tree: Path
):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [desk]
            {toml_body}
            """
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=match):
        load_run_config(project_root=project_tree)


def test_load_run_config_merges_desk_from_toml(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [desk]
            auto_start = false
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.desk.auto_start is False


def test_build_run_config_desk_defaults_without_section(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.desk == DeskConfig()
    assert cfg.desk.auto_start is True


def test_parse_git_and_parallel_defaults_without_section():
    git = parse_git_config({}, {})
    parallel = parse_parallel_config({}, {})
    assert git == GitConfig()
    assert git.commit_per_task is True
    assert parallel == ParallelConfig()
    assert parallel.max_agents == 1


def test_build_run_config_git_parallel_defaults_without_section(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.git.commit_per_task is True
    assert cfg.parallel.max_agents == 1


def test_parse_git_config_commit_per_task_false():
    cfg = parse_git_config({}, {"git": {"commit_per_task": False}})
    assert cfg.commit_per_task is False


def test_parse_git_config_require_clean_start_default_and_override():
    assert parse_git_config({}, {}).require_clean_start is False
    cfg = parse_git_config({}, {"git": {"require_clean_start": True}})
    assert cfg.require_clean_start is True


def test_load_run_config_merges_git_parallel_from_toml(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [git]
            commit_per_task = false

            [parallel]
            max_agents = 1
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.git.commit_per_task is False
    assert cfg.parallel.max_agents == 1


@pytest.mark.parametrize("max_agents", [2, 3])
def test_parse_parallel_config_accepts_two_and_three(max_agents: int):
    cfg = parse_parallel_config({}, {"parallel": {"max_agents": max_agents}})
    assert cfg.max_agents == max_agents


@pytest.mark.parametrize(
    ("section", "toml_body", "match"),
    [
        ("parallel", "max_agents = 0", "max_agents must be 1, 2, or 3"),
        ("parallel", "max_agents = 4", "max_agents must be 1, 2, or 3"),
        ("parallel", 'max_agents = "two"', "max_agents must be an integer"),
        ("parallel", "extra = 1", "unknown parallel key"),
        ("git", "bogus = true", "unknown git key"),
        ("git", "require_clean_start = 2", "require_clean_start must be a boolean"),
    ],
)
def test_git_parallel_invalid_toml_raises(section: str, toml_body: str, match: str, project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [{section}]
            {toml_body}
            """
        ),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=match):
        load_run_config(project_root=project_tree)


def test_parse_cloud_config_defaults():
    cfg = parse_cloud_config({}, {})
    assert cfg == CloudConfig()
    assert cfg.enabled_specified is False
    assert cfg.is_configured() is False


def test_parse_cloud_config_round_trip():
    file_cfg = {
        "cloud": {
            "enabled": True,
            "mark_tasks": False,
            "max_tasks": 12,
            "model": "cloud-model-1",
            "timeout_seconds": 7200,
            "poll_seconds": 30,
        }
    }
    cfg = parse_cloud_config({}, file_cfg)
    assert cfg.enabled is True
    assert cfg.enabled_specified is True
    assert cfg.is_configured() is True
    assert cfg.mark_tasks is False
    assert cfg.max_tasks == 12
    assert cfg.model == "cloud-model-1"
    assert cfg.timeout_seconds == 7200
    assert cfg.poll_seconds == 30


@pytest.mark.parametrize(
    ("toml_extra", "match"),
    [
        ("poll_seconds = 0", "poll_seconds must be positive"),
        ("max_tasks = -1", "max_tasks must be non-negative"),
        ("enabled = \"yes\"", "cloud.enabled must be a boolean"),
        ("bogus = true", "unknown cloud key"),
    ],
)
def test_parse_cloud_config_validation_errors(toml_extra: str, match: str):
    body = textwrap.dedent(
        f"""
        [cloud]
        {toml_extra}
        """
    )
    import tomllib

    file_cfg = tomllib.loads(body)
    with pytest.raises(ConfigError, match=match):
        parse_cloud_config({}, file_cfg)


def test_build_run_config_cloud_defaults_without_section(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.cloud == CloudConfig()


def test_load_run_config_merges_cloud_from_toml(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            f"""
            cycles = 2
            project_root = "{project_tree.as_posix()}"
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [cloud]
            enabled = true
            mark_tasks = false
            max_tasks = 0
            model = "my-cloud"
            timeout_seconds = 100
            poll_seconds = 5
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.cloud.enabled is True
    assert cfg.cloud.mark_tasks is False
    assert cfg.cloud.max_tasks == 0
    assert cfg.cloud.model == "my-cloud"
    assert cfg.cloud.timeout_seconds == 100
    assert cfg.cloud.poll_seconds == 5


def _write_project_root_toml(root: Path, recorded: Path, *, newline: str = "\n") -> Path:
    path = root / DEFAULT_CONFIG_FILENAME
    text = newline.join(
        [
            "# Generated by cyclopsctl init",
            "",
            f'project_root = "{recorded.as_posix()}"',
            "cycles = 5",
            "",
            "[profile.daytime-fast]",
            "cycles = 1",
            "",
        ]
    )
    path.write_text(text, encoding="utf-8", newline="")
    return path


def test_relocated_project_root_asks_and_rewrites_when_accepted(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.chdir(project_tree)
    recorded = tmp_path / "CursorOrchestrator"
    path = _write_project_root_toml(project_tree, recorded)
    prompts: list[str] = []

    def confirm(prompt: str) -> bool:
        prompts.append(prompt)
        return True

    cfg = load_launch_config(stdin_is_tty=True, confirm=confirm)

    assert prompts == [f"Update project_root to {project_tree}? [y/N]: "]
    assert cfg.project_root == project_tree
    rewritten = path.read_text(encoding="utf-8")
    assert f'project_root = "{project_tree.as_posix()}"' in rewritten
    assert "[profile.daytime-fast]" in rewritten
    assert "cycles = 1" in rewritten
    assert "# Generated by cyclopsctl init" in rewritten
    assert "updated project_root" in capsys.readouterr().err


def test_relocated_project_root_keeps_file_when_declined(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    recorded = tmp_path / "CursorOrchestrator"
    path = _write_project_root_toml(project_tree, recorded)
    original = path.read_text(encoding="utf-8")

    with pytest.raises(ConfigError, match="not a directory"):
        load_launch_config(stdin_is_tty=True, confirm=lambda _prompt: False)

    assert path.read_text(encoding="utf-8") == original


def test_relocated_project_root_noninteractive_names_the_repair(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    recorded = tmp_path / "CursorOrchestrator"
    path = _write_project_root_toml(project_tree, recorded)

    def confirm(_prompt: str) -> bool:
        raise AssertionError("must not prompt when stdin is not a terminal")

    with pytest.raises(ConfigError, match="answer yes") as excinfo:
        load_run_config(stdin_is_tty=False, confirm=confirm)

    message = str(excinfo.value)
    assert str(recorded) in message
    assert str(project_tree) in message
    assert 'project_root = "' + recorded.as_posix() + '"' in path.read_text(encoding="utf-8")


def test_relocated_project_root_yes_updates_without_a_prompt(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    _write_project_root_toml(project_tree, tmp_path / "CursorOrchestrator")

    def confirm(_prompt: str) -> bool:
        raise AssertionError("assume_yes must not prompt")

    cfg = load_doctor_config(assume_yes=True, stdin_is_tty=False, confirm=confirm)
    assert cfg.project_root == project_tree


def test_relocated_project_root_asks_when_old_directory_still_exists(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    recorded = tmp_path / "still-there"
    recorded.mkdir()
    path = _write_project_root_toml(project_tree, recorded)

    declined = load_launch_config(stdin_is_tty=True, confirm=lambda _prompt: False)
    assert declined.project_root == recorded.resolve()
    assert recorded.as_posix() in path.read_text(encoding="utf-8")

    accepted = load_launch_config(stdin_is_tty=True, confirm=lambda _prompt: True)
    assert accepted.project_root == project_tree
    assert project_tree.as_posix() in path.read_text(encoding="utf-8")


def test_config_outside_checkout_is_not_rewritten_while_root_exists(
    project_tree: Path,
    tmp_path: Path,
):
    toml_path = tmp_path / DEFAULT_CONFIG_FILENAME
    toml_path.write_text(
        f'project_root = "{project_tree.as_posix()}"\n',
        encoding="utf-8",
    )

    def confirm(_prompt: str) -> bool:
        raise AssertionError("an external config pointing at a real root is not a move")

    cfg = load_launch_config(config_path=toml_path, stdin_is_tty=True, confirm=confirm)
    assert cfg.project_root == project_tree
    assert toml_path.read_text(encoding="utf-8") == f'project_root = "{project_tree.as_posix()}"\n'


def test_explicit_project_root_does_not_rewrite_a_stale_file(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    recorded = tmp_path / "CursorOrchestrator"
    path = _write_project_root_toml(project_tree, recorded)

    def confirm(_prompt: str) -> bool:
        raise AssertionError("--project-root wins and must not prompt")

    cfg = load_launch_config(
        project_root=project_tree,
        stdin_is_tty=True,
        confirm=confirm,
    )
    assert cfg.project_root == project_tree
    assert recorded.as_posix() in path.read_text(encoding="utf-8")


def test_matching_project_root_does_not_ask(
    project_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    _write_project_root_toml(project_tree, project_tree)

    def confirm(_prompt: str) -> bool:
        raise AssertionError("a matching project_root must not prompt")

    cfg = load_launch_config(stdin_is_tty=True, confirm=confirm)
    assert cfg.project_root == project_tree


def test_relocated_project_root_preserves_crlf(
    project_tree: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.chdir(project_tree)
    path = _write_project_root_toml(
        project_tree,
        tmp_path / "CursorOrchestrator",
        newline="\r\n",
    )

    load_launch_config(stdin_is_tty=True, confirm=lambda _prompt: True)

    rewritten = path.read_bytes()
    assert b"\r\n" in rewritten
    assert project_tree.as_posix().encode() in rewritten
    assert b"[profile.daytime-fast]\r\n" in rewritten


def test_cli_run_invalid_project_root_exits_nonzero():
    code = main(
        [
            "run",
            "--cycles",
            "1",
            "--project-root",
            "relative/root",
            "--first-prompt",
            "a.md",
            "--current-handover",
            "b.md",
            "--update-handover",
            "c.md",
        ]
    )
    assert code == 2


def test_recovery_config_defaults_without_section():
    assert parse_recovery_config({}, {}) == RecoveryConfig()


def test_recovery_config_loads_valid_overrides():
    cfg = parse_recovery_config(
        {},
        {
            "recovery": {
                "enabled": False,
                "loop_threshold": 10,
                "max_attempts_per_incident": 5,
                "max_attempts_per_run": 20,
                "max_total_attempts_factor": 20,
                "model": "composer-2.5",
                "timeout_seconds": 30,
            }
        },
    )
    assert cfg.enabled is False
    assert cfg.loop_threshold == 10
    assert cfg.max_attempts_per_incident == 5
    assert cfg.max_attempts_per_run == 20
    assert cfg.max_total_attempts_factor == 20
    assert cfg.model == "composer-2.5"
    assert cfg.timeout_seconds == 30


@pytest.mark.parametrize(
    "section",
    [
        {"bogus": True},
        {"enabled": 1},
        {"loop_threshold": 0},
        {"loop_threshold": 11},
        {"max_attempts_per_incident": 0},
        {"max_attempts_per_incident": 6},
        {"max_attempts_per_run": 0},
        {"max_attempts_per_run": 21},
        {"max_total_attempts_factor": 1},
        {"max_total_attempts_factor": 21},
        {"model": 42},
        {"timeout_seconds": 29},
    ],
)
def test_recovery_config_rejects_invalid_section(section: dict):
    with pytest.raises(ConfigError):
        parse_recovery_config({}, {"recovery": section})


def test_build_run_config_recovery_defaults_without_section(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.recovery == RecoveryConfig()


def test_maintenance_config_defaults_without_section():
    assert parse_maintenance_config({}, {}) == MaintenanceConfig()


def test_maintenance_config_loads_valid_overrides():
    cfg = parse_maintenance_config(
        {},
        {
            "maintenance": {
                "enabled": False,
                "max_runs_per_invocation": 10,
                "cooldown_tasks": 50,
                "persistent_red_threshold": 10,
                "slowdown_ratio": 10.0,
                "slowdown_min_delta_seconds": 0,
                "slowdown_consecutive": 10,
                "chronic_flake_count": 4,
                "model": "composer-2.5",
                "timeout_seconds": 30,
            }
        },
    )
    assert cfg.enabled is False
    assert cfg.max_runs_per_invocation == 10
    assert cfg.cooldown_tasks == 50
    assert cfg.persistent_red_threshold == 10
    assert cfg.slowdown_ratio == 10.0
    assert cfg.slowdown_min_delta_seconds == 0
    assert cfg.slowdown_consecutive == 10
    assert cfg.chronic_flake_count == 4
    assert cfg.model == "composer-2.5"
    assert cfg.timeout_seconds == 30


@pytest.mark.parametrize(
    "section",
    [
        {"bogus": True},
        {"enabled": 1},
        {"max_runs_per_invocation": 0},
        {"max_runs_per_invocation": 11},
        {"cooldown_tasks": -1},
        {"cooldown_tasks": 51},
        {"persistent_red_threshold": 1},
        {"persistent_red_threshold": 11},
        {"slowdown_ratio": True},
        {"slowdown_ratio": 1.24},
        {"slowdown_ratio": 10.01},
        {"slowdown_ratio": float("nan")},
        {"slowdown_ratio": float("inf")},
        {"slowdown_min_delta_seconds": -1},
        {"slowdown_consecutive": 1},
        {"slowdown_consecutive": 11},
        {"chronic_flake_count": 1},
        {"chronic_flake_count": 5},
        {"model": 42},
        {"timeout_seconds": 29},
    ],
)
def test_maintenance_config_rejects_invalid_section(section: dict):
    with pytest.raises(ConfigError):
        parse_maintenance_config({}, {"maintenance": section})


def test_build_run_config_maintenance_defaults_without_section(project_tree: Path):
    cfg = build_run_config(_base_cli(project_tree))
    assert cfg.maintenance == MaintenanceConfig()


def test_toml_tasks_alias_equivalent_to_cycles(project_tree: Path):
    import tomllib

    cli = _base_cli(project_tree)
    del cli["cycles"]
    shared = textwrap.dedent(
        f"""
        project_root = "{project_tree.as_posix()}"
        first_prompt = "prompts/first.md"
        current_handover = "current-handover-prompt.md"
        update_handover = "update-handover-prompt.md"
        """
    )
    file_cfg_cycles = tomllib.loads(shared + "cycles = 5\n")
    file_cfg_tasks = tomllib.loads(shared + "tasks = 5\n")
    assert build_run_config(cli, file_cfg_cycles).cycles == 5
    assert build_run_config(cli, file_cfg_tasks).cycles == 5


def test_toml_tasks_and_cycles_conflict_raises(project_tree: Path):
    import tomllib

    body = textwrap.dedent(
        f"""
        tasks = 5
        cycles = 3
        project_root = "{project_tree.as_posix()}"
        """
    )
    file_cfg = tomllib.loads(body)
    with pytest.raises(ConfigError, match="tasks and cycles must match"):
        build_run_config(_base_cli(project_tree), file_cfg=file_cfg)


def test_run_parser_accepts_no_maintenance() -> None:
    from cyclopsctl.cli import _build_parser

    parser = _build_parser()
    args = parser.parse_args(["run", "--no-maintenance", "--cycles", "1"])
    assert args.no_maintenance is True


def test_launch_parser_accepts_no_maintenance() -> None:
    from cyclopsctl.cli import _build_parser

    parser = _build_parser()
    args = parser.parse_args(
        ["launch", "--no-maintenance", "--tasks", "1", "--yes", "--no-env"]
    )
    assert args.no_maintenance is True


def test_run_command_no_maintenance_disables_maintenance(
    project_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from cyclopsctl.cli import _build_parser, _run_command
    from cyclopsctl.config import CyclopsctlConfig, MaintenanceConfig

    configs: list[CyclopsctlConfig] = []

    def _minimal() -> CyclopsctlConfig:
        return CyclopsctlConfig(
            project_root=project_tree,
            cycles=1,
            first_prompt=project_tree / "prompts" / "first.md",
            current_handover=project_tree / "current-handover-prompt.md",
            update_handover=project_tree / "update-handover-prompt.md",
            complexity_report=project_tree
            / ".cyclopsctl"
            / "reports"
            / "complexity-report.json",
            ai_context=project_tree / "ai-context.md",
            maintenance=MaintenanceConfig(enabled=True),
        )

    def _dispatch(_args: object, config: CyclopsctlConfig) -> int:
        configs.append(config)
        return 0

    monkeypatch.setattr("cyclopsctl.cli.load_run_config", lambda **_k: _minimal())
    monkeypatch.setattr("cyclopsctl.cli._dispatch_loaded_run", _dispatch)

    parser = _build_parser()
    args = parser.parse_args(
        [
            "run",
            "--project-root",
            str(project_tree),
            "--cycles",
            "1",
            "--no-maintenance",
            "--no-env",
        ]
    )
    assert _run_command(args, parser) == 0
    assert len(configs) == 1
    assert configs[0].maintenance.enabled is False


def test_apply_no_maintenance_leaves_verification_and_already_disabled(
    project_tree: Path,
) -> None:
    from dataclasses import replace

    from cyclopsctl.cli import _apply_no_maintenance
    from cyclopsctl.config import CyclopsctlConfig, MaintenanceConfig
    from cyclopsctl.verification import VerificationConfig

    base = CyclopsctlConfig(
        project_root=project_tree,
        cycles=1,
        first_prompt=project_tree / "prompts" / "first.md",
        current_handover=project_tree / "current-handover-prompt.md",
        update_handover=project_tree / "update-handover-prompt.md",
        complexity_report=project_tree
        / ".cyclopsctl"
        / "reports"
        / "complexity-report.json",
        ai_context=project_tree / "ai-context.md",
        maintenance=MaintenanceConfig(enabled=True),
        verification=replace(
            VerificationConfig(),
            flake_retry=True,
            escalate_new_regressions=True,
        ),
    )
    out = _apply_no_maintenance(base)
    assert out.maintenance.enabled is False
    assert out.verification.flake_retry is True
    assert out.verification.escalate_new_regressions is True

    disabled = replace(base, maintenance=MaintenanceConfig(enabled=False))
    assert _apply_no_maintenance(disabled) is disabled


def test_launch_forwards_no_maintenance_on_run_argv(
    project_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from cyclopsctl.cli import _build_parser, _launch_command
    from cyclopsctl.launcher import LaunchAction, LaunchDispatch

    dispatch_argv: list[str] | None = None

    def _run_launch(*_args: object, **_kwargs: object) -> LaunchDispatch:
        return LaunchDispatch(
            action=LaunchAction.RUN,
            argv=["run", "--cycles", "1", "--project-root", str(project_tree)],
            exit_code=0,
        )

    def _dispatch(argv: list[str], _parser: object) -> int:
        nonlocal dispatch_argv
        dispatch_argv = argv
        return 0

    monkeypatch.setattr(
        "cyclopsctl.cli.load_launch_config",
        lambda **_k: MagicMock(project_root=project_tree),
    )
    monkeypatch.setattr("cyclopsctl.cli._startup_load_env", lambda **_k: None)
    monkeypatch.setattr("cyclopsctl.cli.run_launch", _run_launch)
    monkeypatch.setattr("cyclopsctl.cli._dispatch_launch_argv", _dispatch)
    monkeypatch.setattr(
        "cyclopsctl.cli.managed_sdk_bridge",
        lambda *_a, **_k: nullcontext(),
    )

    parser = _build_parser()
    args = parser.parse_args(
        [
            "launch",
            "--action",
            "run",
            "--no-maintenance",
            "--tasks",
            "1",
            "--project-root",
            str(project_tree),
            "--yes",
        ]
    )
    assert _launch_command(args, parser) == 0
    assert dispatch_argv is not None
    assert "--no-maintenance" in dispatch_argv


def test_escalate_on_failure_defaults_true(project_tree: Path):
    (project_tree / DEFAULT_CONFIG_FILENAME).write_text(
        textwrap.dedent(
            """
            cycles = 1
            first_prompt = "prompts/first.md"
            current_handover = "current-handover-prompt.md"
            update_handover = "update-handover-prompt.md"

            [routing]
            advanced_model = "neon"
            """
        ),
        encoding="utf-8",
    )
    cfg = load_run_config(project_root=project_tree)
    assert cfg.routing is not None
    assert cfg.routing.escalate_on_failure is True


def test_escalate_on_failure_rejects_string():
    with pytest.raises(RoutingConfigError, match="must be a boolean"):
        parse_routing_config({"escalate_on_failure": "yes"})


def test_routing_tiers_valid():
    cfg = parse_routing_config({"tiers": {"low": "composer", "high": "neon"}})
    assert cfg.tiers is not None
    assert cfg.tiers.low == "composer"
    assert cfg.tiers.high == "neon"
    assert cfg.tiers.medium is None


def test_routing_tiers_unknown_key():
    with pytest.raises(RoutingConfigError, match="unknown key: critical"):
        parse_routing_config({"tiers": {"critical": "grok"}})


def test_routing_tiers_and_rules_conflict():
    with pytest.raises(
        RoutingConfigError,
        match="routing.tiers and routing.rules cannot both be set",
    ):
        parse_routing_config(
            {
                "tiers": {"low": "composer"},
                "rules": [{"min_score": 1, "max_score": 5, "model": "composer"}],
            }
        )


def test_nudge_min_tier_valid():
    cfg = parse_memory_config({}, {"memory": {"nudge_min_tier": "High"}})
    assert cfg.nudge_min_tier == "high"


def test_nudge_min_tier_invalid():
    with pytest.raises(ConfigError):
        parse_memory_config({}, {"memory": {"nudge_min_tier": "critical"}})


def test_toml_default_complexity_report_prefers_per_tag_report(project_tree: Path):
    from cyclopsctl.config import build_doctor_config, build_launch_config
    from cyclopsctl.tasks.store import TaskStore, tag_complexity_report_path

    store = TaskStore(project_tree)
    store.ensure_native_layout()
    store.save_tag_tasks([{"id": 1, "title": "T1", "status": "pending", "modelTier": "medium"}], tag="phase-new")
    store.set_current_tag("phase-new")
    store.save_complexity_report(
        {"complexityAnalysis": [{"taskId": 1, "taskTitle": "T1", "modelTier": "medium"}]},
        tag="phase-new",
    )
    per_tag = tag_complexity_report_path(project_tree, "phase-new")
    assert per_tag.is_file()

    # cyclopsctl init writes complexity_report = ".cyclopsctl/reports/complexity-report.json"
    file_cfg = {
        "project_root": str(project_tree),
        "cycles": 2,
        "first_prompt": "prompts/first.md",
        "current_handover": "current-handover-prompt.md",
        "update_handover": "update-handover-prompt.md",
        "complexity_report": ".cyclopsctl/reports/complexity-report.json",
    }
    run_cfg = build_run_config({}, file_cfg)
    assert run_cfg.complexity_report == per_tag

    launch_cfg = build_launch_config({}, file_cfg)
    assert launch_cfg.complexity_report == per_tag

    doctor_cfg = build_doctor_config({}, file_cfg)
    assert doctor_cfg.complexity_report == per_tag

    # Explicit CLI --complexity-report still overrides per-tag preference
    global_report = (project_tree / ".cyclopsctl" / "reports" / "complexity-report.json").resolve()
    cli_cfg = build_run_config({"complexity_report": global_report}, file_cfg)
    assert cli_cfg.complexity_report == global_report

    # Custom non-default TOML path still wins
    custom_report = project_tree / "custom-report.json"
    custom_report.write_text('{"complexityAnalysis": []}', encoding="utf-8")
    custom_cfg = build_run_config({}, {**file_cfg, "complexity_report": "custom-report.json"})
    assert custom_cfg.complexity_report == custom_report.resolve()
