"""Tests for verification metrics parsing and test-weakening detection."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyclopsctl.config import MaintenanceConfig
from cyclopsctl.interrupt import RunInterruptedError
from cyclopsctl.maintenance import (
    CycleVerificationSample,
    HealthAnomaly,
    RunHealthMonitor,
    VerificationMetrics,
    build_maintenance_prompt_payload,
    capture_maintenance_snapshot,
    detect_test_weakening_in_diff,
    diff_maintenance_changes,
    evaluate_maintenance_gate,
    maintenance_verify_log_path,
    parse_verification_metrics,
    render_maintenance_prompt,
    resolve_maintenance_log_path,
    restore_maintenance_snapshot,
    run_maintenance,
)
from cyclopsctl.verification import VerificationResult


def _metrics(
    *,
    failed_tests: tuple[str, ...] = (),
    failure_signature: str | None = None,
) -> VerificationMetrics:
    return VerificationMetrics(
        runner="pytest",
        total=10,
        passed=8,
        failed=2 if failed_tests else 0,
        skipped=0,
        filtered_out=0,
        failed_tests=failed_tests,
        failure_signature=failure_signature,
    )


def _sample(**kwargs: object) -> CycleVerificationSample:
    base = dict(
        cycle_number=1,
        task_id=1,
        passed=True,
        timed_out=False,
        initial_duration_seconds=100.0,
        suite_runs=1,
        flake_recovered=False,
        commit_skipped_red=False,
        metrics=_metrics(),
        log_path=None,
    )
    base.update(kwargs)
    return CycleVerificationSample(**base)  # type: ignore[arg-type]


def _monitor(**config_overrides: object) -> RunHealthMonitor:
    cfg = MaintenanceConfig(**config_overrides)  # type: ignore[arg-type]
    return RunHealthMonitor(cfg)


def test_parse_verification_metrics_pytest_full_summary():
    text = """
============================= test session starts ==============================
collected 42 items
...
============= 2 failed, 35 passed, 1 skipped, 3 xfailed, 1 error, 5 deselected in 10.00s =============
FAILED tests/test_a.py::test_one
FAILED tests/test_b.py::test_two
"""
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "pytest"
    assert metrics.total == 42
    assert metrics.passed == 35
    assert metrics.failed == 2
    assert metrics.skipped == 4  # 1 skipped + 3 xfailed
    assert metrics.filtered_out == 5
    assert metrics.failed_tests == (
        "tests/test_a.py::test_one",
        "tests/test_b.py::test_two",
    )
    assert metrics.failure_signature is not None


def test_parse_verification_metrics_pytest_without_collected():
    text = "================= 10 passed, 2 failed in 1.23s ================="
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "pytest"
    assert metrics.passed == 10
    assert metrics.failed == 2
    assert metrics.total == 12
    assert metrics.skipped == 0
    assert metrics.filtered_out == 0


def test_parse_verification_metrics_cargo_multi_binary():
    text = """
running 3 tests
test foo ... ok

test result: ok. 2 passed; 0 failed; 1 ignored; 0 measured; 2 filtered out; finished in 0.01s

running 5 tests
test bar ... FAILED

test result: FAILED. 3 passed; 2 failed; 0 ignored; 0 measured; 1 filtered out; finished in 0.02s

test other_crate::case ... FAILED
"""
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "cargo"
    assert metrics.passed == 5
    assert metrics.failed == 2
    assert metrics.skipped == 1
    assert metrics.filtered_out == 3
    assert metrics.total == 8
    assert "other_crate::case" in metrics.failed_tests


def test_parse_verification_metrics_go():
    text = """
--- PASS: TestAlpha (0.00s)
--- PASS: TestBeta (0.00s)
--- FAIL: TestGamma (0.01s)
--- SKIP: TestDelta (0.00s)
"""
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "go"
    assert metrics.passed == 2
    assert metrics.failed == 1
    assert metrics.skipped == 1
    assert metrics.total == 4
    assert metrics.failed_tests == ("TestGamma",)


def test_parse_verification_metrics_jest():
    text = """
Test Suites: 1 failed, 2 passed, 3 total
Tests:       2 failed, 10 passed, 3 skipped, 15 total
FAIL src/foo.test.ts
"""
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "jest"
    assert metrics.passed == 10
    assert metrics.failed == 2
    assert metrics.skipped == 3
    assert metrics.total == 15
    assert metrics.failed_tests == ("src/foo.test.ts",)


def test_parse_verification_metrics_vitest():
    text = """
 Test Files  1 failed | 1 passed (2)
      Tests  1 failed | 4 passed | 2 todo (7)
"""
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "jest"
    assert metrics.passed == 4
    assert metrics.failed == 1
    assert metrics.skipped == 2
    assert metrics.total == 7


def test_parse_verification_metrics_unknown_is_safe():
    text = "Build completed successfully.\nSome random log line.\n"
    metrics = parse_verification_metrics(text)
    assert metrics.runner == "unknown"
    assert metrics.total is None
    assert metrics.passed is None
    assert metrics.failed is None
    assert metrics.skipped is None
    assert metrics.filtered_out == 0
    assert metrics.failed_tests == ()
    assert metrics.failure_signature is None


def test_detect_test_weakening_skip_in_test_file():
    diff = """diff --git a/tests/test_foo.py b/tests/test_foo.py
--- a/tests/test_foo.py
+++ b/tests/test_foo.py
@@ -1,3 +1,4 @@
 def test_ok():
     assert True
+@pytest.mark.skip(reason="temp")
"""
    findings = detect_test_weakening_in_diff(diff)
    assert len(findings) == 1
    assert "pytest.mark.skip" in findings[0]
    assert "tests/test_foo.py" in findings[0]


def test_detect_test_weakening_xfail_and_pytest_skip():
    diff = """diff --git a/tests/test_bar.py b/tests/test_bar.py
--- a/tests/test_bar.py
+++ b/tests/test_bar.py
@@ -2,4 +2,6 @@
+@pytest.mark.xfail
 def test_flaky():
-    assert 1 == 2
+    pytest.skip("nope")
"""
    findings = detect_test_weakening_in_diff(diff)
    assert any("pytest.mark.xfail" in item for item in findings)
    assert any("pytest.skip(" in item for item in findings)


def test_detect_test_weakening_rust_ignore_and_go_skip():
    diff = """diff --git a/crates/foo/tests/it.rs b/crates/foo/tests/it.rs
--- a/crates/foo/tests/it.rs
+++ b/crates/foo/tests/it.rs
@@ -1,2 +1,3 @@
+#[ignore]
 fn flaky() {}

diff --git a/pkg/foo/foo_test.go b/pkg/foo/foo_test.go
--- a/pkg/foo/foo_test.go
+++ b/pkg/foo/foo_test.go
@@ -3,3 +3,4 @@ package foo
 func TestX(t *testing.T) {
+	t.Skip("later")
 """
    findings = detect_test_weakening_in_diff(diff)
    assert any("#[ignore]" in item for item in findings)
    assert any("t.Skip(" in item for item in findings)


def test_detect_test_weakening_config_narrowing():
    diff = """diff --git a/pyproject.toml b/pyproject.toml
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -10,3 +10,4 @@
 [tool.pytest.ini_options]
 testpaths = ["tests/unit"]
+addopts = "-k not slow"
"""
    findings = detect_test_weakening_in_diff(diff)
    assert len(findings) == 1
    assert "addopts" in findings[0]
    assert "pyproject.toml" in findings[0]


def test_detect_test_weakening_clean_test_fix_is_empty():
    diff = """diff --git a/tests/test_fix.py b/tests/test_fix.py
--- a/tests/test_fix.py
+++ b/tests/test_fix.py
@@ -1,3 +1,3 @@
 def test_banner():
-    assert result == "old"
+    assert result == "new"
"""
    assert detect_test_weakening_in_diff(diff) == ()


def test_run_health_monitor_steady_slow_suite_never_triggers_slowdown():
    monitor = _monitor()
    for i in range(10):
        anomaly = monitor.record(
            _sample(
                cycle_number=i + 1,
                passed=True,
                initial_duration_seconds=600.0,
            )
        )
        assert anomaly is None


def test_run_health_monitor_relative_slowdown_triggers():
    monitor = _monitor()
    for i in range(3):
        assert monitor.record(
            _sample(
                cycle_number=i + 1,
                passed=True,
                initial_duration_seconds=100.0,
            )
        ) is None
    anomaly = monitor.record(
        _sample(cycle_number=4, passed=True, initial_duration_seconds=220.0)
    )
    assert anomaly is None
    anomaly = monitor.record(
        _sample(cycle_number=5, passed=True, initial_duration_seconds=220.0)
    )
    assert anomaly is not None
    assert anomaly.kind == "verify_slowdown"
    assert anomaly.trigger_key == "verify_slowdown"


def test_run_health_monitor_consecutive_timeouts_trigger_slowdown():
    monitor = _monitor()
    anomaly = monitor.record(
        _sample(cycle_number=1, passed=False, timed_out=True, initial_duration_seconds=900.0)
    )
    assert anomaly is None
    anomaly = monitor.record(
        _sample(cycle_number=2, passed=False, timed_out=True, initial_duration_seconds=900.0)
    )
    assert anomaly is not None
    assert anomaly.kind == "verify_slowdown"


def test_run_health_monitor_persistent_red_overlapping_failures():
    monitor = _monitor()
    fail = ("tests/test_a.py::test_one",)
    monitor.record(
        _sample(
            cycle_number=1,
            passed=False,
            metrics=_metrics(failed_tests=fail, failure_signature="sig-a"),
        )
    )
    anomaly = monitor.record(
        _sample(
            cycle_number=2,
            passed=False,
            metrics=_metrics(failed_tests=fail, failure_signature="sig-a"),
        )
    )
    assert anomaly is not None
    assert anomaly.kind == "persistent_red_suite"
    assert anomaly.trigger_key == "persistent_red:sig-a"


def test_run_health_monitor_unrelated_failures_do_not_trigger_persistent_red():
    monitor = _monitor()
    monitor.record(
        _sample(
            cycle_number=1,
            passed=False,
            metrics=_metrics(failed_tests=("tests/a.py::x",), failure_signature="sig-1"),
        )
    )
    anomaly = monitor.record(
        _sample(
            cycle_number=2,
            passed=False,
            metrics=_metrics(failed_tests=("tests/b.py::y",), failure_signature="sig-2"),
        )
    )
    assert anomaly is None


def test_run_health_monitor_chronic_flake_three_of_four():
    monitor = _monitor()
    for i in range(3):
        monitor.record(
            _sample(cycle_number=i + 1, passed=True, flake_recovered=True)
        )
    anomaly = monitor.record(
        _sample(cycle_number=4, passed=True, flake_recovered=False)
    )
    assert anomaly is not None
    assert anomaly.kind == "chronic_flake"
    assert anomaly.trigger_key == "chronic_flake"


def test_run_health_monitor_cooldown_after_mark_attempted():
    monitor = _monitor(cooldown_tasks=3)
    fail = ("tests/test_a.py::test_one",)
    for cycle in (1, 2):
        monitor.record(
            _sample(
                cycle_number=cycle,
                passed=False,
                metrics=_metrics(failed_tests=fail),
            )
        )
    anomaly = monitor.record(
        _sample(
            cycle_number=3,
            passed=False,
            metrics=_metrics(failed_tests=fail),
        )
    )
    assert anomaly is not None
    monitor.mark_attempted(anomaly.trigger_key, resolved=True)

    for cycle in range(4, 6):
        assert monitor.record(
            _sample(
                cycle_number=cycle,
                passed=False,
                metrics=_metrics(failed_tests=fail),
            )
        ) is None

    fired = monitor.record(
        _sample(
            cycle_number=6,
            passed=False,
            metrics=_metrics(failed_tests=fail),
        )
    )
    assert fired is not None
    assert fired.kind == "persistent_red_suite"


def test_run_health_monitor_max_runs_per_invocation_cap():
    monitor = _monitor(max_runs_per_invocation=1, cooldown_tasks=0)
    fail = ("tests/test_a.py::test_one",)
    for cycle in (1, 2):
        monitor.record(
            _sample(
                cycle_number=cycle,
                passed=False,
                metrics=_metrics(failed_tests=fail),
            )
        )
    anomaly = monitor.record(
        _sample(
            cycle_number=3,
            passed=False,
            metrics=_metrics(failed_tests=fail),
        )
    )
    assert anomaly is not None
    monitor.mark_attempted(anomaly.trigger_key, resolved=True)

    assert monitor.record(
        _sample(
            cycle_number=4,
            passed=False,
            metrics=_metrics(failed_tests=fail),
        )
    ) is None


def test_run_health_monitor_suppression_after_unresolved_attempt():
    monitor = _monitor(cooldown_tasks=0)
    fail = ("tests/test_a.py::test_one",)
    for cycle in (1, 2):
        monitor.record(
            _sample(
                cycle_number=cycle,
                passed=False,
                metrics=_metrics(failed_tests=fail),
            )
        )
    anomaly = monitor.record(
        _sample(
            cycle_number=3,
            passed=False,
            metrics=_metrics(failed_tests=fail),
        )
    )
    assert anomaly is not None
    key = anomaly.trigger_key
    monitor.mark_attempted(key, resolved=False)
    assert key in monitor.suppressed_keys

    anomaly2 = monitor.record(
        _sample(
            cycle_number=4,
            passed=False,
            metrics=_metrics(failed_tests=fail),
        )
    )
    assert anomaly2 is None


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


def _init_repo(root: Path) -> str:
    _git(root, "init")
    _git(root, "config", "user.email", "cyclopsctl@example.com")
    _git(root, "config", "user.name", "cyclopsctl")
    (root / "tracked.txt").write_text("v1\n", encoding="utf-8")
    (root / "doomed.txt").write_text("keep\n", encoding="utf-8")
    _git(root, "add", "tracked.txt", "doomed.txt")
    _git(root, "commit", "-m", "base")
    return _git(root, "rev-parse", "HEAD")


def test_capture_snapshot_returns_none_outside_worktree(tmp_path: Path):
    bare = tmp_path / "bare"
    bare.mkdir()
    _git(bare, "init", "--bare")
    assert capture_maintenance_snapshot(bare) is None


def test_snapshot_diff_and_restore_preserve_preexisting_dirty_work(tmp_path: Path):
    head = _init_repo(tmp_path)
    (tmp_path / "tracked.txt").write_text("staged\n", encoding="utf-8")
    _git(tmp_path, "add", "tracked.txt")
    (tmp_path / "tracked.txt").write_text("dirty-before\n", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text("notes\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET\n", encoding="utf-8")
    cyclops = tmp_path / ".cyclopsctl"
    cyclops.mkdir()
    (cyclops / "state.json").write_text('{"n":1}\n', encoding="utf-8")

    index_blob = _git(tmp_path, "rev-parse", ":tracked.txt")
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    assert snapshot.tree
    assert "tracked.txt" in snapshot.pre_existing_dirty_paths
    assert "untracked.txt" in snapshot.pre_existing_dirty_paths
    assert ".env" not in snapshot.pre_existing_dirty_paths
    assert all(not path.startswith(".cyclopsctl") for path in snapshot.pre_existing_dirty_paths)
    assert _git(tmp_path, "rev-parse", "HEAD") == head
    assert _git(tmp_path, "rev-parse", ":tracked.txt") == index_blob

    assert diff_maintenance_changes(tmp_path, snapshot) == ()

    (tmp_path / "tracked.txt").write_text("maintenance\n", encoding="utf-8")
    (tmp_path / "doomed.txt").unlink()
    (tmp_path / "brand-new.txt").write_text("created\n", encoding="utf-8")
    (tmp_path / "untracked.txt").write_text("notes\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET-TOUCHED\n", encoding="utf-8")
    (cyclops / "state.json").write_text('{"n":2}\n', encoding="utf-8")
    (cyclops / "extra.json").write_text("{}\n", encoding="utf-8")

    assert diff_maintenance_changes(tmp_path, snapshot) == (
        "brand-new.txt",
        "doomed.txt",
        "tracked.txt",
    )

    restore_maintenance_snapshot(tmp_path, snapshot)

    assert (tmp_path / "tracked.txt").read_text(encoding="utf-8") == "dirty-before\n"
    assert (tmp_path / "untracked.txt").read_text(encoding="utf-8") == "notes\n"
    assert (tmp_path / "doomed.txt").read_text(encoding="utf-8") == "keep\n"
    assert not (tmp_path / "brand-new.txt").exists()
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "SECRET-TOUCHED\n"
    assert (cyclops / "state.json").read_text(encoding="utf-8") == '{"n":2}\n'
    assert (cyclops / "extra.json").read_text(encoding="utf-8") == "{}\n"
    assert _git(tmp_path, "rev-parse", "HEAD") == head
    assert _git(tmp_path, "rev-parse", ":tracked.txt") == index_blob
    assert _git(tmp_path, "show", ":tracked.txt") == "staged"


def test_run_health_monitor_disabled_returns_none():
    monitor = _monitor(enabled=False, cooldown_tasks=0)
    fail = ("tests/test_a.py::test_one",)
    for cycle in (1, 2):
        assert monitor.record(
            _sample(
                cycle_number=cycle,
                passed=False,
                metrics=_metrics(failed_tests=fail),
            )
        ) is None


def _anomaly(kind: str, **evidence: object) -> HealthAnomaly:
    return HealthAnomaly(
        kind=kind,  # type: ignore[arg-type]
        trigger_key=f"{kind}:test",
        summary=f"summary for {kind}",
        evidence=dict(evidence),
    )


def _gate_before_metrics(
    *,
    total: int = 10,
    passed: int = 8,
    failed: int = 2,
    skipped: int | None = 0,
    filtered_out: int = 0,
    failed_tests: tuple[str, ...] = ("tests/test_a.py::test_one",),
    runner: str = "pytest",
) -> VerificationMetrics:
    return VerificationMetrics(
        runner=runner,
        total=total,
        passed=passed,
        failed=failed,
        skipped=skipped,
        filtered_out=filtered_out,
        failed_tests=failed_tests,
        failure_signature="sig",
    )


def _pytest_summary_output(
    *,
    collected: int,
    passed: int,
    failed: int = 0,
    skipped: int = 0,
) -> str:
    return (
        f"collected {collected} items\n"
        f"============= {failed} failed, {passed} passed, {skipped} skipped in 1.00s =============\n"
    )


def _verify_runner_from_output(output: str, *, passed: bool, duration: float = 50.0):
    def _run(command: str, **kwargs: object) -> VerificationResult:
        log_path = kwargs["log_path"]
        assert isinstance(log_path, Path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(output, encoding="utf-8")
        return VerificationResult(
            command=command,
            exit_code=0 if passed else 1,
            duration_seconds=duration,
            log_path=log_path,
            output_tail=output[-2000:],
        )

    return _run


def test_render_maintenance_prompt_embeds_packet():
    packet = build_maintenance_prompt_payload(
        anomaly=_anomaly("chronic_flake"),
        verification_command="python -m pytest",
        before_metrics=_gate_before_metrics(),
        pre_existing_dirty_paths=("notes.txt",),
        log_path=None,
    )
    prompt = render_maintenance_prompt(packet)
    assert "{{ maintenance_json }}" not in prompt
    assert '"anomaly_kind": "chronic_flake"' in prompt
    assert "python -m pytest" in prompt
    assert "notes.txt" in prompt


def test_maintenance_gate_no_safe_fix_restores_without_verify(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "tracked.txt").write_text("agent edit\n", encoding="utf-8")

    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="no_safe_fix",
        diagnosis="nothing safe",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=_gate_before_metrics(),
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        verify_runner=_verify_runner_from_output("", passed=True),
    )
    assert result.status == "no_safe_fix"
    assert (tmp_path / "tracked.txt").read_text(encoding="utf-8") == "v1\n"


def test_maintenance_gate_forbidden_path_modified(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "cyclopsctl.toml").write_text("[maintenance]\nenabled = false\n", encoding="utf-8")

    calls: list[str] = []

    def _run(command: str, **kwargs: object) -> VerificationResult:
        calls.append(command)
        raise AssertionError("verification should not run")

    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="bad edit",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=_gate_before_metrics(),
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        verify_runner=_run,
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "forbidden_path_modified"
    assert calls == []
    assert not (tmp_path / "cyclopsctl.toml").exists()


def test_maintenance_gate_no_changes(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None

    def _run(command: str, **kwargs: object) -> VerificationResult:
        raise AssertionError("verification should not run")

    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="claimed fix",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=_gate_before_metrics(),
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        verify_runner=_run,
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "no_changes"


def test_maintenance_gate_test_weakening_detected(tmp_path: Path):
    _init_repo(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_foo.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    _git(tmp_path, "add", "tests/test_foo.py")
    _git(tmp_path, "commit", "-m", "add test")

    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tests / "test_foo.py").write_text(
        "import pytest\n\n@pytest.mark.skip\n"
        "def test_ok():\n    assert True\n",
        encoding="utf-8",
    )

    def _run(command: str, **kwargs: object) -> VerificationResult:
        raise AssertionError("verification should not run")

    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="skip tests",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=_gate_before_metrics(),
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        verify_runner=_run,
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "test_weakening_detected"
    assert "@pytest.mark.skip" not in (tests / "test_foo.py").read_text(encoding="utf-8")


def test_maintenance_gate_test_count_decreased(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "src_fix.py").write_text("x = 1\n", encoding="utf-8")

    before = _gate_before_metrics(total=10, passed=8, failed=2)
    after_output = _pytest_summary_output(collected=8, passed=6, failed=2)
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="fewer tests",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=before,
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=3,
        verify_runner=_verify_runner_from_output(after_output, passed=False),
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "test_count_decreased"
    assert not (tmp_path / "src_fix.py").exists()
    log = maintenance_verify_log_path(tmp_path, 3)
    assert log.is_file()


def test_maintenance_gate_skipped_tests_increased(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "fix.py").write_text("pass\n", encoding="utf-8")

    before = _gate_before_metrics(total=10, passed=8, failed=2, skipped=0)
    after_output = _pytest_summary_output(collected=10, passed=8, failed=2, skipped=2)
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="more skips",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=before,
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        verify_runner=_verify_runner_from_output(after_output, passed=False),
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "skipped_tests_increased"


def test_maintenance_gate_unverifiable_test_integrity(tmp_path: Path):
    _init_repo(tmp_path)
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_drop.py").write_text("def test_one():\n    assert True\n", encoding="utf-8")
    _git(tmp_path, "add", "tests/test_drop.py")
    _git(tmp_path, "commit", "-m", "test file")

    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tests / "test_drop.py").unlink()

    before = _gate_before_metrics(
        runner="unknown",
        total=None,
        passed=None,
        failed=None,
        skipped=None,
    )
    after_output = "Build OK\n"
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="deleted test",
        anomaly=_anomaly("verify_slowdown"),
        before_metrics=before,
        verification_command="make test",
        before_duration_seconds=200.0,
        maintenance_run_number=1,
        verify_runner=_verify_runner_from_output(after_output, passed=True, duration=100.0),
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "unverifiable_test_integrity"
    assert (tests / "test_drop.py").is_file()


def test_maintenance_gate_anomaly_not_improved(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "fix.py").write_text("x = 2\n", encoding="utf-8")

    before = _gate_before_metrics(failed=2, passed=8)
    after_output = _pytest_summary_output(collected=10, passed=8, failed=2)
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="no progress",
        anomaly=_anomaly("persistent_red_suite"),
        before_metrics=before,
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        verify_runner=_verify_runner_from_output(after_output, passed=False),
    )
    assert result.status == "rejected"
    assert result.rejection_reason == "anomaly_not_improved"
    assert not (tmp_path / "fix.py").exists()


def test_maintenance_gate_passes_persistent_red_suite(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "fix.py").write_text("x = 2\n", encoding="utf-8")

    before = _gate_before_metrics(failed=2, passed=8)
    after_output = _pytest_summary_output(collected=10, passed=10, failed=0)
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="fixed stale tests",
        anomaly=_anomaly("persistent_red_suite"),
        before_metrics=before,
        verification_command="python -m pytest",
        before_duration_seconds=100.0,
        maintenance_run_number=1,
        commit_per_task=False,
        verify_runner=_verify_runner_from_output(after_output, passed=True),
    )
    assert result.status == "applied"
    assert result.rejection_reason is None
    assert (tmp_path / "fix.py").read_text(encoding="utf-8") == "x = 2\n"


def test_maintenance_gate_passes_verify_slowdown(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "fast.py").write_text("ok\n", encoding="utf-8")

    after_output = _pytest_summary_output(collected=10, passed=10, failed=0)
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="removed leak",
        anomaly=_anomaly("verify_slowdown"),
        before_metrics=_gate_before_metrics(passed=10, failed=0),
        verification_command="python -m pytest",
        before_duration_seconds=200.0,
        before_timed_out=False,
        maintenance_run_number=2,
        commit_per_task=False,
        verify_runner=_verify_runner_from_output(after_output, passed=True, duration=120.0),
    )
    assert result.status == "applied"
    assert result.verify_duration_seconds == 120.0


def test_maintenance_gate_passes_chronic_flake(tmp_path: Path):
    _init_repo(tmp_path)
    snapshot = capture_maintenance_snapshot(tmp_path)
    assert snapshot is not None
    (tmp_path / "stable.py").write_text("ok\n", encoding="utf-8")

    after_output = _pytest_summary_output(collected=10, passed=10, failed=0)
    result = evaluate_maintenance_gate(
        tmp_path,
        snapshot=snapshot,
        agent_action="fixed",
        diagnosis="stabilized flake",
        anomaly=_anomaly("chronic_flake"),
        before_metrics=_gate_before_metrics(failed=1, passed=9),
        verification_command="python -m pytest",
        before_duration_seconds=90.0,
        maintenance_run_number=1,
        commit_per_task=False,
        verify_runner=_verify_runner_from_output(after_output, passed=True),
    )
    assert result.status == "applied"


def _run_config(*, commit_per_task: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        git=SimpleNamespace(commit_per_task=commit_per_task),
        maintenance=MaintenanceConfig(timeout_seconds=60),
    )


def _passing_verify():
    output = _pytest_summary_output(collected=10, passed=10, failed=0)
    return _verify_runner_from_output(output, passed=True)


def _maintenance_kwargs(tmp_path: Path, **overrides: object) -> dict:
    del tmp_path
    base: dict = dict(
        tag="master",
        anomaly=_anomaly("persistent_red_suite"),
        before_metrics=_gate_before_metrics(failed=2, passed=8),
        before_duration_seconds=100.0,
        verification_command="python -m pytest",
        maintenance_run_number=1,
        source_task=11,
        verify_runner=_passing_verify(),
    )
    base.update(overrides)
    return base


def _last_maintenance_record(root: Path) -> dict:
    lines = resolve_maintenance_log_path(root).read_text(encoding="utf-8").splitlines()
    assert lines
    return json.loads(lines[-1])


def test_run_maintenance_skips_outside_worktree(tmp_path: Path):
    bare = tmp_path / "not-a-repo"
    bare.mkdir()
    outcome = run_maintenance(
        bare,
        _run_config(),
        agent_runner=lambda _prompt: json.dumps({"action": "no_safe_fix", "diagnosis": "unused"}),
        **_maintenance_kwargs(bare),
    )
    assert outcome.status == "skipped"
    record = _last_maintenance_record(bare)
    assert record["status"] == "skipped"
    assert record["anomaly_kind"] == "persistent_red_suite"
    facts = (bare / ".cyclopsctl" / "memory" / "facts.jsonl").read_text(encoding="utf-8")
    assert "maintenance" in facts
    assert "status=skipped" in facts


def test_run_maintenance_no_safe_fix_rolls_back(tmp_path: Path):
    _init_repo(tmp_path)

    def _runner(_prompt: str) -> str:
        (tmp_path / "tracked.txt").write_text("stray\n", encoding="utf-8")
        return json.dumps({"action": "no_safe_fix", "diagnosis": "nothing safe"})

    outcome = run_maintenance(
        tmp_path,
        _run_config(),
        agent_runner=_runner,
        **_maintenance_kwargs(tmp_path),
    )
    assert outcome.status == "no_safe_fix"
    assert outcome.committed is False
    assert (tmp_path / "tracked.txt").read_text(encoding="utf-8") == "v1\n"
    assert _last_maintenance_record(tmp_path)["status"] == "no_safe_fix"


def test_run_maintenance_gate_rejection_preserves_preexisting_dirty(tmp_path: Path):
    _init_repo(tmp_path)
    (tmp_path / "doomed.txt").write_text("operator dirty\n", encoding="utf-8")

    def _runner(_prompt: str) -> str:
        (tmp_path / "cyclopsctl.toml").write_text("enabled = false\n", encoding="utf-8")
        (tmp_path / "doomed.txt").write_text("agent touched dirty\n", encoding="utf-8")
        return json.dumps({"action": "fixed", "diagnosis": "bad path"})

    outcome = run_maintenance(
        tmp_path,
        _run_config(),
        agent_runner=_runner,
        **_maintenance_kwargs(tmp_path),
    )
    assert outcome.status == "rejected"
    assert outcome.rejection_reason == "forbidden_path_modified"
    assert not (tmp_path / "cyclopsctl.toml").exists()
    assert (tmp_path / "doomed.txt").read_text(encoding="utf-8") == "operator dirty\n"


def test_run_maintenance_restores_tasks_and_phase_bytes(tmp_path: Path):
    _init_repo(tmp_path)
    tasks = tmp_path / ".cyclopsctl" / "tasks" / "tasks.json"
    phases = tmp_path / ".cyclopsctl" / "tasks" / "phases.json"
    state = tmp_path / ".cyclopsctl" / "tasks" / "phase-state.json"
    tasks.parent.mkdir(parents=True)
    tasks.write_text('{"tasks":[]}\n', encoding="utf-8")
    phases.write_text('{"phases":[]}\n', encoding="utf-8")
    state.write_text('{"gates":[]}\n', encoding="utf-8")

    def _runner(_prompt: str) -> str:
        tasks.write_text("MUTATED", encoding="utf-8")
        phases.write_text("{mutated}\n", encoding="utf-8")
        state.write_text("{mutated}\n", encoding="utf-8")
        (tmp_path / "tracked.txt").write_text("stray\n", encoding="utf-8")
        return json.dumps({"action": "no_safe_fix", "diagnosis": "leave queue alone"})

    outcome = run_maintenance(
        tmp_path,
        _run_config(),
        agent_runner=_runner,
        **_maintenance_kwargs(tmp_path),
    )
    assert outcome.status == "no_safe_fix"
    assert tasks.read_text(encoding="utf-8") == '{"tasks":[]}\n'
    assert phases.read_text(encoding="utf-8") == '{"phases":[]}\n'
    assert state.read_text(encoding="utf-8") == '{"gates":[]}\n'
    assert (tmp_path / "tracked.txt").read_text(encoding="utf-8") == "v1\n"


def test_run_maintenance_commits_clean_fix_with_trailer(tmp_path: Path):
    _init_repo(tmp_path)

    def _runner(_prompt: str) -> str:
        (tmp_path / "fix.py").write_text("x = 2\n", encoding="utf-8")
        return json.dumps({"action": "fixed", "diagnosis": "fixed stale tests"})

    outcome = run_maintenance(
        tmp_path,
        _run_config(commit_per_task=True),
        agent_runner=_runner,
        **_maintenance_kwargs(tmp_path),
    )
    assert outcome.status == "applied"
    assert outcome.committed is True
    assert "fix.py" in outcome.changed_paths
    body = _git(tmp_path, "log", "-1", "--format=%B")
    assert body.startswith("chore(cyclopsctl): fixed stale tests")
    assert "Cyclopsctl-Maintenance: persistent_red_suite" in body
    assert (tmp_path / "fix.py").read_text(encoding="utf-8") == "x = 2\n"
    record = _last_maintenance_record(tmp_path)
    assert record["committed"] is True
    assert record["changed_paths"] == ["fix.py"]
    assert record["status"] == "applied"


def test_run_maintenance_skips_commit_when_dirty_paths_overlap(tmp_path: Path, caplog):
    _init_repo(tmp_path)
    (tmp_path / "tracked.txt").write_text("already dirty\n", encoding="utf-8")

    def _runner(_prompt: str) -> str:
        (tmp_path / "tracked.txt").write_text("maintenance edit\n", encoding="utf-8")
        return json.dumps({"action": "fixed", "diagnosis": "touched dirty file"})

    with caplog.at_level("WARNING"):
        outcome = run_maintenance(
            tmp_path,
            _run_config(commit_per_task=True),
            agent_runner=_runner,
            **_maintenance_kwargs(tmp_path),
        )
    assert outcome.status == "applied"
    assert outcome.committed is False
    assert (tmp_path / "tracked.txt").read_text(encoding="utf-8") == "maintenance edit\n"
    assert "commit skipped due to pre-existing dirty overlap" in caplog.text
    assert _last_maintenance_record(tmp_path)["committed"] is False
    assert _git(tmp_path, "log", "-1", "--format=%s") == "base"


def test_run_maintenance_repairs_malformed_json_once(tmp_path: Path):
    _init_repo(tmp_path)
    prompts: list[str] = []

    def _runner(prompt: str) -> str:
        prompts.append(prompt)
        if len(prompts) == 1:
            return "not json"
        return json.dumps({"action": "no_safe_fix", "diagnosis": "repaired reply"})

    outcome = run_maintenance(
        tmp_path,
        _run_config(),
        agent_runner=_runner,
        **_maintenance_kwargs(tmp_path),
    )
    assert outcome.status == "no_safe_fix"
    assert outcome.diagnosis == "repaired reply"
    assert len(prompts) == 2
    assert "not a valid maintenance JSON object" in prompts[1]


def test_run_maintenance_error_restores_snapshot(tmp_path: Path):
    _init_repo(tmp_path)

    def _runner(_prompt: str) -> str:
        (tmp_path / "fix.py").write_text("oops\n", encoding="utf-8")
        raise RuntimeError("agent exploded")

    outcome = run_maintenance(
        tmp_path,
        _run_config(),
        agent_runner=_runner,
        **_maintenance_kwargs(tmp_path),
    )
    assert outcome.status == "error"
    assert "agent exploded" in outcome.diagnosis
    assert not (tmp_path / "fix.py").exists()
    assert _last_maintenance_record(tmp_path)["status"] == "error"


def test_run_maintenance_propagates_interrupt_without_restore(tmp_path: Path):
    _init_repo(tmp_path)

    def _runner(_prompt: str) -> str:
        (tmp_path / "fix.py").write_text("partial\n", encoding="utf-8")
        raise RunInterruptedError("stopped", phase="maintenance")

    with pytest.raises(RunInterruptedError):
        run_maintenance(
            tmp_path,
            _run_config(),
            agent_runner=_runner,
            **_maintenance_kwargs(tmp_path),
        )
    assert (tmp_path / "fix.py").read_text(encoding="utf-8") == "partial\n"
    assert not resolve_maintenance_log_path(tmp_path).exists()