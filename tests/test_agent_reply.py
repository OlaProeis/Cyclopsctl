"""Tests for multi-part assistant reply assembly and JSON extraction edge cases."""

from __future__ import annotations

import json

from cursor_sdk import RunResult

from cyclopsctl.agent_reply import joined_assistant_text
from cyclopsctl.tasks.parse_prd import (
    extract_json_text,
    parse_tasks_payload,
    parse_tasks_response,
)


def _task(*, task_id: int = 1) -> dict:
    return {
        "id": task_id,
        "title": f"Task {task_id}",
        "description": "d",
        "status": "pending",
        "dependencies": [],
        "priority": "medium",
        "details": "",
        "testStrategy": "",
        "paths": [f"src/task_{task_id}.py"],
    }


def test_joined_assistant_text_concatenates_conversation_parts():
    part_one = '{"tasks": [{"id": 1, "dependencies": '
    part_two = (
        '["2"], "title": "Task 1", "status": "pending", "description": "d", '
        '"details": "", "testStrategy": "", "priority": "medium", '
        '"paths": ["src/t1.py"]}, '
        '{"id": 2, "dependencies": [], "title": "Task 2", "status": "pending", '
        '"description": "d", "details": "", "testStrategy": "", "priority": "medium", '
        '"paths": ["src/t2.py"]}]}'
    )

    class _ConversationRun:
        def conversation_json(self) -> str:
            return json.dumps(
                [
                    {
                        "role": "assistant",
                        "message": {
                            "content": [{"type": "text", "text": part_one}],
                        },
                    },
                    {
                        "role": "assistant",
                        "message": {
                            "content": [{"type": "text", "text": part_two}],
                        },
                    },
                ]
            )

    joined = joined_assistant_text(_ConversationRun())
    assert joined == part_one + part_two
    tasks = parse_tasks_response(joined)
    assert tasks[0]["id"] == 1
    assert tasks[0]["dependencies"] == ["2"]
    assert tasks[1]["id"] == 2


def test_joined_assistant_text_falls_back_to_run_result():
    payload = json.dumps({"tasks": [_task()]})
    result = RunResult(
        id="run-1",
        agent_id="agent-1",
        status="finished",
        result=payload,
    )
    assert joined_assistant_text(result) == payload


def _conversation(parts: list[str]) -> str:
    return json.dumps(
        [
            {
                "role": "assistant",
                "message": {"content": [{"type": "text", "text": part}]},
            }
            for part in parts
        ]
    )


def test_overlapping_boundary_token_joins_without_doubling():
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
        '"dependencies":["1","'
        + boundary
    )
    part_two = boundary + '3"]}]}'

    class _Run:
        def conversation_json(self) -> str:
            return _conversation([part_one, part_two])

    joined = joined_assistant_text(_Run())
    assert joined == part_one + '3"]}]}'
    assert '2","2"' not in joined
    tasks = parse_tasks_payload(json.loads(joined))
    assert [task["id"] for task in tasks] == [1, 2, 3, 4]
    assert tasks[3]["dependencies"] == ["1", "2", "3"]


def test_short_punctuation_overlap_is_not_collapsed():
    left = '{"a":"'
    right = '","b":1}'

    class _Run:
        def conversation_json(self) -> str:
            return _conversation([left, right])

    assert joined_assistant_text(_Run()) == left + right


def test_extract_json_text_prefers_tasks_object_over_dependency_array():
    noise = '["99","66"] appears before the real payload '
    part_one = noise + '{"tasks": [{"id": 1, "dependencies": '
    part_two = (
        '["2"], "title": "Task 1", "status": "pending"}, '
        '{"id": 2, "title": "Task 2", "status": "pending"}]}'
    )
    joined = part_one + part_two

    json_text = extract_json_text(joined)
    payload = json.loads(json_text)
    assert "tasks" in payload
    assert isinstance(payload["tasks"][0], dict)
    assert payload["tasks"][0]["dependencies"] == ["2"]