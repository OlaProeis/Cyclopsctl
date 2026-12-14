"""Tests for native PRD parsing via Cursor SDK (phase-5 task 4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cursor_sdk import ModelSelection, RunResult, SDKModel

from cyclopsctl.phases.definitions import load_phases_definitions, resolve_phases_json_path
from cyclopsctl.project_setup import LAST_PARSED_PRD_REL, load_last_parsed_prd
from cyclopsctl.tasks.native_backend import NativeTaskBackend
from cyclopsctl.tasks.models import detect_sonnet_model, resolve_parse_model
from cyclopsctl.config import CloudConfig
from cyclopsctl.tasks.parse_prd import (
    CloudAssessment,
    ParsePrdConfig,
    ParsePrdError,
    ParsePrdResult,
    _normalize_task_record,
    build_report_from_parsed_tasks,
    extract_json_text,
    load_parse_prd_template,
    parse_prd_with_cursor,
    parse_tasks_payload,
    parse_tasks_response,
    remap_tasks_for_append,
    render_cloud_task_rules,
    render_parse_prd_prompt,
    render_repair_prompt,
    persist_parsed_tasks,
    validate_cloud_marking,
    validate_parsed_tasks,
)

_PARSE_PROMPT_BASELINE_FIXTURE = (
    Path(__file__).resolve().parent / "fixtures" / "parse_prd_prompt_baseline.txt"
)
from cyclopsctl.tasks.store import (
    TaskStore,
    TaskStoreValidationError,
    ensure_native_layout,
    load_tasks_document,
)


def _sample_task(task_id: int, *, status: str = "pending") -> dict:
    return {
        "id": task_id,
        "title": f"Task {task_id}",
        "description": "desc",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "high",
        "dependencies": [] if task_id == 1 else [str(task_id - 1)],
        "status": status,
        "paths": [f"src/task_{task_id}.py"],
    }


def _tasks_json(tasks: list[dict]) -> str:
    return json.dumps({"tasks": tasks})


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prd.md").write_text("# Sample PRD\n\nBuild a widget.\n", encoding="utf-8")
    return root.resolve()


class _FakeRun:
    def __init__(self, *, result: str) -> None:
        self.id = "run-1"
        self._result = result

    def wait(self) -> RunResult:
        return RunResult(
            id=self.id,
            agent_id="agent-1",
            status="finished",
            result=self._result,
        )


class _FakeAgent:
    def __init__(self) -> None:
        self.agent_id = "agent-1"
        self.sent: list[str] = []
        self.closed = False

    def send(self, prompt: str) -> _FakeRun:
        self.sent.append(prompt)
        raise AssertionError("use fake_send_fn in tests")

    def close(self) -> None:
        self.closed = True


def _make_sdk_mocks(responses: list[str]):
    remaining = list(responses)
    agents: list[_FakeAgent] = []
    prompts: list[str] = []

    def fake_create(**_kwargs: object) -> _FakeAgent:
        agent = _FakeAgent()
        agents.append(agent)
        return agent

    def fake_send(agent: _FakeAgent, prompt: str) -> _FakeRun:
        agent.sent.append(prompt)
        prompts.append(prompt)
        if not remaining:
            raise AssertionError("no more fake responses")
        return _FakeRun(result=remaining.pop(0))

    return fake_create, fake_send, agents, prompts


def test_load_parse_prd_template_contains_placeholders():
    template = load_parse_prd_template()
    assert "{{PRD_CONTENT}}" in template
    assert "{{MAX_TASKS_SUFFIX}}" in template
    assert "{{cloud_task_rules}}" in template
    assert "{{phase_rules}}" in template
    assert "{{phase_field_rule}}" in template
    assert "{{phase_output_clause}}" in template
    assert "What ONE task is" in template
    assert "JSON" in template


def test_render_parse_prd_prompt_without_cap(project_root: Path):
    prd = project_root / "prd.md"
    prompt = render_parse_prd_prompt(prd_content=prd.read_text(encoding="utf-8"))
    assert "Build a widget." in prompt
    assert "Do not produce more than" not in prompt
    assert "{{PRD_CONTENT}}" not in prompt
    assert "{{MAX_TASKS_SUFFIX}}" not in prompt


def test_render_parse_prd_prompt_with_max_cap(project_root: Path):
    prd = project_root / "prd.md"
    prompt = render_parse_prd_prompt(
        prd_content=prd.read_text(encoding="utf-8"),
        max_tasks=7,
    )
    assert "Build a widget." in prompt
    assert "Do not produce more than **7** parent tasks" in prompt
    assert "{{PRD_CONTENT}}" not in prompt
    assert "{{MAX_TASKS_SUFFIX}}" not in prompt


def test_render_parse_prd_prompt_mark_tasks_true_includes_cloud_rules(project_root: Path):
    prd = project_root / "prd.md"
    prompt = render_parse_prd_prompt(
        prd_content=prd.read_text(encoding="utf-8"),
        mark_tasks=True,
        cloud_max_tasks=5,
    )
    assert "Ubuntu" in prompt
    assert "Windows" in prompt
    assert "cloudAssessment" in prompt
    assert "5" in prompt
    assert "Do not mark more than **5** cloud tasks" in prompt


def test_render_parse_prd_prompt_allow_phases_false_forbids_phases(project_root: Path):
    prd = project_root / "prd.md"
    prompt = render_parse_prd_prompt(
        prd_content=prd.read_text(encoding="utf-8"),
        allow_phases=False,
    )
    assert "Do not emit a top-level `phases` array" in prompt
    assert "Never emit gates as tasks" not in prompt


def test_render_parse_prd_prompt_mark_tasks_false_matches_baseline(project_root: Path):
    prd = project_root / "prd.md"
    prompt = render_parse_prd_prompt(
        prd_content=prd.read_text(encoding="utf-8"),
        mark_tasks=False,
    )
    baseline = _PARSE_PROMPT_BASELINE_FIXTURE.read_text(encoding="utf-8")
    assert prompt == baseline
    for forbidden in ("Ubuntu", "cloudAssessment", "executor"):
        assert forbidden not in prompt


def test_render_cloud_task_rules_substitutes_max_tasks():
    rules = render_cloud_task_rules(3)
    assert "3" in rules
    assert "{{max_tasks}}" not in rules


def test_render_repair_prompt_includes_error_and_response():
    repair = render_repair_prompt(
        invalid_response='{"broken": true}',
        error_message="missing tasks array",
    )
    assert "missing tasks array" in repair
    assert '{"broken": true}' in repair
    assert "Return corrected JSON only" in repair
    assert "Nested arrays and objects are not the document." in repair
    assert "Backslash and quotes inside strings must be JSON escapes." in repair
    assert "Markdown \\`" in repair
    assert "Paths stay forward-slash." in repair
    assert "`warnings` may appear before or after `tasks`." in repair


def test_extract_json_text_from_markdown_fence():
    payload = _tasks_json([_sample_task(1)])
    wrapped = f"Here is the output:\n```json\n{payload}\n```\n"
    assert extract_json_text(wrapped) == payload


def test_extract_json_text_from_bare_object():
    payload = _tasks_json([_sample_task(1), _sample_task(2)])
    assert extract_json_text(payload) == payload


def test_extract_json_text_decodes_leading_object_and_ignores_trailing_prose():
    payload = _tasks_json([_sample_task(1)])
    assert extract_json_text(payload + "\n\nDone. {\"not\": \"the document\"}") == payload


_ILLEGAL_ESCAPE = "Win32 call \\`X\\` failed"


def _warning_object() -> str:
    return (
        '{"prdExcerpt":"Use a concrete path.",'
        '"reason":"The module is unnamed.",'
        '"choices":["Put it in src/a.py.","Put it in src/b.py."],'
        '"taskIds":[1]}'
    )


def _plain_task_object(*, task_id: int = 1, details: str = "ok") -> str:
    return (
        f'{{"id":{task_id},"title":"T","description":"d","status":"pending",'
        '"dependencies":[],"priority":"medium",'
        f'"details":"{details}",'
        '"testStrategy":"","paths":["src/a.py"]}'
    )


def _assert_invalid_escape(document: str) -> str:
    with pytest.raises(ParsePrdError) as exc_info:
        parse_tasks_response(document)
    message = str(exc_info.value)
    assert "Invalid \\escape" in message
    assert "line " in message
    assert "column " in message
    assert "near " in message
    return message


def test_warnings_before_tasks_with_illegal_escape_is_not_missing_id():
    document = (
        '{"warnings":['
        + _warning_object()
        + '],"tasks":['
        + _plain_task_object(details=_ILLEGAL_ESCAPE)
        + "]}"
    )
    message = _assert_invalid_escape(document)
    assert "missing id" not in message
    fenced = f"```json\n{document}\n```\n"
    fenced_message = _assert_invalid_escape(fenced)
    assert "missing id" not in fenced_message


def test_tasks_before_warnings_with_illegal_escape_is_not_missing_tasks_array():
    document = (
        '{"tasks":['
        + _plain_task_object()
        + ","
        + _plain_task_object(task_id=2, details=_ILLEGAL_ESCAPE)
        + '],"warnings":['
        + _warning_object()
        + "]}"
    )
    message = _assert_invalid_escape(document)
    assert "must include a tasks array" not in message


def test_broken_object_whose_first_array_is_empty_is_not_an_empty_task_list():
    document = (
        '{"tasks":[{"id":1,"title":"T","description":"d","status":"pending",'
        '"priority":"medium","dependencies":[],'
        f'"details":"{_ILLEGAL_ESCAPE}",'
        '"testStrategy":"","paths":["src/a.py"]}]}'
    )
    message = _assert_invalid_escape(document)
    assert "parsed task list is empty" not in message


def test_prose_keeps_tasks_object_after_warnings_array_and_empty_array():
    payload = _tasks_json([_sample_task(1)])
    text = 'Notes [{"prdExcerpt":"x","reason":"y"}] and [] then ' + payload
    assert json.loads(extract_json_text(text))["tasks"][0]["id"] == 1


def test_validate_parsed_tasks_keeps_non_empty_phase():
    tasks = [
        {
            **_sample_task(1),
            "phase": "  orient  ",
        },
        _sample_task(2),
    ]
    normalized = validate_parsed_tasks(tasks)
    assert normalized[0]["phase"] == "orient"
    assert "phase" not in normalized[1]


def test_validate_parsed_tasks_omits_empty_or_whitespace_phase():
    tasks = [
        {**_sample_task(1), "phase": ""},
        {**_sample_task(2), "phase": "   "},
        _sample_task(3),
    ]
    normalized = validate_parsed_tasks(tasks)
    assert "phase" not in normalized[0]
    assert "phase" not in normalized[1]
    assert "phase" not in normalized[2]


def test_tasks_document_rejects_empty_stored_phase(project_root: Path):
    path = project_root / ".cyclopsctl" / "tasks" / "tasks.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"master": {"tasks": [{**_sample_task(1), "phase": ""}]}}),
        encoding="utf-8",
    )
    with pytest.raises(TaskStoreValidationError, match="phase must be a non-empty"):
        load_tasks_document(path)


def test_validate_parsed_tasks_rejects_non_string_phase():
    tasks = [{**_sample_task(1), "phase": 42}]
    with pytest.raises(TaskStoreValidationError, match="phase must be a string"):
        validate_parsed_tasks(tasks)


def test_parse_tasks_payload_preserves_phase():
    raw = [
        {**_sample_task(1), "phase": "calibrate"},
        _sample_task(2),
    ]
    parsed = parse_tasks_payload({"tasks": raw})
    assert parsed[0]["phase"] == "calibrate"


def test_parse_tasks_response_stores_phase_via_persist(project_root: Path):
    task = {**_sample_task(1), "phase": "discover"}
    payload = _tasks_json([task])
    parsed = parse_tasks_response(f"```json\n{payload}\n```")
    assert parsed[0]["phase"] == "discover"

    ensure_native_layout(project_root)
    store = TaskStore(project_root, backend="native")
    persist_parsed_tasks(store, parsed, tag="master", append=False)
    loaded = store.load_tag_tasks("master")
    assert loaded[0]["phase"] == "discover"


def test_validate_parsed_tasks_requires_sequential_ids():
    tasks = [_sample_task(1), {**_sample_task(2), "id": 3}]
    with pytest.raises(Exception, match="sequential"):
        validate_parsed_tasks(tasks)


def test_validate_parsed_tasks_rejects_invalid_status():
    tasks = [_sample_task(1, status="invalid")]
    with pytest.raises(Exception, match="invalid status"):
        validate_parsed_tasks(tasks)


def test_parse_tasks_payload_accepts_array_or_object():
    tasks = [_sample_task(1), _sample_task(2)]
    assert parse_tasks_payload({"tasks": tasks}) == validate_parsed_tasks(
        tasks, require_paths=True
    )
    assert parse_tasks_payload(tasks) == validate_parsed_tasks(tasks, require_paths=True)


def _cloud_task(task_id: int = 1, **overrides) -> dict:
    base = {
        **_sample_task(task_id),
        "executor": "cloud",
        "executorReason": "needs isolated runtime",
        "needsRepo": True,
        "resultPath": f".cyclopsctl/cloud/results/master/{task_id}.md",
    }
    base.update(overrides)
    return base


def _valid_cloud_assessment() -> dict:
    return {
        "useful": True,
        "reason": "Public web UI checks need a real browser on Linux.",
    }


_UNSET = object()


def _parse_reply_json(
    tasks: list[dict],
    *,
    cloud_assessment: dict | None = _UNSET,
) -> str:
    payload: dict = {"tasks": tasks}
    if cloud_assessment is not _UNSET:
        payload["cloudAssessment"] = cloud_assessment
    return json.dumps(payload)


def test_validate_parsed_tasks_keeps_all_cloud_fields(project_root: Path):
    tasks = [_cloud_task(1)]
    normalized = validate_parsed_tasks(tasks, project_root=project_root)
    row = normalized[0]
    assert row["executor"] == "cloud"
    assert row["executorReason"] == "needs isolated runtime"
    assert row["needsRepo"] is True
    assert row["resultPath"] == ".cyclopsctl/cloud/results/master/1.md"


def test_validate_parsed_tasks_omits_orphan_cloud_fields_without_executor(
    project_root: Path,
):
    tasks = [
        {
            **_sample_task(1),
            "needsRepo": True,
            "executorReason": "orphan",
            "resultPath": "reports/ok.md",
        }
    ]
    normalized = validate_parsed_tasks(tasks, project_root=project_root)
    row = normalized[0]
    assert "executor" not in row
    assert "executorReason" not in row
    assert "needsRepo" not in row
    assert "resultPath" not in row


def test_validate_parsed_tasks_without_cloud_fields_matches_baseline(
    project_root: Path,
):
    tasks = [_sample_task(1), _sample_task(2)]
    normalized = validate_parsed_tasks(tasks, project_root=project_root)
    for row in normalized:
        for key in ("executor", "executorReason", "needsRepo", "resultPath"):
            assert key not in row
    assert normalized == validate_parsed_tasks(
        [_sample_task(1), _sample_task(2)], project_root=project_root
    )


def test_validate_parsed_tasks_rejects_invalid_executor(project_root: Path):
    tasks = [_cloud_task(1, executor="grok")]
    with pytest.raises(TaskStoreValidationError, match="invalid executor"):
        validate_parsed_tasks(tasks, project_root=project_root)


def test_invalid_executor_and_bad_result_path_trigger_repair(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad_executor = _tasks_json([_cloud_task(1, executor="local")])
    bad_result_path = _tasks_json(
        [_cloud_task(1, resultPath="../outside/evil.md")]
    )
    fixed = _parse_reply_json(
        [_cloud_task(1)], cloud_assessment=_valid_cloud_assessment()
    )
    parse_cfg = ParsePrdConfig(
        parse_model="claude-sonnet-4",
        mark_tasks=True,
        cloud_max_tasks=5,
    )

    for invalid in (bad_executor, bad_result_path):
        fake_create, fake_send, agents, prompts = _make_sdk_mocks([invalid, fixed])
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            tag="master",
            config=parse_cfg,
            create_agent=fake_create,
            send_fn=fake_send,
        )
        assert len(agents) == 2
        assert "invalid executor" in prompts[1] or "resultPath" in prompts[1]

    store = TaskStore(project_root, backend="native")
    saved = store.load_tag_tasks("master")
    assert saved[0]["executor"] == "cloud"
    assert saved[0]["needsRepo"] is True
    assert "resultPath" in saved[0]


@pytest.mark.parametrize(
    ("invalid_reply", "rule_fragment", "repaired_reply"),
    [
        (
            _parse_reply_json([_cloud_task(1)]),
            "cloud marking rule (cloudAssessment required)",
            _parse_reply_json(
                [_cloud_task(1)], cloud_assessment=_valid_cloud_assessment()
            ),
        ),
        (
            _parse_reply_json(
                [_cloud_task(1)],
                cloud_assessment={"useful": False, "reason": "Windows-only game."},
            ),
            "cloud marking rule (cloudAssessment.useful)",
            _parse_reply_json(
                [_cloud_task(1)], cloud_assessment=_valid_cloud_assessment()
            ),
        ),
        (
            _parse_reply_json(
                [_cloud_task(1)],
                cloud_assessment={"useful": True, "reason": ""},
            ),
            "cloud marking rule (cloudAssessment.reason)",
            _parse_reply_json(
                [_cloud_task(1)], cloud_assessment=_valid_cloud_assessment()
            ),
        ),
        (
            _parse_reply_json([_cloud_task(1, executorReason="")]),
            "executorReason",
            _parse_reply_json(
                [_cloud_task(1)], cloud_assessment=_valid_cloud_assessment()
            ),
        ),
        (
            _parse_reply_json(
                [_cloud_task(1, executorReason=None)],
                cloud_assessment=_valid_cloud_assessment(),
            ),
            "executorReason",
            _parse_reply_json(
                [_cloud_task(1)], cloud_assessment=_valid_cloud_assessment()
            ),
        ),
    ],
)
def test_cloud_marking_rules_trigger_single_repair(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    invalid_reply: str,
    rule_fragment: str,
    repaired_reply: str,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    fake_create, fake_send, agents, prompts = _make_sdk_mocks(
        [invalid_reply, repaired_reply]
    )
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(
            parse_model="claude-sonnet-4",
            mark_tasks=True,
            cloud_max_tasks=5,
        ),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert len(agents) == 2
    assert len(prompts) == 2
    assert rule_fragment in prompts[1]


def test_cloud_marking_max_tasks_exceeds_cap_triggers_repair(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    invalid = _parse_reply_json(
        [_cloud_task(1), _cloud_task(2), _cloud_task(3)],
        cloud_assessment=_valid_cloud_assessment(),
    )
    repaired = _parse_reply_json(
        [_cloud_task(1), _cloud_task(2)],
        cloud_assessment=_valid_cloud_assessment(),
    )
    fake_create, fake_send, agents, prompts = _make_sdk_mocks([invalid, repaired])
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(
            parse_model="claude-sonnet-4",
            mark_tasks=True,
            cloud_max_tasks=2,
        ),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert len(agents) == 2
    assert "cloud marking rule (max_tasks)" in prompts[1]


def test_cloud_task_when_mark_tasks_false_triggers_repair(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    invalid = _parse_reply_json(
        [_cloud_task(1)],
        cloud_assessment=_valid_cloud_assessment(),
    )
    repaired = _parse_reply_json([_sample_task(1)])
    fake_create, fake_send, agents, prompts = _make_sdk_mocks([invalid, repaired])
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(
            parse_model="claude-sonnet-4",
            mark_tasks=False,
        ),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert len(agents) == 2
    assert "cloud marking rule (mark_tasks disabled)" in prompts[1]


def test_parse_accepts_no_assessment_when_no_cloud_tasks(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    reply = _parse_reply_json([_sample_task(1), _sample_task(2)])
    fake_create, fake_send, agents, prompts = _make_sdk_mocks([reply])
    result = parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert len(agents) == 1
    assert len(prompts) == 1
    assert result == ParsePrdResult(cloud_assessment=None)


def test_valid_cloud_assessment_returned_and_logged_not_in_tasks_json(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    assessment = _valid_cloud_assessment()
    reply = _parse_reply_json([_cloud_task(1)], cloud_assessment=assessment)
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([reply])
    result = parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(
            parse_model="claude-sonnet-4",
            mark_tasks=True,
            cloud_max_tasks=5,
        ),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert result.cloud_assessment == CloudAssessment(
        useful=True,
        reason=assessment["reason"],
    )
    err = capsys.readouterr().err
    assert "cloudAssessment:" in err
    assert assessment["reason"] in err
    store = TaskStore(project_root, backend="native")
    saved = store.load_tag_tasks("master")[0]
    assert "cloudAssessment" not in saved
    doc = load_tasks_document(store.tasks_path)
    raw = json.dumps(doc)
    assert "cloudAssessment" not in raw


def test_validate_cloud_marking_no_cloud_tasks_without_assessment(project_root: Path):
    tasks = validate_parsed_tasks([_sample_task(1)], project_root=project_root)
    validate_cloud_marking(tasks, None, CloudConfig(mark_tasks=False))


def test_parse_tasks_response_success():
    payload = _tasks_json([_sample_task(1), _sample_task(2)])
    parsed = parse_tasks_response(f"```json\n{payload}\n```")
    assert len(parsed) == 2
    assert parsed[0]["id"] == 1


def test_detect_sonnet_model_prefers_claude_sonnet():
    models = [
        SDKModel(id="composer-2.5", display_name="Composer", description="", variants=[]),
        SDKModel(
            id="claude-sonnet-4",
            display_name="Claude Sonnet 4",
            description="",
            variants=[],
        ),
    ]
    selection = detect_sonnet_model(models)
    assert selection is not None
    assert selection.id == "claude-sonnet-4"


def test_resolve_parse_model_explicit_id():
    selection = resolve_parse_model("my-custom-model")
    assert selection == ModelSelection(id="my-custom-model")


def test_resolve_parse_model_auto_uses_composer_when_listed():
    models = [
        SDKModel(
            id="composer-2.5",
            display_name="Composer 2.5",
            description="",
            variants=[],
        ),
        SDKModel(
            id="claude-sonnet-4",
            display_name="Claude Sonnet",
            description="",
            variants=[],
        ),
    ]

    def list_models(**_kwargs: object) -> list[SDKModel]:
        return models

    selection = resolve_parse_model("auto", list_models=list_models)
    assert selection.id == "composer-2.5"


def test_resolve_parse_model_auto_falls_back_without_composer():
    models = [
        SDKModel(
            id="claude-sonnet-4",
            display_name="Claude Sonnet",
            description="",
            variants=[],
        )
    ]

    def list_models(**_kwargs: object) -> list[SDKModel]:
        return models

    selection = resolve_parse_model("auto", list_models=list_models)
    assert selection.id == "composer-2.5"


def test_remap_tasks_for_append_offsets_ids_and_dependencies():
    existing = [_sample_task(1), _sample_task(2)]
    new_tasks = [_sample_task(1), {**_sample_task(2), "dependencies": ["1"]}]
    merged = remap_tasks_for_append(existing, new_tasks)
    assert [task["id"] for task in merged] == [1, 2, 3, 4]
    assert merged[3]["dependencies"] == ["3"]


def test_parse_prd_sends_prompt_as_message_not_sdk_options(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """Bound Agent.send must receive the prompt as the message.

    Passing the agent again shifts the prompt into options, and the SDK
    raises ``dictionary update sequence element #0 has length 1``.
    """
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    payload = _tasks_json([_sample_task(1)])

    class _SdkLikeAgent:
        def __init__(self) -> None:
            self.agent_id = "agent-1"
            self.message: str | None = None
            self.options: object = "unset"
            self.closed = False

        def send(self, message: str, options: object = None) -> _FakeRun:
            self.message = message
            self.options = options
            return _FakeRun(result=payload)

        def close(self) -> None:
            self.closed = True

    agent = _SdkLikeAgent()

    def fake_create(**_kwargs: object) -> _SdkLikeAgent:
        return agent

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
    )

    assert agent.options is None
    assert agent.message is not None
    assert "Sample PRD" in agent.message
    assert agent.closed is True


def test_parse_prd_with_cursor_persists_tasks_and_last_parsed(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    payload = _tasks_json([_sample_task(1), _sample_task(2)])
    fake_create, fake_send, agents, _prompts = _make_sdk_mocks([payload])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    store = TaskStore(project_root, backend="native")
    tasks = store.load_tag_tasks("master")
    assert len(tasks) == 2
    assert tasks[0]["title"] == "Task 1"

    last_parsed = load_last_parsed_prd(project_root)
    assert last_parsed is not None
    assert last_parsed.tag == "master"
    assert last_parsed.path == "prd.md"
    assert (project_root / LAST_PARSED_PRD_REL).is_file()
    assert len(agents) == 1
    assert agents[0].closed is True


def test_parse_prd_with_cursor_append_merges_tasks(project_root: Path, monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    ensure_native_layout(project_root)
    store = TaskStore(project_root, backend="native")
    store.save_tag_tasks([_sample_task(1)], tag="master", merge=True)

    payload = _tasks_json([_sample_task(1)])
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([payload])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        append=True,
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    tasks = store.load_tag_tasks("master")
    assert len(tasks) == 2
    assert tasks[1]["id"] == 2


def test_parse_prd_retries_once_on_invalid_json(project_root: Path, monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = "not json at all"
    good = _tasks_json([_sample_task(1)])
    fake_create, fake_send, agents, prompts = _make_sdk_mocks([bad, good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    assert len(agents) == 2
    assert "Validation error" in prompts[1] or "repair" in prompts[1].lower()
    store = TaskStore(project_root, backend="native")
    assert len(store.load_tag_tasks("master")) == 1


def test_parse_prd_fails_after_second_invalid_response(project_root: Path, monkeypatch):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks(["still bad", "also bad"])

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4"),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert not (project_root / LAST_PARSED_PRD_REL).is_file()


def test_parse_prd_does_not_write_last_parsed_on_validation_failure(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    invalid = json.dumps({"tasks": [{**_sample_task(1), "id": 5}]})
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([invalid, invalid])

    with pytest.raises(ParsePrdError):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4"),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert not (project_root / LAST_PARSED_PRD_REL).is_file()


def test_invalid_phase_and_later_dep_trigger_repair(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    unknown_phase = json.dumps(
        {
            "phases": ["orient"],
            "tasks": [{**_sample_task(1), "phase": "missing", "dependencies": []}],
        }
    )
    later_dep = json.dumps(
        {
            "phases": ["orient", "build"],
            "tasks": [
                {**_sample_task(1), "phase": "orient", "dependencies": ["2"]},
                {**_sample_task(2), "phase": "build", "dependencies": []},
            ],
        }
    )
    repaired = json.dumps(
        {
            "phases": ["orient", "build"],
            "tasks": [
                {**_sample_task(1), "phase": "orient", "dependencies": []},
                {**_sample_task(2), "phase": "build", "dependencies": ["1"]},
            ],
        }
    )

    for invalid in (unknown_phase, later_dep):
        fake_create, fake_send, agents, _prompts = _make_sdk_mocks([invalid, repaired])
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            tag="master",
            config=ParsePrdConfig(parse_model="claude-sonnet-4"),
            create_agent=fake_create,
            send_fn=fake_send,
        )
        assert len(agents) == 2


def test_parse_with_phases_creates_phases_json(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    payload = json.dumps(
        {
            "phases": ["orient", "build"],
            "tasks": [
                {**_sample_task(1), "phase": "orient", "dependencies": []},
                {**_sample_task(2), "phase": "build", "dependencies": ["1"]},
            ],
        }
    )
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([payload])
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    config = load_phases_definitions(project_root, "master")
    assert config is not None
    assert [phase.name for phase in config.phases] == ["orient", "build"]
    assert [phase.gate.id for phase in config.phases] == ["G0", "G1"]
    assert all(phase.gate is not None and phase.gate.replan is True for phase in config.phases)
    assert all(phase.gate is not None and phase.gate.mechanical is None for phase in config.phases)
    tasks = TaskStore(project_root, backend="native").load_tag_tasks("master")
    assert tasks[0]["phase"] == "orient"
    assert tasks[1]["phase"] == "build"


def test_parse_with_phases_disabled_repairs_without_phases_json(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    phased = json.dumps(
        {
            "phases": ["orient"],
            "tasks": [{**_sample_task(1), "phase": "orient", "dependencies": []}],
        }
    )
    plain = json.dumps({"tasks": [_sample_task(1)]})
    fake_create, fake_send, _agents, prompts = _make_sdk_mocks([phased, plain])
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_phases=False),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert "Do not emit a top-level `phases` array" in prompts[0]
    assert "phase rules disabled" in prompts[1]
    assert not resolve_phases_json_path(project_root).is_file()


def test_append_warns_and_keeps_existing_phases(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    phases_path = resolve_phases_json_path(project_root)
    phases_path.parent.mkdir(parents=True)
    original = {
        "master": {
            "phases": [
                {"name": "orient", "gate": {"id": "G0", "replan": True}},
            ]
        }
    }
    phases_path.write_text(json.dumps(original), encoding="utf-8")
    ensure_native_layout(project_root)
    TaskStore(project_root, backend="native").save_tag_tasks(
        [{**_sample_task(1), "phase": "orient", "dependencies": []}],
        tag="master",
        merge=True,
    )

    payload = json.dumps(
        {
            "phases": ["build"],
            "tasks": [{**_sample_task(1), "phase": "orient", "dependencies": []}],
        }
    )
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([payload])
    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        append=True,
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    err = capsys.readouterr().err
    assert "ignoring phases" in err
    saved = json.loads(phases_path.read_text(encoding="utf-8"))
    assert saved == original
    tasks = TaskStore(project_root, backend="native").load_tag_tasks("master")
    assert [task["id"] for task in tasks] == [1, 2]
    assert tasks[1]["phase"] == "orient"


def test_split_reply_persists_object_tasks_and_repair_contains_first_fragment(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    first_fragment = '{"tasks": [{"id": 1, "dependencies": '
    second_fragment = "BROKEN"
    good = _tasks_json([_sample_task(1), _sample_task(2)])
    prompts: list[str] = []

    class _SplitRun(_FakeRun):
        def __init__(self, *, result: str, parts: list[str] | None) -> None:
            super().__init__(result=result)
            self._parts = parts

        def conversation_json(self) -> str:
            if not self._parts:
                return ""
            return json.dumps(
                [
                    {
                        "role": "assistant",
                        "message": {
                            "content": [{"type": "text", "text": part}],
                        },
                    }
                    for part in self._parts
                ]
            )

    queue: list[_SplitRun] = [
        _SplitRun(result=second_fragment, parts=[first_fragment, second_fragment]),
        _SplitRun(result=good, parts=None),
    ]

    def fake_create(**_kwargs: object) -> _FakeAgent:
        return _FakeAgent()

    def fake_send(agent: _FakeAgent, prompt: str) -> _SplitRun:
        agent.sent.append(prompt)
        prompts.append(prompt)
        return queue.pop(0)

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    assert first_fragment in prompts[1]
    tasks = TaskStore(project_root, backend="native").load_tag_tasks("master")
    assert len(tasks) == 2
    assert all(isinstance(task, dict) for task in tasks)
    assert tasks[0]["id"] == 1
    assert tasks[1]["dependencies"] == ["1"]


def test_overlapping_segments_join_before_close_and_repair_sees_first_segment(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    boundary = '2","'
    part_one = (
        '{"tasks":['
        '{"id":1,"title":"Task 1","description":"d","status":"pending",'
        '"priority":"medium","details":"","testStrategy":"","paths":["src/t1.py"],'
        '"dependencies":[]},'
        '{"id":2,"title":"Task 2","description":"d","status":"pending",'
        '"priority":"medium","details":"","testStrategy":"","paths":["src/t2.py"],'
        '"dependencies":["1"]},'
        '{"id":3,"title":"Task 3","description":"d","status":"pending",'
        '"priority":"medium","details":"","testStrategy":"","paths":["src/t3.py"],'
        '"dependencies":["2"]},'
        '{"id":4,"title":"Task 4","description":"d","status":"pending",'
        '"priority":"medium","details":"","testStrategy":"","paths":["src/t4.py"],'
        '"phase":"missing","dependencies":["1","'
        + boundary
    )
    part_two = boundary + '3"]}]}'
    good = _tasks_json([_sample_task(1), _sample_task(2)])
    prompts: list[str] = []

    class _OverlapRun(_FakeRun):
        def __init__(self, *, result: str, parts: list[str] | None) -> None:
            super().__init__(result=result)
            self.closed = False
            self._parts = parts
            self.result = result

        def conversation_json(self) -> str:
            if self.closed:
                raise RuntimeError("GetRunConversation after close")
            if not self._parts:
                return ""
            return json.dumps(
                [
                    {
                        "role": "assistant",
                        "message": {
                            "content": [{"type": "text", "text": part}],
                        },
                    }
                    for part in self._parts
                ]
            )

    class _OverlapAgent(_FakeAgent):
        def __init__(self) -> None:
            super().__init__()
            self.run: _OverlapRun | None = None

        def close(self) -> None:
            super().close()
            if self.run is not None:
                self.run.closed = True

    queue: list[_OverlapRun] = [
        _OverlapRun(result=part_two, parts=[part_one, part_two]),
        _OverlapRun(result=good, parts=None),
    ]

    def fake_create(**_kwargs: object) -> _OverlapAgent:
        return _OverlapAgent()

    def fake_send(agent: _OverlapAgent, prompt: str) -> _OverlapRun:
        agent.sent.append(prompt)
        prompts.append(prompt)
        run = queue.pop(0)
        agent.run = run
        return run

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    assert part_one.startswith('{"tasks":[{"id":1,"title":"Task 1"')
    assert part_one[:40] in prompts[1]
    assert '2","2"' not in prompts[1]
    assert "Invalid \\escape" not in prompts[1]
    stored = TaskStore(project_root, backend="native").load_tag_tasks("master")
    assert [task["id"] for task in stored] == [1, 2]


def test_invalid_escape_repair_quotes_decoder_error(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = (
        '{"warnings":['
        + _warning_object()
        + '],"tasks":['
        + _plain_task_object(details=_ILLEGAL_ESCAPE)
        + "]}"
    )
    good = _tasks_json([_sample_task(1)])
    _fake_create, fake_send, _agents, prompts = _make_sdk_mocks([bad, good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=_fake_create,
        send_fn=fake_send,
    )

    repair = prompts[1]
    assert "Invalid \\escape" in repair
    assert "line " in repair
    assert "column " in repair
    assert "near " in repair
    assert "missing id" not in repair
    assert "must include a tasks array" not in repair
    assert "Nested arrays and objects are not the document." in repair
    assert "Markdown \\`" in repair
    assert "Paths stay forward-slash." in repair
    assert bad in repair


def test_native_backend_parse_prd_delegates(project_root: Path, monkeypatch):
    captured: dict[str, object] = {"invoked": False}

    def stub_parse(
        root: Path,
        prd: Path,
        *,
        tag: str | None = None,
        append: bool = False,
        **_kwargs: object,
    ) -> None:
        captured["invoked"] = True
        captured["tag"] = tag
        captured["append"] = append
        ensure_native_layout(root)
        TaskStore(root, backend="native").save_tag_tasks(
            [_sample_task(1)],
            tag=tag or "master",
            merge=True,
        )

    monkeypatch.setattr(
        "cyclopsctl.tasks.parse_prd.parse_prd_with_cursor",
        stub_parse,
    )

    backend = NativeTaskBackend()
    backend.parse_prd(
        project_root,
        project_root / "prd.md",
        tag="master",
        append=True,
    )

    assert captured["invoked"] is True
    assert captured["tag"] == "master"
    assert captured["append"] is True
    store = TaskStore(project_root, backend="native")
    assert len(store.load_tag_tasks("master")) == 1


def test_report_parse_outcome_shows_capabilities_assessment_and_cloud_tasks(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    assessment = _valid_cloud_assessment()
    tasks = [
        _cloud_task(1, title="First cloud check", executorReason="browser on Linux"),
        _cloud_task(2, title="Second cloud check", executorReason="remote GPU"),
        _sample_task(3),
    ]
    reply = _parse_reply_json(tasks, cloud_assessment=assessment)
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([reply])
    result = parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(
            parse_model="claude-sonnet-4",
            mark_tasks=True,
            cloud_max_tasks=5,
        ),
        create_agent=fake_create,
        send_fn=fake_send,
    )
    assert result.cloud_assessment is not None

    from cyclopsctl.bootstrap import report_after_successful_parse

    report_after_successful_parse(
        project_root,
        "master",
        result.cloud_assessment,
    )
    err = capsys.readouterr().err
    assert "Queue needs:" in err
    assert assessment["reason"] in err
    assert f"Cloud assessment: useful=True - {assessment['reason']}" in err
    assert "task 1: First cloud check - browser on Linux" in err
    assert "task 2: Second cloud check - remote GPU" in err
    assert err.index("task 1:") < err.index("task 2:")


def test_report_parse_outcome_assessment_only_without_queue_needs(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    assessment = {"useful": False, "reason": "Windows-only stack."}
    reply = _parse_reply_json([_sample_task(1), _sample_task(2)], cloud_assessment=assessment)
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([reply])
    result = parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(
            parse_model="claude-sonnet-4",
            mark_tasks=False,
        ),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    from cyclopsctl.bootstrap import report_after_successful_parse

    report_after_successful_parse(
        project_root,
        "master",
        result.cloud_assessment,
    )
    err = capsys.readouterr().err
    assert "Queue needs:" not in err
    assert "Cloud assessment: useful=False - Windows-only stack." in err


def test_normalize_task_record_valid_tier(project_root: Path) -> None:
    raw = {**_sample_task(1), "modelTier": "High"}
    out = _normalize_task_record(raw, index=0, project_root=project_root)
    assert out["modelTier"] == "high"


def test_normalize_task_record_invalid_tier_raises(project_root: Path) -> None:
    raw = {**_sample_task(1), "modelTier": "critical"}
    with pytest.raises(TaskStoreValidationError, match="invalid modelTier"):
        _normalize_task_record(raw, index=0, project_root=project_root)


def test_build_report_all_tiers_set() -> None:
    tasks = [
        {**_sample_task(1), "modelTier": "low", "tierReason": "a"},
        {**_sample_task(2), "modelTier": "medium", "tierReason": "b"},
        {**_sample_task(3), "modelTier": "high", "tierReason": "c"},
    ]
    report = build_report_from_parsed_tasks(tasks, tag="master")
    assert report is not None
    assert report["meta"] == {"source": "parse-prd", "tag": "master"}
    analysis = report["complexityAnalysis"]
    assert len(analysis) == 3
    for row in analysis:
        assert "taskId" in row
        assert row["modelTier"] in {"low", "medium", "high"}
        assert row["oversized"] is False


def test_build_report_missing_tier_returns_none() -> None:
    tasks = [
        {**_sample_task(1), "modelTier": "low"},
        _sample_task(2),
    ]
    assert build_report_from_parsed_tasks(tasks, tag="master") is None


def test_parse_prd_auto_saves_report(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    saved: list[tuple[dict, str | None]] = []

    class _TrackingStore(TaskStore):
        def save_complexity_report(
            self,
            data: dict,
            override: Path | None = None,
            *,
            tag: str | None = None,
        ) -> None:
            saved.append((data, tag))
            return super().save_complexity_report(data, override=override, tag=tag)

    monkeypatch.setattr("cyclopsctl.tasks.parse_prd.TaskStore", _TrackingStore)

    t1 = {**_sample_task(1), "modelTier": "low", "tierReason": "small change"}
    t2 = {**_sample_task(2), "modelTier": "medium", "tierReason": "moderate"}
    payload = _tasks_json([t1, t2])
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([payload])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    assert len(saved) == 1
    report, tag = saved[0]
    assert tag == "master"
    assert report["meta"] == {"source": "parse-prd", "tag": "master"}
    assert len(report["complexityAnalysis"]) == 2
    assert report["complexityAnalysis"][0]["modelTier"] == "low"
    assert report["complexityAnalysis"][0]["reasoning"] == "small change"


def test_parse_prd_no_report_when_incomplete(
    project_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    saved: list[object] = []

    class _TrackingStore(TaskStore):
        def save_complexity_report(self, data, override=None, *, tag=None) -> None:
            saved.append(data)
            return super().save_complexity_report(data, override=override, tag=tag)

    monkeypatch.setattr("cyclopsctl.tasks.parse_prd.TaskStore", _TrackingStore)

    t1 = {**_sample_task(1), "modelTier": "low"}
    t2 = _sample_task(2)
    payload = _tasks_json([t1, t2])
    fake_create, fake_send, _agents, _prompts = _make_sdk_mocks([payload])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        tag="master",
        config=ParsePrdConfig(parse_model="claude-sonnet-4"),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    assert saved == []
