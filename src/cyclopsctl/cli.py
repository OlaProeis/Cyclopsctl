"""CLI entrypoint: ``cyclopsctl run``, ``doctor``, and ``models``."""

from __future__ import annotations

import argparse
import faulthandler
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
import dataclasses
from dataclasses import dataclass
from pathlib import Path

from cursor_sdk import SDKModel

from cyclopsctl.version import get_package_version
from cyclopsctl.config import (
    DEFAULT_LOGS_DIR,
    ConfigError,
    load_doctor_config,
    load_launch_config,
    load_run_config,
    load_status_config,
    resolve_project_root,
)
from cyclopsctl.console import (
    CONSOLE_MODES,
    DEFAULT_CONSOLE_MODE,
    OWN_CONSOLE_ENV,
    format_detached_notice,
    format_ide_terminal_warning,
    format_new_console_notice,
    ide_terminal_name,
    new_console_popen_kwargs,
    own_console,
    should_run_in_new_console,
)
from cyclopsctl.doctor import run_doctor
from cyclopsctl.launcher import LaunchAction, run_launch
from cyclopsctl.env import EnvLoadError, load_project_env
from cyclopsctl.errors import (
    INTERRUPT_EXIT_CODE,
    KNOWN_RUN_ERRORS,
    PARSE_CANCELLED_EXIT_CODE,
    exit_code_for,
)
from cyclopsctl.interrupt import RunInterruptController, RunInterruptedError
from cyclopsctl.logging import CycleLogger, log_error
from cyclopsctl.loop import RunLoopResult, run_cycles
from cyclopsctl.phases.definitions import PhasesDefinitionError
from cyclopsctl.models import (
    ModelListingError,
    fetch_model_inventory,
    format_models_diagnostic,
)
from cyclopsctl.preflight import PreflightError, run_preflight
from cyclopsctl.runner import AgentRunError, STARTUP_EXIT_CODE
from cyclopsctl.sdk_bridge import SdkBridgeError, managed_sdk_bridge
from cyclopsctl.history import format_history_summary, read_history
from cyclopsctl.bootstrap import BootstrapError, run_bootstrap, resolve_bootstrap_config
from cyclopsctl.state import RunStateTracker, format_state_summary, read_state
from cyclopsctl.tui import managed_cycle_display, print_run_summary


def _add_prd_capability_arguments(parser: argparse.ArgumentParser) -> None:
    """Flags for the pre-parse phase, cloud-marking, and iteration questions.

    Omitted flags leave the choice to the PRD scan. ``--yes`` does not answer
    these. ``--mark-cloud`` records cloud tasks and sets ``[cloud] enabled = true``.
    ``enabled = false`` in the file still pauses a later run.
    """
    phases = parser.add_mutually_exclusive_group()
    phases.add_argument(
        "--phases",
        dest="allow_phases",
        action="store_true",
        help="Create phase gates when parsing this PRD",
    )
    phases.add_argument(
        "--no-phases",
        dest="allow_phases",
        action="store_false",
        help="Parse this PRD without phase gates",
    )
    cloud = parser.add_mutually_exclusive_group()
    cloud.add_argument(
        "--mark-cloud",
        dest="mark_cloud",
        action="store_true",
        help="Mark cloud check tasks and set [cloud] enabled = true",
    )
    cloud.add_argument(
        "--no-mark-cloud",
        dest="mark_cloud",
        action="store_false",
        help="Parse this PRD without cloud tasks",
    )
    iteration = parser.add_mutually_exclusive_group()
    iteration.add_argument(
        "--iterate",
        dest="allow_iteration",
        action="store_true",
        help="Create an iteration loop when parsing this PRD",
    )
    iteration.add_argument(
        "--no-iterate",
        dest="allow_iteration",
        action="store_false",
        help="Parse this PRD without an iteration loop",
    )
    parser.set_defaults(allow_phases=None, mark_cloud=None, allow_iteration=None)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cyclopsctl",
        description="Orchestrate Cursor agent runs with handover verification.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {get_package_version()}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--no-env",
        action="store_true",
        help="Skip loading .env from the project root",
    )

    run_parser = subparsers.add_parser(
        "run",
        parents=[shared],
        help="Run a configured number of implement -> update cycles",
    )
    run_parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="Path to cyclopsctl.toml (CLI flags override file values)",
    )
    run_parser.add_argument(
        "--profile",
        metavar="NAME",
        help="Named profile table from cyclopsctl.toml (profile.<NAME>)",
    )
    run_parser.add_argument(
        "--composer-tier",
        choices=["standard", "fast"],
        metavar="TIER",
        help="Composer tier override for this run (standard or fast)",
    )
    run_parser.add_argument(
        "--grok-tier",
        choices=["standard", "fast"],
        metavar="TIER",
        help="Grok tier override for mid-complexity scores (standard or fast)",
    )
    run_parser.add_argument(
        "--no-fable",
        action="store_true",
        help="Disable Fable routing for high-complexity scores (9-10)",
    )
    run_parser.add_argument(
        "--no-opus",
        action="store_true",
        help="Disable Opus routing when custom rules select Opus",
    )
    run_parser.add_argument(
        "--tasks",
        type=int,
        metavar="N",
        help="Number of distinct tasks to complete in this run (primary budget flag)",
    )
    run_parser.add_argument(
        "--cycles",
        type=int,
        metavar="N",
        help="Alias for --tasks (number of distinct tasks to complete in this run)",
    )
    run_parser.add_argument(
        "--no-recovery",
        action="store_true",
        help="Disable the recovery agent (reopen baseline and task budget still apply)",
    )
    run_parser.add_argument(
        "--no-maintenance",
        action="store_true",
        help=(
            "Disable between-cycle maintenance (in-cycle regression prevention and "
            "verification waste cuts still apply)"
        ),
    )
    run_parser.add_argument(
        "--project-root",
        type=Path,
        metavar="PATH",
        help="Project repository root (default: current working directory)",
    )
    run_parser.add_argument(
        "--first-prompt",
        type=Path,
        metavar="PATH",
        help="First-run implementation prompt file",
    )
    run_parser.add_argument(
        "--current-handover",
        type=Path,
        metavar="PATH",
        help="Path to current-handover-prompt.md",
    )
    run_parser.add_argument(
        "--update-handover",
        type=Path,
        metavar="PATH",
        help="Path to update-handover-prompt.md",
    )
    run_parser.add_argument(
        "--complexity-report",
        type=Path,
        metavar="PATH",
        help="Complexity report JSON (default: .cyclopsctl/reports/complexity-report.json)",
    )
    run_parser.add_argument(
        "--ai-context",
        type=Path,
        metavar="PATH",
        help="AI context file to inject into every agent prompt (default: ai-context.md)",
    )
    run_parser.add_argument(
        "--require-ai-context",
        action="store_true",
        help="Fail if the ai-context file is missing",
    )
    run_parser.add_argument(
        "--ai-context-max-chars",
        type=int,
        metavar="N",
        help="Truncate ai-context attachment above this size with a warning",
    )
    run_parser.add_argument(
        "--tag",
        help="Task queue tag context (optional)",
    )
    run_parser.add_argument(
        "--default-model",
        metavar="MODEL",
        help="Fallback model when routing or Opus is unavailable (default: composer-2.5)",
    )
    run_parser.add_argument(
        "--strict-handover",
        action="store_true",
        help="Fail when handover Task ID does not match backend next (default: warn)",
    )
    run_parser.add_argument(
        "--task-source",
        choices=["handover", "sequential"],
        metavar="MODE",
        help=(
            "How to choose the task for each cycle: handover (default) or "
            "sequential (lowest pending id)"
        ),
    )
    run_parser.add_argument(
        "--task-id",
        type=int,
        metavar="N",
        help="Pin the next cycle to a specific pending task (validated via tasks show)",
    )
    run_parser.add_argument(
        "--plain",
        action="store_true",
        help="Disable Rich live dashboard; emit plain text logs (for CI and log capture)",
    )
    run_parser.add_argument(
        "--retry-on",
        choices=["transient", "off"],
        metavar="MODE",
        help=(
            "Retry transient agent failures (SDK/network blips and errored "
            "runs with no SDK detail). Default: transient; use 'off' to stop "
            "on the first failure"
        ),
    )
    run_parser.add_argument(
        "--retry-max-attempts",
        type=int,
        metavar="N",
        help="Total cycle attempts when --retry-on transient is enabled (default: 3)",
    )
    run_parser.add_argument(
        "--retry-backoff-seconds",
        metavar="SECONDS",
        help="Comma-separated backoff delays between retries (default: 5,15)",
    )
    run_parser.add_argument(
        "--state-file",
        type=Path,
        metavar="PATH",
        help="Run state file for crash recovery (default: .cyclopsctl/state.json)",
    )
    run_parser.add_argument(
        "--no-state",
        action="store_true",
        help="Disable run state persistence",
    )
    run_parser.add_argument(
        "--history-file",
        type=Path,
        metavar="PATH",
        help="Run history file for resume-aware startup (default: .cyclopsctl/run-history.json)",
    )
    run_parser.add_argument(
        "--no-history",
        action="store_true",
        help="Disable run history persistence",
    )
    run_parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore run history and force first-prompt bootstrap for cycle 1",
    )
    run_parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip parent tasks already recorded as completed in run history",
    )
    run_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve task, model, and handover alignment without starting an agent",
    )
    run_parser.add_argument(
        "--git-summary",
        action="store_true",
        help="Include per-cycle git diff --stat summaries in logs and post-run output",
    )
    run_parser.add_argument(
        "--export-transcript-dir",
        type=Path,
        metavar="PATH",
        help="Write JSON transcript sidecar files per completed cycle",
    )
    run_parser.add_argument(
        "--cycle-log",
        type=Path,
        metavar="PATH",
        help="Append durable JSONL records (cycle starts, completions, warnings, errors) to PATH",
    )
    run_parser.add_argument(
        "--implementation-timeout-minutes",
        type=int,
        metavar="MIN",
        help="Cancel the implementation run after MIN minutes (0 disables; default: 120)",
    )
    run_parser.add_argument(
        "--update-timeout-minutes",
        type=int,
        metavar="MIN",
        help="Cancel the update run after MIN minutes (0 disables; default: 20)",
    )
    run_parser.add_argument(
        "--idle-timeout-minutes",
        type=int,
        metavar="MIN",
        help="Cancel a run with no agent activity for MIN minutes (0 disables; default: 30)",
    )
    run_parser.add_argument(
        "--test-timeout-minutes",
        type=int,
        metavar="MIN",
        help="Per-test-command budget told to the agent in the handover (0 disables; default: 15)",
    )
    run_parser.add_argument(
        "--max-build-jobs",
        type=int,
        metavar="N",
        help="Cap parallel build jobs for agent child processes (CARGO_BUILD_JOBS, MAKEFLAGS, ...; default: half the CPUs)",
    )
    run_parser.add_argument(
        "--max-test-threads",
        type=int,
        metavar="N",
        help="Cap test parallelism for agent child processes (RUST_TEST_THREADS, pytest-xdist; default: 2)",
    )
    run_parser.add_argument(
        "--max-memory-gb",
        type=float,
        metavar="GB",
        help=(
            "Hard committed-memory ceiling for the agent process tree via a Windows "
            "job object (0 disables; no-op on other platforms)"
        ),
    )
    run_parser.add_argument(
        "--verification-run-by",
        choices=("orchestrator", "agent", "off"),
        metavar="WHO",
        help=(
            "Who runs the full verification command once per cycle: orchestrator "
            "(default; agents run targeted tests only), agent (legacy), or off"
        ),
    )
    run_parser.add_argument(
        "--verification-command",
        metavar="CMD",
        help="Full verification command (default: the handover's ## Verification block)",
    )
    run_parser.add_argument(
        "--verification-timeout-minutes",
        type=int,
        metavar="MIN",
        help="Kill the orchestrator-run verification after MIN minutes (0 disables; default: 30)",
    )

    path_flags = argparse.ArgumentParser(add_help=False)
    path_flags.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="Path to cyclopsctl.toml (CLI flags override file values)",
    )
    path_flags.add_argument(
        "--project-root",
        type=Path,
        metavar="PATH",
        help="Project repository root (default: current working directory)",
    )
    path_flags.add_argument(
        "--current-handover",
        type=Path,
        metavar="PATH",
        help="Path to current-handover-prompt.md",
    )
    path_flags.add_argument(
        "--complexity-report",
        type=Path,
        metavar="PATH",
        help="Complexity report JSON (default: .cyclopsctl/reports/complexity-report.json)",
    )
    path_flags.add_argument(
        "--tag",
        help="Task queue tag context (optional)",
    )
    path_flags.add_argument(
        "--plain",
        action="store_true",
        help="Disable Rich formatting; emit plain text output",
    )
    path_flags.add_argument(
        "--state-file",
        type=Path,
        metavar="PATH",
        help="Run state file for crash recovery (default: .cyclopsctl/state.json)",
    )
    path_flags.add_argument(
        "--history-file",
        type=Path,
        metavar="PATH",
        help="Run history file for resume-aware startup (default: .cyclopsctl/run-history.json)",
    )

    launch_parser = subparsers.add_parser(
        "launch",
        parents=[shared, path_flags],
        help="Interactive pre-run setup (default when no subcommand is given)",
    )
    launch_parser.add_argument(
        "--action",
        choices=["run", "bootstrap", "doctor", "models"],
        metavar="ACTION",
        help="Launcher entry action (required in non-interactive mode without --tasks)",
    )
    launch_parser.add_argument(
        "--profile",
        metavar="NAME",
        help="Named profile for run/bootstrap flows",
    )
    launch_parser.add_argument(
        "--composer-tier",
        choices=["standard", "fast"],
        metavar="TIER",
        help="Composer tier for run flow (standard or fast)",
    )
    launch_parser.add_argument(
        "--grok-tier",
        choices=["standard", "fast"],
        metavar="TIER",
        help="Grok tier for mid-complexity scores (standard or fast)",
    )
    launch_parser.add_argument(
        "--no-fable",
        action="store_true",
        help="Disable Fable routing for high-complexity scores in run flow",
    )
    launch_parser.add_argument(
        "--no-opus",
        action="store_true",
        help="Disable Opus routing when custom rules select Opus",
    )
    launch_parser.add_argument(
        "--resume",
        action="store_true",
        help="Skip completed parent tasks recorded in run history",
    )
    launch_parser.add_argument(
        "--console",
        choices=list(CONSOLE_MODES),
        default=DEFAULT_CONSOLE_MODE,
        metavar="MODE",
        help=(
            "Where the run's dashboard lives (Windows): 'auto' opens a separate console "
            "window when launched from an IDE terminal (Cursor / VS Code) so an editor "
            "crash cannot freeze the run; 'new-window' always does; 'inherit' never does"
        ),
    )
    launch_parser.add_argument(
        "--from-prd",
        type=Path,
        metavar="PATH",
        help="PRD file path for bootstrap flow (default: prd.md)",
    )
    launch_parser.add_argument(
        "--prd",
        type=Path,
        metavar="PATH",
        help=(
            "PRD file for the run flow; pointing at a new/changed file starts a "
            "fresh phase tag (e.g. --prd prd-phase2.md). Default: prd.md"
        ),
    )
    launch_parser.add_argument(
        "--skip-analyze",
        action="store_true",
        help="Skip analyze-complexity during bootstrap flow",
    )
    launch_parser.add_argument(
        "--fix",
        action="store_true",
        help="Apply safe auto-fixes when launching doctor action",
    )
    launch_parser.add_argument(
        "--first-prompt",
        type=Path,
        metavar="PATH",
        help="First-run implementation prompt file",
    )
    launch_parser.add_argument(
        "--update-handover",
        type=Path,
        metavar="PATH",
        help="Path to update-handover-prompt.md",
    )
    launch_parser.add_argument(
        "--ai-context",
        type=Path,
        metavar="PATH",
        help="AI context file to inject into every agent prompt (default: ai-context.md)",
    )
    launch_parser.add_argument(
        "--tasks",
        type=int,
        metavar="N",
        help="Number of distinct tasks to complete (required in non-interactive mode)",
    )
    launch_parser.add_argument(
        "--cycles",
        type=int,
        metavar="N",
        help="Alias for --tasks (required in non-interactive mode when --tasks is omitted)",
    )
    launch_parser.add_argument(
        "--no-recovery",
        action="store_true",
        help="Forward --no-recovery to cyclopsctl run (disables the recovery agent)",
    )
    launch_parser.add_argument(
        "--no-maintenance",
        action="store_true",
        help="Forward --no-maintenance to cyclopsctl run (disables between-cycle maintenance)",
    )
    launch_parser.add_argument(
        "--no-upgrade-prompt",
        action="store_true",
        help="Skip the project-upgrade prompt when launching a run",
    )
    launch_parser.add_argument(
        "--bootstrap-model",
        metavar="MODEL",
        help=(
            "Bootstrap AI preset when launch parses a changed PRD: "
            "grok (default), neon, opus-high-thinking, fable-high-thinking, "
            "composer, or an explicit Cursor model id"
        ),
    )
    launch_parser.add_argument(
        "--parse-model",
        metavar="MODEL",
        help="Override parse-prd model during launch PRD-change flow",
    )
    launch_parser.add_argument(
        "--analyze-model",
        metavar="MODEL",
        help="Override analyze-complexity model during launch PRD-change flow",
    )
    launch_parser.add_argument(
        "--strict-handover",
        action="store_true",
        help="Fail when handover Task ID does not match backend next",
    )
    launch_parser.add_argument(
        "--fresh",
        action="store_true",
        help="Ignore run history and force first-prompt bootstrap for cycle 1",
    )
    launch_parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help=(
            "Skip confirmation when launching with explicit flags. "
            "Also updates project_root when that directory no longer exists"
        ),
    )
    _add_prd_capability_arguments(launch_parser)

    for command_name in ("doctor", "check"):
        doctor_parser = subparsers.add_parser(
            command_name,
            parents=[shared, path_flags],
            help="Run preflight diagnostics before a long cyclopsctl run",
        )
        if command_name == "check":
            doctor_parser.description = "Alias for cyclopsctl doctor"
        doctor_parser.add_argument(
            "--fix",
            action="store_true",
            help=(
                "Apply safe auto-fixes (e.g. stub .env, a project_root whose "
                "directory is gone) for fixable failures"
            ),
        )

    status_parser = subparsers.add_parser(
        "status",
        parents=[path_flags],
        help="Show persisted run state for post-crash inspection",
    )
    status_parser.description = (
        "Read the optional run state file and print a human-readable summary."
    )

    subparsers.add_parser(
        "models",
        parents=[shared],
        help="List Cursor models available for routing",
    )

    bootstrap_parser = subparsers.add_parser(
        "bootstrap",
        parents=[shared, path_flags],
        help="Parse PRD via native tasks backend, analyze complexity, and sync handover",
    )
    bootstrap_parser.add_argument(
        "--from-prd",
        type=Path,
        metavar="PATH",
        help="PRD file path (default: prd.md in project root)",
    )
    bootstrap_parser.add_argument(
        "--skip-analyze",
        action="store_true",
        help="Skip analyze-complexity after parse-prd",
    )
    bootstrap_parser.add_argument(
        "--sync-handover-only",
        action="store_true",
        help="Only regenerate current-handover-prompt.md from existing tasks",
    )
    bootstrap_parser.add_argument(
        "--append",
        action="store_true",
        help="Append parsed PRD tasks to the existing queue",
    )
    bootstrap_parser.add_argument(
        "--replace",
        action="store_true",
        help=(
            "Replace the existing task list in the target tag (resets task statuses). "
            "Required to re-parse into a tag that already has tasks."
        ),
    )
    bootstrap_parser.add_argument(
        "--with-workflow",
        action="store_true",
        help="Generate project-aware workflow files from PRD and repo metadata",
    )
    bootstrap_parser.add_argument(
        "--force-workflow",
        action="store_true",
        help="Overwrite workflow files even when customized",
    )
    bootstrap_parser.add_argument(
        "--force",
        action="append",
        dest="force_workflow_paths",
        metavar="PATH",
        default=None,
        help="Force overwrite a specific workflow file (repeatable; relative to project root)",
    )
    bootstrap_parser.add_argument(
        "--tech-stack",
        metavar="TEXT",
        help="Override tech stack hint used in generated workflow files",
    )
    bootstrap_parser.add_argument(
        "--test-cmd",
        metavar="CMD",
        help="Override test command used in generated workflow files",
    )
    bootstrap_parser.add_argument(
        "--ai-context",
        type=Path,
        metavar="PATH",
        help="AI context file path used for handover environment defaults",
    )
    bootstrap_parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Leave vagueness warnings as written without asking, and skip other confirmations",
    )
    _add_prd_capability_arguments(bootstrap_parser)

    analyze_parser = subparsers.add_parser(
        "analyze-complexity",
        parents=[shared, path_flags],
        help="Score pending tasks for the active tag via Cursor SDK (no PRD parse)",
    )
    analyze_parser.add_argument(
        "--analyze-model",
        metavar="MODEL",
        help="Override analyze-complexity model (default: [tasks].analyze_model or auto)",
    )
    analyze_parser.add_argument(
        "--skip-if-exists",
        action="store_true",
        help="Skip when complexity-report.json already exists",
    )

    init_parser = subparsers.add_parser(
        "init",
        parents=[shared],
        help="Scaffold cyclopsctl.toml and starter files (profile-aware seeding)",
    )
    init_parser.add_argument(
        "--config",
        type=Path,
        metavar="FILE",
        help="Path for cyclopsctl.toml output (default: cyclopsctl.toml in project root)",
    )
    init_parser.add_argument(
        "--project-root",
        type=Path,
        metavar="PATH",
        help="Absolute path to the project repository (default: current directory)",
    )
    init_parser.add_argument(
        "--profile",
        metavar="NAME",
        help="Named profile whose defaults are merged into the seeded cyclopsctl.toml",
    )
    init_parser.add_argument(
        "--skip-templates",
        action="store_true",
        help="Only write cyclopsctl.toml; skip prompt templates and .gitignore updates",
    )
    init_parser.add_argument(
        "--force",
        action="append",
        metavar="PATH",
        default=None,
        help="Allow overwriting an existing relative path (repeatable)",
    )
    init_parser.add_argument(
        "--force-all",
        action="store_true",
        help="Allow overwriting all existing scaffold targets",
    )
    init_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List scaffold paths that would be written without making changes",
    )
    init_parser.add_argument(
        "--refresh-workflow",
        action="store_true",
        help="Regenerate only workflow files that match staleness heuristics",
    )
    init_parser.add_argument(
        "--from-prd",
        type=Path,
        metavar="PATH",
        help="PRD file to parse (default: prd.md). Same as --prd.",
    )
    init_parser.add_argument(
        "--prd",
        type=Path,
        default=None,
        metavar="PATH",
        help="Alias of --from-prd.",
    )
    init_parser.add_argument(
        "--attach",
        action="store_true",
        help="Attach to an existing task queue when PRD is missing (skip confirmation)",
    )
    init_parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Non-interactive yes for attach and PRD-bootstrap confirmation",
    )
    init_parser.add_argument(
        "--bootstrap-model",
        metavar="MODEL",
        help=(
            "Bootstrap AI preset for PRD parse and complexity analysis: "
            "grok (default), neon, opus-high-thinking, fable-high-thinking, "
            "composer, or an explicit Cursor model id"
        ),
    )
    init_parser.add_argument(
        "--parse-model",
        metavar="MODEL",
        help="Override parse-prd model (default: bootstrap choice or [tasks].parse_model)",
    )
    init_parser.add_argument(
        "--analyze-model",
        metavar="MODEL",
        help="Override analyze-complexity model (default: same as parse model)",
    )
    init_parser.add_argument(
        "--max-tasks",
        type=int,
        metavar="N",
        help="Optional cap on parent tasks when parsing a PRD (default: model decides)",
    )
    _add_prd_capability_arguments(init_parser)

    from cyclopsctl.tasks.cli import add_tasks_subparser

    add_tasks_subparser(subparsers)
    from cyclopsctl.memory_cli import add_memory_subparser

    add_memory_subparser(subparsers)
    from cyclopsctl.phases_cli import add_phases_subparser

    add_phases_subparser(subparsers)
    audit_parser = subparsers.add_parser(
        "audit",
        help="Run a read-only security and quality audit of the project",
    )
    audit_parser.add_argument(
        "--project-root",
        type=Path,
        default=Path("."),
        metavar="PATH",
        help="Project repository root (default: .)",
    )
    audit_parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Run without an interactive confirmation prompt",
    )
    audit_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the audit plan without running agents or writing output",
    )
    audit_parser.add_argument(
        "--no-scanners",
        action="store_true",
        help="Skip external scanner subprocesses",
    )
    audit_parser.add_argument(
        "--max-slices",
        type=int,
        default=None,
        metavar="N",
        help="Override [audit].max_slices from cyclopsctl.toml",
    )

    from cyclopsctl.iteration_cli import add_iterate_subparser

    add_iterate_subparser(subparsers)
    from cyclopsctl.upgrade_cli import add_upgrade_subparser

    add_upgrade_subparser(subparsers)
    from cyclopsctl.lean_cli import add_lean_subparser

    add_lean_subparser(subparsers)
    _register_factory_cli(subparsers)

    return parser


def _parse_args(
    argv: list[str] | None, parser: argparse.ArgumentParser
) -> tuple[argparse.Namespace | None, int]:
    try:
        return parser.parse_args(argv), 0
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return None, 0
        if isinstance(code, int):
            return None, code
        return None, 2


def _resolve_cli_task_budget(
    args: argparse.Namespace,
) -> tuple[int | None, int | None]:
    """Merge ``--tasks`` and ``--cycles`` for run/launch. Returns ``(budget, exit_code)``."""
    tasks = getattr(args, "tasks", None)
    cycles = getattr(args, "cycles", None)
    if tasks is not None and cycles is not None and tasks != cycles:
        print(
            "cyclopsctl: error: --tasks and --cycles must match when both are set "
            f"(got --tasks={tasks}, --cycles={cycles})",
            file=sys.stderr,
        )
        return None, 2
    if tasks is not None:
        return tasks, None
    return cycles, None


def _apply_no_recovery(config: object) -> object:
    """Return a copy of run config with ``recovery.enabled = False``."""
    recovery = config.recovery
    if recovery.enabled:
        return dataclasses.replace(
            config,
            recovery=dataclasses.replace(recovery, enabled=False),
        )
    return config


def _apply_no_maintenance(config: object) -> object:
    """Return a copy of run config with ``maintenance.enabled = False``."""
    maintenance = config.maintenance
    if maintenance.enabled:
        return dataclasses.replace(
            config,
            maintenance=dataclasses.replace(maintenance, enabled=False),
        )
    return config


def _format_run_stats_parenthetical(result: RunLoopResult) -> str:
    if (
        not result.reopen_attempts
        and not result.recovery_attempts
        and not result.maintenance_runs
    ):
        return ""
    text = (
        f" ({result.reopen_attempts} reopen(s), "
        f"{result.recovery_attempts} recovery attempt(s))"
    )
    if result.maintenance_runs:
        text = f"{text[:-1]}, {result.maintenance_runs} maintenance run(s))"
    return text


def _completed_task_count_for_banner(result: RunLoopResult) -> int:
    return result.completed_tasks or result.completed_cycles


def _format_remaining_task_ids(task_ids: tuple[int, ...], *, limit: int = 10) -> str:
    shown = [f"#{task_id}" for task_id in task_ids[:limit]]
    extra = len(task_ids) - limit
    if extra > 0:
        shown.append(f"+{extra} more")
    return ", ".join(shown)


def format_post_run_completion_message(
    result: RunLoopResult,
    project_root: Path,
    *,
    skipped_tasks_count: int = 0,
) -> str:
    """Human-readable stderr line after a successful non-dry run."""
    stats = _format_run_stats_parenthetical(result)
    skipped_part = ""
    if skipped_tasks_count:
        skipped_part = f" Skipped {skipped_tasks_count} completed task(s)."
    count = _completed_task_count_for_banner(result)
    if result.empty_queue:
        tag_part = f" (tag={result.empty_queue_tag!r})" if result.empty_queue_tag else ""
        return (
            f"Task queue empty{tag_part}. "
            f"Completed {count} task(s) in this run at {project_root}."
            f"{skipped_part}{stats}"
        )
    if result.remaining_runnable_task_ids:
        remaining = len(result.remaining_runnable_task_ids)
        ids_text = _format_remaining_task_ids(result.remaining_runnable_task_ids)
        return (
            f"PARTIAL: Completed {count} task(s) at {project_root} — "
            f"{remaining} runnable task(s) remain ({ids_text})."
            f"{skipped_part}{stats}"
        )
    return f"Completed {count} task(s) at {project_root}.{skipped_part}{stats}"


def _exit_parse_cancelled() -> int:
    from cyclopsctl.tasks.parse_prd import PARSE_CANCELLED_USER_MESSAGE

    print(PARSE_CANCELLED_USER_MESSAGE, file=sys.stderr)
    return PARSE_CANCELLED_EXIT_CODE


def _print_recovery_diagnosis_if_any(exc: BaseException) -> None:
    diagnosis = getattr(exc, "recovery_diagnosis", None)
    if not diagnosis:
        return
    action = getattr(exc, "recovery_action", "halt")
    print(f"  recovery diagnosis ({action}): {diagnosis}", file=sys.stderr)


def _log_and_exit(exc: BaseException, *, message: str, **context: object) -> int:
    code = exit_code_for(exc)
    log_error(message, error=str(exc), error_type=type(exc).__name__, exit_code=code, **context)
    print(f"cyclopsctl: error: {exc}", file=sys.stderr)
    _print_recovery_diagnosis_if_any(exc)
    return code


def _log_and_exit_agent_run(
    exc: AgentRunError,
    *,
    project_root: Path,
    cycle_logger: CycleLogger | None = None,
) -> int:
    """Exit on ``AgentRunError`` with an actionable diagnostics report."""
    from cyclopsctl.failure_report import format_failure_report

    code = exit_code_for(exc)
    log_error(
        "Agent run failed",
        cycle_logger=cycle_logger,
        error=str(exc),
        error_type=type(exc).__name__,
        exit_code=code,
        kind=exc.kind.value,
        phase=exc.phase,
        agent_id=exc.agent_id,
        run_id=exc.run_id,
        result_detail=exc.result_detail,
        diagnostic_detail=exc.diagnostic_detail,
        bridge_error_code=exc.bridge_error_code,
        instant_retries=exc.instant_retries,
    )
    print(f"cyclopsctl: error: {exc}", file=sys.stderr)
    print(
        format_failure_report(exc, project_root=project_root),
        file=sys.stderr,
    )
    _print_recovery_diagnosis_if_any(exc)
    return code


_RUN_FILE_LOG_HANDLER_NAME = "cyclopsctl-run-file-log"


def _install_run_file_log(path: Path) -> None:
    """Append cyclopsctl's own INFO+ log records to ``path`` for the whole run.

    The Rich dashboard swallows terminal scrollback; this keeps bridge
    recovery, retry decisions, resource caps, and verification results
    reviewable the morning after. Best effort: an unwritable path is ignored.
    """
    root = logging.getLogger("cyclopsctl")
    if any(getattr(h, "name", "") == _RUN_FILE_LOG_HANDLER_NAME for h in root.handlers):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    except OSError:
        return
    handler.name = _RUN_FILE_LOG_HANDLER_NAME
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)


@contextmanager
def _managed_crash_log(path: Path) -> Iterator[None]:
    """Capture fatal C/Python crashes (segfaults, aborts) into ``path``.

    Best effort: if the path is unwritable or ``faulthandler`` refuses the
    stream, continue without blocking the run.
    """
    handle = None
    enabled = False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a", encoding="utf-8")
        faulthandler.enable(file=handle, all_threads=True)
        enabled = True
    except (OSError, ValueError):
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
            handle = None
    try:
        yield
    finally:
        if enabled:
            try:
                faulthandler.disable()
            except Exception:
                pass
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass


def _startup_load_env(*, project_root: Path, no_env: bool) -> None:
    """Load project-root ``.env`` before preflight when enabled."""
    if no_env:
        return
    load_project_env(project_root)


def _validate_phases_at_startup(*, project_root: Path, tag: str | None) -> None:
    """Fail fast when ``phases.json`` exists and definitions for ``tag`` are invalid."""
    from cyclopsctl.phases.definitions import (
        NATIVE_PHASES_JSON_REL,
        PhasesDefinitionError,
        load_phases_definitions,
    )
    from cyclopsctl.phases.validation import validate_phased_tasks
    from cyclopsctl.tasks.store import TaskStore

    phases_path = (project_root / NATIVE_PHASES_JSON_REL).resolve()
    if not phases_path.is_file() or not tag:
        return
    phases_config = load_phases_definitions(project_root, tag)
    if phases_config is None:
        return
    tasks = TaskStore(project_root).load_tag_tasks(tag)
    task_errors = validate_phased_tasks(phases_config, tasks)
    if task_errors:
        raise PhasesDefinitionError("\n".join(task_errors))


def _resolve_run_tag(config_tag: str | None, project_root: Path) -> str | None:
    if config_tag:
        return config_tag
    try:
        from cyclopsctl.tasks.store import TaskStore, TaskStoreError

        return TaskStore(project_root).current_tag()
    except (TaskStoreError, OSError, ValueError):
        return None


def _desk_registration_argv() -> list[str]:
    """Argument list stored on the desk registration (the ``run`` invocation)."""
    argv = [str(part) for part in sys.argv]
    for index, token in enumerate(argv):
        if token == "run":
            return argv[index:]
    return argv[1:] if len(argv) > 1 else argv


def _desk_done_at_start(config: object, *, no_state: bool) -> int:
    """Count ``done`` tasks on the run tag. Zero when state or the store is absent."""
    state_file = getattr(config, "state_file", None)
    if no_state or state_file is None:
        return 0
    from cyclopsctl.tasks.store import (
        TaskStore,
        TaskStoreError,
        native_tasks_storage_exists,
    )

    project_root = config.project_root
    if not native_tasks_storage_exists(project_root):
        return 0
    try:
        tag = _resolve_run_tag(config.tag, project_root)
        tasks = TaskStore(project_root).load_tag_tasks(tag)
    except (TaskStoreError, OSError, ValueError):
        return 0
    return sum(
        1
        for task in tasks
        if isinstance(task, dict) and str(task.get("status", "")).strip() == "done"
    )


@dataclass
class _DeskIntegration:
    """Held run lock plus the ids the result wrapper and interrupt handler share."""

    desk_dir: Path
    run_id: str
    _lock: AbstractContextManager[None]
    tag: str = ""

    def close(self) -> None:
        from cyclopsctl.interrupt import clear_desk_run_result_context

        clear_desk_run_result_context()
        self._lock.__exit__(None, None, None)


def _open_desk_integration(config: object, *, no_state: bool) -> _DeskIntegration | None:
    """Register this process with the pipeline desk, or skip when integration is off.

    A lock or registration failure logs a warning and returns None so the run
    continues with no desk files and no desk process.
    """
    from cyclopsctl.desk_run import (
        ENV_DESK_RUN_ID,
        ensure_desk_running,
        generate_run_id,
        install_console_close_handler,
        is_desk_integration_on,
        start_stop_watcher,
        take_run_lock,
        write_registration,
    )
    from cyclopsctl.interrupt import (
        clear_desk_run_result_context,
        set_desk_run_result_context,
    )

    if not is_desk_integration_on(config, bool(getattr(config, "dry_run", False))):
        clear_desk_run_result_context()
        return None

    run_id = os.environ.get(ENV_DESK_RUN_ID) or generate_run_id()
    desk_dir = config.project_root / ".cyclopsctl" / "desk"
    for name in ("runs", "results", "stop"):
        (desk_dir / name).mkdir(parents=True, exist_ok=True)

    done_at_start = _desk_done_at_start(config, no_state=no_state)
    try:
        lock = take_run_lock(desk_dir, run_id)
        lock.__enter__()
    except Exception as exc:
        logging.getLogger("cyclopsctl.cli").warning(
            "desk run lock failed; continuing without desk integration: %s",
            exc,
        )
        clear_desk_run_result_context()
        return None

    tag = _resolve_run_tag(config.tag, config.project_root) or ""
    state_file = None if no_state or config.state_file is None else str(config.state_file)
    try:
        from cyclopsctl.task_commit import capture_porcelain

        run_start_porcelain = capture_porcelain(config.project_root)
    except Exception:
        run_start_porcelain = ""
    try:
        write_registration(
            desk_dir,
            run_id,
            _desk_registration_argv(),
            os.getcwd(),
            str(config.project_root),
            tag,
            int(config.cycles),
            done_at_start,
            state_file,
            run_start_porcelain=run_start_porcelain,
        )
    except Exception as exc:
        logging.getLogger("cyclopsctl.cli").warning(
            "desk registration failed; continuing without desk integration: %s",
            exc,
        )
        lock.__exit__(None, None, None)
        clear_desk_run_result_context()
        return None

    ensure_desk_running(config.project_root, desk_dir)
    start_stop_watcher(desk_dir, run_id)
    install_console_close_handler(desk_dir, run_id)
    set_desk_run_result_context(
        desk_dir=desk_dir,
        run_id=run_id,
        cycles_finished=0,
        cycles_requested=int(config.cycles),
        tag=tag,
        task_id=config.pinned_task_id,
    )
    return _DeskIntegration(desk_dir=desk_dir, run_id=run_id, _lock=lock, tag=tag)


def _dispatch_loaded_run(args: argparse.Namespace, config: object) -> int:
    """Run the loaded command, wrapping it when desk integration is active."""
    from cyclopsctl.desk_run import RunOutcomeReport, run_with_result

    integration = _open_desk_integration(
        config,
        no_state=bool(getattr(args, "no_state", False)),
    )
    if integration is None:
        return _execute_loaded_run(args, config)
    outcome_report = RunOutcomeReport()
    try:
        return run_with_result(
            integration.desk_dir,
            integration.run_id,
            _execute_loaded_run,
            args=args,
            config=config,
            outcome_report=outcome_report,
            cycles_finished=0,
            cycles_requested=int(config.cycles),
            tag=integration.tag,
            task_id=config.pinned_task_id,
        )
    finally:
        integration.close()


def _run_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    cycles, budget_exit = _resolve_cli_task_budget(args)
    if budget_exit is not None:
        return budget_exit
    state_file = "" if getattr(args, "no_state", False) else args.state_file
    history_file = "" if getattr(args, "no_history", False) else args.history_file
    opus_enabled = False if getattr(args, "no_opus", False) else None
    fable_enabled = False if getattr(args, "no_fable", False) else None
    try:
        config = load_run_config(
            config_path=args.config,
            profile=args.profile,
            cycles=cycles,
            project_root=args.project_root,
            first_prompt=args.first_prompt,
            current_handover=args.current_handover,
            update_handover=args.update_handover,
            complexity_report=args.complexity_report,
            ai_context=args.ai_context,
            require_ai_context=args.require_ai_context,
            ai_context_max_chars=args.ai_context_max_chars,
            tag=args.tag,
            default_model=args.default_model,
            strict_handover=True if args.strict_handover else None,
            task_source=args.task_source,
            pinned_task_id=args.task_id,
            plain=True if args.plain else None,
            retry_on=args.retry_on,
            retry_max_attempts=args.retry_max_attempts,
            retry_backoff_seconds=args.retry_backoff_seconds,
            state_file=state_file,
            history_file=history_file,
            fresh=True if args.fresh else None,
            resume=True if args.resume else None,
            dry_run=True if getattr(args, "dry_run", False) else None,
            git_summary=True if getattr(args, "git_summary", False) else None,
            export_transcript_dir=getattr(args, "export_transcript_dir", None),
            cycle_log=getattr(args, "cycle_log", None),
            composer_tier=getattr(args, "composer_tier", None),
            grok_tier=getattr(args, "grok_tier", None),
            opus_enabled=opus_enabled,
            fable_enabled=fable_enabled,
            implementation_timeout_minutes=getattr(args, "implementation_timeout_minutes", None),
            update_timeout_minutes=getattr(args, "update_timeout_minutes", None),
            idle_timeout_minutes=getattr(args, "idle_timeout_minutes", None),
            test_timeout_minutes=getattr(args, "test_timeout_minutes", None),
            max_build_jobs=getattr(args, "max_build_jobs", None),
            max_test_threads=getattr(args, "max_test_threads", None),
            max_memory_gb=getattr(args, "max_memory_gb", None),
            verification_run_by=getattr(args, "verification_run_by", None),
            verification_command=getattr(args, "verification_command", None),
            verification_timeout_minutes=getattr(args, "verification_timeout_minutes", None),
        )
    except ConfigError as exc:
        return _log_and_exit(exc, message="Configuration failed")

    if getattr(args, "no_recovery", False):
        config = _apply_no_recovery(config)
    if getattr(args, "no_maintenance", False):
        config = _apply_no_maintenance(config)

    return _dispatch_loaded_run(args, config)


def _sync_reference_files_at_run(project_root: Path) -> None:
    """Match project reference copies to this install before a run starts.

    No-op unless ``.cyclopsctl/tasks/tasks.json`` exists. Prints one line when
    a file was written. A matching tree stays quiet. A write failure is a
    warning; the run still starts.
    """
    from cyclopsctl.tasks.store import native_tasks_storage_exists
    from cyclopsctl.version import get_package_version
    from cyclopsctl.workflow_gen import (
        WorkflowGenError,
        reference_sync_detail,
        sync_installed_reference_files,
    )

    if not native_tasks_storage_exists(project_root):
        return

    try:
        updated = sync_installed_reference_files(project_root)
    except WorkflowGenError as exc:
        print(
            f"cyclopsctl: warning: could not update reference files: {exc}",
            file=sys.stderr,
        )
        return
    detail, wrote = reference_sync_detail(updated, version=get_package_version())
    if wrote:
        print(detail, file=sys.stderr)


def _tracked_dirty_source_paths(project_root: Path) -> tuple[str, ...]:
    """Tracked dirty paths that are not bookkeeping or orchestrator state.

    Untracked files are omitted. A directory that is not its own git toplevel
    (for example a temp folder inside another repo) is treated as clean.
    """
    from cyclopsctl.git_summary import _is_orchestrator_state_line, _porcelain_path
    from cyclopsctl.subprocess_util import run_text
    from cyclopsctl.task_commit import _is_bookkeeping

    root = str(project_root)
    try:
        toplevel = run_text(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ()
    if toplevel.returncode != 0:
        return ()
    try:
        if Path(toplevel.stdout.strip()).resolve() != project_root.resolve():
            return ()
    except OSError:
        return ()
    try:
        status = run_text(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ()
    if status.returncode != 0:
        return ()
    paths: list[str] = []
    for line in status.stdout.splitlines():
        if len(line) < 4 or line.startswith("??") or line.startswith("!!"):
            continue
        if _is_orchestrator_state_line(line):
            continue
        path = _porcelain_path(line)
        if not path or _is_bookkeeping(path):
            continue
        paths.append(path)
    return tuple(sorted(set(paths)))


def _enforce_require_clean_start(
    config: object,
    *,
    outcome_report: object | None = None,
) -> int | None:
    """Refuse or warn on pre-existing dirty source files before an agent starts.

    Returns ``1`` when ``[git] require_clean_start`` is set and dirty source
    files exist. Returns ``None`` when the run may continue.
    """
    paths = _tracked_dirty_source_paths(config.project_root)
    if not paths:
        return None
    if config.git.require_clean_start:
        print(
            "cyclopsctl: error: require_clean_start refused a dirty worktree:",
            file=sys.stderr,
        )
        for path in paths:
            print(path, file=sys.stderr)
        _record_outcome_report(
            outcome_report,
            exc=ConfigError(
                "require_clean_start refused a dirty worktree: " + ", ".join(paths)
            ),
        )
        return 1
    logging.getLogger("cyclopsctl.cli").warning(
        "%d pre-existing dirty source file(s)",
        len(paths),
    )
    return None


def _restart_banner_line(context: dict[str, object]) -> str:
    attempt = context.get("attempt")
    number = attempt if isinstance(attempt, int) and not isinstance(attempt, bool) else 0
    error_type = context.get("error_type") or "unknown"
    reason = context.get("reason") or "unknown"
    return f"Resumed by desk (restart #{number} after {error_type}: {reason})"


def _consume_desk_restart_context(project_root: Path) -> dict[str, object] | None:
    """Load and delete the desk restart file when ``CYCLOPSCTL_DESK_RUN_ID`` is set."""
    run_id = os.environ.get("CYCLOPSCTL_DESK_RUN_ID")
    if run_id is None or not str(run_id).strip():
        return None
    from cyclopsctl.cycle_recovery import load_and_consume_restart_context

    context = load_and_consume_restart_context(project_root, run_id)
    if context is None:
        return None
    line = _restart_banner_line(context)
    logging.getLogger("cyclopsctl.cli").warning("%s", line)
    print(line, file=sys.stderr)
    return context


def _call_run_cycles(config: object, restart_context: dict[str, object] | None, **kwargs: object):
    """Run cycles, handing an already-consumed restart context to the loop.

    ``loop`` applies the task tier escalation when it loads that context. The
    file is already deleted, so the in-process lookup returns the snapshot once.
    """
    if restart_context is None:
        return run_cycles(config, **kwargs)
    from cyclopsctl import loop as loop_mod

    original = loop_mod.load_and_consume_restart_context
    delivered = False

    def _inject(project_root: Path, run_id: str | None):
        nonlocal delivered
        if not delivered:
            delivered = True
            return restart_context
        return original(project_root, run_id)

    loop_mod.load_and_consume_restart_context = _inject
    try:
        return run_cycles(config, **kwargs)
    finally:
        loop_mod.load_and_consume_restart_context = original


def _record_outcome_report(
    outcome_report: object | None,
    *,
    exc: BaseException | None = None,
    cycles_finished: int | None = None,
    cycles_requested: int | None = None,
    tasks_added: int | None = None,
    task_id: int | None = None,
    internal_error_bundle: str = "",
    reason: str = "",
) -> None:
    if outcome_report is None:
        return
    if exc is not None:
        outcome_report.exception = exc  # type: ignore[attr-defined]
    if cycles_finished is not None:
        outcome_report.cycles_finished = int(cycles_finished)  # type: ignore[attr-defined]
    if cycles_requested is None or tasks_added is None:
        from cyclopsctl.interrupt import get_desk_run_result_context

        ctx = get_desk_run_result_context()
        if cycles_requested is None and ctx.tasks_added > 0 and ctx.cycles_requested > 0:
            cycles_requested = int(ctx.cycles_requested)
        if tasks_added is None and ctx.tasks_added > 0:
            tasks_added = int(ctx.tasks_added)
    if cycles_requested is not None:
        outcome_report.cycles_requested = int(cycles_requested)  # type: ignore[attr-defined]
    if tasks_added is not None and tasks_added > 0:
        outcome_report.tasks_added = int(tasks_added)  # type: ignore[attr-defined]
    if task_id is not None:
        outcome_report.task_id = int(task_id)  # type: ignore[attr-defined]
    if internal_error_bundle:
        outcome_report.internal_error_bundle = internal_error_bundle  # type: ignore[attr-defined]
    if reason:
        outcome_report.reason = reason  # type: ignore[attr-defined]


def _active_task_id(
    exc: BaseException | None,
    state_tracker: RunStateTracker | None,
) -> int | None:
    if exc is not None:
        exc_task_id = getattr(exc, "task_id", None)
        if isinstance(exc_task_id, int) and not isinstance(exc_task_id, bool):
            return exc_task_id
    if state_tracker is not None and state_tracker._current is not None:
        cur_task_id = state_tracker._current.task_id
        if isinstance(cur_task_id, int) and not isinstance(cur_task_id, bool):
            return cur_task_id
    return None


def _current_cycles_finished() -> int:
    from cyclopsctl.interrupt import get_desk_run_result_context

    return int(get_desk_run_result_context().cycles_finished)


def _exit_orchestrator_internal(
    config: object,
    exc: BaseException,
    *,
    outcome_report: object | None = None,
    task_id: int | None = None,
    cycles_finished: int | None = None,
) -> int:
    """Write a crash bundle for an unhandled orchestrator-internal exception."""
    from cyclopsctl.errors import FailureClass, classify_exception
    from cyclopsctl.failure_report import write_internal_error_bundle

    failure_class, _reason = classify_exception(exc)
    if failure_class is not FailureClass.ORCHESTRATOR_INTERNAL:
        _record_outcome_report(
            outcome_report,
            exc=exc,
            task_id=task_id,
            cycles_finished=cycles_finished,
        )
        return _log_and_exit(exc, message="Cyclopsctl run failed")
    tag = _resolve_run_tag(config.tag, config.project_root) or ""
    effective_task_id = task_id if task_id is not None else config.pinned_task_id
    bundle = write_internal_error_bundle(
        config.project_root,
        exc,
        tag=tag,
        task_id="" if effective_task_id is None else str(effective_task_id),
    )
    _record_outcome_report(
        outcome_report,
        exc=exc,
        task_id=effective_task_id,
        cycles_finished=cycles_finished,
        internal_error_bundle=bundle.name,
    )
    try:
        shown = bundle.resolve().relative_to(config.project_root.resolve()).as_posix()
    except ValueError:
        shown = str(bundle)
    print(
        f"cyclopsctl: error: internal error ({type(exc).__name__}); see {shown}",
        file=sys.stderr,
    )
    return exit_code_for(exc)


def _validate_complexity_at_startup(config: object) -> object:
    """Refuse to start a live run when pending tasks lack tier/complexity scores.

    When every pending task already carries a valid ``modelTier`` in
    ``tasks.json`` and only the per-tag report file is missing, materializes
    the report deterministically (zero LLM calls) and points ``config`` at it.
    """
    if getattr(config, "dry_run", False):
        return config

    from dataclasses import replace

    from cyclopsctl.launcher import unscored_pending_task_ids
    from cyclopsctl.routing import inspect_complexity_report
    from cyclopsctl.tasks.store import TaskStore, native_tasks_storage_exists

    project_root: Path = config.project_root
    if not native_tasks_storage_exists(project_root):
        return config

    resolved_tag = _resolve_run_tag(config.tag, project_root)
    active_tag, unscored, can_hydrate = unscored_pending_task_ids(
        project_root,
        tag=resolved_tag,
        complexity_report=config.complexity_report,
    )
    if not active_tag:
        return config

    if can_hydrate:
        from cyclopsctl.tasks.parse_prd import build_report_from_parsed_tasks

        store = TaskStore(project_root, backend="native")
        tasks = store.load_tag_tasks(active_tag)
        report = build_report_from_parsed_tasks(tasks, tag=active_tag)
        if report is not None:
            store.save_complexity_report(report, tag=active_tag)
            per_tag_path = store.tag_complexity_report_path(active_tag)
            config = replace(config, complexity_report=per_tag_path)

    loaded = inspect_complexity_report(config.complexity_report)
    if loaded.problem == "invalid":
        raise ConfigError(
            f"Complexity report is invalid JSON at {config.complexity_report}. "
            f"Run `cyclopsctl analyze-complexity --tag {active_tag} "
            f"--project-root {project_root}` to regenerate it."
        )

    pinned_task_id = getattr(config, "pinned_task_id", None)
    if pinned_task_id is not None:
        missing = [tid for tid in unscored if tid == pinned_task_id]
    else:
        missing = unscored

    if missing:
        ids_preview = ", ".join(str(tid) for tid in missing[:10])
        if len(missing) > 10:
            ids_preview += f", ... (+{len(missing) - 10} more)"
        raise ConfigError(
            f"Tag {active_tag!r} has {len(missing)} unscored task(s) (IDs: {ids_preview}) "
            "with no modelTier or complexity score; refusing to run (unscored tasks would "
            f"default to Composer). Run `cyclopsctl analyze-complexity --tag {active_tag} "
            f"--project-root {project_root}` first."
        )

    return config


def _execute_loaded_run(
    args: argparse.Namespace,
    config: object,
    *,
    outcome_report: object | None = None,
) -> int:
    try:
        _startup_load_env(project_root=config.project_root, no_env=getattr(args, "no_env", False))
    except EnvLoadError as exc:
        _record_outcome_report(outcome_report, exc=exc)
        return _log_and_exit(exc, message="Environment loading failed")

    _sync_reference_files_at_run(config.project_root)

    try:
        api_key = run_preflight()
    except PreflightError as exc:
        _record_outcome_report(outcome_report, exc=exc)
        return _log_and_exit(exc, message="Preflight check failed")

    try:
        _validate_phases_at_startup(
            project_root=config.project_root,
            tag=_resolve_run_tag(config.tag, config.project_root),
        )
    except PhasesDefinitionError as exc:
        _record_outcome_report(outcome_report, exc=exc)
        return _log_and_exit(exc, message="Phases definition validation failed")

    try:
        config = _validate_complexity_at_startup(config)
    except ConfigError as exc:
        _record_outcome_report(outcome_report, exc=exc)
        return _log_and_exit(exc, message="Complexity validation failed")

    if config.pinned_task_id is not None:
        try:
            from cyclopsctl.task_selection import TaskSelectionError, validate_pinned_task_for_cycle
            from cyclopsctl.tasks.backend import resolve_run_task_hooks

            _next, _list, get_task_by_id_fn = resolve_run_task_hooks(config.task_backend)
            validate_pinned_task_for_cycle(
                config,
                config.pinned_task_id,
                tag=_resolve_run_tag(config.tag, config.project_root),
                get_task_by_id_fn=get_task_by_id_fn,
            )
        except TaskSelectionError as exc:
            _record_outcome_report(outcome_report, exc=exc)
            return _log_and_exit(exc, message="Task selection failed")

    # Resource caps must be in os.environ before the bridge (and therefore the
    # agent and every command it runs) is spawned.
    from cyclopsctl.resources import apply_resource_env
    from cyclopsctl.sdk_bridge import (
        bridge_timeout_floor_from_budget,
        configure_bridge_log_path,
        configure_bridge_memory_cap,
        configure_bridge_timeout_floor,
    )

    crash_log_context: AbstractContextManager[None] = nullcontext()
    if not config.dry_run:
        apply_resource_env(config.resources)
        # Hard ceiling for the bridge tree (Windows job object; no-op elsewhere).
        configure_bridge_memory_cap(
            config.resources.max_memory_bytes,
            max_process_memory_bytes=config.resources.max_process_memory_bytes,
        )
        # Durable diagnostics next to the cycle log: bridge stderr (node
        # crashes, agent process errors) and cyclopsctl's own warnings.
        logs_dir = (
            config.cycle_log.parent
            if config.cycle_log is not None
            else config.project_root / DEFAULT_LOGS_DIR
        )
        configure_bridge_log_path(logs_dir / "bridge.log")
        _install_run_file_log(logs_dir / "cyclopsctl.log")
        crash_log_context = _managed_crash_log(logs_dir / "crash.log")
        run_logger = logging.getLogger("cyclopsctl.cli")
        if config.config_path is not None:
            run_logger.info("Using config file %s", config.config_path)
        else:
            run_logger.info(
                "No cyclopsctl.toml found in %s; running with built-in defaults",
                config.project_root,
            )
        ide_name = ide_terminal_name()
        if ide_name is not None:
            run_logger.warning(format_ide_terminal_warning(ide_name))
        # The transport must outlive the longest phase deadline, otherwise a
        # bridge ReadTimeout (classified transient) fires before the watchdog.
        configure_bridge_timeout_floor(
            bridge_timeout_floor_from_budget(
                (
                    config.budget.implementation_timeout_minutes,
                    config.budget.update_timeout_minutes,
                )
            )
        )

    clean_exit = _enforce_require_clean_start(config, outcome_report=outcome_report)
    if clean_exit is not None:
        return clean_exit
    restart_context = _consume_desk_restart_context(config.project_root)

    interrupt = RunInterruptController()
    interrupt.register()
    cycle_logger = None
    state_tracker = RunStateTracker(config.state_file, project_root=config.project_root)
    result: RunLoopResult | None = None
    exit_code = 0
    run_context = (
        nullcontext()
        if config.dry_run
        else managed_sdk_bridge(config.project_root)
    )
    try:
        with crash_log_context, run_context:
            with managed_cycle_display(
                plain=config.plain,
                jsonl_path=config.cycle_log,
                interrupt=interrupt,
            ) as cycle_logger:
                from cyclopsctl.tasks.backend import resolve_run_task_hooks

                get_next_fn, list_pending_fn, get_task_by_id_fn = resolve_run_task_hooks(
                    config.task_backend,
                )
                result = _call_run_cycles(
                    config,
                    restart_context,
                    api_key=api_key,
                    cycle_logger=cycle_logger,
                    interrupt=interrupt,
                    state_tracker=state_tracker,
                    get_next_task_fn=get_next_fn,
                    list_pending_tasks_fn=list_pending_fn,
                    get_task_by_id_fn=get_task_by_id_fn,
                )
    except RunInterruptedError as exc:
        result = exc.partial_result
        state_tracker.mark_interrupted(
            cycle_number=exc.cycle_number,
            phase=exc.phase,
            agent_id=exc.agent_id,
            run_id=exc.run_id,
        )
        if cycle_logger is not None:
            cycle_logger.log_interrupt(
                cycle_number=exc.cycle_number,
                phase=exc.phase,
                agent_id=exc.agent_id,
                run_id=exc.run_id,
            )
        log_error(
            "Cyclopsctl run interrupted",
            cycle_number=exc.cycle_number,
            phase=exc.phase,
            agent_id=exc.agent_id,
            run_id=exc.run_id,
            exit_code=INTERRUPT_EXIT_CODE,
        )
        print("cyclopsctl: interrupted by user", file=sys.stderr)
        from cyclopsctl.phase_exit import PhaseRunStop, format_phase_run_stop_line
        from cyclopsctl.phases.selection import load_phase_queue_hold

        effective = result if result is not None else exc.partial_result
        if (
            isinstance(effective, RunLoopResult)
            and effective.phase_run_stop is None
        ):
            hold = load_phase_queue_hold(config.project_root, config.tag)
            if hold is not None and hold.gate_state == "pending":
                print(
                    format_phase_run_stop_line(
                        PhaseRunStop(
                            outcome="pending",
                            exit_code=INTERRUPT_EXIT_CODE,
                            gate_id=hold.gate_id,
                            phase_name=hold.phase_name,
                            reason="run interrupted; gate check not finished",
                            remediation_command="run cyclopsctl run again",
                        )
                    ),
                    file=sys.stderr,
                )
        exit_code = INTERRUPT_EXIT_CODE
        _record_outcome_report(
            outcome_report,
            exc=exc,
            cycles_finished=(
                result.completed_cycles
                if isinstance(result, RunLoopResult)
                else _current_cycles_finished()
            ),
            task_id=_active_task_id(exc, state_tracker),
        )
    except SdkBridgeError as exc:
        _record_outcome_report(
            outcome_report,
            exc=exc,
            cycles_finished=_current_cycles_finished(),
            task_id=_active_task_id(exc, state_tracker),
        )
        return _log_and_exit(exc, message="Cursor SDK bridge startup failed")
    except AgentRunError as exc:
        _record_outcome_report(
            outcome_report,
            exc=exc,
            cycles_finished=_current_cycles_finished(),
            task_id=_active_task_id(exc, state_tracker),
        )
        return _log_and_exit_agent_run(
            exc,
            project_root=config.project_root,
            cycle_logger=cycle_logger,
        )
    except KNOWN_RUN_ERRORS as exc:
        _record_outcome_report(
            outcome_report,
            exc=exc,
            cycles_finished=_current_cycles_finished(),
            task_id=_active_task_id(exc, state_tracker),
        )
        return _log_and_exit(exc, message="Cyclopsctl run failed")
    except Exception as exc:
        return _exit_orchestrator_internal(
            config,
            exc,
            outcome_report=outcome_report,
            task_id=_active_task_id(exc, state_tracker),
            cycles_finished=_current_cycles_finished(),
        )
    finally:
        interrupt.restore()

    if result is not None:
        _record_outcome_report(
            outcome_report,
            cycles_finished=result.completed_cycles,
            cycles_requested=int(config.cycles) + result.added_tasks,
            tasks_added=result.added_tasks,
        )
        print_run_summary(
            result.outcomes,
            skipped_tasks=result.skipped_tasks,
            plain=config.plain,
        )

    if exit_code != 0:
        return exit_code

    if result is None:
        return 0

    from cyclopsctl.phase_exit import (
        format_phase_run_stop_line,
        print_held_cloud_tasks,
        resolve_run_exit_code,
    )

    phase_exit = resolve_run_exit_code(result)
    if phase_exit != 0:
        stop_reason = ""
        if result.held:
            print_held_cloud_tasks(result.held)
            stop_reason = "cloud tasks held"
        if result.phase_run_stop is not None:
            print(format_phase_run_stop_line(result.phase_run_stop), file=sys.stderr)
            stop_reason = result.phase_run_stop.reason or stop_reason
        if stop_reason:
            _record_outcome_report(outcome_report, reason=stop_reason)
        return phase_exit

    if result.dry_run:
        gate_part = ""
        if result.dry_run_gate_id:
            gate_part = f" Stops at gate {result.dry_run_gate_id!r}."
        print(
            f"Dry-run complete; planned {result.completed_cycles} cycle(s) at "
            f"{config.project_root}.{gate_part} No agent sessions were started.",
            file=sys.stderr,
        )
        return 0

    print(
        format_post_run_completion_message(
            result,
            config.project_root,
            skipped_tasks_count=len(result.skipped_tasks),
        ),
        file=sys.stderr,
    )
    return 0


def run_analyze_complexity(
    project_root: Path,
    *,
    tag: str | None = None,
    analyze_model: str | None = None,
    skip_if_exists: bool = False,
) -> int:
    """Run native complexity analysis for pending tasks on the active tag."""
    from cyclopsctl.tasks.analyze import (
        AnalyzeComplexityConfig,
        AnalyzeComplexityError,
        analyze_complexity_with_cursor,
    )
    from cyclopsctl.tasks.models import DEFAULT_ANALYZE_MODEL
    from cyclopsctl.tasks.store import native_tasks_storage_exists

    resolved_root = project_root.resolve()
    if not native_tasks_storage_exists(resolved_root):
        message = (
            "no native task storage found — run `cyclopsctl init` or "
            "`cyclopsctl bootstrap` first"
        )
        log_error("Complexity analysis failed", error=message)
        print(f"cyclopsctl: error: {message}", file=sys.stderr)
        return STARTUP_EXIT_CODE

    try:
        ran = analyze_complexity_with_cursor(
            resolved_root,
            tag=tag,
            config=AnalyzeComplexityConfig(
                analyze_model=analyze_model or DEFAULT_ANALYZE_MODEL,
                skip_if_exists=skip_if_exists,
            ),
        )
    except AnalyzeComplexityError as exc:
        return _log_and_exit(exc, message="Complexity analysis failed")

    if not ran:
        print(
            "cyclopsctl: complexity analysis skipped "
            "(no pending tasks or --skip-if-exists)",
            file=sys.stderr,
        )
    else:
        print("cyclopsctl: complexity analysis complete", file=sys.stderr)
    return 0


def run_models_inspection(
    *,
    api_key: str | None = None,
    list_models: Callable[..., list[SDKModel]] | None = None,
) -> int:
    """Setup-time model inventory and routing diagnostics."""
    resolved_key = api_key if api_key is not None else os.environ.get("CURSOR_API_KEY")
    try:
        inventory = fetch_model_inventory(list_models=list_models, api_key=resolved_key)
    except ModelListingError as exc:
        log_error("Model inspection failed", error=str(exc))
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return STARTUP_EXIT_CODE

    print(format_models_diagnostic(inventory))
    return 0


def _status_command(args: argparse.Namespace) -> int:
    try:
        config = load_status_config(
            config_path=args.config,
            project_root=args.project_root,
            state_file=args.state_file,
            history_file=args.history_file,
        )
    except ConfigError as exc:
        return _log_and_exit(exc, message="Configuration failed")

    sections: list[str] = []
    state_path = config.state_file
    if state_path is None:
        sections.append("Run state persistence is disabled.")
    else:
        sections.append(format_state_summary(read_state(state_path)))

    history_path = config.history_file
    if history_path is None:
        sections.append("Run history persistence is disabled.")
    else:
        sections.append(format_history_summary(read_history(history_path)))

    print("\n\n".join(sections))
    return 0


def _dispatch_launch_argv(
    argv: list[str],
    parser: argparse.ArgumentParser,
) -> int:
    """Parse assembled launcher argv and delegate to the matching subcommand."""
    sub_args, parse_code = _parse_args(argv, parser)
    if sub_args is None:
        return parse_code

    if sub_args.command == "run":
        return _run_command(sub_args, parser)
    if sub_args.command in ("doctor", "check"):
        return _doctor_command(sub_args)
    if sub_args.command == "models":
        return _models_command(sub_args)
    if sub_args.command == "bootstrap":
        return _bootstrap_command(sub_args)
    return 0


def _launch_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    cycles, budget_exit = _resolve_cli_task_budget(args)
    if budget_exit is not None:
        return budget_exit
    try:
        config = load_launch_config(
            config_path=args.config,
            profile=args.profile,
            project_root=args.project_root,
            first_prompt=args.first_prompt,
            current_handover=args.current_handover,
            update_handover=args.update_handover,
            complexity_report=args.complexity_report,
            ai_context=args.ai_context,
            tag=args.tag,
            plain=True if args.plain else None,
            state_file=args.state_file,
            history_file=args.history_file,
            assume_yes=bool(args.yes),
        )
    except ConfigError as exc:
        return _log_and_exit(exc, message="Configuration failed")

    try:
        _startup_load_env(project_root=config.project_root, no_env=args.no_env)
    except EnvLoadError as exc:
        return _log_and_exit(exc, message="Environment loading failed")

    opus_enabled = False if args.no_opus else None
    fable_enabled = False if getattr(args, "no_fable", False) else None
    console_mode = getattr(args, "console", DEFAULT_CONSOLE_MODE)
    try:
        with managed_sdk_bridge(config.project_root) as bridge:
            dispatch = run_launch(
                config,
                action=args.action,
                cycles=cycles,
                plain=True if args.plain else None,
                strict_handover=True if args.strict_handover else None,
                fresh=True if args.fresh else None,
                resume=True if args.resume else None,
                tag=args.tag,
                profile=args.profile,
                composer_tier=args.composer_tier,
                grok_tier=getattr(args, "grok_tier", None),
                opus_enabled=opus_enabled,
                fable_enabled=fable_enabled,
                from_prd=args.from_prd,
                prd=args.prd,
                skip_analyze=True if args.skip_analyze else None,
                doctor_fix=True if args.fix else None,
                assume_yes=args.yes,
                no_upgrade_prompt=bool(getattr(args, "no_upgrade_prompt", False)),
                bootstrap_model=args.bootstrap_model,
                parse_model=args.parse_model,
                analyze_model=args.analyze_model,
                allow_phases=args.allow_phases,
                mark_cloud=args.mark_cloud,
                allow_iteration=args.allow_iteration,
                bridge_manager=managed_sdk_bridge,
            )
            if dispatch.argv is None:
                return dispatch.exit_code

            if dispatch.argv is not None:
                forward_flags: list[str] = []
                if getattr(args, "no_recovery", False):
                    forward_flags.append("--no-recovery")
                if getattr(args, "no_maintenance", False):
                    forward_flags.append("--no-maintenance")
                if forward_flags:
                    dispatch = dataclasses.replace(
                        dispatch,
                        argv=[*dispatch.argv, *forward_flags],
                    )

            if dispatch.action is LaunchAction.RUN and should_run_in_new_console(console_mode):
                # Free the bridge that lives in this (IDE) console; the child
                # starts its own inside the new window so nothing of the run
                # is attached to a terminal that can vanish.
                if bridge is not None:
                    bridge.close()
                return _run_in_new_console(dispatch.argv, project_root=config.project_root)

            return _dispatch_launch_argv(dispatch.argv, parser)
    except SdkBridgeError as exc:
        return _log_and_exit(exc, message="Cursor SDK bridge startup failed")


def _run_in_new_console(
    argv: list[str],
    *,
    project_root: Path,
    env: dict[str, str] | None = None,
    popen: Callable[..., "subprocess.Popen[bytes]"] | None = None,
) -> int:
    """Start ``cyclopsctl <argv>`` in its own console window and wait for it.

    Used when ``launch`` runs inside an IDE terminal: the dashboard, the SDK
    bridge and every build the agent starts then live in a window that
    survives an editor crash or reload. This terminal only waits; Ctrl+C here
    detaches instead of killing the run.
    """
    from cyclopsctl.sdk_bridge import bridge_env_names

    child_env = dict(os.environ if env is None else env)
    for name in bridge_env_names():
        child_env.pop(name, None)
    child_env[OWN_CONSOLE_ENV] = "1"
    command = [sys.executable, "-m", "cyclopsctl", *argv]
    spawn = popen or subprocess.Popen
    try:
        process = spawn(
            command,
            cwd=str(project_root),
            env=child_env,
            **new_console_popen_kwargs(),
        )
    except OSError as exc:
        print(f"cyclopsctl: could not open a new console window: {exc}", file=sys.stderr)
        return STARTUP_EXIT_CODE
    print(format_new_console_notice(process.pid, ide_terminal_name()), file=sys.stderr)
    try:
        return int(process.wait())
    except KeyboardInterrupt:
        print(format_detached_notice(process.pid), file=sys.stderr)
        return 0


def _pause_before_exit(exit_code: int) -> None:
    """Keep a console window cyclopsctl opened itself readable after the run."""
    if not own_console():
        return
    try:
        input(f"\ncyclopsctl finished with exit code {exit_code}. Press Enter to close this window.")
    except (EOFError, KeyboardInterrupt, OSError):
        pass


def _doctor_command(args: argparse.Namespace) -> int:
    try:
        config = load_doctor_config(
            config_path=args.config,
            project_root=args.project_root,
            current_handover=args.current_handover,
            complexity_report=args.complexity_report,
            tag=args.tag,
            plain=True if args.plain else None,
            fix=True if args.fix else None,
            assume_yes=bool(args.fix),
        )
    except ConfigError as exc:
        return _log_and_exit(exc, message="Configuration failed")

    try:
        _startup_load_env(project_root=config.project_root, no_env=args.no_env)
    except EnvLoadError as exc:
        return _log_and_exit(exc, message="Environment loading failed")

    return run_doctor(config)


def _models_command(args: argparse.Namespace) -> int:
    try:
        _startup_load_env(project_root=Path.cwd(), no_env=args.no_env)
    except EnvLoadError as exc:
        return _log_and_exit(exc, message="Environment loading failed")

    try:
        with managed_sdk_bridge(Path.cwd()):
            return run_models_inspection()
    except SdkBridgeError as exc:
        return _log_and_exit(exc, message="Cursor SDK bridge startup failed")


def _analyze_complexity_command(args: argparse.Namespace) -> int:
    project_root = resolve_project_root(args.project_root)

    try:
        _startup_load_env(project_root=project_root, no_env=args.no_env)
    except EnvLoadError as exc:
        return _log_and_exit(exc, message="Environment loading failed")

    try:
        with managed_sdk_bridge(project_root):
            return run_analyze_complexity(
                project_root,
                tag=args.tag,
                analyze_model=args.analyze_model,
                skip_if_exists=args.skip_if_exists,
            )
    except SdkBridgeError as exc:
        return _log_and_exit(exc, message="Cursor SDK bridge startup failed")


def _bootstrap_command(args: argparse.Namespace) -> int:
    from cyclopsctl.tasks.parse_prd import ParseCancelled

    try:
        config = resolve_bootstrap_config(
            project_root=args.project_root,
            from_prd=args.from_prd,
            current_handover=args.current_handover,
            complexity_report=args.complexity_report,
            ai_context=args.ai_context,
            tag=args.tag,
            skip_analyze=args.skip_analyze,
            sync_handover_only=args.sync_handover_only,
            append=args.append,
            replace=args.replace,
            with_workflow=args.with_workflow,
            force_workflow=args.force_workflow,
            force_workflow_paths=args.force_workflow_paths,
            tech_stack=args.tech_stack,
            test_cmd=args.test_cmd,
            allow_phases=args.allow_phases,
            mark_cloud=args.mark_cloud,
            allow_iteration=args.allow_iteration,
            assume_yes=bool(args.yes),
        )
    except BootstrapError as exc:
        return _log_and_exit(exc, message="Bootstrap configuration failed")

    needs_sdk = not config.sync_handover_only
    try:
        run_context = (
            managed_sdk_bridge(config.project_root)
            if needs_sdk
            else nullcontext()
        )
        with run_context:
            result = run_bootstrap(config)
    except SdkBridgeError as exc:
        return _log_and_exit(exc, message="Cursor SDK bridge startup failed")
    except ParseCancelled:
        return _exit_parse_cancelled()
    except BootstrapError as exc:
        return _log_and_exit(exc, message="Bootstrap pipeline failed")

    task_part = (
        f"task {result.task_id}"
        if result.task_id is not None
        else "empty queue (Task ID: 0)"
    )
    print(
        f"Bootstrap complete: synced {result.handover_path} for {task_part} "
        f"at {config.project_root}",
        file=sys.stderr,
    )
    if result.copied_templates:
        copied = ", ".join(result.copied_templates)
        print(f"Generated workflow files: {copied}", file=sys.stderr)
    print(
        "Next: Run `cyclopsctl doctor`, then `cyclopsctl run --cycles N`.",
        file=sys.stderr,
    )
    return 0


def _init_command(args: argparse.Namespace) -> int:
    from cyclopsctl.project_setup import (
        ProjectSetupError,
        format_ready_message,
        resolve_project_setup_config,
        run_project_setup,
    )
    from cyclopsctl.tasks.parse_prd import ParseCancelled

    try:
        config = resolve_project_setup_config(
            project_root=args.project_root,
            prd_path=args.from_prd if args.from_prd is not None else getattr(args, "prd", None),
            config_path=args.config,
            profile=args.profile,
            skip_templates=args.skip_templates,
            force_paths=args.force,
            force_all=args.force_all,
            dry_run=args.dry_run,
            refresh_workflow=args.refresh_workflow,
            attach=args.attach,
            assume_yes=args.yes,
            bootstrap_model=args.bootstrap_model,
            parse_model=args.parse_model,
            analyze_model=args.analyze_model,
            max_tasks=args.max_tasks,
            allow_phases=args.allow_phases,
            mark_cloud=args.mark_cloud,
            allow_iteration=args.allow_iteration,
        )
    except ProjectSetupError as exc:
        return _log_and_exit(exc, message="Init setup failed")

    try:
        _startup_load_env(project_root=config.project_root, no_env=args.no_env)
    except EnvLoadError as exc:
        return _log_and_exit(exc, message="Environment loading failed")

    try:
        run_context = (
            nullcontext()
            if config.dry_run
            else managed_sdk_bridge(config.project_root)
        )
        with run_context:
            result = run_project_setup(config)
    except SdkBridgeError as exc:
        return _log_and_exit(exc, message="Cursor SDK bridge startup failed")
    except ParseCancelled:
        return _exit_parse_cancelled()
    except ProjectSetupError as exc:
        return _log_and_exit(exc, message="Init setup failed")

    if result.dry_run:
        print("Dry run — would apply:", file=sys.stderr)
        for item in result.planned_paths:
            print(f"  {item}", file=sys.stderr)
        return 0

    if config.profile is not None:
        print(f"Applied profile: {config.profile}", file=sys.stderr)
    if result.repairs:
        print(f"Applied: {', '.join(result.repairs)}", file=sys.stderr)
    print(format_ready_message(result), file=sys.stderr)
    return 0


def _audit_print_plan(args: argparse.Namespace) -> None:
    """Print the planned audit scope without writing output."""
    from cyclopsctl.audit import print_plan

    print_plan(args)


def _audit_run_audit(args: argparse.Namespace, audit_config: object) -> int:
    """Run the audit pipeline."""
    from cyclopsctl.audit import AuditConfig, run_audit

    if not isinstance(audit_config, AuditConfig):
        raise TypeError("audit config must be AuditConfig")
    return run_audit(args, audit_config)


def _audit_command(args: argparse.Namespace) -> int:
    from dataclasses import replace

    from cyclopsctl.config import (
        ConfigError,
        discover_config_path,
        load_effective_config,
        parse_audit_config,
    )

    if args.max_slices is not None and args.max_slices <= 0:
        print(
            "cyclopsctl: error: --max-slices must be a positive integer",
            file=sys.stderr,
        )
        return 1

    interactive = sys.stdout.isatty()
    if not interactive and not args.yes and not args.dry_run:
        print("Re-run with --yes to run audit non-interactively.", file=sys.stderr)
        return 1

    if args.dry_run:
        _audit_print_plan(args)
        return 0

    if interactive and not args.yes:
        _audit_print_plan(args)
        try:
            answer = input("Run audit? [y/N] ").strip()
        except EOFError:
            answer = ""
        if answer.lower() not in ("y", "yes"):
            return 0

    project_root = resolve_project_root(args.project_root)
    config_path = discover_config_path(None, project_root)
    try:
        file_cfg = load_effective_config(config_path, profile=None)
        audit_config = parse_audit_config({}, file_cfg)
    except ConfigError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1

    if args.max_slices is not None:
        audit_config = replace(audit_config, max_slices=args.max_slices)

    return _audit_run_audit(args, audit_config)


_FACTORY_PARSER: argparse.ArgumentParser | None = None
_FACTORY_SUBPARSERS: dict[str, argparse.ArgumentParser] = {}


def _register_factory_cli(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register ``cyclopsctl factory`` listen and status subcommands."""
    global _FACTORY_PARSER
    factory_parser = subparsers.add_parser(
        "factory",
        help="GitHub factory listener (polls gh; no webhooks)",
    )
    factory_sub = factory_parser.add_subparsers(
        dest="factory_command",
        metavar="SUBCOMMAND",
        required=False,
    )
    _FACTORY_SUBPARSERS.clear()
    listen_parser = factory_sub.add_parser(
        "listen",
        help="Poll GitHub and update the local factory registry",
    )
    listen_parser.add_argument(
        "--project-root",
        type=Path,
        default=Path.cwd(),
        metavar="PATH",
        help="Project repository root (default: current directory)",
    )
    listen_parser.add_argument(
        "--once",
        action="store_true",
        help="Run one poll and exit",
    )
    listen_parser.add_argument(
        "--interval",
        type=int,
        metavar="SECONDS",
        help="Poll interval for this process; must be >= 60",
    )
    _FACTORY_SUBPARSERS["listen"] = listen_parser

    status_parser = factory_sub.add_parser(
        "status",
        help="Show factory registry status (read-only)",
    )
    status_parser.add_argument(
        "--project-root",
        type=Path,
        default=Path.cwd(),
        metavar="PATH",
        help="Project repository root (default: current directory)",
    )
    status_parser.add_argument(
        "--format",
        choices=("json", "plain"),
        default="plain",
        help="Output format (default: plain)",
    )
    _FACTORY_SUBPARSERS["status"] = status_parser
    _FACTORY_PARSER = factory_parser
    return factory_parser


def _factory_command(args: argparse.Namespace) -> int:
    """Dispatch ``cyclopsctl factory`` (import ``cyclopsctl.factory`` only here)."""
    import cyclopsctl.factory  # noqa: F401

    from datetime import datetime, timezone

    import time

    from cyclopsctl.factory.config import load_listen_config
    from cyclopsctl.factory.listen import (
        ListenerBusy,
        listen_loop,
        listen_once,
        status_factory,
        take_listener_lock,
        validate_cli_interval_seconds,
    )
    from cyclopsctl.state import release_lock

    if _FACTORY_PARSER is None:
        raise RuntimeError("factory parser not registered")
    commander = args.factory_command
    if commander is None:
        _FACTORY_PARSER.print_help()
        return 0

    if commander == "status":
        project_root = args.project_root.resolve()
        return status_factory(project_root, args.format)

    if commander != "listen":
        _FACTORY_PARSER.print_help()
        return 0

    project_root = args.project_root.resolve()
    interval_message = validate_cli_interval_seconds(getattr(args, "interval", None))
    if interval_message is not None:
        print(f"cyclopsctl: error: {interval_message}", file=sys.stderr)
        return 1

    def now_stamp() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if args.once:
        try:
            take_listener_lock(
                project_root,
                clock=time.time,
                sleep=time.sleep,
            )
            try:
                listen_once(project_root, now=now_stamp)
            finally:
                release_lock("listener", project_root)
        except ListenerBusy as exc:
            print(str(exc))
            return 1
        except KeyboardInterrupt:
            return INTERRUPT_EXIT_CODE
        except Exception as exc:
            print(str(exc))
            return 1
        return 0

    config = load_listen_config(project_root)
    interval_seconds = (
        args.interval if args.interval is not None else config.intervalSeconds
    )
    try:
        listen_loop(
            project_root,
            interval_seconds,
            now=now_stamp,
            gh=None,
            git=None,
            clock=time.time,
            sleep=time.sleep,
        )
    except ListenerBusy as exc:
        print(str(exc))
        return 1
    except KeyboardInterrupt:
        return INTERRUPT_EXIT_CODE
    return 0


_KNOWN_COMMANDS = frozenset(
    {
        "run",
        "launch",
        "doctor",
        "check",
        "status",
        "models",
        "bootstrap",
        "analyze-complexity",
        "init",
        "tasks",
        "memory",
        "phases",
        "iterate",
        "audit",
        "factory",
        "upgrade",
        "lean",
    }
)


def _normalize_argv(argv: list[str] | None) -> list[str] | None:
    """Default bare ``cyclopsctl`` invocations to ``cyclopsctl launch``."""
    if argv is None:
        return None
    if not argv:
        return ["launch"]
    if argv[0] in ("-h", "--help", "--version", "-V"):
        return argv
    if argv[0] not in _KNOWN_COMMANDS:
        return ["launch", *argv]
    return argv


def _read_desk_json_pid(desk_dir: Path) -> int | None:
    """Return the informational pid from ``desk.json`` when present."""
    import json

    path = desk_dir / "desk.json"
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid = data.get("pid")
    if isinstance(pid, int):
        return pid
    if isinstance(pid, str) and pid.isdigit():
        return int(pid)
    return None


def _confirm_start_desk_and_initialize() -> bool:
    """Ask before writing init files in a folder that has no cyclopsctl.toml."""
    try:
        answer = input(
            "Start the desk and initialize this folder without parsing a PRD? [y/N]: "
        )
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}


def _dispatch_bare_argv_desk(argv: list[str]) -> int | None:
    """On Windows, bare ``cyclopsctl`` opens the pipeline desk instead of ``launch``."""
    if argv:
        return None
    if sys.platform != "win32":
        return None

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("cyclopsctl desk requires a terminal", file=sys.stderr)
        return 2

    from cyclopsctl.desk import desk_dir_for, run_desk
    from cyclopsctl.desk_run import ensure_desk_running
    from cyclopsctl.tasks.lock import release_lock, try_lock

    project_root = resolve_project_root(None)
    if not (project_root / "cyclopsctl.toml").is_file():
        if not _confirm_start_desk_and_initialize():
            print("Desk not started.", file=sys.stderr)
            return 1
        from cyclopsctl.project_setup import (
            ProjectSetupError,
            scaffold_project_for_desk,
        )

        try:
            written = scaffold_project_for_desk(project_root)
        except ProjectSetupError as exc:
            print(f"cyclopsctl: {exc}", file=sys.stderr)
            return 1
        if written:
            print(f"Initialized: {', '.join(written)}", file=sys.stderr)

    desk_dir = desk_dir_for(project_root)
    anchor = desk_dir / "desk"
    if not try_lock(anchor):
        pid = _read_desk_json_pid(desk_dir)
        if pid is not None:
            print(f"desk running (pid {pid})")
        else:
            print("desk running")
        return 0
    release_lock(anchor)

    if ide_terminal_name() is not None:
        spawned: list[int] = []

        def _spawn_popen(*args: object, **kwargs: object) -> subprocess.Popen[object]:
            proc = subprocess.Popen(*args, **kwargs)  # type: ignore[arg-type]
            spawned.append(proc.pid)
            return proc

        ensure_desk_running(project_root, desk_dir, popen=_spawn_popen)
        if spawned:
            print(f"desk spawned (pid {spawned[0]})")
        return 0

    return run_desk(project_root)


def main(argv: list[str] | None = None) -> int:
    """Console script entrypoint."""
    if argv is None:
        argv = sys.argv[1:]
    bare_desk = _dispatch_bare_argv_desk(argv)
    exit_code = bare_desk if bare_desk is not None else _main(argv)
    # Inside a window ``launch`` opened for us the process exit would close it
    # and take the run summary along; hold it until the operator has read it.
    _pause_before_exit(exit_code)
    return exit_code


def _main(argv: list[str] | None) -> int:
    parser = _build_parser()
    args, exit_code = _parse_args(_normalize_argv(argv), parser)
    if args is None:
        return exit_code

    if args.command == "run":
        return _run_command(args, parser)

    if args.command == "launch":
        return _launch_command(args, parser)

    if args.command in ("doctor", "check"):
        return _doctor_command(args)

    if args.command == "status":
        return _status_command(args)

    if args.command == "models":
        return _models_command(args)

    if args.command == "bootstrap":
        return _bootstrap_command(args)

    if args.command == "analyze-complexity":
        return _analyze_complexity_command(args)

    if args.command == "init":
        return _init_command(args)

    if args.command == "tasks":
        from cyclopsctl.tasks.cli import run_tasks_command

        return run_tasks_command(args)

    if args.command == "memory":
        from cyclopsctl.memory_cli import run_memory_command

        return run_memory_command(args)

    if args.command == "phases":
        from cyclopsctl.phases_cli import run_phases_command

        return run_phases_command(args)

    if args.command == "iterate":
        from cyclopsctl.iteration_cli import run_iterate_command

        return run_iterate_command(args)

    if args.command == "audit":
        return _audit_command(args)

    if args.command == "factory":
        return _factory_command(args)

    if args.command == "upgrade":
        from cyclopsctl.upgrade_cli import run_upgrade_command

        return run_upgrade_command(args)

    if args.command == "lean":
        from cyclopsctl.lean_cli import run_lean_command

        return run_lean_command(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
