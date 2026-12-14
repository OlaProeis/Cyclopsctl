"""LoopGuard and exit 1/2/5 recovery inside ``_run_cycle_loop``."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cursor_sdk import ModelSelection, RunResult

from cyclopsctl.config import RecoveryConfig, build_run_config
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.loop import (
    CycleOutcome,
    RunLoopResult,
    _invoke_run_recovery,
    _recovery_run,
    _run_implementation_phase,
    run_cycles,
)
from cyclopsctl.recovery import LoopGuard
from cyclopsctl.models import COMPOSER_MODEL_ID, GROK_MODEL_ID, ModelCapabilities
from cyclopsctl.phase_exit import resolve_run_exit_code
from cyclopsctl.recovery import RecoveryResult
from cyclopsctl.routing import (
    ComplexityReport,
    ModelRouter,
    RoutingConfig,
    RoutingDecision,
)
from cyclopsctl.runner import AgentRunError, RunFailureKind
from cyclopsctl.session import CycleSession
from cyclopsctl.task_commit import TaskCommitError
from cyclopsctl.tasks.types import NextTaskLookup, NextTaskResult
from cyclopsctl.verification import VerificationFailedError
from cyclopsctl.verify import HandoverVerificationError
from tests.conftest import scripted_next_task, seed_native_tasks

NEON_MODEL_ID = "gemini-4-neon"
_PROVIDER_REFUSAL = (
    "Unauthorized request. The provider refused to serve this request "
    "based on the content"
)


class _FakeRun:
    def __init__(self, run_id: str, agent_id: str) -> None:
        self.id = run_id
        self.agent_id = agent_id

    def wait(self) -> RunResult:
        return RunResult(id=self.id, agent_id=self.agent_id, status="finished")


class _FakeAgent:
    _counter = 0

    def __init__(self) -> None:
        _FakeAgent._counter += 1
        self.agent_id = f"agent-{_FakeAgent._counter}"
        self.sent: list[str] = []
        self.closed = False

    def send(self, prompt: str) -> _FakeRun:
        self.sent.append(prompt)
        return _FakeRun(f"{self.agent_id}-run-{len(self.sent)}", self.agent_id)

    def close(self) -> None:
        self.closed = True


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        env={
            **__import__("os").environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        },
    )


def _neon_router() -> ModelRouter:
    neon = ModelSelection(id=NEON_MODEL_ID)
    grok = ModelSelection(id=GROK_MODEL_ID)
    composer = ModelSelection(id=COMPOSER_MODEL_ID)
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={3: 5}),
        capabilities=ModelCapabilities(
            composer=composer,
            composer_standard=composer,
            opus_available=False,
            opus=None,
            grok_available=True,
            grok=grok,
            grok_standard=grok,
            neon_available=True,
            neon=neon,
        ),
    )


def _git_implementation_project(tmp_path: Path) -> Path:
    root = tmp_path / "fallback-repo"
    root.mkdir()
    try:
        _git(root, "init", "-q")
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("git not available")
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 3\n\nImplement task 3.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 3, "complexityScore": 5}]}',
        encoding="utf-8",
    )
    (root / "partial.txt").write_text("baseline\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    seed_native_tasks(root, task_ids=(3,))
    return root.resolve()


def _recovery_result(action: str, incident_key: str) -> RecoveryResult:
    return RecoveryResult(
        action=action,
        diagnosis="recovery finished the step",
        add_paths=(),
        target_task_id=None,
        incident_key=incident_key,
        agent_id=None,
        run_id=None,
    )


def _recovery_fallback_result(
    incident_key: str,
    *,
    diagnosis: str = "provider blocked the model",
    target_task_id: int = 24,
) -> RecoveryResult:
    return RecoveryResult(
        action="retry_with_fallback_model",
        diagnosis=diagnosis,
        add_paths=(),
        target_task_id=target_task_id,
        incident_key=incident_key,
        agent_id=None,
        run_id=None,
    )


def _task24_project(tmp_path: Path) -> Path:
    root = tmp_path / "repo-24-fallback"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 24\n\nImplement task 24.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 24, "complexityScore": 9}]}',
        encoding="utf-8",
    )
    seed_native_tasks(root, task_ids=(24,))
    return root.resolve()


def _task24_neon_router() -> ModelRouter:
    router = ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={24: 9}),
        routing_config=RoutingConfig(advanced_model="neon", fable_enabled=False),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
            grok_available=True,
            grok=ModelSelection(id=GROK_MODEL_ID),
            grok_standard=ModelSelection(id=GROK_MODEL_ID),
            neon_available=True,
            neon=ModelSelection(id=NEON_MODEL_ID),
        ),
    )
    router._neon_runtime_enabled = True
    return router


def _router() -> ModelRouter:
    return ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={4: 3, 8: 5, 9: 5}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 9\n\nImplement task 9.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 9, "complexityScore": 5}]}',
        encoding="utf-8",
    )
    seed_native_tasks(root, task_ids=(8, 9))
    return root.resolve()


def _config(root: Path, *, cycles: int = 1, enabled: bool = True, per_incident: int = 2):
    cfg = build_run_config(
        {
            "cycles": cycles,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "task_source": "handover",
            "plain": True,
            "verification_run_by": "off",
        }
    )
    return replace(
        cfg,
        recovery=RecoveryConfig(
            enabled=enabled,
            loop_threshold=3,
            max_attempts_per_incident=per_incident,
        ),
    )


def _passed(task_id: int = 9) -> CycleOutcome:
    return CycleOutcome(
        cycle_number=1,
        task_id=task_id,
        task_title=f"Task {task_id}",
        model_id=COMPOSER_MODEL_ID,
        agent_id="agent",
        impl_run_id="impl",
        update_run_id="upd",
        verification_result="passed",
        duration_seconds=0.0,
    )


def _run(root: Path, cfg, *, get_next, run_recovery_fn, cycle_side_effect):
    from unittest.mock import patch

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle_side_effect):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            return run_cycles(
                cfg,
                router=_router(),
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=get_next,
                run_recovery_fn=run_recovery_fn,
            )


def test_task_commit_error_resumes_when_recovery_resolves(tmp_path: Path) -> None:
    root = _project(tmp_path)
    seen: list[dict] = []

    def run_recovery_fn(_root, _config, **kwargs):
        seen.append(kwargs)
        return _recovery_result("resolved", kwargs["incident_key"])

    calls = {"n": 0}

    def cycle(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TaskCommitError("commit failed")
        return _passed()

    result = _run(
        root,
        _config(root),
        get_next=scripted_next_task(9, 9),
        run_recovery_fn=run_recovery_fn,
        cycle_side_effect=cycle,
    )
    assert seen[0]["kind"] == "task_commit"
    assert seen[0]["exit_code"] == 1
    assert result.completed_tasks == 1
    assert result.recovery_attempts == 1


def test_verification_and_handover_errors_resume(tmp_path: Path) -> None:
    root = _project(tmp_path)
    seen: list[tuple[str, str]] = []

    def run_recovery_fn(_root, _config, **kwargs):
        action = "resolved" if kwargs["kind"] == "verification_failed" else "widen_paths"
        seen.append((kwargs["kind"], action))
        return _recovery_result(action, kwargs["incident_key"])

    def boom_then_pass(error: BaseException):
        state = {"n": 0}

        def cycle(*_args, **_kwargs):
            state["n"] += 1
            if state["n"] == 1:
                raise error
            return _passed()

        return cycle

    _run(
        root,
        _config(root),
        get_next=scripted_next_task(9, 9),
        run_recovery_fn=run_recovery_fn,
        cycle_side_effect=boom_then_pass(
            VerificationFailedError("red", cycle_number=1, task_id=9, log_path=None)
        ),
    )
    _run(
        root,
        _config(root),
        get_next=scripted_next_task(9, 9),
        run_recovery_fn=run_recovery_fn,
        cycle_side_effect=boom_then_pass(HandoverVerificationError("same task")),
    )
    assert seen == [
        ("verification_failed", "resolved"),
        ("handover_verification", "widen_paths"),
    ]


def test_incident_cap_reraises_original_exit(tmp_path: Path) -> None:
    root = _project(tmp_path)
    actions: list[str] = []

    def run_recovery_fn(_root, config, **kwargs):
        attempts = kwargs["incident_attempts"].get(kwargs["incident_key"], 0)
        action = "capped" if attempts >= config.recovery.max_attempts_per_incident else "resolved"
        actions.append(action)
        return _recovery_result(action, kwargs["incident_key"])

    def cycle(*_args, **_kwargs):
        raise TaskCommitError("still failing")

    with pytest.raises(TaskCommitError):
        _run(
            root,
            _config(root, per_incident=1),
            get_next=scripted_next_task(9, 9, 9),
            run_recovery_fn=run_recovery_fn,
            cycle_side_effect=cycle,
        )
    assert actions == ["resolved", "capped"]


def test_disabled_and_non_recoverable_exits_skip_recovery(tmp_path: Path) -> None:
    root = _project(tmp_path)
    seen: list[str] = []

    def run_recovery_fn(_root, _config, **kwargs):
        seen.append(kwargs["kind"])
        return _recovery_result("halt", kwargs["incident_key"])

    def raising(*_args, **_kwargs):
        raise TaskCommitError("no recovery")

    with pytest.raises(TaskCommitError):
        _run(
            root,
            _config(root, enabled=False),
            get_next=scripted_next_task(9),
            run_recovery_fn=run_recovery_fn,
            cycle_side_effect=raising,
        )

    def interrupt(*_args, **_kwargs):
        raise RunInterruptedError("stop", cycle_number=1, phase="implementation")

    with pytest.raises(RunInterruptedError):
        _run(
            root,
            _config(root),
            get_next=scripted_next_task(9),
            run_recovery_fn=run_recovery_fn,
            cycle_side_effect=interrupt,
        )

    from unittest.mock import patch

    def waiting_advance(*_args, **kwargs):
        kwargs["result"].phase_stop = "waiting"
        kwargs["result"].phase_stop_exit = 3
        return "stop"

    def held_advance(*_args, **kwargs):
        kwargs["result"].phase_stop = "held"
        kwargs["result"].phase_stop_exit = 6
        return "stop"

    def not_found(*_args, **_kwargs):
        return NextTaskLookup.empty(tag="master"), [], []

    for advance in (waiting_advance, held_advance):
        with patch("cyclopsctl.loop._resolve_runnable_task", side_effect=not_found):
            with patch("cyclopsctl.loop._advance_when_no_eligible_task", side_effect=advance):
                result = run_cycles(
                    _config(root),
                    router=_router(),
                    session_factory=lambda **kwargs: CycleSession(
                        project_root=root,
                        model=kwargs["model"],
                        create_agent=lambda **_kw: object(),
                    ),
                    sleep_fn=lambda _s: None,
                    get_next_task_fn=lambda _root, tag=None, exclude_task_ids=None: NextTaskLookup.empty(
                        tag=tag
                    ),
                    run_recovery_fn=run_recovery_fn,
                )
        assert resolve_run_exit_code(result) in {3, 6}
    assert seen == []


def test_stuck_phase_resumes_on_resolved(tmp_path: Path) -> None:
    root = _project(tmp_path)
    seen: list[int] = []
    calls = {"n": 0}

    def run_recovery_fn(_root, _config, **kwargs):
        seen.append(kwargs["exit_code"])
        assert kwargs["kind"] == "stuck_phase"
        return _recovery_result("resolved", kwargs["incident_key"])

    def advance(*_args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            kwargs["result"].phase_stop = "stuck"
            kwargs["result"].phase_stop_exit = 5
        return "stop"

    from unittest.mock import patch

    def not_found(*_args, **_kwargs):
        return NextTaskLookup.empty(tag="master"), [], []

    with patch("cyclopsctl.loop._resolve_runnable_task", side_effect=not_found):
        with patch("cyclopsctl.loop._advance_when_no_eligible_task", side_effect=advance):
            result = run_cycles(
                _config(root, cycles=1),
                router=_router(),
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=lambda _root, tag=None, exclude_task_ids=None: NextTaskLookup.empty(
                    tag=tag
                ),
                run_recovery_fn=run_recovery_fn,
            )
    assert seen == [5]
    assert result.phase_stop_exit is None
    assert result.recovery_attempts == 1


@pytest.fixture(autouse=True)
def _reset_fake_agent_counter():
    _FakeAgent._counter = 0
    yield
    _FakeAgent._counter = 0


def test_cross_provider_fallback_retries_after_neon_content_refusal(
    tmp_path: Path,
) -> None:
    root = _git_implementation_project(tmp_path)
    cfg = _config(root)
    router = _neon_router()
    models_used: list[str] = []
    prompts_seen: list[str] = []
    refusal_msg = _PROVIDER_REFUSAL

    class _NeonRefuseThenGrokSuccessAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            prompts_seen.append(prompt)
            run = super().send(prompt)
            if len(prompts_seen) == 1:
                (root / "partial.txt").write_text("partial edits\n", encoding="utf-8")
                run.wait = lambda: RunResult(
                    id=run.id,
                    agent_id=run.agent_id,
                    status="error",
                    result=refusal_msg,
                )
            return run

    def make_session(**kwargs):
        models_used.append(kwargs["model"].id)
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _NeonRefuseThenGrokSuccessAgent(),
        )

    lookup = NextTaskLookup.from_task(
        NextTaskResult(
            task_id="3",
            title="Task 3",
            status="in-progress",
            priority="high",
            complexity=5,
            tag="master",
        ),
        tag="master",
    )
    routing = RoutingDecision(
        model=ModelSelection(id=NEON_MODEL_ID),
        complexity_score=5,
        used_opus=False,
        used_neon=True,
    )
    warnings: list[dict] = []
    log = SimpleNamespace(
        log_warning=lambda message, **context: warnings.append(
            {"message": message, **context}
        )
    )

    with patch(
        "cyclopsctl.loop._implementation_prompt",
        return_value="# Implement\n",
    ):
        session, impl, final_routing = _run_implementation_phase(
            cfg,
            cycle_index=0,
            cycle_number=1,
            use_first_prompt_for_cycle_one=False,
            lookup=lookup,
            handover_fallback_reason=None,
            routing=routing,
            model_router=router,
            make_session=make_session,
            log=log,
            interrupt=None,
        )

    assert impl is not None
    assert session is not None
    assert models_used == [NEON_MODEL_ID, GROK_MODEL_ID]
    assert final_routing.model.id == GROK_MODEL_ID
    assert (root / "partial.txt").read_text(encoding="utf-8") == "partial edits\n"
    assert any(
        "Previous model (gemini-4-neon) was refused" in p for p in prompts_seen[1:]
    )
    assert warnings and warnings[0]["refused_model_id"] == NEON_MODEL_ID
    assert warnings[0]["fallback_model_id"] == GROK_MODEL_ID
    assert router._neon_runtime_enabled is True


def test_cross_provider_fallback_caps_at_two_switches(tmp_path: Path) -> None:
    root = _git_implementation_project(tmp_path)
    cfg = _config(root)
    router = _neon_router()
    models_used: list[str] = []

    class _AlwaysRefuseAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            run = super().send(prompt)
            run.wait = lambda: RunResult(
                id=run.id,
                agent_id=run.agent_id,
                status="error",
                result=_PROVIDER_REFUSAL,
            )
            return run

    def make_session(**kwargs):
        models_used.append(kwargs["model"].id)
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _AlwaysRefuseAgent(),
        )

    lookup = NextTaskLookup.from_task(
        NextTaskResult(
            task_id="3",
            title="Task 3",
            status="in-progress",
            priority="high",
            complexity=5,
            tag="master",
        ),
        tag="master",
    )
    routing = RoutingDecision(
        model=ModelSelection(id=NEON_MODEL_ID),
        complexity_score=5,
        used_opus=False,
        used_neon=True,
    )

    with patch(
        "cyclopsctl.loop._implementation_prompt",
        return_value="# Implement\n",
    ):
        with pytest.raises(AgentRunError):
            _run_implementation_phase(
                cfg,
                cycle_index=0,
                cycle_number=1,
                use_first_prompt_for_cycle_one=False,
                lookup=lookup,
                handover_fallback_reason=None,
                routing=routing,
                model_router=router,
                make_session=make_session,
                log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
                interrupt=None,
            )

    assert models_used == [NEON_MODEL_ID, GROK_MODEL_ID, COMPOSER_MODEL_ID]


def test_cross_provider_fallback_honors_excluded_models_at_entry(tmp_path: Path) -> None:
    root = _git_implementation_project(tmp_path)
    cfg = _config(root)
    router = _neon_router()
    models_used: list[str] = []
    prompts_seen: list[str] = []

    lookup = NextTaskLookup.from_task(
        NextTaskResult(
            task_id="3",
            title="Task 3",
            status="in-progress",
            priority="high",
            complexity=5,
            tag="master",
        ),
        tag="master",
    )
    routing = RoutingDecision(
        model=ModelSelection(id=NEON_MODEL_ID),
        complexity_score=5,
        used_opus=False,
        used_neon=True,
    )

    class _RecordingAgent(_FakeAgent):
        def send(self, prompt: str) -> _FakeRun:
            prompts_seen.append(prompt)
            return super().send(prompt)

    def make_session_with_prompt(**kwargs):
        models_used.append(kwargs["model"].id)
        return CycleSession(
            project_root=root,
            model=kwargs["model"],
            create_agent=lambda **_kw: _RecordingAgent(),
        )

    with patch(
        "cyclopsctl.loop._implementation_prompt",
        return_value="# Implement\n",
    ):
        _run_implementation_phase(
            cfg,
            cycle_index=0,
            cycle_number=1,
            use_first_prompt_for_cycle_one=False,
            lookup=lookup,
            handover_fallback_reason=None,
            routing=routing,
            model_router=router,
            make_session=make_session_with_prompt,
            log=SimpleNamespace(log_warning=lambda *_a, **_k: None),
            interrupt=None,
            excluded_models={NEON_MODEL_ID},
            fallback_resume_note="Resume from recovery.\n",
        )

    assert models_used == [GROK_MODEL_ID]
    assert prompts_seen and prompts_seen[0].startswith("Resume from recovery.")


def test_three_reopens_between_9_and_4_call_loop_recovery(tmp_path: Path) -> None:
    """Three recorded (9, 4) reopens make the next turn call loop recovery."""
    root = _project(tmp_path)
    seen: list[dict] = []
    turns = {"n": 0}

    def run_recovery_fn(_root, _config, **kwargs):
        seen.append(kwargs)
        return _recovery_result("halt", kwargs["incident_key"])

    def cycle(*_args, **_kwargs):
        from cyclopsctl.loop import _note_reopen_pairs

        turns["n"] += 1
        task_id = 9 if turns["n"] % 2 else 4
        _note_reopen_pairs(9, (4,))
        return CycleOutcome(
            cycle_number=turns["n"],
            task_id=task_id,
            task_title=f"Task {task_id}",
            model_id=COMPOSER_MODEL_ID,
            agent_id="agent",
            impl_run_id=f"impl-{turns['n']}",
            update_run_id="",
            verification_result="reopened",
            duration_seconds=0.0,
        )

    from unittest.mock import patch

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: False,
        ):
            result = run_cycles(
                _config(root, cycles=2),
                router=_router(),
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(9, 4, 9, 4, 9, 4),
                run_recovery_fn=run_recovery_fn,
            )
    assert turns["n"] == 3
    assert len(seen) == 1
    assert seen[0]["kind"] == "loop_detected"
    assert seen[0]["incident_key"] == "loop:9:4"
    assert seen[0]["exit_code"] == 2
    assert result.phase_stop == "loop_detected"
    assert resolve_run_exit_code(result) == 2


def test_agent_run_error_recovery_packet_scoped_to_active_task(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo-24"
    root.mkdir()
    (root / "prompts").mkdir()
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text(
        "# Task ID: 24\n\nImplement task 24.\n",
        encoding="utf-8",
    )
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        '{"complexityAnalysis": [{"taskId": 24, "complexityScore": 9}]}',
        encoding="utf-8",
    )
    seed_native_tasks(root, task_ids=(24,))
    root = root.resolve()

    seen: list[dict] = []

    def run_recovery_fn(_root, _config, **kwargs):
        seen.append(kwargs)
        return _recovery_result("halt", kwargs["incident_key"])

    def cycle(*_args, **_kwargs):
        raise AgentRunError(
            "implementation agent failed",
            kind=RunFailureKind.RUN,
            exit_code=2,
            bridge_error_code="bridge_timeout",
        )

    router = ModelRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={24: 9}),
        routing_config=RoutingConfig(advanced_model="neon", fable_enabled=False),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
            grok_available=True,
            grok=ModelSelection(id=GROK_MODEL_ID),
            grok_standard=ModelSelection(id=GROK_MODEL_ID),
            neon_available=True,
            neon=ModelSelection(id=NEON_MODEL_ID),
        ),
    )
    router._neon_runtime_enabled = True

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            with pytest.raises(AgentRunError):
                run_cycles(
                    _config(root),
                    router=router,
                    session_factory=lambda **kwargs: CycleSession(
                        project_root=root,
                        model=kwargs["model"],
                        create_agent=lambda **_kw: object(),
                    ),
                    sleep_fn=lambda _s: None,
                    get_next_task_fn=scripted_next_task(24),
                    run_recovery_fn=run_recovery_fn,
                )

    assert len(seen) == 1
    assert seen[0]["affected_task_ids"] == (24,)
    assert seen[0]["incident_key"] == "agent_run:24"
    assert seen[0]["failed_model_id"] == NEON_MODEL_ID
    assert seen[0]["bridge_error_code"] == "bridge_timeout"


def test_recovery_retry_with_fallback_model_resumes_on_grok(tmp_path: Path) -> None:
    root = _task24_project(tmp_path)
    router = _task24_neon_router()
    cycle_calls: list[dict] = []
    impl_error = AgentRunError(
        "implementation agent failed",
        kind=RunFailureKind.RUN,
        exit_code=2,
        bridge_error_code="content_refusal",
    )

    def run_recovery_fn(_root, _config, **kwargs):
        assert kwargs["failed_model_id"] == NEON_MODEL_ID
        return _recovery_fallback_result(kwargs["incident_key"])

    def cycle(*_args, **kwargs):
        cycle_calls.append(dict(kwargs))
        if len(cycle_calls) == 1:
            raise impl_error
        if len(cycle_calls) == 2:
            excluded = kwargs.get("excluded_models")
            assert excluded == {NEON_MODEL_ID}
            note = kwargs.get("fallback_resume_note") or ""
            assert "provider blocked the model" in note
            assert NEON_MODEL_ID in note
            assert GROK_MODEL_ID in note
        return _passed(task_id=24)

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            result = run_cycles(
                _config(root, cycles=1),
                router=router,
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(24, 24),
                run_recovery_fn=run_recovery_fn,
            )

    assert result.completed_tasks == 1
    assert result.recovery_attempts == 1
    assert len(cycle_calls) == 2
    assert cycle_calls[0].get("excluded_models") is None
    assert cycle_calls[1].get("excluded_models") == {NEON_MODEL_ID}


def test_recovery_retry_with_fallback_model_stops_without_fallback(
    tmp_path: Path,
) -> None:
    root = _task24_project(tmp_path)
    router = _task24_neon_router()
    impl_error = AgentRunError(
        "implementation agent failed",
        kind=RunFailureKind.RUN,
        exit_code=2,
    )

    def run_recovery_fn(_root, _config, **kwargs):
        return _recovery_fallback_result(kwargs["incident_key"])

    def cycle(*_args, **_kwargs):
        raise impl_error

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            with patch.object(router, "next_fallback_model", return_value=None):
                with pytest.raises(AgentRunError):
                    run_cycles(
                        _config(root),
                        router=router,
                        session_factory=lambda **kwargs: CycleSession(
                            project_root=root,
                            model=kwargs["model"],
                            create_agent=lambda **_kw: object(),
                        ),
                        sleep_fn=lambda _s: None,
                        get_next_task_fn=scripted_next_task(24),
                        run_recovery_fn=run_recovery_fn,
                    )


def _recovery_invoke_state(root: Path, *, run_recovery_fn) -> object:
    cfg = _config(root)
    return SimpleNamespace(
        config=cfg,
        guard=LoopGuard(cfg.recovery.loop_threshold),
        incident_attempts={},
        run_recovery_attempts=0,
        api_key="test-key",
        run_recovery_fn=run_recovery_fn,
        stop_requested=None,
        result=RunLoopResult(completed_cycles=0),
    )


def test_invoke_run_recovery_logs_start_and_finish_via_cycle_logger(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    warnings: list[tuple[str, dict]] = []

    def _log_warning(message: str, **context: object) -> None:
        warnings.append((message, dict(context)))

    log = SimpleNamespace(log_warning=_log_warning)
    state = _recovery_invoke_state(
        root,
        run_recovery_fn=lambda *_a, **kwargs: _recovery_result(
            "resolved", kwargs["incident_key"]
        ),
    )
    token = _recovery_run.set(state)
    try:
        resumed = _invoke_run_recovery(
            state,
            kind="verify_failed",
            exit_code=1,
            incident_key="err:9:verify",
            error_text="tests failed",
            affected_task_ids=(9,),
            failure_log_path=None,
            raw_get_next_task=scripted_next_task(9),
            resume_exclude=set(),
            log=log,
        )
    finally:
        _recovery_run.reset(token)

    assert resumed is True
    assert any(
        msg.startswith("Starting recovery agent (verify_failed, exit 1,")
        and "incident=err:9:verify" in msg
        for msg, _ctx in warnings
    )
    assert any(
        msg.startswith("Recovery finished (verify_failed): action=resolved —")
        for msg, _ctx in warnings
    )


@pytest.mark.parametrize("action", ["halt", "capped"])
def test_invoke_run_recovery_attaches_diagnosis_on_halt_or_capped(
    tmp_path: Path,
    action: str,
) -> None:
    root = _project(tmp_path)
    log = SimpleNamespace(log_warning=lambda *_a, **_k: None)
    state = _recovery_invoke_state(
        root,
        run_recovery_fn=lambda *_a, **kwargs: RecoveryResult(
            action=action,
            diagnosis=f"recovery {action} diagnosis",
            add_paths=(),
            target_task_id=None,
            incident_key=kwargs["incident_key"],
            agent_id=None,
            run_id=None,
        ),
    )
    exc = AgentRunError(
        "implementation agent failed",
        kind=RunFailureKind.RUN,
        exit_code=2,
    )
    resumed = _invoke_run_recovery(
        state,
        kind="agent_run",
        exit_code=2,
        incident_key="agent_run:9",
        error_text=str(exc),
        affected_task_ids=(9,),
        failure_log_path=None,
        raw_get_next_task=scripted_next_task(9),
        resume_exclude=set(),
        log=log,
        exc=exc,
    )
    assert resumed is False
    assert exc.recovery_action == action
    assert exc.recovery_diagnosis == f"recovery {action} diagnosis"


def test_agent_run_error_re_raise_carries_recovery_diagnosis_on_halt(
    tmp_path: Path,
) -> None:
    root = _task24_project(tmp_path)
    router = _task24_neon_router()
    impl_error = AgentRunError(
        "implementation agent failed",
        kind=RunFailureKind.RUN,
        exit_code=2,
        bridge_error_code="bridge_timeout",
    )

    def run_recovery_fn(_root, _config, **kwargs):
        return RecoveryResult(
            action="halt",
            diagnosis="manual halt from recovery agent",
            add_paths=(),
            target_task_id=None,
            incident_key=kwargs["incident_key"],
            agent_id=None,
            run_id=None,
        )

    def cycle(*_args, **_kwargs):
        raise impl_error

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            with pytest.raises(AgentRunError) as raised:
                run_cycles(
                    _config(root),
                    router=router,
                    session_factory=lambda **kwargs: CycleSession(
                        project_root=root,
                        model=kwargs["model"],
                        create_agent=lambda **_kw: object(),
                    ),
                    sleep_fn=lambda _s: None,
                    get_next_task_fn=scripted_next_task(24),
                    run_recovery_fn=run_recovery_fn,
                )

    assert raised.value is impl_error
    assert raised.value.recovery_action == "halt"
    assert raised.value.recovery_diagnosis == "manual halt from recovery agent"


def _recovery_invoke_state(root: Path, *, run_recovery_fn) -> object:
    cfg = _config(root)
    return SimpleNamespace(
        config=cfg,
        guard=LoopGuard(cfg.recovery.loop_threshold),
        incident_attempts={},
        run_recovery_attempts=0,
        api_key="test-key",
        run_recovery_fn=run_recovery_fn,
        stop_requested=None,
        result=RunLoopResult(completed_cycles=0),
    )


def test_invoke_run_recovery_logs_start_and_finish_via_cycle_logger(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    warnings: list[tuple[str, dict]] = []

    def _log_warning(message: str, **context: object) -> None:
        warnings.append((message, dict(context)))

    log = SimpleNamespace(log_warning=_log_warning)
    state = _recovery_invoke_state(
        root,
        run_recovery_fn=lambda *_a, **kwargs: _recovery_result(
            "resolved", kwargs["incident_key"]
        ),
    )
    token = _recovery_run.set(state)
    try:
        resumed = _invoke_run_recovery(
            state,
            kind="verify_failed",
            exit_code=1,
            incident_key="err:9:verify",
            error_text="tests failed",
            affected_task_ids=(9,),
            failure_log_path=None,
            raw_get_next_task=scripted_next_task(9),
            resume_exclude=set(),
            log=log,
        )
    finally:
        _recovery_run.reset(token)

    assert resumed is True
    assert any(
        msg.startswith("Starting recovery agent (verify_failed, exit 1,")
        and "incident=err:9:verify" in msg
        for msg, _ctx in warnings
    )
    assert any(
        msg.startswith("Recovery finished (verify_failed): action=resolved —")
        for msg, _ctx in warnings
    )


@pytest.mark.parametrize("action", ["halt", "capped"])
def test_invoke_run_recovery_attaches_diagnosis_on_halt_or_capped(
    tmp_path: Path,
    action: str,
) -> None:
    root = _project(tmp_path)
    log = SimpleNamespace(log_warning=lambda *_a, **_k: None)
    state = _recovery_invoke_state(
        root,
        run_recovery_fn=lambda *_a, **kwargs: RecoveryResult(
            action=action,
            diagnosis=f"recovery {action} diagnosis",
            add_paths=(),
            target_task_id=None,
            incident_key=kwargs["incident_key"],
            agent_id=None,
            run_id=None,
        ),
    )
    exc = AgentRunError(
        "implementation agent failed",
        kind=RunFailureKind.RUN,
        exit_code=2,
    )
    resumed = _invoke_run_recovery(
        state,
        kind="agent_run",
        exit_code=2,
        incident_key="agent_run:9",
        error_text=str(exc),
        affected_task_ids=(9,),
        failure_log_path=None,
        raw_get_next_task=scripted_next_task(9),
        resume_exclude=set(),
        log=log,
        exc=exc,
    )
    assert resumed is False
    assert exc.recovery_action == action
    assert exc.recovery_diagnosis == f"recovery {action} diagnosis"


def test_agent_run_error_re_raise_carries_recovery_diagnosis_on_halt(
    tmp_path: Path,
) -> None:
    root = _task24_project(tmp_path)
    router = _task24_neon_router()
    impl_error = AgentRunError(
        "implementation agent failed",
        kind=RunFailureKind.RUN,
        exit_code=2,
        bridge_error_code="bridge_timeout",
    )

    def run_recovery_fn(_root, _config, **kwargs):
        return RecoveryResult(
            action="halt",
            diagnosis="manual halt from recovery agent",
            add_paths=(),
            target_task_id=None,
            incident_key=kwargs["incident_key"],
            agent_id=None,
            run_id=None,
        )

    def cycle(*_args, **_kwargs):
        raise impl_error

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            with pytest.raises(AgentRunError) as raised:
                run_cycles(
                    _config(root),
                    router=router,
                    session_factory=lambda **kwargs: CycleSession(
                        project_root=root,
                        model=kwargs["model"],
                        create_agent=lambda **_kw: object(),
                    ),
                    sleep_fn=lambda _s: None,
                    get_next_task_fn=scripted_next_task(24),
                    run_recovery_fn=run_recovery_fn,
                )

    assert raised.value is impl_error
    assert raised.value.recovery_action == "halt"
    assert raised.value.recovery_diagnosis == "manual halt from recovery agent"

class _RouteRecordingRouter(ModelRouter):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[tuple[int, str | None]] = []

    def route(self, task_id: int, *, min_tier=None):
        self.calls.append((task_id, min_tier))
        return super().route(task_id, min_tier=min_tier)


def test_loop_recovery_triggers_escalation(tmp_path: Path) -> None:
    root = _project(tmp_path)
    router = _RouteRecordingRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={9: 5}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
        ),
    )

    def run_recovery_fn(_root, _config, **kwargs):
        return _recovery_result("resolved", kwargs["incident_key"])

    calls = {"n": 0}

    def cycle(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TaskCommitError("commit failed")
        return _passed()

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            run_cycles(
                _config(root, cycles=2),
                router=router,
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(9, 9),
                run_recovery_fn=run_recovery_fn,
            )

    route_mins = [min_tier for task_id, min_tier in router.calls if task_id == 9]
    assert "medium" in route_mins


def test_loop_verification_failure_triggers_escalation(tmp_path: Path) -> None:
    root = _project(tmp_path)
    router = _RouteRecordingRouter(
        default_model=COMPOSER_MODEL_ID,
        complexity_report=ComplexityReport(scores={9: 6}, tiers={9: "medium"}),
        capabilities=ModelCapabilities(
            composer=ModelSelection(id=COMPOSER_MODEL_ID),
            composer_standard=ModelSelection(id=COMPOSER_MODEL_ID),
            opus_available=False,
            opus=None,
            grok_available=True,
            grok=ModelSelection(id=GROK_MODEL_ID),
            grok_standard=ModelSelection(id=GROK_MODEL_ID),
        ),
    )

    def run_recovery_fn(_root, _config, **kwargs):
        return _recovery_result("resolved", kwargs["incident_key"])

    calls = {"n": 0}

    def cycle(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise VerificationFailedError(
                "red suite",
                cycle_number=1,
                task_id=9,
                log_path=None,
            )
        return _passed()

    with patch("cyclopsctl.loop._run_cycle_with_retry", side_effect=cycle):
        with patch(
            "cyclopsctl.loop._task_done_checker",
            return_value=lambda _task_id: True,
        ):
            run_cycles(
                _config(root, cycles=2),
                router=router,
                session_factory=lambda **kwargs: CycleSession(
                    project_root=root,
                    model=kwargs["model"],
                    create_agent=lambda **_kw: object(),
                ),
                sleep_fn=lambda _s: None,
                get_next_task_fn=scripted_next_task(9, 9),
                run_recovery_fn=run_recovery_fn,
            )

    route_mins = [min_tier for task_id, min_tier in router.calls if task_id == 9]
    assert "high" in route_mins
