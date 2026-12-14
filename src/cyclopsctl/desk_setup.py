"""Windowless desk child: full tag bootstrap or tag-switch prepare."""

from __future__ import annotations

import argparse
import sys
import traceback
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from cyclopsctl.bootstrap import BootstrapConfig, sync_current_handover
from cyclopsctl.config import (
    DEFAULT_AI_CONTEXT,
    DEFAULT_COMPLEXITY_REPORT,
    DEFAULT_CURRENT_HANDOVER,
    TasksConfig,
    discover_config_path,
    load_config_file,
    parse_tasks_config,
)
from cyclopsctl.tasks.parse_prd import ParseCancelled
from cyclopsctl.project_setup import (
    NewTagPipelineConfig,
    NewTagPipelineState,
    run_new_tag_pipeline,
)
from cyclopsctl.tasks.backend import TaskBackend, TaskBackendConfig, get_task_backend
from cyclopsctl.tasks.store import TaskStore, tag_has_unscored_tasks


@dataclass(frozen=True)
class DeskSetupConfig:
    """Project paths and task bootstrap settings for desk setup."""

    project_root: Path
    current_handover: Path
    complexity_report: Path
    ai_context: Path
    tasks: TasksConfig
    bootstrap_model: str | None


def desk_setup_log_path(project_root: Path, row_id: str) -> Path:
    return (project_root / ".cyclopsctl" / "logs" / f"desk-setup-{row_id}.log").resolve()


def load_desk_setup_config(project_root: Path) -> DeskSetupConfig:
    root = project_root.resolve()
    config_path = discover_config_path(None, root)
    file_cfg: dict[str, Any] = load_config_file(config_path) if config_path is not None else {}
    tasks = parse_tasks_config({}, file_cfg, project_root=root)
    tasks_section = file_cfg.get("tasks")
    section = tasks_section if isinstance(tasks_section, dict) else {}
    bootstrap_raw = section.get("bootstrap_model")
    bootstrap_model = (
        str(bootstrap_raw).strip()
        if bootstrap_raw is not None and str(bootstrap_raw).strip()
        else None
    )
    return DeskSetupConfig(
        project_root=root,
        current_handover=(root / DEFAULT_CURRENT_HANDOVER).resolve(),
        complexity_report=(root / DEFAULT_COMPLEXITY_REPORT).resolve(),
        ai_context=(root / DEFAULT_AI_CONTEXT).resolve(),
        tasks=tasks,
        bootstrap_model=bootstrap_model,
    )


def get_tasks_for_tag(task_store: TaskStore, tag_name: str) -> list[dict[str, Any]]:
    return task_store.get_tasks_for_tag(tag_name)


def use_tag(backend: TaskBackend, project_root: Path, tag_name: str) -> None:
    backend.use_tag(project_root, tag_name)


def analyze_complexity(
    backend: TaskBackend,
    project_root: Path,
    tag_name: str,
    *,
    analyze_model: str,
) -> bool:
    return backend.analyze_complexity(
        project_root,
        tag=tag_name,
        skip_if_exists=False,
        analyze_model=analyze_model,
    )


def sync_handover(
    config: DeskSetupConfig,
    prd_path: Path,
    tag_name: str,
    *,
    backend: TaskBackend,
) -> None:
    bootstrap_cfg = BootstrapConfig(
        project_root=config.project_root,
        from_prd=prd_path.resolve(),
        current_handover=config.current_handover,
        complexity_report=config.complexity_report,
        ai_context=config.ai_context,
        tag=tag_name,
    )
    sync_current_handover(bootstrap_cfg, backend=backend)


def run_desk_setup(
    project_root: Path,
    prd_path: Path,
    tag_name: str,
    *,
    config: DeskSetupConfig | None = None,
    backend: TaskBackend | None = None,
    task_store: TaskStore | None = None,
) -> None:
    """Prepare a tag for a desk row: full bootstrap or tag switch."""
    resolved_config = config or load_desk_setup_config(project_root)
    root = resolved_config.project_root
    resolved_prd = prd_path if prd_path.is_absolute() else (root / prd_path)
    resolved_prd = resolved_prd.resolve()
    if not resolved_prd.is_file():
        raise FileNotFoundError(f"PRD file not found: {resolved_prd}")

    resolved_backend = backend or get_task_backend(
        TaskBackendConfig(task_backend=resolved_config.tasks.backend)
    )
    store = task_store or TaskStore(root, backend=resolved_config.tasks.backend)
    tasks = get_tasks_for_tag(store, tag_name)

    if not tasks:
        pipeline_config = NewTagPipelineConfig(
            current_handover=resolved_config.current_handover,
            complexity_report=resolved_config.complexity_report,
            ai_context=resolved_config.ai_context,
            parse_model=resolved_config.tasks.parse_model,
            analyze_model=resolved_config.tasks.analyze_model,
            backend=resolved_backend,
            stdin_is_tty=False,
            assume_yes=True,
        )
        state = NewTagPipelineState(create_tag=True)
        run_new_tag_pipeline(
            root,
            resolved_prd,
            tag_name,
            resolved_config.bootstrap_model,
            pipeline_config,
            state,
        )
        return

    use_tag(resolved_backend, root, tag_name)
    if tag_has_unscored_tasks(tasks):
        analyze_complexity(
            resolved_backend,
            root,
            tag_name,
            analyze_model=resolved_config.tasks.analyze_model,
        )
    sync_handover(
        resolved_config,
        resolved_prd,
        tag_name,
        backend=resolved_backend,
    )


@contextmanager
def redirect_stdio(log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file: TextIO = open(log_path, "a", encoding="utf-8", buffering=1)
    previous_out = sys.stdout
    previous_err = sys.stderr
    sys.stdout = log_file  # type: ignore[assignment]
    sys.stderr = log_file  # type: ignore[assignment]
    try:
        yield log_file
    finally:
        sys.stdout = previous_out
        sys.stderr = previous_err
        log_file.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare a task tag for the pipeline desk")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--prd", type=Path, required=True)
    parser.add_argument("--tag", type=str, required=True)
    parser.add_argument("--row-id", type=str, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    project_root = args.project_root.expanduser().resolve()
    log_path = desk_setup_log_path(project_root, args.row_id)

    from cyclopsctl.sdk_bridge import managed_sdk_bridge

    with redirect_stdio(log_path):
        try:
            # The SDK's own bridge launcher reads a Windows pipe with
            # os.get_blocking / a non-blocking os.read, which fails on
            # Python 3.11. Launch and bootstrap already start cyclopsctl's
            # bridge first. Desk setup has to do the same before parse.
            with managed_sdk_bridge(project_root):
                run_desk_setup(project_root, args.prd, args.tag.strip())
        except ParseCancelled:
            from cyclopsctl.tasks.parse_prd import PARSE_CANCELLED_USER_MESSAGE

            print(PARSE_CANCELLED_USER_MESSAGE, file=sys.stderr)
            return 1
        except Exception as exc:
            print(f"desk_setup failed: {exc}", file=sys.stderr)
            traceback.print_exc()
            return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - module entry
    raise SystemExit(main())