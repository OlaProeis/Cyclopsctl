"""Spike: two local agents on one SDK bridge (parallel PRD task 14).

Proves a single cyclopsctl process can create and run two local Cursor agents
through ``managed_sdk_bridge`` without starting a second bridge. Workdirs must
lie outside the main checkout so agent activity does not touch it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cursor_sdk import Agent, CursorAgentError, LocalAgentOptions, ModelSelection

from cyclopsctl.git_summary import (
    WorktreeFingerprint,
    capture_worktree_fingerprint,
    worktree_changed_since,
)
from cyclopsctl.runner import CreateAgentFn, SendFn, WaitFn, send_and_wait
from cyclopsctl.sdk_bridge import managed_sdk_bridge

logger = logging.getLogger(__name__)

SPIKE_ONE_LINE_PROMPT = 'Reply with exactly the word "ok".'

BridgeManager = Callable[..., AbstractContextManager[Any]]


class ParallelSpikeError(RuntimeError):
    """The two-agent bridge spike could not complete."""


class CannotHostSecondAgentError(ParallelSpikeError):
    """The shared bridge cannot host a second local agent."""


@dataclass(frozen=True)
class ParallelSpikeResult:
    """Outcome of a successful spike run."""

    agent_ids: tuple[str, str]
    cwd_a: Path
    cwd_b: Path


def _resolve_outside_checkout(path: Path, main_checkout: Path) -> Path:
    resolved = path.resolve()
    checkout = main_checkout.resolve()
    if resolved == checkout:
        raise ParallelSpikeError(
            f"spike workdir must not be the main checkout: {resolved}"
        )
    try:
        resolved.relative_to(checkout)
    except ValueError:
        return resolved
    raise ParallelSpikeError(
        f"spike workdir must be outside the main checkout: {resolved}"
    )


def _create_spike_agent(
    *,
    model: ModelSelection,
    cwd: Path,
    api_key: str | None,
    create_agent: CreateAgentFn | None,
) -> Agent:
    create_fn = create_agent or Agent.create
    kwargs: dict[str, Any] = {
        "model": model,
        "local": LocalAgentOptions(cwd=str(cwd)),
    }
    if api_key is not None:
        kwargs["api_key"] = api_key
    try:
        return create_fn(**kwargs)
    except CursorAgentError as exc:
        raise ParallelSpikeError(
            f"cannot create local agent for {cwd}: {exc}"
        ) from exc


def _assert_checkout_unchanged(
    main_checkout: Path,
    before: WorktreeFingerprint,
) -> None:
    changed = worktree_changed_since(main_checkout, before)
    if changed is True:
        raise ParallelSpikeError(
            "main checkout changed during the parallel agent spike"
        )
    if changed is None:
        logger.warning(
            "Could not verify main checkout unchanged (git unavailable); "
            "skipping fingerprint check"
        )


def run_parallel_agent_spike(
    main_checkout: Path,
    *,
    workdir_a: Path,
    workdir_b: Path,
    model: ModelSelection,
    api_key: str | None = None,
    prompt: str = SPIKE_ONE_LINE_PROMPT,
    create_agent: CreateAgentFn | None = None,
    send_fn: SendFn | None = None,
    wait_fn: WaitFn | None = None,
    bridge_manager: BridgeManager | None = None,
) -> ParallelSpikeResult:
    """Start two local agents on one bridge; cwd values are outside ``main_checkout``.

    Uses a single ``managed_sdk_bridge`` context. If the second ``Agent.create``
    fails, raises ``CannotHostSecondAgentError`` without attempting another bridge.
    """
    checkout = main_checkout.resolve()
    cwd_a = _resolve_outside_checkout(workdir_a, checkout)
    cwd_b = _resolve_outside_checkout(workdir_b, checkout)
    if cwd_a == cwd_b:
        raise ParallelSpikeError("spike workdirs must be two different paths")

    before = capture_worktree_fingerprint(checkout)
    manager = bridge_manager or managed_sdk_bridge
    agent_one: Agent | None = None
    agent_two: Agent | None = None

    try:
        with manager(checkout) as _bridge:
            agent_one = _create_spike_agent(
                model=model,
                cwd=cwd_a,
                api_key=api_key,
                create_agent=create_agent,
            )
            send_and_wait(
                agent_one,
                prompt,
                phase="parallel-spike-1",
                send_fn=send_fn,
                wait_fn=wait_fn,
            )

            create_fn = create_agent or Agent.create
            kwargs_two: dict[str, Any] = {
                "model": model,
                "local": LocalAgentOptions(cwd=str(cwd_b)),
            }
            if api_key is not None:
                kwargs_two["api_key"] = api_key
            try:
                agent_two = create_fn(**kwargs_two)
            except CursorAgentError as exc:
                raise CannotHostSecondAgentError(
                    f"cannot create second local agent for {cwd_b}: {exc}"
                ) from exc

            send_and_wait(
                agent_two,
                prompt,
                phase="parallel-spike-2",
                send_fn=send_fn,
                wait_fn=wait_fn,
            )
    finally:
        for agent in (agent_two, agent_one):
            if agent is None:
                continue
            close = getattr(agent, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.debug("agent close failed during spike cleanup", exc_info=True)

    assert agent_one is not None and agent_two is not None
    _assert_checkout_unchanged(checkout, before)
    return ParallelSpikeResult(
        agent_ids=(agent_one.agent_id, agent_two.agent_id),
        cwd_a=cwd_a,
        cwd_b=cwd_b,
    )


def run_parallel_agent_spike_from_env(
    main_checkout: Path,
    *,
    workdir_a: Path,
    workdir_b: Path,
    model_id: str = "composer-2.5",
    **kwargs: Any,
) -> ParallelSpikeResult:
    """Convenience wrapper for manual verification (loads API key from env)."""
    import os

    from cyclopsctl.env import load_project_env

    load_project_env(main_checkout)
    api_key = os.environ.get("CURSOR_API_KEY")
    return run_parallel_agent_spike(
        main_checkout,
        workdir_a=workdir_a,
        workdir_b=workdir_b,
        model=ModelSelection(id=model_id),
        api_key=api_key,
        **kwargs,
    )


def _default_manual_workdirs(main_checkout: Path) -> tuple[Path, Path]:
    parent = main_checkout.resolve().parent
    a = parent / ".cyclopsctl-parallel-spike-a"
    b = parent / ".cyclopsctl-parallel-spike-b"
    a.mkdir(parents=True, exist_ok=True)
    b.mkdir(parents=True, exist_ok=True)
    return a, b


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for human manual verification of the spike."""
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        description="Run the two-agent-on-one-bridge spike (task 14)."
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=Path.cwd(),
        help="Main git checkout (unchanged by the spike)",
    )
    parser.add_argument("--workdir-a", type=Path, default=None)
    parser.add_argument("--workdir-b", type=Path, default=None)
    parser.add_argument("--model", default="composer-2.5")
    args = parser.parse_args(argv)

    root = args.project_root.resolve()
    if args.workdir_a is None or args.workdir_b is None:
        work_a, work_b = _default_manual_workdirs(root)
    else:
        work_a, work_b = args.workdir_a, args.workdir_b

    try:
        result = run_parallel_agent_spike_from_env(
            root,
            workdir_a=work_a,
            workdir_b=work_b,
            model_id=args.model,
        )
    except ParallelSpikeError as exc:
        print(f"parallel spike failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"parallel spike ok: agents={result.agent_ids[0]}, {result.agent_ids[1]} "
        f"cwd_a={result.cwd_a} cwd_b={result.cwd_b}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())