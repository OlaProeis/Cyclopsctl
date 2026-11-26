"""One-shot Cursor cloud SDK probe for commit SHA, idempotency, and empty repos.

Operator script (not part of cyclopsctl). Requires ``CURSOR_API_KEY`` in the
environment. Run targeted unit tests in ``tests/test_cloud_probe.py``; do not
network from pytest.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from cursor_sdk import Agent, CloudAgentOptions, CloudRepository, CursorAgentError

_TERMINAL_STATUSES = frozenset({"finished", "error", "cancelled", "expired"})
_SHA_RE = re.compile(r"\b([0-9a-fA-F]{40})\b")
_STARTING_REF_PROMPT = (
    "Run `git rev-parse HEAD` in the repository and reply with that commit hash only."
)

CreateFn = Callable[..., Any]
SendFn = Callable[[Any, str], Any]
GetRunFn = Callable[[str], Any]
CancelRunFn = Callable[..., None]
SleepFn = Callable[[float], None]
PrintFn = Callable[[str], None]


def _default_create(**kwargs: Any) -> Any:
    return Agent.create(**kwargs)


def _default_send(agent: Any, prompt: str) -> Any:
    return agent.send(prompt)


def _default_get_run(run_id: str) -> Any:
    return Agent.get_run(run_id)


def _default_cancel_run(
    run_id: str,
    *,
    agent_id: str | None = None,
    **_: Any,
) -> None:
    Agent.cancel_run(run_id, agent_id=agent_id)


def _run_status(run: Any) -> str:
    status = getattr(run, "status", None)
    if status is None and isinstance(run, Mapping):
        status = run.get("status")
    return str(status or "").lower()


def _run_result_text(run: Any) -> str:
    result = getattr(run, "result", None)
    if result is None and isinstance(run, Mapping):
        result = run.get("result")
    if result is None:
        return ""
    return str(result).strip()


def _run_id(run: Any) -> str:
    rid = getattr(run, "id", None)
    if rid is None and isinstance(run, Mapping):
        rid = run.get("id")
    if rid is None:
        raise ValueError("run object has no id")
    return str(rid)


def _agent_id(agent: Any) -> str:
    aid = getattr(agent, "agent_id", None)
    if aid is None and isinstance(agent, Mapping):
        aid = agent.get("agent_id")
    if aid is None:
        raise ValueError("agent object has no agent_id")
    return str(aid)


def extract_commit_sha(text: str, *, expected: str | None = None) -> str | None:
    """Return a 40-character git SHA found in ``text`` (first match)."""
    matches = _SHA_RE.findall(text)
    if not matches:
        return None
    if expected is not None:
        want = expected.lower()
        for match in matches:
            if match.lower() == want:
                return match.lower()
    return matches[0].lower()


def error_help_url(exc: BaseException) -> str | None:
    details = getattr(exc, "details", None)
    if isinstance(details, Mapping):
        url = details.get("help_url")
        if url:
            return str(url)
    url = getattr(exc, "help_url", None)
    return str(url) if url else None


def poll_run_to_terminal(
    run: Any,
    *,
    get_run: GetRunFn,
    cancel_run: CancelRunFn,
    poll_seconds: float,
    timeout_seconds: float,
    sleep: SleepFn,
    agent_id: str | None = None,
) -> tuple[Any, bool]:
    """Poll until a terminal status or ``timeout_seconds``; cancel if still running."""
    run_id = _run_id(run)
    deadline = time.monotonic() + timeout_seconds
    current = run
    cancelled = False
    while time.monotonic() < deadline:
        status = _run_status(current)
        if status in _TERMINAL_STATUSES:
            return current, cancelled
        sleep(poll_seconds)
        current = get_run(run_id)
    if _run_status(current) == "running":
        cancel_run(run_id, agent_id=agent_id)
        cancelled = True
        current = get_run(run_id)
    return current, cancelled


def _create_kwargs(
    *,
    model: str | None,
    api_key: str | None,
    cloud: CloudAgentOptions | Mapping[str, Any] | None,
    idempotency_key: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if model:
        kwargs["model"] = model
    if api_key:
        kwargs["api_key"] = api_key
    if cloud is not None:
        kwargs["cloud"] = cloud
    if idempotency_key is not None:
        kwargs["idempotency_key"] = idempotency_key
    if name is not None:
        kwargs["name"] = name
    return kwargs


def check_starting_ref_sha(
    *,
    repo_url: str,
    commit: str,
    model: str | None,
    api_key: str | None,
    create: CreateFn,
    send: SendFn,
    get_run: GetRunFn,
    cancel_run: CancelRunFn,
    poll_seconds: float,
    timeout_seconds: float,
    sleep: SleepFn,
    emit: PrintFn,
) -> bool:
    """Check (1): ``starting_ref`` as a full commit SHA."""
    label = "starting_ref commit SHA"
    want = commit.strip().lower()
    if len(want) != 40 or not all(c in "0123456789abcdef" for c in want):
        emit(f"CHECK 1 ({label}): FAIL — commit must be a 40-character SHA")
        return False

    cloud = CloudAgentOptions(
        repos=[CloudRepository(url=repo_url, starting_ref=commit.strip())],
        auto_create_pr=False,
        work_on_current_branch=False,
    )
    try:
        agent = create(
            **_create_kwargs(
                model=model,
                api_key=api_key,
                cloud=cloud,
                name="cyclopsctl cloud-probe starting_ref",
            )
        )
    except CursorAgentError as exc:
        emit(
            f"CHECK 1 ({label}): FAIL — Agent.create raised {type(exc).__name__}"
            f" request_id={getattr(exc, 'request_id', None)}"
        )
        return False
    except Exception as exc:
        emit(f"CHECK 1 ({label}): FAIL — Agent.create raised {type(exc).__name__}: {exc}")
        return False

    try:
        run = send(agent, _STARTING_REF_PROMPT)
        agent_id = _agent_id(agent)
        run, _ = poll_run_to_terminal(
            run,
            get_run=get_run,
            cancel_run=cancel_run,
            poll_seconds=poll_seconds,
            timeout_seconds=timeout_seconds,
            sleep=sleep,
            agent_id=agent_id,
        )
    except Exception as exc:
        emit(f"CHECK 1 ({label}): FAIL — run failed: {type(exc).__name__}: {exc}")
        return False

    status = _run_status(run)
    if status != "finished":
        emit(f"CHECK 1 ({label}): FAIL — run status={status!r}")
        return False

    text = _run_result_text(run)
    seen = extract_commit_sha(text, expected=want)
    if seen == want:
        emit(f"CHECK 1 ({label}): PASS")
        return True
    emit(f"CHECK 1 ({label}): FAIL — expected {want}, got {text!r}")
    return False


def check_idempotency_key(
    *,
    idempotency_key: str,
    repo_url: str,
    model: str | None,
    api_key: str | None,
    create: CreateFn,
    emit: PrintFn,
) -> bool:
    """Check (2): duplicate ``idempotency_key`` on ``Agent.create``."""
    label = "idempotency_key"
    cloud = CloudAgentOptions(
        repos=[CloudRepository(url=repo_url)],
        auto_create_pr=False,
        work_on_current_branch=False,
    )
    base = _create_kwargs(
        model=model,
        api_key=api_key,
        cloud=cloud,
        idempotency_key=idempotency_key,
        name="cyclopsctl cloud-probe idempotency",
    )

    try:
        first = create(**base)
        first_id = _agent_id(first)
    except Exception as exc:
        emit(f"CHECK 2 ({label}): FAIL — first create raised {type(exc).__name__}: {exc}")
        return False

    try:
        second = create(**base)
        second_id = _agent_id(second)
    except CursorAgentError as exc:
        rid = getattr(exc, "request_id", None)
        emit(
            f"CHECK 2 ({label}): PASS — second create raised {type(exc).__name__}"
            f" request_id={rid}"
        )
        return True
    except Exception as exc:
        rid = getattr(exc, "request_id", None)
        emit(
            f"CHECK 2 ({label}): FAIL — second create raised {type(exc).__name__}"
            f" request_id={rid}: {exc}"
        )
        return False

    if second_id == first_id:
        emit(f"CHECK 2 ({label}): PASS — second create returned same agent id {second_id}")
        return True

    emit(
        f"CHECK 2 ({label}): FAIL — second create returned new agent id "
        f"{second_id} (first was {first_id})"
    )
    return False


def check_empty_repos(
    *,
    model: str | None,
    api_key: str | None,
    create: CreateFn,
    emit: PrintFn,
) -> bool:
    """Check (3): ``repos=[]`` empty-machine agent create."""
    label = "empty repos"
    cloud = CloudAgentOptions(repos=[], auto_create_pr=False, work_on_current_branch=False)
    try:
        agent = create(
            **_create_kwargs(
                model=model,
                api_key=api_key,
                cloud=cloud,
                name="cyclopsctl cloud-probe empty_repos",
            )
        )
    except CursorAgentError as exc:
        help_url = error_help_url(exc)
        emit(
            f"CHECK 3 ({label}): FAIL — {type(exc).__name__}"
            f" help_url={help_url!r} request_id={getattr(exc, 'request_id', None)}"
        )
        return False
    except Exception as exc:
        help_url = error_help_url(exc)
        emit(f"CHECK 3 ({label}): FAIL — {type(exc).__name__}: {exc} help_url={help_url!r}")
        return False

    emit(f"CHECK 3 ({label}): PASS — agent id {_agent_id(agent)}")
    return True


def run_probe(
    *,
    repo_url: str,
    commit: str,
    idempotency_key: str,
    empty_machine: bool = False,
    model: str | None = None,
    poll_seconds: float = 5.0,
    timeout_seconds: float = 600.0,
    api_key: str | None = None,
    create: CreateFn | None = None,
    send: SendFn | None = None,
    get_run: GetRunFn | None = None,
    cancel_run: CancelRunFn | None = None,
    sleep: SleepFn | None = None,
    emit: PrintFn | None = None,
) -> tuple[bool, bool, bool | None]:
    """Run cloud SDK probes; return (check1_ok, check2_ok, check3_ok or None if skipped)."""
    create_fn = create or _default_create
    send_fn = send or _default_send
    get_run_fn = get_run or _default_get_run
    cancel_fn = cancel_run or _default_cancel_run
    sleep_fn = sleep or time.sleep
    emit_fn = emit or print

    key = api_key if api_key is not None else os.environ.get("CURSOR_API_KEY")
    if not key:
        emit_fn("ERROR: CURSOR_API_KEY is not set")
        return False, False, None

    ok1 = check_starting_ref_sha(
        repo_url=repo_url,
        commit=commit,
        model=model,
        api_key=key,
        create=create_fn,
        send=send_fn,
        get_run=get_run_fn,
        cancel_run=cancel_fn,
        poll_seconds=poll_seconds,
        timeout_seconds=timeout_seconds,
        sleep=sleep_fn,
        emit=emit_fn,
    )
    ok2 = check_idempotency_key(
        idempotency_key=idempotency_key,
        repo_url=repo_url,
        model=model,
        api_key=key,
        create=create_fn,
        emit=emit_fn,
    )
    ok3: bool | None = None
    if empty_machine:
        ok3 = check_empty_repos(model=model, api_key=key, create=create_fn, emit=emit_fn)
    else:
        emit_fn("CHECK 3 (empty repos): SKIP — pass --empty-machine to run")
    return ok1, ok2, ok3


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Probe Cursor cloud SDK assumptions.")
    parser.add_argument("--repo-url", required=True, help="HTTPS git remote for CloudRepository")
    parser.add_argument("--commit", required=True, help="Full 40-character commit SHA")
    parser.add_argument(
        "--empty-machine",
        action="store_true",
        help="Run check 3 (create agent with repos=[])",
    )
    parser.add_argument(
        "--idempotency-key",
        required=True,
        help="Key used for the duplicate Agent.create probe",
    )
    parser.add_argument("--model", default="", help="Optional model id (omit when blank)")
    parser.add_argument(
        "--poll-seconds",
        type=float,
        default=5.0,
        help="Seconds between Agent.get_run polls",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=600.0,
        help="Cancel runs still running after this many seconds",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    model = args.model.strip() or None
    ok1, ok2, ok3 = run_probe(
        repo_url=args.repo_url,
        commit=args.commit,
        idempotency_key=args.idempotency_key,
        empty_machine=bool(args.empty_machine),
        model=model,
        poll_seconds=float(args.poll_seconds),
        timeout_seconds=float(args.timeout_seconds),
    )
    results = [ok1, ok2]
    if ok3 is not None:
        results.append(ok3)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())