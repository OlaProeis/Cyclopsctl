"""Tests for ``objectives.json`` load/save."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cyclopsctl.iteration_objectives import (
    OBJECTIVES_VERSION,
    BestRecord,
    IterationObjective,
    Measurement,
    ObjectivesCorruptError,
    apply_iteration_measurement,
    failure_streak,
    is_strict_improvement,
    load_objective,
    matching_stop_reason,
    plateau_streak,
    resolve_objectives_path,
    save_objective,
    total_cost,
)

TAG = "master"
AT = "2026-11-30T12:00:00+00:00"


@pytest.fixture
def objectives_path(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return resolve_objectives_path(root)


def _objective(**overrides: object) -> IterationObjective:
    payload: dict[str, object] = {
        "measure": "python score.py",
        "direction": "max",
        "max_attempts": 3,
        "plateau": 2,
        "max_failures": 2,
        "deadline": None,
        "status": "pending",
        "reason": None,
        "barren_plans": 0,
        "measurements": [],
        "best": None,
    }
    payload.update(overrides)
    return IterationObjective(**payload)  # type: ignore[arg-type]


def test_round_trip_save_load(objectives_path: Path) -> None:
    measurement = Measurement(
        n=0,
        ok=True,
        score=0.81,
        parts={"checks": 4},
        log="scores/last.txt",
        at=AT,
        tree=None,
    )
    objective = _objective(
        check="python -m pytest",
        target=0.95,
        deadline="2027-02-10T23:00:00+01:00",
        measurements=[measurement],
        best=BestRecord(n=0, score=0.81, tree="abc123", at=AT),
    )
    save_objective(objectives_path, TAG, objective)

    loaded = load_objective(objectives_path, TAG)
    assert loaded == objective
    assert load_objective(objectives_path, "other") is None

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    assert raw["version"] == OBJECTIVES_VERSION
    stored = raw["tags"][TAG]
    assert stored["maxFailures"] == 2
    assert stored["check"] == "python -m pytest"
    assert stored["target"] == 0.95
    assert stored["measurements"][0]["score"] == 0.81
    assert stored["best"]["tree"] == "abc123"
    assert list(objectives_path.parent.glob(f".{objectives_path.name}.*.tmp")) == []


def test_missing_file_means_no_objective(objectives_path: Path) -> None:
    assert not objectives_path.is_file()
    assert load_objective(objectives_path, TAG) is None


def test_invalid_version_rejected(objectives_path: Path) -> None:
    objectives_path.parent.mkdir(parents=True, exist_ok=True)
    objectives_path.write_text(
        json.dumps({"version": 2, "tags": {}}),
        encoding="utf-8",
    )
    with pytest.raises(ObjectivesCorruptError, match="version"):
        load_objective(objectives_path, TAG)


def test_bad_measurement_score_rejected(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["measurements"] = [
        {
            "n": 0,
            "ok": True,
            "score": "high",
            "parts": {},
            "log": None,
            "at": AT,
            "tree": None,
        }
    ]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="score"):
        load_objective(objectives_path, TAG)


def test_bad_max_failures_rejected(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    del raw["tags"][TAG]["maxFailures"]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="maxFailures"):
        load_objective(objectives_path, TAG)

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["maxFailures"] = 0
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="maxFailures"):
        load_objective(objectives_path, TAG)


def test_check_and_target_validation(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    loaded = load_objective(objectives_path, TAG)
    assert loaded is not None
    assert loaded.check is None
    assert loaded.target is None

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["check"] = None
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="check"):
        load_objective(objectives_path, TAG)

    raw["tags"][TAG]["check"] = "python\n-m pytest"
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="check"):
        load_objective(objectives_path, TAG)

    del raw["tags"][TAG]["check"]
    raw["tags"][TAG]["target"] = None
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="target"):
        load_objective(objectives_path, TAG)

    raw["tags"][TAG]["target"] = 1e309
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="target"):
        load_objective(objectives_path, TAG)


def test_round_trip_with_more_than_20_parts_keys(objectives_path: Path) -> None:
    parts = {f"bench_{i}": round(i * 0.1, 2) for i in range(35)}
    measurement = Measurement(
        n=0,
        ok=True,
        score=0.85,
        parts=parts,
        log=None,
        at=AT,
        tree=None,
    )
    objective = _objective(measurements=[measurement])
    save_objective(objectives_path, TAG, objective)
    loaded = load_objective(objectives_path, TAG)
    assert loaded is not None
    assert loaded.measurements[0].parts == parts


def test_legacy_v1_loads_defaults_and_omits_defaults_on_save(objectives_path: Path) -> None:
    objectives_path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {
        "version": 1,
        "tags": {
            TAG: {
                "measure": "python score.py",
                "direction": "max",
                "maxAttempts": 5,
                "plateau": 3,
                "maxFailures": 2,
                "deadline": None,
                "status": "running",
                "reason": None,
                "barrenPlans": 0,
                "measurements": [
                    {
                        "n": 0,
                        "ok": True,
                        "score": 0.5,
                        "parts": {},
                        "log": None,
                        "at": AT,
                        "tree": "abc123",
                    }
                ],
                "best": {"n": 0, "score": 0.5, "tree": "abc123", "at": AT},
            }
        },
    }
    objectives_path.write_text(json.dumps(legacy), encoding="utf-8")

    loaded = load_objective(objectives_path, TAG)
    assert loaded is not None
    assert loaded.screen is None
    assert loaded.confirm_runs == 1
    assert loaded.min_delta == 0.0
    assert loaded.max_cost is None
    assert loaded.protected_paths == []
    assert loaded.preserve_paths == []
    assert loaded.check_timeout_seconds is None
    assert loaded.screen_timeout_seconds is None
    assert loaded.pivot_after is None
    assert loaded.domain == "default"
    assert loaded.baseline_tree is None
    assert loaded.measurements[0].samples is None
    assert loaded.measurements[0].cost is None
    assert loaded.measurements[0].valid is True
    assert loaded.measurements[0].constraints is None
    assert loaded.measurements[0].hypothesis is None
    assert loaded.measurements[0].strategy is None

    save_objective(objectives_path, TAG, loaded)
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    stored = raw["tags"][TAG]
    for omitted in (
        "screen",
        "confirmRuns",
        "minDelta",
        "maxCost",
        "protectedPaths",
        "preservePaths",
        "checkTimeoutSeconds",
        "screenTimeoutSeconds",
        "pivotAfter",
        "domain",
        "baselineTree",
    ):
        assert omitted not in stored
    for omitted_m in ("samples", "cost", "valid", "constraints", "hypothesis", "strategy"):
        assert omitted_m not in stored["measurements"][0]


def test_round_trip_v2_fields_and_budget_reason(objectives_path: Path) -> None:
    m0 = Measurement(
        n=0,
        ok=True,
        score=0.82,
        parts={"bench": 1},
        log="logs/m0.log",
        at=AT,
        tree="abc123",
        samples=[0.8, 0.82, 0.84],
        cost=1.25,
    )
    m1 = Measurement(
        n=1,
        ok=False,
        error="timeout",
        parts={},
        log="logs/m1.log",
        at=AT,
        tree=None,
        cost=0.75,
    )
    objective = _objective(
        screen="python quick_screen.py",
        confirm_runs=3,
        min_delta=0.05,
        max_cost=2.0,
        status="done",
        reason="budget",
        measurements=[m0, m1],
        best=BestRecord(n=0, score=0.82, tree="abc123", at=AT),
    )
    save_objective(objectives_path, TAG, objective)
    loaded = load_objective(objectives_path, TAG)
    assert loaded == objective

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    stored = raw["tags"][TAG]
    assert stored["screen"] == "python quick_screen.py"
    assert stored["confirmRuns"] == 3
    assert stored["minDelta"] == 0.05
    assert stored["maxCost"] == 2.0
    assert stored["reason"] == "budget"
    assert stored["measurements"][0]["samples"] == [0.8, 0.82, 0.84]
    assert stored["measurements"][0]["cost"] == 1.25
    assert "samples" not in stored["measurements"][1]
    assert stored["measurements"][1]["cost"] == 0.75


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("screen", None),
        ("screen", ""),
        ("screen", "python\nscreen.py"),
        ("screen", "x" * 401),
        ("confirmRuns", 0),
        ("confirmRuns", -1),
        ("confirmRuns", True),
        ("minDelta", -0.1),
        ("minDelta", True),
        ("maxCost", 0),
        ("maxCost", -1),
        ("maxCost", None),
        ("maxCost", True),
    ],
)
def test_new_objective_field_validation_rejects_invalid(
    objectives_path: Path, key: str, value: object
) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG][key] = value
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match=key):
        load_objective(objectives_path, TAG)


@pytest.mark.parametrize(
    ("ok", "extra", "match"),
    [
        (True, {"samples": []}, "samples"),
        (True, {"samples": [True]}, "samples"),
        (True, {"samples": "not-a-list"}, "samples"),
        (True, {"samples": None}, "samples"),
        (False, {"samples": [1.0]}, "samples"),
        (True, {"cost": -0.5}, "cost"),
        (True, {"cost": True}, "cost"),
        (True, {"cost": None}, "cost"),
        (False, {"cost": -0.1}, "cost"),
        (False, {"cost": False}, "cost"),
    ],
)
def test_new_measurement_field_validation_rejects_invalid(
    objectives_path: Path, ok: bool, extra: dict[str, object], match: str
) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    record: dict[str, object] = {
        "n": 0,
        "ok": ok,
        "parts": {},
        "log": None,
        "at": AT,
        "tree": None,
    }
    if ok:
        record["score"] = 1.0
    else:
        record["error"] = "failed"
    record.update(extra)
    raw["tags"][TAG]["measurements"] = [record]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match=match):
        load_objective(objectives_path, TAG)


def test_is_strict_improvement_with_min_delta() -> None:
    best = BestRecord(n=0, score=10.0, tree="abc123", at=AT)
    assert is_strict_improvement("max", 0.0, None, min_delta=5.0) is True
    assert is_strict_improvement("min", 100.0, None, min_delta=5.0) is True

    assert is_strict_improvement("max", 10.5, best, min_delta=0.5) is False
    assert is_strict_improvement("max", 10.51, best, min_delta=0.5) is True

    assert is_strict_improvement("min", 9.5, best, min_delta=0.5) is False
    assert is_strict_improvement("min", 9.49, best, min_delta=0.5) is True


def test_total_cost_sums_ok_and_failed_measurements() -> None:
    assert total_cost([]) == 0.0
    measurements = [
        Measurement(n=0, ok=True, score=1.0, at=AT, cost=1.5),
        Measurement(n=1, ok=False, error="boom", at=AT, cost=0.25),
        Measurement(n=2, ok=True, score=1.2, at=AT, cost=None),
    ]
    assert total_cost(measurements) == pytest.approx(1.75)


def test_matching_stop_reason_precedence_with_budget() -> None:
    past_deadline = "2026-01-01T00:00:00+00:00"
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    best = BestRecord(n=0, score=10.0, tree="abc123", at=AT)

    # attempts > failures > target > budget > plateau > deadline
    m_ok = Measurement(n=0, ok=True, score=10.0, at=AT, tree="abc123", cost=2.0)
    m_fail = Measurement(n=1, ok=False, error="err", at=AT, cost=3.0)

    obj = _objective(
        max_attempts=2,
        max_failures=1,
        target=10.0,
        max_cost=5.0,
        plateau=1,
        deadline=past_deadline,
        measurements=[m_ok, m_fail],
        best=best,
    )
    assert matching_stop_reason(obj, now=now, best_improved=True) == "attempts"

    obj.max_attempts = 10
    assert matching_stop_reason(obj, now=now, best_improved=True) == "failures"

    obj.max_failures = 10
    assert matching_stop_reason(obj, now=now, best_improved=True) == "target"

    # budget beats plateau and deadline, and includes failed measurement cost (2.0 + 3.0 >= 5.0)
    assert matching_stop_reason(obj, now=now, best_improved=False) == "budget"

    # below budget -> plateau beats deadline
    obj.max_cost = 5.01
    obj.measurements.append(Measurement(n=2, ok=True, score=9.0, at=AT, cost=0.0))
    assert matching_stop_reason(obj, now=now, best_improved=False) == "plateau"

    obj.plateau = 10
    assert matching_stop_reason(obj, now=now, best_improved=False) == "deadline"


def test_round_trip_research_fields(objectives_path: Path) -> None:
    m0 = Measurement(
        n=0,
        ok=True,
        score=0.91,
        parts={"acc": 0.91},
        log="logs/m0.log",
        at=AT,
        tree="abc123",
        valid=False,
        constraints={"no_sorry": False, "builds": True},
        hypothesis="Try rewriting lemma via induction on n",
        strategy="formalize",
    )
    m1 = Measurement(
        n=1,
        ok=False,
        error="check failed",
        parts={},
        log="logs/m1.log",
        at=AT,
        tree=None,
        valid=True,
        hypothesis="Falsify boundary case at n=0",
        strategy="falsify",
    )
    objective = _objective(
        protected_paths=["bench/**", "eval/harness.py"],
        preserve_paths=["notes/*.md", "artifacts/**"],
        check_timeout_seconds=120,
        screen_timeout_seconds=45,
        pivot_after=3,
        domain="lean",
        baseline_tree="deadbeef",
        measurements=[m0, m1],
    )
    save_objective(objectives_path, TAG, objective)
    loaded = load_objective(objectives_path, TAG)
    assert loaded == objective

    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    stored = raw["tags"][TAG]
    assert stored["protectedPaths"] == ["bench/**", "eval/harness.py"]
    assert stored["preservePaths"] == ["notes/*.md", "artifacts/**"]
    assert stored["checkTimeoutSeconds"] == 120
    assert stored["screenTimeoutSeconds"] == 45
    assert stored["pivotAfter"] == 3
    assert stored["domain"] == "lean"
    assert stored["baselineTree"] == "deadbeef"
    assert stored["measurements"][0]["valid"] is False
    assert stored["measurements"][0]["constraints"] == {"no_sorry": False, "builds": True}
    assert stored["measurements"][0]["hypothesis"] == "Try rewriting lemma via induction on n"
    assert stored["measurements"][0]["strategy"] == "formalize"
    assert "valid" not in stored["measurements"][1]
    assert stored["measurements"][1]["hypothesis"] == "Falsify boundary case at n=0"
    assert stored["measurements"][1]["strategy"] == "falsify"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("protectedPaths", None),
        ("protectedPaths", "bench/**"),
        ("protectedPaths", [""]),
        ("protectedPaths", ["bench\\score.py"]),
        ("protectedPaths", ["/etc/passwd"]),
        ("protectedPaths", ["C:/bench/score.py"]),
        ("protectedPaths", ["../outside.py"]),
        ("protectedPaths", [f"f_{i}.py" for i in range(51)]),
        ("preservePaths", None),
        ("preservePaths", [".git/config"]),
        ("preservePaths", [".cyclopsctl/tasks/**"]),
        ("checkTimeoutSeconds", None),
        ("checkTimeoutSeconds", 0),
        ("checkTimeoutSeconds", -5),
        ("checkTimeoutSeconds", True),
        ("screenTimeoutSeconds", None),
        ("screenTimeoutSeconds", 0),
        ("screenTimeoutSeconds", False),
        ("pivotAfter", None),
        ("pivotAfter", 0),
        ("pivotAfter", True),
        ("domain", None),
        ("domain", "science"),
        ("domain", 1),
        ("baselineTree", None),
        ("baselineTree", ""),
        ("baselineTree", "abc 123"),
    ],
)
def test_research_objective_field_validation_rejects_invalid(
    objectives_path: Path, key: str, value: object
) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG][key] = value
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match=key):
        load_objective(objectives_path, TAG)


def test_protected_and_preserve_paths_overlap_rejected(objectives_path: Path) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    raw["tags"][TAG]["protectedPaths"] = ["bench/**", "shared/*.py"]
    raw["tags"][TAG]["preservePaths"] = ["shared/*.py", "notes/**"]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match="protectedPaths and preservePaths"):
        load_objective(objectives_path, TAG)


@pytest.mark.parametrize(
    ("ok", "extra", "match"),
    [
        (True, {"valid": None}, "valid"),
        (True, {"valid": 0}, "valid"),
        (True, {"valid": "false"}, "valid"),
        (True, {"constraints": None}, "constraints"),
        (True, {"constraints": {}}, "constraints"),
        (True, {"constraints": {"": True}}, "constraints"),
        (True, {"constraints": {"ok": 1}}, "constraints"),
        (True, {"constraints": {f"c{i}": True for i in range(51)}}, "constraints"),
        (True, {"hypothesis": None}, "hypothesis"),
        (True, {"hypothesis": ""}, "hypothesis"),
        (True, {"hypothesis": "   "}, "hypothesis"),
        (True, {"hypothesis": "h" * 501}, "hypothesis"),
        (True, {"strategy": None}, "strategy"),
        (True, {"strategy": "random"}, "strategy"),
        (False, {"strategy": "bad"}, "strategy"),
    ],
)
def test_research_measurement_field_validation_rejects_invalid(
    objectives_path: Path, ok: bool, extra: dict[str, object], match: str
) -> None:
    save_objective(objectives_path, TAG, _objective())
    raw = json.loads(objectives_path.read_text(encoding="utf-8"))
    record: dict[str, object] = {
        "n": 0,
        "ok": ok,
        "parts": {},
        "log": None,
        "at": AT,
        "tree": None,
    }
    if ok:
        record["score"] = 1.0
    else:
        record["error"] = "failed"
    record.update(extra)
    raw["tags"][TAG]["measurements"] = [record]
    objectives_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ObjectivesCorruptError, match=match):
        load_objective(objectives_path, TAG)


def test_is_strict_improvement_valid_false_never_improves() -> None:
    best = BestRecord(n=0, score=10.0, tree="abc123", at=AT)
    assert is_strict_improvement("max", 99.0, None, valid=False) is False
    assert is_strict_improvement("max", 99.0, best, valid=False) is False
    assert is_strict_improvement("min", -99.0, best, valid=False) is False


def test_valid_false_measurement_gating_on_best_target_and_streaks() -> None:
    obj = _objective(
        direction="max",
        target=0.9,
        max_attempts=10,
        plateau=2,
        max_failures=2,
        status="running",
    )

    # First, a failure increments failure_streak to 1.
    m_fail = Measurement(n=0, ok=False, error="timeout", at=AT)
    assert apply_iteration_measurement(obj, m_fail) is False
    assert failure_streak(obj.measurements) == 1
    assert plateau_streak(obj.measurements, obj.best) == 0

    # An ok=True, valid=False measurement with score >= target must NOT update best,
    # must NOT hit target, MUST reset failure_streak, and MUST increment plateau_streak.
    m_invalid = Measurement(
        n=1,
        ok=True,
        score=0.99,
        at=AT,
        tree="tree1",
        valid=False,
        constraints={"no_sorry": False},
    )
    assert apply_iteration_measurement(obj, m_invalid, tree="tree1") is False
    assert obj.best is None
    assert obj.status == "running"
    assert obj.reason is None
    assert failure_streak(obj.measurements) == 0
    assert plateau_streak(obj.measurements, obj.best) == 1

    # A second ok=True, valid=False measurement increments plateau_streak to 2 -> triggers plateau stop.
    m_invalid_2 = Measurement(
        n=2,
        ok=True,
        score=1.0,
        at=AT,
        tree="tree2",
        valid=False,
    )
    assert apply_iteration_measurement(obj, m_invalid_2, tree="tree2") is False
    assert obj.best is None
    assert obj.status == "done"
    assert obj.reason == "plateau"
    assert plateau_streak(obj.measurements, obj.best) == 2


def test_round_trip_failure_taxonomy_stage_durations_and_baseline_timeout(
    objectives_path: Path,
) -> None:
    obj = IterationObjective(
        measure="python -m harness.measure_research",
        check="python -m pytest harness/tests/test_harness.py",
        direction="max",
        max_attempts=10,
        plateau=4,
        max_failures=3,
        deadline=None,
        status="stopped",
        reason="baseline_timeout",
        barren_plans=0,
        check_timeout_seconds=180,
        measurements=[
            Measurement(
                n=0,
                ok=False,
                at=AT,
                log=".cyclopsctl/logs/iteration-measure-0.log",
                error="check timed out",
                failure_kind="check_timeout",
                stage_durations={"check": 180.0},
                timeout_seconds=180.0,
            ),
            Measurement(
                n=1,
                ok=False,
                at=AT,
                log=".cyclopsctl/logs/iteration-measure-1.log",
                error="check failed",
                failure_kind="check_nonzero",
                stage_durations={"check": 4.25},
                exit_code=1,
            ),
            Measurement(
                n=2,
                ok=True,
                score=42.5,
                at=AT,
                stage_durations={"check": 8.5, "screen": 2.0, "measure": 15.2},
            ),
        ],
    )
    save_objective(objectives_path, "phase-2", obj)
    loaded = load_objective(objectives_path, "phase-2")
    assert loaded is not None
    assert loaded.status == "stopped"
    assert loaded.reason == "baseline_timeout"
    assert loaded.measurements[0].failure_kind == "check_timeout"
    assert loaded.measurements[0].timeout_seconds == 180.0
    assert loaded.measurements[0].stage_durations == {"check": 180.0}
    assert loaded.measurements[1].failure_kind == "check_nonzero"
    assert loaded.measurements[1].exit_code == 1
    assert loaded.measurements[1].stage_durations == {"check": 4.25}
    assert loaded.measurements[2].stage_durations == {
        "check": 8.5,
        "screen": 2.0,
        "measure": 15.2,
    }


def test_rejects_invalid_failure_kind_and_stage_durations(objectives_path: Path) -> None:
    bad_kind = {
        "measure": "python score.py",
        "direction": "max",
        "maxAttempts": 3,
        "plateau": 2,
        "maxFailures": 2,
        "deadline": None,
        "status": "running",
        "reason": None,
        "barrenPlans": 0,
        "best": None,
        "measurements": [
            {
                "n": 0,
                "ok": False,
                "error": "check failed",
                "failureKind": "bogus_kind",
                "parts": {},
                "log": None,
                "at": AT,
                "tree": None,
            }
        ],
    }
    with pytest.raises(ObjectivesCorruptError, match="failureKind"):
        IterationObjective.from_dict(bad_kind, tag="master")

    bad_durations = dict(bad_kind)
    bad_durations["measurements"] = [
        {
            "n": 0,
            "ok": True,
            "score": 1.0,
            "stageDurations": {"check": -1.0},
            "parts": {},
            "log": None,
            "at": AT,
            "tree": None,
        }
    ]
    with pytest.raises(ObjectivesCorruptError, match="stageDurations"):
        IterationObjective.from_dict(bad_durations, tag="master")


