"""Optional check, then screen, then measure, for one iteration attempt.

Subprocess rules match orchestrator verification: ``shell=True``, project-root
cwd, closed stdin, stdout and stderr merged, wall clock from
``IterationConfig.measure_timeout_seconds``. The log is
``.cyclopsctl/logs/iteration-measure-<n>.log``.

Successful measure stdout is parsed into score, ``parts``, and ``log`` fields on
``Measurement``. When ``confirm_runs`` is greater than 1 and the first score is
a strict improvement, extra ``measure`` runs are aggregated by median score and
summed cost. After a record is saved, stop rules may set ``status=done``.
This module does not call the planner or update git refs. Ctrl+C kills the
subprocess and returns ``interrupted`` so the caller writes no measurement.
"""

from __future__ import annotations

import json
import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_objectives import (
    Clock,
    IterationObjective,
    Measurement,
    ObjectiveReason,
    apply_iteration_measurement,
    begin_iteration_measurement,
    is_strict_improvement,
)
from cyclopsctl.iteration_tree import verify_protected_paths
from cyclopsctl.verification import VerificationResult, run_verification_command

CHECK_FAILED = "check failed"
SCREEN_FAILED = "screen failed"
SCREEN_TIMED_OUT = "screen timed out"
MEASURE_TIMED_OUT = "timed out"
NO_SCORE = "no score"
_MAX_PARTS = 100

Runner = Callable[..., VerificationResult]


def iteration_measure_log_path(project_root: Path, n: int) -> Path:
    """``.cyclopsctl/logs/iteration-measure-<n>.log``."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError(f"measurement n must be an integer >= 0 (got: {n!r})")
    return project_root / ".cyclopsctl" / "logs" / f"iteration-measure-{n}.log"


def iteration_measure_confirm_log_path(project_root: Path, n: int, k: int) -> Path:
    """``.cyclopsctl/logs/iteration-measure-<n>-confirm-<k>.log``."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError(f"measurement n must be an integer >= 0 (got: {n!r})")
    if isinstance(k, bool) or not isinstance(k, int) or k < 1:
        raise ValueError(f"confirmation k must be an integer >= 1 (got: {k!r})")
    return project_root / ".cyclopsctl" / "logs" / f"iteration-measure-{n}-confirm-{k}.log"


def iteration_measure_log_rel(n: int) -> str:
    """Project-relative log path stored on a measurement record."""
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise ValueError(f"measurement n must be an integer >= 0 (got: {n!r})")
    return f".cyclopsctl/logs/iteration-measure-{n}.log"


def _finite_score(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return value


def _optional_cost(value: Any) -> float | None:
    """Finite non-negative ``cost``, or ``None`` when absent or invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return float(value)


def _safe_relative_log(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
        return None
    path = Path(value)
    if path.is_absolute() or path.drive or ".." in path.parts:
        return None
    return value


def _safe_parts(value: Any) -> dict[str, int | float | str]:
    if not isinstance(value, dict):
        return {}
    out: dict[str, int | float | str] = {}
    for key, raw in value.items():
        if len(out) >= _MAX_PARTS:
            break
        if not isinstance(key, str) or not key.strip():
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            continue
        if isinstance(raw, float) and not math.isfinite(raw):
            continue
        out[key] = raw
    return out


def _iter_json_objects(text: str) -> list[dict[str, Any]]:
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            payload, _end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            objects.append(payload)
    return objects


@dataclass(frozen=True)
class MeasureParse:
    """Scored measure JSON. Iteration yields the historical tuple only.

    :func:`parse_measure_payload` yields six values (through ``cost``).
    :func:`parse_measure_stdout` yields five (through ``error``). ``valid`` and
    ``constraints`` are attributes in both cases.
    """

    ok: bool
    score: int | float | None
    parts: dict[str, int | float | str]
    log: str | None
    error: str | None
    cost: float | None = None
    valid: bool = True
    constraints: dict[str, bool] | None = None
    width: int = 6

    def __iter__(self):
        values = (self.ok, self.score, self.parts, self.log, self.error, self.cost)
        return iter(values[: self.width])


def _parsed_constraints(value: Any) -> dict[str, bool] | None:
    """Keep non-empty ``str -> bool`` entries. Other entries are ignored."""
    if not isinstance(value, dict):
        return None
    out: dict[str, bool] = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key.strip():
            continue
        if not isinstance(raw, bool):
            continue
        out[key] = raw
    return out


def _valid_and_constraints(payload: dict[str, Any]) -> tuple[bool, dict[str, bool] | None]:
    constraints = _parsed_constraints(payload.get("constraints")) if "constraints" in payload else None
    raw_valid = payload.get("valid") if "valid" in payload else None
    parsed_valid = raw_valid if isinstance(raw_valid, bool) else None
    held = () if constraints is None else constraints.values()
    effective = (parsed_valid is not False) and all(held)
    return effective, constraints


def parse_measure_payload(stdout: str) -> MeasureParse:
    """Parse the last scored JSON object, including optional ``cost``.

    Unpacks as ``(ok, score, parts, log, error, cost)``. Missing, null, boolean,
    negative, non-numeric, or non-finite ``cost`` is ``None`` and does not fail
    a scored payload. Optional ``valid`` (strict bool) and ``constraints``
    (non-empty ``str -> bool``, invalid entries dropped) set ``valid`` to
    ``parsed_valid is not False`` and every kept constraint.
    """
    last_scored: dict[str, Any] | None = None
    for payload in _iter_json_objects(stdout):
        if "score" not in payload:
            continue
        if _finite_score(payload.get("score")) is not None:
            last_scored = payload
    if last_scored is None:
        return MeasureParse(False, None, {}, None, NO_SCORE, None, width=6)
    score = _finite_score(last_scored.get("score"))
    assert score is not None
    parts = _safe_parts(last_scored.get("parts", {}))
    log = _safe_relative_log(last_scored.get("log"))
    cost = _optional_cost(last_scored.get("cost")) if "cost" in last_scored else None
    valid, constraints = _valid_and_constraints(last_scored)
    return MeasureParse(True, score, parts, log, None, cost, valid, constraints, width=6)


def parse_measure_stdout(stdout: str) -> MeasureParse:
    """Parse the last JSON object with a finite numeric ``score`` from stdout.

    Unpacks as ``(ok, score, parts, log, error)``. On failure ``score`` and
    ``error`` are set; ``parts`` and ``log`` come from the winning object when
    present. ``valid`` and ``constraints`` match :func:`parse_measure_payload`.
    Optional ``cost`` is that function's sixth value.
    """
    parsed = parse_measure_payload(stdout)
    return MeasureParse(
        parsed.ok,
        parsed.score,
        parsed.parts,
        parsed.log,
        parsed.error,
        parsed.cost,
        parsed.valid,
        parsed.constraints,
        width=5,
    )


@dataclass(frozen=True)
class IterationMeasureRun:
    """Outcome of one check, optional screen, then measure pass."""

    n: int
    log_path: Path
    interrupted: bool
    error: str | None
    check_exit_code: int | None
    measure_exit_code: int | None
    timed_out: bool
    output_tail: str
    check_ran: bool
    measure_ran: bool
    screen_ran: bool = False
    screen_exit_code: int | None = None
    samples: list[int | float] | None = None
    score: int | float | None = None
    parts: dict[str, int | float | str] | None = None
    parsed_log: str | None = None
    cost: float | None = None
    valid: bool = True
    constraints: dict[str, bool] | None = None

    def failure_record(self, *, at: str) -> Measurement | None:
        """Failure measurement for the caller to store.

        Interrupt and a clean measure exit return ``None``: the caller writes
        nothing on Ctrl+C, and ``measurement_record`` owns a zero exit.
        """
        if self.interrupted or self.error is None:
            return None
        return Measurement(
            n=self.n,
            ok=False,
            at=at,
            log=iteration_measure_log_rel(self.n),
            error=self.error,
            cost=self.cost,
        )

    def measurement_record(self, *, at: str) -> Measurement | None:
        """Structured measurement for the caller to store after measure output is parsed."""
        if self.interrupted:
            return None
        log_path = iteration_measure_log_rel(self.n)
        if self.error is not None:
            return Measurement(
                n=self.n,
                ok=False,
                at=at,
                log=log_path,
                error=self.error,
                cost=self.cost,
            )
        if not self.measure_ran:
            return None
        if self.samples is not None:
            return Measurement(
                n=self.n,
                ok=True,
                at=at,
                score=self.score,
                parts=dict(self.parts or {}),
                log=self.parsed_log,
                samples=list(self.samples),
                cost=self.cost,
                valid=self.valid,
                constraints=None if self.constraints is None else dict(self.constraints),
            )
        parsed = parse_measure_payload(self.output_tail)
        if not parsed.ok:
            return Measurement(
                n=self.n,
                ok=False,
                at=at,
                log=log_path,
                parts=parsed.parts,
                error=parsed.error,
            )
        return Measurement(
            n=self.n,
            ok=True,
            at=at,
            score=parsed.score,
            parts=parsed.parts,
            log=parsed.log,
            cost=parsed.cost,
            valid=parsed.valid,
            constraints=None if parsed.constraints is None else dict(parsed.constraints),
        )


def _sum_reported_costs(costs: list[float | None]) -> float | None:
    reported = [item for item in costs if item is not None]
    if not reported:
        return None
    return float(sum(reported))


def _measure_stage_error(result: VerificationResult) -> str | None:
    if result.timed_out:
        return MEASURE_TIMED_OUT
    if result.launch_error:
        return result.launch_error
    if result.exit_code != 0:
        return f"exit {result.exit_code}"
    return None


def _confirm_on_win(
    objective: IterationObjective,
    initial: IterationMeasureRun,
    *,
    project_root: Path,
    n: int,
    timeout_seconds: float,
    stop_requested: Callable[[], bool] | None,
    invoke: Runner,
    check_exit: int | None,
    check_ran: bool,
    screen_ran: bool,
    screen_exit: int | None,
) -> IterationMeasureRun:
    """Extra measure runs after a strict improvement, or the initial run unchanged."""
    if initial.interrupted or initial.error is not None or objective.confirm_runs <= 1:
        return initial
    parsed_initial = parse_measure_payload(initial.output_tail)
    score = parsed_initial.score
    cost = parsed_initial.cost
    _parts = parsed_initial.parts
    _log = parsed_initial.log
    if not parsed_initial.ok or score is None:
        return initial
    if not is_strict_improvement(
        objective.direction,
        score,
        objective.best,
        min_delta=objective.min_delta,
    ):
        return initial

    samples: list[int | float] = [score]
    costs: list[float | None] = [cost]
    last_parts = _parts
    last_log = _log
    last_valid = parsed_initial.valid
    last_constraints = parsed_initial.constraints
    last_tail = initial.output_tail
    last_exit = initial.measure_exit_code

    for k in range(1, objective.confirm_runs):
        confirm_log = iteration_measure_confirm_log_path(project_root, n, k)
        measured = _invoke(
            invoke,
            objective.measure,
            project_root=project_root,
            log_path=confirm_log,
            timeout_seconds=timeout_seconds,
            stop_requested=stop_requested,
        )
        if measured.interrupted:
            return IterationMeasureRun(
                n=n,
                log_path=initial.log_path,
                interrupted=True,
                error=None,
                check_exit_code=check_exit,
                measure_exit_code=measured.exit_code,
                timed_out=False,
                output_tail=measured.output_tail,
                check_ran=check_ran,
                measure_ran=True,
                screen_ran=screen_ran,
                screen_exit_code=screen_exit,
            )
        stage_error = _measure_stage_error(measured)
        parsed_confirm = parse_measure_payload(measured.output_tail)
        parsed_score = parsed_confirm.score
        if stage_error is None and (not parsed_confirm.ok or parsed_score is None):
            stage_error = parsed_confirm.error or NO_SCORE
        if stage_error is not None:
            return IterationMeasureRun(
                n=n,
                log_path=initial.log_path,
                interrupted=False,
                error=f"confirm failed: {stage_error}",
                check_exit_code=check_exit,
                measure_exit_code=measured.exit_code,
                timed_out=measured.timed_out,
                output_tail=measured.output_tail,
                check_ran=check_ran,
                measure_ran=True,
                screen_ran=screen_ran,
                screen_exit_code=screen_exit,
                cost=_sum_reported_costs(costs),
            )
        assert parsed_score is not None
        samples.append(parsed_score)
        costs.append(parsed_confirm.cost)
        last_parts = parsed_confirm.parts
        last_log = parsed_confirm.log
        last_valid = parsed_confirm.valid
        last_constraints = parsed_confirm.constraints
        last_tail = measured.output_tail
        last_exit = measured.exit_code

    return IterationMeasureRun(
        n=n,
        log_path=initial.log_path,
        interrupted=False,
        error=None,
        check_exit_code=check_exit,
        measure_exit_code=last_exit,
        timed_out=False,
        output_tail=last_tail,
        check_ran=check_ran,
        measure_ran=True,
        screen_ran=screen_ran,
        screen_exit_code=screen_exit,
        samples=list(samples),
        score=float(statistics.median(samples)),
        parts=last_parts,
        parsed_log=last_log,
        cost=_sum_reported_costs(costs),
        valid=last_valid,
        constraints=None if last_constraints is None else dict(last_constraints),
    )


def _invoke(
    runner: Runner,
    command: str,
    *,
    project_root: Path,
    log_path: Path,
    timeout_seconds: float,
    stop_requested: Callable[[], bool] | None,
) -> VerificationResult:
    return runner(
        command,
        project_root=project_root,
        log_path=log_path,
        timeout_seconds=timeout_seconds,
        stop_requested=stop_requested,
    )


def record_iteration_measurement(
    objective: IterationObjective,
    measurement: Measurement,
    *,
    tree: str | None = None,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> tuple[bool, ObjectiveReason | None]:
    """Save one measurement, then apply the first matching stop rule.

    Returns ``(best_updated, stop_reason)``. ``clock`` is the deadline instant
    source for tests. The planner is not called.
    """
    improved = apply_iteration_measurement(
        objective,
        measurement,
        tree=tree,
        now=now,
        clock=clock,
    )
    return improved, objective.reason


def _stage_stop(
    result: VerificationResult,
    *,
    n: int,
    log_path: Path,
    check_exit: int | None,
    check_ran: bool,
    screen_ran: bool,
    screen_exit: int | None,
    measure_ran: bool,
) -> IterationMeasureRun | None:
    """Interrupt or failure outcome for a stage that must not continue."""
    if result.interrupted:
        return IterationMeasureRun(
            n=n,
            log_path=log_path,
            interrupted=True,
            error=None,
            check_exit_code=check_exit,
            measure_exit_code=None,
            timed_out=False,
            output_tail=result.output_tail,
            check_ran=check_ran,
            measure_ran=measure_ran,
            screen_ran=screen_ran,
            screen_exit_code=screen_exit,
        )
    return None


def _stage_timeout(
    specific: int | None,
    configured: int | None,
    measure_timeout_seconds: int,
) -> float:
    return float(specific or configured or measure_timeout_seconds)


def _protected_path_error(violations: list[str]) -> str:
    shown = ", ".join(violations[:5])
    extra = len(violations) - 5
    if extra > 0:
        return f"protected path modified: {shown} (+{extra} more)"
    return f"protected path modified: {shown}"


def _write_protected_path_log(log_path: Path, violations: list[str]) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    body = "protected path modified:\n" + "\n".join(violations) + "\n"
    log_path.write_text(body, encoding="utf-8")


def run_iteration_measure(
    objective: IterationObjective,
    *,
    project_root: Path,
    n: int,
    config: IterationConfig,
    stop_requested: Callable[[], bool] | None = None,
    runner: Runner | None = None,
    attempt_index: int = 0,
    protected_paths: Sequence[str] | None = None,
    reference_tree: str | None = None,
) -> IterationMeasureRun:
    """Run ``check``, then ``screen``, then ``measure``, each with its own timeout.

    A check that does not exit 0 records ``check failed`` and skips screen and
    measure. A screen timeout records ``screen timed out``; a non-zero screen
    exit records ``screen failed``. Either skips measure. An interrupted command
    records nothing.

    On attempts at index 1 or later, when protected paths and a reference tree
    are set, a protected-path diff runs before any command. Violations skip
    check, screen, and measure.

    ``check`` uses ``objective.check_timeout_seconds``, then
    ``config.check_timeout_seconds``, then ``config.measure_timeout_seconds``.
    ``screen`` uses the same chain with the screen timeouts. ``measure`` uses
    ``config.measure_timeout_seconds``.

    The objective moves from ``pending`` to ``running`` when this call starts,
    including when only ``check`` runs first.
    """
    begin_iteration_measurement(objective)
    log_path = iteration_measure_log_path(project_root, n)
    measure_timeout = float(config.measure_timeout_seconds)
    check_timeout = _stage_timeout(
        objective.check_timeout_seconds,
        config.check_timeout_seconds,
        config.measure_timeout_seconds,
    )
    screen_timeout = _stage_timeout(
        objective.screen_timeout_seconds,
        config.screen_timeout_seconds,
        config.measure_timeout_seconds,
    )
    invoke = runner or run_verification_command
    paths = list(objective.protected_paths if protected_paths is None else protected_paths)
    tree = objective.baseline_tree if reference_tree is None else reference_tree
    if attempt_index >= 1 and paths and (tree or "").strip():
        violations = verify_protected_paths(project_root, tree, paths)
        if violations:
            _write_protected_path_log(log_path, violations)
            return IterationMeasureRun(
                n=n,
                log_path=log_path,
                interrupted=False,
                error=_protected_path_error(violations),
                check_exit_code=None,
                measure_exit_code=None,
                timed_out=False,
                output_tail="",
                check_ran=False,
                measure_ran=False,
            )

    check_exit: int | None = None
    check_ran = False
    if objective.check:
        check = _invoke(
            invoke,
            objective.check,
            project_root=project_root,
            log_path=log_path,
            timeout_seconds=check_timeout,
            stop_requested=stop_requested,
        )
        check_exit = check.exit_code
        check_ran = True
        stopped = _stage_stop(
            check,
            n=n,
            log_path=log_path,
            check_exit=check_exit,
            check_ran=True,
            screen_ran=False,
            screen_exit=None,
            measure_ran=False,
        )
        if stopped is not None:
            return stopped
        if not check.passed:
            return IterationMeasureRun(
                n=n,
                log_path=log_path,
                interrupted=False,
                error=CHECK_FAILED,
                check_exit_code=check_exit,
                measure_exit_code=None,
                timed_out=check.timed_out,
                output_tail=check.output_tail,
                check_ran=True,
                measure_ran=False,
            )

    screen_exit: int | None = None
    screen_ran = False
    if objective.screen:
        screened = _invoke(
            invoke,
            objective.screen,
            project_root=project_root,
            log_path=log_path,
            timeout_seconds=screen_timeout,
            stop_requested=stop_requested,
        )
        screen_exit = screened.exit_code
        screen_ran = True
        stopped = _stage_stop(
            screened,
            n=n,
            log_path=log_path,
            check_exit=check_exit,
            check_ran=check_ran,
            screen_ran=True,
            screen_exit=screen_exit,
            measure_ran=False,
        )
        if stopped is not None:
            return stopped
        if screened.timed_out:
            screen_error: str | None = SCREEN_TIMED_OUT
        elif screened.launch_error:
            screen_error = screened.launch_error
        elif screened.exit_code != 0:
            screen_error = SCREEN_FAILED
        else:
            screen_error = None
        if screen_error is not None:
            return IterationMeasureRun(
                n=n,
                log_path=log_path,
                interrupted=False,
                error=screen_error,
                check_exit_code=check_exit,
                measure_exit_code=None,
                timed_out=screened.timed_out,
                output_tail=screened.output_tail,
                check_ran=check_ran,
                measure_ran=False,
                screen_ran=True,
                screen_exit_code=screen_exit,
            )

    measured = _invoke(
        invoke,
        objective.measure,
        project_root=project_root,
        log_path=log_path,
        timeout_seconds=measure_timeout,
        stop_requested=stop_requested,
    )
    if measured.interrupted:
        return IterationMeasureRun(
            n=n,
            log_path=log_path,
            interrupted=True,
            error=None,
            check_exit_code=check_exit,
            measure_exit_code=measured.exit_code,
            timed_out=False,
            output_tail=measured.output_tail,
            check_ran=check_ran,
            measure_ran=True,
            screen_ran=screen_ran,
            screen_exit_code=screen_exit,
        )
    error: str | None = None
    if measured.timed_out:
        error = MEASURE_TIMED_OUT
    elif measured.launch_error:
        error = measured.launch_error
    elif measured.exit_code != 0:
        error = f"exit {measured.exit_code}"
    parsed_measure = parse_measure_payload(measured.output_tail) if error is None else None
    finished = IterationMeasureRun(
        n=n,
        log_path=log_path,
        interrupted=False,
        error=error,
        check_exit_code=check_exit,
        measure_exit_code=measured.exit_code,
        timed_out=measured.timed_out,
        output_tail=measured.output_tail,
        check_ran=check_ran,
        measure_ran=True,
        screen_ran=screen_ran,
        screen_exit_code=screen_exit,
        valid=True if parsed_measure is None else parsed_measure.valid,
        constraints=None if parsed_measure is None else parsed_measure.constraints,
    )
    return _confirm_on_win(
        objective,
        finished,
        project_root=project_root,
        n=n,
        timeout_seconds=measure_timeout,
        stop_requested=stop_requested,
        invoke=invoke,
        check_exit=check_exit,
        check_ran=check_ran,
        screen_ran=screen_ran,
        screen_exit=screen_exit,
    )
