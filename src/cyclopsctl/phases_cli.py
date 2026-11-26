"""``cyclopsctl phases`` operator commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cyclopsctl.config import resolve_project_root
from cyclopsctl.phases.operator import PhasesOperatorError, decide_gate, reopen_gate
from cyclopsctl.phases.status_report import (
    PhasesStatusError,
    build_phases_status_report,
    format_phases_status_plain,
)


def add_phases_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``cyclopsctl phases``."""
    parser = subparsers.add_parser(
        "phases",
        help="Phase gates and operator visibility",
    )
    phases_sub = parser.add_subparsers(dest="phases_command", required=True)

    status_parser = phases_sub.add_parser(
        "status",
        help="Show phase order, gates, counters, and validation issues",
    )
    status_parser.add_argument(
        "--tag",
        help="Task tag (default: current tag from native state.json)",
    )
    status_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of plain text",
    )
    status_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )
    status_parser.set_defaults(phases_handler=run_phases_status)

    decide_parser = phases_sub.add_parser(
        "decide",
        help="Pass or fail a waiting gate",
    )
    decide_parser.add_argument("--id", required=True, help="Gate id (for example G0)")
    decide_parser.add_argument(
        "--decision",
        required=True,
        choices=("continue", "stop"),
        help="continue passes the gate; stop fails it and applies the brake",
    )
    decide_parser.add_argument(
        "--note",
        default=None,
        help="Operator note stored for a later gate replan",
    )
    decide_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )
    decide_parser.set_defaults(phases_handler=run_phases_decide)

    reopen_parser = phases_sub.add_parser(
        "reopen",
        help="Reopen a failed or waiting gate and restore its deferred tasks",
    )
    reopen_parser.add_argument("--id", required=True, help="Gate id (for example G0)")
    reopen_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )
    reopen_parser.set_defaults(phases_handler=run_phases_reopen)


def run_phases_status(args: argparse.Namespace) -> int:
    """Execute ``phases status``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        report = build_phases_status_report(root, tag=getattr(args, "tag", None))
    except PhasesStatusError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        json.dump(report.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        print(format_phases_status_plain(report))
    return 0


def run_phases_decide(args: argparse.Namespace) -> int:
    """Execute ``phases decide``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        result = decide_gate(
            root,
            gate_id=args.id,
            decision=args.decision,
            note=getattr(args, "note", None),
        )
    except PhasesOperatorError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    print(result.message)
    return 0


def run_phases_reopen(args: argparse.Namespace) -> int:
    """Execute ``phases reopen``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    try:
        result = reopen_gate(root, gate_id=args.id)
    except PhasesOperatorError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    print(result.message)
    return 0


def run_phases_command(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``cyclopsctl phases`` subcommand."""
    handler = getattr(args, "phases_handler", None)
    if handler is None:
        print("cyclopsctl: error: missing phases subcommand", file=sys.stderr)
        return 2
    return int(handler(args))