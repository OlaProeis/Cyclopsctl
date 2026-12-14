"""Tests for Windows-safe Cursor SDK bridge bootstrap."""

from __future__ import annotations

import os
import subprocess
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from cursor_sdk import LocalAgentOptions, ModelSelection

from cyclopsctl.runner import sdk_supports_tools
from cyclopsctl.sdk_bridge import (
    ManagedBridge,
    SdkBridgeError,
    bridge_env_configured,
    create_local_agent,
    ensure_sdk_bridge,
    launch_bridge_for_windows,
    managed_sdk_bridge,
    needs_windows_bridge_bootstrap,
)
from cyclopsctl.loop import RunLoopCycleSession
from cyclopsctl.parallel_schedule import run_loop_setting_sources


READY_LINE = (
    'cursor-sdk-bridge ready {"schemaVersion":1,"serverVersion":"1.0.0",'
    '"pid":1,"transport":"tcp","protocol":"connect","host":"127.0.0.1",'
    '"port":8765,"url":"http://127.0.0.1:8765","authToken":"bridge-token",'
    '"workspaceRef":"/tmp/repo","stateRoot":"/tmp/state"}\n'
)


class _FakeStderr(StringIO):
    def fileno(self) -> int:
        return 2


class _FakeProcess:
    def __init__(
        self,
        *,
        stderr_text: str = READY_LINE,
        returncode: int | None = None,
        pid: int = 4321,
    ) -> None:
        self.stderr = _FakeStderr(stderr_text)
        self._returncode = returncode
        self.returncode = returncode
        self.pid = pid
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        self._returncode = 1
        self.returncode = 1

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode or 0

    def kill(self) -> None:
        self.killed = True
        self._returncode = 1
        self.returncode = 1


@pytest.fixture(autouse=True)
def _clear_active_bridges():
    from cyclopsctl import sdk_bridge

    sdk_bridge._ACTIVE_BRIDGES.clear()
    yield
    sdk_bridge._ACTIVE_BRIDGES.clear()


def test_bridge_env_configured_requires_url_and_token(monkeypatch):
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_URL", raising=False)
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_TOKEN", raising=False)
    assert bridge_env_configured() is False

    monkeypatch.setenv("CURSOR_SDK_BRIDGE_URL", "http://127.0.0.1:8765")
    assert bridge_env_configured() is False

    monkeypatch.setenv("CURSOR_SDK_BRIDGE_TOKEN", "token")
    assert bridge_env_configured() is True


def test_needs_windows_bridge_bootstrap_only_on_windows(monkeypatch):
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_URL", raising=False)
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_TOKEN", raising=False)

    with patch("cyclopsctl.sdk_bridge.sys.platform", "win32"):
        assert needs_windows_bridge_bootstrap() is True

    with patch("cyclopsctl.sdk_bridge.sys.platform", "linux"):
        assert needs_windows_bridge_bootstrap() is False


def test_launch_bridge_for_windows_sets_env(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_URL", raising=False)
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_TOKEN", raising=False)
    process = _FakeProcess()
    install_calls: list[dict[str, str]] = []

    def _fake_install(**kwargs: str) -> object:
        install_calls.append(kwargs)
        return object()

    bridge = launch_bridge_for_windows(
        tmp_path,
        resolve_bridge_path=lambda: "/bin/cursor-sdk-bridge",
        popen=lambda *_args, **_kwargs: process,
        install_client=_fake_install,
    )

    assert bridge.url == "http://127.0.0.1:8765"
    assert bridge.auth_token == "bridge-token"
    assert os.environ["CURSOR_SDK_BRIDGE_URL"] == bridge.url
    assert os.environ["CURSOR_SDK_BRIDGE_TOKEN"] == bridge.auth_token
    assert install_calls == [
        {"url": "http://127.0.0.1:8765", "auth_token": "bridge-token"}
    ]
    assert bridge.client is not None

    from cyclopsctl import sdk_bridge as _sdk_bridge

    assert bridge in _sdk_bridge._ACTIVE_BRIDGES


def test_terminate_process_kills_tree_on_windows(monkeypatch):
    from cyclopsctl import sdk_bridge

    proc = _FakeProcess(returncode=None, pid=4321)
    calls: list[list[str]] = []

    def _fake_run(args, **kwargs):
        calls.append(list(args))
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(sdk_bridge.sys, "platform", "win32")
    monkeypatch.setattr(sdk_bridge.subprocess, "run", _fake_run)

    sdk_bridge._terminate_process(proc)

    assert calls == [["taskkill", "/F", "/T", "/PID", "4321"]]
    assert proc.terminated is False


def test_terminate_process_sweeps_orphans_when_bridge_already_dead(monkeypatch):
    """A bridge that OOM-died leaves cargo/rustc orphans; close() must still reap them."""
    from cyclopsctl import process_tree, sdk_bridge

    proc = _FakeProcess(returncode=1, pid=4321)  # already exited
    swept: list[int] = []
    monkeypatch.setattr(process_tree, "kill_descendants", lambda pid: swept.append(pid) or [])
    monkeypatch.setattr(
        sdk_bridge.subprocess,
        "run",
        lambda *a, **k: pytest.fail("taskkill must not run for a dead pid"),
    )

    sdk_bridge._terminate_process(proc)

    assert swept == [4321]
    assert proc.terminated is False


def test_bridge_log_appends_timestamped_lines(tmp_path: Path):
    from cyclopsctl import sdk_bridge

    log = tmp_path / "logs" / "bridge.log"
    sdk_bridge.configure_bridge_log_path(log)
    assert sdk_bridge.bridge_log_path() == log
    sdk_bridge._append_bridge_log("[pid 1] hello")
    sdk_bridge._append_bridge_log("[pid 1] bridge process exited with code 3221226505")
    text = log.read_text(encoding="utf-8")
    lines = text.strip().splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("[pid 1] hello")
    assert "exited with code" in lines[1]
    # Disabled: nothing written, nothing raised.
    sdk_bridge.configure_bridge_log_path(None)
    sdk_bridge._append_bridge_log("ignored")
    assert log.read_text(encoding="utf-8") == text


def test_configure_bridge_memory_cap_passes_per_process_limit(monkeypatch):
    from cyclopsctl import job_object, sdk_bridge

    seen: dict[str, object] = {}

    def _fake_assign(pid, cap, *, max_process_memory_bytes=None):
        seen.update(pid=pid, cap=cap, per_process=max_process_memory_bytes)
        return None

    monkeypatch.setattr(job_object, "assign_memory_capped_job", _fake_assign)
    sdk_bridge.configure_bridge_memory_cap(20 * 1024**3, max_process_memory_bytes=10 * 1024**3)
    assert sdk_bridge.bridge_memory_cap_bytes() == 20 * 1024**3
    sdk_bridge._assign_bridge_job(777)
    assert seen == {"pid": 777, "cap": 20 * 1024**3, "per_process": 10 * 1024**3}


def test_terminate_process_terminates_on_non_windows(monkeypatch):
    from cyclopsctl import sdk_bridge

    proc = _FakeProcess(returncode=None, pid=99)
    run_called = {"value": False}

    monkeypatch.setattr(sdk_bridge.sys, "platform", "linux")
    monkeypatch.setattr(
        sdk_bridge.subprocess,
        "run",
        lambda *a, **k: run_called.__setitem__("value", True),
    )

    sdk_bridge._terminate_process(proc)

    assert proc.terminated is True
    assert run_called["value"] is False


def _hermetic_bridge(monkeypatch) -> "ManagedBridge":
    import cursor_sdk._client
    import cursor_sdk._connect

    from cyclopsctl import sdk_bridge

    monkeypatch.setattr(sdk_bridge, "_terminate_process", lambda _p: None)
    monkeypatch.setattr(cursor_sdk._connect, "post_bridge_shutdown", lambda *a, **k: None)
    monkeypatch.setattr(cursor_sdk._client, "close_default_client", lambda: None)
    return ManagedBridge(
        process=_FakeProcess(), url="http://127.0.0.1:9/", auth_token="t"
    )


def test_managed_bridge_close_is_idempotent_and_unregisters(monkeypatch):
    from cyclopsctl import sdk_bridge

    bridge = _hermetic_bridge(monkeypatch)
    sdk_bridge._register_active_bridge(bridge)

    bridge.close()
    assert bridge._closed is True
    assert bridge not in sdk_bridge._ACTIVE_BRIDGES

    bridge.close()  # second call is a no-op, must not raise


def test_managed_bridge_close_survives_second_ctrl_c(monkeypatch):
    """Ctrl+C during the graceful shutdown RPC means hurry up, not traceback."""
    import cursor_sdk._client
    import cursor_sdk._connect

    from cyclopsctl import sdk_bridge

    killed: list[object] = []
    monkeypatch.setattr(sdk_bridge, "_terminate_process", lambda p: killed.append(p))
    monkeypatch.setattr(cursor_sdk._client, "close_default_client", lambda: None)

    def _interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cursor_sdk._connect, "post_bridge_shutdown", _interrupted)
    process = _FakeProcess()
    bridge = ManagedBridge(process=process, url="http://127.0.0.1:9/", auth_token="t")

    bridge.close()  # must not propagate KeyboardInterrupt

    assert killed == [process]
    assert bridge._closed is True


def test_taskkill_tree_runs_without_console_and_with_timeout(monkeypatch):
    """taskkill must not share (or block on) the operator's console."""
    from cyclopsctl import sdk_bridge

    seen: dict[str, object] = {}

    def _fake_run(args, **kwargs):
        seen["args"] = list(args)
        seen.update(kwargs)
        return type("R", (), {"returncode": 0})()

    monkeypatch.setattr(sdk_bridge.sys, "platform", "win32")
    monkeypatch.setattr(sdk_bridge.subprocess, "run", _fake_run)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    sdk_bridge._taskkill_tree(777)

    assert seen["args"] == ["taskkill", "/F", "/T", "/PID", "777"]
    assert seen["timeout"] == 30
    assert seen["creationflags"] & 0x08000000


def test_bridge_env_names_cover_all_sdk_overrides():
    from cyclopsctl import sdk_bridge

    names = sdk_bridge.bridge_env_names()
    assert set(names) == {
        sdk_bridge._BRIDGE_URL_ENV,
        sdk_bridge._BRIDGE_TOKEN_ENV,
        sdk_bridge._BRIDGE_AUTH_TOKEN_ENV,
    }


def test_managed_bridge_is_alive_tracks_process_and_close(monkeypatch):
    bridge = _hermetic_bridge(monkeypatch)
    assert bridge.is_alive() is True

    bridge.process._returncode = 1
    assert bridge.is_alive() is False


def test_managed_bridge_is_alive_false_after_close(monkeypatch):
    bridge = _hermetic_bridge(monkeypatch)
    bridge.close()
    assert bridge.is_alive() is False


def test_active_managed_bridge_returns_latest_or_none(monkeypatch):
    from cyclopsctl import sdk_bridge

    assert sdk_bridge.active_managed_bridge() is None

    bridge = _hermetic_bridge(monkeypatch)
    sdk_bridge._register_active_bridge(bridge)
    assert sdk_bridge.active_managed_bridge() is bridge


def test_recover_managed_bridge_noop_without_active_bridge(tmp_path: Path):
    from cyclopsctl import sdk_bridge

    assert sdk_bridge.recover_managed_bridge(tmp_path) is None


def test_recover_managed_bridge_closes_old_and_relaunches(
    monkeypatch, tmp_path: Path
):
    from cyclopsctl import sdk_bridge

    old = _hermetic_bridge(monkeypatch)
    sdk_bridge._register_active_bridge(old)
    replacement = object()
    launched: list[Path] = []

    def _fake_launch(workspace: Path) -> object:
        launched.append(workspace)
        return replacement

    monkeypatch.setattr(sdk_bridge, "launch_bridge_for_windows", _fake_launch)

    result = sdk_bridge.recover_managed_bridge(tmp_path)

    assert result is replacement
    assert launched == [tmp_path]
    assert old._closed is True
    assert old not in sdk_bridge._ACTIVE_BRIDGES


def test_atexit_safety_net_closes_open_bridges(monkeypatch):
    from cyclopsctl import sdk_bridge

    bridge = _hermetic_bridge(monkeypatch)
    sdk_bridge._register_active_bridge(bridge)

    sdk_bridge._close_active_bridges_atexit()

    assert bridge._closed is True
    assert sdk_bridge._ACTIVE_BRIDGES == []


def test_install_env_fallback_default_client_uses_env_fallback(monkeypatch):
    import cursor_sdk
    from cursor_sdk import _client as sdk_client

    import cyclopsctl.sdk_bridge as sdk_bridge

    captured: dict[str, object] = {}

    class _FakeClient:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(cursor_sdk, "Client", _FakeClient)
    monkeypatch.setattr(sdk_client, "_DEFAULT_CLIENT", None, raising=False)

    monkeypatch.delenv("CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS", raising=False)
    client = sdk_bridge.install_env_fallback_default_client(
        url="http://127.0.0.1:8765",
        auth_token="bridge-token",
    )

    assert captured == {
        "base_url": "http://127.0.0.1:8765",
        "auth_token": "bridge-token",
        "allow_api_key_env_fallback": True,
        "timeout": sdk_bridge.DEFAULT_BRIDGE_TIMEOUT_SECONDS,
    }
    assert sdk_client._DEFAULT_CLIENT is client


def test_resolve_bridge_client_timeout_default():
    from cyclopsctl import sdk_bridge

    assert sdk_bridge.resolve_bridge_client_timeout(env={}) == (
        sdk_bridge.DEFAULT_BRIDGE_TIMEOUT_SECONDS
    )


def test_resolve_bridge_client_timeout_override():
    from cyclopsctl import sdk_bridge

    assert sdk_bridge.resolve_bridge_client_timeout(
        env={"CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS": "120"}
    ) == 120.0


@pytest.mark.parametrize("value", ["0", "none", "off", "disabled"])
def test_resolve_bridge_client_timeout_disabled(value: str):
    from cyclopsctl import sdk_bridge

    assert (
        sdk_bridge.resolve_bridge_client_timeout(
            env={"CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS": value}
        )
        is None
    )


def test_resolve_bridge_client_timeout_invalid_falls_back():
    from cyclopsctl import sdk_bridge

    assert sdk_bridge.resolve_bridge_client_timeout(
        env={"CYCLOPSCTL_BRIDGE_TIMEOUT_SECONDS": "abc"}
    ) == sdk_bridge.DEFAULT_BRIDGE_TIMEOUT_SECONDS


def test_launch_bridge_for_windows_raises_when_process_exits_early(tmp_path: Path):
    process = _FakeProcess(stderr_text="startup failed\n", returncode=1)

    with pytest.raises(SdkBridgeError, match="Bridge exited before discovery"):
        launch_bridge_for_windows(
            tmp_path,
            resolve_bridge_path=lambda: "/bin/cursor-sdk-bridge",
            popen=lambda *_args, **_kwargs: process,
        )


def test_ensure_sdk_bridge_skips_when_env_already_set(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("CURSOR_SDK_BRIDGE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("CURSOR_SDK_BRIDGE_TOKEN", "existing")

    with patch("cyclopsctl.sdk_bridge.sys.platform", "win32"):
        assert ensure_sdk_bridge(tmp_path) is None


def test_ensure_sdk_bridge_skips_on_non_windows(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_URL", raising=False)
    monkeypatch.delenv("CURSOR_SDK_BRIDGE_TOKEN", raising=False)

    with patch("cyclopsctl.sdk_bridge.sys.platform", "linux"):
        assert ensure_sdk_bridge(tmp_path) is None


def test_managed_sdk_bridge_closes_launched_bridge(tmp_path: Path):
    process = _FakeProcess()
    closed: list[ManagedBridge] = []

    class _Bridge(ManagedBridge):
        def close(self) -> None:
            closed.append(self)

    with patch(
        "cyclopsctl.sdk_bridge.ensure_sdk_bridge",
        return_value=_Bridge(process=process, url="http://127.0.0.1:8765", auth_token="t"),
    ):
        with managed_sdk_bridge(tmp_path) as bridge:
            assert bridge is not None

    assert len(closed) == 1


def test_managed_sdk_bridge_closes_replacement_bridge(tmp_path: Path, monkeypatch):
    """A bridge relaunched by recovery is closed when the manager exits."""
    from cyclopsctl import sdk_bridge

    original = _hermetic_bridge(monkeypatch)
    replacement = _hermetic_bridge(monkeypatch)

    with patch("cyclopsctl.sdk_bridge.ensure_sdk_bridge", return_value=original):
        with managed_sdk_bridge(tmp_path):
            sdk_bridge._register_active_bridge(replacement)

    assert original._closed is True
    assert replacement._closed is True
    assert sdk_bridge._ACTIVE_BRIDGES == []


@pytest.fixture
def project_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First-run prompt\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 8\n\nImplement task 8.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text(
        "# Update\n\nMark done and advance handover.\n",
        encoding="utf-8",
    )
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 8, "complexityScore": 8}]}',
        encoding="utf-8",
    )
    return root.resolve()


def test_cli_run_uses_managed_bridge(project_tree: Path, monkeypatch):
    from cyclopsctl.cli import main
    from cyclopsctl.loop import RunLoopResult

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.run_cycles") as mock_run:
            mock_run.return_value = RunLoopResult(completed_cycles=1)
            code = main(
                [
                    "run",
                    "--cycles",
                    "1",
                    "--project-root",
                    str(project_tree),
                    "--first-prompt",
                    str(project_tree / "prompts" / "first.md"),
                    "--current-handover",
                    str(project_tree / "current-handover-prompt.md"),
                    "--update-handover",
                    str(project_tree / "update-handover-prompt.md"),
                ]
            )

    assert code == 0
    mock_bridge.assert_called_once_with(project_tree.resolve())


@pytest.fixture
def greenfield_root(tmp_path: Path) -> Path:
    root = tmp_path / "greenfield"
    root.mkdir()
    (root / "prd.md").write_text("# PRD\n\nPython 3.10+", encoding="utf-8")
    (root / ".env").write_text("CURSOR_API_KEY=test-key\n", encoding="utf-8")
    return root.resolve()


def test_cli_init_uses_managed_bridge(
    greenfield_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from cyclopsctl.cli import main
    from tests.test_project_setup import _mock_native_parse_analyze

    _mock_native_parse_analyze(monkeypatch)

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        code = main(["init", "--project-root", str(greenfield_root)])

    assert code == 0
    mock_bridge.assert_called_once_with(greenfield_root)


def test_cli_init_dry_run_skips_managed_bridge(greenfield_root: Path):
    from cyclopsctl.cli import main

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        code = main(
            [
                "init",
                "--project-root",
                str(greenfield_root),
                "--dry-run",
                "--no-env",
            ]
        )

    assert code == 0
    mock_bridge.assert_not_called()


def test_cli_launch_uses_managed_bridge(project_tree: Path, monkeypatch: pytest.MonkeyPatch):
    from cyclopsctl.cli import main
    from cyclopsctl.launcher import LaunchDispatch

    monkeypatch.setenv("CURSOR_API_KEY", "test-api-key")

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch(
            "cyclopsctl.cli.run_launch",
            return_value=LaunchDispatch(action=None, argv=None, exit_code=0),
        ) as mock_launch:
            code = main(
                [
                    "launch",
                    "--project-root",
                    str(project_tree),
                    "--cycles",
                    "1",
                    "--yes",
                ]
            )

    assert code == 0
    mock_bridge.assert_called_once_with(project_tree.resolve())
    mock_launch.assert_called_once()
    assert "bridge_manager" in mock_launch.call_args.kwargs


def test_cli_bootstrap_uses_managed_bridge(project_tree: Path, monkeypatch: pytest.MonkeyPatch):
    from cyclopsctl.cli import main
    from cyclopsctl.bootstrap import BootstrapResult

    (project_tree / "prd.md").write_text("# PRD\n", encoding="utf-8")

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        mock_bridge.return_value.__enter__ = MagicMock(return_value=None)
        mock_bridge.return_value.__exit__ = MagicMock(return_value=False)
        with patch("cyclopsctl.cli.run_bootstrap") as mock_bootstrap:
            mock_bootstrap.return_value = BootstrapResult(
                handover_path=project_tree / "current-handover-prompt.md",
                task_id=8,
                copied_templates=(),
            )
            code = main(["bootstrap", "--project-root", str(project_tree)])

    assert code == 0
    mock_bridge.assert_called_once_with(project_tree.resolve())
    mock_bootstrap.assert_called_once()


class _FakeAgent:
    def __init__(self, agent_id: str = "agent-test") -> None:
        self.agent_id = agent_id


def test_sdk_supports_tools_false_when_agent_options_lacks_tools():
    import types

    fake_module = types.ModuleType("cursor_sdk")
    fake_module.AgentOptions = type("AgentOptions", (), {})
    with patch.dict("sys.modules", {"cursor_sdk": fake_module}):
        assert sdk_supports_tools() is False


def test_sdk_supports_tools_true_when_agent_options_has_tools():
    import types

    class AgentOptions:
        tools = None

    fake_module = types.ModuleType("cursor_sdk")
    fake_module.AgentOptions = AgentOptions
    with patch.dict("sys.modules", {"cursor_sdk": fake_module}):
        assert sdk_supports_tools() is True


def test_sdk_supports_tools_lazy_imports_cursor_sdk_on_call():
    import builtins
    import types

    from cyclopsctl import runner as runner_module

    class AgentOptions:
        tools = None

    fake_module = types.ModuleType("cursor_sdk")
    fake_module.AgentOptions = AgentOptions
    imports: list[str] = []
    real_import = builtins.__import__

    def tracking_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "cursor_sdk":
            imports.append(name)
            return fake_module
        return real_import(name, globals, locals, fromlist, level)

    with patch("builtins.__import__", side_effect=tracking_import):
        assert runner_module.sdk_supports_tools() is True
    assert imports == ["cursor_sdk"]


def test_create_local_agent_omits_tools_by_default(tmp_path: Path):
    captured: dict[str, object] = {}

    def fake_create(**kwargs: object) -> _FakeAgent:
        captured.update(kwargs)
        return _FakeAgent()

    model = ModelSelection(id="composer-2.5")
    create_local_agent(
        model=model,
        project_root=tmp_path,
        create_agent=fake_create,
    )

    assert "tools" not in captured
    assert "disallowed_tools" not in captured
    assert "options" not in captured


def test_create_local_agent_forwards_tools(tmp_path: Path):
    captured: dict[str, object] = {}

    def fake_create(**kwargs: object) -> _FakeAgent:
        captured.update(kwargs)
        return _FakeAgent()

    model = ModelSelection(id="composer-2.5")
    with patch("cyclopsctl.runner.sdk_supports_tools", return_value=True):
        create_local_agent(
            model=model,
            project_root=tmp_path,
            create_agent=fake_create,
            tools=["read"],
        )

    assert captured.get("options") == {"tools": ["read"]}


def test_create_local_agent_omits_setting_sources_by_default(tmp_path: Path):
    captured: dict[str, object] = {}

    def fake_create(**kwargs: object) -> _FakeAgent:
        captured.update(kwargs)
        return _FakeAgent()

    model = ModelSelection(id="composer-2.5")
    agent = create_local_agent(
        model=model,
        project_root=tmp_path,
        create_agent=fake_create,
    )

    assert agent.agent_id == "agent-test"
    local = captured["local"]
    assert isinstance(local, LocalAgentOptions)
    assert local.cwd == str(tmp_path)
    assert local.setting_sources is None


def test_create_local_agent_forwards_empty_setting_sources(tmp_path: Path):
    captured: dict[str, object] = {}

    def fake_create(**kwargs: object) -> _FakeAgent:
        captured.update(kwargs)
        return _FakeAgent()

    model = ModelSelection(id="composer-2.5")
    create_local_agent(
        model=model,
        project_root=tmp_path,
        create_agent=fake_create,
        setting_sources=[],
    )

    local = captured["local"]
    assert isinstance(local, LocalAgentOptions)
    assert local.setting_sources == []


def test_run_loop_implementation_passes_empty_setting_sources(tmp_path: Path):
    seen: list[list[str] | None] = []

    class _FakeAgentImpl:
        agent_id = "agent-loop"
        closed = False

        def send(self, _prompt: str):
            from cursor_sdk import RunResult

            class _Run:
                id = "run-1"
                agent_id = "agent-loop"

                def wait(self) -> RunResult:
                    return RunResult(
                        id=self.id,
                        agent_id=self.agent_id,
                        status="finished",
                    )

            return _Run()

        def close(self) -> None:
            self.closed = True

    def fake_create(**kwargs: object) -> _FakeAgentImpl:
        local = kwargs.get("local")
        if isinstance(local, LocalAgentOptions):
            seen.append(local.setting_sources)
        return _FakeAgentImpl()

    session = RunLoopCycleSession(
        model=ModelSelection(id="composer-2.5"),
        project_root=tmp_path,
        agent_setting_sources=run_loop_setting_sources(),
        create_agent=fake_create,
    )
    session.start_implementation("implement task")

    assert seen == [[]]
    session.close()


def test_cli_bootstrap_sync_handover_skips_managed_bridge(
    project_tree: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from cyclopsctl.cli import main
    from cyclopsctl.bootstrap import BootstrapResult

    with patch("cyclopsctl.cli.managed_sdk_bridge") as mock_bridge:
        with patch("cyclopsctl.cli.run_bootstrap") as mock_bootstrap:
            mock_bootstrap.return_value = BootstrapResult(
                handover_path=project_tree / "current-handover-prompt.md",
                task_id=8,
                copied_templates=(),
            )
            code = main(
                [
                    "bootstrap",
                    "--project-root",
                    str(project_tree),
                    "--sync-handover-only",
                ]
            )

    assert code == 0
    mock_bridge.assert_not_called()
    mock_bootstrap.assert_called_once()
