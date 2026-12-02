"""``cyclopsctl iterate`` operator commands."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from cyclopsctl.config import resolve_project_root
from cyclopsctl.iteration_objectives import (
    IterationObjective,
    ObjectivesCorruptError,
    ObjectivesError,
    failure_streak,
    load_objective,
    plateau_streak,
    resolve_objectives_path,
)
from cyclopsctl.iteration_tree import best_ref
from cyclopsctl.tasks.store import TaskStore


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


def _resolve_tag(root: Path, tag: str | None) -> str:
    if tag is not None:
        return tag.strip()
    return TaskStore(root).current_tag()


def _winning_ref_sha(project_root: Path, tag: str) -> str | None:
    ref = best_ref(tag)
    if ref is None:
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "--verify", ref],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    return text or None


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


def run_iterate_command(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``cyclopsctl iterate`` subcommand."""
    command = getattr(args, "iterate_command", None)
    if command == "status":
        return run_iterate_status(args)
    print("cyclopsctl: error: unknown iterate command", file=sys.stderr)
    return 2