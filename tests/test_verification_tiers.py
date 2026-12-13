"""Validation tests for two-tier ``[verification]`` keys (mode, targeted_command, full_*)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.logging import CycleLogger
from cyclopsctl.verification import (
    DEFAULT_VERIFICATION_FULL_EVERY_N_CYCLES,
    DEFAULT_VERIFICATION_FULL_ON_TAG_COMPLETE,
    DEFAULT_VERIFICATION_MODE,
    DEFAULT_VERIFICATION_TARGETED_COMMAND,
    VerificationConfig,
    VerificationConfigError,
    parse_verification_config,
    resolve_verification_plan,
)


def test_tier_defaults():
    cfg = parse_verification_config({}, {})
    assert cfg.mode == DEFAULT_VERIFICATION_MODE
    assert cfg.targeted_command == DEFAULT_VERIFICATION_TARGETED_COMMAND
    assert cfg.full_every_n_cycles == DEFAULT_VERIFICATION_FULL_EVERY_N_CYCLES
    assert cfg.full_on_tag_complete is DEFAULT_VERIFICATION_FULL_ON_TAG_COMPLETE


def test_mode_accepts_case_insensitive():
    for raw in ("FULL", "Full", "targeted", "TARGETED"):
        cfg = parse_verification_config({}, {"verification": {"mode": raw}})
        assert cfg.mode == raw.strip().lower()


@pytest.mark.parametrize(
    "section",
    [
        {"mode": "hybrid"},
        {"mode": ""},
        {"full_every_n_cycles": True},
        {"full_every_n_cycles": -1},
        {"full_on_tag_complete": 1},
        {"full_on_tag_complete": "true"},
        {"targeted_command": 42},
        {"targeted_command": True},
    ],
)
def test_invalid_tier_values_rejected(section: dict):
    with pytest.raises(VerificationConfigError):
        parse_verification_config({}, {"verification": section})


def test_tier_keys_parse_from_toml_section():
    cfg = parse_verification_config(
        {},
        {
            "verification": {
                "mode": "full",
                "targeted_command": "  python -m pytest tests/foo.py  ",
                "full_every_n_cycles": 0,
                "full_on_tag_complete": False,
            }
        },
    )
    assert cfg.mode == "full"
    assert cfg.targeted_command == "python -m pytest tests/foo.py"
    assert cfg.full_every_n_cycles == 0
    assert cfg.full_on_tag_complete is False


def test_every_n_cycles_still_parses_when_mode_full():
    cfg = parse_verification_config(
        {},
        {"verification": {"mode": "full", "every_n_cycles": 4}},
    )
    assert cfg.mode == "full"
    assert cfg.every_n_cycles == 4
    assert not cfg.due(1) and cfg.due(4)


def test_unknown_tier_adjacent_key_still_rejected():
    with pytest.raises(VerificationConfigError, match="unknown verification"):
        parse_verification_config({}, {"verification": {"mode": "targeted", "extra": 1}})


def _touch(root, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")


def _plan(root, **kwargs):
    config = kwargs.pop("config", VerificationConfig())
    return resolve_verification_plan(
        config,
        full_command=kwargs.pop("full_command", "python -m pytest"),
        project_root=root,
        cycle_number=kwargs.pop("cycle_number", 1),
        completed_since_full=kwargs.pop("completed_since_full", 0),
        task_paths=kwargs.pop("task_paths", ()),
        changed_paths=kwargs.pop("changed_paths", ()),
        is_tag_complete_check=kwargs.pop("is_tag_complete_check", False),
    )


def test_mode_full_forces_full_suite(tmp_path):
    plan = _plan(
        tmp_path,
        config=VerificationConfig(mode="full"),
        full_command="python -m pytest",
        changed_paths=["README.md"],
    )
    assert plan.tier == "full"
    assert plan.command == "python -m pytest"
    assert plan.target_files == ()
    assert "full" in plan.reason


def test_periodic_full_and_tag_complete_triggers(tmp_path):
    periodic = _plan(
        tmp_path,
        config=VerificationConfig(full_every_n_cycles=5),
        completed_since_full=4,
        cycle_number=9,
        changed_paths=["docs/guide.md"],
    )
    assert periodic.tier == "full"
    assert "cycle 9" in periodic.reason

    not_yet = _plan(
        tmp_path,
        config=VerificationConfig(full_every_n_cycles=5),
        completed_since_full=3,
        changed_paths=["docs/guide.md"],
    )
    assert not_yet.tier == "skip"

    disabled = _plan(
        tmp_path,
        config=VerificationConfig(full_every_n_cycles=0, full_on_tag_complete=False),
        completed_since_full=100,
        is_tag_complete_check=True,
        changed_paths=["docs/guide.md"],
    )
    assert disabled.tier == "skip"

    tag = _plan(
        tmp_path,
        is_tag_complete_check=True,
        changed_paths=["docs/guide.md"],
    )
    assert tag.tier == "full"
    assert "tag completion" in tag.reason


def test_docs_only_changes_skip(tmp_path):
    plan = _plan(
        tmp_path,
        task_paths=["src/app.py"],
        changed_paths=["docs/guide.md", "ai-context/topics/run.md", "README.md", "CHANGELOG.md"],
    )
    assert plan.tier == "skip"
    assert plan.command is None
    assert plan.reason == "docs-only change; full suite deferred"


def test_pytest_resolves_direct_and_stem_matches(tmp_path):
    _touch(tmp_path, "src/pkg/widget.py")
    _touch(tmp_path, "tests/test_widget.py")
    _touch(tmp_path, "tests/nested/test_widget_extra.py")
    _touch(tmp_path, "tests/test_extra_widget.py")
    _touch(tmp_path, "tests/conftest.py")
    _touch(tmp_path, "tests/test_other.py")
    _touch(tmp_path, "tests/test_direct.py")
    plan = _plan(
        tmp_path,
        task_paths=["src/pkg/widget.py", ".cyclopsctl/state.json", "docs/skip.md"],
        changed_paths=["tests/test_direct.py", "tests/conftest.py"],
    )
    assert plan.tier == "targeted"
    assert plan.command.startswith("python -m pytest -q ")
    assert plan.target_files == (
        "tests/nested/test_widget_extra.py",
        "tests/test_direct.py",
        "tests/test_extra_widget.py",
        "tests/test_widget.py",
    )
    assert "conftest.py" not in plan.command
    assert "test_other.py" not in plan.command


def test_pytest_caps_at_25_sorted_files(tmp_path):
    _touch(tmp_path, "src/pkg/widget.py")
    for index in range(30):
        _touch(tmp_path, f"tests/test_widget_{index:02d}.py")
    plan = _plan(tmp_path, changed_paths=["src/pkg/widget.py"])
    assert plan.tier == "targeted"
    assert len(plan.target_files) == 25
    assert plan.target_files == tuple(sorted(plan.target_files))
    assert plan.target_files[0] == "tests/test_widget_00.py"
    assert "test_widget_25.py" not in plan.command


def test_pytest_safe_fallback_when_source_has_no_tests(tmp_path):
    _touch(tmp_path, "src/pkg/orphan.py")
    plan = _plan(tmp_path, changed_paths=["src/pkg/orphan.py"])
    assert plan.tier == "full"
    assert plan.command == "python -m pytest"
    assert plan.reason == "no matching targeted tests found; falling back to full suite"


def test_cargo_package_and_module_filters(tmp_path):
    _touch(tmp_path, "crates/foo/src/lib.rs")
    (tmp_path / "crates/foo/Cargo.toml").write_text(
        '[package]\nname = "foo"\n',
        encoding="utf-8",
    )
    package = _plan(
        tmp_path,
        full_command="cargo test --workspace",
        changed_paths=["crates/foo/src/lib.rs"],
    )
    assert package.tier == "targeted"
    assert package.command == "cargo test -p foo"

    _touch(tmp_path, "src/widget.rs")
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "app"\n', encoding="utf-8")
    module = _plan(
        tmp_path,
        full_command="cargo test",
        changed_paths=["src/widget.rs"],
    )
    assert module.tier == "targeted"
    assert module.command == "cargo test widget"
    assert module.target_files == ("src/widget.rs",)


def test_go_targets_parent_packages(tmp_path):
    _touch(tmp_path, "pkg/util/parse.go")
    _touch(tmp_path, "cmd/app/main.go")
    plan = _plan(
        tmp_path,
        full_command="go test ./...",
        changed_paths=["pkg/util/parse.go", "cmd/app/main.go"],
    )
    assert plan.tier == "targeted"
    assert plan.command == "go test ./cmd/app/... ./pkg/util/..."
    assert plan.target_files == ("cmd/app/main.go", "pkg/util/parse.go")


def test_vitest_includes_sibling_and_mirror_tests(tmp_path):
    _touch(tmp_path, "src/button.ts")
    _touch(tmp_path, "src/button.test.ts")
    _touch(tmp_path, "tests/panel.test.ts")
    _touch(tmp_path, "src/panel.ts")
    plan = _plan(
        tmp_path,
        full_command="npx vitest run",
        changed_paths=["src/button.ts", "src/panel.ts", "src/button.test.ts"],
    )
    assert plan.tier == "targeted"
    assert plan.command.startswith("npx vitest ")
    assert "src/button.test.ts" in plan.command
    assert "tests/panel.test.ts" in plan.command
    assert plan.target_files == ("src/button.test.ts", "tests/panel.test.ts")


def test_custom_targeted_command_with_and_without_files(tmp_path):
    _touch(tmp_path, "src/pkg/widget.py")
    _touch(tmp_path, "tests/test_widget.py")
    literal = _plan(
        tmp_path,
        config=VerificationConfig(targeted_command="python -m pytest tests/test_widget.py"),
        changed_paths=["src/pkg/widget.py"],
    )
    assert literal.tier == "targeted"
    assert literal.command == "python -m pytest tests/test_widget.py"
    assert literal.target_files == ()

    templated = _plan(
        tmp_path,
        config=VerificationConfig(targeted_command="pytest -q {files}"),
        changed_paths=["src/pkg/widget.py"],
    )
    assert templated.tier == "targeted"
    assert templated.command == "pytest -q tests/test_widget.py"
    assert templated.target_files == ("tests/test_widget.py",)


def test_custom_template_falls_back_when_no_files_match(tmp_path):
    _touch(tmp_path, "src/pkg/orphan.py")
    plan = _plan(
        tmp_path,
        config=VerificationConfig(targeted_command="pytest -q {files}"),
        changed_paths=["src/pkg/orphan.py"],
    )
    assert plan.tier == "full"
    assert plan.reason.startswith("no matching targeted tests")


def test_suite_log_events_default_tier_full(tmp_path: Path) -> None:
    jsonl_path = tmp_path / "cycles.jsonl"
    logger = CycleLogger(jsonl_path=jsonl_path)
    log_file = tmp_path / "verify-cycle-1.log"
    logger.log_suite_start(
        cycle_number=1,
        command="python -m pytest",
        attempt=0,
        log_path=log_file,
        timeout_minutes=30,
    )
    logger.log_suite_result(
        cycle_number=1,
        attempt=0,
        passed=True,
        detail="exit 0",
        log_path=log_file,
    )
    events = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines()]
    assert events[0]["event"] == "suite_start"
    assert events[0]["tier"] == "full"
    assert "target_count" not in events[0]
    assert events[1]["event"] == "suite_result"
    assert events[1]["tier"] == "full"
    assert "target_count" not in events[1]


@pytest.mark.parametrize(
    ("tier", "target_count", "expected_count"),
    [
        ("targeted", 3, 3),
        ("tag_full", None, None),
    ],
)
def test_suite_log_events_emit_tier_metadata(
    tmp_path: Path,
    tier: str,
    target_count: int | None,
    expected_count: int | None,
) -> None:
    jsonl_path = tmp_path / "cycles.jsonl"
    logger = CycleLogger(jsonl_path=jsonl_path)
    log_file = tmp_path / "verify-cycle-2.log"
    kwargs: dict = {
        "cycle_number": 2,
        "command": "python -m pytest -q tests/foo.py",
        "attempt": 0,
        "log_path": log_file,
        "timeout_minutes": 15,
        "tier": tier,
    }
    if target_count is not None:
        kwargs["target_count"] = target_count
    logger.log_suite_start(**kwargs)
    result_kwargs: dict = {
        "cycle_number": 2,
        "attempt": 0,
        "passed": False,
        "detail": "failed (exit 1)",
        "log_path": log_file,
        "tier": tier,
    }
    if target_count is not None:
        result_kwargs["target_count"] = target_count
    logger.log_suite_result(**result_kwargs)
    events = [json.loads(line) for line in jsonl_path.read_text(encoding="utf-8").splitlines()]
    for event in events:
        assert event["tier"] == tier
        if expected_count is None:
            assert "target_count" not in event
        else:
            assert event["target_count"] == expected_count