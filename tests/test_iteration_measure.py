"""Check-then-measure subprocess runners (injected command stubs)."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from cyclopsctl.iteration import advance_iteration, resolve_iteration_log_path
from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_plan import IterationPlanRun
from cyclopsctl.iteration_measure import (
    CHECK_FAILED,
    MEASURE_TIMED_OUT,
    NO_SCORE,
    SCREEN_FAILED,
    SCREEN_TIMED_OUT,
    IterationMeasureRun,
    _optional_cost,
    parse_measure_payload,
    parse_measure_stdout,
    record_iteration_measurement,
    run_iteration_measure,
)
from cyclopsctl.iteration_tree import snapshot_baseline_tree
from cyclopsctl.iteration_objectives import (
    BestRecord,
    IterationObjective,
    Measurement,
    apply_iteration_measurement,
    failure_streak,
    is_strict_improvement,
    plateau_streak,
    resolve_objectives_path,
    save_objective,
)
from cyclopsctl.tasks.store import resolve_tasks_json_path, save_tasks_document
from cyclopsctl.verification import VerificationResult

_AUDIT_TAG = "master"
_FIXED_CLOCK = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)


def _objective(*, check: str | None = None, screen: str | None = None) -> IterationObjective:
    return IterationObjective(
        measure="python score.py",
        direction="max",
        max_attempts=3,
        plateau=2,
        max_failures=2,
        deadline=None,
        status="pending",
        reason=None,
        barren_plans=0,
        check=check,
        screen=screen,
    )


def _result(
    command: str,
    *,
    exit_code: int | None = 0,
    timed_out: bool = False,
    interrupted: bool = False,
    launch_error: str | None = None,
    tail: str = "",
) -> VerificationResult:
    return VerificationResult(
        command=command,
        exit_code=exit_code,
        duration_seconds=0.1,
        log_path=None,
        output_tail=tail,
        timed_out=timed_out,
        interrupted=interrupted,
        launch_error=launch_error,
    )


def test_check_failure_skips_measure_and_records_check_failed(tmp_path: Path):
    calls: list[str] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        calls.append(command)
        assert kwargs["timeout_seconds"] == 45.0
        assert kwargs["project_root"] == tmp_path
        assert kwargs["log_path"] == tmp_path / ".cyclopsctl" / "logs" / "iteration-measure-0.log"
        return _result(command, exit_code=1, tail="nope")

    run = run_iteration_measure(
        _objective(check="python check.py"),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(measure_timeout_seconds=45),
        runner=runner,
    )

    assert calls == ["python check.py"]
    assert run.error == CHECK_FAILED
    assert run.measure_ran is False
    assert run.check_exit_code == 1
    record = run.failure_record(at="2026-12-02T00:00:00+00:00")
    assert record is not None
    assert record.ok is False
    assert record.error == "check failed"
    assert record.score is None
    assert record.log == ".cyclopsctl/logs/iteration-measure-0.log"


def test_measure_timeout_records_timed_out(tmp_path: Path):
    def runner(command: str, **kwargs: object) -> VerificationResult:
        assert kwargs["timeout_seconds"] == 600.0
        return _result(command, exit_code=None, timed_out=True, tail="hung")

    run = run_iteration_measure(
        _objective(),
        project_root=tmp_path,
        n=2,
        config=IterationConfig(),
        runner=runner,
    )

    assert run.timed_out is True
    assert run.error == MEASURE_TIMED_OUT
    assert run.measure_exit_code is None
    assert run.measure_ran is True
    record = run.failure_record(at="2026-12-02T00:00:00+00:00")
    assert record is not None
    assert record.error == "timed out"
    assert record.n == 2


def test_measure_exit_codes(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        code = 0 if command.endswith("ok") else 3
        return _result(command, exit_code=code, tail='{"score": 1}\n')

    ok = run_iteration_measure(
        IterationObjective(
            measure="python score.py ok",
            direction="max",
            max_attempts=3,
            plateau=2,
            max_failures=2,
            deadline=None,
            status="running",
            reason=None,
            barren_plans=0,
        ),
        project_root=tmp_path,
        n=1,
        config=IterationConfig(measure_timeout_seconds=10),
        runner=runner,
    )
    assert ok.measure_exit_code == 0
    assert ok.error is None
    assert ok.failure_record(at="t") is None
    assert ok.output_tail == '{"score": 1}\n'

    failed = run_iteration_measure(
        _objective(),
        project_root=tmp_path,
        n=1,
        config=IterationConfig(measure_timeout_seconds=10),
        runner=runner,
    )
    assert failed.measure_exit_code == 3
    assert failed.error == "exit 3"
    record = failed.failure_record(at="t")
    assert record is not None
    assert record.ok is False
    assert record.error == "exit 3"


def test_interrupt_writes_no_measurement(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        return _result(command, exit_code=None, interrupted=True)

    run = run_iteration_measure(
        _objective(check="python check.py"),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    assert run.interrupted is True
    assert run.error is None
    assert run.measure_ran is False
    assert run.failure_record(at="t") is None


def test_check_exit_zero_then_measure(tmp_path: Path):
    calls: list[str] = []

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        calls.append(command)
        return _result(command, exit_code=0)

    run = run_iteration_measure(
        _objective(check="python check.py"),
        project_root=tmp_path,
        n=4,
        config=IterationConfig(measure_timeout_seconds=12),
        runner=runner,
    )
    assert calls == ["python check.py", "python score.py"]
    assert run.check_exit_code == 0
    assert run.measure_exit_code == 0
    assert run.error is None


def test_check_failure_skips_screen_and_measure(tmp_path: Path):
    calls: list[str] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        calls.append(command)
        assert kwargs["log_path"] == tmp_path / ".cyclopsctl" / "logs" / "iteration-measure-0.log"
        assert kwargs["timeout_seconds"] == 45.0
        return _result(command, exit_code=1)

    run = run_iteration_measure(
        _objective(check="python check.py", screen="python screen.py"),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(measure_timeout_seconds=45),
        runner=runner,
    )
    assert calls == ["python check.py"]
    assert run.error == CHECK_FAILED
    assert run.screen_ran is False
    assert run.measure_ran is False


def test_screen_failure_skips_measure(tmp_path: Path):
    calls: list[str] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        calls.append(command)
        assert kwargs["log_path"] == tmp_path / ".cyclopsctl" / "logs" / "iteration-measure-1.log"
        code = 0 if command.endswith("check.py") else 2
        return _result(command, exit_code=code, tail="screen no")

    run = run_iteration_measure(
        _objective(check="python check.py", screen="python screen.py"),
        project_root=tmp_path,
        n=1,
        config=IterationConfig(measure_timeout_seconds=30),
        runner=runner,
    )
    assert calls == ["python check.py", "python screen.py"]
    assert run.error == SCREEN_FAILED
    assert run.screen_ran is True
    assert run.screen_exit_code == 2
    assert run.measure_ran is False
    record = run.failure_record(at="t")
    assert record is not None
    assert record.error == "screen failed"


def test_screen_timeout_records_screen_timed_out(tmp_path: Path):
    calls: list[str] = []

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        calls.append(command)
        if command.endswith("screen.py"):
            return _result(command, exit_code=None, timed_out=True, tail="hung")
        return _result(command, exit_code=0)

    run = run_iteration_measure(
        _objective(screen="python screen.py"),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(measure_timeout_seconds=9),
        runner=runner,
    )
    assert calls == ["python screen.py"]
    assert run.error == SCREEN_TIMED_OUT
    assert run.timed_out is True
    assert run.measure_ran is False


def test_screen_interrupt_propagates(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        if "screen" in command:
            return _result(command, exit_code=None, interrupted=True)
        return _result(command, exit_code=0)

    run = run_iteration_measure(
        _objective(check="python check.py", screen="python screen.py"),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    assert run.interrupted is True
    assert run.error is None
    assert run.screen_ran is True
    assert run.measure_ran is False
    assert run.failure_record(at="t") is None


def test_screen_pass_then_measure(tmp_path: Path):
    calls: list[str] = []

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        calls.append(command)
        return _result(command, exit_code=0, tail='{"score": 1, "cost": 0.5}\n')

    run = run_iteration_measure(
        _objective(screen="python screen.py"),
        project_root=tmp_path,
        n=2,
        config=IterationConfig(measure_timeout_seconds=11),
        runner=runner,
    )
    assert calls == ["python screen.py", "python score.py"]
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is True
    assert record.cost == 0.5


def test_cost_parses_finite_non_negative_and_ignores_invalid():
    ok, score, _parts, _log, err, cost = parse_measure_payload('{"score": 3, "cost": 0}\n')
    assert (ok, score, err, cost) == (True, 3, None, 0.0)

    ok, score, _, _, err, cost = parse_measure_payload('{"score": 3, "cost": 2}\n')
    assert cost == 2.0

    ok, _, _, _, err, cost = parse_measure_payload('{"score": 1, "cost": 1.25}\n')
    assert ok is True and err is None and cost == 1.25

    for raw in (
        '{"score": 1}',
        '{"score": 1, "cost": null}',
        '{"score": 1, "cost": -0.1}',
        '{"score": 1, "cost": true}',
        '{"score": 1, "cost": false}',
        '{"score": 1, "cost": "4"}',
    ):
        ok, score, _, _, err, cost = parse_measure_payload(raw)
        assert ok is True, raw
        assert score == 1
        assert err is None
        assert cost is None, raw

    assert _optional_cost(float("nan")) is None
    assert _optional_cost(float("inf")) is None
    assert _optional_cost(float("-inf")) is None

    record_ok, _, _, _, _, record_cost = parse_measure_payload(
        '{"score": 1, "cost": -1}\n{"score": 9, "cost": 4}\n'
    )
    assert record_ok is True
    assert record_cost == 4.0


def test_parse_measure_stdout_constraints_and_valid():
    raw = (
        '{"score": 4, "parts": {"a": 1}, "log": "out/score.txt", '
        '"valid": true, "constraints": {"kept": true, "bad": 1, "": false, "miss": false}}\n'
    )
    parsed = parse_measure_stdout(raw)
    ok, score, parts, log, err = parsed
    assert ok is True
    assert score == 4
    assert parts == {"a": 1}
    assert log == "out/score.txt"
    assert err is None
    assert parsed.valid is False
    assert parsed.constraints == {"kept": True, "miss": False}

    absent = parse_measure_stdout('{"score": 2, "parts": {"b": "x"}, "log": "n.log"}\n')
    assert absent.valid is True
    assert absent.constraints is None
    assert absent.parts == {"b": "x"}

    forced = parse_measure_payload(
        '{"score": 9, "valid": false, "constraints": {"only": true}, "cost": 1}\n'
    )
    assert forced.valid is False
    assert forced.constraints == {"only": True}
    assert forced.cost == 1.0
    _ok, payload_score, payload_parts, payload_log, payload_err, payload_cost = forced
    assert payload_score == 9
    assert payload_parts == {}
    assert payload_log is None
    assert payload_err is None
    assert payload_cost == 1.0


def test_stage_timeouts_are_forwarded(tmp_path: Path):
    seen: dict[str, float] = {}

    def runner(command: str, **kwargs: object) -> VerificationResult:
        seen[command] = float(kwargs["timeout_seconds"])  # type: ignore[arg-type]
        return _result(command, exit_code=0, tail='{"score": 1}\n')

    objective = _objective(check="python check.py", screen="python screen.py")
    objective.check_timeout_seconds = 7
    objective.screen_timeout_seconds = 8
    run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=0,
        config=IterationConfig(
            measure_timeout_seconds=45,
            check_timeout_seconds=15,
            screen_timeout_seconds=16,
        ),
        runner=runner,
    )
    assert seen == {
        "python check.py": 7.0,
        "python screen.py": 8.0,
        "python score.py": 45.0,
    }

    seen.clear()
    run_iteration_measure(
        _objective(check="python check.py", screen="python screen.py"),
        project_root=tmp_path,
        n=1,
        config=IterationConfig(
            measure_timeout_seconds=45,
            check_timeout_seconds=15,
            screen_timeout_seconds=16,
        ),
        runner=runner,
    )
    assert seen["python check.py"] == 15.0
    assert seen["python screen.py"] == 16.0
    assert seen["python score.py"] == 45.0


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return (completed.stdout or "").strip()


def _init_repo(root: Path) -> None:
    _git(root, "init")
    _git(root, "config", "user.email", "cyclopsctl@example.com")
    _git(root, "config", "user.name", "cyclopsctl")
    locked = root / "locked"
    locked.mkdir()
    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt"):
        (locked / name).write_text("base\n", encoding="utf-8")
    (root / "free.txt").write_text("base\n", encoding="utf-8")
    _git(root, "add", "locked", "free.txt")
    _git(root, "commit", "-m", "base")


def test_protected_path_breach_skips_commands(tmp_path: Path):
    _init_repo(tmp_path)
    reference = snapshot_baseline_tree(tmp_path)
    assert reference
    locked = tmp_path / "locked"
    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt"):
        (locked / name).write_text("changed\n", encoding="utf-8")

    calls: list[str] = []

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        calls.append(command)
        return _result(command, exit_code=0)

    run = run_iteration_measure(
        _objective(check="python check.py", screen="python screen.py"),
        project_root=tmp_path,
        n=3,
        config=IterationConfig(measure_timeout_seconds=20),
        runner=runner,
        attempt_index=1,
        protected_paths=["locked/**"],
        reference_tree=reference,
    )
    assert calls == []
    assert run.check_ran is False
    assert run.screen_ran is False
    assert run.measure_ran is False
    assert run.error == (
        "protected path modified: locked/a.txt, locked/b.txt, locked/c.txt, "
        "locked/d.txt, locked/e.txt (+1 more)"
    )
    log = (tmp_path / ".cyclopsctl" / "logs" / "iteration-measure-3.log").read_text(encoding="utf-8")
    for name in ("a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt"):
        assert f"locked/{name}" in log
    record = run.failure_record(at="t")
    assert record is not None
    assert record.error == run.error


def test_protected_path_clean_and_attempt_zero_still_run(tmp_path: Path):
    _init_repo(tmp_path)
    reference = snapshot_baseline_tree(tmp_path)
    calls: list[str] = []

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        calls.append(command)
        return _result(command, exit_code=0, tail='{"score": 1}\n')

    clean = run_iteration_measure(
        _objective(),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(measure_timeout_seconds=20),
        runner=runner,
        attempt_index=1,
        protected_paths=["locked/**"],
        reference_tree=reference,
    )
    assert calls == ["python score.py"]
    assert clean.error is None

    (tmp_path / "locked" / "a.txt").write_text("changed\n", encoding="utf-8")
    calls.clear()
    first = run_iteration_measure(
        _objective(check="python check.py"),
        project_root=tmp_path,
        n=1,
        config=IterationConfig(measure_timeout_seconds=20),
        runner=runner,
        attempt_index=0,
        protected_paths=["locked/**"],
        reference_tree=reference,
    )
    assert calls == ["python check.py", "python score.py"]
    assert first.error is None


def test_trailing_json_score_wins():
    tail = 'first\n{"score": 1}\nignored\n{"score": 4.5, "parts": {"a": 1}}\n'
    ok, score, parts, log, err = parse_measure_stdout(tail)
    assert ok is True
    assert score == 4.5
    assert parts == {"a": 1}
    assert log is None
    assert err is None


def test_boolean_score_fails():
    ok, score, parts, log, err = parse_measure_stdout('noise\n{"score": true}\n')
    assert ok is False
    assert score is None
    assert err == NO_SCORE
    assert parts == {}
    assert log is None


def test_missing_score_fails():
    ok, score, _, _, err = parse_measure_stdout('{"parts": {"x": 1}}\nnot json\n')
    assert ok is False
    assert score is None
    assert err == NO_SCORE


def test_parts_and_log_validation():
    ok, score, parts, log, err = parse_measure_stdout(
        '{"score": 2, "parts": {"n": 1, "s": "ok"}, "log": "out/score.log"}\n'
    )
    assert ok is True
    assert score == 2
    assert parts == {"n": 1, "s": "ok"}
    assert log == "out/score.log"
    assert err is None

    ok_bad_parts, _, parts_bad, _, _ = parse_measure_stdout('{"score": 1, "parts": {"bad": true}}')
    assert ok_bad_parts is True
    assert parts_bad == {}

    ok2, _, parts2, log2, _ = parse_measure_stdout(
        '{"score": 1, "parts": ["list"], "log": "../escape.log"}'
    )
    assert ok2 is True
    assert parts2 == {}
    assert log2 is None

    _, _, _, log3, _ = parse_measure_stdout(
        '{"score": 1, "log": "G:\\\\abs\\\\win.log"}'
    )
    assert log3 is None


def test_parts_over_20_keys_preserved_and_capped_at_100():
    many_parts = {f"task_{i}": i for i in range(35)}
    ok, score, parts, _, err = parse_measure_stdout(
        json.dumps({"score": 0.72, "parts": many_parts})
    )
    assert ok is True
    assert score == 0.72
    assert err is None
    assert len(parts) == 35
    assert parts["task_34"] == 34

    huge_parts = {f"k_{i}": i for i in range(120)}
    ok2, _, parts2, _, _ = parse_measure_stdout(
        json.dumps({"score": 0.5, "parts": huge_parts})
    )
    assert ok2 is True
    assert len(parts2) == 100
    assert parts2["k_0"] == 0
    assert "k_119" not in parts2


def test_exit_nonzero_ignores_score_even_when_printed(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        return _result(command, exit_code=1, tail='{"score": 99}\n')

    run = run_iteration_measure(
        _objective(),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is False
    assert record.score is None
    assert record.error == "exit 1"


def test_measure_exit_zero_builds_success_record(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        return _result(command, exit_code=0, tail='{"score": 7}\n')

    run = run_iteration_measure(
        _objective(),
        project_root=tmp_path,
        n=3,
        config=IterationConfig(),
        runner=runner,
    )
    record = run.measurement_record(at="2026-12-02T00:00:00+00:00")
    assert record is not None
    assert record.ok is True
    assert record.score == 7
    assert record.error is None
    assert record.n == 3
    assert record.samples is None


def test_confirm_losing_candidate_measures_once(tmp_path: Path):
    calls: list[Path] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        calls.append(kwargs["log_path"])  # type: ignore[arg-type]
        return _result(command, tail='{"score": 4, "cost": 1}\n')

    objective = _objective()
    objective.confirm_runs = 3
    objective.best = BestRecord(n=0, score=10, tree="abc", at="t")
    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=4,
        config=IterationConfig(),
        runner=runner,
    )
    assert len(calls) == 1
    assert calls[0].name == "iteration-measure-4.log"
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is True
    assert record.score == 4
    assert record.samples is None


def test_confirm_winning_candidate_median_cost_and_last_parts(tmp_path: Path):
    payloads = [
        {"score": 10, "cost": 1.5, "parts": {"step": "a"}, "log": "logs/a.txt"},
        {"score": 30, "cost": 2.0, "parts": {"step": "b"}, "log": "logs/b.txt"},
        {"score": 20, "cost": 0.5, "parts": {"step": "c"}, "log": "logs/c.txt"},
    ]
    logs: list[Path] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        logs.append(kwargs["log_path"])  # type: ignore[arg-type]
        return _result(command, tail=json.dumps(payloads[len(logs) - 1]) + "\n")

    objective = _objective()
    objective.confirm_runs = 3
    objective.min_delta = 1.0
    objective.best = BestRecord(n=0, score=8, tree="abc", at="t")
    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=4,
        config=IterationConfig(),
        runner=runner,
    )
    assert [path.name for path in logs] == [
        "iteration-measure-4.log",
        "iteration-measure-4-confirm-1.log",
        "iteration-measure-4-confirm-2.log",
    ]
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is True
    assert record.score == 20.0
    assert record.samples == [10, 30, 20]
    assert record.cost == 4.0
    assert record.parts == {"step": "c"}
    assert record.log == "logs/c.txt"


def test_confirm_failure_keeps_accumulated_cost(tmp_path: Path):
    tails = [
        '{"score": 12, "cost": 1.25}\n',
        '{"score": 14, "cost": 2.75}\n',
        '{"score": 99}\n',
    ]
    calls = {"n": 0}

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        index = calls["n"]
        calls["n"] += 1
        if index == 2:
            return _result(command, exit_code=2, tail=tails[index])
        return _result(command, tail=tails[index])

    objective = _objective()
    objective.confirm_runs = 3
    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=1,
        config=IterationConfig(),
        runner=runner,
    )
    assert calls["n"] == 3
    assert run.error == "confirm failed: exit 2"
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is False
    assert record.error == "confirm failed: exit 2"
    assert record.cost == 4.0
    assert record.samples is None
    failure = run.failure_record(at="t")
    assert failure is not None
    assert failure.cost == 4.0


def test_confirm_missing_score_fails_and_sums_only_reported_costs(tmp_path: Path):
    tails = ['{"score": 9, "cost": 1}\n', '{"note": "no score", "cost": 50}\n']
    calls = {"n": 0}

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        index = calls["n"]
        calls["n"] += 1
        return _result(command, tail=tails[index])

    objective = _objective()
    objective.confirm_runs = 2
    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    assert run.error == "confirm failed: no score"
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is False
    assert record.cost == 1.0


def test_confirm_all_costs_missing_is_none(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        return _result(command, tail='{"score": 3}\n')

    objective = _objective()
    objective.confirm_runs = 3
    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.samples == [3, 3, 3]
    assert record.score == 3.0
    assert record.cost is None


def test_confirm_interrupt_returns_interrupted(tmp_path: Path):
    calls = {"n": 0}

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        calls["n"] += 1
        if calls["n"] == 1:
            return _result(command, tail='{"score": 5, "cost": 1}\n')
        return _result(command, interrupted=True, exit_code=None)

    objective = _objective()
    objective.confirm_runs = 3
    objective.best = BestRecord(n=0, score=1, tree="abc", at="t")
    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=2,
        config=IterationConfig(),
        runner=runner,
    )
    assert calls["n"] == 2
    assert run.interrupted is True
    assert run.error is None
    assert run.failure_record(at="t") is None
    assert run.measurement_record(at="t") is None


TREE = "c0ffee"
AT = "2026-12-02T00:00:00+00:00"


def _pending_objective(**kwargs: object) -> IterationObjective:
    return IterationObjective(
        measure="python score.py",
        direction=kwargs.pop("direction", "max"),  # type: ignore[arg-type]
        max_attempts=kwargs.pop("max_attempts", 10),  # type: ignore[arg-type]
        plateau=kwargs.pop("plateau", 3),  # type: ignore[arg-type]
        max_failures=kwargs.pop("max_failures", 3),  # type: ignore[arg-type]
        deadline=kwargs.pop("deadline", None),  # type: ignore[arg-type]
        status="pending",
        reason=None,
        barren_plans=0,
        **kwargs,  # type: ignore[arg-type]
    )


def _ok_measurement(n: int, score: int | float) -> Measurement:
    return Measurement(n=n, ok=True, score=score, at=AT)


def test_begin_measurement_pending_to_running_on_check_start(tmp_path: Path):
    objective = _pending_objective(check="python check.py")

    def runner(command: str, **_kwargs: object) -> VerificationResult:
        return _result(command, exit_code=1)

    run = run_iteration_measure(
        objective,
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    assert objective.status == "running"
    assert run.error == CHECK_FAILED


def test_first_ok_measurement_without_tree_keeps_score():
    objective = _pending_objective(direction="max")
    measurement = _ok_measurement(0, 0.0)
    assert apply_iteration_measurement(objective, measurement) is False
    assert objective.best is None
    assert objective.measurements == [measurement]
    assert objective.status == "pending"


def test_first_ok_measurement_sets_best_max():
    objective = _pending_objective(direction="max")
    measurement = _ok_measurement(0, 2.0)
    assert apply_iteration_measurement(objective, measurement, tree=TREE) is True
    assert objective.best == BestRecord(n=0, score=2.0, tree=TREE, at=AT)
    assert measurement.tree == TREE


def test_max_higher_score_updates_best():
    objective = _pending_objective(
        direction="max",
        best=BestRecord(n=0, score=1.0, tree="oldtree", at=AT),
    )
    measurement = _ok_measurement(1, 3.0)
    assert apply_iteration_measurement(objective, measurement, tree=TREE) is True
    assert objective.best.n == 1
    assert objective.best.score == 3.0
    assert objective.best.tree == TREE


def test_max_equal_score_leaves_best():
    objective = _pending_objective(
        direction="max",
        best=BestRecord(n=0, score=5.0, tree="keeptree", at=AT),
    )
    prior = objective.best
    measurement = _ok_measurement(1, 5.0)
    assert apply_iteration_measurement(objective, measurement) is False
    assert objective.best == prior
    assert measurement.tree is None


def test_max_worse_score_leaves_best():
    objective = _pending_objective(
        direction="max",
        best=BestRecord(n=0, score=10.0, tree="keeptree", at=AT),
    )
    prior = objective.best
    measurement = _ok_measurement(1, 4.0)
    assert apply_iteration_measurement(objective, measurement) is False
    assert objective.best == prior


def test_min_lower_score_updates_best():
    objective = _pending_objective(
        direction="min",
        best=BestRecord(n=0, score=5.0, tree="oldtree", at=AT),
    )
    measurement = _ok_measurement(1, 2.0)
    assert apply_iteration_measurement(objective, measurement, tree=TREE) is True
    assert objective.best.score == 2.0


def test_min_worse_score_leaves_best():
    objective = _pending_objective(
        direction="min",
        best=BestRecord(n=0, score=2.0, tree="keeptree", at=AT),
    )
    prior = objective.best
    measurement = _ok_measurement(1, 8.0)
    assert apply_iteration_measurement(objective, measurement) is False
    assert objective.best == prior


def test_is_strict_improvement_max_min_edges():
    assert is_strict_improvement("max", 1.0, None) is True
    assert is_strict_improvement("max", 1.0, BestRecord(n=0, score=0.5, tree=TREE, at=AT)) is True
    assert is_strict_improvement("max", 1.0, BestRecord(n=0, score=1.0, tree=TREE, at=AT)) is False
    assert is_strict_improvement("min", 0.5, BestRecord(n=0, score=1.0, tree=TREE, at=AT)) is True
    assert is_strict_improvement("min", 1.0, BestRecord(n=0, score=1.0, tree=TREE, at=AT)) is False


def _fail_measurement(n: int) -> Measurement:
    return Measurement(n=n, ok=False, at=AT, error="exit 1")


def _record(objective: IterationObjective, measurement: Measurement, **kwargs: object):
    return record_iteration_measurement(objective, measurement, tree=TREE, **kwargs)  # type: ignore[arg-type]


def test_attempt_cap_wins_over_plateau():
    objective = _pending_objective(max_attempts=3, plateau=2, max_failures=5)
    _record(objective, _ok_measurement(0, 1.0))
    _record(objective, _ok_measurement(1, 1.0))
    assert objective.status == "pending"
    improved, reason = _record(objective, _ok_measurement(2, 1.0))
    assert improved is False
    assert reason == "attempts"
    assert objective.status == "done"
    assert objective.reason == "attempts"


def test_attempt_cap_wins_over_failures_on_same_run():
    objective = _pending_objective(max_attempts=3, max_failures=2, plateau=10)
    _record(objective, _ok_measurement(0, 1.0))
    _record(objective, _fail_measurement(1))
    assert objective.status == "pending"
    _, reason = _record(objective, _fail_measurement(2))
    assert reason == "attempts"
    assert objective.status == "done"
    assert objective.reason == "attempts"


def test_attempt_cap_wins_over_target_on_same_run():
    objective = _pending_objective(max_attempts=1, target=5, plateau=1, max_failures=5)
    improved, reason = _record(objective, _ok_measurement(0, 10.0))
    assert improved is True
    assert reason == "attempts"
    assert objective.status == "done"
    assert objective.reason == "attempts"


def test_two_failures_stop():
    objective = _pending_objective(max_failures=2, max_attempts=10)
    _record(objective, _ok_measurement(0, 1.0))
    _record(objective, _fail_measurement(1))
    assert objective.status == "pending"
    assert objective.reason is None
    _, reason = _record(objective, _fail_measurement(2))
    assert reason == "failures"
    assert objective.status == "done"


def test_plateau_ignores_failures():
    objective = _pending_objective(plateau=2, max_attempts=10, max_failures=5)
    _record(objective, _ok_measurement(0, 4.0))
    _record(objective, _fail_measurement(1))
    _record(objective, _ok_measurement(2, 4.0))
    assert objective.status == "pending"
    _, reason = _record(objective, _ok_measurement(3, 3.0))
    assert reason == "plateau"
    assert objective.status == "done"
    assert objective.best is not None
    assert objective.best.n == 0


def test_failed_measurement_does_not_increment_plateau_streak():
    best = BestRecord(n=0, score=10.0, tree=TREE, at=AT)
    measurements = [
        _ok_measurement(0, 10.0),
        _fail_measurement(1),
        _ok_measurement(2, 9.0),
    ]
    assert plateau_streak(measurements, best) == 1
    assert plateau_streak(measurements[:2], best) == 0


def test_ok_measurement_ends_failure_streak():
    measurements = [
        _fail_measurement(0),
        _fail_measurement(1),
        _ok_measurement(2, 1.0),
    ]
    assert failure_streak(measurements[:2]) == 2
    assert failure_streak(measurements) == 0


def test_target_after_strict_improvement():
    objective = _pending_objective(direction="max", target=10, max_attempts=10, plateau=5)
    _record(objective, _ok_measurement(0, 4.0))
    assert objective.status == "pending"
    assert objective.best is not None
    assert objective.best.score == 4.0
    improved, reason = _record(objective, _ok_measurement(1, 10.0))
    assert improved is True
    assert reason == "target"
    assert objective.best.score == 10.0
    assert objective.status == "done"


def test_worse_score_past_target_does_not_stop():
    objective = _pending_objective(
        direction="max",
        target=10,
        max_attempts=20,
        plateau=20,
        max_failures=5,
        best=BestRecord(n=0, score=15.0, tree="keeptree", at=AT),
    )
    prior = objective.best
    improved, reason = _record(objective, _ok_measurement(1, 12.0))
    assert improved is False
    assert reason is None
    assert objective.status == "pending"
    assert objective.best == prior


def test_failed_measurement_does_not_move_best():
    objective = _pending_objective(
        best=BestRecord(n=0, score=5.0, tree="keeptree", at=AT),
    )
    prior = objective.best
    assert apply_iteration_measurement(objective, _fail_measurement(1)) is False
    assert objective.best == prior


def test_check_failure_record_does_not_move_best():
    objective = _pending_objective(
        best=BestRecord(n=0, score=5.0, tree="keeptree", at=AT),
    )
    prior = objective.best
    check_failed = Measurement(n=1, ok=False, at=AT, error="check failed")
    assert apply_iteration_measurement(objective, check_failed) is False
    assert objective.best == prior
    assert objective.status == "pending"


def test_deadline_uses_fake_clock():
    early = datetime(2026, 12, 1, tzinfo=timezone.utc)
    late = datetime(2026, 12, 3, tzinfo=timezone.utc)
    deadline = "2026-12-02T00:00:00+00:00"
    objective = _pending_objective(deadline=deadline, max_attempts=10, plateau=5, max_failures=5)
    _record(objective, _ok_measurement(0, 1.0), clock=lambda: early)
    assert objective.status == "pending"
    assert objective.reason is None
    _, reason = _record(objective, _ok_measurement(1, 1.0), clock=lambda: late)
    assert reason == "deadline"
    assert objective.status == "done"


def test_measure_exit_zero_without_score_is_failure_record(tmp_path: Path):
    def runner(command: str, **_kwargs: object) -> VerificationResult:
        return _result(command, exit_code=0, tail="done\n")

    run = run_iteration_measure(
        _objective(),
        project_root=tmp_path,
        n=0,
        config=IterationConfig(),
        runner=runner,
    )
    record = run.measurement_record(at="t")
    assert record is not None
    assert record.ok is False
    assert record.score is None
    assert record.error == NO_SCORE


def _audit_clock() -> datetime:
    return _FIXED_CLOCK


def _score_measure_run(n: int, score: float = 2.5) -> IterationMeasureRun:
    return IterationMeasureRun(
        n=n,
        log_path=Path("iteration-measure.log"),
        interrupted=False,
        error=None,
        check_exit_code=None,
        measure_exit_code=0,
        timed_out=False,
        output_tail=f'{{"score": {score}}}',
        check_ran=False,
        measure_ran=True,
    )


def _fail_measure_run(n: int = 0) -> IterationMeasureRun:
    return IterationMeasureRun(
        n=n,
        log_path=Path("iteration-measure.log"),
        interrupted=False,
        error="exit 1",
        check_exit_code=None,
        measure_exit_code=1,
        timed_out=False,
        output_tail="",
        check_ran=False,
        measure_ran=True,
    )


def test_advance_iteration_appends_measure_audit_line(tmp_path: Path) -> None:
    save_tasks_document(
        resolve_tasks_json_path(tmp_path),
        {_AUDIT_TAG: {"tasks": [{"id": 1, "title": "done", "status": "done", "dependencies": []}]}},
    )
    save_objective(
        resolve_objectives_path(tmp_path),
        _AUDIT_TAG,
        IterationObjective(
            measure="python score.py",
            direction="max",
            max_attempts=5,
            plateau=3,
            max_failures=3,
            deadline=None,
            status="running",
            reason=None,
            barren_plans=0,
        ),
    )

    advance_iteration(
        tmp_path,
        tag=_AUDIT_TAG,
        config=IterationConfig(),
        clock=_audit_clock,
        measure=lambda *a, **k: _score_measure_run(0),
        commit_tree=lambda *a, **k: "abc123",
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=lambda *a, **k: IterationPlanRun(outcome="barren", barren_plans=1, reason="empty"),
    )

    lines = resolve_iteration_log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) >= 1
    measure_line = json.loads(lines[0])
    assert measure_line == {
        "kind": "measure",
        "outcome": "continued",
        "score": 2.5,
        "tag": _AUDIT_TAG,
        "time": _FIXED_CLOCK.isoformat(),
    }


def test_advance_iteration_failed_measure_logs_rejection_reason(tmp_path: Path) -> None:
    save_tasks_document(
        resolve_tasks_json_path(tmp_path),
        {_AUDIT_TAG: {"tasks": [{"id": 1, "title": "done", "status": "done", "dependencies": []}]}},
    )
    save_objective(
        resolve_objectives_path(tmp_path),
        _AUDIT_TAG,
        IterationObjective(
            measure="python score.py",
            direction="max",
            max_attempts=5,
            plateau=3,
            max_failures=3,
            deadline=None,
            status="running",
            reason=None,
            barren_plans=0,
        ),
    )

    advance_iteration(
        tmp_path,
        tag=_AUDIT_TAG,
        config=IterationConfig(),
        clock=_audit_clock,
        measure=lambda *a, **k: _fail_measure_run(0),
        diffstat=lambda *a, **k: "",
        restore=lambda *a, **k: False,
        plan=lambda *a, **k: IterationPlanRun(outcome="barren", barren_plans=1),
    )

    record = json.loads(resolve_iteration_log_path(tmp_path).read_text(encoding="utf-8").splitlines()[0])
    assert record["kind"] == "measure"
    assert record["outcome"] == "failed"
    assert record["rejection_reason"] == "exit 1"
    assert "score" not in record


def test_advance_iteration_measure_stop_skips_plan_log(tmp_path: Path) -> None:
    save_tasks_document(
        resolve_tasks_json_path(tmp_path),
        {_AUDIT_TAG: {"tasks": [{"id": 1, "title": "done", "status": "done", "dependencies": []}]}},
    )
    save_objective(
        resolve_objectives_path(tmp_path),
        _AUDIT_TAG,
        IterationObjective(
            measure="python score.py",
            direction="max",
            max_attempts=1,
            plateau=3,
            max_failures=3,
            deadline=None,
            status="running",
            reason=None,
            barren_plans=0,
        ),
    )

    def _fail_run(*_a, **_k) -> IterationMeasureRun:
        return IterationMeasureRun(
            n=0,
            log_path=Path("x.log"),
            interrupted=False,
            error="exit 1",
            check_exit_code=None,
            measure_exit_code=1,
            timed_out=False,
            output_tail="",
            check_ran=False,
            measure_ran=True,
        )

    advance_iteration(
        tmp_path,
        tag=_AUDIT_TAG,
        config=IterationConfig(),
        clock=_audit_clock,
        measure=_fail_run,
        restore=lambda *a, **k: False,
        plan=lambda *a, **k: (_ for _ in ()).throw(AssertionError("plan")),
    )

    lines = resolve_iteration_log_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["kind"] == "measure"
    assert record["outcome"] == "attempts"
    assert "rejection_reason" not in record


def test_check_timeout_classified_distinctly_from_nonzero_on_attempt_1(tmp_path: Path) -> None:
    from cyclopsctl.iteration_measure import (
        CHECK_TIMED_OUT,
        FAILURE_CHECK_NONZERO,
        FAILURE_CHECK_TIMEOUT,
    )

    def timeout_runner(command: str, **_kwargs: object) -> VerificationResult:
        return VerificationResult(
            command=command,
            exit_code=None,
            duration_seconds=60.05,
            log_path=tmp_path / "x.log",
            output_tail="harness/tests/test_harness.py ...",
            timed_out=True,
        )

    run_to = run_iteration_measure(
        _pending_objective(
            check="python -m pytest harness/tests/test_harness.py",
            check_timeout_seconds=60,
        ),
        project_root=tmp_path,
        n=1,
        attempt_index=1,
        config=IterationConfig(measure_timeout_seconds=600),
        runner=timeout_runner,
    )
    assert run_to.error == CHECK_TIMED_OUT
    assert run_to.failure_kind == FAILURE_CHECK_TIMEOUT
    assert run_to.failed_timeout_seconds == 60.0
    assert run_to.stage_durations == {"check": 60.05}
    assert run_to.baseline_timed_out is False
    rec_to = run_to.measurement_record(at=AT)
    assert rec_to is not None
    assert rec_to.failure_kind == "check_timeout"
    assert rec_to.timeout_seconds == 60.0
    assert rec_to.stage_durations == {"check": 60.05}

    def nonzero_runner(command: str, **_kwargs: object) -> VerificationResult:
        return VerificationResult(
            command=command,
            exit_code=2,
            duration_seconds=3.4,
            log_path=tmp_path / "x.log",
            output_tail="FAILED test_invariant",
            timed_out=False,
        )

    run_nz = run_iteration_measure(
        _pending_objective(
            check="python -m pytest harness/tests/test_harness.py",
            check_timeout_seconds=60,
        ),
        project_root=tmp_path,
        n=1,
        attempt_index=1,
        config=IterationConfig(measure_timeout_seconds=600),
        runner=nonzero_runner,
    )
    assert run_nz.error == CHECK_FAILED
    assert run_nz.failure_kind == FAILURE_CHECK_NONZERO
    assert run_nz.failed_exit_code == 2
    assert run_nz.failed_timeout_seconds is None
    assert run_nz.stage_durations == {"check": 3.4}
    rec_nz = run_nz.measurement_record(at=AT)
    assert rec_nz is not None
    assert rec_nz.failure_kind == "check_nonzero"
    assert rec_nz.exit_code == 2


def test_baseline_check_timeout_auto_calibrates_and_continues_to_measure(tmp_path: Path) -> None:
    calls: list[tuple[str, float]] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        timeout = float(kwargs["timeout_seconds"])  # type: ignore[arg-type]
        calls.append((command, timeout))
        if "pytest" in command and len(calls) == 1:
            return VerificationResult(
                command=command,
                exit_code=None,
                duration_seconds=60.0,
                log_path=tmp_path / "x.log",
                output_tail="harness/tests/test_harness.py ...",
                timed_out=True,
            )
        if "pytest" in command:
            return VerificationResult(
                command=command,
                exit_code=0,
                duration_seconds=90.0,
                log_path=tmp_path / "x.log",
                output_tail="4 passed in 90.0s",
            )
        return VerificationResult(
            command=command,
            exit_code=0,
            duration_seconds=12.5,
            log_path=tmp_path / "x.log",
            output_tail='{"score": 55.25}',
        )

    obj = _pending_objective(
        check="python -m pytest harness/tests/test_harness.py",
        check_timeout_seconds=60,
    )
    run = run_iteration_measure(
        obj,
        project_root=tmp_path,
        n=0,
        attempt_index=0,
        config=IterationConfig(measure_timeout_seconds=600),
        runner=runner,
    )
    assert calls == [
        ("python -m pytest harness/tests/test_harness.py", 60.0),
        ("python -m pytest harness/tests/test_harness.py", 180.0),
        ("python score.py", 600.0),
    ]
    assert run.error is None
    assert run.baseline_timed_out is False
    assert obj.check_timeout_seconds == 135
    assert len(run.timeout_calibrations) == 1
    assert "60s -> 135s" in run.timeout_calibrations[0].note()
    assert run.stage_durations == {"check": 90.0, "measure": 12.5}
    record = run.measurement_record(at=AT)
    assert record is not None
    assert record.ok is True
    assert record.score == 55.25
    assert record.stage_durations == {"check": 90.0, "measure": 12.5}


def test_baseline_check_timeout_sets_baseline_timed_out_when_probe_also_times_out(
    tmp_path: Path,
) -> None:
    from cyclopsctl.iteration_measure import CHECK_TIMED_OUT, FAILURE_CHECK_TIMEOUT

    timeouts_seen: list[float] = []

    def runner(command: str, **kwargs: object) -> VerificationResult:
        timeout = float(kwargs["timeout_seconds"])  # type: ignore[arg-type]
        timeouts_seen.append(timeout)
        return VerificationResult(
            command=command,
            exit_code=None,
            duration_seconds=timeout,
            log_path=tmp_path / "x.log",
            output_tail="still stuck",
            timed_out=True,
        )

    obj = _pending_objective(check="python -m pytest slow.py", check_timeout_seconds=60)
    run = run_iteration_measure(
        obj,
        project_root=tmp_path,
        n=0,
        attempt_index=0,
        config=IterationConfig(measure_timeout_seconds=600),
        runner=runner,
    )
    assert timeouts_seen == [60.0, 180.0]
    assert run.error == CHECK_TIMED_OUT
    assert run.failure_kind == FAILURE_CHECK_TIMEOUT
    assert run.baseline_timed_out is True
    assert run.failed_timeout_seconds == 180.0
    assert run.measure_ran is False
    assert obj.check_timeout_seconds == 60

