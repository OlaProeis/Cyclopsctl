"""Iteration objective validation on native PRD parse replies."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from cursor_sdk import RunResult

from cyclopsctl.errors import ParsePrdError
from cyclopsctl.project_setup import LAST_PARSED_PRD_REL
from cyclopsctl.iteration_objectives import (
    IterationObjective,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.tasks.parse_prd import (
    ParsePrdConfig,
    interpret_parse_response,
    parse_prd_with_cursor,
    validate_parse_objective,
)
from cyclopsctl.tasks.store import NATIVE_TASKS_JSON_REL, TaskStore


def _sample_task(task_id: int) -> dict:
    return {
        "id": task_id,
        "title": f"Task {task_id}",
        "description": "desc",
        "details": "details",
        "testStrategy": "pytest",
        "priority": "high",
        "dependencies": [] if task_id == 1 else [str(task_id - 1)],
        "status": "pending",
        "paths": [f"src/task_{task_id}.py"],
    }


def _objective(**overrides: object) -> dict:
    payload: dict = {
        "measure": "python score.py",
        "direction": "max",
    }
    payload.update(overrides)
    return payload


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
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _make_sdk_mocks(responses: list[str]):
    remaining = list(responses)
    prompts: list[str] = []

    def fake_create(**_kwargs: object) -> _FakeAgent:
        return _FakeAgent()

    def fake_send(agent: _FakeAgent, prompt: str) -> _FakeRun:
        del agent
        prompts.append(prompt)
        if not remaining:
            raise AssertionError("no more fake responses")
        return _FakeRun(result=remaining.pop(0))

    return fake_create, fake_send, prompts


@pytest.fixture
def project_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "prd.md").write_text("# Sample PRD\n\nBuild a widget.\n", encoding="utf-8")
    return root.resolve()


def _assert_parse_wrote_nothing(project_root: Path) -> None:
    assert not (project_root / LAST_PARSED_PRD_REL).is_file()
    assert not (project_root / NATIVE_TASKS_JSON_REL).is_file()
    assert not (project_root / ".cyclopsctl/tasks/objectives.json").is_file()


def test_invalid_objective_repairs_once_then_fails(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": {"measure": "python score.py", "direction": "up"},
        }
    )
    fake_create, fake_send, prompts = _make_sdk_mocks([bad, bad])

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(prompts) == 2
    assert "direction must be max or min" in prompts[1]
    _assert_parse_wrote_nothing(project_root)


def test_empty_measure_repairs_once_then_writes_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": {"measure": "", "direction": "max"},
        }
    )
    fake_create, fake_send, prompts = _make_sdk_mocks([bad, bad])

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(prompts) == 2
    assert "measure must be" in prompts[1]
    _assert_parse_wrote_nothing(project_root)


def test_null_target_repairs_once_then_writes_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": {
                "measure": "python score.py",
                "direction": "max",
                "target": None,
            },
        }
    )
    fake_create, fake_send, prompts = _make_sdk_mocks([bad, bad])

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(prompts) == 2
    assert "target must be a finite number" in prompts[1]
    _assert_parse_wrote_nothing(project_root)


def test_iteration_off_rejects_objective_key():
    payload = {"tasks": [_sample_task(1)], "objective": _objective()}
    with pytest.raises(ParsePrdError, match="iteration is off"):
        validate_parse_objective(payload, allow_iteration=False)
    with pytest.raises(ParsePrdError, match="iteration is off"):
        interpret_parse_response(json.dumps(payload), allow_iteration=False)


def test_empty_tasks_invalid_when_iteration_on():
    payload = {"tasks": [], "objective": _objective()}
    with pytest.raises(ParsePrdError, match="non-empty tasks"):
        validate_parse_objective(payload, allow_iteration=True)


def test_iteration_on_requires_objective_object():
    with pytest.raises(ParsePrdError, match="objective object"):
        validate_parse_objective({"tasks": [_sample_task(1)]}, allow_iteration=True)


def test_valid_iteration_reply_persists_tasks_and_objective_atomically(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    """Iteration-on parse writes tasks, objectives.json, and last-parsed together."""
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    good = json.dumps({"tasks": [_sample_task(1)], "objective": _objective()})
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    store = TaskStore(project_root, backend="native")
    assert len(store.load_tag_tasks("master")) == 1
    assert (project_root / LAST_PARSED_PRD_REL).is_file()
    tasks_document = json.loads((project_root / NATIVE_TASKS_JSON_REL).read_text(encoding="utf-8"))
    assert "objective" not in tasks_document
    assert "objective" not in tasks_document["master"]
    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["measure"] == "python score.py"
    assert objective["direction"] == "max"
    assert objective["maxAttempts"] == 3
    assert objective["plateau"] == 2
    assert objective["maxFailures"] == 2
    assert "check" not in objective
    assert "target" not in objective


def _seed_objective(project_root: Path, *, measure: str = "python score.py") -> None:
    save_objective(
        resolve_objectives_path(project_root),
        "master",
        IterationObjective(
            measure=measure,
            direction="max",
            max_attempts=3,
            plateau=2,
            max_failures=2,
            deadline=None,
            status="pending",
            reason=None,
            barren_plans=0,
        ),
    )


def test_persist_failure_writes_neither(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    good = json.dumps({"tasks": [_sample_task(1)], "objective": _objective()})
    fake_create, fake_send, prompts = _make_sdk_mocks([good])

    def fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("stub")

    monkeypatch.setattr("cyclopsctl.tasks.store.write_atomic", fail_write)

    with pytest.raises(OSError, match="stub"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(prompts) == 1
    assert not (project_root / NATIVE_TASKS_JSON_REL).is_file()
    assert not (project_root / ".cyclopsctl/tasks/objectives.json").is_file()
    assert not (project_root / LAST_PARSED_PRD_REL).is_file()


def test_persist_append_existing_objective_skips_model(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    _seed_objective(project_root)

    def fail_send(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("model should not be called")

    with pytest.raises(ParsePrdError, match="Tag master already has an iteration objective"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            append=True,
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=lambda **_kwargs: _FakeAgent(),
            send_fn=fail_send,
        )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    assert stored["tags"]["master"]["measure"] == "python score.py"
    assert not (project_root / NATIVE_TASKS_JSON_REL).is_file()


def test_persist_replace_no_iterate_deletes_objective(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    _seed_objective(project_root, measure="python old.py")
    good = json.dumps({"tasks": [_sample_task(1)]})
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        append=False,
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=False),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    store = TaskStore(project_root, backend="native")
    assert len(store.load_tag_tasks("master")) == 1
    assert not (project_root / ".cyclopsctl/tasks/objectives.json").is_file()


def test_persist_omitted_max_failures_uses_iteration_config_default(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    (project_root / "cyclopsctl.toml").write_text(
        "[iteration]\nmax_failures = 7\n",
        encoding="utf-8",
    )
    good = json.dumps({"tasks": [_sample_task(1)], "objective": _objective()})
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["maxFailures"] == 7
    assert objective["maxAttempts"] == 3
    assert objective["plateau"] == 2


def test_persist_iteration_defaults_from_config_when_all_omitted(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    (project_root / "cyclopsctl.toml").write_text(
        "[iteration]\nmax_attempts = 9\nplateau = 4\nmax_failures = 7\n",
        encoding="utf-8",
    )
    good = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": _objective(check="python -m pytest", target=0.5),
        }
    )
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["maxAttempts"] == 9
    assert objective["plateau"] == 4
    assert objective["maxFailures"] == 7
    assert objective["check"] == "python -m pytest"
    assert objective["target"] == 0.5


def test_valid_screen_confirm_runs_min_delta_max_cost_persist(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    good = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": _objective(
                screen="python screen.py",
                confirmRuns=2,
                minDelta=0.25,
                maxCost=4.5,
            ),
        }
    )
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["screen"] == "python screen.py"
    assert objective["confirmRuns"] == 2
    assert objective["minDelta"] == 0.25
    assert objective["maxCost"] == 4.5


def test_null_screen_repairs_once_then_writes_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": _objective(screen=None, confirmRuns=None, minDelta=None, maxCost=None),
        }
    )
    fake_create, fake_send, prompts = _make_sdk_mocks([bad, bad])

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(prompts) == 2
    assert "screen must be" in prompts[1]
    _assert_parse_wrote_nothing(project_root)


def test_omitted_confirm_min_delta_max_cost_inherit_iteration_config(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    (project_root / "cyclopsctl.toml").write_text(
        "[iteration]\nconfirm_runs = 4\nmin_delta = 0.25\nmax_cost = 9.5\n",
        encoding="utf-8",
    )
    good = json.dumps({"tasks": [_sample_task(1)], "objective": _objective()})
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["confirmRuns"] == 4
    assert objective["minDelta"] == 0.25
    assert objective["maxCost"] == 9.5
    assert "screen" not in objective


def test_valid_research_objective_keys_persist(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    good = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": _objective(
                protectedPaths=["src/score.py"],
                preservePaths=["notes/**"],
                checkTimeoutSeconds=120,
                screenTimeoutSeconds=60,
                pivotAfter=3,
                domain="research",
            ),
        }
    )
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["protectedPaths"] == ["src/score.py"]
    assert objective["preservePaths"] == ["notes/**"]
    assert objective["checkTimeoutSeconds"] == 120
    assert objective["screenTimeoutSeconds"] == 60
    assert objective["pivotAfter"] == 3
    assert objective["domain"] == "research"


def test_omitted_research_keys_inherit_iteration_config(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    (project_root / "cyclopsctl.toml").write_text(
        "\n".join(
            [
                "[iteration]",
                'protected_paths = ["src/locked.py"]',
                'preserve_paths = ["docs/**"]',
                "check_timeout_seconds = 90",
                "screen_timeout_seconds = 30",
                "pivot_after = 2",
                'domain = "lean"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    good = json.dumps({"tasks": [_sample_task(1)], "objective": _objective()})
    fake_create, fake_send, _prompts = _make_sdk_mocks([good])

    parse_prd_with_cursor(
        project_root,
        project_root / "prd.md",
        config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
        create_agent=fake_create,
        send_fn=fake_send,
    )

    stored = json.loads(
        (project_root / ".cyclopsctl/tasks/objectives.json").read_text(encoding="utf-8")
    )
    objective = stored["tags"]["master"]
    assert objective["protectedPaths"] == ["src/locked.py"]
    assert objective["preservePaths"] == ["docs/**"]
    assert objective["checkTimeoutSeconds"] == 90
    assert objective["screenTimeoutSeconds"] == 30
    assert objective["pivotAfter"] == 2
    assert objective["domain"] == "lean"


def test_null_research_keys_repair_once_then_write_nothing(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("CURSOR_API_KEY", "test-key")
    bad = json.dumps(
        {
            "tasks": [_sample_task(1)],
            "objective": _objective(
                protectedPaths=None,
                preservePaths=None,
                checkTimeoutSeconds=None,
                screenTimeoutSeconds=None,
                pivotAfter=None,
                domain=None,
            ),
        }
    )
    fake_create, fake_send, prompts = _make_sdk_mocks([bad, bad])

    with pytest.raises(ParsePrdError, match="repair retry"):
        parse_prd_with_cursor(
            project_root,
            project_root / "prd.md",
            config=ParsePrdConfig(parse_model="claude-sonnet-4", allow_iteration=True),
            create_agent=fake_create,
            send_fn=fake_send,
        )

    assert len(prompts) == 2
    assert "protectedPaths must be" in prompts[1]
    _assert_parse_wrote_nothing(project_root)


def test_task_attempt_rejected_at_parse_time():
    payload = {"tasks": [{**_sample_task(1), "attempt": 1}]}
    with pytest.raises(ParsePrdError, match="attempt"):
        interpret_parse_response(json.dumps(payload), allow_iteration=False)


@pytest.mark.parametrize(
    ("objective", "match"),
    [
        ({"direction": "max"}, "measure"),
        ({"measure": "ok", "direction": "max", "check": ""}, "check"),
        ({"measure": "ok", "direction": "max", "target": True}, "target"),
        ({"measure": "ok", "direction": "max", "maxAttempts": 0}, "maxAttempts"),
        ({"measure": "ok", "direction": "max", "plateau": 1.5}, "plateau"),
        ({"measure": "ok", "direction": "max", "screen": None}, "screen"),
        ({"measure": "ok", "direction": "max", "screen": "a\nb"}, "screen"),
        ({"measure": "ok", "direction": "max", "confirmRuns": None}, "confirmRuns"),
        ({"measure": "ok", "direction": "max", "confirmRuns": 0}, "confirmRuns"),
        ({"measure": "ok", "direction": "max", "minDelta": None}, "minDelta"),
        ({"measure": "ok", "direction": "max", "minDelta": -0.1}, "minDelta"),
        ({"measure": "ok", "direction": "max", "maxCost": None}, "maxCost"),
        ({"measure": "ok", "direction": "max", "maxCost": 0}, "maxCost"),
        ({"measure": "ok", "direction": "max", "protectedPaths": None}, "protectedPaths"),
        ({"measure": "ok", "direction": "max", "protectedPaths": "src"}, "protectedPaths"),
        ({"measure": "ok", "direction": "max", "preservePaths": None}, "preservePaths"),
        (
            {"measure": "ok", "direction": "max", "preservePaths": [".git/**"]},
            "preservePaths",
        ),
        (
            {"measure": "ok", "direction": "max", "checkTimeoutSeconds": None},
            "checkTimeoutSeconds",
        ),
        (
            {"measure": "ok", "direction": "max", "checkTimeoutSeconds": 0},
            "checkTimeoutSeconds",
        ),
        (
            {"measure": "ok", "direction": "max", "screenTimeoutSeconds": True},
            "screenTimeoutSeconds",
        ),
        ({"measure": "ok", "direction": "max", "pivotAfter": None}, "pivotAfter"),
        ({"measure": "ok", "direction": "max", "pivotAfter": 1.5}, "pivotAfter"),
        ({"measure": "ok", "direction": "max", "domain": None}, "domain"),
        ({"measure": "ok", "direction": "max", "domain": "science"}, "domain"),
        (
            {"measure": "ok", "direction": "max", "deadline": "2027-02-10T23:00:00"},
            "deadline",
        ),
        ({"measure": "ok", "direction": "max", "extra": 1}, "unknown keys"),
    ],
)
def test_objective_field_constraints(objective: dict, match: str):
    payload = {"tasks": [_sample_task(1)], "objective": objective}
    with pytest.raises(ParsePrdError, match=match):
        validate_parse_objective(payload, allow_iteration=True)
