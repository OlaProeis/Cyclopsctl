"""Orchestrator-owned verification run (``[verification]`` section).

Letting every implementation agent decide when to run the full test suite is
what made overnight runs unstable: a Bevy/Rust project runs 10+ minutes of
``cargo test`` two to four times per cycle, the builds overlap with the next
retry, and the host runs out of RAM. With ``run_by = "orchestrator"``
cyclopsctl runs the project's verification command **once per cycle**, after
the implementation phase and before the update phase, as a low-priority
subprocess inside a memory-capped job object, with output written to
``.cyclopsctl/logs/verify-cycle-N.log``. Agents are told to run only the
targeted tests for the files they touched.

On failure the same implementation agent gets a bounded number of fix
follow-ups (``max_fix_attempts``); after that the cycle either continues
(``on_failure = "continue"``, default: the task is still marked done and a
runtime fact records the red suite) or stops (``on_failure = "stop"``).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.subprocess_util import run_bytes

logger = logging.getLogger(__name__)

VERIFICATION_RUN_BY_CHOICES: tuple[str, ...] = ("orchestrator", "agent", "off")
VERIFICATION_ON_FAILURE_CHOICES: tuple[str, ...] = ("continue", "stop")

DEFAULT_VERIFICATION_RUN_BY = "orchestrator"
DEFAULT_VERIFICATION_EVERY_N_CYCLES = 1
DEFAULT_VERIFICATION_TIMEOUT_MINUTES = 30
DEFAULT_VERIFICATION_MAX_FIX_ATTEMPTS = 1
DEFAULT_VERIFICATION_ON_FAILURE = "continue"
DEFAULT_VERIFICATION_MODE = "targeted"
DEFAULT_VERIFICATION_TARGETED_COMMAND = ""
DEFAULT_VERIFICATION_FULL_EVERY_N_CYCLES = 5
DEFAULT_VERIFICATION_FULL_ON_TAG_COMPLETE = True

VERIFICATION_MODE_CHOICES: tuple[str, ...] = ("targeted", "full")

# Characters of trailing output shown to the fix agent and kept in facts.
OUTPUT_TAIL_CHARS = 6_000
# Failure-signature parsing reads at most this much from a verification log file.
FAILURE_SIGNATURE_LOG_TAIL_BYTES = 256 * 1024

_VERIFICATION_KEYS: tuple[str, ...] = (
    "run_by",
    "command",
    "every_n_cycles",
    "timeout_minutes",
    "max_fix_attempts",
    "on_failure",
    "flake_retry",
    "escalate_new_regressions",
    "mode",
    "targeted_command",
    "full_every_n_cycles",
    "full_on_tag_complete",
)

_RE_PYTEST_FAILED = re.compile(r"^FAILED\s+([^\s-]+)")
_RE_CARGO_FAILED = re.compile(r"^test\s+(\S+)\s+\.\.\.\s+FAILED$")
_RE_GO_FAILED = re.compile(r"^---\s+FAIL:\s+(\S+)")
_RE_JEST_FAILED = re.compile(r"^\s*(?:FAIL|×|✕)\s+(.+)$")

_TEST_FILE_SUFFIXES: tuple[str, ...] = (
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".go",
    ".rs",
)


class VerificationConfigError(ValueError):
    """Invalid ``[verification]`` setting."""


class VerificationFailedError(RuntimeError):
    """Raised when ``on_failure = "stop"`` and the suite is still red after fixes."""

    def __init__(self, message: str, *, cycle_number: int, task_id: int, log_path: Path | None):
        super().__init__(message)
        self.cycle_number = cycle_number
        self.task_id = task_id
        self.log_path = log_path


@dataclass(frozen=True)
class VerificationConfig:
    """Who runs the full verification command and how it is bounded."""

    run_by: str = DEFAULT_VERIFICATION_RUN_BY
    # ``None`` → the ``## Verification`` block of the current handover.
    command: str | None = None
    every_n_cycles: int = DEFAULT_VERIFICATION_EVERY_N_CYCLES
    # ``None`` disables the wall-clock limit.
    timeout_minutes: int | None = DEFAULT_VERIFICATION_TIMEOUT_MINUTES
    max_fix_attempts: int = DEFAULT_VERIFICATION_MAX_FIX_ATTEMPTS
    on_failure: str = DEFAULT_VERIFICATION_ON_FAILURE
    flake_retry: bool = True
    escalate_new_regressions: bool = True
    mode: Literal["targeted", "full"] = DEFAULT_VERIFICATION_MODE
    targeted_command: str = DEFAULT_VERIFICATION_TARGETED_COMMAND
    full_every_n_cycles: int = DEFAULT_VERIFICATION_FULL_EVERY_N_CYCLES
    full_on_tag_complete: bool = DEFAULT_VERIFICATION_FULL_ON_TAG_COMPLETE

    @property
    def orchestrator_runs(self) -> bool:
        return self.run_by == "orchestrator"

    @property
    def agent_runs(self) -> bool:
        return self.run_by == "agent"

    @property
    def stop_on_failure(self) -> bool:
        return self.on_failure == "stop"

    def due(self, cycle_number: int) -> bool:
        """Whether the orchestrator should run verification for this cycle."""
        if not self.orchestrator_runs:
            return False
        return cycle_number % max(1, self.every_n_cycles) == 0

    @property
    def timeout_seconds(self) -> float | None:
        return None if self.timeout_minutes is None else float(self.timeout_minutes * 60)


def _parse_positive_int(key: str, raw: Any, *, allow_zero: bool) -> int:
    if isinstance(raw, bool):
        raise VerificationConfigError(f"verification.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise VerificationConfigError(
            f"verification.{key} must be an integer (got: {raw!r})"
        ) from exc
    minimum = 0 if allow_zero else 1
    if value < minimum:
        raise VerificationConfigError(f"verification.{key} must be >= {minimum} (got: {value})")
    return value


def _parse_choice(key: str, raw: Any, choices: tuple[str, ...]) -> str:
    value = str(raw).strip().lower()
    if value not in choices:
        raise VerificationConfigError(
            f"verification.{key} must be one of {', '.join(choices)} (got: {raw!r})"
        )
    return value


def _parse_strict_bool(key: str, raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    raise VerificationConfigError(f"verification.{key} must be a boolean (got: {raw!r})")


def _parse_verification_string(key: str, raw: Any) -> str:
    if not isinstance(raw, str):
        raise VerificationConfigError(f"verification.{key} must be a string (got: {raw!r})")
    return raw.strip()


def _normalize_test_id(raw: str) -> str:
    return raw.replace("\\", "/").strip()


def _extract_test_ids_from_output(text: str) -> set[str]:
    ids: set[str] = set()
    for line in text.splitlines():
        for pattern in (_RE_PYTEST_FAILED, _RE_CARGO_FAILED, _RE_GO_FAILED, _RE_JEST_FAILED):
            match = pattern.match(line)
            if match:
                ids.add(_normalize_test_id(match.group(1)))
                break
    return ids


def _verification_text_for_signature(output_tail: str, log_path: Path | None) -> str:
    if log_path is not None and log_path.is_file():
        try:
            data = log_path.read_bytes()
        except OSError:
            return output_tail
        return data[-FAILURE_SIGNATURE_LOG_TAIL_BYTES:].decode("utf-8", errors="replace")
    return output_tail


def extract_failure_signature(
    output_tail: str,
    *,
    log_path: Path | None = None,
) -> tuple[str | None, tuple[str, ...]]:
    """Derive a stable hash and sorted failing test IDs from verification output."""
    text = _verification_text_for_signature(output_tail, log_path)
    test_ids = sorted(_extract_test_ids_from_output(text))
    if not test_ids:
        return None, ()
    digest = hashlib.sha256("\n".join(test_ids).encode("utf-8")).hexdigest()
    return digest, tuple(test_ids)


def _looks_like_test_file_path(path: str) -> bool:
    if "/" not in path:
        return False
    lowered = path.lower()
    return any(lowered.endswith(suffix) for suffix in _TEST_FILE_SUFFIXES)


def _file_path_from_runner_id(test_id: str) -> str | None:
    normalized = _normalize_test_id(test_id)
    if "::" in normalized:
        candidate = normalized.split("::", 1)[0]
        if _looks_like_test_file_path(candidate):
            return candidate
    if " › " in normalized:
        head = normalized.split(" › ", 1)[0].strip()
        if _looks_like_test_file_path(head):
            return head
    if _looks_like_test_file_path(normalized):
        return normalized
    return None


def extract_failing_test_files(failed_tests: Sequence[str]) -> tuple[str, ...]:
    """Repo-relative test file paths inferred from runner test IDs, when present."""
    paths: set[str] = set()
    for test_id in failed_tests:
        path = _file_path_from_runner_id(test_id)
        if path is not None:
            paths.add(path)
    return tuple(sorted(paths))


def parse_verification_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> VerificationConfig:
    """Parse ``[verification]`` with CLI overrides. Missing keys keep the defaults."""
    section_raw = file_cfg.get("verification")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise VerificationConfigError("verification section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - set(_VERIFICATION_KEYS))
    if unknown:
        raise VerificationConfigError(
            "unknown verification key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(_VERIFICATION_KEYS)
        )

    def _pick(key: str) -> Any:
        # CLI flags are namespaced (``--verification-run-by`` → ``verification_run_by``).
        value = cli.get(f"verification_{key}")
        if value is None:
            value = section.get(key)
        return value

    defaults = VerificationConfig()

    run_by_raw = _pick("run_by")
    run_by = defaults.run_by if run_by_raw is None else _parse_choice(
        "run_by", run_by_raw, VERIFICATION_RUN_BY_CHOICES
    )

    command_raw = _pick("command")
    command: str | None
    if command_raw is None:
        command = None
    else:
        command = str(command_raw).strip() or None

    every_raw = _pick("every_n_cycles")
    every_n_cycles = (
        defaults.every_n_cycles
        if every_raw is None
        else _parse_positive_int("every_n_cycles", every_raw, allow_zero=False)
    )

    timeout_raw = _pick("timeout_minutes")
    timeout_minutes: int | None
    if timeout_raw is None:
        timeout_minutes = defaults.timeout_minutes
    else:
        parsed = _parse_positive_int("timeout_minutes", timeout_raw, allow_zero=True)
        timeout_minutes = None if parsed == 0 else parsed

    fix_raw = _pick("max_fix_attempts")
    max_fix_attempts = (
        defaults.max_fix_attempts
        if fix_raw is None
        else _parse_positive_int("max_fix_attempts", fix_raw, allow_zero=True)
    )

    on_failure_raw = _pick("on_failure")
    on_failure = defaults.on_failure if on_failure_raw is None else _parse_choice(
        "on_failure", on_failure_raw, VERIFICATION_ON_FAILURE_CHOICES
    )

    flake_raw = _pick("flake_retry")
    flake_retry = (
        defaults.flake_retry
        if flake_raw is None
        else _parse_strict_bool("flake_retry", flake_raw)
    )

    escalate_raw = _pick("escalate_new_regressions")
    escalate_new_regressions = (
        defaults.escalate_new_regressions
        if escalate_raw is None
        else _parse_strict_bool("escalate_new_regressions", escalate_raw)
    )

    mode_raw = _pick("mode")
    mode_parsed = defaults.mode if mode_raw is None else _parse_choice(
        "mode", mode_raw, VERIFICATION_MODE_CHOICES
    )
    mode: Literal["targeted", "full"] = mode_parsed  # type: ignore[assignment]

    targeted_raw = _pick("targeted_command")
    targeted_command = (
        defaults.targeted_command
        if targeted_raw is None
        else _parse_verification_string("targeted_command", targeted_raw)
    )

    full_every_raw = _pick("full_every_n_cycles")
    full_every_n_cycles = (
        defaults.full_every_n_cycles
        if full_every_raw is None
        else _parse_positive_int("full_every_n_cycles", full_every_raw, allow_zero=True)
    )

    full_on_tag_raw = _pick("full_on_tag_complete")
    full_on_tag_complete = (
        defaults.full_on_tag_complete
        if full_on_tag_raw is None
        else _parse_strict_bool("full_on_tag_complete", full_on_tag_raw)
    )

    return VerificationConfig(
        run_by=run_by,
        command=command,
        every_n_cycles=every_n_cycles,
        timeout_minutes=timeout_minutes,
        max_fix_attempts=max_fix_attempts,
        on_failure=on_failure,
        flake_retry=flake_retry,
        escalate_new_regressions=escalate_new_regressions,
        mode=mode,
        targeted_command=targeted_command,
        full_every_n_cycles=full_every_n_cycles,
        full_on_tag_complete=full_on_tag_complete,
    )


def format_verification_summary(config: VerificationConfig) -> str:
    """One-line summary for the launch overview and logs."""
    if config.run_by == "off":
        return "off (nobody runs the full suite)"
    if config.agent_runs:
        return "agent runs the full suite (legacy)"
    every = "every cycle" if config.every_n_cycles == 1 else f"every {config.every_n_cycles} cycles"
    timeout = "no timeout" if config.timeout_minutes is None else f"{config.timeout_minutes}m timeout"
    return (
        f"cyclopsctl runs `{config.command or '<handover command>'}` {every}, {timeout}, "
        f"{config.max_fix_attempts} fix attempt(s), on failure: {config.on_failure}"
    )


def verification_command_from_handover(handover_path: Path) -> str | None:
    """Read the command inside the ``## Verification`` fenced block, if any."""
    if not handover_path.is_file():
        return None
    try:
        text = handover_path.read_text(encoding="utf-8")
    except OSError:
        return None
    in_section = False
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            in_section = stripped == "## Verification"
            in_fence = False
            continue
        if not in_section:
            continue
        if stripped.startswith("```"):
            if in_fence:
                return None
            in_fence = True
            continue
        if in_fence and stripped:
            return stripped
    return None


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of one verification command run."""

    command: str
    exit_code: int | None
    duration_seconds: float
    log_path: Path | None
    output_tail: str
    timed_out: bool = False
    interrupted: bool = False
    launch_error: str | None = None

    @property
    def passed(self) -> bool:
        return (
            self.exit_code == 0
            and not self.timed_out
            and not self.interrupted
            and self.launch_error is None
        )

    def describe(self) -> str:
        if self.launch_error:
            return f"could not start `{self.command}`: {self.launch_error}"
        if self.interrupted:
            return f"`{self.command}` was interrupted after {int(self.duration_seconds)}s"
        if self.timed_out:
            return f"`{self.command}` timed out after {int(self.duration_seconds)}s"
        return f"`{self.command}` exited with code {self.exit_code} in {int(self.duration_seconds)}s"


def _low_priority_popen_kwargs() -> dict[str, Any]:
    """Run the suite below normal priority, in its own hidden console.

    ``CREATE_NO_WINDOW`` matters more than it looks: without it the build tree
    shares the operator's console, and when that console stops being read
    (IDE terminal whose editor crashed) cargo/link.exe block on exit and
    cannot even be killed until the console recovers.
    """
    if sys.platform == "win32":
        from cyclopsctl.console import detached_console_popen_kwargs, merge_creationflags

        return merge_creationflags(
            {
                "creationflags": (
                    subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NEW_PROCESS_GROUP
                )
            },
            detached_console_popen_kwargs(),
        )

    def _nice() -> None:  # pragma: no cover - POSIX only
        try:
            os.nice(10)
        except OSError:
            pass

    return {"preexec_fn": _nice, "start_new_session": True}


def _kill_process_tree(process: subprocess.Popen[Any]) -> None:
    """Kill the verification process and everything it spawned."""
    from cyclopsctl.process_tree import kill_descendants

    if sys.platform == "win32":
        from cyclopsctl.console import detached_console_popen_kwargs

        try:
            run_bytes(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                timeout=30,
                creationflags=detached_console_popen_kwargs().get("creationflags"),
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:  # pragma: no cover - POSIX only
        import signal

        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass
    try:
        process.kill()
    except OSError:
        pass
    kill_descendants(process.pid)


def _read_tail(path: Path, limit: int = OUTPUT_TAIL_CHARS) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def run_verification_command(
    command: str,
    *,
    project_root: Path,
    log_path: Path,
    timeout_seconds: float | None,
    max_memory_bytes: int | None = None,
    max_process_memory_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
    stop_requested: Callable[[], bool] | None = None,
    poll_seconds: float = 2.0,
) -> VerificationResult:
    """Run ``command`` through the shell, bounded by time and (Windows) memory.

    Output (stdout+stderr) goes to ``log_path``; only the tail is returned.
    ``stop_requested`` is polled every ``poll_seconds`` so an operator Ctrl-C
    kills the suite instead of waiting for it. Never raises for a failing or
    missing command — the result carries it.
    """
    from cyclopsctl.job_object import assign_memory_capped_job

    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    job = None
    try:
        with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
            log_file.write(f"$ {command}\n(cwd: {project_root})\n\n")
            log_file.flush()
            try:
                process = subprocess.Popen(
                    command,
                    shell=True,
                    cwd=str(project_root),
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    env=dict(env) if env is not None else None,
                    **_low_priority_popen_kwargs(),
                )
            except OSError as exc:
                return VerificationResult(
                    command=command,
                    exit_code=None,
                    duration_seconds=time.monotonic() - started,
                    log_path=log_path,
                    output_tail="",
                    launch_error=str(exc),
                )
            if max_memory_bytes:
                try:
                    job = assign_memory_capped_job(
                        process.pid,
                        max_memory_bytes,
                        max_process_memory_bytes=max_process_memory_bytes,
                    )
                except Exception:
                    logger.debug("Job object for verification run failed", exc_info=True)
            timed_out = False
            interrupted = False
            exit_code: int | None = None
            while True:
                try:
                    exit_code = process.wait(timeout=poll_seconds)
                    break
                except subprocess.TimeoutExpired:
                    pass
                elapsed = time.monotonic() - started
                if stop_requested is not None and stop_requested():
                    interrupted = True
                    log_file.write("\n[cyclopsctl] stop requested; killing the verification tree\n")
                    log_file.flush()
                    _kill_process_tree(process)
                    break
                if timeout_seconds is not None and elapsed >= timeout_seconds:
                    timed_out = True
                    log_file.write(
                        f"\n[cyclopsctl] verification timed out after {int(timeout_seconds)}s; "
                        "killing the process tree\n"
                    )
                    log_file.flush()
                    _kill_process_tree(process)
                    break
            duration = time.monotonic() - started
            log_file.write(
                f"\n[cyclopsctl] exit code: {exit_code} after {int(duration)}s"
                f"{' (timed out)' if timed_out else ''}{' (interrupted)' if interrupted else ''}\n"
            )
    finally:
        if job is not None:
            job.close()
    return VerificationResult(
        command=command,
        exit_code=exit_code,
        duration_seconds=duration,
        log_path=log_path,
        output_tail=_read_tail(log_path),
        timed_out=timed_out,
        interrupted=interrupted,
    )


def verification_log_path(project_root: Path, cycle_number: int, *, attempt: int = 0) -> Path:
    suffix = "" if attempt == 0 else f"-fix{attempt}"
    return project_root / ".cyclopsctl" / "logs" / f"verify-cycle-{cycle_number}{suffix}.log"


def unique_verification_log_path(
    project_root: Path,
    cycle_number: int,
    *,
    attempt: int = 0,
    max_retries: int = 99,
) -> Path:
    """Like :func:`verification_log_path` but never reuses an existing file.

    A cycle that is retried (bridge death, transient failure) runs
    verification again under the same cycle number; the first run's log -
    often the one that explains the failure - must not be overwritten.
    Retries get ``verify-cycle-N-r2.log``, ``-r3`` ...
    """
    base = verification_log_path(project_root, cycle_number, attempt=attempt)
    if not base.exists():
        return base
    for retry in range(2, max_retries + 2):
        candidate = base.with_name(f"{base.stem}-r{retry}{base.suffix}")
        if not candidate.exists():
            return candidate
    return base


def _failure_list_section(title: str, failures: Sequence[str]) -> str:
    lines = [title, ""]
    for item in failures:
        lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines)


def build_verification_fix_prompt(
    result: VerificationResult,
    *,
    task_id: int,
    attempt: int,
    max_attempts: int,
    new_failures: Sequence[str] = (),
    preexisting_failures: Sequence[str] = (),
) -> str:
    """Same-agent follow-up asking for a targeted fix of the red suite."""
    tail = result.output_tail.strip() or "(no output captured)"
    header = (
        "# Verification failed — fix attempt "
        f"{attempt}/{max_attempts} (Task {task_id})\n\n"
        f"cyclopsctl ran the project's full verification command after your "
        f"implementation and it failed: {result.describe()}.\n\n"
        "Fix the failures caused by this task's changes. Rules:\n"
        "- Do NOT run the full suite yourself; cyclopsctl will re-run it after you finish.\n"
        "- Run only the specific failing tests (single test binary / test name filter) "
        "while iterating.\n"
        "- If a failure is pre-existing and unrelated to this task, say so explicitly in "
        "your final message and leave it alone.\n"
        "- Do not edit current-handover-prompt.md or update-handover-prompt.md.\n\n"
    )
    regression_block = ""
    if new_failures:
        regression_block = _failure_list_section(
            "**New failures introduced by this task (fix these)**",
            new_failures,
        )
        regression_block += (
            "Updating failing test or fixture files under `tests/` to match this task's "
            "intentional behavior change is allowed during verify-fix.\n\n"
        )
        if preexisting_failures:
            regression_block += _failure_list_section(
                "**Pre-existing baseline failures (leave alone)**",
                preexisting_failures,
            )
    return (
        header
        + regression_block
        + f"Full log: {result.log_path}\n\n"
        "Tail of the output:\n"
        "```text\n"
        f"{tail}\n"
        "```\n"
    )


_PYTEST_FILE_CAP = 25
_JS_SOURCE_SUFFIXES: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_PRODUCTION_SUFFIXES: frozenset[str] = frozenset(
    {".py", ".rs", ".go", *_JS_SOURCE_SUFFIXES}
)
_DOC_BASENAMES: frozenset[str] = frozenset({"readme.md", "changelog.md"})
_RUST_CRATE_ROOT_FILES: frozenset[str] = frozenset({"lib.rs", "main.rs", "mod.rs"})


@dataclass(frozen=True)
class ResolvedVerificationPlan:
    """Targeted, full, or skipped verification for one cycle."""

    tier: Literal["targeted", "full", "skip"]
    command: str | None
    target_files: tuple[str, ...]
    reason: str


def resolve_verification_plan(
    config: VerificationConfig,
    *,
    full_command: str,
    project_root: Path,
    cycle_number: int,
    completed_since_full: int,
    task_paths: Sequence[str],
    changed_paths: Sequence[str],
    is_tag_complete_check: bool = False,
) -> ResolvedVerificationPlan:
    """Map task paths and changed files to a targeted, full, or skipped command.

    Filesystem checks are read-only. ``cycle_number`` is recorded on the periodic
    full-suite reason so operators can see which cycle forced the suite.
    """
    root = project_root.resolve()
    forced = _forced_full_reason(
        config,
        cycle_number=cycle_number,
        completed_since_full=completed_since_full,
        is_tag_complete_check=is_tag_complete_check,
    )
    if forced is not None:
        return ResolvedVerificationPlan("full", full_command, (), forced)

    changed = _normalize_rel_paths(changed_paths, root)
    if changed and all(_is_bookkeeping_doc(path) for path in changed):
        return ResolvedVerificationPlan(
            "skip",
            None,
            (),
            "docs-only change; full suite deferred",
        )

    candidates = tuple(
        sorted(
            {
                path
                for path in (*_normalize_rel_paths(task_paths, root), *changed)
                if not _is_excluded_candidate(path)
            }
        )
    )
    template = config.targeted_command.strip()
    if template and "{files}" not in template:
        return ResolvedVerificationPlan(
            "targeted",
            template,
            (),
            "explicit targeted command",
        )

    kind = _detect_verification_kind(full_command)
    if template and "{files}" in template:
        files = _matching_files_for_kind(root, candidates, kind)
        if files:
            shown = files[:_PYTEST_FILE_CAP] if kind == "pytest" else files
            return ResolvedVerificationPlan(
                "targeted",
                template.replace("{files}", _quote_paths(shown)),
                shown,
                "targeted command template",
            )
    else:
        derived = _derive_targeted_command(root, candidates, full_command, kind)
        if derived is not None:
            return derived

    if any(_is_production_source(path) for path in candidates):
        return ResolvedVerificationPlan(
            "full",
            full_command,
            (),
            "no matching targeted tests found; falling back to full suite",
        )
    return ResolvedVerificationPlan("skip", None, (), "no production changes to verify")


def _forced_full_reason(
    config: VerificationConfig,
    *,
    cycle_number: int,
    completed_since_full: int,
    is_tag_complete_check: bool,
) -> str | None:
    if is_tag_complete_check and config.full_on_tag_complete:
        return "tag completion requires full verification"
    if config.mode == "full":
        return "verification mode is full"
    if (
        config.full_every_n_cycles > 0
        and (completed_since_full + 1) >= config.full_every_n_cycles
    ):
        return (
            f"full suite every {config.full_every_n_cycles} cycles "
            f"(cycle {cycle_number})"
        )
    return None


def _normalize_rel_paths(paths: Sequence[str], root: Path) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw in paths:
        text = str(raw).strip().replace("\\", "/")
        if not text:
            continue
        candidate = Path(text)
        if candidate.is_absolute():
            try:
                rel = candidate.resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
        else:
            rel = text[2:] if text.startswith("./") else text
            rel = rel.lstrip("/")
            if not rel or rel.startswith("../"):
                continue
        normalized.append(rel)
    return tuple(normalized)


def _is_bookkeeping_doc(rel: str) -> bool:
    lower = rel.lower()
    if lower.startswith("docs/") or lower.startswith("ai-context/"):
        return True
    name = lower.rsplit("/", 1)[-1]
    if name in _DOC_BASENAMES or lower.endswith(".md"):
        return True
    return False


def _is_excluded_candidate(rel: str) -> bool:
    return rel.lower().startswith(".cyclopsctl/") or _is_bookkeeping_doc(rel)


def _is_production_source(rel: str) -> bool:
    if _is_excluded_candidate(rel) or _is_test_path(rel):
        return False
    return Path(rel).suffix.lower() in _PRODUCTION_SUFFIXES


def _is_test_path(rel: str) -> bool:
    name = Path(rel).name.lower()
    if name == "conftest.py":
        return True
    if name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py")):
        return True
    if name.endswith("_test.go"):
        return True
    if ".test." in name or ".spec." in name:
        return True
    parts = rel.lower().split("/")
    return name.endswith(".rs") and "tests" in parts


def _detect_verification_kind(full_command: str) -> str:
    if re.search(r"\bcargo(?:\.exe)?\s+test\b", full_command, re.IGNORECASE):
        return "cargo"
    if re.search(r"\bgo(?:\.exe)?\s+test\b", full_command, re.IGNORECASE):
        return "go"
    if re.search(r"\bpytest\b", full_command, re.IGNORECASE):
        return "pytest"
    if re.search(r"\bvitest\b", full_command, re.IGNORECASE):
        return "vitest"
    if re.search(r"\bjest\b", full_command, re.IGNORECASE):
        return "jest"
    return ""


def _matching_files_for_kind(
    root: Path, candidates: Sequence[str], kind: str
) -> tuple[str, ...]:
    if kind == "pytest":
        return _pytest_test_files(root, candidates)
    if kind in {"jest", "vitest"}:
        return _js_test_files(root, candidates)
    if kind == "go":
        return tuple(
            path for path in candidates if path.endswith(".go") and (root / path).is_file()
        )
    if kind == "cargo":
        return tuple(
            path for path in candidates if path.endswith(".rs") and (root / path).is_file()
        )
    return ()


def _derive_targeted_command(
    root: Path,
    candidates: Sequence[str],
    full_command: str,
    kind: str,
) -> ResolvedVerificationPlan | None:
    if kind == "pytest":
        files = _pytest_test_files(root, candidates)[:_PYTEST_FILE_CAP]
        if not files:
            return None
        prefix = _command_prefix(full_command, "pytest")
        return ResolvedVerificationPlan(
            "targeted",
            f"{prefix} -q {_quote_paths(files)}",
            files,
            "pytest targeted files",
        )
    if kind == "cargo":
        return _cargo_plan(root, candidates)
    if kind == "go":
        return _go_plan(root, candidates)
    if kind in {"jest", "vitest"}:
        files = _js_test_files(root, candidates)
        if not files:
            return None
        prefix = _command_prefix(full_command, kind)
        return ResolvedVerificationPlan(
            "targeted",
            f"{prefix} {_quote_paths(files)}",
            files,
            f"{kind} targeted files",
        )
    return None


def _pytest_test_files(root: Path, candidates: Sequence[str]) -> tuple[str, ...]:
    found: set[str] = set()
    tests_root = root / "tests"
    for rel in candidates:
        path = root / rel
        if path.is_file() and _is_direct_pytest_file(rel):
            found.add(rel)
        if Path(rel).suffix.lower() != ".py" or _is_test_path(rel):
            continue
        stem = Path(rel).stem
        if not stem or not tests_root.is_dir():
            continue
        for test_path in tests_root.rglob("*.py"):
            if not test_path.is_file():
                continue
            if _pytest_name_matches_stem(test_path.name, stem):
                found.add(test_path.resolve().relative_to(root).as_posix())
    return tuple(sorted(found))


def _is_direct_pytest_file(rel: str) -> bool:
    name = Path(rel).name
    if not name.endswith(".py") or name == "conftest.py":
        return False
    return name.startswith("test_") or name.endswith("_test.py")


def _pytest_name_matches_stem(name: str, stem: str) -> bool:
    if name == "conftest.py" or not name.endswith(".py"):
        return False
    base = name[: -len(".py")]
    if base == f"test_{stem}":
        return True
    if base.startswith(f"test_{stem}_") and len(base) > len(f"test_{stem}_"):
        return True
    prefix = "test_"
    suffix = f"_{stem}"
    return base.startswith(prefix) and base.endswith(suffix) and len(base) > len(prefix) + len(suffix)


def _cargo_plan(root: Path, candidates: Sequence[str]) -> ResolvedVerificationPlan | None:
    rust_files = [
        path for path in candidates if path.endswith(".rs") and (root / path).is_file()
    ]
    if not rust_files:
        return None
    modules = [_rust_module_name(path) for path in rust_files]
    if len(rust_files) == 1 and modules[0] is not None:
        return ResolvedVerificationPlan(
            "targeted",
            f"cargo test {modules[0]}",
            (rust_files[0],),
            "cargo module filter",
        )
    packages: list[str] = []
    for rel in rust_files:
        name = _nearest_cargo_package(root, rel)
        if name and name not in packages:
            packages.append(name)
    if not packages:
        return None
    flags = " ".join(f"-p {name}" for name in sorted(packages))
    return ResolvedVerificationPlan(
        "targeted",
        f"cargo test {flags}",
        tuple(sorted(rust_files)),
        "cargo package filter",
    )


def _rust_module_name(rel: str) -> str | None:
    parts = rel.split("/")
    if len(parts) < 2 or parts[-2] != "src" or not parts[-1].endswith(".rs"):
        return None
    if parts[-1] in _RUST_CRATE_ROOT_FILES:
        return None
    return parts[-1][: -len(".rs")]


def _nearest_cargo_package(root: Path, rel: str) -> str | None:
    current = (root / rel).parent
    root_resolved = root.resolve()
    while True:
        try:
            current.resolve().relative_to(root_resolved)
        except ValueError:
            return None
        manifest = current / "Cargo.toml"
        if manifest.is_file():
            name = _cargo_package_name(manifest)
            if name:
                return name
        if current.resolve() == root_resolved:
            return None
        parent = current.parent
        if parent == current:
            return None
        current = parent


def _cargo_package_name(manifest: Path) -> str | None:
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    in_package = False
    for line in lines:
        stripped = line.split("#", 1)[0].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_package = stripped == "[package]"
            continue
        if not in_package or not stripped.startswith("name"):
            continue
        _key, sep, rest = stripped.partition("=")
        if not sep:
            continue
        name = rest.strip().strip('"').strip("'")
        return name or None
    return None


def _go_plan(root: Path, candidates: Sequence[str]) -> ResolvedVerificationPlan | None:
    go_files = [
        path for path in candidates if path.endswith(".go") and (root / path).is_file()
    ]
    if not go_files:
        return None
    dirs: list[str] = []
    for rel in go_files:
        parent = Path(rel).parent.as_posix()
        if parent not in dirs:
            dirs.append(parent)
    args = ["go", "test"]
    for directory in sorted(dirs):
        if directory in {"", "."}:
            args.append("./...")
        else:
            args.append(f"./{directory}/...")
    return ResolvedVerificationPlan(
        "targeted",
        " ".join(args),
        tuple(sorted(go_files)),
        "go package tests",
    )


def _js_test_files(root: Path, candidates: Sequence[str]) -> tuple[str, ...]:
    found: set[str] = set()
    for rel in candidates:
        path = root / rel
        if path.is_file() and _is_js_test_name(Path(rel).name):
            found.add(rel)
        if Path(rel).suffix.lower() not in _JS_SOURCE_SUFFIXES or _is_js_test_name(Path(rel).name):
            continue
        stem = Path(rel).stem
        parent = Path(rel).parent
        for candidate in _js_test_candidates(parent, stem):
            if (root / candidate).is_file():
                found.add(candidate.as_posix())
    return tuple(sorted(found))


def _is_js_test_name(name: str) -> bool:
    lower = name.lower()
    return ".test." in lower or ".spec." in lower


def _js_test_candidates(parent: Path, stem: str) -> tuple[Path, ...]:
    names: list[Path] = []
    for suffix in _JS_SOURCE_SUFFIXES:
        file_name_test = f"{stem}.test{suffix}"
        file_name_spec = f"{stem}.spec{suffix}"
        names.append(parent / file_name_test)
        names.append(parent / file_name_spec)
        names.append(parent / "__tests__" / file_name_test)
        names.append(parent / "__tests__" / file_name_spec)
    parts = parent.parts
    if parts and parts[0] == "src":
        mirrored = Path("tests").joinpath(*parts[1:])
        for suffix in _JS_SOURCE_SUFFIXES:
            names.append(mirrored / f"{stem}.test{suffix}")
            names.append(mirrored / f"{stem}.spec{suffix}")
    return tuple(names)


def _command_prefix(full_command: str, tool: str) -> str:
    try:
        tokens = shlex.split(full_command, posix=(os.name != "nt"))
    except ValueError:
        tokens = full_command.split()
    tool_lower = tool.lower()
    for index, token in enumerate(tokens):
        base = Path(token).name.lower()
        if base == tool_lower or base.startswith(f"{tool_lower}."):
            return " ".join(tokens[: index + 1])
    if tool_lower == "pytest":
        return "python -m pytest"
    return tool


def _quote_paths(paths: Sequence[str]) -> str:
    return " ".join(shlex.quote(path) for path in paths)


__all__ = [
    "DEFAULT_VERIFICATION_RUN_BY",
    "VERIFICATION_ON_FAILURE_CHOICES",
    "VERIFICATION_RUN_BY_CHOICES",
    "ResolvedVerificationPlan",
    "VerificationConfig",
    "VerificationConfigError",
    "VerificationFailedError",
    "VerificationResult",
    "build_verification_fix_prompt",
    "extract_failure_signature",
    "extract_failing_test_files",
    "format_verification_summary",
    "parse_verification_config",
    "resolve_verification_plan",
    "run_verification_command",
    "unique_verification_log_path",
    "verification_log_path",
    "verification_command_from_handover",
]
