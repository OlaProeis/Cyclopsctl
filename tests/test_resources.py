"""Tests for resource caps injected into the agent process tree."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.config import DoctorConfig, build_doctor_config
from cyclopsctl.doctor import check_resource_caps
from cyclopsctl.resources import (
    ResourcesConfig,
    ResourcesConfigError,
    apply_resource_env,
    default_build_jobs,
    detect_heavy_build_markers,
    format_resource_summary,
    parse_resources_config,
    render_resource_lines,
    resource_env,
)


def test_defaults_cap_build_jobs_and_test_threads():
    cfg = parse_resources_config({}, {})
    assert cfg.enabled
    assert cfg.effective_build_jobs == default_build_jobs()
    assert cfg.max_test_threads == 2
    assert cfg.node_max_old_space_mb == 4096
    env = resource_env(cfg)
    assert env["CARGO_BUILD_JOBS"] == str(default_build_jobs())
    assert env["MAKEFLAGS"] == f"-j{default_build_jobs()}"
    assert env["RUST_TEST_THREADS"] == "2"
    assert env["NODE_OPTIONS"] == "--max-old-space-size=4096"


def test_zero_disables_individual_knobs_and_cli_wins():
    cfg = parse_resources_config(
        {"max_build_jobs": 3},
        {"resources": {"max_build_jobs": 8, "max_test_threads": 0, "node_max_old_space_mb": 0}},
    )
    assert cfg.effective_build_jobs == 3
    assert cfg.max_test_threads is None
    env = resource_env(cfg)
    assert env["CARGO_BUILD_JOBS"] == "3"
    assert "RUST_TEST_THREADS" not in env
    assert "NODE_OPTIONS" not in env


def test_disabled_only_exports_extra_env():
    cfg = parse_resources_config(
        {}, {"resources": {"enabled": False, "extra_env": {"CARGO_INCREMENTAL": 0}}}
    )
    assert resource_env(cfg) == {"CARGO_INCREMENTAL": "0"}
    assert format_resource_summary(cfg) == "off"
    assert render_resource_lines(cfg) == []


@pytest.mark.parametrize(
    "section",
    [
        {"max_build_jobs": -1},
        {"max_build_jobs": "many"},
        {"enabled": "yes"},
        {"extra_env": ["A=B"]},
        {"bogus": 1},
    ],
)
def test_invalid_values_rejected(section: dict):
    with pytest.raises(ResourcesConfigError):
        parse_resources_config({}, {"resources": section})


def test_apply_keeps_operator_values_and_appends_node_options():
    cfg = ResourcesConfig(max_build_jobs=4, max_test_threads=1, node_max_old_space_mb=2048)
    environ = {"CARGO_BUILD_JOBS": "16", "NODE_OPTIONS": "--enable-source-maps"}
    applied = apply_resource_env(cfg, environ)
    assert environ["CARGO_BUILD_JOBS"] == "16"  # operator wins
    assert "CARGO_BUILD_JOBS" not in applied
    assert environ["RUST_TEST_THREADS"] == "1"
    assert environ["NODE_OPTIONS"] == "--enable-source-maps --max-old-space-size=2048"
    assert applied["NODE_OPTIONS"] == environ["NODE_OPTIONS"]


def test_render_resource_lines_mentions_caps():
    lines = render_resource_lines(
        ResourcesConfig(max_build_jobs=4, max_test_threads=2, node_max_old_space_mb=None)
    )
    assert any("**4**" in line and "CARGO_BUILD_JOBS" in line for line in lines)
    assert any("**2**" in line and "RUST_TEST_THREADS" in line for line in lines)
    assert not any("Node heap" in line for line in lines)


def test_detect_heavy_build_markers(tmp_path: Path):
    assert detect_heavy_build_markers(tmp_path) == []
    (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    assert detect_heavy_build_markers(tmp_path) == ["Cargo.toml"]


def test_doctor_resource_check(tmp_path: Path):
    assert check_resource_caps(tmp_path, resources_configured=False) is None
    (tmp_path / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    warn = check_resource_caps(tmp_path, resources_configured=False, which=lambda _n: None)
    assert warn is not None and warn.passed and warn.informational
    assert warn.remediation and "[resources]" in warn.remediation
    ok = check_resource_caps(tmp_path, resources_configured=True, which=lambda _n: None)
    assert ok is not None and ok.passed and not ok.informational


def test_doctor_config_records_resources_section(tmp_path: Path):
    cfg = build_doctor_config({"project_root": tmp_path}, {"resources": {"max_build_jobs": 2}})
    assert isinstance(cfg, DoctorConfig)
    assert cfg.resources_configured is True
    assert build_doctor_config({"project_root": tmp_path}, {}).resources_configured is False
