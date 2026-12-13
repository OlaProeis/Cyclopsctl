"""Cycle verification orchestration: two-tier runner, flake retry, verify-fix, and tag-final gate."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import inspect
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

from cyclopsctl.config import CyclopsctlConfig
from cyclopsctl.errors import AgentRunError, RunFailureKind
from cyclopsctl.git_summary import (
    capture_worktree_content_digest,
    worktree_contents_changed_since,
)
from cyclopsctl.interrupt import RunInterruptController, RunInterruptedError
from cyclopsctl.logging import CycleLogger
from cyclopsctl.runner import SendRunResult
from cyclopsctl.session import CycleSession
from cyclopsctl.state import RunStateTracker
from cyclopsctl.subprocess_util import run_text
from cyclopsctl.task_commit import (
    capture_porcelain,
    is_test_or_fixture_path,
)
from cyclopsctl.tasks import NextTaskResult
from cyclopsctl.verification import (
    ResolvedVerificationPlan,
    VerificationFailedError,
    VerificationResult,
    build_verification_fix_prompt,
    extract_failing_test_files,
    extract_failure_signature,
    resolve_verification_plan,
    run_verification_command,
    unique_verification_log_path,
)

_ORIG_RUN_VERIFICATION_COMMAND = run_verification_command
_ORIG_RESOLVE_VERIFICATION_PLAN = resolve_verification_plan
_ORIG_UNIQUE_VERIFICATION_LOG_PATH = unique_verification_log_path
_ORIG_CAPTURE_PORCELAIN = capture_porcelain
_ORIG_CAPTURE_WORKTREE_DIGEST = capture_worktree_content_digest
_ORIG_WORKTREE_CHANGED = worktree_contents_changed_since


def _resolve_hook(name: str, local_value: Any, original_value: Any) -> Any:
    """Honor monkeypatches on either ``cycle_verification`` or ``loop``."""
    if local_value is not original_value:
        return local_value
    loop_mod = sys.modules.get("cyclopsctl.loop")
    if loop_mod is not None:
        loop_val = getattr(loop_mod, name, original_value)
        if loop_val is not original_value:
            return loop_val
    return local_value


def _loop_module() -> Any:
    import cyclopsctl.loop as loop_mod

    return loop_mod


@dataclass
class _OrchestratorVerificationCapture:
    """Mutable suite telemetry for one local cycle's orchestrator verification."""

    active: bool = False
    initial_duration_seconds: float = 0.0
    suite_runs: int = 0
    flake_recovered: bool = False
    initial_run_failed: bool = False
    final_result: VerificationResult | None = None

    def note_run(
        self,
        result: VerificationResult,
        *,
        elapsed_seconds: float,
        run_kind: str,
    ) -> None:
        self.active = True
        self.suite_runs += 1
        if self.suite_runs == 1:
            self.initial_duration_seconds = elapsed_seconds
            if not result.passed:
                self.initial_run_failed = True
        self.final_result = result
        if result.passed and run_kind == "flake" and self.initial_run_failed:
            self.flake_recovered = True


def _sync_prior_red_signature(
    verification_baseline: dict[str, str | None] | None,
    result: VerificationResult | None,
) -> None:
    """Update per-run baseline after one cycle's orchestrator verification finishes."""
    if verification_baseline is None or result is None:
        return
    if result.passed:
        verification_baseline["prior_red_signature"] = None
        return
    signature, _ids = extract_failure_signature(
        result.output_tail or "",
        log_path=result.log_path,
    )
    verification_baseline["prior_red_signature"] = signature


def _failure_ids(result: VerificationResult) -> tuple[str, ...]:
    _signature, test_ids = extract_failure_signature(
        result.output_tail or "",
        log_path=result.log_path,
    )
    return test_ids


def _sync_known_baseline_failures(
    known_baseline_failures: set[str] | None,
    result: VerificationResult | None,
    *,
    on_failure: str,
) -> None:
    """Clear the baseline on green; record remaining ids when continue keeps a red suite."""
    if known_baseline_failures is None or result is None:
        return
    if result.passed:
        known_baseline_failures.clear()
        return
    if on_failure != "continue":
        return
    known_baseline_failures.clear()
    known_baseline_failures.update(_failure_ids(result))


def _split_baseline_failures(
    failed_tests: Sequence[str],
    known_baseline_failures: set[str] | None,
) -> tuple[list[str], list[str]]:
    known = known_baseline_failures or set()
    failed = set(failed_tests)
    new_failures = sorted(failed - known)
    preexisting = sorted(failed & known)
    return new_failures, preexisting


def _verification_metrics_text(result: VerificationResult) -> str:
    log_path = result.log_path
    if log_path is not None and Path(log_path).is_file():
        try:
            return Path(log_path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return result.output_tail or ""


def _porcelain_status_index(porcelain: str) -> dict[str, str]:
    indexed: dict[str, str] = {}
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip().strip('"').replace("\\", "/")
        if path:
            indexed[path] = line[:2]
    return indexed


def _paths_changed_between_porcelain(before: str, after: str) -> tuple[str, ...]:
    before_index = _porcelain_status_index(before)
    after_index = _porcelain_status_index(after)
    changed = {
        path
        for path, status in after_index.items()
        if before_index.get(path) != status
    }
    changed.update(path for path in before_index if path not in after_index)
    return tuple(sorted(changed))


def _verify_fix_diff_text(project_root: Path, paths: Sequence[str], after_porcelain: str) -> str:
    """Unified diff of verify-fix edits, including untracked files as added lines."""
    if not paths:
        return ""
    chunks: list[str] = []
    try:
        completed = run_text(
            ["git", "diff", "HEAD", "--", *paths],
            cwd=str(project_root),
            timeout=30,
        )
        chunks.append(completed.stdout or "")
    except (OSError, subprocess.TimeoutExpired):
        pass
    untracked = {
        path
        for path, status in _porcelain_status_index(after_porcelain).items()
        if status == "??"
    }
    for path in paths:
        if path not in untracked:
            continue
        target = project_root / path
        if not target.is_file():
            continue
        try:
            body = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        added = "".join(f"+{line}\n" for line in body.splitlines())
        chunks.append(f"+++ b/{path}\n{added}")
    return "\n".join(chunks)


def _verify_fix_keeps_tests(
    before_metrics: Any,
    after_metrics: Any,
    *,
    passed: bool,
) -> bool:
    """True when the re-run passed or strictly reduced failures without weakening tests."""
    if before_metrics.total is not None and (
        after_metrics.total is None or after_metrics.total < before_metrics.total
    ):
        return False
    if before_metrics.skipped is not None and (
        after_metrics.skipped is None or after_metrics.skipped > before_metrics.skipped
    ):
        return False
    if after_metrics.filtered_out > before_metrics.filtered_out:
        return False
    if passed:
        return True
    if before_metrics.failed is None or after_metrics.failed is None:
        return False
    if after_metrics.failed >= before_metrics.failed:
        return False
    return not (set(after_metrics.failed_tests) - set(before_metrics.failed_tests))


def _collect_verify_fix_allowed_paths(
    project_root: Path,
    *,
    before_porcelain: str,
    before_metrics: Any,
    after_result: VerificationResult,
    allowed: list[str],
) -> None:
    """Keep test/fixture edits from a verify-fix turn that did not weaken the suite."""
    from cyclopsctl.maintenance import detect_test_weakening_in_diff, parse_verification_metrics

    porcelain_fn = _resolve_hook("capture_porcelain", capture_porcelain, _ORIG_CAPTURE_PORCELAIN)
    after_porcelain = porcelain_fn(project_root)
    changed = _paths_changed_between_porcelain(before_porcelain, after_porcelain)
    if not changed:
        return
    after_metrics = parse_verification_metrics(_verification_metrics_text(after_result))
    if not _verify_fix_keeps_tests(before_metrics, after_metrics, passed=after_result.passed):
        return
    diff_text = _verify_fix_diff_text(project_root, changed, after_porcelain)
    if detect_test_weakening_in_diff(diff_text):
        return
    failing_files = extract_failing_test_files(before_metrics.failed_tests)
    for path in changed:
        if not is_test_or_fixture_path(path, failing_test_files=failing_files):
            continue
        if path not in allowed:
            allowed.append(path)


def _describe_verify_fix_failure(exc: AgentRunError) -> str:
    """One-line reason for a verify-fix agent failure (log line and runtime fact)."""
    if exc.budget_exceeded:
        return exc.result_detail or "budget exceeded"
    if exc.result_detail:
        return f"run error: {exc.result_detail}"
    if exc.bridge_error_code:
        return f"run error: {exc.bridge_error_code}"
    if exc.kind == RunFailureKind.STARTUP:
        return f"send/wait failed: {exc}"
    return "run error with no SDK detail (infrastructure drop)"


def _escalate_new_verification_regression(
    config: CyclopsctlConfig,
    *,
    task: NextTaskResult,
    cycle_number: int,
    new_failures: Sequence[str],
    failure_log_path: Path | None,
    log: CycleLogger,
) -> str | None:
    """One recovery attempt for unresolved new regressions. None means keep continuing."""
    loop_mod = _loop_module()
    state = loop_mod._recovery_run.get()
    if state is None or not loop_mod._recovery_should_invoke(state):
        return None
    kind = "new_verification_regression"
    exit_code = 2
    incident_key = f"regression:{task.numeric_id}"
    error_text = "Unresolved new verification failures: " + ", ".join(new_failures)
    fn = state.run_recovery_fn or loop_mod.run_recovery
    tag = loop_mod._resolve_active_tag(config) or "master"
    log.log_warning(
        f"Starting recovery agent ({kind}, exit {exit_code}, incident={incident_key})",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        kind=kind,
        exit_code=exit_code,
        incident_key=incident_key,
    )
    try:
        outcome = fn(
            config.project_root,
            config,
            tag=tag,
            kind=kind,
            exit_code=exit_code,
            incident_key=incident_key,
            error_text=error_text,
            affected_task_ids=(task.numeric_id,),
            incident_attempts=state.incident_attempts,
            run_attempts=state.run_recovery_attempts,
            loop_guard=state.guard,
            failure_log_path=failure_log_path,
            api_key=state.api_key,
            stop_requested=state.stop_requested,
            print_on_halt=False,
        )
    except RunInterruptedError:
        raise
    except Exception as exc:
        log.log_warning(
            f"Recovery agent failed ({kind}); continuing the cycle: {exc}",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            kind=kind,
            incident_key=incident_key,
            error=str(exc),
        )
        return None
    state.incident_attempts[incident_key] = int(state.incident_attempts.get(incident_key, 0)) + 1
    state.run_recovery_attempts += 1
    action = str(getattr(outcome, "action", "") or "")
    diagnosis = str(getattr(outcome, "diagnosis", "") or "")
    log.log_warning(
        f"Recovery finished ({kind}): action={action} — {diagnosis}",
        cycle_number=cycle_number,
        task_id=task.numeric_id,
        kind=kind,
        incident_key=incident_key,
        action=action,
        diagnosis=diagnosis,
    )
    if action in {"resolved", "widen_paths"}:
        state.result.recovery_attempts += 1
    return action


def _resolve_verification_command(config: CyclopsctlConfig) -> str | None:
    """``[verification] command`` or the handover's ``## Verification`` block."""
    if config.verification.command:
        return config.verification.command
    from cyclopsctl.bootstrap import _verification_command_from_existing_handover

    return _verification_command_from_existing_handover(config.current_handover)


def _log_suite_start(
    log: CycleLogger,
    *,
    cycle_number: int,
    command: str,
    attempt: int,
    log_path: Path,
    timeout_minutes: int | None,
    run_kind: str,
    tier: str,
    target_count: int | None,
) -> None:
    kwargs: dict[str, Any] = {
        "cycle_number": cycle_number,
        "command": command,
        "attempt": attempt,
        "log_path": log_path,
        "timeout_minutes": timeout_minutes,
        "run_kind": run_kind,
    }
    try:
        params = inspect.signature(log.log_suite_start).parameters
    except (TypeError, ValueError):
        params = {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_var_kw or "tier" in params:
        kwargs["tier"] = tier
    if has_var_kw or "target_count" in params:
        kwargs["target_count"] = target_count
    if has_var_kw or "targeted_files" in params:
        kwargs["targeted_files"] = target_count or 0
    log.log_suite_start(**kwargs)


def _log_suite_result(
    log: CycleLogger,
    *,
    cycle_number: int,
    attempt: int,
    passed: bool,
    detail: str,
    log_path: Path,
    elapsed_seconds: float | None,
    run_kind: str,
    expect_fix: bool,
    tier: str,
    target_count: int | None,
) -> None:
    kwargs: dict[str, Any] = {
        "cycle_number": cycle_number,
        "attempt": attempt,
        "passed": passed,
        "detail": detail,
        "log_path": log_path,
        "elapsed_seconds": elapsed_seconds,
        "run_kind": run_kind,
        "expect_fix": expect_fix,
    }
    try:
        params = inspect.signature(log.log_suite_result).parameters
    except (TypeError, ValueError):
        params = {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if has_var_kw or "tier" in params:
        kwargs["tier"] = tier
    if has_var_kw or "target_count" in params:
        kwargs["target_count"] = target_count
    log.log_suite_result(**kwargs)


def _resolve_cycle_plan(
    config: CyclopsctlConfig,
    *,
    full_command: str,
    task: NextTaskResult,
    cycle_number: int,
    completed_since_full: int,
    task_paths: Sequence[str] | None,
    changed_paths: Sequence[str] | None,
) -> ResolvedVerificationPlan:
    plan_fn = _resolve_hook(
        "resolve_verification_plan",
        resolve_verification_plan,
        _ORIG_RESOLVE_VERIFICATION_PLAN,
    )
    resolved_task_paths: Sequence[str]
    if task_paths is not None:
        resolved_task_paths = tuple(task_paths)
    elif config.verification.mode == "targeted":
        loop_mod = _loop_module()
        resolved_task_paths = tuple(loop_mod._task_paths_for_commit(config, task) or ())
    else:
        resolved_task_paths = ()

    resolved_changed_paths: Sequence[str]
    if changed_paths is not None:
        resolved_changed_paths = tuple(changed_paths)
    elif config.verification.mode == "targeted":
        porcelain_fn = _resolve_hook("capture_porcelain", capture_porcelain, _ORIG_CAPTURE_PORCELAIN)
        resolved_changed_paths = tuple(
            sorted(_porcelain_status_index(porcelain_fn(config.project_root)).keys())
        )
    else:
        resolved_changed_paths = ()

    plan = plan_fn(
        config.verification,
        full_command=full_command,
        project_root=config.project_root,
        cycle_number=cycle_number,
        completed_since_full=completed_since_full,
        task_paths=resolved_task_paths,
        changed_paths=resolved_changed_paths,
    )
    if plan.tier == "skip" and "docs-only" not in plan.reason:
        return ResolvedVerificationPlan(
            "full",
            full_command,
            (),
            "no matching targeted tests found; running full suite",
        )
    return plan


def _update_completed_since_full(
    verification_tier_state: dict[str, int] | None,
    *,
    tier: str,
) -> None:
    if verification_tier_state is None:
        return
    if tier == "full":
        verification_tier_state["completed_since_full"] = 0
    else:
        verification_tier_state["completed_since_full"] = (
            int(verification_tier_state.get("completed_since_full", 0)) + 1
        )


def _run_orchestrator_verification(
    config: CyclopsctlConfig,
    *,
    session: CycleSession,
    task: NextTaskResult,
    cycle_number: int,
    impl: SendRunResult,
    log: CycleLogger,
    interrupt: RunInterruptController | None,
    state_tracker: RunStateTracker | None,
    verification_baseline: dict[str, str | None] | None = None,
    known_baseline_failures: set[str] | None = None,
    verify_fix_allowed_paths: list[str] | None = None,
    verification_capture: _OrchestratorVerificationCapture | None = None,
    verification_tier_state: dict[str, int] | None = None,
    task_paths: Sequence[str] | None = None,
    changed_paths: Sequence[str] | None = None,
) -> VerificationResult | None:
    """Run the project's verification (targeted or full) once, after implementation.

    Returns ``None`` when verification is not owned by the orchestrator, not
    due this cycle, or skipped by the two-tier planner. A finished non-zero
    exit is repeated once (flake log) before any fix agent; timeout, interrupt,
    and launch failure are not. On a failure that remains, the same agent gets
    up to ``[verification] max_fix_attempts`` targeted fix follow-ups; a suite
    that is still red afterwards either stops the run (``on_failure = "stop"``)
    or is recorded as a runtime fact and the cycle continues.
    """
    loop_mod = _loop_module()
    verification = config.verification
    if not verification.due(cycle_number):
        return None
    full_command = _resolve_verification_command(config)
    if not full_command:
        log.log_warning(
            "Verification is owned by cyclopsctl but no command is configured; skipping "
            "(set [verification] command or a ## Verification block in the handover)",
            cycle_number=cycle_number,
        )
        return None

    completed_since_full = (
        int(verification_tier_state.get("completed_since_full", 0))
        if verification_tier_state is not None
        else 0
    )
    plan = _resolve_cycle_plan(
        config,
        full_command=full_command,
        task=task,
        cycle_number=cycle_number,
        completed_since_full=completed_since_full,
        task_paths=task_paths,
        changed_paths=changed_paths,
    )
    if plan.tier == "skip" or not plan.command:
        log.log_warning(
            f"Skipping verification ({plan.reason})",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            tier="skip",
            reason=plan.reason,
        )
        _update_completed_since_full(verification_tier_state, tier="skip")
        return None

    command = plan.command
    plan_tier = plan.tier
    target_count = len(plan.target_files) if plan_tier == "targeted" else None

    run_cmd_fn = _resolve_hook(
        "run_verification_command",
        run_verification_command,
        _ORIG_RUN_VERIFICATION_COMMAND,
    )
    unique_log_fn = _resolve_hook(
        "unique_verification_log_path",
        unique_verification_log_path,
        _ORIG_UNIQUE_VERIFICATION_LOG_PATH,
    )
    porcelain_fn = _resolve_hook("capture_porcelain", capture_porcelain, _ORIG_CAPTURE_PORCELAIN)
    digest_fn = _resolve_hook(
        "capture_worktree_content_digest",
        capture_worktree_content_digest,
        _ORIG_CAPTURE_WORKTREE_DIGEST,
    )
    changed_fn = _resolve_hook(
        "worktree_contents_changed_since",
        worktree_contents_changed_since,
        _ORIG_WORKTREE_CHANGED,
    )

    def _finish(result: VerificationResult | None) -> VerificationResult | None:
        _sync_prior_red_signature(verification_baseline, result)
        _sync_known_baseline_failures(
            known_baseline_failures,
            result,
            on_failure=verification.on_failure,
        )
        _update_completed_since_full(verification_tier_state, tier=plan_tier)
        return result

    def _persist(event: str) -> None:
        if state_tracker is None:
            return
        state_tracker.persist(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="verify",
            last_event=event,
            task_id=task.numeric_id,
            task_title=task.title,
            agent_id=impl.agent_id,
            run_id=impl.run_id,
        )

    def _stop_requested() -> bool:
        return interrupt is not None and interrupt.stop_requested

    def _ordinary_failure(result: VerificationResult) -> bool:
        return (
            not result.timed_out
            and not result.interrupted
            and result.launch_error is None
            and result.exit_code not in (0, None)
        )

    def _run(
        attempt: int,
        *,
        log_path: Path | None = None,
        run_kind: str = "initial",
    ) -> VerificationResult:
        if log_path is None:
            log_path = unique_log_fn(
                config.project_root, cycle_number, attempt=attempt
            )
        _persist("verification running" if attempt == 0 else f"verification re-run {attempt}")
        _log_suite_start(
            log,
            cycle_number=cycle_number,
            command=command,
            attempt=attempt,
            log_path=log_path,
            timeout_minutes=verification.timeout_minutes,
            run_kind=run_kind,
            tier=plan_tier,
            target_count=target_count,
        )
        started = time.monotonic()
        result = run_cmd_fn(
            command,
            project_root=config.project_root,
            log_path=log_path,
            timeout_seconds=verification.timeout_seconds,
            max_memory_bytes=config.resources.max_memory_bytes,
            max_process_memory_bytes=config.resources.max_process_memory_bytes,
            stop_requested=_stop_requested,
        )
        loop_mod._raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="verify",
            agent_id=impl.agent_id,
            run_id=impl.run_id,
        )
        expect_fix = False
        if not result.passed:
            if run_kind == "initial" and _ordinary_failure(result):
                expect_fix = False
            elif run_kind == "flake":
                expect_fix = verification.max_fix_attempts > 0
            elif run_kind == "fix":
                expect_fix = attempt < verification.max_fix_attempts
        elapsed_seconds = time.monotonic() - started
        _log_suite_result(
            log,
            cycle_number=cycle_number,
            attempt=attempt,
            passed=result.passed,
            detail=result.describe(),
            log_path=result.log_path or log_path,
            elapsed_seconds=elapsed_seconds,
            run_kind=run_kind,
            expect_fix=expect_fix,
            tier=plan_tier,
            target_count=target_count,
        )
        if verification_capture is not None:
            verification_capture.note_run(
                result,
                elapsed_seconds=elapsed_seconds,
                run_kind=run_kind,
            )
        return result

    def _flake_log_path() -> Path:
        base = (
            config.project_root
            / ".cyclopsctl"
            / "logs"
            / f"verify-cycle-{cycle_number}-flake.log"
        )
        if not base.exists():
            return base
        for retry in range(2, 101):
            candidate = base.with_name(f"{base.stem}-r{retry}{base.suffix}")
            if not candidate.exists():
                return candidate
        return base

    result = _run(0)
    if result.passed:
        _persist("verification passed")
        return _finish(result)

    initial_failures = _failure_ids(result)
    covered_by_baseline = bool(initial_failures) and set(initial_failures) <= (
        known_baseline_failures or set()
    )
    if covered_by_baseline:
        log.log_warning(
            f"Verification failed with {len(initial_failures)} pre-existing baseline "
            "failure(s) and 0 new regressions; skipping verify-fix.",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            preexisting_failures=len(initial_failures),
        )

    if (
        not covered_by_baseline
        and _ordinary_failure(result)
        and verification.flake_retry
    ):
        signature, test_ids = extract_failure_signature(
            result.output_tail or "",
            log_path=result.log_path,
        )
        prior_red = (
            None
            if verification_baseline is None
            else verification_baseline.get("prior_red_signature")
        )
        if (
            prior_red is not None
            and signature is not None
            and signature == prior_red
        ):
            log.log_warning(
                "Skipping flake retry: failure signature matches the prior cycle's "
                "deterministic failure",
                cycle_number=cycle_number,
                task_id=task.numeric_id,
                matching_failures=len(test_ids),
            )
        else:
            result = _run(1, log_path=_flake_log_path(), run_kind="flake")
            if result.passed:
                _persist("verification passed")
                loop_mod._record_runtime_fact(
                    config,
                    task_id=task.numeric_id,
                    text=(
                        f"Task {task.numeric_id}: verification failed once and passed on an "
                        "immediate rerun with no agent fix."
                    ),
                    extra_tags=("verification", "flaky"),
                )
                return _finish(result)

    max_fix = 0 if covered_by_baseline else verification.max_fix_attempts
    for attempt in range(1, max_fix + 1):
        _persist(f"verification fix attempt {attempt}/{max_fix}")
        new_failures, preexisting_failures = _split_baseline_failures(
            _failure_ids(result),
            known_baseline_failures,
        )
        prompt = build_verification_fix_prompt(
            result,
            task_id=task.numeric_id,
            attempt=attempt,
            max_attempts=max_fix,
            new_failures=new_failures,
            preexisting_failures=preexisting_failures if new_failures else (),
        )
        before_fix_digest = digest_fn(config.project_root)
        before_fix_porcelain = ""
        before_fix_metrics = None
        if verify_fix_allowed_paths is not None:
            from cyclopsctl.maintenance import parse_verification_metrics

            before_fix_porcelain = porcelain_fn(config.project_root)
            before_fix_metrics = parse_verification_metrics(_verification_metrics_text(result))
        if interrupt is not None:
            interrupt.set_active_session(session)
        try:
            fix = session.run_verify_fix(
                loop_mod._agent_prompt(config, prompt, attach_ai_context=False),
            )
        except AgentRunError as fix_exc:
            if fix_exc.interrupted:
                raise
            fix = SendRunResult(
                agent_id=fix_exc.agent_id or impl.agent_id,
                run_id=fix_exc.run_id or "",
                status="cancelled" if fix_exc.budget_exceeded else "error",
                result=fix_exc.result_detail or "",
            )
            reason = _describe_verify_fix_failure(fix_exc)
            log.log_warning(
                "Verification fix agent run failed; cyclopsctl keeps the cycle going "
                "and re-runs the suite to record the state the agent left behind.",
                cycle_number=cycle_number,
                task_id=task.numeric_id,
                attempt=attempt,
                max_attempts=max_fix,
                reason=reason,
                agent_id=fix_exc.agent_id,
                run_id=fix_exc.run_id,
                same_agent_continued=fix_exc.same_agent_continued,
                instant_retries=fix_exc.instant_retries,
            )
            loop_mod._record_runtime_fact(
                config,
                task_id=task.numeric_id,
                text=(
                    f"Task {task.numeric_id}: the verification-fix agent run failed "
                    f"({reason}) in fix attempt {attempt}/{max_fix}; cyclopsctl "
                    "continued the cycle. Long fix rounds that re-run the full suite "
                    "are the usual cause; keep fix tests targeted."
                ),
                extra_tags=("verification", "drop"),
            )
        finally:
            if interrupt is not None:
                interrupt.set_active_session(None)
        log.log_run_complete(
            cycle_number=cycle_number,
            total_cycles=config.cycles,
            phase="verify-fix",
            agent_id=fix.agent_id,
            run_id=fix.run_id,
            status=fix.status,
        )
        loop_mod._raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="verify-fix",
            agent_id=fix.agent_id,
            run_id=fix.run_id,
        )
        changed = changed_fn(
            config.project_root,
            before_fix_digest,
        )
        if changed is False:
            log.log_warning(
                "Verification fix attempt made no working-tree changes; skipping redundant "
                "suite re-run.",
                cycle_number=cycle_number,
                task_id=task.numeric_id,
                attempt=attempt,
            )
            break
        result = _run(attempt, run_kind="fix")
        if verify_fix_allowed_paths is not None and before_fix_metrics is not None:
            _collect_verify_fix_allowed_paths(
                config.project_root,
                before_porcelain=before_fix_porcelain,
                before_metrics=before_fix_metrics,
                after_result=result,
                allowed=verify_fix_allowed_paths,
            )
        if result.passed:
            _persist("verification passed after fix")
            loop_mod._record_runtime_fact(
                config,
                task_id=task.numeric_id,
                text=(
                    f"Task {task.numeric_id}: cyclopsctl's verification run failed once and "
                    f"passed after {attempt} fix attempt(s). Run the targeted tests for the "
                    "files you touch before finishing so the fix round is not needed."
                ),
                extra_tags=("verification",),
            )
            return _finish(result)

    new_failures, _preexisting = _split_baseline_failures(
        _failure_ids(result),
        known_baseline_failures,
    )
    if (
        new_failures
        and verification.escalate_new_regressions
        and verification.on_failure == "continue"
    ):
        before_recovery_porcelain = ""
        before_recovery_metrics = None
        if verify_fix_allowed_paths is not None:
            from cyclopsctl.maintenance import parse_verification_metrics

            before_recovery_porcelain = porcelain_fn(config.project_root)
            before_recovery_metrics = parse_verification_metrics(
                _verification_metrics_text(result)
            )
        action = _escalate_new_verification_regression(
            config,
            task=task,
            cycle_number=cycle_number,
            new_failures=new_failures,
            failure_log_path=result.log_path,
            log=log,
        )
        if action in {"resolved", "widen_paths"}:
            result = _run(max_fix + 1, run_kind="fix")
            if verify_fix_allowed_paths is not None and before_recovery_metrics is not None:
                _collect_verify_fix_allowed_paths(
                    config.project_root,
                    before_porcelain=before_recovery_porcelain,
                    before_metrics=before_recovery_metrics,
                    after_result=result,
                    allowed=verify_fix_allowed_paths,
                )
            if result.passed:
                _persist("verification passed after recovery")
                return _finish(result)

    _persist("verification still failing")
    loop_mod._record_runtime_fact(
        config,
        task_id=task.numeric_id,
        text=(
            f"Task {task.numeric_id}: cyclopsctl's verification ({result.describe()}) was "
            f"still failing after {verification.max_fix_attempts} fix attempt(s); log: {result.log_path}. "
            "The next task should start by checking whether these failures persist."
        ),
        extra_tags=("verification", "failing"),
    )
    if verification.stop_on_failure:
        _finish(result)
        raise VerificationFailedError(
            f"Verification failed for task {task.numeric_id} in cycle {cycle_number}: "
            f"{result.describe()}. Log: {result.log_path}. "
            "([verification] on_failure = \"stop\")",
            cycle_number=cycle_number,
            task_id=task.numeric_id,
            log_path=result.log_path,
        )
    log.log_warning(
        "Verification still failing; continuing the cycle ([verification] on_failure = "
        "\"continue\"). The failure is recorded as a runtime fact.",
        cycle_number=cycle_number,
        detail=result.describe(),
        log_path=str(result.log_path) if result.log_path else None,
    )
    return _finish(result)


def _tag_final_log_path(project_root: Path, tag: str) -> Path:
    safe_tag = re.sub(r"[^A-Za-z0-9._-]+", "-", (tag or "master").strip()) or "master"
    base = project_root / ".cyclopsctl" / "logs" / f"verify-tag-final-{safe_tag}.log"
    if not base.exists():
        return base
    for retry in range(2, 101):
        candidate = base.with_name(f"{base.stem}-r{retry}{base.suffix}")
        if not candidate.exists():
            return candidate
    return base


def _escalate_tag_final_verification_failure(
    config: CyclopsctlConfig,
    *,
    tag: str,
    cycle_number: int,
    failing_tests: Sequence[str],
    failure_log_path: Path | None,
    log: CycleLogger,
) -> str | None:
    """One bounded recovery attempt for a failed end-of-tag full verification gate."""
    loop_mod = _loop_module()
    state = loop_mod._recovery_run.get()
    if state is None or not loop_mod._recovery_should_invoke(state):
        return None
    kind = "tag_final_verification_failed"
    exit_code = 2
    incident_key = f"tag_final:{tag}"
    error_text = (
        f"Tag-final full verification failed for tag {tag}: "
        + (", ".join(failing_tests) if failing_tests else "non-zero exit")
    )
    fn = state.run_recovery_fn or loop_mod.run_recovery
    log.log_warning(
        f"Starting recovery agent ({kind}, exit {exit_code}, incident={incident_key})",
        cycle_number=cycle_number,
        tag=tag,
        kind=kind,
        exit_code=exit_code,
        incident_key=incident_key,
    )
    try:
        outcome = fn(
            config.project_root,
            config,
            tag=tag,
            kind=kind,
            exit_code=exit_code,
            incident_key=incident_key,
            error_text=error_text,
            affected_task_ids=(),
            incident_attempts=state.incident_attempts,
            run_attempts=state.run_recovery_attempts,
            loop_guard=state.guard,
            failure_log_path=failure_log_path,
            api_key=state.api_key,
            stop_requested=state.stop_requested,
            print_on_halt=False,
        )
    except RunInterruptedError:
        raise
    except Exception as exc:
        log.log_warning(
            f"Recovery agent failed ({kind}); falling back to on_failure: {exc}",
            cycle_number=cycle_number,
            tag=tag,
            kind=kind,
            incident_key=incident_key,
            error=str(exc),
        )
        return None
    state.incident_attempts[incident_key] = int(state.incident_attempts.get(incident_key, 0)) + 1
    state.run_recovery_attempts += 1
    action = str(getattr(outcome, "action", "") or "")
    diagnosis = str(getattr(outcome, "diagnosis", "") or "")
    log.log_warning(
        f"Recovery finished ({kind}): action={action} — {diagnosis}",
        cycle_number=cycle_number,
        tag=tag,
        kind=kind,
        incident_key=incident_key,
        action=action,
        diagnosis=diagnosis,
    )
    if action in {"resolved", "widen_paths"}:
        state.result.recovery_attempts += 1
    return action


def _run_tag_final_verification(
    config: CyclopsctlConfig,
    *,
    tag: str | None,
    cycle_number: int,
    verification_tier_state: dict[str, int] | None,
    log: CycleLogger,
    interrupt: RunInterruptController | None,
) -> VerificationResult | None:
    """Run the end-of-tag full verification gate before marking the queue empty."""
    if config.dry_run:
        return None
    verification = config.verification
    if (
        not verification.orchestrator_runs
        or verification.mode != "targeted"
        or not verification.full_on_tag_complete
    ):
        return None
    completed_since_full = (
        int(verification_tier_state.get("completed_since_full", 0))
        if verification_tier_state is not None
        else 0
    )
    if completed_since_full <= 0:
        return None

    command = _resolve_verification_command(config)
    if not command:
        log.log_warning(
            "Tag-final full verification is enabled but no command is configured; skipping.",
            cycle_number=cycle_number,
            tag=tag,
        )
        return None

    loop_mod = _loop_module()
    safe_tag = (tag or loop_mod._resolve_active_tag(config) or "master").strip() or "master"
    run_cmd_fn = _resolve_hook(
        "run_verification_command",
        run_verification_command,
        _ORIG_RUN_VERIFICATION_COMMAND,
    )

    def _stop_requested() -> bool:
        return interrupt is not None and interrupt.stop_requested

    def _run_once(attempt: int) -> VerificationResult:
        log_path = _tag_final_log_path(config.project_root, safe_tag)
        _log_suite_start(
            log,
            cycle_number=cycle_number,
            command=command,
            attempt=attempt,
            log_path=log_path,
            timeout_minutes=verification.timeout_minutes,
            run_kind="tag_full",
            tier="full",
            target_count=None,
        )
        started = time.monotonic()
        result = run_cmd_fn(
            command,
            project_root=config.project_root,
            log_path=log_path,
            timeout_seconds=verification.timeout_seconds,
            max_memory_bytes=config.resources.max_memory_bytes,
            max_process_memory_bytes=config.resources.max_process_memory_bytes,
            stop_requested=_stop_requested,
        )
        loop_mod._raise_if_interrupted(
            interrupt,
            cycle_number=cycle_number,
            phase="verify",
        )
        elapsed_seconds = time.monotonic() - started
        _log_suite_result(
            log,
            cycle_number=cycle_number,
            attempt=attempt,
            passed=result.passed,
            detail=result.describe(),
            log_path=result.log_path or log_path,
            elapsed_seconds=elapsed_seconds,
            run_kind="tag_full",
            expect_fix=False,
            tier="full",
            target_count=None,
        )
        return result

    result = _run_once(0)
    _update_completed_since_full(verification_tier_state, tier="full")
    if result.passed:
        return result

    failing_ids = _failure_ids(result)
    action = _escalate_tag_final_verification_failure(
        config,
        tag=safe_tag,
        cycle_number=cycle_number,
        failing_tests=failing_ids,
        failure_log_path=result.log_path,
        log=log,
    )
    if action in {"resolved", "widen_paths"}:
        result = _run_once(1)
        if result.passed:
            return result
        failing_ids = _failure_ids(result)

    if verification.stop_on_failure:
        raise VerificationFailedError(
            f"Tag-final full verification failed for tag {safe_tag}: "
            f"{result.describe()}. Log: {result.log_path}. "
            "([verification] on_failure = \"stop\")",
            cycle_number=cycle_number,
            task_id=None,
            log_path=result.log_path,
        )

    failing_summary = ", ".join(failing_ids) if failing_ids else result.describe()
    loop_mod._record_runtime_fact(
        config,
        task_id=0,
        text=(
            f"Tag {safe_tag}: tag-final full verification failed ({failing_summary}); "
            f"log: {result.log_path}."
        ),
        extra_tags=("verification", "failing", "tag-final"),
    )
    log.log_warning(
        "Tag-final full verification failed; continuing ([verification] on_failure = "
        "\"continue\"). The failure is recorded as a runtime fact.",
        cycle_number=cycle_number,
        tag=safe_tag,
        detail=result.describe(),
        failing_tests=list(failing_ids),
        log_path=str(result.log_path) if result.log_path else None,
    )
    return result
