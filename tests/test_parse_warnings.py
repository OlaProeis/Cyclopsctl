"""Validate parse warnings and normalize task paths (parallel PRD task 3)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from cyclopsctl.project_setup import (
    LAST_PARSED_PRD_REL,
    NewTagPipelineConfig,
    NewTagPipelineState,
    run_new_tag_pipeline,
)
from cyclopsctl.tasks.native_backend import NativeTaskBackend
from cyclopsctl.prd_capabilities import load_capability_choice, prd_content_sha256
from cyclopsctl.tasks.parse_prd import (
    PARSE_WARNINGS_REL,
    ParseCancelled,
    ParsePrdConfig,
    ParsePrdError,
    apply_warning_choice,
    filter_warnings_by_prd,
    interpret_parse_response,
    parse_prd_with_cursor,
    parse_warnings_raw,
    replace_prd_excerpt,
)
from cyclopsctl.tasks.tag_filename import sanitize_tag_filename
from cyclopsctl.tasks.paths import normalize_task_paths, validate_normalize_path_entry
from cyclopsctl.tasks.store import TaskStoreValidationError


def _task(task_id: int = 1, **overrides: object) -> dict:
    base = {
        "id": task_id,
        "title": f"Task {task_id}",
        "description": "desc",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "high",
        "dependencies": [],
        "status": "pending",
        "paths": ["src/foo.py"],
    }
    base.update(overrides)
    return base


def _reply(
    *,
    tasks: list[dict] | None = None,
    warnings: list[dict] | None = None,
) -> str:
    payload: dict = {"tasks": tasks or [_task()]}
    if warnings is not None:
        payload["warnings"] = warnings
    return json.dumps(payload)


PRD_TEXT = "# Sample PRD\n\nBuild a widget.\n"


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prd.md").write_text(PRD_TEXT, encoding="utf-8")
    return root.resolve()


def test_valid_warnings_and_tasks_pass_interpretation(project_root: Path):
    reply = _reply(
        warnings=[
            {
                "prdExcerpt": "Build a widget.",
                "reason": "Scope is underspecified.",
            }
        ],
    )
    tasks, _phases, _assessment, warnings = interpret_parse_response(
        reply,
        project_root=project_root,
        prd_content=PRD_TEXT,
    )
    assert len(tasks) == 1
    assert tasks[0]["paths"] == ["src/foo.py"]
    assert warnings == [
        {
            "prdExcerpt": "Build a widget.",
            "reason": "Scope is underspecified.",
        }
    ]


def test_bad_warning_raises_then_repair_fails_without_persist(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = _reply(warnings=[{"prdExcerpt": "", "reason": "missing excerpt"}])
    still_bad = bad

    class _FakeRun:
        def __init__(self, result: str) -> None:
            self.id = "run-1"
            self._result = result

        def wait(self):
            from cursor_sdk import RunResult

            return RunResult(
                id=self.id,
                agent_id="agent-1",
                status="finished",
                result=self._result,
            )

    class _FakeAgent:
        def __init__(self) -> None:
            self.agent_id = "agent-1"

        def close(self) -> None:
            pass

    queue = [bad, still_bad]
    agents: list[_FakeAgent] = []

    def fake_create(**_kwargs: object) -> _FakeAgent:
        agent = _FakeAgent()
        agents.append(agent)
        return agent

    def fake_send(_agent: _FakeAgent, _prompt: str) -> _FakeRun:
        if not queue:
            raise AssertionError("no more responses")
        return _FakeRun(queue.pop(0))

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4"),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(agents) == 2
    assert not (project_root / LAST_PARSED_PRD_REL).is_file()
    assert not (project_root / ".cyclopsctl" / "tasks" / "tasks.json").is_file()


def test_excerpt_not_in_prd_dropped_without_retry(project_root: Path):
    reply = _reply(
        warnings=[
            {
                "prdExcerpt": "This quote is not in the PRD at all.",
                "reason": "Should be dropped silently.",
            }
        ],
    )
    _tasks, _phases, _assessment, warnings = interpret_parse_response(
        reply,
        project_root=project_root,
        prd_content=PRD_TEXT,
    )
    assert warnings == []


def test_filter_warnings_drops_invalid_excerpt_only():
    kept = filter_warnings_by_prd(
        parse_warnings_raw(
            [
                {
                    "prdExcerpt": "Build a widget.",
                    "reason": "ok",
                },
                {
                    "prdExcerpt": "ghost text",
                    "reason": "drop me",
                },
            ]
        ),
        PRD_TEXT,
    )
    assert len(kept) == 1
    assert kept[0].prd_excerpt == "Build a widget."


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret.py",
        "C:/Windows/foo.py",
        "/etc/passwd",
        "src\\bad.py",
        ".env",
        ".env/local",
        ".cyclopsctl/tasks/tasks.json",
    ],
)
def test_path_validation_rejects_forbidden_entries(bad_path: str):
    with pytest.raises(TaskStoreValidationError):
        validate_normalize_path_entry(bad_path, task_id="1", index=0)


def test_path_list_stores_forward_slashes_deduped():
    paths = normalize_task_paths(
        [
            "src/a.py",
            "src/a.py",
            "src/b.py/",
            "docs/readme.md",
        ],
        task_id=1,
        required=True,
    )
    assert paths == ["src/a.py", "src/b.py", "docs/readme.md"]


class _FakeStdin:
    def __init__(
        self,
        *,
        tty: bool,
        line: str = "",
        lines: list[str] | None = None,
    ) -> None:
        self._tty = tty
        self._line = line
        self._lines = list(lines) if lines is not None else None
        self.reads = 0

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        self.reads += 1
        if not self._tty:
            raise AssertionError("non-TTY parse must not read a confirmation")
        if self._lines is not None:
            if not self._lines:
                return ""
            return self._lines.pop(0)
        return self._line


def _install_parse_agent(monkeypatch: pytest.MonkeyPatch, reply: str, stdin: _FakeStdin):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    monkeypatch.setattr(sys, "stdin", stdin)

    class _FakeRun:
        def __init__(self, result: str) -> None:
            self.id = "run-1"
            self._result = result

        def wait(self):
            from cursor_sdk import RunResult

            return RunResult(
                id=self.id,
                agent_id="agent-1",
                status="finished",
                result=self._result,
            )

    class _FakeAgent:
        agent_id = "agent-1"

        def close(self) -> None:
            pass

    calls = {"n": 0}

    def fake_create(**_kwargs: object) -> _FakeAgent:
        calls["n"] += 1
        return _FakeAgent()

    def fake_send(_agent: _FakeAgent, _prompt: str) -> _FakeRun:
        return _FakeRun(reply)

    return calls, fake_create, fake_send


_WARNING = {
    "prdExcerpt": "Build a widget.",
    "reason": "Scope is underspecified.",
}


def test_empty_warnings_skip_prompt_and_save_tasks(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    stdin = _FakeStdin(tty=True, line="")
    calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(),
        stdin,
    )
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert stdin.reads == 0
    assert calls["n"] == 1
    tasks_path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    assert tasks_path.is_file()
    assert not (project_root / PARSE_WARNINGS_REL).exists()


def test_tty_decline_raises_and_writes_nothing(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    stdin = _FakeStdin(tty=True, line="2\n")
    calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(warnings=[_WARNING]),
        stdin,
    )
    with pytest.raises(ParseCancelled):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            tag="master",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", assume_yes=False),
            create_agent=fake_create,
            send_fn=fake_send,
        )
    assert stdin.reads == 1
    assert calls["n"] == 1
    assert not (project_root / ".cyclopsctl" / "tasks" / "tasks.json").is_file()
    assert not (project_root / PARSE_WARNINGS_REL).exists()


def test_tty_accept_and_assume_yes_record_real_tag(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    tag = "phase/../widget"
    stdin = _FakeStdin(tty=True, line="yes\n")
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(warnings=[_WARNING]),
        stdin,
    )
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag=tag,
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    recorded = project_root / PARSE_WARNINGS_REL / f"{sanitize_tag_filename(tag)}.json"
    payload = json.loads(recorded.read_text(encoding="utf-8"))
    assert payload["tag"] == tag
    assert payload["accepted"] is True
    assert payload["prd"] == "prd.md"
    assert payload["warnings"] == [{**_WARNING, "decision": "leave"}]
    assert (project_root / "prd.md").read_text(encoding="utf-8") == PRD_TEXT
    stored = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    assert "warnings" not in json.dumps(stored.get(tag, stored))

    stdin_yes = _FakeStdin(tty=True, line="no\n")
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(
            warnings=[
                {
                    **_WARNING,
                    "choices": ["Build a clock widget.", "Build a weather widget."],
                    "taskIds": [1],
                }
            ]
        ),
        stdin_yes,
    )
    other = project_root / "other"
    other.mkdir()
    (other / "prd.md").write_text(PRD_TEXT, encoding="utf-8")
    parse_prd_with_cursor(
        other,
        other / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", assume_yes=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert stdin_yes.reads == 0
    assumed = json.loads(
        (other / PARSE_WARNINGS_REL / "master.json").read_text(encoding="utf-8")
    )
    assert assumed["tag"] == "master"
    assert assumed["accepted"] is True
    assert assumed["warnings"][0]["decision"] == "leave"
    assert "choice" not in assumed["warnings"][0]
    assert (other / "prd.md").read_text(encoding="utf-8") == PRD_TEXT
    assert (other / ".cyclopsctl" / "tasks" / "tasks.json").is_file()


def test_non_tty_accepts_without_reading_confirmation(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    stdin = _FakeStdin(tty=False)
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(warnings=[_WARNING]),
        stdin,
    )
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", assume_yes=False),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert stdin.reads == 0
    err = capsys.readouterr().err
    assert "nobody was there to answer" in err
    assert (project_root / PARSE_WARNINGS_REL / "master.json").is_file()


def test_warning_choices_and_task_ids_round_trip(project_root: Path):
    reply = _reply(
        warnings=[
            {
                "prdExcerpt": "Build a widget.",
                "reason": "No widget kind is named.",
                "choices": ["  Build a clock widget.  ", "Build a weather widget."],
                "taskIds": [1],
            }
        ],
    )
    _tasks, _phases, _assessment, warnings = interpret_parse_response(
        reply,
        project_root=project_root,
        prd_content=PRD_TEXT,
    )
    assert warnings == [
        {
            "prdExcerpt": "Build a widget.",
            "reason": "No widget kind is named.",
            "choices": ["Build a clock widget.", "Build a weather widget."],
            "taskIds": [1],
        }
    ]


@pytest.mark.parametrize(
    "extra",
    [
        {"choices": "nope"},
        {"choices": ["", "Build a clock widget."]},
        {"choices": ["Build a widget.", "Build a clock widget."]},
        {"choices": ["a", "b", "c", "d", "e"]},
        {"choices": ["Build a clock widget.", "Build a clock widget."]},
        {"taskIds": ["1"]},
        {"taskIds": [1, 1]},
        {"taskIds": [0]},
        {"taskIds": [True]},
    ],
)
def test_bad_warning_choices_or_task_ids_fail(project_root: Path, extra: dict):
    warning = {
        "prdExcerpt": "Build a widget.",
        "reason": "No widget kind is named.",
        **extra,
    }
    with pytest.raises(ParsePrdError):
        interpret_parse_response(
            _reply(warnings=[warning]),
            project_root=project_root,
            prd_content=PRD_TEXT,
        )


def test_empty_choices_are_omitted(project_root: Path):
    reply = _reply(
        warnings=[
            {
                "prdExcerpt": "Build a widget.",
                "reason": "No widget kind is named.",
                "choices": [],
            }
        ],
    )
    _tasks, _phases, _assessment, warnings = interpret_parse_response(
        reply,
        project_root=project_root,
        prd_content=PRD_TEXT,
    )
    assert "choices" not in warnings[0]


def test_replace_excerpt_ignores_trailing_space_and_crlf():
    updated, changed = replace_prd_excerpt(
        "Build a widget. \r\nNext.\n",
        "Build a widget.",
        "Build a clock widget.",
    )
    assert changed is True
    assert updated == "Build a clock widget.\r\nNext.\n"
    twice, changed_twice = replace_prd_excerpt(
        "Build a widget. And Build a widget.",
        "Build a widget.",
        "Build a clock widget.",
    )
    assert changed_twice is True
    assert twice == "Build a clock widget. And Build a clock widget."


def test_apply_warning_choice_replaces_quote_and_notes_other_tasks():
    warning = {
        "prdExcerpt": "Build a widget.",
        "reason": "No widget kind is named.",
        "taskIds": [1, 2],
    }
    tasks = apply_warning_choice(
        [
            _task(1, details="Build a widget. Keep it small."),
            _task(2, details="Draw the screen."),
        ],
        warning,
        "Build a clock widget.",
    )
    assert tasks[0]["details"] == "Build a clock widget. Keep it small."
    assert tasks[1]["details"] == "Draw the screen.\n\nDecision: Build a clock widget."


def test_tty_enter_leaves_prd_and_saves(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    stdin = _FakeStdin(tty=True, line="\n")
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(warnings=[_WARNING]),
        stdin,
    )
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert stdin.reads == 1
    assert (project_root / "prd.md").read_text(encoding="utf-8") == PRD_TEXT
    recorded = json.loads(
        (project_root / PARSE_WARNINGS_REL / "master.json").read_text(encoding="utf-8")
    )
    assert recorded["warnings"][0]["decision"] == "leave"


def test_tty_choice_rewrites_prd_sentence_and_tasks(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    prd = project_root / "prd.md"
    prd.write_bytes(PRD_TEXT.encode("utf-8"))
    choices_path = project_root / ".cyclopsctl" / "tasks" / "capability-choices.json"
    choices_path.parent.mkdir(parents=True, exist_ok=True)
    choices_path.write_text(
        json.dumps(
            {
                "version": 1,
                "tags": {
                    "master": {
                        "allowPhases": True,
                        "markCloud": False,
                        "prdSha256": "0" * 64,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    warning = {
        "prdExcerpt": "Build a widget.",
        "reason": "No widget kind is named.",
        "choices": ["Build a clock widget.", "Build a weather widget."],
        "taskIds": [1, 2],
    }
    stdin = _FakeStdin(tty=True, lines=["9\n", "1\n"])
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(
            tasks=[
                _task(1, details="Build a widget. Keep it small."),
                _task(2, details="Draw the screen."),
            ],
            warnings=[warning],
        ),
        stdin,
    )
    parse_prd_with_cursor(
        project_root,
        prd,
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert stdin.reads == 2
    assert prd.read_bytes() == b"# Sample PRD\n\nBuild a clock widget.\n"
    stored = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    tasks = stored["master"]["tasks"]
    assert tasks[0]["details"] == "Build a clock widget. Keep it small."
    assert tasks[1]["details"] == "Draw the screen.\n\nDecision: Build a clock widget."
    recorded = json.loads(
        (project_root / PARSE_WARNINGS_REL / "master.json").read_text(encoding="utf-8")
    )
    assert recorded["warnings"][0]["decision"] == "choice"
    assert recorded["warnings"][0]["choice"] == "Build a clock widget."
    choice = load_capability_choice(project_root, "master")
    assert choice is not None
    assert choice.allow_phases is True
    assert choice.mark_cloud is False
    assert choice.prd_sha256 == prd_content_sha256(prd)


def test_tty_choice_preserves_crlf(project_root: Path, monkeypatch: pytest.MonkeyPatch):
    prd = project_root / "prd.md"
    prd.write_bytes(b"# Sample PRD\r\n\r\nBuild a widget.\r\n")
    stdin = _FakeStdin(tty=True, line="1\n")
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(
            tasks=[_task(1, details="Build a widget.")],
            warnings=[
                {
                    "prdExcerpt": "Build a widget.",
                    "reason": "No widget kind is named.",
                    "choices": ["Build a clock widget.", "Build a weather widget."],
                    "taskIds": [1],
                }
            ],
        ),
        stdin,
    )
    parse_prd_with_cursor(
        project_root,
        prd,
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert prd.read_bytes() == b"# Sample PRD\r\n\r\nBuild a clock widget.\r\n"


def test_cancel_on_second_warning_writes_nothing(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    prd = project_root / "prd.md"
    original = "# Sample PRD\n\nBuild a widget.\n\nPick a color.\n"
    prd.write_bytes(original.encode("utf-8"))
    stdin = _FakeStdin(tty=True, lines=["1\n", "n\n"])
    _calls, fake_create, fake_send = _install_parse_agent(
        monkeypatch,
        _reply(
            warnings=[
                {
                    "prdExcerpt": "Build a widget.",
                    "reason": "No widget kind is named.",
                    "choices": ["Build a clock widget.", "Build a weather widget."],
                    "taskIds": [1],
                },
                {
                    "prdExcerpt": "Pick a color.",
                    "reason": "No color is named.",
                    "choices": ["Use red.", "Use blue."],
                    "taskIds": [1],
                },
            ],
        ),
        stdin,
    )
    with pytest.raises(ParseCancelled):
        parse_prd_with_cursor(
            project_root,
            prd,
            tag="master",
            config=ParsePrdConfig(parse_model="claude-sonnet-4"),
            create_agent=fake_create,
            send_fn=fake_send,
        )
    assert prd.read_bytes() == original.encode("utf-8")
    assert not (project_root / ".cyclopsctl" / "tasks" / "tasks.json").is_file()


def _seed_tasks_store(
    root: Path,
    *,
    current_tag: str,
    tags: dict[str, list[dict]],
) -> None:
    tasks_dir = root / ".cyclopsctl" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    document = {name: {"tasks": tasks} for name, tasks in tags.items()}
    (tasks_dir / "tasks.json").write_text(
        json.dumps(document, indent=2) + "\n",
        encoding="utf-8",
    )
    (tasks_dir / "state.json").write_text(
        json.dumps({"currentTag": current_tag}) + "\n",
        encoding="utf-8",
    )


def _install_pipeline_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    def fake_settings(**_kwargs: object) -> object:
        return SimpleNamespace(
            parse_model="composer-test",
            analyze_model="composer-test",
            max_tasks=None,
        )

    def fake_capability(*_args: object, **_kwargs: object) -> object:
        return SimpleNamespace(
            allow_phases=False, mark_cloud=False, allow_iteration=False
        )

    monkeypatch.setattr(
        "cyclopsctl.tasks.bootstrap_model.resolve_bootstrap_tasks_settings",
        fake_settings,
    )
    monkeypatch.setattr(
        "cyclopsctl.prd_capabilities.resolve_prd_capabilities",
        fake_capability,
    )
    monkeypatch.setattr("cyclopsctl.project_setup.load_project_env", lambda _root: None)


def test_decline_after_new_tag_restores_store(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    master_tasks = [_task(1, title="Keep me"), _task(2, title="Also keep")]
    _seed_tasks_store(project_root, current_tag="master", tags={"master": master_tasks})
    _install_pipeline_stubs(monkeypatch)

    handover = project_root / "current-handover-prompt.md"
    handover.write_text("# stub\n", encoding="utf-8")
    report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    ai_context = project_root / "ai-context.md"
    ai_context.write_text("# AI\n", encoding="utf-8")

    backend = NativeTaskBackend()

    def _decline_parse(*_args: object, **_kwargs: object) -> object:
        raise ParseCancelled("declined")

    backend.parse_prd = _decline_parse  # type: ignore[method-assign]

    config = NewTagPipelineConfig(
        current_handover=handover,
        complexity_report=report,
        ai_context=ai_context,
        backend=backend,
        stdin_is_tty=True,
        assume_yes=False,
    )
    state = NewTagPipelineState(create_tag=True)

    with pytest.raises(ParseCancelled):
        run_new_tag_pipeline(
            project_root,
            project_root / "prd.md",
            "phase-2",
            None,
            config,
            state,
        )

    stored = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    assert "phase-2" not in stored
    assert len(stored["master"]["tasks"]) == len(master_tasks)
    assert stored["master"]["tasks"][0]["title"] == "Keep me"
    state_doc = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "state.json").read_text(encoding="utf-8")
    )
    assert state_doc["currentTag"] == "master"
    assert not (project_root / LAST_PARSED_PRD_REL).is_file()


def test_failed_parse_of_a_new_tag_drops_the_copied_tasks(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    master_tasks = [_task(1, title="Already done", status="done")]
    _seed_tasks_store(project_root, current_tag="master", tags={"master": master_tasks})
    _install_pipeline_stubs(monkeypatch)

    handover = project_root / "current-handover-prompt.md"
    handover.write_text("# stub\n", encoding="utf-8")
    report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    ai_context = project_root / "ai-context.md"
    ai_context.write_text("# AI\n", encoding="utf-8")

    backend = NativeTaskBackend()

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("bridge read failed")

    backend.parse_prd = _boom  # type: ignore[method-assign]

    config = NewTagPipelineConfig(
        current_handover=handover,
        complexity_report=report,
        ai_context=ai_context,
        backend=backend,
        stdin_is_tty=False,
        assume_yes=True,
    )
    state = NewTagPipelineState(create_tag=True)

    with pytest.raises(RuntimeError, match="bridge read failed"):
        run_new_tag_pipeline(
            project_root,
            project_root / "prd.md",
            "task-context",
            None,
            config,
            state,
        )

    stored = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    assert "task-context" not in stored
    assert stored["master"]["tasks"][0]["title"] == "Already done"
    state_doc = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "state.json").read_text(encoding="utf-8")
    )
    assert state_doc["currentTag"] == "master"


def test_decline_while_reparse_existing_tag_keeps_tag(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    master_tasks = [_task(1)]
    phase_tasks = [_task(9, title="Phase task")]
    _seed_tasks_store(
        project_root,
        current_tag="master",
        tags={"master": master_tasks, "phase-2": phase_tasks},
    )
    _install_pipeline_stubs(monkeypatch)

    handover = project_root / "current-handover-prompt.md"
    handover.write_text("# stub\n", encoding="utf-8")
    report = project_root / ".cyclopsctl" / "reports" / "complexity-report.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    ai_context = project_root / "ai-context.md"
    ai_context.write_text("# AI\n", encoding="utf-8")

    backend = NativeTaskBackend()

    def _decline_parse(*_args: object, **_kwargs: object) -> object:
        raise ParseCancelled("declined")

    backend.parse_prd = _decline_parse  # type: ignore[method-assign]

    config = NewTagPipelineConfig(
        current_handover=handover,
        complexity_report=report,
        ai_context=ai_context,
        backend=backend,
        stdin_is_tty=True,
        assume_yes=False,
    )
    state = NewTagPipelineState(create_tag=False)

    with pytest.raises(ParseCancelled):
        run_new_tag_pipeline(
            project_root,
            project_root / "prd.md",
            "phase-2",
            None,
            config,
            state,
        )

    stored = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "tasks.json").read_text(encoding="utf-8")
    )
    assert "phase-2" in stored
    assert stored["phase-2"]["tasks"][0]["title"] == "Phase task"
    state_doc = json.loads(
        (project_root / ".cyclopsctl" / "tasks" / "state.json").read_text(encoding="utf-8")
    )
    assert state_doc["currentTag"] == "master"
    assert not (project_root / LAST_PARSED_PRD_REL).is_file()