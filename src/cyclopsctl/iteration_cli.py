"""``cyclopsctl iterate`` operator commands."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cyclopsctl.config import resolve_project_root
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.iteration_objectives import (
    IterationObjective,
    Measurement,
    ObjectivesCorruptError,
    ObjectivesError,
    failure_streak,
    load_objective,
    plateau_streak,
    resolve_objectives_path,
    save_objective,
    total_cost,
)
from cyclopsctl.iteration_tree import best_ref, restore_winning_tree
from cyclopsctl.status import OperatorCommandRefused, refuse_operator_cli
from cyclopsctl.tasks.lock import task_store_lock
from cyclopsctl.tasks.store import (
    TaskStore,
    load_tag_tasks,
    resolve_tasks_json_path,
    save_tag_tasks,
)


class IterateOperatorError(Exception):
    """User-facing refusal or lookup failure for iterate operator commands."""


def add_iterate_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``cyclopsctl iterate``."""
    parser = subparsers.add_parser(
        "iterate",
        help="Iteration loop visibility and control",
    )
    iterate_sub = parser.add_subparsers(dest="iterate_command", required=True)

    status_parser = iterate_sub.add_parser(
        "status",
        help="Show iteration objective state (no API key required)",
    )
    status_parser.add_argument(
        "--tag",
        help="Task tag (default: current tag from native state.json)",
    )
    status_parser.add_argument(
        "--format",
        choices=("plain", "json"),
        default="plain",
        help="Output format",
    )
    status_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )

    stop_parser = iterate_sub.add_parser(
        "stop",
        help="Stop the iteration loop and restore the winning tree",
    )
    stop_parser.add_argument(
        "--tag",
        help="Task tag (default: current tag from native state.json)",
    )
    stop_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )
    stop_parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the confirmation prompt",
    )


def _resolve_tag(root: Path, tag: str | None) -> str:
    if tag is not None:
        return tag.strip()
    return TaskStore(root).current_tag()


def _winning_ref_sha(project_root: Path, tag: str) -> str | None:
    ref = best_ref(tag)
    if ref is None:
        return None
    try:
        proc = run_text(
            ["git", "-C", str(project_root), "rev-parse", "--verify", ref],
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    return text or None


def _latest_ok_measurement(measurements: list[Measurement]) -> Measurement | None:
    for measurement in reversed(measurements):
        if measurement.ok:
            return measurement
    return None


def _failed_constraint_names(constraints: dict[str, bool] | None) -> list[str]:
    if not constraints:
        return []
    return sorted(name for name, passed in constraints.items() if not passed)


def format_iterate_status_plain(
    *,
    tag: str,
    objective: IterationObjective,
    project_root: Path,
) -> str:
    """Human-readable iteration status."""
    lines = [
        f"Tag: {tag!r}",
        f"Measure: {objective.measure}",
        f"Direction: {objective.direction}",
        f"Status: {objective.status}",
        f"Reason: {objective.reason if objective.reason is not None else 'none'}",
        f"Measurements: {len(objective.measurements)}",
        f"Max attempts: {objective.max_attempts}",
        f"Plateau cap: {objective.plateau}",
        f"Max failures: {objective.max_failures}",
        f"Plateau streak: {plateau_streak(objective.measurements, objective.best)}",
        f"Failure streak: {failure_streak(objective.measurements)}",
    ]
    if objective.screen is not None:
        lines.append(f"Screen: {objective.screen}")
    if objective.confirm_runs > 1:
        lines.append(f"Confirm runs: {objective.confirm_runs}")
    if objective.min_delta > 0:
        lines.append(f"Min delta: {objective.min_delta}")
    if any(m.cost is not None for m in objective.measurements) or objective.max_cost is not None:
        lines.append(f"Total cost: {total_cost(objective.measurements)}")
    if objective.max_cost is not None:
        lines.append(f"Max cost: {objective.max_cost}")
    if objective.domain != "default":
        lines.append(f"Domain: {objective.domain}")
    if objective.protected_paths:
        count = len(objective.protected_paths)
        lines.append(f"Protected paths: {count} pattern(s)")
    if objective.preserve_paths:
        count = len(objective.preserve_paths)
        lines.append(f"Preserve paths: {count} pattern(s)")
    if objective.pivot_after is not None:
        lines.append(f"Pivot after: {objective.pivot_after}")
    if objective.check_timeout_seconds is not None:
        lines.append(f"Check timeout: {objective.check_timeout_seconds}s")
    if objective.screen_timeout_seconds is not None:
        lines.append(f"Screen timeout: {objective.screen_timeout_seconds}s")
    if objective.measurements and not objective.measurements[-1].ok:
        latest_fail = objective.measurements[-1]
        if latest_fail.failure_kind is not None:
            detail = latest_fail.failure_kind
            if latest_fail.timeout_seconds is not None:
                detail += f" ({latest_fail.timeout_seconds:g}s)"
            lines.append(f"Latest failure: {detail}")
    latest_ok = _latest_ok_measurement(objective.measurements)
    if latest_ok is not None and not latest_ok.valid:
        failed = _failed_constraint_names(latest_ok.constraints)
        lines.append(f"Latest validity: invalid ({', '.join(failed)})")
    if objective.best is not None:
        lines.append(f"Winning score: {objective.best.score}")
    else:
        lines.append("Winning score: none")
    ref_sha = _winning_ref_sha(project_root, tag)
    if ref_sha is not None:
        lines.append(f"Winning ref: {ref_sha}")
    return "\n".join(lines)


def run_iterate_status(args: argparse.Namespace) -> int:
    """Execute ``iterate status``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        tag = _resolve_tag(root, getattr(args, "tag", None))
    except Exception as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1

    path = resolve_objectives_path(root)
    try:
        objective = load_objective(path, tag)
    except ObjectivesCorruptError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    except ObjectivesError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1

    if objective is None:
        print(f"No iteration objective for tag {tag}.", file=sys.stderr)
        return 1

    if args.format == "json":
        json.dump(objective.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0

    print(format_iterate_status_plain(tag=tag, objective=objective, project_root=root))
    return 0


def _has_attempt(task: dict[str, Any]) -> bool:
    return task.get("attempt") is not None


def _defer_attempt_tasks(tasks: list[dict[str, Any]]) -> int:
    """Set pending/in-progress attempt tasks to ``deferred``; return count changed."""
    changed = 0
    for task in tasks:
        if not _has_attempt(task):
            continue
        status = task.get("status")
        if status in ("pending", "in-progress"):
            task["status"] = "deferred"
            changed += 1
    return changed


def _confirm_stop(
    *,
    assume_yes: bool,
    stdin_isatty: bool,
    stdout_isatty: bool,
    ask: Callable[[str], str] | None = None,
) -> bool:
    if assume_yes:
        return True
    if not (stdin_isatty and stdout_isatty):
        return False
    prompt = "Stop the iteration loop?"
    ask_fn = input if ask is None else ask
    raw = ask_fn(f"{prompt} [y/N]: ").strip().lower()
    return raw in ("y", "yes")


def stop_iteration_loop(
    project_root: Path,
    *,
    tag: str | None = None,
    assume_yes: bool = False,
    stdin_isatty: bool | None = None,
    stdout_isatty: bool | None = None,
    ask: Callable[[str], str] | None = None,
) -> tuple[str, int]:
    """Halt the iteration loop; return a status line and process exit code."""
    root = project_root.resolve()
    try:
        active_tag = _resolve_tag(root, tag)
    except Exception as exc:
        raise IterateOperatorError(str(exc)) from exc

    path = resolve_objectives_path(root)
    try:
        objective = load_objective(path, active_tag)
    except ObjectivesCorruptError as exc:
        raise IterateOperatorError(str(exc)) from exc
    except ObjectivesError as exc:
        raise IterateOperatorError(str(exc)) from exc

    if objective is None:
        raise IterateOperatorError(f"No iteration objective for tag {active_tag}.")

    if objective.status in ("done", "stopped"):
        return f"Iteration objective for tag {active_tag!r} is already {objective.status}.", 0

    try:
        refuse_operator_cli("iterate stop", root)
    except OperatorCommandRefused as exc:
        raise IterateOperatorError(str(exc)) from exc

    tty_in = sys.stdin.isatty() if stdin_isatty is None else stdin_isatty
    tty_out = sys.stdout.isatty() if stdout_isatty is None else stdout_isatty
    if not _confirm_stop(
        assume_yes=assume_yes,
        stdin_isatty=tty_in,
        stdout_isatty=tty_out,
        ask=ask,
    ):
        if tty_in and tty_out and not assume_yes:
            return "Iteration stop cancelled.", 1
        raise IterateOperatorError(
            "iterate stop requires --yes on a non-interactive terminal."
        )

    tasks_path = resolve_tasks_json_path(root)
    tree: str | None = None
    deferred = 0
    with task_store_lock(tasks_path):
        tasks = load_tag_tasks(tasks_path, tag=active_tag)
        deferred = _defer_attempt_tasks(tasks)
        save_tag_tasks(tasks_path, tasks, tag=active_tag, merge=True)

    objective.status = "stopped"
    objective.reason = "operator"
    if objective.best is not None:
        tree = objective.best.tree
    save_objective(path, active_tag, objective)

    restored = False
    if tree:
        restored = restore_winning_tree(root, tree=tree, became_best=False)

    parts = []
    if restored:
        parts.append("restored the winning project tree")
    if deferred:
        parts.append(f"deferred {deferred} attempt task(s)")
    parts.append("stopped the iteration loop")
    message = "; ".join(parts).capitalize() + "."
    return message, 0


def run_iterate_stop(args: argparse.Namespace) -> int:
    """Execute ``iterate stop``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        message, code = stop_iteration_loop(
            root,
            tag=getattr(args, "tag", None),
            assume_yes=bool(getattr(args, "yes", False)),
        )
    except IterateOperatorError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    print(message)
    return code


def run_iterate_command(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``cyclopsctl iterate`` subcommand."""
    command = getattr(args, "iterate_command", None)
    if command == "status":
        return run_iterate_status(args)
    if command == "stop":
        return run_iterate_stop(args)
    print("cyclopsctl: error: unknown iterate command", file=sys.stderr)
    return 2