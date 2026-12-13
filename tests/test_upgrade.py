"""Tests for project metadata and upgrade data types in upgrade.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyclopsctl.upgrade import (
    CURRENT_LAYOUT_VERSION,
    PROJECT_METADATA_REL,
    ProjectMetadata,
    ProjectMetadataError,
    load_project_metadata,
    save_project_metadata,
    stamp_project_metadata,
)


def _write_raw_metadata(project_root: Path, payload: object) -> None:
    path = project_root / PROJECT_METADATA_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_metadata_round_trip_preserves_fields_and_unknown_keys(tmp_path: Path) -> None:
    meta = ProjectMetadata(
        version=1,
        layout_version=2,
        cyclopsctl_version="1.2.3",
        updated_at="2026-01-01T00:00:00Z",
        applied_migrations=("ref-sync", "workflow-refresh"),
        _extra={"customFlag": True, "notes": "keep me"},
    )
    save_project_metadata(tmp_path, meta)
    loaded = load_project_metadata(tmp_path)
    assert loaded == meta


def test_metadata_save_dedupes_applied_migrations_in_order(tmp_path: Path) -> None:
    meta = ProjectMetadata(
        version=1,
        layout_version=2,
        cyclopsctl_version="0.1.12",
        updated_at="2026-01-01T00:00:00Z",
        applied_migrations=("a", "b", "a", "c", "b"),
    )
    save_project_metadata(tmp_path, meta)
    on_disk = json.loads((tmp_path / PROJECT_METADATA_REL).read_text(encoding="utf-8"))
    assert on_disk["appliedMigrations"] == ["a", "b", "c"]
    loaded = load_project_metadata(tmp_path)
    assert loaded is not None
    assert loaded.applied_migrations == ("a", "b", "c")


def test_metadata_load_corrupt_json_raises(tmp_path: Path) -> None:
    path = tmp_path / PROJECT_METADATA_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ProjectMetadataError, match="valid JSON"):
        load_project_metadata(tmp_path)


def test_metadata_load_boolean_version_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": True,
            "layoutVersion": 2,
            "cyclopsctlVersion": "0.1.12",
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": [],
        },
    )
    with pytest.raises(ProjectMetadataError, match="version"):
        load_project_metadata(tmp_path)


def test_metadata_load_boolean_layout_version_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": 1,
            "layoutVersion": True,
            "cyclopsctlVersion": "0.1.12",
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": [],
        },
    )
    with pytest.raises(ProjectMetadataError, match="layoutVersion"):
        load_project_metadata(tmp_path)


def test_metadata_load_missing_cyclopsctl_version_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": 1,
            "layoutVersion": 2,
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": [],
        },
    )
    with pytest.raises(ProjectMetadataError, match="cyclopsctlVersion"):
        load_project_metadata(tmp_path)


def test_metadata_load_applied_migrations_non_string_raises(tmp_path: Path) -> None:
    _write_raw_metadata(
        tmp_path,
        {
            "version": 1,
            "layoutVersion": 2,
            "cyclopsctlVersion": "0.1.12",
            "updatedAt": "2026-01-01T00:00:00Z",
            "appliedMigrations": ["ok", 42],
        },
    )
    with pytest.raises(ProjectMetadataError, match="appliedMigrations"):
        load_project_metadata(tmp_path)


def test_metadata_load_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_project_metadata(tmp_path) is None


def test_stamp_project_metadata_writes_layout_version_two(tmp_path: Path) -> None:
    stamp_project_metadata(tmp_path, applied_migrations=("seed",))
    assert (tmp_path / PROJECT_METADATA_REL).is_file()
    loaded = load_project_metadata(tmp_path)
    assert loaded is not None
    assert loaded.layout_version == CURRENT_LAYOUT_VERSION
    assert loaded.layout_version == 2
    assert loaded.applied_migrations == ("seed",)