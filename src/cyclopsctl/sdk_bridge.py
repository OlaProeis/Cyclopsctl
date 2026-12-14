"""Windows-safe Cursor SDK bridge bootstrap.

``cursor-sdk`` auto-launches a local bridge on first use. On Windows the
discovery reader in ``cursor_sdk._bridge`` fails when polling pipe stderr
via ``selectors`` (``WinError 10038``). When ``CURSOR_SDK_BRIDGE_URL`` is
unset on Windows, start the bridge ourselves with a blocking ``readline``
discovery path and point the SDK at it via env vars.
"""

from __future__ import annotations

import atexit
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cyclopsctl.budget import BudgetConfig
from cyclopsctl.runner import (
    INSTANT_FAILURE_BACKOFF_SECONDS,
    ActivityCallback,
    PlanUpdateCallback,
    StopRequestedFn,
)
from cyclopsctl.session import CycleSession

logger = logging.getLogger(__name__)

# Managed bridges that have not yet been closed. Used by the atexit safety net
# so the bridge subprocess is terminated even if a code path exits without
# unwinding the ``managed_sdk_bridge`` context manager's ``finally``.
_ACTIVE_BRIDGES: list[ManagedBridge] = []

_BRIDGE_URL_ENV = "CURSOR_SDK_BRIDGE_URL"
_BRIDGE_TOKEN_ENV = "CURSOR_SDK_BRIDGE_TOKEN"
_BRIDGE_AUTH_TOKEN_ENV = "CURSOR_SDK_BRIDGE_AUTH_TOKEN"
_DEFAULT_DISCOVERY_TIMEOUT = 30.0

# Read timeout for bridge RPCs (`WaitLiveRun`, activity stream). The cursor-sdk
# defaults (60s unary / 600s stream) are far too short for long agent runs such
# as soak tests or full acceptance suites, which makes `run.wait()` fail with
# `Bridge request timed out: ReadTimeout`. Default to one hour; override with
# `CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS` (set `0` / `none` to disable entirely).
_BRIDGE_TIMEOUT_ENV = "CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS"
DEFAULT_BRIDGE_TIMEOUT_SECONDS = 3600.0

InstallClientFn = Callable[..., Any]

# Optional hard memory ceiling (bytes) applied to the bridge process tree via a
# Windows Job Object. Set by the CLI from ``[resources] max_memory_gb`` before
# ``managed_sdk_bridge`` runs; ``None`` means env caps only.
_BRIDGE_MAX_MEMORY_BYTES: int | None = None
_BRIDGE_MAX_PROCESS_MEMORY_BYTES: int | None = None

# Optional file that receives every bridge stderr line (discovery, agent
# process errors, node crashes). Set by the CLI; ``None`` = debug logger only.
_BRIDGE_LOG_PATH: Path | None = None


def configure_bridge_memory_cap(
    max_memory_bytes: int | None,
    *,
    max_process_memory_bytes: int | None = None,
) -> None:
    """Set (or clear) the job-object memory ceilings for bridges launched later."""
    global _BRIDGE_MAX_MEMORY_BYTES, _BRIDGE_MAX_PROCESS_MEMORY_BYTES
    _BRIDGE_MAX_MEMORY_BYTES = (
        int(max_memory_bytes) if max_memory_bytes and max_memory_bytes > 0 else None
    )
    _BRIDGE_MAX_PROCESS_MEMORY_BYTES = (
        int(max_process_memory_bytes)
        if _BRIDGE_MAX_MEMORY_BYTES is not None
        and max_process_memory_bytes
        and max_process_memory_bytes > 0
        else None
    )


def bridge_memory_cap_bytes() -> int | None:
    return _BRIDGE_MAX_MEMORY_BYTES


def configure_bridge_log_path(path: Path | None) -> None:
    """Tee bridge stderr into ``path`` (appended) for post-mortem diagnosis."""
    global _BRIDGE_LOG_PATH
    _BRIDGE_LOG_PATH = path


def bridge_log_path() -> Path | None:
    return _BRIDGE_LOG_PATH


def _append_bridge_log(line: str) -> None:
    path = _BRIDGE_LOG_PATH
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {line}\n")
    except OSError:
        logger.debug("Could not append to bridge log %s", path, exc_info=True)


# Lower bound for the bridge RPC timeout derived from the run budget. A single
# ``run.wait()`` must be allowed to outlast the longest phase deadline, or the
# bridge ``ReadTimeout`` fires first and is classified as a transient failure
# (fresh-agent retry that redoes the work). Set by the CLI before the bridge
# starts; ``None`` means no budget-derived floor.
_BRIDGE_TIMEOUT_FLOOR_SECONDS: float | None = None
# Slack added on top of the longest phase deadline so the watchdog cancels
# before the transport gives up.
BRIDGE_TIMEOUT_BUDGET_MARGIN_SECONDS = 15 * 60.0


def create_local_agent(
    *,
    model: Any,
    project_root: Path,
    api_key: str | None = None,
    create_agent: Any | None = None,
    setting_sources: list[str] | None = None,
    tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
) -> Any:
    """Create a fresh local Cursor agent scoped to ``project_root``."""
    from cursor_sdk import Agent, CursorAgentError, LocalAgentOptions

    from cyclopsctl.runner import (
        STARTUP_EXIT_CODE,
        AgentRunError,
        CreateAgentFn,
        RunFailureKind,
        apply_agent_tool_create_kwargs,
    )

    create_fn: CreateAgentFn = create_agent or Agent.create
    local_kwargs: dict[str, Any] = {"cwd": str(project_root)}
    if setting_sources is not None:
        local_kwargs["setting_sources"] = setting_sources
    kwargs: dict[str, Any] = {
        "model": model,
        "local": LocalAgentOptions(**local_kwargs),
    }
    if api_key is not None:
        kwargs["api_key"] = api_key
    apply_agent_tool_create_kwargs(
        kwargs, tools=tools, disallowed_tools=disallowed_tools
    )

    try:
        agent = create_fn(**kwargs)
    except CursorAgentError as exc:
        raise AgentRunError(
            f"Agent startup failed: {exc}",
            kind=RunFailureKind.STARTUP,
            exit_code=STARTUP_EXIT_CODE,
            phase="startup",
            cause=exc,
        ) from exc

    logger.info("Created agent %s for %s", agent.agent_id, project_root)
    return agent


def configure_bridge_timeout_floor(seconds: float | None) -> None:
    """Set (or clear) the minimum bridge RPC timeout for clients installed later."""
    global _BRIDGE_TIMEOUT_FLOOR_SECONDS
    _BRIDGE_TIMEOUT_FLOOR_SECONDS = (
        float(seconds) if seconds is not None and seconds > 0 else None
    )


def bridge_timeout_floor_seconds() -> float | None:
    return _BRIDGE_TIMEOUT_FLOOR_SECONDS


def ensure_bridge_timeout_covers(
    seconds: float,
    *,
    margin_seconds: float = BRIDGE_TIMEOUT_BUDGET_MARGIN_SECONDS,
) -> None:
    """Raise the RPC floor so one ``wait`` can outlast ``seconds`` plus margin.

    No-op when the default client timeout or an already installed floor is
    already long enough. Clients created after this call pick up the new floor.
    """
    if seconds <= 0:
        return
    needed = float(seconds) + margin_seconds
    current = _BRIDGE_TIMEOUT_FLOOR_SECONDS or 0.0
    if needed > max(current, DEFAULT_BRIDGE_TIMEOUT_SECONDS):
        configure_bridge_timeout_floor(needed)


def bridge_timeout_floor_from_budget(
    phase_timeouts_minutes: tuple[int | None, ...],
    *,
    margin_seconds: float = BRIDGE_TIMEOUT_BUDGET_MARGIN_SECONDS,
) -> float | None:
    """Timeout floor covering the longest enabled phase deadline plus margin.

    Returns ``None`` when no phase has a deadline: with unbounded phases the
    transport timeout cannot be derived and the operator must set
    ``CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS`` (or ``0`` to disable) explicitly.
    """
    enabled = [minutes for minutes in phase_timeouts_minutes if minutes is not None]
    if not enabled:
        return None
    return max(enabled) * 60.0 + margin_seconds


def resolve_bridge_client_timeout(
    *, env: dict[str, str] | None = None
) -> float | None:
    """Resolve the bridge RPC timeout; ``None`` disables timeouts.

    Precedence: explicit ``CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS`` wins (including
    ``0`` to disable). Otherwise the default is the larger of
    ``DEFAULT_BRIDGE_TIMEOUT_SECONDS`` and the budget-derived floor installed
    with ``configure_bridge_timeout_floor``.
    """
    source = env if env is not None else os.environ
    raw = source.get(_BRIDGE_TIMEOUT_ENV, "").strip()
    if not raw:
        floor = _BRIDGE_TIMEOUT_FLOOR_SECONDS
        if floor is not None and floor > DEFAULT_BRIDGE_TIMEOUT_SECONDS:
            return floor
        return DEFAULT_BRIDGE_TIMEOUT_SECONDS
    if raw.lower() in {"0", "none", "off", "disabled", "disable"}:
        return None
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "Invalid %s=%r; using default %.0fs",
            _BRIDGE_TIMEOUT_ENV,
            raw,
            DEFAULT_BRIDGE_TIMEOUT_SECONDS,
        )
        return DEFAULT_BRIDGE_TIMEOUT_SECONDS
    return value if value > 0 else None


class SdkBridgeError(RuntimeError):
    """Failed to start or connect to the local ``cursor-sdk-bridge`` process."""


@dataclass(eq=False)
class ManagedBridge:
    """A bridge subprocess started by the cyclopsctl (Windows bootstrap)."""

    process: subprocess.Popen[str]
    url: str
    auth_token: str
    client: Any = None
    # Windows job object holding the bridge tree (None when not applied).
    job: Any = field(default=None, repr=False)
    _closed: bool = field(default=False, repr=False)

    def is_alive(self) -> bool:
        """Whether the bridge subprocess is still running."""
        return not self._closed and self.process.poll() is None

    def close(self) -> None:
        """Shut down the bridge and clear SDK env overrides (idempotent)."""
        if self._closed:
            return
        self._closed = True
        _unregister_active_bridge(self)
        try:
            from cursor_sdk._connect import post_bridge_shutdown

            post_bridge_shutdown(self.url, self.auth_token, grace_seconds=0)
        except KeyboardInterrupt:
            # A second Ctrl+C while we are already shutting down means "hurry
            # up", not "print a traceback": skip the graceful RPC and kill.
            logger.debug("Graceful bridge shutdown interrupted; killing the bridge tree")
        except Exception:
            logger.debug("Graceful bridge shutdown failed", exc_info=True)
        _terminate_process(self.process)
        if self.job is not None:
            # KILL_ON_JOB_CLOSE: releasing the handle reaps any survivor in the
            # tree that ``taskkill /T`` missed (orphans of an exited shell).
            try:
                self.job.close()
            except Exception:
                logger.debug("Closing bridge job object failed", exc_info=True)
        os.environ.pop(_BRIDGE_URL_ENV, None)
        os.environ.pop(_BRIDGE_TOKEN_ENV, None)
        os.environ.pop(_BRIDGE_AUTH_TOKEN_ENV, None)
        try:
            from cursor_sdk._client import close_default_client

            close_default_client()
        except Exception:
            logger.debug("Failed to reset cursor-sdk default client", exc_info=True)


def _register_active_bridge(bridge: ManagedBridge) -> None:
    _ACTIVE_BRIDGES.append(bridge)


def active_managed_bridge() -> ManagedBridge | None:
    """The most recently launched managed bridge that is still open, if any."""
    return _ACTIVE_BRIDGES[-1] if _ACTIVE_BRIDGES else None


def recover_managed_bridge(workspace: Path) -> ManagedBridge | None:
    """Replace a dead/unreachable managed bridge with a fresh one.

    The bridge runs as a plain ``node.exe`` process; an orchestrated agent
    that kills node processes (e.g. ``taskkill /F /IM node.exe`` while
    freeing a dev-server port) takes the bridge down with it, and every
    later RPC fails with connection-refused. Closing the old handle and
    relaunching re-points the SDK env vars and default client at the new
    endpoint, so the next cycle attempt gets a working bridge.

    Returns the new bridge, or ``None`` when there is no managed bridge to
    recover (non-Windows, or an externally supplied bridge endpoint).
    """
    bridge = active_managed_bridge()
    if bridge is None:
        return None
    logger.warning(
        "Recovering cursor-sdk-bridge (old pid=%s, alive=%s)",
        bridge.process.pid,
        bridge.is_alive(),
    )
    bridge.close()
    return launch_bridge_for_windows(workspace)


def _unregister_active_bridge(bridge: ManagedBridge) -> None:
    try:
        _ACTIVE_BRIDGES.remove(bridge)
    except ValueError:
        pass


@atexit.register
def _close_active_bridges_atexit() -> None:
    """Safety net: close any bridge still open at interpreter exit.

    Normal runs close the bridge through the ``managed_sdk_bridge`` context
    manager. This handler only matters when an exit path skips that ``finally``
    (e.g. an unexpected ``sys.exit`` during Rich teardown), so the bridge
    subprocess and its child node/npm/test processes do not orphan.
    """
    for bridge in list(_ACTIVE_BRIDGES):
        try:
            bridge.close()
        except Exception:
            logger.debug("atexit bridge cleanup failed", exc_info=True)


def install_env_fallback_default_client(*, url: str, auth_token: str) -> Any:
    """Install an SDK default client that allows ``CURSOR_API_KEY`` fallback.

    The cursor-sdk treats a bridge supplied through env vars as
    *caller-supplied* and constructs its default client with
    ``allow_api_key_env_fallback=False``. That makes run-scoped RPCs
    (``WaitLiveRun`` / ``ObserveRun`` / ``CancelRun``) — which never carry an
    explicit ``apiKey`` — fail with ``missing_api_key``.

    We only launch the bridge ourselves to work around a Windows bridge
    discovery bug, so we re-create the same trust model the SDK uses for a
    bridge it launched itself: env-var fallback enabled. The client is
    installed as the SDK default so every entry point (``Agent.create`` and the
    run handle it returns) uses it.
    """
    from cursor_sdk import Client
    from cursor_sdk import _client as sdk_client

    timeout = resolve_bridge_client_timeout()
    client = Client(
        base_url=url,
        auth_token=auth_token,
        allow_api_key_env_fallback=True,
        timeout=timeout,
    )
    with sdk_client._DEFAULT_CLIENT_LOCK:
        sdk_client._DEFAULT_CLIENT = client
    logger.info(
        "Installed env-fallback cursor-sdk default client for %s (timeout=%s)",
        url,
        "disabled" if timeout is None else f"{timeout:.0f}s",
    )
    return client


def bridge_env_names() -> tuple[str, ...]:
    """Environment variables that point the SDK at a bridge endpoint."""
    return (_BRIDGE_URL_ENV, _BRIDGE_TOKEN_ENV, _BRIDGE_AUTH_TOKEN_ENV)


def bridge_env_configured() -> bool:
    """Return True when the SDK can attach to an existing bridge endpoint."""
    url = os.environ.get(_BRIDGE_URL_ENV, "").strip()
    token = (
        os.environ.get(_BRIDGE_TOKEN_ENV, "").strip()
        or os.environ.get(_BRIDGE_AUTH_TOKEN_ENV, "").strip()
    )
    return bool(url and token)


def needs_windows_bridge_bootstrap() -> bool:
    """True when cyclopsctl should launch the bridge instead of cursor-sdk."""
    return sys.platform == "win32" and not bridge_env_configured()


def _configure_bridge_env(*, url: str, auth_token: str) -> None:
    os.environ[_BRIDGE_URL_ENV] = url
    os.environ[_BRIDGE_TOKEN_ENV] = auth_token


def launch_bridge_for_windows(
    workspace: Path,
    *,
    timeout: float = _DEFAULT_DISCOVERY_TIMEOUT,
    resolve_bridge_path: Callable[[], str] | None = None,
    popen: type[subprocess.Popen[str]] | None = None,
    install_client: InstallClientFn | None = None,
) -> ManagedBridge:
    """
    Start ``cursor-sdk-bridge`` and configure env vars for the Python SDK.

    Uses blocking ``readline`` on stderr, which works with Windows pipes.
    """
    install = install_client or install_env_fallback_default_client
    from cursor_sdk._bridge import BridgeEndpoint, parse_discovery_line
    from cursor_sdk._vendor import resolve_bridge_path as default_resolve

    resolve = resolve_bridge_path or default_resolve
    popen_cls = popen or subprocess.Popen

    argv = [resolve(), "--workspace", str(workspace.resolve())]
    process = popen_cls(
        argv,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **bridge_spawn_kwargs(),
    )
    if process.stderr is None:
        _terminate_process(process)
        raise SdkBridgeError("Bridge process stderr is unavailable")

    # Assign to a memory-capped job right after spawn so the agent and every
    # command it runs inherit the ceiling before they allocate anything.
    job = _assign_bridge_job(process.pid)

    deadline = time.monotonic() + timeout
    stderr_lines: list[str] = []

    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                tail = process.stderr.read()
                if tail:
                    stderr_lines.append(tail)
                detail = "".join(stderr_lines).strip()
                raise SdkBridgeError(
                    f"Bridge exited before discovery (code {process.returncode})"
                    + (f": {detail}" if detail else "")
                )

            line = process.stderr.readline()
            if not line:
                time.sleep(0.05)
                continue

            stderr_lines.append(line)
            discovery = parse_discovery_line(line)
            if discovery is None:
                continue

            endpoint = BridgeEndpoint.from_discovery(discovery)
            _configure_bridge_env(url=endpoint.url, auth_token=endpoint.auth_token)
            # Lets failure reports read the bridge's own ``runs.error_code``.
            from cyclopsctl.bridge_store import configure_bridge_state_root

            configure_bridge_state_root(endpoint.state_root or None)
            logger.info("Started cursor-sdk-bridge at %s for %s", endpoint.url, workspace)
            _append_bridge_log(
                f"[pid {process.pid}] started cursor-sdk-bridge at {endpoint.url} "
                f"for {workspace}"
            )
            client = install(url=endpoint.url, auth_token=endpoint.auth_token)
            bridge = ManagedBridge(
                process=process,
                url=endpoint.url,
                auth_token=endpoint.auth_token,
                client=client,
                job=job,
            )
            _register_active_bridge(bridge)
            _start_stderr_drain(process)
            return bridge

        raise SdkBridgeError("Timed out waiting for cursor-sdk-bridge discovery")
    except Exception:
        _terminate_process(process)
        if job is not None:
            job.close()
        raise


def _assign_bridge_job(pid: int) -> Any:
    """Wrap the bridge in a Windows job object when a memory cap is configured."""
    cap = bridge_memory_cap_bytes()
    if cap is None:
        return None
    from cyclopsctl.job_object import assign_memory_capped_job

    try:
        return assign_memory_capped_job(
            pid,
            cap,
            max_process_memory_bytes=_BRIDGE_MAX_PROCESS_MEMORY_BYTES,
        )
    except Exception:
        logger.warning("Job object memory cap could not be applied", exc_info=True)
        return None


def _start_stderr_drain(process: subprocess.Popen[str]) -> None:
    """Keep reading bridge stderr after discovery on a daemon thread.

    Nothing reads the stderr pipe once discovery finishes; if the bridge logs
    enough, the OS pipe buffer fills and the node process blocks mid-write,
    freezing the bridge. Draining also surfaces bridge-side errors in our
    debug logs instead of losing them.
    """
    stderr = process.stderr
    if stderr is None:
        return

    def _drain() -> None:
        try:
            for line in iter(stderr.readline, ""):
                text = line.rstrip()
                if text:
                    logger.debug("cursor-sdk-bridge: %s", text)
                    _append_bridge_log(f"[pid {process.pid}] {text}")
        except Exception:
            logger.debug("Bridge stderr drain stopped", exc_info=True)
        code = process.poll()
        if code is not None:
            _append_bridge_log(f"[pid {process.pid}] bridge process exited with code {code}")

    threading.Thread(
        target=_drain,
        name="cursor-sdk-bridge-stderr",
        daemon=True,
    ).start()


def make_session_factory(
    *,
    project_root: Path,
    api_key: str | None,
    on_activity: ActivityCallback | None,
    on_plan_update: PlanUpdateCallback | None,
    budget: BudgetConfig | None,
    stop_requested: StopRequestedFn | None,
    instant_failure_backoff_seconds: Sequence[int] = INSTANT_FAILURE_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] | None = None,
) -> Callable[..., CycleSession]:
    """Return a per-run ``make_session`` callable for ``CycleSession`` construction."""

    def make_session(**kwargs: Any) -> CycleSession:
        return CycleSession(
            project_root=kwargs.pop("project_root", project_root),
            api_key=api_key,
            on_activity=kwargs.pop("on_activity", on_activity),
            on_plan_update=kwargs.pop("on_plan_update", on_plan_update),
            budget=kwargs.pop("budget", budget),
            stop_requested=stop_requested,
            instant_failure_backoff_seconds=instant_failure_backoff_seconds,
            sleep_fn=sleep_fn,
            **kwargs,
        )

    return make_session


def ensure_sdk_bridge(
    workspace: Path,
    *,
    timeout: float = _DEFAULT_DISCOVERY_TIMEOUT,
    resolve_bridge_path: Callable[[], str] | None = None,
    popen: type[subprocess.Popen[str]] | None = None,
    install_client: InstallClientFn | None = None,
) -> ManagedBridge | None:
    """Launch a managed bridge on Windows when env vars are not already set."""
    if not needs_windows_bridge_bootstrap():
        return None
    return launch_bridge_for_windows(
        workspace,
        timeout=timeout,
        resolve_bridge_path=resolve_bridge_path,
        popen=popen,
        install_client=install_client,
    )


@contextmanager
def managed_sdk_bridge(
    workspace: Path,
    *,
    timeout: float = _DEFAULT_DISCOVERY_TIMEOUT,
    resolve_bridge_path: Callable[[], str] | None = None,
    popen: type[subprocess.Popen[str]] | None = None,
    install_client: InstallClientFn | None = None,
) -> Iterator[ManagedBridge | None]:
    """Context manager that starts and stops a Windows bridge when needed."""
    from cyclopsctl.resources import apply_agent_session_env, clear_agent_session_env

    apply_agent_session_env()
    bridge = ensure_sdk_bridge(
        workspace,
        timeout=timeout,
        resolve_bridge_path=resolve_bridge_path,
        popen=popen,
        install_client=install_client,
    )
    try:
        yield bridge
    finally:
        clear_agent_session_env()
        if bridge is not None:
            bridge.close()
            # ``recover_managed_bridge`` may have replaced the bridge we
            # launched; close any replacement too so node subprocesses do
            # not linger until the atexit safety net.
            for replacement in list(_ACTIVE_BRIDGES):
                replacement.close()


def bridge_spawn_kwargs() -> dict[str, Any]:
    """Popen options that isolate the bridge tree from console signals.

    Windows: ``CREATE_NEW_PROCESS_GROUP`` so a console Ctrl+C reaches only
    cyclopsctl (which then cancels the run and closes the bridge in order)
    instead of racing node's own handler, plus ``CREATE_NO_WINDOW`` so the
    bridge - and the agent, shells and builds under it - get their own hidden
    console instead of sharing the operator's terminal (a frozen IDE terminal
    would otherwise freeze the whole agent tree). POSIX: ``start_new_session``
    so the whole tree can be killed with ``killpg``, including grandchildren
    whose intermediate shell already exited.
    """
    if sys.platform == "win32":
        from cyclopsctl.console import detached_console_popen_kwargs, merge_creationflags

        flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return merge_creationflags({"creationflags": flag}, detached_console_popen_kwargs())
    return {"start_new_session": True}


def _terminate_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        # The bridge died on its own (OOM, killed by an agent command). Its
        # children — cursor-agent, shells, cargo/rustc/link.exe — are now
        # orphans that ``taskkill /T`` can no longer reach through the dead
        # pid, but they still carry it as parent pid: sweep them explicitly
        # so a retry does not start a second build on top of the first.
        from cyclopsctl.process_tree import kill_descendants

        kill_descendants(process.pid)
        return
    # The bridge spawns child node/npm/test processes; terminating only the
    # bridge PID orphans that tree. On Windows use ``taskkill /T`` to kill the
    # whole tree; on POSIX kill the process group created at spawn time.
    if sys.platform == "win32" and _taskkill_tree(process.pid):
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            logger.debug("Bridge process still alive after taskkill tree", exc_info=True)
        return
    if sys.platform != "win32" and _killpg_tree(process.pid):
        try:
            process.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            _killpg_tree(process.pid, force=True)
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def _killpg_tree(pid: int, *, force: bool = False) -> bool:
    """Signal the bridge's process group (POSIX). Returns whether it was sent."""
    killpg = getattr(os, "killpg", None)
    getpgid = getattr(os, "getpgid", None)
    if killpg is None or getpgid is None:
        return False
    import signal as _signal

    try:
        pgid = getpgid(pid)
        if pgid == os.getpgid(0):
            # Not in its own group (spawned without start_new_session); do
            # not kill ourselves.
            return False
        killpg(pgid, _signal.SIGKILL if force else _signal.SIGTERM)
        return True
    except (OSError, ProcessLookupError):
        return False


def kill_active_bridges() -> None:
    """Hard-kill every managed bridge tree (used by the second-SIGINT exit path)."""
    for bridge in list(_ACTIVE_BRIDGES):
        try:
            if bridge.job is not None:
                # Deterministic: every member of the job dies, orphans included.
                bridge.job.terminate()
                bridge.job.close()
            elif sys.platform == "win32":
                _taskkill_tree(bridge.process.pid)
            else:
                _killpg_tree(bridge.process.pid, force=True) or bridge.process.kill()
        except Exception:
            logger.debug("Hard bridge kill failed", exc_info=True)
        _unregister_active_bridge(bridge)


def _taskkill_tree(pid: int) -> bool:
    """Kill a Windows process tree via ``taskkill /F /T``. Returns success."""
    from cyclopsctl.console import detached_console_popen_kwargs

    try:
        result = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            # Bounded: taskkill itself hangs when a target is wedged in an
            # unreadable console, and an unbounded wait here froze a run for
            # hours. Its own hidden console keeps it out of that trap.
            timeout=30,
            **detached_console_popen_kwargs(),
        )
        return result.returncode == 0
    except Exception:
        logger.debug("taskkill tree termination failed for pid %s", pid, exc_info=True)
        return False
