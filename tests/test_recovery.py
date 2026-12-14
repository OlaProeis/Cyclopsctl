"""LoopGuard, RecoveryResult, and recovery.jsonl logging."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cyclopsctl.memory import AUTO_RUNTIME_TAGS, facts_path, load_facts
from cyclopsctl.config import RecoveryConfig
from cyclopsctl.recovery import (
    GIT_OUTPUT_CAP_CHARS,
    FAILURE_LOG_TAIL_LINES,
    JSONL_TAIL_LINES,
    LoopGuard,
    RecoveryReplyError,
    RecoveryResult,
    append_recovery_log,
    build_diagnostic_packet,
    resolve_recovery_log_path,
    run_recovery,
    widen_task_paths,
)
from cyclopsctl.task_commit import commit_baseline_path
from cyclopsctl.tasks.store import TaskStoreValidationError, load_tag_tasks, resolve_tasks_json_path

FIXED_TS = datetime(2026, 3, 20, 9, 30, tzinfo=timezone.utc)


def test_loop_guard_pair_reopens_trigger_at_threshold() -> None:
    guard = LoopGuard(loop_threshold=3)
    assert guard.record_reopen(9, 4) is None
    assert guard.reopen_pair_count(9, 4) == 1
    assert guard.record_reopen(9, 4) is None
    assert guard.reopen_pair_count(9, 4) == 2
    assert guard.record_reopen(9, 4) == "loop:9:4"
    assert guard.reopen_pair_count(9, 4) == 3
    # distinct pairs are independent
    assert guard.record_reopen(1, 2) is None
    assert guard.reopen_pair_count(1, 2) == 1


def test_loop_guard_non_advance_trigger_at_threshold() -> None:
    guard = LoopGuard(loop_threshold=2)
    assert guard.record_non_advance(7) is None
    assert guard.non_advance_count(7) == 1
    assert guard.record_non_advance(7) == "loop:task:7"
    assert guard.non_advance_count(7) == 2


def test_loop_guard_reset_clears_counts() -> None:
    guard = LoopGuard(loop_threshold=3)
    guard.record_reopen(5, 6)
    guard.record_non_advance(8)
    guard.reset_reopen_pair(5, 6)
    guard.reset_non_advance(8)
    assert guard.reopen_pair_count(5, 6) == 0
    assert guard.non_advance_count(8) == 0
    assert guard.record_reopen(5, 6) is None


def test_recovery_result_dataclass() -> None:
    result = RecoveryResult(
        action="resolved",
        diagnosis="fixed import",
        add_paths=("src/foo.py",),
        target_task_id=9,
        incident_key="err:9:verify",
        agent_id="agent-1",
        run_id="run-1",
    )
    assert result.action == "resolved"
    assert result.add_paths == ("src/foo.py",)


def test_resolve_recovery_log_path(tmp_path: Path) -> None:
    assert resolve_recovery_log_path(tmp_path) == (
        tmp_path / ".cyclopsctl" / "logs" / "recovery.jsonl"
    ).resolve()


def test_append_recovery_log_writes_required_fields(tmp_path: Path) -> None:
    record = append_recovery_log(
        tmp_path,
        tag="master",
        incident_key="loop:9:4",
        kind="loop_detected",
        exit_code=2,
        action="halt",
        diagnosis="Task 9 and Task 4 ping-pong on src/shared.py",
        add_paths=["src/shared.py"],
        target_task_id=9,
        agent_id="agent-recovery",
        run_id="run-abc",
        timestamp=FIXED_TS,
    )
    required = {
        "time",
        "tag",
        "incident_key",
        "kind",
        "exit_code",
        "action",
        "diagnosis",
        "add_paths",
        "target_task_id",
        "agent_id",
        "run_id",
    }
    assert required <= set(record.keys())
    assert record == {
        "time": FIXED_TS.isoformat(),
        "tag": "master",
        "incident_key": "loop:9:4",
        "kind": "loop_detected",
        "exit_code": 2,
        "action": "halt",
        "diagnosis": "Task 9 and Task 4 ping-pong on src/shared.py",
        "add_paths": ["src/shared.py"],
        "target_task_id": 9,
        "agent_id": "agent-recovery",
        "run_id": "run-abc",
    }

    log_path = resolve_recovery_log_path(tmp_path)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    on_disk = json.loads(lines[0])
    assert on_disk == record

    facts = load_facts(facts_path(tmp_path))
    assert len(facts) == 1
    assert facts[0].source_task == 9
    assert facts[0].tags == (*AUTO_RUNTIME_TAGS, "recovery")
    assert "loop:9:4" in facts[0].text
    assert "halt" in facts[0].text


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)


def _git_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "recovery@example.com")
    _git(root, "config", "user.name", "Recovery")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("v1\n", encoding="utf-8")
    _git(root, "add", "--", "src/app.py")
    _git(root, "commit", "-m", "init")
    return root


def _write_tasks(root: Path, tag: str, tasks: list[dict]) -> None:
    tasks_path = resolve_tasks_json_path(root)
    tasks_path.parent.mkdir(parents=True, exist_ok=True)
    tasks_path.write_text(
        json.dumps({tag: {"tasks": tasks}}, indent=2),
        encoding="utf-8",
    )


def test_build_diagnostic_packet_caps_git_and_log_tails(tmp_path: Path) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Caller",
                "status": "in-progress",
                "dependencies": [4],
                "paths": ["src/app.py"],
            }
        ],
    )
    log_dir = root / ".cyclopsctl" / "logs"
    log_dir.mkdir(parents=True)
    long_line = "x" * 200
    gate_lines = [f"line {index}: {long_line}" for index in range(150)]
    gate_log = log_dir / "gate-G0-1.log"
    gate_log.write_text("\n".join(gate_lines) + "\n", encoding="utf-8")

    repair_log = log_dir / "path-repair.jsonl"
    repair_log.write_text(
        "\n".join(json.dumps({"n": index}) for index in range(25)) + "\n",
        encoding="utf-8",
    )
    recovery_log = log_dir / "failure-recovery.jsonl"
    recovery_log.write_text(
        "\n".join(json.dumps({"n": index}) for index in range(30)) + "\n",
        encoding="utf-8",
    )

    for index in range(80):
        (root / f"dirty-{index}.txt").write_text("change\n", encoding="utf-8")

    guard = LoopGuard(loop_threshold=3)
    guard.record_reopen(9, 4)
    guard.record_non_advance(9)

    packet = build_diagnostic_packet(
        root,
        tag=tag,
        kind="loop_detected",
        exit_code=2,
        incident_key="loop:9:4",
        error_text="path breach ping-pong",
        affected_task_ids=[9],
        loop_guard=guard,
        incident_attempts={"loop:9:4": 2},
    )

    assert packet["kind"] == "loop_detected"
    assert packet["exit_code"] == 2
    assert packet["incident_key"] == "loop:9:4"
    assert packet["error_text"] == "path breach ping-pong"
    assert packet["affected_tasks"] == [
        {
            "id": 9,
            "title": "Caller",
            "status": "in-progress",
            "dependencies": [4],
            "paths": ["src/app.py"],
        }
    ]
    assert packet["loop_history"]["pair_reopens"] == [
        {"caller_id": 9, "owner_id": 4, "count": 1}
    ]
    assert packet["loop_history"]["task_non_advance"] == [{"task_id": 9, "count": 1}]
    assert packet["loop_history"]["incident_attempts"] == {"loop:9:4": 2}

    assert len(packet["git_status_porcelain"]) <= GIT_OUTPUT_CAP_CHARS
    assert len(packet["git_diff_stat"]) <= GIT_OUTPUT_CAP_CHARS
    assert "dirty-79.txt" in packet["git_status_porcelain"]

    tail_lines = packet["failure_log_tail"].splitlines()
    assert len(tail_lines) == FAILURE_LOG_TAIL_LINES
    assert tail_lines[-1].startswith("line 149:")

    assert len(packet["path_repair_log_tail"].splitlines()) == JSONL_TAIL_LINES
    assert json.loads(packet["path_repair_log_tail"].splitlines()[-1])["n"] == 24
    assert len(packet["failure_recovery_log_tail"].splitlines()) == JSONL_TAIL_LINES
    assert "failed_model_id" not in packet
    assert "bridge_error_code" not in packet


def test_build_diagnostic_packet_includes_model_and_bridge_fields_when_set(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "master"
    _write_tasks(
        root,
        tag,
        [{"id": 1, "title": "T", "status": "pending", "dependencies": [], "paths": []}],
    )
    packet = build_diagnostic_packet(
        root,
        tag=tag,
        kind="verify_failed",
        exit_code=1,
        incident_key="err:1:verify",
        error_text="model error",
        affected_task_ids=[1],
        failed_model_id="composer-2.5",
        bridge_error_code="provider_refusal",
    )
    assert packet["failed_model_id"] == "composer-2.5"
    assert packet["bridge_error_code"] == "provider_refusal"

    omitted = build_diagnostic_packet(
        root,
        tag=tag,
        kind="verify_failed",
        exit_code=1,
        incident_key="err:1:verify",
        error_text="model error",
        affected_task_ids=[1],
        failed_model_id=None,
        bridge_error_code=None,
    )
    assert "failed_model_id" not in omitted
    assert "bridge_error_code" not in omitted


def test_run_recovery_forwards_model_and_bridge_into_packet(tmp_path: Path) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Caller",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    agent = _FakeAgent([_reply("resolved", "fallback worked", task_id=None)])
    factory, _calls = _factory(agent)
    run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="verify_failed",
        exit_code=2,
        incident_key="err:9:verify",
        error_text="ProviderError",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=factory,
        failed_model_id="grok-4.7-high",
        bridge_error_code="rate_limited",
    )
    prompt = agent.prompts[0]
    assert '"failed_model_id": "grok-4.7-high"' in prompt
    assert '"bridge_error_code": "rate_limited"' in prompt


def test_widen_task_paths_appends_under_lock_and_deletes_baseline(tmp_path: Path) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Widen me",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    baseline = commit_baseline_path(root, tag, 9)
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_text(" M src/app.py\n", encoding="utf-8")

    added = widen_task_paths(
        root,
        tag,
        9,
        ["src/foo.py", "src/foo.py", "  src/bar.py  "],
    )
    assert added == ["src/foo.py", "src/bar.py"]

    tasks = load_tag_tasks(resolve_tasks_json_path(root), tag)
    assert tasks[0]["paths"] == ["src/app.py", "src/foo.py", "src/bar.py"]
    assert not baseline.is_file()


@pytest.mark.parametrize(
    "bad_path",
    [
        ".env",
        ".cyclopsctl/tasks/tasks.json",
        "current-handover-prompt.md",
        "update-handover-prompt.md",
    ],
)
def test_widen_task_paths_rejects_forbidden_entries(
    tmp_path: Path,
    bad_path: str,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    tag = "master"
    _write_tasks(
        root,
        tag,
        [{"id": 1, "title": "T", "status": "pending", "dependencies": [], "paths": []}],
    )
    with pytest.raises(TaskStoreValidationError):
        widen_task_paths(root, tag, 1, [bad_path])


def _recovery_config(**overrides: object) -> RecoveryConfig:
    values: dict[str, object] = {"model": "fake-grok", "timeout_seconds": 60}
    values.update(overrides)
    return RecoveryConfig(**values)  # type: ignore[arg-type]


class _Config:
    def __init__(self, recovery: RecoveryConfig) -> None:
        self.recovery = recovery


class _FakeRun:
    def __init__(self, result: str) -> None:
        from cursor_sdk import RunResult

        self.id = "run-recovery"
        self._result = RunResult(
            id="run-recovery",
            agent_id="agent-recovery",
            status="finished",
            result=result,
        )

    def wait(self) -> object:
        return self._result


class _FakeAgent:
    def __init__(self, replies: list[str], *, mutate: Path | None = None) -> None:
        self.agent_id = "agent-recovery"
        self.replies = list(replies)
        self.prompts: list[str] = []
        self._mutate = mutate
        self.closed = False

    def send(self, prompt: str) -> _FakeRun:
        self.prompts.append(prompt)
        if self._mutate is not None:
            tasks = self._mutate / ".cyclopsctl" / "tasks" / "tasks.json"
            tasks.write_text("MUTATED", encoding="utf-8")
            phases = self._mutate / ".cyclopsctl" / "tasks" / "phases.json"
            phases.parent.mkdir(parents=True, exist_ok=True)
            phases.write_text("{mutated}\n", encoding="utf-8")
            state = self._mutate / ".cyclopsctl" / "tasks" / "phase-state.json"
            state.write_text("{mutated}\n", encoding="utf-8")
        reply = self.replies.pop(0)
        return _FakeRun(reply)

    def close(self) -> None:
        self.closed = True


def _factory(agent: _FakeAgent):
    calls: list[dict] = []

    def _make(**kwargs: object) -> _FakeAgent:
        calls.append(dict(kwargs))
        return agent

    return _make, calls


def _reply(action: str, diagnosis: str, paths: list[str] | None = None, task_id: int | None = 9) -> str:
    payload = {
        "action": action,
        "diagnosis": diagnosis,
        "add_paths": paths or [],
        "target_task_id": task_id,
    }
    return json.dumps(payload)


def test_recovery_prompt_template_requires_json_contract() -> None:
    template = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "cyclopsctl"
        / "templates"
        / "recovery-prompt.md"
    )
    text = template.read_text(encoding="utf-8")
    assert "{{ diagnostic_json }}" in text
    assert "widen_paths" in text
    assert "retry_with_fallback_model" in text
    assert ".cyclopsctl/phases/" in text
    assert "tasks.json" in text


def test_run_recovery_disabled_and_capped_skip_agent(tmp_path: Path) -> None:
    agent = _FakeAgent([_reply("halt", "should not run")])
    factory, calls = _factory(agent)
    common = dict(
        tag="master",
        kind="loop_detected",
        exit_code=2,
        incident_key="loop:9:4",
        error_text="ping-pong",
        affected_task_ids=[9],
        agent_factory=factory,
    )
    disabled = run_recovery(
        tmp_path,
        _Config(_recovery_config(enabled=False)),
        incident_attempts={},
        run_attempts=0,
        **common,
    )
    assert disabled.action == "capped"
    assert disabled.diagnosis == "recovery disabled"
    assert disabled.agent_id is None
    assert calls == []

    incident = run_recovery(
        tmp_path,
        _Config(_recovery_config(max_attempts_per_incident=2)),
        incident_attempts={"loop:9:4": 2},
        run_attempts=0,
        **common,
    )
    assert incident.diagnosis == "recovery incident attempt cap reached"

    run_cap = run_recovery(
        tmp_path,
        _Config(_recovery_config(max_attempts_per_run=1)),
        incident_attempts={},
        run_attempts=1,
        **common,
    )
    assert run_cap.diagnosis == "recovery run attempt cap reached"
    assert calls == []
    lines = resolve_recovery_log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3
    assert all(json.loads(line)["action"] == "capped" for line in lines)


def test_run_recovery_actions_and_malformed_repair(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Caller",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    phases = root / ".cyclopsctl" / "tasks" / "phases.json"
    state = root / ".cyclopsctl" / "tasks" / "phase-state.json"
    phases.write_text('{"phases":[]}\n', encoding="utf-8")
    state.write_text('{"ok":true}\n', encoding="utf-8")
    phases_bytes = phases.read_bytes()
    state_bytes = state.read_bytes()
    tasks_before = (root / ".cyclopsctl" / "tasks" / "tasks.json").read_bytes()

    resolved_agent = _FakeAgent(
        [_reply("resolved", "fixed the import", task_id=None)],
        mutate=root,
    )
    factory, calls = _factory(resolved_agent)
    resolved = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="verify_failed",
        exit_code=2,
        incident_key="err:9:verify",
        error_text="ImportError",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=factory,
    )
    assert resolved.action == "resolved"
    assert resolved.agent_id == "agent-recovery"
    assert resolved.run_id == "run-recovery"
    assert calls[0]["setting_sources"] == []
    assert "ImportError" in resolved_agent.prompts[0]
    assert resolved_agent.closed is True
    assert phases.read_bytes() == phases_bytes
    assert state.read_bytes() == state_bytes
    assert (root / ".cyclopsctl" / "tasks" / "tasks.json").read_bytes() == tasks_before

    widen_agent = _FakeAgent(
        [_reply("widen_paths", "needs helper module", ["src/foo.py"], 9)],
        mutate=root,
    )
    widen = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="path_breach",
        exit_code=1,
        incident_key="err:9:paths",
        error_text="breach",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(widen_agent)[0],
    )
    assert widen.action == "widen_paths"
    assert widen.add_paths == ("src/foo.py",)
    tasks = load_tag_tasks(resolve_tasks_json_path(root), tag)
    assert tasks[0]["paths"] == ["src/app.py", "src/foo.py"]
    assert "MUTATED" not in (root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    assert phases.read_bytes() == phases_bytes

    repair_agent = _FakeAgent(
        [
            "not json at all",
            _reply("halt", "cannot fix without a product decision", task_id=None),
        ]
    )
    halted = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="loop_detected",
        exit_code=2,
        incident_key="loop:9:4",
        error_text="loop",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(repair_agent)[0],
    )
    assert halted.action == "halt"
    assert len(repair_agent.prompts) == 2
    assert "not a valid recovery JSON object" in repair_agent.prompts[1]
    err = capsys.readouterr().err
    assert "cyclopsctl recovery halted: cannot fix without a product decision" in err

    log_lines = resolve_recovery_log_path(root).read_text(encoding="utf-8").splitlines()
    actions = [json.loads(line)["action"] for line in log_lines]
    assert actions == ["resolved", "widen_paths", "halt"]
    facts = load_facts(facts_path(root))
    assert any("recovery" in fact.tags and "halt" in fact.text for fact in facts)


def test_run_recovery_retry_with_fallback_model_explicit_target(tmp_path: Path) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 24,
                "title": "Model task",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    agent = _FakeAgent(
        [
            _reply(
                "retry_with_fallback_model",
                "provider refused content policy",
                [],
                24,
            )
        ]
    )
    result = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="verify_failed",
        exit_code=1,
        incident_key="err:24:verify",
        error_text="ProviderRefusal",
        affected_task_ids=[24],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(agent)[0],
        failed_model_id="composer-2.5",
    )
    assert result.action == "retry_with_fallback_model"
    assert result.target_task_id == 24
    assert result.diagnosis == "provider refused content policy"
    assert result.add_paths == ()


def test_run_recovery_retry_with_fallback_model_defaults_target_task_id(
    tmp_path: Path,
) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Only affected",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    payload = {
        "action": "retry_with_fallback_model",
        "diagnosis": "rate limited on primary model",
        "add_paths": [],
        "target_task_id": None,
    }
    agent = _FakeAgent([json.dumps(payload)])
    result = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="verify_failed",
        exit_code=1,
        incident_key="err:9:verify",
        error_text="RateLimit",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(agent)[0],
    )
    assert result.action == "retry_with_fallback_model"
    assert result.target_task_id == 9


def test_run_recovery_retry_with_fallback_model_applies_add_paths(
    tmp_path: Path,
) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Widen on retry",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    agent = _FakeAgent(
        [
            _reply(
                "retry_with_fallback_model",
                "model failed but task needs one more path",
                ["src/extra.py"],
                9,
            )
        ]
    )
    result = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="verify_failed",
        exit_code=1,
        incident_key="err:9:verify",
        error_text="ModelError",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(agent)[0],
    )
    assert result.action == "retry_with_fallback_model"
    assert result.add_paths == ("src/extra.py",)
    tasks = load_tag_tasks(resolve_tasks_json_path(root), tag)
    assert tasks[0]["paths"] == ["src/app.py", "src/extra.py"]


@pytest.mark.parametrize(
    "affected",
    [
        [],
        [9, 10],
    ],
)
def test_run_recovery_retry_with_fallback_model_rejects_missing_target(
    tmp_path: Path,
    affected: list[int],
) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    tasks = [
        {
            "id": tid,
            "title": f"Task {tid}",
            "status": "in-progress",
            "dependencies": [],
            "paths": ["src/app.py"],
        }
        for tid in (affected or [9, 10])
    ]
    _write_tasks(root, tag, tasks)
    payload = {
        "action": "retry_with_fallback_model",
        "diagnosis": "provider outage",
        "add_paths": [],
        "target_task_id": None,
    }
    agent = _FakeAgent([json.dumps(payload)])
    with pytest.raises(RecoveryReplyError, match="target_task_id is required"):
        run_recovery(
            root,
            _Config(_recovery_config()),
            tag=tag,
            kind="verify_failed",
            exit_code=1,
            incident_key="err:multi:verify",
            error_text="Outage",
            affected_task_ids=affected if affected else [9, 10],
            incident_attempts={},
            run_attempts=0,
            agent_factory=_factory(agent)[0],
        )


def test_run_recovery_halt_suppresses_stderr_when_print_on_halt_false(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Halt silent",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    agent = _FakeAgent([_reply("halt", "stop here", task_id=None)])
    result = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="loop_detected",
        exit_code=2,
        incident_key="loop:9:4",
        error_text="loop",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(agent)[0],
        print_on_halt=False,
    )
    assert result.action == "halt"
    assert capsys.readouterr().err == ""


def test_run_recovery_halt_suppresses_stderr_when_print_on_halt_false(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _git_repo(tmp_path)
    tag = "master"
    _write_tasks(
        root,
        tag,
        [
            {
                "id": 9,
                "title": "Halt silent",
                "status": "in-progress",
                "dependencies": [],
                "paths": ["src/app.py"],
            }
        ],
    )
    agent = _FakeAgent([_reply("halt", "stop here", task_id=None)])
    result = run_recovery(
        root,
        _Config(_recovery_config()),
        tag=tag,
        kind="loop_detected",
        exit_code=2,
        incident_key="loop:9:4",
        error_text="loop",
        affected_task_ids=[9],
        incident_attempts={},
        run_attempts=0,
        agent_factory=_factory(agent)[0],
        print_on_halt=False,
    )
    assert result.action == "halt"
    assert capsys.readouterr().err == ""