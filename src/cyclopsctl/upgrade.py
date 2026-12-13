"""Project layout versioning: metadata I/O and upgrade pipeline data types."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cyclopsctl.state import write_atomic
from cyclopsctl.version import get_package_version

CURRENT_LAYOUT_VERSION: int = 2
PROJECT_METADATA_REL: Path = Path(".cyclopsctl/project.json")

_KNOWN_JSON_KEYS = frozenset(
    {
        "version",
        "layoutVersion",
        "cyclopsctlVersion",
        "updatedAt",
        "appliedMigrations",
    }
)


class ProjectMetadataError(Exception):
    """Raised when project.json is corrupt or fails schema validation."""


@dataclass(frozen=True)
class ProjectMetadata:
    version: int
    layout_version: int
    cyclopsctl_version: str
    updated_at: str
    applied_migrations: tuple[str, ...]
    _extra: dict = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class MigrationDetection:
    migration_id: str
    target_layout_version: int
    summary: str
    affected_paths: tuple[str, ...]
    details: tuple[str, ...] = ()


@dataclass(frozen=True)
class MigrationApplyResult:
    migration_id: str
    changed_paths: tuple[str, ...]
    backup_paths: tuple[str, ...] = ()
    skipped_paths: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class UpgradeAdvisory:
    kind: str
    detail: str
    remediation: str | None = None


@dataclass(frozen=True)
class UpgradePlan:
    project_root: Path
    initialized: bool
    current_layout_version: int
    recorded_layout_version: int | None
    installed_cyclopsctl_version: str
    recorded_cyclopsctl_version: str | None
    metadata_present: bool
    newer_than_installed: bool
    pending: tuple[MigrationDetection, ...]
    advisories: tuple[UpgradeAdvisory, ...]

    @property
    def needs_upgrade(self) -> bool:
        return (
            self.initialized
            and not self.newer_than_installed
            and (
                bool(self.pending)
                or (self.recorded_layout_version or 0) < self.current_layout_version
                or not self.metadata_present
            )
        )

    @property
    def has_file_changes(self) -> bool:
        return bool(self.pending)


@dataclass(frozen=True)
class UpgradeResult:
    plan: UpgradePlan
    applied: tuple[MigrationApplyResult, ...]
    metadata_written: bool
    layout_version_after: int
    cyclopsctl_version_after: str


def utc_now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _dedupe_preserve_order(items: tuple[str, ...]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _require_int_field(name: str, value: object, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ProjectMetadataError(f"project.json {name} must be an integer")
    if minimum is not None and value < minimum:
        raise ProjectMetadataError(
            f"project.json {name} must be >= {minimum}, got {value}"
        )
    return value


def _require_non_empty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ProjectMetadataError(f"project.json {name} must be a non-empty string")
    return value


def load_project_metadata(project_root: Path) -> ProjectMetadata | None:
    path = project_root / PROJECT_METADATA_REL
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ProjectMetadataError(f"project.json is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise ProjectMetadataError("project.json root must be a JSON object")

    extra = {k: v for k, v in raw.items() if k not in _KNOWN_JSON_KEYS}

    if "version" not in raw:
        raise ProjectMetadataError("project.json missing required field: version")
    version = _require_int_field("version", raw["version"])
    if version != 1:
        raise ProjectMetadataError(f"project.json version must be 1, got {version}")

    if "layoutVersion" not in raw:
        raise ProjectMetadataError("project.json missing required field: layoutVersion")
    layout_version = _require_int_field("layoutVersion", raw["layoutVersion"], minimum=1)

    if "cyclopsctlVersion" not in raw:
        raise ProjectMetadataError(
            "project.json missing required field: cyclopsctlVersion"
        )
    cyclopsctl_version = _require_non_empty_str("cyclopsctlVersion", raw["cyclopsctlVersion"])

    if "updatedAt" not in raw:
        raise ProjectMetadataError("project.json missing required field: updatedAt")
    updated_at = _require_non_empty_str("updatedAt", raw["updatedAt"])

    if "appliedMigrations" not in raw:
        raise ProjectMetadataError(
            "project.json missing required field: appliedMigrations"
        )
    migrations_raw = raw["appliedMigrations"]
    if not isinstance(migrations_raw, list):
        raise ProjectMetadataError("project.json appliedMigrations must be a JSON array")
    for entry in migrations_raw:
        if not isinstance(entry, str) or not entry:
            raise ProjectMetadataError(
                "project.json appliedMigrations must be a list of non-empty strings"
            )

    applied_migrations = tuple(migrations_raw)

    return ProjectMetadata(
        version=version,
        layout_version=layout_version,
        cyclopsctl_version=cyclopsctl_version,
        updated_at=updated_at,
        applied_migrations=applied_migrations,
        _extra=extra,
    )


def save_project_metadata(project_root: Path, metadata: ProjectMetadata) -> None:
    cyclopsctl_dir = project_root / PROJECT_METADATA_REL.parent
    cyclopsctl_dir.mkdir(parents=True, exist_ok=True)

    applied = _dedupe_preserve_order(metadata.applied_migrations)
    payload: dict = dict(metadata._extra)
    payload.update(
        {
            "version": metadata.version,
            "layoutVersion": metadata.layout_version,
            "cyclopsctlVersion": metadata.cyclopsctl_version,
            "updatedAt": metadata.updated_at,
            "appliedMigrations": list(applied),
        }
    )
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    write_atomic(project_root / PROJECT_METADATA_REL, text, newline="\n")


def stamp_project_metadata(
    project_root: Path,
    *,
    applied_migrations: tuple[str, ...] = (),
) -> None:
    metadata = ProjectMetadata(
        version=1,
        layout_version=CURRENT_LAYOUT_VERSION,
        cyclopsctl_version=get_package_version(),
        updated_at=utc_now_iso(),
        applied_migrations=applied_migrations,
    )
    save_project_metadata(project_root, metadata)