"""``cyclopsctl memory`` command."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cyclopsctl.config import (
    discover_config_path,
    load_effective_config,
    parse_memory_config,
    resolve_project_root,
)
from cyclopsctl.memory import (
    MemoryStoreError,
    append_fact_detailed,
    facts_path,
    import_project_memory_if_absent,
    load_facts,
    select_facts_for_task,
)
from cyclopsctl.memory_migrate import migrate_ai_context_file, plan_ai_context_migration
from cyclopsctl.prompt import is_policy_form
from cyclopsctl.status import OperatorCommandRefused, refuse_operator_cli
from cyclopsctl.tasks.cli import TasksCliError, get_task_show_detail
from cyclopsctl.topics import load_all_topics, load_topic, resolve_topics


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
        "--supersedes",
        type=int,
        action="append",
        default=[],
        metavar="ID",
        help="Fact id this new fact replaces (repeatable)",
    )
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

    topics_parser = memory_sub.add_parser(
        "topics",
        help="List topic files or simulate topic selection for a task",
    )
    topics_parser.add_argument(
        "--task",
        type=int,
        default=None,
        metavar="N",
        help="Simulate topic selection for task N (does not write tasks.json)",
    )
    topics_parser.add_argument(
        "--tag",
        default=None,
        help="Task queue tag used to look up task N (with --task)",
    )
    topics_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )

    migrate_parser = memory_sub.add_parser(
        "migrate",
        help="Rewrite an old-form ai-context.md into policy form",
    )
    migrate_parser.add_argument(
        "--yes",
        action="store_true",
        help="Rewrite without an interactive confirmation",
    )
    migrate_parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project root (default: cwd)",
    )


def _topics_dir(project_root: Path) -> Path:
    return project_root / "ai-context" / "topics"


def _memory_config_for_root(project_root: Path):
    config_path = discover_config_path(None, project_root)
    file_cfg = load_effective_config(config_path, profile=None)
    return parse_memory_config({}, file_cfg)


def _print_all_topics(project_root: Path) -> int:
    topics_dir = _topics_dir(project_root)
    topics = load_all_topics(topics_dir)
    paths = sorted(topics_dir.glob("*.md")) if topics_dir.is_dir() else []
    for path, topic in zip(paths, topics, strict=True):
        if topic.error is not None:
            print(f"{path.name}: {topic.error}", file=sys.stderr)
            continue
        paths_csv = ", ".join(topic.paths)
        print(f"id: {topic.id}")
        print(f"description: {topic.description}")
        print(f"paths: {paths_csv}")
        print(f"char_count: {topic.char_count}")
        print()
    return 0


def _print_topics_for_task(project_root: Path, task_id: int, tag: str | None) -> int:
    try:
        detail = get_task_show_detail(project_root, str(task_id), tag=tag)
    except TasksCliError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    memory = _memory_config_for_root(project_root)
    topics_dir = _topics_dir(project_root)
    selected, dropped = resolve_topics(
        list(detail.paths or []),
        detail.title or "",
        detail.description or "",
        detail.details or "",
        topics_dir,
        memory.topics_per_task,
        memory.topic_max_chars,
        memory.topics_max_chars,
        task_id=str(task_id),
    )
    char_counts: list[int] = []
    for topic_id in selected:
        topic_path = topics_dir / f"{topic_id}.md"
        if topic_path.is_file():
            char_counts.append(load_topic(topic_path).char_count)
    chars_part = "+".join(str(n) for n in char_counts) or "0"
    ids_part = ",".join(selected)
    print(
        f"Attached topics task={task_id} ids={ids_part} chars={chars_part}"
    )
    if dropped:
        print(f"dropped: {','.join(dropped)}")
    return 0


def _terminal_available() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _confirm_migrate() -> bool:
    """Ask before rewriting. Default is no."""
    answer = input("Rewrite ai-context.md? [y/N] ").strip().lower()
    return answer in {"y", "yes"}


def run_memory_migrate(args: argparse.Namespace) -> int:
    """Rewrite old-form ``ai-context.md`` into policy form."""
    root = resolve_project_root(getattr(args, "project_root", None))
    path = root / "ai-context.md"
    if not path.is_file():
        print("cyclopsctl: error: ai-context.md not found", file=sys.stderr)
        return 1
    original = path.read_text(encoding="utf-8")
    if is_policy_form(original):
        print("Already in policy form.")
        return 0
    try:
        refuse_operator_cli("memory migrate", root)
    except OperatorCommandRefused as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    assume_yes = bool(getattr(args, "yes", False))
    if not assume_yes and not _terminal_available():
        print(
            "cyclopsctl: error: memory migrate requires --yes when there is no terminal.",
            file=sys.stderr,
        )
        return 1
    for line in plan_ai_context_migration(original):
        print(line)
    if not assume_yes and not _confirm_migrate():
        print("Migration cancelled.")
        return 1
    try:
        import_project_memory_if_absent(path, facts_path(root))
    except MemoryStoreError as exc:
        print(f"cyclopsctl: error: {exc}", file=sys.stderr)
        return 1
    migrate_ai_context_file(root, write_backup=False)
    print(f"Rewrote {path}")
    return 0


def run_memory_command(args: argparse.Namespace) -> int:
    """Execute ``memory add``, ``memory list``, ``memory topics``, or ``memory migrate``."""
    root = resolve_project_root(getattr(args, "project_root", None))
    if args.memory_command == "migrate":
        return run_memory_migrate(args)
    if args.memory_command == "topics":
        task_filter = getattr(args, "task", None)
        if task_filter is not None:
            return _print_topics_for_task(
                root,
                task_filter,
                getattr(args, "tag", None),
            )
        return _print_all_topics(root)
    path = facts_path(root)
    try:
        if args.memory_command == "add":
            supersede_ids = tuple(getattr(args, "supersedes", None) or ())
            if supersede_ids:
                known_ids = {fact.id for fact in load_facts(path)}
                unknown = [sid for sid in supersede_ids if sid not in known_ids]
                if unknown:
                    for sid in unknown:
                        print(
                            f"cyclopsctl: error: unknown fact id {sid} in --supersedes",
                            file=sys.stderr,
                        )
                    return 1
            fact, created = append_fact_detailed(
                path,
                text=args.text,
                tags=tuple(args.tag or ()),
                source_task=args.task_id,
                supersedes=supersede_ids,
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
