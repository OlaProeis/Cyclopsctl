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
    GitConfig,
    ParallelConfig,
    resolve_project_root,
)
from cyclopsctl.iteration_config import IterationConfig, parse_iteration_config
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
    assert cfg.config_path == (project_tree / DEFAULT_CONFIG_FILENAME).resolve()
    # CLI flags still win over the discovered file.
    assert load_run_config(project_root=project_tree, cycles=1).cycles == 1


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
        ("extra = 1", "unknown iteration key"),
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


def test_parse_desk_config_defaults_without_section():
    cfg = parse_desk_config({}, {})
    assert cfg == DeskConfig()
    assert cfg.auto_start is True


def test_parse_desk_config_reads_auto_start_false():
    cfg = parse_desk_config({}, {"desk": {"auto_start": False}})
    assert cfg.auto_start is False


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
