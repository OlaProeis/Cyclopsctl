"""``cyclopsctl upgrade`` command."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from cyclopsctl.config import resolve_project_root
from cyclopsctl.status import OperatorCommandRefused
from cyclopsctl.upgrade import (
    PROJECT_METADATA_REL,
    ProjectMetadataError,
    UpgradePlan,
    UpgradeResult,
    apply_project_upgrade,
    assess_project_upgrade,
)


def add_upgrade_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``cyclopsctl upgrade``."""
    parser = subparsers.add_parser(
        "upgrade",
        help="Assess and apply cyclopsctl project layout upgrades",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Print the upgrade plan without writing files",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Apply pending upgrades without an interactive prompt",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Plain text output without Rich formatting",
    )


def _stdin_is_tty(stdin: object) -> bool:
    isatty = getattr(stdin, "isatty", None)
    if not callable(isatty):
        return False
    return bool(isatty())


def _advisory_lines(plan: UpgradePlan) -> list[str]:
    lines: list[str] = []
    for advisory in plan.advisories:
        lines.append(f"Advisory ({advisory.kind}): {advisory.detail}")
        if advisory.remediation:
            lines.append(f"  {advisory.remediation}")
    return lines


def _layout_summary(plan: UpgradePlan) -> str:
    recorded = (
        f"v{plan.recorded_layout_version}"
        if plan.recorded_layout_version is not None
        else "unrecorded"
    )
    recorded_pkg = plan.recorded_cyclopsctl_version or "unrecorded"
    return (
        f"Layout {recorded} -> v{plan.current_layout_version}; "
        f"cyclopsctl {recorded_pkg} -> {plan.installed_cyclopsctl_version}"
    )


def _up_to_date_line(plan: UpgradePlan) -> str:
    layout = plan.recorded_layout_version
    if layout is None:
        layout = plan.current_layout_version
    return (
        f"Project is up to date (layout v{layout}, "
        f"cyclopsctl {plan.installed_cyclopsctl_version})."
    )


def _render_plain_block(lines: list[str], *, plain: bool, title: str) -> str:
    text = "\n".join(lines).rstrip() + "\n"
    if plain:
        return text
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, width=100, highlight=False)
    console.print(Panel(Text(text.rstrip("\n")), title=title, expand=False))
    return buffer.getvalue()


def _render_plan(plan: UpgradePlan, plain: bool) -> str:
    """Render a pending upgrade plan, including advisories."""
    lines = [_layout_summary(plan), f"Project root: {plan.project_root}"]
    if plan.pending:
        lines.append(f"Pending migrations ({len(plan.pending)}):")
        for migration in plan.pending:
            lines.append(f"- {migration.migration_id}: {migration.summary}")
            if migration.affected_paths:
                lines.append("  paths: " + ", ".join(migration.affected_paths))
            if migration.details:
                lines.append("  details: " + "; ".join(migration.details))
    else:
        lines.append("Pending migrations: project metadata stamp")
    advisory_lines = _advisory_lines(plan)
    if advisory_lines:
        lines.append("Advisories:")
        lines.extend(advisory_lines)
    if plain:
        return "\n".join(lines).rstrip() + "\n"

    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=True, width=100, highlight=False)
    table = Table(title="Project upgrade", show_header=True, header_style="bold")
    table.add_column("Migration")
    table.add_column("Summary")
    table.add_column("Paths")
    if plan.pending:
        for migration in plan.pending:
            table.add_row(
                migration.migration_id,
                migration.summary,
                "\n".join(migration.affected_paths),
            )
    else:
        table.add_row("(metadata)", "Stamp project.json", "")
    console.print(_layout_summary(plan))
    console.print(table)
    for line in advisory_lines:
        console.print(line)
    return buffer.getvalue()


def _render_result(result: UpgradeResult, plain: bool) -> str:
    """Render applied migrations, backups, and advisories."""
    if not result.applied and result.metadata_written:
        line = (
            f"Updated cyclopsctl version to {result.cyclopsctl_version_after} "
            f"(layout v{result.layout_version_after})."
        )
        return _render_plain_block([line], plain=plain, title="Upgrade")

    lines: list[str] = []
    for item in result.applied:
        lines.append(f"Applied {item.migration_id}")
        if item.changed_paths:
            lines.append("  changed: " + ", ".join(item.changed_paths))
        if item.backup_paths:
            lines.append("  backup: " + ", ".join(item.backup_paths))
        if item.skipped_paths:
            lines.append("  skipped: " + ", ".join(item.skipped_paths))
        for note in item.notes:
            lines.append(f"  {note}")
    if result.metadata_written:
        lines.append(
            f"Stamped layout v{result.layout_version_after}, "
            f"cyclopsctl {result.cyclopsctl_version_after}."
        )
    lines.extend(_advisory_lines(result.plan))
    return _render_plain_block(lines or ["Upgrade applied."], plain=plain, title="Upgrade")


def _print_text(text: str, stream: object) -> None:
    print(text, end="" if text.endswith("\n") else "\n", file=stream)


def run_upgrade_command(
    args: argparse.Namespace,
    *,
    stdin: object = sys.stdin,
    stdout: object = sys.stdout,
    stderr: object = sys.stderr,
) -> int:
    """Run ``cyclopsctl upgrade`` and return a process exit code."""
    project_root = resolve_project_root(getattr(args, "project_root", None))
    plain = bool(getattr(args, "plain", False))
    try:
        plan = assess_project_upgrade(project_root)
    except ProjectMetadataError as exc:
        print(
            f"cyclopsctl: error: {PROJECT_METADATA_REL.as_posix()}: {exc}",
            file=stderr,
        )
        return 1

    if not plan.initialized:
        print(
            f"No cyclopsctl project found at {project_root}. Run cyclopsctl init first.",
            file=stdout,
        )
        return 0

    if plan.newer_than_installed:
        print(
            f"Project uses cyclopsctl layout v{plan.recorded_layout_version}, "
            f"newer than installed cyclopsctl {plan.installed_cyclopsctl_version} "
            f"(layout v{plan.current_layout_version}). Upgrade cyclopsctl first.",
            file=stderr,
        )
        return 1

    if getattr(args, "check", False):
        if not plan.needs_upgrade:
            lines = [_up_to_date_line(plan), *_advisory_lines(plan)]
            _print_text("\n".join(lines) + "\n", stdout)
            return 0
        _print_text(_render_plan(plan, plain), stdout)
        return 2

    if not plan.needs_upgrade:
        if plan.recorded_cyclopsctl_version == plan.installed_cyclopsctl_version:
            lines = [_up_to_date_line(plan), *_advisory_lines(plan)]
            _print_text("\n".join(lines) + "\n", stdout)
            return 0
        try:
            result = apply_project_upgrade(project_root)
        except OperatorCommandRefused as exc:
            print(str(exc), file=stderr)
            return 1
        _print_text(_render_result(result, plain), stdout)
        return 0

    try:
        from cyclopsctl.status import refuse_operator_cli

        refuse_operator_cli("upgrade", project_root)
    except OperatorCommandRefused as exc:
        print(str(exc), file=stderr)
        return 1

    if not getattr(args, "yes", False) and not _stdin_is_tty(stdin):
        print(
            "cyclopsctl: error: upgrade requires --yes when there is no terminal.",
            file=stderr,
        )
        return 1

    if not getattr(args, "yes", False):
        count = len(plan.pending) if plan.pending else 1
        prompt = f"Apply {count} upgrade(s) to this project? [y/N] "
        stdout.write(prompt)
        flush = getattr(stdout, "flush", None)
        if callable(flush):
            flush()
        readline = getattr(stdin, "readline", None)
        answer = readline() if callable(readline) else ""
        if answer.strip().lower() not in {"y", "yes"}:
            print("Upgrade cancelled.", file=stdout)
            return 1

    try:
        result = apply_project_upgrade(project_root)
    except OperatorCommandRefused as exc:
        print(str(exc), file=stderr)
        return 1
    _print_text(_render_result(result, plain), stdout)
    return 0
