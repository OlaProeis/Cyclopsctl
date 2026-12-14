"""Project layout versioning: metadata I/O and upgrade pipeline data types."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cyclopsctl.memory import facts_path, import_project_memory_if_absent
from cyclopsctl.prompt import is_policy_form
from cyclopsctl.state import write_atomic
from cyclopsctl.topics import (
    generate_topic_index_block,
    load_all_topics,
    load_topic,
    read_topic_index,
    rewrite_topic_index_file,
)
from cyclopsctl.version import get_package_version
from cyclopsctl.workflow_gen import (
    FOREIGN_CHECK_RELATIVE_PATHS,
    WORKFLOW_TEMPLATE_MAP,
    WorkflowGenConfig,
    _render_workflow_template,
    detect_outdated_reference_files,
    detect_stale_workflow_files,
    looks_cyclopsctl_generated,
    merge_ai_context_rules,
    refresh_stale_workflow_files,
    resolve_workflow_inputs,
    sync_installed_reference_files,
)

CURRENT_LAYOUT_VERSION: int = 2
PROJECT_METADATA_REL: Path = Path(".cyclopsctl/project.json")
_TASKS_JSON_REL: Path = Path(".cyclopsctl/tasks/tasks.json")
_TOPICS_REL: Path = Path("ai-context/topics")

class _ReferencesSync:
    def detect(self, project_root: Path) -> MigrationDetection | None:
        paths = detect_outdated_reference_files(project_root)
        if not paths:
            return None
        return MigrationDetection(
            migration_id="reference-files-sync",
            target_layout_version=2,
            summary="Sync installed reference files to running install",
            affected_paths=tuple(paths),
        )

    def apply(self, project_root: Path) -> MigrationApplyResult:
        result = sync_installed_reference_files(project_root)
        return MigrationApplyResult(
            migration_id="reference-files-sync",
            changed_paths=result,
        )


class _WorkflowRefresh:
    def detect(self, project_root: Path) -> MigrationDetection | None:
        stale = detect_stale_workflow_files(project_root)
        if not stale:
            return None

        root = project_root.resolve()
        prd_path = (root / "prd.md").resolve() if (root / "prd.md").is_file() else None
        inputs = resolve_workflow_inputs(project_root=root, prd_path=prd_path)
        template_by_path = {rel: name for name, rel in WORKFLOW_TEMPLATE_MAP.items()}

        remaining: list[str] = []
        for entry in stale:
            relative_path = entry.relative_path
            if relative_path == "current-handover-prompt.md":
                continue
            template_name = template_by_path.get(relative_path)
            if template_name is None:
                continue
            target = root / relative_path
            if not target.is_file():
                continue
            try:
                existing = target.read_text(encoding="utf-8")
            except OSError:
                continue
            if (
                relative_path in FOREIGN_CHECK_RELATIVE_PATHS
                and not looks_cyclopsctl_generated(existing)
            ):
                continue
            content = _render_workflow_template(template_name, inputs)
            if relative_path == "ai-context.md":
                content = merge_ai_context_rules(existing, content)
            if existing == content:
                continue
            remaining.append(relative_path)

        if not remaining:
            return None
        return MigrationDetection(
            migration_id="workflow-refresh",
            target_layout_version=2,
            summary="Refresh stale cyclopsctl-owned workflow files",
            affected_paths=tuple(remaining),
        )

    def apply(self, project_root: Path) -> MigrationApplyResult:
        result = refresh_stale_workflow_files(
            WorkflowGenConfig(project_root=project_root, prd_path=None)
        )
        notes = tuple(
            f"Skipped foreign workflow file: {path}" for path in result.foreign_paths
        )
        return MigrationApplyResult(
            migration_id="workflow-refresh",
            changed_paths=result.updated_paths,
            backup_paths=result.backup_paths,
            skipped_paths=result.skipped_paths,
            notes=notes,
        )


class _AiContextPolicyMigrate:
    def detect(self, project_root: Path) -> MigrationDetection | None:
        path = project_root / "ai-context.md"
        if not path.is_file():
            return None
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        if is_policy_form(text):
            return None
        affected = ["ai-context.md", "ai-context.md.bak"]
        if not facts_path(project_root).is_file():
            affected.append(".cyclopsctl/memory/facts.jsonl")
        from cyclopsctl.memory_cli import plan_ai_context_migration

        details = plan_ai_context_migration(text)
        return MigrationDetection(
            migration_id="ai-context-policy-migrate",
            target_layout_version=2,
            summary="Convert ai-context.md to policy form",
            affected_paths=tuple(affected),
            details=tuple(details),
        )

    def apply(self, project_root: Path) -> MigrationApplyResult:
        from cyclopsctl.memory_cli import migrate_ai_context_file

        import_project_memory_if_absent(
            project_root / "ai-context.md",
            facts_path(project_root),
        )
        changed, backup_path = migrate_ai_context_file(project_root, write_backup=True)
        return MigrationApplyResult(
            migration_id="ai-context-policy-migrate",
            changed_paths=("ai-context.md",) if changed else (),
            backup_paths=(str(backup_path),) if backup_path else (),
            notes=(),
        )


class _TopicIndexSync:
    def detect(self, project_root: Path) -> MigrationDetection | None:
        path = project_root / "ai-context.md"
        if not path.is_file():
            return None
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        if not is_policy_form(text):
            return None
        topics_dir = project_root / "ai-context" / "topics"
        if not topics_dir.is_dir() or not any(topics_dir.glob("*.md")):
            return None
        topics = load_all_topics(topics_dir)
        current = read_topic_index(text)
        expected = read_topic_index(generate_topic_index_block(topics))
        if current is not None and current == expected:
            return None
        return MigrationDetection(
            migration_id="topic-index-sync",
            target_layout_version=2,
            summary="Sync topic index block in ai-context.md",
            affected_paths=("ai-context.md",),
        )

    def apply(self, project_root: Path) -> MigrationApplyResult:
        changed = rewrite_topic_index_file(
            project_root / "ai-context.md",
            project_root / "ai-context" / "topics",
        )
        return MigrationApplyResult(
            migration_id="topic-index-sync",
            changed_paths=("ai-context.md",) if changed else (),
        )


# Tasks 3–7 register migrations here. Each entry exposes detect(project_root).
MIGRATIONS: tuple = (
    _ReferencesSync(),
    _WorkflowRefresh(),
    _AiContextPolicyMigrate(),
    _TopicIndexSync(),
)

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


def assess_project_upgrade(project_root: Path) -> UpgradePlan:
    """Build a read-only upgrade plan from layout detection and advisories."""
    metadata = load_project_metadata(project_root)
    if metadata is not None:
        initialized = True
        recorded_layout_version: int | None = metadata.layout_version
        recorded_cyclopsctl_version: str | None = metadata.cyclopsctl_version
        metadata_present = True
    elif (project_root / _TASKS_JSON_REL).is_file():
        initialized = True
        recorded_layout_version = 1
        recorded_cyclopsctl_version = None
        metadata_present = False
    else:
        initialized = False
        recorded_layout_version = None
        recorded_cyclopsctl_version = None
        metadata_present = False

    newer_than_installed = bool(
        recorded_layout_version is not None
        and recorded_layout_version > CURRENT_LAYOUT_VERSION
    )

    pending: list[MigrationDetection] = []
    for migration in MIGRATIONS:
        detected = migration.detect(project_root)
        if detected is not None:
            pending.append(detected)

    advisories: list[UpgradeAdvisory] = []
    advisories.extend(_advisory_dead_topic_paths(project_root))
    advisories.extend(_advisory_gitignore(project_root))

    return UpgradePlan(
        project_root=project_root,
        initialized=initialized,
        current_layout_version=CURRENT_LAYOUT_VERSION,
        recorded_layout_version=recorded_layout_version,
        installed_cyclopsctl_version=get_package_version(),
        recorded_cyclopsctl_version=recorded_cyclopsctl_version,
        metadata_present=metadata_present,
        newer_than_installed=newer_than_installed,
        pending=tuple(pending),
        advisories=tuple(advisories),
    )


def _advisory_dead_topic_paths(project_root: Path) -> list[UpgradeAdvisory]:
    advisories: list[UpgradeAdvisory] = []
    topics_dir = project_root / _TOPICS_REL
    for topic_path in sorted(topics_dir.glob("*.md")):
        topic = load_topic(topic_path)
        if topic.error is not None:
            continue
        missing: list[str] = []
        for rel_path in topic.paths:
            if any(char in rel_path for char in "*?["):
                continue
            if not (project_root / rel_path).exists():
                missing.append(rel_path)
        if not missing:
            continue
        topic_file = topic_path.relative_to(project_root).as_posix()
        listed = ", ".join(missing)
        advisories.append(
            UpgradeAdvisory(
                kind="dead-topic-paths",
                detail=f"{topic_file} lists missing paths: {listed}",
                remediation=f"Update paths: frontmatter in {topic_file}",
            )
        )
    return advisories


def _advisory_gitignore(project_root: Path) -> list[UpgradeAdvisory]:
    if not (project_root / ".git").exists():
        return []
    gitignore = project_root / ".gitignore"
    if gitignore.is_file():
        try:
            text = gitignore.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped in {".cyclopsctl", ".cyclopsctl/"}:
                return []
    return [
        UpgradeAdvisory(
            kind="gitignore-missing-cyclopsctl",
            detail=".gitignore does not ignore .cyclopsctl",
            remediation="Add a .cyclopsctl entry to .gitignore",
        )
    ]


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


def apply_project_upgrade(
    project_root: Path,
    *,
    refuse_if_active: bool = True,
) -> UpgradeResult:
    """Apply pending layout migrations in order and atomically stamp project.json."""
    plan = assess_project_upgrade(project_root)

    if refuse_if_active and plan.initialized:
        from cyclopsctl.status import refuse_operator_cli

        refuse_operator_cli("upgrade", project_root)

    if plan.newer_than_installed:
        raise ProjectMetadataError(
            "Project uses a newer layout version; upgrade cyclopsctl first."
        )

    if not plan.initialized or (
        not plan.needs_upgrade
        and plan.recorded_cyclopsctl_version == plan.installed_cyclopsctl_version
    ):
        return UpgradeResult(
            plan=plan,
            applied=(),
            metadata_written=False,
            layout_version_after=plan.recorded_layout_version or CURRENT_LAYOUT_VERSION,
            cyclopsctl_version_after=plan.installed_cyclopsctl_version,
        )

    existing = load_project_metadata(project_root)
    existing_extra = existing._extra if existing is not None else {}

    if not plan.needs_upgrade:
        layout_version = (
            existing.layout_version if existing is not None else CURRENT_LAYOUT_VERSION
        )
        updated = ProjectMetadata(
            version=1,
            layout_version=layout_version,
            cyclopsctl_version=plan.installed_cyclopsctl_version,
            updated_at=utc_now_iso(),
            applied_migrations=existing.applied_migrations if existing is not None else (),
            _extra=existing_extra,
        )
        save_project_metadata(project_root, updated)
        return UpgradeResult(
            plan=plan,
            applied=(),
            metadata_written=True,
            layout_version_after=layout_version,
            cyclopsctl_version_after=plan.installed_cyclopsctl_version,
        )

    results: list[MigrationApplyResult] = []
    for migration in MIGRATIONS:
        if migration.detect(project_root) is not None:
            try:
                results.append(migration.apply(project_root))
            except Exception as exc:
                if results:
                    partial = (
                        list(existing.applied_migrations) if existing is not None else []
                    )
                    for done in results:
                        if done.migration_id not in partial:
                            partial.append(done.migration_id)
                    try:
                        save_project_metadata(
                            project_root,
                            ProjectMetadata(
                                version=1,
                                layout_version=(
                                    existing.layout_version
                                    if existing is not None
                                    else 1
                                ),
                                cyclopsctl_version=get_package_version(),
                                updated_at=utc_now_iso(),
                                applied_migrations=tuple(partial),
                                _extra=existing_extra,
                            ),
                        )
                    except OSError:
                        pass
                raise ProjectMetadataError(
                    f"Migration {migration.migration_id!r} failed: {exc}"
                ) from exc

    deduped: list[str] = list(existing.applied_migrations) if existing is not None else []
    for result in results:
        if result.migration_id not in deduped:
            deduped.append(result.migration_id)

    installed_version = get_package_version()
    save_project_metadata(
        project_root,
        ProjectMetadata(
            version=1,
            layout_version=CURRENT_LAYOUT_VERSION,
            cyclopsctl_version=installed_version,
            updated_at=utc_now_iso(),
            applied_migrations=tuple(deduped),
            _extra=existing_extra,
        ),
    )
    return UpgradeResult(
        plan=plan,
        applied=tuple(results),
        metadata_written=True,
        layout_version_after=CURRENT_LAYOUT_VERSION,
        cyclopsctl_version_after=installed_version,
    )