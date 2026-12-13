"""Validation tests for two-tier ``[verification]`` keys (mode, targeted_command, full_*)."""

from __future__ import annotations

import pytest

from cyclopsctl.verification import (
    DEFAULT_VERIFICATION_FULL_EVERY_N_CYCLES,
    DEFAULT_VERIFICATION_FULL_ON_TAG_COMPLETE,
    DEFAULT_VERIFICATION_MODE,
    DEFAULT_VERIFICATION_TARGETED_COMMAND,
    VerificationConfigError,
    parse_verification_config,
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