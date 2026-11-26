"""Structured replan.jsonl audit logging."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cyclopsctl.phases.replan_log import (
    ReplanLogError,
    append_replan_log,
    resolve_replan_log_path,
)

FIXED_TS = datetime(2026, 3, 15, 12, 0, tzinfo=timezone.utc)
PATCH = {"summary": "trim scope", "ops": []}


def test_resolve_replan_log_path_under_project_root(tmp_path: Path) -> None:
    assert resolve_replan_log_path(tmp_path) == (
        tmp_path / ".cyclopsctl" / "logs" / "replan.jsonl"
    ).resolve()


def test_append_replan_log_gate_line_fields(tmp_path: Path) -> None:
    record = append_replan_log(
        tmp_path,
        tag="master",
        kind="gate",
        gate_id="G1",
        phase="build",
        agent_id="agent-abc",
        run_id="run-xyz",
        raw_patch=PATCH,
        outcome="applied",
        timestamp=FIXED_TS,
    )
    assert record == {
        "time": FIXED_TS.isoformat(),
        "tag": "master",
        "kind": "gate",
        "gate_id": "G1",
        "phase": "build",
        "agent_id": "agent-abc",
        "run_id": "run-xyz",
        "raw_patch": PATCH,
        "outcome": "applied",
    }

    log_path = resolve_replan_log_path(tmp_path)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    on_disk = json.loads(lines[0])
    assert on_disk == record


def test_append_replan_log_stuck_rejected_includes_reason(tmp_path: Path) -> None:
    record = append_replan_log(
        tmp_path,
        tag="feature",
        kind="stuck",
        phase="calibrate",
        raw_patch="not json",
        outcome="rejected",
        rejection_reason="invalid patch shape",
        timestamp=FIXED_TS,
    )
    assert record["kind"] == "stuck"
    assert record["phase"] == "calibrate"
    assert record["outcome"] == "rejected"
    assert record["rejection_reason"] == "invalid patch shape"
    assert "gate_id" not in record


def test_append_does_not_truncate_prior_lines(tmp_path: Path) -> None:
    log_path = resolve_replan_log_path(tmp_path)
    first = append_replan_log(
        tmp_path,
        tag="master",
        kind="gate",
        gate_id="G0",
        raw_patch={"summary": "one", "ops": []},
        outcome="unchanged",
        timestamp=FIXED_TS,
    )
    second = append_replan_log(
        tmp_path,
        tag="master",
        kind="stuck",
        phase="orient",
        raw_patch={"summary": "two", "ops": [{"op": "defer", "id": 3, "reason": "x"}]},
        outcome="rejected",
        rejection_reason="cap",
        timestamp=datetime(2026, 3, 15, 13, 0, tzinfo=timezone.utc),
    )
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0]) == first
    assert json.loads(lines[1]) == second


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {
                "tag": "t",
                "kind": "gate",
                "raw_patch": {},
                "outcome": "applied",
            },
            "gate_id",
        ),
        (
            {
                "tag": "t",
                "kind": "stuck",
                "raw_patch": {},
                "outcome": "applied",
            },
            "phase",
        ),
    ],
)
def test_append_replan_log_requires_context_for_kind(
    tmp_path: Path, kwargs: dict, message: str
) -> None:
    with pytest.raises(ReplanLogError, match=message):
        append_replan_log(tmp_path, **kwargs)