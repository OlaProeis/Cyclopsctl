"""Verification metrics, test-weakening detection, and dirty-tree-safe snapshots.

Snapshot capture uses a temporary ``GIT_INDEX_FILE`` started from ``HEAD`` (when
present) plus porcelain, excluding ``.cyclopsctl`` and secret paths, then
``git write-tree``. ``HEAD`` and the operator index stay put. Restore writes
that tree back and removes files maintenance created, without touching
``.cyclopsctl``, secret paths, or the operator index.
"""

from __future__ import annotations

import json
import logging
import os
import re
import statistics
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from cyclopsctl.cloud_executor import _is_secret_path, _porcelain_path
from cyclopsctl.config import MaintenanceConfig
from cyclopsctl.task_commit import (
    TaskCommitPlan,
    commit_staged_plan,
    git_author_ident_configured,
    is_test_or_fixture_path,
)
from cyclopsctl.iteration_tree import (
    _apply_porcelain,
    _denied,
    _diff_paths,
    _git,
    _git_bytes,
    _git_reason,
    _porcelain_paths,
    _strip_denied,
)
from cyclopsctl.verification import (
    VerificationResult,
    extract_failure_signature,
    run_verification_command,
)

logger = logging.getLogger(__name__)

_PACKAGE_ROOT = Path(__file__).resolve().parent
_MAINTENANCE_PROMPT_TEMPLATE = _PACKAGE_ROOT / "templates" / "maintenance-prompt.md"
_MAINTENANCE_VERIFY_LOG_REL = Path(".cyclopsctl/logs/maintenance-verify")
_PRE_EXISTING_DIRTY_CAP = 80
_LOG_TAIL_LINES = 150
_SUBJECT_PREFIX = "chore(cyclopsctl): "
_SUBJECT_MAX = 72
_MAINTENANCE_PHASE = "maintenance"
_MAINTENANCE_LOG_REL = Path(".cyclopsctl/logs/maintenance.jsonl")
_DIAGNOSIS_MAX_CHARS = 500
_MAINTENANCE_ACTIONS = frozenset({"fixed", "no_safe_fix"})

_HANDOVER_FORBIDDEN = frozenset(
    {
        "current-handover-prompt.md",
        "update-handover-prompt.md",
        "current-handover-prompt.md.bak",
        "update-handover-prompt.md.bak",
    }
)

MaintenanceGateStatus = Literal["applied", "no_safe_fix", "rejected"]
MaintenanceRejectionReason = Literal[
    "forbidden_path_modified",
    "no_changes",
    "test_weakening_detected",
    "test_count_decreased",
    "skipped_tests_increased",
    "unverifiable_test_integrity",
    "anomaly_not_improved",
]

_TEST_DEF_LINE_RE = re.compile(
    r"^\s*(?:"
    r"def\s+test_\w+|"
    r"async\s+def\s+test_\w+|"
    r"fn\s+test_\w+|"
    r"#\[\s*test\s*\]|"
    r"func\s+Test\w+|"
    r"it\s*\(|"
    r"test\s*\("
    r")",
    re.MULTILINE,
)

HealthAnomalyKind = Literal["persistent_red_suite", "verify_slowdown", "chronic_flake"]

_CONFIG_WEAKEN_BASENAMES = frozenset({"pyproject.toml", "pytest.ini", "setup.cfg"})
_DIFF_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$")
_CONFIG_WEAKEN_RE = re.compile(r"\b(addopts|norecursedirs|testpaths)\s*=")

_RE_INT_LABEL = re.compile(r"(\d+)\s+(\w+)")
_RE_COLLECTED = re.compile(r"collected\s+(\d+)\s+items", re.IGNORECASE)
_RE_CARGO_RESULT = re.compile(
    r"test result:\s*\w+\.\s*"
    r"(\d+)\s+passed;\s*"
    r"(\d+)\s+failed;\s*"
    r"(\d+)\s+ignored;\s*"
    r"(\d+)\s+measured;\s*"
    r"(\d+)\s+filtered out",
    re.IGNORECASE,
)
_RE_GO_PASS = re.compile(r"^\s*---\s+PASS:\s+", re.MULTILINE)
_RE_GO_FAIL = re.compile(r"^\s*---\s+FAIL:\s+", re.MULTILINE)
_RE_GO_SKIP = re.compile(r"^\s*---\s+SKIP:\s+", re.MULTILINE)
_RE_JEST_TESTS = re.compile(r"Tests:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_RE_VITEST_TESTS = re.compile(r"^\s*Tests\s+(.+)$", re.MULTILINE)

_SKIP_WEAKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"@pytest\.mark\.skip\b"), "pytest.mark.skip"),
    (re.compile(r"@pytest\.mark\.xfail\b"), "pytest.mark.xfail"),
    (re.compile(r"pytest\.skip\s*\("), "pytest.skip("),
    (re.compile(r"#\[ignore\]"), "#[ignore]"),
    (re.compile(r"\.skip\s*\("), ".skip("),
    (re.compile(r"t\.Skip\s*\("), "t.Skip("),
)


@dataclass(frozen=True)
class VerificationMetrics:
    runner: str
    total: int | None
    passed: int | None
    failed: int | None
    skipped: int | None
    filtered_out: int
    failed_tests: tuple[str, ...]
    failure_signature: str | None


@dataclass(frozen=True)
class CycleVerificationSample:
    cycle_number: int
    task_id: int
    passed: bool
    timed_out: bool
    initial_duration_seconds: float
    suite_runs: int
    flake_recovered: bool
    commit_skipped_red: bool
    metrics: VerificationMetrics
    log_path: Path | None


@dataclass(frozen=True)
class HealthAnomaly:
    kind: HealthAnomalyKind
    trigger_key: str
    summary: str
    evidence: dict[str, Any]


@dataclass
class RunHealthMonitor:
    """Pure state machine for multi-cycle verification health anomalies."""

    config: MaintenanceConfig
    _history: list[CycleVerificationSample] = field(default_factory=list)
    runs_used: int = 0
    cycles_since_last_run: int = 0
    suppressed_keys: set[str] = field(default_factory=set)

    def record(self, sample: CycleVerificationSample) -> HealthAnomaly | None:
        self._history.append(sample)
        self.cycles_since_last_run += 1

        if not self.config.enabled:
            return None
        if self.runs_used >= self.config.max_runs_per_invocation:
            return None
        if self.runs_used > 0 and self.cycles_since_last_run < self.config.cooldown_tasks:
            return None

        for evaluator in (
            self._eval_persistent_red_suite,
            self._eval_verify_slowdown,
            self._eval_chronic_flake,
        ):
            anomaly = evaluator()
            if anomaly is None:
                continue
            if anomaly.trigger_key in self.suppressed_keys:
                continue
            return anomaly
        return None

    def mark_attempted(self, trigger_key: str, *, resolved: bool) -> None:
        self.runs_used += 1
        self.cycles_since_last_run = 0
        if not resolved:
            self.suppressed_keys.add(trigger_key)

    def _eval_persistent_red_suite(self) -> HealthAnomaly | None:
        threshold = self.config.persistent_red_threshold
        if len(self._history) < threshold:
            return None
        window = tuple(self._history[-threshold:])
        if any(s.passed for s in window):
            return None

        shared_sig = _persistent_red_shared_sig(window)
        if shared_sig is None:
            return None

        trigger_key = f"persistent_red:{shared_sig}"
        overlap = _persistent_red_overlapping_tests(window)
        evidence: dict[str, Any] = {
            "cycles": [s.cycle_number for s in window],
            "failed_tests": [list(s.metrics.failed_tests) for s in window],
            "failure_signatures": [s.metrics.failure_signature for s in window],
            "commit_skipped_red": [s.commit_skipped_red for s in window],
        }
        if overlap:
            evidence["overlapping_failed_tests"] = overlap
        summary = (
            f"Verification failed on the last {threshold} cycles"
            + (f" with overlapping failures ({', '.join(overlap[:3])})" if overlap else " (commit skipped on red)")
        )
        return HealthAnomaly(
            kind="persistent_red_suite",
            trigger_key=trigger_key,
            summary=summary,
            evidence=evidence,
        )

    def _eval_verify_slowdown(self) -> HealthAnomaly | None:
        trigger_key = "verify_slowdown"
        need = self.config.slowdown_consecutive
        if len(self._history) < need:
            return None

        recent = self._history[-need:]
        if all(s.timed_out for s in recent):
            return HealthAnomaly(
                kind="verify_slowdown",
                trigger_key=trigger_key,
                summary=f"Verification timed out on the last {need} cycles",
                evidence={
                    "recent_durations": [s.initial_duration_seconds for s in recent],
                    "recent_timed_out": [s.timed_out for s in recent],
                    "log_paths": [str(s.log_path) for s in recent if s.log_path],
                },
            )

        prior = [s for s in self._history[:-need] if not s.timed_out]
        if len(prior) < 3:
            return None
        baseline_median = statistics.median(
            [s.initial_duration_seconds for s in prior]
        )
        ratio = self.config.slowdown_ratio
        min_delta = float(self.config.slowdown_min_delta_seconds)
        for s in recent:
            duration = s.initial_duration_seconds
            if duration < baseline_median * ratio:
                return None
            if (duration - baseline_median) < min_delta:
                return None

        return HealthAnomaly(
            kind="verify_slowdown",
            trigger_key=trigger_key,
            summary=(
                f"Verification slowed to {ratio}× baseline median "
                f"({baseline_median:.0f}s → {recent[-1].initial_duration_seconds:.0f}s) "
                f"for {need} consecutive cycles"
            ),
            evidence={
                "baseline_median": baseline_median,
                "recent_durations": [s.initial_duration_seconds for s in recent],
                "slowdown_ratio": ratio,
                "slowdown_min_delta_seconds": self.config.slowdown_min_delta_seconds,
                "log_paths": [str(s.log_path) for s in recent if s.log_path],
            },
        )

    def _eval_chronic_flake(self) -> HealthAnomaly | None:
        if len(self._history) < 4:
            return None
        window = self._history[-4:]
        flake_count = sum(1 for s in window if s.flake_recovered)
        if flake_count < self.config.chronic_flake_count:
            return None
        return HealthAnomaly(
            kind="chronic_flake",
            trigger_key="chronic_flake",
            summary=(
                f"{flake_count} of the last 4 verification runs recovered via flake retry"
            ),
            evidence={
                "flake_recovered": [s.flake_recovered for s in window],
                "cycle_numbers": [s.cycle_number for s in window],
            },
        )


def _persistent_red_qualifies(window: tuple[CycleVerificationSample, ...]) -> bool:
    if any(s.passed for s in window):
        return False
    if all(s.commit_skipped_red for s in window):
        return True
    signatures = [s.metrics.failure_signature for s in window if s.metrics.failure_signature]
    if len(signatures) == len(window) and len(set(signatures)) == 1:
        return True
    sets = [set(s.metrics.failed_tests) for s in window]
    if sets:
        overlap = set.intersection(*sets)
        if overlap:
            return True
    return False


def _persistent_red_shared_sig(window: tuple[CycleVerificationSample, ...]) -> str | None:
    if not _persistent_red_qualifies(window):
        return None
    signatures = [s.metrics.failure_signature for s in window if s.metrics.failure_signature]
    if len(signatures) == len(window) and len(set(signatures)) == 1:
        sig = signatures[0]
        return sig[:12] if len(sig) > 12 else sig
    if all(s.commit_skipped_red for s in window):
        if signatures:
            sig = signatures[0]
            return sig[:12] if len(sig) > 12 else sig
        return "commit_skipped"
    overlap = _persistent_red_overlapping_tests(window)
    if overlap:
        chosen = overlap[0]
        return chosen[:12] if len(chosen) > 12 else chosen
    return None


def _persistent_red_overlapping_tests(
    window: tuple[CycleVerificationSample, ...],
) -> tuple[str, ...]:
    sets = [set(s.metrics.failed_tests) for s in window]
    if not sets:
        return ()
    overlap = set.intersection(*sets)
    return tuple(sorted(overlap))


def parse_verification_metrics(text: str) -> VerificationMetrics:
    """Parse runner summary lines from verification command output."""
    signature, failed_tests = extract_failure_signature(text)
    if _RE_CARGO_RESULT.search(text):
        return _metrics_from_cargo(text, signature, failed_tests)
    if _looks_like_pytest(text):
        return _metrics_from_pytest(text, signature, failed_tests)
    if _RE_GO_PASS.search(text) or _RE_GO_FAIL.search(text):
        return _metrics_from_go(text, signature, failed_tests)
    jest_line = _jest_tests_summary_line(text)
    if jest_line is not None:
        return _metrics_from_jest(jest_line, signature, failed_tests)
    return VerificationMetrics(
        runner="unknown",
        total=None,
        passed=None,
        failed=None,
        skipped=None,
        filtered_out=0,
        failed_tests=failed_tests,
        failure_signature=signature,
    )


def detect_test_weakening_in_diff(diff_text: str) -> tuple[str, ...]:
    """Return human-readable reasons for added lines that weaken test coverage."""
    findings: list[str] = []
    current_path: str | None = None

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("+++ b/"):
            match = _DIFF_FILE_RE.match(raw_line)
            current_path = match.group(1).replace("\\", "/") if match else None
            continue
        if not raw_line.startswith("+") or raw_line.startswith("+++"):
            continue
        added = raw_line[1:]
        if not added.strip():
            continue

        basename = current_path.rsplit("/", 1)[-1] if current_path else ""
        if basename in _CONFIG_WEAKEN_BASENAMES and _CONFIG_WEAKEN_RE.search(added):
            key_match = _CONFIG_WEAKEN_RE.search(added)
            key = key_match.group(1) if key_match else "config"
            findings.append(f"{current_path}: added {key} weakens test discovery")
            continue

        if current_path is None or not _is_weakening_test_path(current_path):
            continue
        for pattern, label in _SKIP_WEAKEN_PATTERNS:
            if pattern.search(added):
                findings.append(f"{current_path}: added {label}")
                break

    return tuple(findings)


def _is_weakening_test_path(path: str) -> bool:
    normalized = path.replace("\\", "/").strip().strip("/")
    if is_test_or_fixture_path(normalized):
        return True
    return "/tests/" in f"/{normalized}/"


def _looks_like_pytest(text: str) -> bool:
    if _RE_COLLECTED.search(text):
        return True
    lowered = text.lower()
    if "xfailed" in lowered or "deselected" in lowered:
        return True
    if re.search(r"=+\s*\d+\s+\w+.*\d+\s+\w+.*=+", text):
        return True
    if re.search(r"\d+\s+passed\s+in\s+[\d.]+s", text, re.IGNORECASE):
        return True
    if re.search(r"\d+\s+failed", text) and (
        "pytest" in lowered or "FAILED tests/" in text or "FAILED test_" in text
    ):
        return True
    return False


def _parse_labeled_counts(fragment: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for match in _RE_INT_LABEL.finditer(fragment):
        value = int(match.group(1))
        label = match.group(2).lower().rstrip(",")
        if label in {"error", "errors"}:
            label = "errors"
        counts[label] = value
    return counts


def _metrics_from_pytest(
    text: str,
    signature: str | None,
    failed_tests: tuple[str, ...],
) -> VerificationMetrics:
    summary_counts: dict[str, int] = {}
    for line in reversed(text.splitlines()):
        if re.search(r"\b(passed|failed|skipped|xfailed|error|deselected)\b", line, re.IGNORECASE):
            parsed = _parse_labeled_counts(line)
            if parsed:
                summary_counts = parsed
                break

    passed = summary_counts.get("passed")
    failed = summary_counts.get("failed", 0)
    skipped_raw = summary_counts.get("skipped", 0)
    xfailed = summary_counts.get("xfailed", 0)
    errors = summary_counts.get("errors", 0)
    deselected = summary_counts.get("deselected", 0)
    skipped = skipped_raw + xfailed

    total: int | None = None
    if passed is not None:
        total = passed + failed + skipped_raw + xfailed + errors
    collected = _RE_COLLECTED.search(text)
    if collected is not None:
        total = int(collected.group(1))

    return VerificationMetrics(
        runner="pytest",
        total=total,
        passed=passed,
        failed=failed if failed else (0 if passed is not None else None),
        skipped=skipped,
        filtered_out=deselected,
        failed_tests=failed_tests,
        failure_signature=signature,
    )


def _metrics_from_cargo(
    text: str,
    signature: str | None,
    failed_tests: tuple[str, ...],
) -> VerificationMetrics:
    passed = failed = skipped = filtered_out = 0
    for match in _RE_CARGO_RESULT.finditer(text):
        passed += int(match.group(1))
        failed += int(match.group(2))
        skipped += int(match.group(3))
        filtered_out += int(match.group(5))
    total = passed + failed + skipped
    return VerificationMetrics(
        runner="cargo",
        total=total,
        passed=passed,
        failed=failed,
        skipped=skipped,
        filtered_out=filtered_out,
        failed_tests=failed_tests,
        failure_signature=signature,
    )


def _metrics_from_go(
    text: str,
    signature: str | None,
    failed_tests: tuple[str, ...],
) -> VerificationMetrics:
    passed = failed = skipped = 0
    for line in text.splitlines():
        if _RE_GO_PASS.match(line):
            passed += 1
        elif _RE_GO_FAIL.match(line):
            failed += 1
        elif _RE_GO_SKIP.match(line):
            skipped += 1
    total = passed + failed + skipped
    return VerificationMetrics(
        runner="go",
        total=total,
        passed=passed,
        failed=failed,
        skipped=skipped,
        filtered_out=0,
        failed_tests=failed_tests,
        failure_signature=signature,
    )


def _jest_tests_summary_line(text: str) -> str | None:
    match = _RE_JEST_TESTS.search(text)
    if match is not None:
        return match.group(1).strip()
    match = _RE_VITEST_TESTS.search(text)
    if match is not None:
        return match.group(1).strip()
    return None


def _metrics_from_jest(
    summary: str,
    signature: str | None,
    failed_tests: tuple[str, ...],
) -> VerificationMetrics:
    counts = _parse_labeled_counts(summary.replace("|", " "))
    passed = counts.get("passed")
    failed = counts.get("failed", 0)
    skipped = counts.get("skipped", 0) + counts.get("todo", 0)
    total = counts.get("total")
    if total is None and passed is not None:
        total = passed + failed + skipped
    return VerificationMetrics(
        runner="jest",
        total=total,
        passed=passed,
        failed=failed if failed else (0 if passed is not None else None),
        skipped=skipped,
        filtered_out=0,
        failed_tests=failed_tests,
        failure_signature=signature,
    )


@dataclass(frozen=True)
class MaintenanceSnapshot:
    """Pre-maintenance worktree tree and the dirty paths that already existed."""

    tree: str
    pre_existing_dirty_paths: tuple[str, ...]


def capture_maintenance_snapshot(project_root: Path) -> MaintenanceSnapshot | None:
    """Record the worktree tree SHA and pre-existing dirty paths.

    Returns ``None`` when ``project_root`` is not a git worktree or git fails.
    Does not move ``HEAD`` or the operator index.
    """
    captured = _capture_worktree(project_root, purpose="snapshot")
    if captured is None:
        return None
    tree, dirty = captured
    return MaintenanceSnapshot(tree=tree, pre_existing_dirty_paths=dirty)


def diff_maintenance_changes(
    project_root: Path,
    snapshot: MaintenanceSnapshot,
) -> tuple[str, ...]:
    """Paths created, modified, or deleted since ``snapshot``.

    Pre-existing dirty files the agent did not touch are omitted, as are
    ``.cyclopsctl`` and secret paths (they are not in either tree).
    """
    captured = _capture_worktree(project_root, purpose="diff")
    if captured is None:
        return ()
    current_tree, _dirty = captured
    if current_tree == snapshot.tree:
        return ()

    root = Path(project_root)
    diff = _git(
        [
            "git",
            "diff-tree",
            "-r",
            "--no-renames",
            "--name-only",
            "-z",
            snapshot.tree,
            current_tree,
        ],
        root,
        os.environ.copy(),
    )
    if diff.returncode != 0:
        logger.warning(
            "maintenance diff skipped: %s",
            _git_reason("diff-tree", diff),
        )
        return ()
    paths = {
        part.replace("\\", "/")
        for part in (diff.stdout or "").split("\0")
        if part and not _denied(part)
    }
    return tuple(sorted(paths))


def restore_maintenance_snapshot(
    project_root: Path,
    snapshot: MaintenanceSnapshot,
) -> None:
    """Write the worktree back to ``snapshot.tree``.

    ``HEAD``, the operator index, ``.cyclopsctl``, secret paths, and
    pre-existing dirty content stored in the snapshot stay as they were.
    Files created after the snapshot are removed.
    """
    root = Path(project_root)
    base_env = os.environ.copy()
    inside = _git(["git", "rev-parse", "--is-inside-work-tree"], root, base_env)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        logger.warning("maintenance restore skipped: git worktree is not available")
        return

    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("maintenance restore skipped: %s", reason)

    listed = _git(
        ["git", "ls-tree", "-r", "--name-only", "-z", snapshot.tree],
        root,
        base_env,
    )
    if listed.returncode != 0:
        warn(_git_reason("ls-tree", listed))
        return
    in_tree = {path.replace("\\", "/") for path in (listed.stdout or "").split("\0") if path}

    diff = _git(
        ["git", "diff", "--name-status", "--no-renames", "-z", snapshot.tree],
        root,
        base_env,
    )
    if diff.returncode != 0:
        warn(_git_reason("diff", diff))
        return

    status = _git(["git", "status", "--porcelain", "-uall", "-z"], root, base_env)
    if status.returncode != 0:
        warn(_git_reason("status", status))
        return

    write_paths: list[str] = []
    remove_paths: list[str] = []
    seen: set[str] = set()
    for path in _diff_paths(diff.stdout or ""):
        _queue_snapshot_restore(path, in_tree, seen, write_paths, remove_paths)
    for path in _porcelain_paths(status.stdout or ""):
        _queue_snapshot_restore(path, in_tree, seen, write_paths, remove_paths)

    for path in write_paths:
        blob = _git_bytes(["git", "cat-file", "blob", f"{snapshot.tree}:{path}"], root, base_env)
        if blob.returncode != 0:
            warn(_git_reason("cat-file", blob))
            return
        target = root / Path(path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob.stdout or b"")
        except OSError as exc:
            warn(f"write {path}: {exc}")
            return
    for path in remove_paths:
        target = root / Path(path)
        try:
            if target.is_file() or target.is_symlink():
                target.unlink()
        except OSError as exc:
            warn(f"remove {path}: {exc}")
            return


def _capture_worktree(
    project_root: Path,
    *,
    purpose: str,
) -> tuple[str, tuple[str, ...]] | None:
    """Private-index tree SHA plus dirty paths excluded from ``.cyclopsctl`` and secrets."""
    root = Path(project_root)
    base_env = os.environ.copy()
    inside = _git(["git", "rev-parse", "--is-inside-work-tree"], root, base_env)
    if inside.returncode != 0 or (inside.stdout or "").strip() != "true":
        logger.warning("maintenance %s skipped: git worktree is not available", purpose)
        return None

    warned = False

    def warn(reason: str) -> None:
        nonlocal warned
        if warned:
            return
        warned = True
        logger.warning("maintenance %s skipped: %s", purpose, reason)

    head = _git(["git", "rev-parse", "--verify", "HEAD"], root, base_env)
    head_sha = (head.stdout or "").strip() if head.returncode == 0 else ""

    status = _git(["git", "status", "--porcelain", "-uall"], root, base_env)
    if status.returncode != 0:
        warn(_git_reason("status", status))
        return None

    dirty: list[str] = []
    seen_dirty: set[str] = set()
    for line in (status.stdout or "").splitlines():
        if len(line) < 4:
            continue
        path = _porcelain_path(line)
        if not path or _denied(path) or path in seen_dirty:
            continue
        seen_dirty.add(path)
        dirty.append(path)

    index_path: str | None = None
    try:
        handle = tempfile.NamedTemporaryFile(prefix="cyclopsctl-maint-index-", delete=False)
        index_path = handle.name
        handle.close()
        index_env = base_env.copy()
        index_env["GIT_INDEX_FILE"] = index_path

        if head_sha:
            seeded = _git(["git", "read-tree", "HEAD"], root, index_env)
        else:
            seeded = _git(["git", "read-tree", "--empty"], root, index_env)
        if seeded.returncode != 0:
            warn(_git_reason("read-tree", seeded))
            return None

        porcelain = status.stdout or ""
        if not _apply_porcelain(root, index_env, porcelain, warn):
            return None
        if not _strip_denied(root, index_env, warn):
            return None

        written = _git(["git", "write-tree"], root, index_env)
        if written.returncode != 0:
            warn(_git_reason("write-tree", written))
            return None
        tree = (written.stdout or "").strip()
        if not tree:
            warn("write-tree returned an empty sha")
            return None
    finally:
        if index_path is not None:
            Path(index_path).unlink(missing_ok=True)

    return tree, tuple(sorted(dirty))


def _queue_snapshot_restore(
    path: str,
    in_tree: set[str],
    seen: set[str],
    write_paths: list[str],
    remove_paths: list[str],
) -> None:
    normalized = path.replace("\\", "/")
    if not normalized or normalized in seen or _denied(normalized):
        return
    seen.add(normalized)
    if normalized in in_tree:
        write_paths.append(normalized)
    else:
        remove_paths.append(normalized)


@dataclass(frozen=True)
class MaintenanceGateResult:
    """Outcome of the mechanical post-maintenance verification gate."""

    status: MaintenanceGateStatus
    diagnosis: str
    rejection_reason: MaintenanceRejectionReason | None = None
    changed_paths: tuple[str, ...] = ()
    after_metrics: VerificationMetrics | None = None
    verify_duration_seconds: float | None = None
    committed: bool = False


def maintenance_verify_log_path(project_root: Path, maintenance_run_number: int) -> Path:
    """``.cyclopsctl/logs/maintenance-verify-<n>.log``."""
    return (
        project_root.resolve()
        / _MAINTENANCE_VERIFY_LOG_REL.parent
        / f"{_MAINTENANCE_VERIFY_LOG_REL.name}-{maintenance_run_number}.log"
    )


def build_maintenance_prompt_payload(
    *,
    anomaly: HealthAnomaly,
    verification_command: str,
    before_metrics: VerificationMetrics,
    pre_existing_dirty_paths: Sequence[str],
    log_path: Path | None,
) -> dict[str, Any]:
    """JSON-serializable packet embedded in the maintenance agent prompt."""
    dirty = list(pre_existing_dirty_paths)
    if len(dirty) > _PRE_EXISTING_DIRTY_CAP:
        dirty = dirty[:_PRE_EXISTING_DIRTY_CAP] + [f"... ({len(pre_existing_dirty_paths) - _PRE_EXISTING_DIRTY_CAP} more)"]
    return {
        "anomaly_kind": anomaly.kind,
        "trigger_key": anomaly.trigger_key,
        "summary": anomaly.summary,
        "evidence": anomaly.evidence,
        "verification_command": verification_command,
        "before_metrics": _metrics_to_mapping(before_metrics),
        "pre_existing_dirty_paths": dirty,
        "log_tail": _tail_file_lines(log_path, _LOG_TAIL_LINES) if log_path else "",
    }


def render_maintenance_prompt(packet: Mapping[str, Any]) -> str:
    """Render ``maintenance-prompt.md`` with ``{{ maintenance_json }}``."""
    template = _MAINTENANCE_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    rendered = json.dumps(dict(packet), indent=2, ensure_ascii=False)
    if "{{ maintenance_json }}" not in template:
        raise ValueError("maintenance prompt template is missing {{ maintenance_json }}")
    return template.replace("{{ maintenance_json }}", rendered)


def evaluate_maintenance_gate(
    project_root: Path,
    *,
    snapshot: MaintenanceSnapshot,
    agent_action: str,
    diagnosis: str,
    anomaly: HealthAnomaly,
    before_metrics: VerificationMetrics,
    verification_command: str,
    before_duration_seconds: float,
    before_timed_out: bool = False,
    maintenance_run_number: int,
    verify_timeout_seconds: float | None = None,
    max_memory_bytes: int | None = None,
    max_process_memory_bytes: int | None = None,
    commit_per_task: bool = True,
    verify_runner: Callable[..., VerificationResult] | None = None,
) -> MaintenanceGateResult:
    """Mechanically accept or reject maintenance edits; restore snapshot on rejection."""
    from cyclopsctl.interrupt import RunInterruptedError

    root = Path(project_root)
    clean_diagnosis = diagnosis.strip()

    if agent_action == "no_safe_fix":
        restore_maintenance_snapshot(root, snapshot)
        return MaintenanceGateResult(
            status="no_safe_fix",
            diagnosis=clean_diagnosis,
        )

    changed_paths = diff_maintenance_changes(root, snapshot)
    rejection = _evaluate_changed_paths(root, snapshot, changed_paths)
    if rejection is not None:
        restore_maintenance_snapshot(root, snapshot)
        return MaintenanceGateResult(
            status="rejected",
            diagnosis=clean_diagnosis,
            rejection_reason=rejection,
            changed_paths=changed_paths,
        )

    log_path = maintenance_verify_log_path(root, maintenance_run_number)
    invoke = verify_runner or run_verification_command
    try:
        verify_result = invoke(
            verification_command,
            project_root=root,
            log_path=log_path,
            timeout_seconds=verify_timeout_seconds,
            max_memory_bytes=max_memory_bytes,
            max_process_memory_bytes=max_process_memory_bytes,
        )
    except RunInterruptedError:
        raise
    if verify_result.interrupted:
        raise RunInterruptedError("maintenance verification interrupted")

    output_text = ""
    if verify_result.log_path and verify_result.log_path.is_file():
        try:
            output_text = verify_result.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            output_text = verify_result.output_tail
    else:
        output_text = verify_result.output_tail

    after_metrics = parse_verification_metrics(output_text)
    rejection = _evaluate_metrics_integrity(
        before_metrics,
        after_metrics,
        anomaly=anomaly,
        changed_paths=changed_paths,
        project_root=root,
        snapshot=snapshot,
    )
    if rejection is not None:
        restore_maintenance_snapshot(root, snapshot)
        return MaintenanceGateResult(
            status="rejected",
            diagnosis=clean_diagnosis,
            rejection_reason=rejection,
            changed_paths=changed_paths,
            after_metrics=after_metrics,
            verify_duration_seconds=verify_result.duration_seconds,
        )

    if not _anomaly_improved(
        anomaly.kind,
        before_metrics=before_metrics,
        after_metrics=after_metrics,
        verify_passed=verify_result.passed,
        before_duration_seconds=before_duration_seconds,
        after_duration_seconds=verify_result.duration_seconds,
        before_timed_out=before_timed_out,
        after_timed_out=verify_result.timed_out,
    ):
        restore_maintenance_snapshot(root, snapshot)
        return MaintenanceGateResult(
            status="rejected",
            diagnosis=clean_diagnosis,
            rejection_reason="anomaly_not_improved",
            changed_paths=changed_paths,
            after_metrics=after_metrics,
            verify_duration_seconds=verify_result.duration_seconds,
        )

    committed = _commit_maintenance_if_clean(
        root,
        changed_paths=changed_paths,
        snapshot=snapshot,
        anomaly=anomaly,
        diagnosis=clean_diagnosis,
        commit_per_task=commit_per_task,
    )
    return MaintenanceGateResult(
        status="applied",
        diagnosis=clean_diagnosis,
        changed_paths=changed_paths,
        after_metrics=after_metrics,
        verify_duration_seconds=verify_result.duration_seconds,
        committed=committed,
    )


def _metrics_to_mapping(metrics: VerificationMetrics) -> dict[str, Any]:
    return {
        "runner": metrics.runner,
        "total": metrics.total,
        "passed": metrics.passed,
        "failed": metrics.failed,
        "skipped": metrics.skipped,
        "filtered_out": metrics.filtered_out,
        "failed_tests": list(metrics.failed_tests),
    }


def _tail_file_lines(path: Path, max_lines: int) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "\n".join(lines[-max_lines:])


def _is_forbidden_maintenance_path(path: str) -> bool:
    normalized = path.replace("\\", "/").strip().strip("/")
    if not normalized:
        return False
    if normalized.split("/", 1)[0] == ".cyclopsctl":
        return True
    if _is_secret_path(normalized):
        return True
    if normalized == "cyclopsctl.toml" or normalized.endswith("/cyclopsctl.toml"):
        return True
    name = normalized.rsplit("/", 1)[-1]
    return name in _HANDOVER_FORBIDDEN or normalized in _HANDOVER_FORBIDDEN


def _evaluate_changed_paths(
    project_root: Path,
    snapshot: MaintenanceSnapshot,
    changed_paths: tuple[str, ...],
) -> MaintenanceRejectionReason | None:
    for path in changed_paths:
        if _is_forbidden_maintenance_path(path):
            return "forbidden_path_modified"
    if not changed_paths:
        return "no_changes"

    diff_text = _unified_diff_between_trees(project_root, snapshot)
    weakening = detect_test_weakening_in_diff(diff_text)
    if weakening:
        logger.warning("maintenance gate: test weakening: %s", "; ".join(weakening[:3]))
        return "test_weakening_detected"
    return None


def _unified_diff_between_trees(project_root: Path, snapshot: MaintenanceSnapshot) -> str:
    captured = _capture_worktree(project_root, purpose="gate-diff")
    if captured is None:
        return ""
    current_tree, _dirty = captured
    if current_tree == snapshot.tree:
        return ""
    root = Path(project_root)
    diff = _git(
        ["git", "diff-tree", "-p", "--root", snapshot.tree, current_tree],
        root,
        os.environ.copy(),
    )
    if diff.returncode != 0:
        logger.warning("maintenance gate diff skipped: %s", _git_reason("diff-tree", diff))
        return ""
    return diff.stdout or ""


def _evaluate_metrics_integrity(
    before_metrics: VerificationMetrics,
    after_metrics: VerificationMetrics,
    *,
    anomaly: HealthAnomaly,
    changed_paths: tuple[str, ...],
    project_root: Path,
    snapshot: MaintenanceSnapshot,
) -> MaintenanceRejectionReason | None:
    if before_metrics.total is not None and (
        after_metrics.total is None or after_metrics.total < before_metrics.total
    ):
        return "test_count_decreased"

    if (
        before_metrics.runner == "unknown"
        and anomaly.kind == "verify_slowdown"
        and not _unknown_runner_integrity_ok(project_root, snapshot, changed_paths)
    ):
        return "unverifiable_test_integrity"

    if before_metrics.skipped is not None and (
        after_metrics.skipped is None or after_metrics.skipped > before_metrics.skipped
    ):
        return "skipped_tests_increased"

    if after_metrics.filtered_out > before_metrics.filtered_out:
        return "skipped_tests_increased"

    return None


def _unknown_runner_integrity_ok(
    project_root: Path,
    snapshot: MaintenanceSnapshot,
    changed_paths: tuple[str, ...],
) -> bool:
    if _deleted_test_paths(project_root, snapshot, changed_paths):
        return False
    delta = _test_definition_line_delta(project_root, snapshot, changed_paths)
    return delta >= 0


def _deleted_test_paths(
    project_root: Path,
    snapshot: MaintenanceSnapshot,
    changed_paths: tuple[str, ...],
) -> bool:
    del changed_paths
    for status, path in _diff_name_status(project_root, snapshot):
        if status.startswith("D") and _is_weakening_test_path(path):
            return True
    return False


def _diff_name_status(project_root: Path, snapshot: MaintenanceSnapshot) -> list[tuple[str, str]]:
    captured = _capture_worktree(project_root, purpose="gate-status")
    if captured is None:
        return []
    current_tree, _dirty = captured
    if current_tree == snapshot.tree:
        return []
    root = Path(project_root)
    diff = _git(
        [
            "git",
            "diff-tree",
            "-r",
            "--no-renames",
            "--name-status",
            "-z",
            snapshot.tree,
            current_tree,
        ],
        root,
        os.environ.copy(),
    )
    if diff.returncode != 0:
        return []
    raw = diff.stdout or ""
    out: list[tuple[str, str]] = []
    for part in raw.split("\0"):
        if not part:
            continue
        status, _, path = part.partition("\t")
        if path:
            out.append((status, path.replace("\\", "/")))
    return out


def _test_definition_line_delta(
    project_root: Path,
    snapshot: MaintenanceSnapshot,
    changed_paths: tuple[str, ...],
) -> int:
    root = Path(project_root)
    delta = 0
    for path in changed_paths:
        if not _is_weakening_test_path(path):
            continue
        after_text = _read_worktree_file(root, path)
        before_text = _read_tree_file(root, snapshot.tree, path)
        delta += _count_test_definition_lines(after_text) - _count_test_definition_lines(
            before_text
        )
    return delta


def _read_worktree_file(root: Path, path: str) -> str:
    target = root / path
    if not target.is_file():
        return ""
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _read_tree_file(root: Path, tree: str, path: str) -> str:
    blob = _git_bytes(["git", "cat-file", "blob", f"{tree}:{path}"], root, os.environ.copy())
    if blob.returncode != 0:
        return ""
    return (blob.stdout or b"").decode("utf-8", errors="replace")


def _count_test_definition_lines(text: str) -> int:
    if not text:
        return 0
    return len(_TEST_DEF_LINE_RE.findall(text))


def _anomaly_improved(
    kind: HealthAnomalyKind,
    *,
    before_metrics: VerificationMetrics,
    after_metrics: VerificationMetrics,
    verify_passed: bool,
    before_duration_seconds: float,
    after_duration_seconds: float,
    before_timed_out: bool,
    after_timed_out: bool,
) -> bool:
    if kind == "persistent_red_suite":
        return _persistent_red_improved(before_metrics, after_metrics, verify_passed)
    if kind == "verify_slowdown":
        return _verify_slowdown_improved(
            verify_passed,
            before_duration_seconds,
            after_duration_seconds,
            before_timed_out,
            after_timed_out,
        )
    if kind == "chronic_flake":
        return verify_passed
    return verify_passed


def _persistent_red_improved(
    before_metrics: VerificationMetrics,
    after_metrics: VerificationMetrics,
    verify_passed: bool,
) -> bool:
    if verify_passed:
        return True
    if before_metrics.failed is None:
        return False
    if after_metrics.failed is None:
        return False
    if after_metrics.failed >= before_metrics.failed:
        return False
    new_failures = set(after_metrics.failed_tests) - set(before_metrics.failed_tests)
    return not new_failures


def _verify_slowdown_improved(
    verify_passed: bool,
    before_duration_seconds: float,
    after_duration_seconds: float,
    before_timed_out: bool,
    after_timed_out: bool,
) -> bool:
    if not verify_passed:
        return False
    if before_timed_out and not after_timed_out:
        return True
    return after_duration_seconds <= before_duration_seconds * 0.80


def _commit_maintenance_if_clean(
    project_root: Path,
    *,
    changed_paths: tuple[str, ...],
    snapshot: MaintenanceSnapshot,
    anomaly: HealthAnomaly,
    diagnosis: str,
    commit_per_task: bool,
) -> bool:
    if not commit_per_task or not changed_paths:
        return False
    overlap = set(changed_paths) & set(snapshot.pre_existing_dirty_paths)
    if overlap:
        logger.warning(
            "maintenance verified on disk; commit skipped due to pre-existing dirty overlap"
        )
        return False
    if not git_author_ident_configured(project_root):
        return False
    subject = _maintenance_commit_subject(diagnosis)
    body = f"Cyclopsctl-Maintenance: {anomaly.kind}"
    plan = TaskCommitPlan(
        stage_paths=changed_paths,
        breaches=(),
        subject=subject,
        body=body,
    )
    completed = commit_staged_plan(project_root, plan)
    if completed.returncode != 0:
        logger.warning(
            "maintenance commit failed: %s",
            (completed.stderr or completed.stdout or "").strip(),
        )
        return False
    return True


class MaintenanceReplyError(Exception):
    """Raised when the maintenance agent reply is not a valid action object."""


MaintenanceRunStatus = Literal["applied", "no_safe_fix", "rejected", "error", "skipped"]


@dataclass(frozen=True)
class MaintenanceOutcome:
    """Outcome of one maintenance attempt, including skips and agent errors."""

    status: MaintenanceRunStatus
    diagnosis: str
    anomaly_kind: str
    trigger_key: str
    rejection_reason: str | None = None
    changed_paths: tuple[str, ...] = ()
    committed: bool = False
    agent_id: str | None = None
    run_id: str | None = None
    before_metrics: VerificationMetrics | None = None
    after_metrics: VerificationMetrics | None = None


def resolve_maintenance_log_path(project_root: Path) -> Path:
    """Return the absolute path to ``.cyclopsctl/logs/maintenance.jsonl``."""
    return (project_root.resolve() / _MAINTENANCE_LOG_REL).resolve()


def run_maintenance(
    project_root: Path,
    config: Any,
    *,
    tag: str,
    anomaly: HealthAnomaly,
    before_metrics: VerificationMetrics,
    before_duration_seconds: float,
    verification_command: str,
    before_timed_out: bool = False,
    maintenance_run_number: int = 1,
    log_path: Path | None = None,
    api_key: str | None = None,
    source_task: int | None = None,
    stop_requested: Callable[[], bool] | None = None,
    agent_factory: Callable[..., Any] | None = None,
    agent_runner: Callable[[str], str] | None = None,
    list_models: Callable[[], list[Any]] | None = None,
    verify_runner: Callable[..., VerificationResult] | None = None,
) -> MaintenanceOutcome:
    """Run one bounded maintenance agent, then apply or roll back via the gate.

    ``RunInterruptedError`` propagates without restoring the worktree snapshot.
    Any other agent or gate error restores the snapshot and returns ``error``.
    """
    from cyclopsctl.interrupt import RunInterruptedError

    root = Path(project_root)
    snapshot = capture_maintenance_snapshot(root)
    if snapshot is None:
        return _finish_maintenance(
            root,
            tag=tag,
            anomaly=anomaly,
            status="skipped",
            diagnosis="maintenance skipped: git worktree is not available",
            before_metrics=before_metrics,
            source_task=source_task,
        )

    if stop_requested is not None and stop_requested():
        raise RunInterruptedError(
            "maintenance stopped before the agent started",
            phase=_MAINTENANCE_PHASE,
        )

    packet = build_maintenance_prompt_payload(
        anomaly=anomaly,
        verification_command=verification_command,
        before_metrics=before_metrics,
        pre_existing_dirty_paths=snapshot.pre_existing_dirty_paths,
        log_path=log_path,
    )
    prompt = render_maintenance_prompt(packet)
    maintenance = getattr(config, "maintenance", None)
    timeout_seconds = int(getattr(maintenance, "timeout_seconds", 900) or 900)

    from cyclopsctl.phases.agent_guard import (
        capture_phase_files_snapshot,
        guard_phase_files_after_agent_activity,
    )
    from cyclopsctl.tasks.store import resolve_tasks_json_path

    tasks_path = resolve_tasks_json_path(root)
    tasks_before = _read_optional_bytes(tasks_path)
    phase_snapshot = capture_phase_files_snapshot(root)
    try:
        try:
            payload, agent_id, run_id = _maintenance_exchange(
                root,
                prompt,
                config=config,
                timeout_seconds=timeout_seconds,
                api_key=api_key,
                stop_requested=stop_requested,
                agent_factory=agent_factory,
                agent_runner=agent_runner,
                list_models=list_models,
            )
        except RunInterruptedError:
            raise
        except Exception as exc:
            restore_maintenance_snapshot(root, snapshot)
            return _finish_maintenance(
                root,
                tag=tag,
                anomaly=anomaly,
                status="error",
                diagnosis=str(exc).strip() or exc.__class__.__name__,
                before_metrics=before_metrics,
                source_task=source_task,
            )
    finally:
        _restore_bytes_if_changed(tasks_path, tasks_before)
        guard_phase_files_after_agent_activity(root, phase_snapshot)

    commit_per_task = _commit_per_task_enabled(config)
    try:
        gate = evaluate_maintenance_gate(
            root,
            snapshot=snapshot,
            agent_action=payload["action"],
            diagnosis=payload["diagnosis"],
            anomaly=anomaly,
            before_metrics=before_metrics,
            verification_command=verification_command,
            before_duration_seconds=before_duration_seconds,
            before_timed_out=before_timed_out,
            maintenance_run_number=maintenance_run_number,
            commit_per_task=commit_per_task,
            verify_runner=verify_runner,
        )
    except RunInterruptedError:
        raise
    except Exception as exc:
        restore_maintenance_snapshot(root, snapshot)
        return _finish_maintenance(
            root,
            tag=tag,
            anomaly=anomaly,
            status="error",
            diagnosis=str(exc).strip() or exc.__class__.__name__,
            agent_id=agent_id,
            run_id=run_id,
            before_metrics=before_metrics,
            source_task=source_task,
        )

    return _finish_maintenance(
        root,
        tag=tag,
        anomaly=anomaly,
        status=gate.status,
        diagnosis=gate.diagnosis,
        rejection_reason=gate.rejection_reason,
        changed_paths=gate.changed_paths,
        committed=gate.committed,
        agent_id=agent_id,
        run_id=run_id,
        before_metrics=before_metrics,
        after_metrics=gate.after_metrics,
        source_task=source_task,
    )


def _commit_per_task_enabled(config: Any) -> bool:
    git_cfg = getattr(config, "git", None)
    if git_cfg is None:
        return True
    return bool(getattr(git_cfg, "commit_per_task", True))


def _maintenance_exchange(
    project_root: Path,
    prompt: str,
    *,
    config: Any,
    timeout_seconds: int,
    api_key: str | None,
    stop_requested: Callable[[], bool] | None,
    agent_factory: Callable[..., Any] | None,
    agent_runner: Callable[[str], str] | None,
    list_models: Callable[[], list[Any]] | None,
) -> tuple[dict[str, Any], str | None, str | None]:
    if agent_runner is not None:
        def _turn(text: str) -> tuple[str, str | None, str | None]:
            reply = agent_runner(text)
            if not isinstance(reply, str):
                raise MaintenanceReplyError("maintenance runner must return text")
            return reply, None, None

        return _exchange_turns(_turn, prompt)

    maintenance = getattr(config, "maintenance", None)
    model = _resolve_maintenance_model(maintenance, list_models=list_models)
    agent = _open_maintenance_agent(
        project_root,
        model=model,
        api_key=api_key,
        agent_factory=agent_factory,
    )
    try:
        def _turn(text: str) -> tuple[str, str | None, str | None]:
            return _one_maintenance_turn(
                agent,
                text,
                timeout_seconds=timeout_seconds,
                stop_requested=stop_requested,
            )

        return _exchange_turns(_turn, prompt)
    finally:
        close = getattr(agent, "close", None)
        if callable(close):
            close()


def _exchange_turns(
    turn: Callable[[str], tuple[str, str | None, str | None]],
    prompt: str,
) -> tuple[dict[str, Any], str | None, str | None]:
    reply, agent_id, run_id = turn(prompt)
    try:
        payload = _parse_maintenance_reply(reply)
    except MaintenanceReplyError as exc:
        repair = (
            "The previous reply was not a valid maintenance JSON object "
            f"({exc}). Reply with only the JSON object "
            '{"action":"fixed"|"no_safe_fix","diagnosis":"..."}. '
            "diagnosis must be 1 to 500 characters. No markdown fences."
        )
        reply, agent_id, run_id = turn(repair)
        payload = _parse_maintenance_reply(reply)
    return payload, agent_id, run_id


def _parse_maintenance_reply(reply: str) -> dict[str, Any]:
    from cyclopsctl.tasks.parse_prd import ParsePrdError, extract_json_text

    try:
        raw = extract_json_text(reply)
        payload = json.loads(raw)
    except (ParsePrdError, json.JSONDecodeError) as exc:
        raise MaintenanceReplyError(str(exc)) from exc
    if not isinstance(payload, dict):
        raise MaintenanceReplyError("maintenance reply must be a JSON object")
    action = payload.get("action")
    if action not in _MAINTENANCE_ACTIONS:
        raise MaintenanceReplyError('action must be "fixed" or "no_safe_fix"')
    diagnosis = payload.get("diagnosis")
    if not isinstance(diagnosis, str):
        raise MaintenanceReplyError("diagnosis must be a string")
    diagnosis = diagnosis.strip()
    if not 1 <= len(diagnosis) <= _DIAGNOSIS_MAX_CHARS:
        raise MaintenanceReplyError("diagnosis must be 1 to 500 characters")
    return {"action": action, "diagnosis": diagnosis}


def _resolve_maintenance_model(
    maintenance: Any,
    *,
    list_models: Callable[[], list[Any]] | None,
) -> Any:
    from cursor_sdk import ModelSelection

    raw = str(getattr(maintenance, "model", "") or "").strip()
    if raw:
        return ModelSelection(id=raw)
    from cyclopsctl.models import GROK_MODEL_ID, detect_grok_standard

    if list_models is not None:
        listed = list_models()
    else:
        from cyclopsctl.models import _list_cursor_models

        listed = _list_cursor_models()
    selection = detect_grok_standard(listed)
    if selection is not None:
        return selection
    return ModelSelection(id=GROK_MODEL_ID)


def _open_maintenance_agent(
    project_root: Path,
    *,
    model: Any,
    api_key: str | None,
    agent_factory: Callable[..., Any] | None,
) -> Any:
    if agent_factory is not None:
        return agent_factory(
            model=model,
            project_root=project_root,
            api_key=api_key,
            setting_sources=[],
        )
    from cyclopsctl.sdk_bridge import create_local_agent

    return create_local_agent(
        model=model,
        project_root=project_root,
        api_key=api_key,
        setting_sources=[],
    )


def _one_maintenance_turn(
    agent: Any,
    prompt: str,
    *,
    timeout_seconds: int,
    stop_requested: Callable[[], bool] | None,
) -> tuple[str, str | None, str | None]:
    from cyclopsctl.agent_reply import joined_assistant_text
    from cyclopsctl.budget import RunBudget
    from cyclopsctl.interrupt import RunInterruptedError
    from cyclopsctl.runner import AgentRunError, cancel_run, invoke_send, send_and_wait
    from cyclopsctl.sdk_bridge import ensure_bridge_timeout_covers

    ensure_bridge_timeout_covers(float(timeout_seconds))
    budget = RunBudget(
        phase=_MAINTENANCE_PHASE,
        deadline_seconds=float(timeout_seconds),
        idle_seconds=None,
    )
    captured: dict[str, Any] = {}

    def _capturing_send(agent_obj: Any, prompt_text: str) -> Any:
        run = invoke_send(agent_obj, prompt_text, None)
        captured["run"] = run
        return run

    try:
        result = send_and_wait(
            agent,
            prompt,
            phase=_MAINTENANCE_PHASE,
            send_fn=_capturing_send,
            budget=budget,
            stop_requested=stop_requested,
        )
    except AgentRunError as exc:
        if exc.interrupted:
            cancel_run(captured.get("run"))
            raise RunInterruptedError(
                str(exc),
                phase=_MAINTENANCE_PHASE,
                agent_id=exc.agent_id,
                run_id=exc.run_id,
            ) from exc
        raise
    except RunInterruptedError:
        cancel_run(captured.get("run"))
        raise

    reply = joined_assistant_text(captured.get("run")).strip()
    if not reply:
        reply = (result.result or "").strip()
    agent_id = result.agent_id or getattr(agent, "agent_id", None)
    return reply, agent_id, result.run_id


def _read_optional_bytes(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def _restore_bytes_if_changed(path: Path, original: bytes | None) -> None:
    if _read_optional_bytes(path) == original:
        return
    if original is None:
        if path.is_file():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(original)


def _finish_maintenance(
    project_root: Path,
    *,
    tag: str,
    anomaly: HealthAnomaly,
    status: MaintenanceRunStatus,
    diagnosis: str,
    rejection_reason: str | None = None,
    changed_paths: tuple[str, ...] = (),
    committed: bool = False,
    agent_id: str | None = None,
    run_id: str | None = None,
    before_metrics: VerificationMetrics | None = None,
    after_metrics: VerificationMetrics | None = None,
    source_task: int | None = None,
) -> MaintenanceOutcome:
    _append_maintenance_log(
        project_root,
        tag=tag,
        anomaly=anomaly,
        status=status,
        diagnosis=diagnosis,
        rejection_reason=rejection_reason,
        changed_paths=changed_paths,
        committed=committed,
        agent_id=agent_id,
        run_id=run_id,
        before_metrics=before_metrics,
        after_metrics=after_metrics,
        source_task=source_task,
    )
    return MaintenanceOutcome(
        status=status,
        diagnosis=diagnosis,
        anomaly_kind=anomaly.kind,
        trigger_key=anomaly.trigger_key,
        rejection_reason=rejection_reason,
        changed_paths=changed_paths,
        committed=committed,
        agent_id=agent_id,
        run_id=run_id,
        before_metrics=before_metrics,
        after_metrics=after_metrics,
    )


def _append_maintenance_log(
    project_root: Path,
    *,
    tag: str,
    anomaly: HealthAnomaly,
    status: str,
    diagnosis: str,
    rejection_reason: str | None,
    changed_paths: tuple[str, ...],
    committed: bool,
    agent_id: str | None,
    run_id: str | None,
    before_metrics: VerificationMetrics | None,
    after_metrics: VerificationMetrics | None,
    source_task: int | None,
) -> None:
    from cyclopsctl.memory import record_runtime_fact

    record: dict[str, Any] = {
        "time": datetime.now(timezone.utc).isoformat(),
        "tag": tag,
        "anomaly_kind": anomaly.kind,
        "trigger_key": anomaly.trigger_key,
        "status": status,
        "rejection_reason": rejection_reason,
        "diagnosis": diagnosis,
        "before_metrics": _metrics_to_mapping(before_metrics) if before_metrics else None,
        "after_metrics": _metrics_to_mapping(after_metrics) if after_metrics else None,
        "changed_paths": list(changed_paths),
        "committed": committed,
        "agent_id": agent_id,
        "run_id": run_id,
    }
    path = resolve_maintenance_log_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
    record_runtime_fact(
        project_root,
        (
            f"Maintenance {anomaly.kind} ({anomaly.trigger_key}): "
            f"status={status}. {diagnosis}"
        ),
        source_task=source_task,
        extra_tags=("maintenance",),
    )


def _maintenance_commit_subject(diagnosis: str) -> str:
    text = diagnosis.strip().replace("\n", " ")
    remaining = _SUBJECT_MAX - len(_SUBJECT_PREFIX)
    if remaining <= 0:
        return _SUBJECT_PREFIX[:_SUBJECT_MAX]
    if len(text) > remaining:
        text = text[: max(0, remaining - 3)].rstrip() + "..."
    return f"{_SUBJECT_PREFIX}{text}"


__all__ = [
    "CycleVerificationSample",
    "HealthAnomaly",
    "MaintenanceGateResult",
    "MaintenanceSnapshot",
    "RunHealthMonitor",
    "VerificationMetrics",
    "build_maintenance_prompt_payload",
    "capture_maintenance_snapshot",
    "detect_test_weakening_in_diff",
    "diff_maintenance_changes",
    "MaintenanceOutcome",
    "MaintenanceReplyError",
    "evaluate_maintenance_gate",
    "maintenance_verify_log_path",
    "parse_verification_metrics",
    "render_maintenance_prompt",
    "resolve_maintenance_log_path",
    "restore_maintenance_snapshot",
    "run_maintenance",
]