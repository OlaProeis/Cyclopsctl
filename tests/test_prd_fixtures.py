"""Structural checks for sample PRDs used in manual parser cloud-assessment judgement."""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "prds"

SAMPLE_PRDS = (
    "windows-game.md",
    "python-cli-library.md",
    "web-app-browser-and-install.md",
)

WEB_APP = "web-app-browser-and-install.md"
NON_WEB = ("windows-game.md", "python-cli-library.md")


@pytest.mark.parametrize("filename", SAMPLE_PRDS)
def test_prd_fixture_exists_and_well_formed(filename: str) -> None:
    path = FIXTURES_DIR / filename
    assert path.is_file(), f"missing fixture: {path}"

    text = path.read_text(encoding="utf-8")
    assert text.strip(), f"{filename} must be non-empty"

    lines = text.splitlines()
    assert any(line.startswith("# ") for line in lines), f"{filename} needs a # title"
    assert "## Verification" in text, f"{filename} needs ## Verification section"

    assert "## Overview" in text, f"{filename} needs ## Overview section"
    assert "## Goals" in text, f"{filename} needs ## Goals section"
    assert "## Requirements" in text, f"{filename} needs ## Requirements section"

    assert len(lines) < 80, f"{filename} should stay under ~80 lines (got {len(lines)})"


def test_web_app_prd_contains_browser_and_fresh_machine_signals() -> None:
    text = (FIXTURES_DIR / WEB_APP).read_text(encoding="utf-8").lower()
    assert "browser" in text
    assert "fresh machine" in text or "install from scratch" in text


@pytest.mark.parametrize("filename", NON_WEB)
def test_non_web_prds_lack_cloud_assessment_trigger_phrases(filename: str) -> None:
    text = (FIXTURES_DIR / filename).read_text(encoding="utf-8").lower()
    assert "browser" not in text, f"{filename} must not mention browser"
    assert "fresh machine" not in text, f"{filename} must not mention fresh machine"
    assert "install from scratch" not in text, (
        f"{filename} must not mention install from scratch"
    )