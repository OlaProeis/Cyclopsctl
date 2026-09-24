"""Resource caps for the agent's build/test child processes.

The orchestrator cannot see inside the agent, but the bridge spawns the agent
with the orchestrator's environment, and the agent's shell commands inherit
that environment. Well-known build tools honour env knobs for parallelism and
heap size, so setting them here caps ``cargo test``, ``make``, ``node`` and
friends on the whole process tree without touching the target repository.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_MAX_TEST_THREADS = 2
DEFAULT_NODE_MAX_OLD_SPACE_MB = 4096

_RESOURCE_KEYS: tuple[str, ...] = (
    "enabled",
    "max_build_jobs",
    "max_test_threads",
    "node_max_old_space_mb",
    "max_memory_gb",
    "extra_env",
)

# Project markers that indicate a build system able to saturate RAM/CPU.
HEAVY_BUILD_MARKERS: tuple[str, ...] = (
    "Cargo.toml",
    "CMakeLists.txt",
    "Makefile",
    "go.mod",
    "build.gradle",
    "build.gradle.kts",
)


class ResourcesConfigError(ValueError):
    """Invalid ``[resources]`` setting."""


def default_build_jobs() -> int:
    """Half the logical CPUs, at least 1: leaves headroom for the IDE and OS."""
    cpus = os.cpu_count() or 2
    return max(1, cpus // 2)


@dataclass(frozen=True)
class ResourcesConfig:
    """Caps applied to the agent process tree via environment variables."""

    enabled: bool = True
    max_build_jobs: int | None = None  # None -> default_build_jobs()
    max_test_threads: int | None = DEFAULT_MAX_TEST_THREADS
    node_max_old_space_mb: int | None = DEFAULT_NODE_MAX_OLD_SPACE_MB
    # Hard committed-memory ceiling for the whole agent process tree
    # (Windows Job Object). ``None`` = no hard cap (env caps only).
    max_memory_gb: float | None = None
    extra_env: dict[str, str] = field(default_factory=dict)

    @property
    def effective_build_jobs(self) -> int | None:
        if not self.enabled:
            return None
        return self.max_build_jobs if self.max_build_jobs is not None else default_build_jobs()

    @property
    def max_memory_bytes(self) -> int | None:
        if not self.enabled or self.max_memory_gb is None:
            return None
        return int(self.max_memory_gb * 1024**3)


def _parse_positive_int(key: str, raw: Any) -> int | None:
    """``0`` disables the knob; otherwise a positive integer."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ResourcesConfigError(f"resources.{key} must be an integer")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ResourcesConfigError(
            f"resources.{key} must be an integer (got: {raw!r})"
        ) from exc
    if value < 0:
        raise ResourcesConfigError(f"resources.{key} must be >= 0 (0 disables; got: {value})")
    return None if value == 0 else value


def parse_resources_config(
    cli: Mapping[str, Any],
    file_cfg: Mapping[str, Any],
) -> ResourcesConfig:
    """Parse ``[resources]`` with CLI overrides."""
    section_raw = file_cfg.get("resources")
    if section_raw is not None and not isinstance(section_raw, dict):
        raise ResourcesConfigError("resources section must be a TOML table")
    section: Mapping[str, Any] = section_raw or {}
    unknown = sorted(set(section) - set(_RESOURCE_KEYS))
    if unknown:
        raise ResourcesConfigError(
            "unknown resources key(s): " + ", ".join(unknown)
            + "; expected " + ", ".join(_RESOURCE_KEYS)
        )

    def _pick(key: str) -> Any:
        if cli.get(key) is not None:
            return cli[key]
        return section.get(key)

    enabled_raw = _pick("enabled")
    if enabled_raw is None:
        enabled = True
    elif isinstance(enabled_raw, bool):
        enabled = enabled_raw
    else:
        raise ResourcesConfigError("resources.enabled must be a boolean")

    defaults = ResourcesConfig()
    build_jobs_raw = _pick("max_build_jobs")
    max_build_jobs = (
        defaults.max_build_jobs
        if build_jobs_raw is None
        else _parse_positive_int("max_build_jobs", build_jobs_raw)
    )
    test_threads_raw = _pick("max_test_threads")
    max_test_threads = (
        defaults.max_test_threads
        if test_threads_raw is None
        else _parse_positive_int("max_test_threads", test_threads_raw)
    )
    node_raw = _pick("node_max_old_space_mb")
    node_max_old_space_mb = (
        defaults.node_max_old_space_mb
        if node_raw is None
        else _parse_positive_int("node_max_old_space_mb", node_raw)
    )

    memory_raw = _pick("max_memory_gb")
    max_memory_gb = _parse_memory_gb(memory_raw)

    extra_raw = section.get("extra_env", {})
    if not isinstance(extra_raw, dict) or not all(
        isinstance(k, str) and isinstance(v, (str, int, float)) for k, v in extra_raw.items()
    ):
        raise ResourcesConfigError(
            "resources.extra_env must be a table of string keys to string/number values"
        )
    extra_env = {str(k): str(v) for k, v in extra_raw.items()}

    return ResourcesConfig(
        enabled=enabled,
        max_build_jobs=max_build_jobs,
        max_test_threads=max_test_threads,
        node_max_old_space_mb=node_max_old_space_mb,
        max_memory_gb=max_memory_gb,
        extra_env=extra_env,
    )


def _parse_memory_gb(raw: Any) -> float | None:
    """``0``/``None`` disables the hard cap; otherwise a positive number of GB."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ResourcesConfigError("resources.max_memory_gb must be a number")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise ResourcesConfigError(
            f"resources.max_memory_gb must be a number (got: {raw!r})"
        ) from exc
    if value < 0:
        raise ResourcesConfigError(f"resources.max_memory_gb must be >= 0 (got: {value})")
    if value == 0:
        return None
    if value < 0.5:
        raise ResourcesConfigError(
            f"resources.max_memory_gb must be at least 0.5 GB (got: {value})"
        )
    return value


def resource_env(config: ResourcesConfig) -> dict[str, str]:
    """Environment variables that implement ``config`` for common toolchains."""
    if not config.enabled:
        return dict(config.extra_env)
    env: dict[str, str] = {}
    jobs = config.effective_build_jobs
    if jobs is not None:
        env["CARGO_BUILD_JOBS"] = str(jobs)
        env["MAKEFLAGS"] = f"-j{jobs}"
        env["CMAKE_BUILD_PARALLEL_LEVEL"] = str(jobs)
        env["GOFLAGS"] = f"-p={jobs}"
        env["CYCLOPSCTL_MAX_BUILD_JOBS"] = str(jobs)
    if config.max_test_threads is not None:
        env["RUST_TEST_THREADS"] = str(config.max_test_threads)
        env["PYTEST_XDIST_AUTO_NUM_WORKERS"] = str(config.max_test_threads)
        env["CYCLOPSCTL_MAX_TEST_THREADS"] = str(config.max_test_threads)
    if config.node_max_old_space_mb is not None:
        env["NODE_OPTIONS"] = f"--max-old-space-size={config.node_max_old_space_mb}"
    env.update(config.extra_env)
    return env


def apply_resource_env(
    config: ResourcesConfig,
    environ: MutableMapping[str, str] | None = None,
) -> dict[str, str]:
    """Apply ``resource_env`` to ``environ`` (default ``os.environ``).

    Existing values win: an operator who already exported ``CARGO_BUILD_JOBS``
    keeps their setting. ``NODE_OPTIONS`` is appended to rather than replaced.
    Returns the variables that were actually set or changed.
    """
    target = os.environ if environ is None else environ
    applied: dict[str, str] = {}
    for key, value in resource_env(config).items():
        current = target.get(key)
        if key == "NODE_OPTIONS" and current and "--max-old-space-size" not in current:
            merged = f"{current} {value}"
            target[key] = merged
            applied[key] = merged
            continue
        if current is not None and current.strip():
            continue
        target[key] = value
        applied[key] = value
    return applied


def format_resource_summary(config: ResourcesConfig) -> str:
    """One-line human summary for logs and the launch overview."""
    if not config.enabled:
        return "off"
    parts = [f"build jobs {config.effective_build_jobs}"]
    parts.append(
        "test threads "
        + ("unlimited" if config.max_test_threads is None else str(config.max_test_threads))
    )
    parts.append(
        "node heap "
        + (
            "default"
            if config.node_max_old_space_mb is None
            else f"{config.node_max_old_space_mb} MB"
        )
    )
    if config.max_memory_gb is not None:
        parts.append(f"hard memory cap {config.max_memory_gb:g} GB (Windows job object)")
    return " / ".join(parts)


def render_resource_lines(config: ResourcesConfig) -> list[str]:
    """Markdown bullets for the handover budget block."""
    if not config.enabled:
        return []
    lines: list[str] = []
    jobs = config.effective_build_jobs
    if jobs is not None:
        lines.append(
            f"- Parallel build jobs are capped at **{jobs}** "
            f"(`CARGO_BUILD_JOBS`, `MAKEFLAGS`, `CMAKE_BUILD_PARALLEL_LEVEL`, `GOFLAGS`). "
            "Do not pass `-j`/`--jobs` above this."
        )
    if config.max_test_threads is not None:
        lines.append(
            f"- Test parallelism is capped at **{config.max_test_threads}** threads "
            f"(`RUST_TEST_THREADS`, `PYTEST_XDIST_AUTO_NUM_WORKERS`). "
            "Do not override with `--test-threads` / `-n auto`."
        )
    if config.node_max_old_space_mb is not None:
        lines.append(
            f"- Node heap is capped at **{config.node_max_old_space_mb} MB** (`NODE_OPTIONS`)."
        )
    if config.max_memory_gb is not None:
        lines.append(
            f"- The whole process tree is hard-capped at **{config.max_memory_gb:g} GB** of "
            "committed memory; commands that exceed it are killed. Keep builds and tests "
            "under this ceiling."
        )
    for key, value in config.extra_env.items():
        lines.append(f"- `{key}={value}` is set for every command.")
    return lines


def detect_heavy_build_markers(project_root: Path) -> list[str]:
    """Return heavy-build marker files present at the project root."""
    return [name for name in HEAVY_BUILD_MARKERS if (project_root / name).is_file()]
