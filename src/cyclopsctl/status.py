"""Operator CLI helpers that mirror ``cyclopsctl status`` run liveness."""

from __future__ import annotations

from pathlib import Path

from cyclopsctl.phases.operator import AGENT_SESSION_ENV, agent_session_active
from cyclopsctl.state import (
    DEFAULT_STATE_FILE,
    RunStateStatus,
    process_is_alive,
    read_state,
)


class OperatorCommandRefused(Exception):
    """An operator command must not run in the current environment."""


def resolve_project_state_path(project_root: Path) -> Path:
    """Default ``.cyclopsctl/state.json`` for a project root."""
    return (project_root.resolve() / DEFAULT_STATE_FILE).resolve()


def cyclopsctl_run_active(
    project_root: Path,
    *,
    state_path: Path | None = None,
    is_alive=process_is_alive,
) -> bool:
    """True when ``cyclopsctl status`` would show an active ``running`` run.

    A stale ``running`` record whose ``pid`` is gone is treated as inactive so
    operators can intervene after a crash without waiting for the next launch.
    """
    path = state_path if state_path is not None else resolve_project_state_path(project_root)
    result = read_state(path)
    if result.kind != "ok" or result.state is None:
        return False
    state = result.state
    if state.status is not RunStateStatus.RUNNING:
        return False
    if state.pid is not None:
        return is_alive(state.pid)
    return True


def refuse_operator_cli(command: str, project_root: Path) -> None:
    """Refuse ``command`` during an agent session or an active orchestrator run."""
    if agent_session_active():
        raise OperatorCommandRefused(
            f"{command} is refused because {AGENT_SESSION_ENV}=1. "
            "Only an operator outside an agent session may run this command."
        )
    if cyclopsctl_run_active(project_root):
        raise OperatorCommandRefused(
            f"{command} is refused because a cyclopsctl run is in progress "
            f"(see {resolve_project_state_path(project_root)}). "
            "Wait for the run to finish before using this command."
        )


__all__ = [
    "OperatorCommandRefused",
    "cyclopsctl_run_active",
    "refuse_operator_cli",
    "resolve_project_state_path",
]