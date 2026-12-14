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
from typing import Any, Literal

from cyclopsctl.iteration_config import IterationConfig
from cyclopsctl.iteration_objectives import (
    Clock,
    IterationObjective,
    Measurement,
    MeasurementFailureKind,
    ObjectiveReason,
    apply_iteration_measurement,
    begin_iteration_measurement,
    is_strict_improvement,
)
from cyclopsctl.iteration_tree import verify_protected_paths
from cyclopsctl.verification import VerificationResult, run_verification_command

CHECK_FAILED = "check failed"
CHECK_TIMED_OUT = "check timed out"
SCREEN_FAILED = "screen failed"
SCREEN_TIMED_OUT = "screen timed out"
MEASURE_TIMED_OUT = "timed out"
NO_SCORE = "no score"

FAILURE_CHECK_TIMEOUT: MeasurementFailureKind = "check_timeout"
FAILURE_CHECK_NONZERO: MeasurementFailureKind = "check_nonzero"
FAILURE_CHECK_LAUNCH: MeasurementFailureKind = "check_launch_error"
FAILURE_SCREEN_TIMEOUT: MeasurementFailureKind = "screen_timeout"
FAILURE_SCREEN_NONZERO: MeasurementFailureKind = "screen_nonzero"
FAILURE_SCREEN_LAUNCH: MeasurementFailureKind = "screen_launch_error"
FAILURE_MEASURE_TIMEOUT: MeasurementFailureKind = "measure_timeout"
FAILURE_MEASURE_NONZERO: MeasurementFailureKind = "measure_nonzero"
FAILURE_MEASURE_LAUNCH: MeasurementFailureKind = "measure_launch_error"
FAILURE_NO_SCORE: MeasurementFailureKind = "no_score"
FAILURE_PROTECTED_PATH: MeasurementFailureKind = "protected_path"
FAILURE_CONFIRM_FAILED: MeasurementFailureKind = "confirm_failed"

_MAX_PARTS = 100

Runner = Callable[..., VerificationResult]


@dataclass(frozen=True)
class TimeoutCalibration:
    """Automatic baseline timeout calibration recorded on Attempt 0."""

    stage: Literal["check", "screen"]
    previous_seconds: int
    calibrated_seconds: int
    baseline_runtime_seconds: float

    @property
    def setting_name(self) -> str:
        return "checkTimeoutSeconds" if self.stage == "check" else "screenTimeoutSeconds"

    def note(self) -> str:
        return (
            f"{self.setting_name} calibrated from {self.previous_seconds}s -> "
            f"{self.calibrated_seconds}s based on baseline runtime "
            f"({self.baseline_runtime_seconds:.1f}s)"
        )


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
    failure_kind: MeasurementFailureKind | None = None
    stage_durations: dict[str, float] | None = None
    failed_exit_code: int | None = None
    failed_timeout_seconds: float | None = None
    timeout_calibrations: tuple[TimeoutCalibration, ...] = ()
    baseline_timed_out: bool = False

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
            failure_kind=self.failure_kind,
            stage_durations=dict(self.stage_durations) if self.stage_durations else None,
            exit_code=self.failed_exit_code,
            timeout_seconds=self.failed_timeout_seconds,
        )

    def measurement_record(self, *, at: str) -> Measurement | None:
        """Structured measurement for the caller to store after measure output is parsed."""
        if self.interrupted:
            return None
        log_path = iteration_measure_log_rel(self.n)
        durations = dict(self.stage_durations) if self.stage_durations else None
        if self.error is not None:
            return Measurement(
                n=self.n,
                ok=False,
                at=at,
                log=log_path,
                error=self.error,
                cost=self.cost,
                failure_kind=self.failure_kind,
                stage_durations=durations,
                exit_code=self.failed_exit_code,
                timeout_seconds=self.failed_timeout_seconds,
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
                stage_durations=durations,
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
                failure_kind=FAILURE_NO_SCORE,
                stage_durations=durations,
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
            stage_durations=durations,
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
    durations = dict(initial.stage_durations) if initial.stage_durations else {}
    confirm_seconds = 0.0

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
        confirm_seconds += max(0.0, float(measured.duration_seconds))
        durations["confirm"] = round(confirm_seconds, 2)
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
                stage_durations=dict(durations),
                timeout_calibrations=initial.timeout_calibrations,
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
                failure_kind=FAILURE_CONFIRM_FAILED,
                stage_durations=dict(durations),
                failed_exit_code=measured.exit_code if not measured.timed_out else None,
                failed_timeout_seconds=timeout_seconds if measured.timed_out else None,
                timeout_calibrations=initial.timeout_calibrations,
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
        stage_durations=dict(durations) if durations else None,
        timeout_calibrations=initial.timeout_calibrations,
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


def _stage_duration_seconds(result: VerificationResult) -> float:
    return round(max(0.0, float(result.duration_seconds)), 2)


def _baseline_probe_timeout(stage_timeout: float, ceiling: int) -> float | None:
    if stage_timeout >= float(ceiling):
        return None
    escalated = max(int(math.ceil(stage_timeout * 3)), int(math.ceil(stage_timeout)) + 60)
    return float(min(ceiling, escalated))


def _calibrated_timeout_seconds(
    previous_timeout: float,
    baseline_runtime_seconds: float,
    ceiling: int,
) -> int:
    prev_int = int(math.ceil(previous_timeout))
    suggested = max(prev_int + 1, int(math.ceil(baseline_runtime_seconds * 1.5)))
    return min(ceiling, suggested)


def _run_stage_with_baseline_calibration(
    objective: IterationObjective,
    *,
    stage: Literal["check", "screen"],
    command: str,
    invoke: Runner,
    project_root: Path,
    log_path: Path,
    stage_timeout: float,
    ceiling: int,
    attempt_index: int,
    stop_requested: Callable[[], bool] | None,
) -> tuple[VerificationResult, float, TimeoutCalibration | None, bool]:
    """Run ``check`` or ``screen``, probing once on baseline Attempt 0 timeout.

    Returns ``(result, effective_timeout_seconds, calibration, baseline_timed_out)``.
    """
    result = _invoke(
        invoke,
        command,
        project_root=project_root,
        log_path=log_path,
        timeout_seconds=stage_timeout,
        stop_requested=stop_requested,
    )
    if result.interrupted or not result.timed_out or attempt_index != 0:
        return result, stage_timeout, None, False

    probe_timeout = _baseline_probe_timeout(stage_timeout, ceiling)
    if probe_timeout is None:
        return result, stage_timeout, None, True

    probe = _invoke(
        invoke,
        command,
        project_root=project_root,
        log_path=log_path,
        timeout_seconds=probe_timeout,
        stop_requested=stop_requested,
    )
    if probe.interrupted:
        return probe, probe_timeout, None, False
    if probe.passed:
        calibrated = _calibrated_timeout_seconds(
            stage_timeout,
            max(0.0, float(probe.duration_seconds)),
            ceiling,
        )
        if stage == "check":
            objective.check_timeout_seconds = calibrated
        else:
            objective.screen_timeout_seconds = calibrated
        calibration = TimeoutCalibration(
            stage=stage,
            previous_seconds=int(math.ceil(stage_timeout)),
            calibrated_seconds=calibrated,
            baseline_runtime_seconds=_stage_duration_seconds(probe),
        )
        return probe, float(calibrated), calibration, False
    return probe, probe_timeout, None, bool(probe.timed_out)


def _classify_stage_failure(
    stage: Literal["check", "screen", "measure"],
    result: VerificationResult,
    timeout_seconds: float,
) -> tuple[str | None, MeasurementFailureKind | None, int | None, float | None]:
    """Return ``(error, failure_kind, failed_exit_code, failed_timeout_seconds)``."""
    if result.timed_out:
        if stage == "check":
            return CHECK_TIMED_OUT, FAILURE_CHECK_TIMEOUT, None, timeout_seconds
        if stage == "screen":
            return SCREEN_TIMED_OUT, FAILURE_SCREEN_TIMEOUT, None, timeout_seconds
        return MEASURE_TIMED_OUT, FAILURE_MEASURE_TIMEOUT, None, timeout_seconds
    if result.launch_error:
        if stage == "check":
            return result.launch_error, FAILURE_CHECK_LAUNCH, None, None
        if stage == "screen":
            return result.launch_error, FAILURE_SCREEN_LAUNCH, None, None
        return result.launch_error, FAILURE_MEASURE_LAUNCH, None, None
    if result.exit_code != 0:
        if stage == "check":
            return CHECK_FAILED, FAILURE_CHECK_NONZERO, result.exit_code, None
        if stage == "screen":
            return SCREEN_FAILED, FAILURE_SCREEN_NONZERO, result.exit_code, None
        return f"exit {result.exit_code}", FAILURE_MEASURE_NONZERO, result.exit_code, None
    return None, None, None, None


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

    A check timeout records ``check timed out`` (``check_timeout``); a non-zero
    check exit records ``check failed`` (``check_nonzero``). Either skips screen
    and measure. A screen timeout records ``screen timed out``; a non-zero
    screen exit records ``screen failed``. Either skips measure. An interrupted
    command records nothing.

    On Attempt 0 (baseline), a ``check`` or ``screen`` timeout below
    ``config.measure_timeout_seconds`` is probed once with an escalated timeout
    (capped at ``measure_timeout_seconds``). When the probe passes, the
    objective's stage timeout is calibrated to ``ceil(T_base * 1.5)`` and
    measurement continues with zero failures consumed. When the baseline still
    times out, ``baseline_timed_out`` is set so the loop can stop with an
    explicit diagnosis instead of burning ``maxFailures``.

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
                failure_kind=FAILURE_PROTECTED_PATH,
            )

    stage_durations: dict[str, float] = {}
    calibrations: list[TimeoutCalibration] = []

    check_exit: int | None = None
    check_ran = False
    if objective.check:
        check_ceiling = max(int(config.measure_timeout_seconds), int(math.ceil(check_timeout)))
        check, effective_check_timeout, check_cal, check_baseline_to = (
            _run_stage_with_baseline_calibration(
                objective,
                stage="check",
                command=objective.check,
                invoke=invoke,
                project_root=project_root,
                log_path=log_path,
                stage_timeout=check_timeout,
                ceiling=check_ceiling,
                attempt_index=attempt_index,
                stop_requested=stop_requested,
            )
        )
        check_exit = check.exit_code
        check_ran = True
        stage_durations["check"] = _stage_duration_seconds(check)
        if check_cal is not None:
            calibrations.append(check_cal)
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
        check_error, check_kind, check_failed_code, check_failed_to = _classify_stage_failure(
            "check",
            check,
            effective_check_timeout,
        )
        if check_error is not None:
            return IterationMeasureRun(
                n=n,
                log_path=log_path,
                interrupted=False,
                error=check_error,
                check_exit_code=check_exit,
                measure_exit_code=None,
                timed_out=check.timed_out,
                output_tail=check.output_tail,
                check_ran=True,
                measure_ran=False,
                failure_kind=check_kind,
                stage_durations=dict(stage_durations),
                failed_exit_code=check_failed_code,
                failed_timeout_seconds=check_failed_to,
                timeout_calibrations=tuple(calibrations),
                baseline_timed_out=check_baseline_to,
            )

    screen_exit: int | None = None
    screen_ran = False
    if objective.screen:
        screen_ceiling = max(int(config.measure_timeout_seconds), int(math.ceil(screen_timeout)))
        screened, effective_screen_timeout, screen_cal, screen_baseline_to = (
            _run_stage_with_baseline_calibration(
                objective,
                stage="screen",
                command=objective.screen,
                invoke=invoke,
                project_root=project_root,
                log_path=log_path,
                stage_timeout=screen_timeout,
                ceiling=screen_ceiling,
                attempt_index=attempt_index,
                stop_requested=stop_requested,
            )
        )
        screen_exit = screened.exit_code
        screen_ran = True
        stage_durations["screen"] = _stage_duration_seconds(screened)
        if screen_cal is not None:
            calibrations.append(screen_cal)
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
        screen_error, screen_kind, screen_failed_code, screen_failed_to = _classify_stage_failure(
            "screen",
            screened,
            effective_screen_timeout,
        )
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
                failure_kind=screen_kind,
                stage_durations=dict(stage_durations),
                failed_exit_code=screen_failed_code,
                failed_timeout_seconds=screen_failed_to,
                timeout_calibrations=tuple(calibrations),
                baseline_timed_out=screen_baseline_to,
            )

    measured = _invoke(
        invoke,
        objective.measure,
        project_root=project_root,
        log_path=log_path,
        timeout_seconds=measure_timeout,
        stop_requested=stop_requested,
    )
    stage_durations["measure"] = _stage_duration_seconds(measured)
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
            stage_durations=dict(stage_durations),
            timeout_calibrations=tuple(calibrations),
        )
    error, measure_kind, measure_failed_code, measure_failed_to = _classify_stage_failure(
        "measure",
        measured,
        measure_timeout,
    )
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
        failure_kind=measure_kind,
        stage_durations=dict(stage_durations),
        failed_exit_code=measure_failed_code,
        failed_timeout_seconds=measure_failed_to,
        timeout_calibrations=tuple(calibrations),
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
