"""``cyclopsctl memory`` command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cyclopsctl.config import resolve_project_root
from cyclopsctl.memory import (
    MemoryStoreError,
    append_fact_detailed,
    facts_path,
    load_facts,
    select_facts_for_task,
)


def add_memory_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``cyclopsctl memory``."""
    parser = subparsers.add_parser(
        "memory",
        help="Append and list project memory facts",
    )
    memory_sub = parser.add_subparsers(dest="memory_command", required=True)

    add_parser = memory_sub.add_parser("add", help="Append one project fact")
    add_parser.add_argument("--text", required=True, help="Fact text")
    add_parser.add_argument(
        "--tag",
        action="append",
        default=[],
        help="Tag (repeatable). Use tag 'always' to inject the fact on every task",
    )
    add_parser.add_argument("--task-id", type=int, default=None, help="Source task id")
    add_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )

    list_parser = memory_sub.add_parser("list", help="List project facts")
    list_parser.add_argument(
        "--format",
        choices=("plain", "json"),
        default="plain",
        help="Output format",
    )
    list_parser.add_argument(
        "--task",
        type=int,
        default=None,
        metavar="N",
        help="Show only the facts the implementation prompt for task N would receive",
    )
    list_parser.add_argument(
        "--tag",
        default=None,
        help="Task queue tag used to look up task N (with --task)",
    )
    list_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )


def run_memory_command(args: argparse.Namespace) -> int:
    """Execute ``memory add`` or ``memory list``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    path = facts_path(root)
    try:
        if args.memory_command == "add":
            fact, created = append_fact_detailed(
                path,
                text=args.text,
                tags=tuple(args.tag or ()),
                source_task=args.task_id,
            )
            if created:
                print(f"added fact {fact.id}")
            else:
                print(f"fact {fact.id} already exists (duplicate text); nothing added")
            return 0
        if args.memory_command == "list":
            task_filter = getattr(args, "task", None)
            if task_filter is not None:
                from cyclopsctl.tasks.cli import get_task_show_detail

                facts = select_facts_for_task(
                    root,
                    task_id=task_filter,
                    tag=getattr(args, "tag", None),
                    show_task_fn=get_task_show_detail,
                )
            else:
                facts = load_facts(path)
            if args.format == "json":
                json.dump([fact.to_dict() for fact in facts], sys.stdout, indent=2)
                sys.stdout.write("\n")
            elif not facts:
                if task_filter is not None:
                    print(f"No project facts selected for task {task_filter}.")
                else:
                    print("No project facts.")
            else:
                for fact in facts:
                    tags = ", ".join(fact.tags) if fact.tags else "untagged"
                    source = f" task={fact.source_task}" if fact.source_task is not None else ""
                    print(f"{fact.id}. ({tags}){source} {fact.text}")
            return 0
    except MemoryStoreError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    print("cyclopsctl: error: unknown memory command", file=sys.stderr)
    return 2
