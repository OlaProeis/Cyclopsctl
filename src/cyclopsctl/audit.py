"""Read-only project audit helpers (source file walking for factory phases)."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import shutil
import signal
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from cyclopsctl.config import AuditConfig
from cyclopsctl.subprocess_util import run_bytes
from cyclopsctl.state import write_atomic

logger = logging.getLogger(__name__)

_SKIP_DIR_NAMES = frozenset(
    {
        ".git",
        ".cyclopsctl",
        ".cursor",
        "node_modules",
        "dist",
        "build",
        "target",
        "vendor",
        ".venv",
        "venv",
        "__pycache__",
        ".next",
        "coverage",
    }
)

_SKIP_FILE_NAMES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "Cargo.lock",
        "poetry.lock",
        "go.sum",
    }
)


def _should_skip_file_name(name: str) -> bool:
    if name in _SKIP_FILE_NAMES:
        return True
    if name == ".env" or name.startswith(".env."):
        return True
    if name.endswith(".min.js"):
        return True
    if name.endswith(".pem") or name.endswith(".key"):
        return True
    return False


def _is_utf8_text(file_path: str) -> bool:
    try:
        with open(file_path, "rb") as fh:
            fh.read().decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def walk_source_files(root: Path, *, max_file_bytes: int) -> Iterator[str]:
    """Yield POSIX-relative paths of walkable UTF-8 source files under root."""
    root = root.resolve()
    for dir_path, dirnames, filenames in os.walk(root, followlinks=False):
        if os.path.islink(dir_path):
            dirnames.clear()
            continue

        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIR_NAMES]

        for child_name in list(dirnames):
            child_path = os.path.join(dir_path, child_name)
            if os.path.islink(child_path):
                dirnames.remove(child_name)

        for name in filenames:
            if _should_skip_file_name(name):
                continue
            file_path = os.path.join(dir_path, name)
            if os.path.islink(file_path):
                continue
            try:
                if os.path.getsize(file_path) > max_file_bytes:
                    continue
            except OSError:
                continue
            if not _is_utf8_text(file_path):
                continue
            yield Path(file_path).relative_to(root).as_posix()


_PATH_KEYWORDS = ("auth", "login", "session", "crypto", "token", "secret")

_CONTENT_NEEDLES = (
    "execute(",
    "subprocess",
    "pickle",
    "yaml.load",
    "eval(",
    "innerHTML",
    "shell=True",
    "SELECT ",
    "os.system",
    "child_process",
)

_CONTENT_READ_BYTES = 32768
_NOT_REVIEWED_SAMPLE_LIMIT = 50


@dataclass
class AuditPlan:
    """Ranked review slices plus files left outside the slice cap."""

    slices: list[list[str]]
    not_reviewed: int
    not_reviewed_sample: list[str]


def _path_keyword_score(rel_posix: str) -> int:
    lowered = rel_posix.lower()
    return sum(1 for keyword in _PATH_KEYWORDS if keyword in lowered)


def _content_keyword_score(root: Path, rel_posix: str) -> int:
    file_path = root / PurePosixPath(rel_posix)
    with open(file_path, "rb") as handle:
        text = handle.read(_CONTENT_READ_BYTES).decode("utf-8", errors="ignore")
    return sum(1 for needle in _CONTENT_NEEDLES if needle in text)


def _score_file(root: Path, rel_posix: str) -> int:
    return _path_keyword_score(rel_posix) + _content_keyword_score(root, rel_posix)


def _pack_slices(
    chosen: list[str],
    scores: dict[str, int],
    *,
    files_per_slice: int,
) -> list[list[str]]:
    """Group ``chosen`` by parent directory and pack slices without splitting a fit."""
    grouped: dict[str, list[str]] = defaultdict(list)
    for rel_posix in chosen:
        parent = PurePosixPath(rel_posix).parent.as_posix()
        grouped[parent].append(rel_posix)

    def _directory_rank(item: tuple[str, list[str]]) -> tuple[int, str]:
        parent, members = item
        best = max(scores[path] for path in members)
        return (-best, parent)

    ordered_groups = sorted(grouped.items(), key=_directory_rank)
    slices: list[list[str]] = []
    current: list[str] = []

    def _flush() -> None:
        if current:
            slices.append(list(current))
            current.clear()

    for _parent, members in ordered_groups:
        if len(members) <= files_per_slice:
            if current and len(current) + len(members) > files_per_slice:
                _flush()
            current.extend(members)
            if len(current) == files_per_slice:
                _flush()
            continue

        index = 0
        while index < len(members):
            room = files_per_slice - len(current)
            if room == 0:
                _flush()
                room = files_per_slice
            take = min(room, len(members) - index)
            current.extend(members[index : index + take])
            index += take
            if len(current) == files_per_slice:
                _flush()

    _flush()
    slices.sort(key=lambda batch: max(scores[path] for path in batch), reverse=True)
    return slices


def rank_and_slice(
    files: list[str],
    root: Path,
    *,
    max_slices: int,
    files_per_slice: int,
) -> AuditPlan:
    """Score ``files``, pack parent directories into slices, and cap the plan."""
    if max_slices < 1 or files_per_slice < 1:
        sample = list(files[:_NOT_REVIEWED_SAMPLE_LIMIT])
        return AuditPlan(
            slices=[],
            not_reviewed=len(files),
            not_reviewed_sample=sample,
        )

    scores = {rel_posix: _score_file(root, rel_posix) for rel_posix in files}
    ranked = sorted(files, key=lambda rel_posix: (-scores[rel_posix], rel_posix))
    cutoff = max_slices * files_per_slice
    chosen = ranked[:cutoff]
    not_reviewed_paths = list(ranked[cutoff:])

    slices = _pack_slices(chosen, scores, files_per_slice=files_per_slice)
    if len(slices) > max_slices:
        for dropped in slices[max_slices:]:
            not_reviewed_paths.extend(dropped)
        slices = slices[:max_slices]
        not_reviewed_paths.sort(key=lambda rel_posix: (-scores[rel_posix], rel_posix))

    return AuditPlan(
        slices=slices,
        not_reviewed=len(not_reviewed_paths),
        not_reviewed_sample=not_reviewed_paths[:_NOT_REVIEWED_SAMPLE_LIMIT],
    )


def write_plan(
    plan_path: Path,
    plan: AuditPlan,
    models: dict,
    scanner_names: list[str],
) -> None:
    """Write ``plan.json`` via a temp file and atomic replace."""
    payload = {
        "slices": plan.slices,
        "not_reviewed": plan.not_reviewed,
        "not_reviewed_sample": plan.not_reviewed_sample,
        "models": models,
        "scanner_names": scanner_names,
    }
    write_atomic(plan_path, json.dumps(payload, indent=2) + "\n")


def _resolved_audit_models(config: AuditConfig) -> dict[str, str]:
    """Model ids written into the plan. Blank config selects the built-in defaults."""
    from cyclopsctl.config import DEFAULT_MODEL
    from cyclopsctl.models import GROK_MODEL_ID

    worker = str(config.worker_model or "").strip() or DEFAULT_MODEL
    merge = str(config.merge_model or "").strip() or GROK_MODEL_ID
    return {"worker": worker, "merge": merge}


def _scanner_availability() -> dict[str, bool]:
    return {
        name: is_binary_on_path(name) for name in ("trivy", "osv-scanner", "gitleaks")
    }


def _print_plan_summary(
    plan: AuditPlan,
    models: dict[str, str],
    scanners: dict[str, bool],
) -> None:
    file_count = sum(len(batch) for batch in plan.slices)
    scanner_text = " ".join(
        f"{name}={'yes' if present else 'no'}" for name, present in scanners.items()
    )
    print(f"slices: {len(plan.slices)}")
    print(f"files: {file_count}")
    print(f"models: worker={models.get('worker', '')} merge={models.get('merge', '')}")
    print(f"scanners: {scanner_text}")


def _load_audit_config_for_args(args: object) -> tuple[Path, AuditConfig]:
    from cyclopsctl.config import (
        discover_config_path,
        load_effective_config,
        parse_audit_config,
        resolve_project_root,
    )

    project_root = resolve_project_root(getattr(args, "project_root", None))
    config_path = discover_config_path(None, project_root)
    file_cfg = load_effective_config(config_path, profile=None)
    audit_config = parse_audit_config({}, file_cfg)
    max_slices = getattr(args, "max_slices", None)
    if max_slices is not None:
        audit_config = replace(audit_config, max_slices=max_slices)
    return project_root, audit_config


def print_plan(args: object) -> None:
    """Print slice count, file count, model names, and scanner binaries on PATH."""
    from cyclopsctl.config import ConfigError

    try:
        project_root, audit_config = _load_audit_config_for_args(args)
        audit_config.validate()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return

    files = list(
        walk_source_files(project_root, max_file_bytes=audit_config.max_file_bytes)
    )
    plan = rank_and_slice(
        files,
        project_root,
        max_slices=audit_config.max_slices,
        files_per_slice=audit_config.files_per_slice,
    )
    _print_plan_summary(plan, _resolved_audit_models(audit_config), _scanner_availability())


_SCANNER_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "SystemRoot",
    "TEMP",
    "TMP",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)


@dataclass
class ScannerFinding:
    """Normalized row from an external security scanner."""

    source: str
    kind: str
    id: str | None
    rule_id: str | None
    pkg: str | None
    version: str | None
    severity: str | None
    file: str | None
    line: int | None
    title: str | None


@dataclass
class ScannerResult:
    """Summary of one scanner invocation."""

    name: str
    status: str
    finding_count: int


def _build_scanner_env() -> dict[str, str]:
    """Minimal environment for scanner subprocesses (allowlist only)."""
    env: dict[str, str] = {}
    for key in _SCANNER_ENV_ALLOWLIST:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "Never"
    return env


def is_binary_on_path(name: str) -> bool:
    """Return whether ``name`` resolves on the current PATH."""
    return shutil.which(name) is not None


def _default_scanner_run_fn(
    cmd: list[str],
    *,
    timeout: int,
    cwd: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[bytes]:
    return run_bytes(
        cmd,
        cwd=str(cwd),
        env=env,
        timeout=timeout,
    )


def _scanner_run_outcome(
    result: subprocess.CompletedProcess[bytes] | tuple[bytes | None, int | None],
) -> tuple[bytes | None, int | None, str]:
    if isinstance(result, tuple):
        stdout_bytes, returncode = result
    else:
        stdout_bytes = result.stdout
        returncode = result.returncode
    status = "ok" if returncode == 0 else "error"
    return stdout_bytes, returncode, status


def _to_rel(path_str: str, root: Path) -> str | None:
    """Resolve ``path_str`` and return a POSIX path relative to ``root``, or None."""
    root_resolved = root.resolve()
    try:
        candidate = Path(path_str)
        resolved = candidate.resolve() if candidate.is_absolute() else (root_resolved / path_str).resolve()
    except (OSError, ValueError):
        return None
    try:
        return resolved.relative_to(root_resolved).as_posix()
    except ValueError:
        return None


def _parse_trivy_json(
    payload: object,
    *,
    root: Path,
) -> list[ScannerFinding]:
    if not isinstance(payload, dict):
        return []
    results = payload.get("Results")
    if not isinstance(results, list):
        return []
    findings: list[ScannerFinding] = []
    for result_item in results:
        if not isinstance(result_item, dict):
            continue
        target = result_item.get("Target")
        target_str = target if isinstance(target, str) else ""

        vulnerabilities = result_item.get("Vulnerabilities")
        if isinstance(vulnerabilities, list):
            for vuln in vulnerabilities:
                if not isinstance(vuln, dict):
                    continue
                rel_file = _to_rel(target_str, root)
                if rel_file is None:
                    continue
                vuln_id = vuln.get("VulnerabilityID")
                pkg = vuln.get("PkgName")
                version = vuln.get("InstalledVersion")
                severity_raw = vuln.get("Severity")
                severity = (
                    severity_raw.lower()
                    if isinstance(severity_raw, str)
                    else None
                )
                findings.append(
                    ScannerFinding(
                        source="trivy",
                        kind="vulnerability",
                        id=vuln_id if isinstance(vuln_id, str) else None,
                        rule_id=None,
                        pkg=pkg if isinstance(pkg, str) else None,
                        version=version if isinstance(version, str) else None,
                        severity=severity,
                        file=rel_file,
                        line=None,
                        title=None,
                    )
                )

        secrets = result_item.get("Secrets")
        if isinstance(secrets, list):
            for secret in secrets:
                if not isinstance(secret, dict):
                    continue
                rel_file = _to_rel(target_str, root)
                if rel_file is None:
                    continue
                rule_id = secret.get("RuleID")
                start_line = secret.get("StartLine")
                line = start_line if isinstance(start_line, int) else None
                findings.append(
                    ScannerFinding(
                        source="trivy",
                        kind="secret",
                        id=None,
                        rule_id=rule_id if isinstance(rule_id, str) else None,
                        pkg=None,
                        version=None,
                        severity=None,
                        file=rel_file,
                        line=line,
                        title=None,
                    )
                )

        misconfigs = result_item.get("Misconfigurations")
        if isinstance(misconfigs, list):
            for misconfig in misconfigs:
                if not isinstance(misconfig, dict):
                    continue
                rel_file = _to_rel(target_str, root)
                if rel_file is None:
                    continue
                check_id = misconfig.get("ID")
                severity_raw = misconfig.get("Severity")
                severity = (
                    severity_raw.lower()
                    if isinstance(severity_raw, str)
                    else None
                )
                title_raw = misconfig.get("Title")
                title = title_raw[:200] if isinstance(title_raw, str) else None
                findings.append(
                    ScannerFinding(
                        source="trivy",
                        kind="misconfig",
                        id=check_id if isinstance(check_id, str) else None,
                        rule_id=None,
                        pkg=None,
                        version=None,
                        severity=severity,
                        file=rel_file,
                        line=None,
                        title=title,
                    )
                )
    return findings


def run_trivy(
    root: Path,
    skipped_dirs: list[str],
    *,
    timeout: int,
    run_fn=None,
) -> tuple[list[ScannerFinding], str]:
    """Run Trivy filesystem scan and return normalized findings."""
    argv: list[str] = [
        "trivy",
        "fs",
        "--quiet",
        "--no-progress",
        "--skip-version-check",
        "--scanners",
        "vuln,secret,misconfig",
        "--severity",
        "HIGH,CRITICAL",
        "--format",
        "json",
    ]
    for directory in skipped_dirs:
        argv.extend(["--skip-dirs", directory])
    argv.append(".")

    stdout, returncode, status = run_scanner(
        argv,
        timeout=timeout,
        scanner_name="trivy",
        cwd=root,
        run_fn=run_fn,
    )
    if status == "timeout" or returncode != 0:
        return [], status
    if stdout is None:
        return [], status
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [], "error"
    return _parse_trivy_json(payload, root=root), "ran"


# CVSS v3.0/v3.1 base-metric weights (FIRST CVSS v3.1 specification).
_CVSS31_AV = {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}
_CVSS31_AC = {"L": 0.77, "H": 0.44}
_CVSS31_UI = {"N": 0.85, "R": 0.62}
_CVSS31_CIA = {"H": 0.56, "L": 0.22, "N": 0.0}
_CVSS31_PR = {
    "U": {"N": 0.85, "L": 0.62, "H": 0.27},
    "C": {"N": 0.85, "L": 0.68, "H": 0.5},
}
_CVSS31_REQUIRED = ("AV", "AC", "PR", "UI", "S", "C", "I", "A")
_OSV_ARGV = ["osv-scanner", "scan", "--format", "json", "-r", "."]
_OSV_LABEL_SEVERITIES = frozenset({"HIGH", "CRITICAL"})


def _cvss31_roundup(value: float) -> float:
    """Round up to one decimal per the CVSS v3.1 Roundup function."""
    scaled = int(round(value * 100000))
    if scaled % 10000 == 0:
        return scaled / 100000.0
    return (math.floor(scaled / 10000) + 1) / 10.0


def compute_cvss31_base_score(vector: str) -> float | None:
    """Return the CVSS v3.0/v3.1 base score, or None when the vector is unusable."""
    if not isinstance(vector, str):
        return None
    if vector.startswith("CVSS:3.0/"):
        body = vector[len("CVSS:3.0/") :]
    elif vector.startswith("CVSS:3.1/"):
        body = vector[len("CVSS:3.1/") :]
    else:
        return None
    metrics: dict[str, str] = {}
    try:
        for part in body.split("/"):
            if not part or ":" not in part:
                return None
            key, raw_value = part.split(":", 1)
            if key in metrics or not key or not raw_value:
                return None
            metrics[key] = raw_value
        for key in _CVSS31_REQUIRED:
            if key not in metrics:
                return None
        scope = metrics["S"]
        if scope not in _CVSS31_PR:
            return None
        av = _CVSS31_AV[metrics["AV"]]
        ac = _CVSS31_AC[metrics["AC"]]
        pr = _CVSS31_PR[scope][metrics["PR"]]
        ui = _CVSS31_UI[metrics["UI"]]
        c = _CVSS31_CIA[metrics["C"]]
        i = _CVSS31_CIA[metrics["I"]]
        a = _CVSS31_CIA[metrics["A"]]
        iss = 1.0 - ((1.0 - c) * (1.0 - i) * (1.0 - a))
        if scope == "U":
            impact = 6.42 * iss
        else:
            impact = 7.52 * (iss - 0.029) - 3.25 * pow(iss - 0.02, 15)
        exploitability = 8.22 * av * ac * pr * ui
        if impact <= 0:
            return 0.0
        if scope == "U":
            raw = min(impact + exploitability, 10.0)
        else:
            raw = min(1.08 * (impact + exploitability), 10.0)
        return _cvss31_roundup(raw)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _osv_severity_numbers(vuln: dict) -> list[float]:
    numbers: list[float] = []
    severities = vuln.get("severity")
    if not isinstance(severities, list):
        return numbers
    for entry in severities:
        if not isinstance(entry, dict):
            continue
        score = entry.get("score")
        if not isinstance(score, str):
            continue
        if score.startswith("CVSS:3.0/") or score.startswith("CVSS:3.1/"):
            computed = compute_cvss31_base_score(score)
            if computed is not None:
                numbers.append(computed)
            continue
        try:
            numbers.append(float(score))
        except ValueError:
            continue
    return numbers


def _osv_labeled_high(vuln: dict) -> bool:
    for key in ("database_specific", "ecosystem_specific"):
        block = vuln.get(key)
        if not isinstance(block, dict):
            continue
        severity = block.get("severity")
        if isinstance(severity, str) and severity.upper() in _OSV_LABEL_SEVERITIES:
            return True
    return False


def _osv_keep_and_label(vuln: dict) -> str | None:
    numbers = _osv_severity_numbers(vuln)
    meets_numeric = any(value >= 7.0 for value in numbers)
    if not meets_numeric and not _osv_labeled_high(vuln):
        return None
    peak = max(numbers) if numbers else 0.0
    return "critical" if peak >= 9.0 else "high"


def _parse_osv_json(payload: object, *, root: Path) -> list[ScannerFinding] | None:
    if not isinstance(payload, dict) or "results" not in payload:
        return None
    results = payload.get("results")
    if not isinstance(results, list):
        return None
    findings: list[ScannerFinding] = []
    for result_item in results:
        if not isinstance(result_item, dict):
            continue
        source = result_item.get("source")
        source_path = ""
        if isinstance(source, dict):
            path_value = source.get("path")
            if isinstance(path_value, str):
                source_path = path_value
        rel_file = _to_rel(source_path, root) if source_path else None
        packages = result_item.get("packages")
        if not isinstance(packages, list):
            continue
        for package_entry in packages:
            if not isinstance(package_entry, dict):
                continue
            package_info = package_entry.get("package")
            pkg_name = None
            pkg_version = None
            if isinstance(package_info, dict):
                name = package_info.get("name")
                version = package_info.get("version")
                pkg_name = name if isinstance(name, str) else None
                pkg_version = version if isinstance(version, str) else None
            vulnerabilities = package_entry.get("vulnerabilities")
            if not isinstance(vulnerabilities, list):
                continue
            for vuln in vulnerabilities:
                if not isinstance(vuln, dict):
                    continue
                label = _osv_keep_and_label(vuln)
                if label is None:
                    continue
                vuln_id = vuln.get("id")
                findings.append(
                    ScannerFinding(
                        source="osv-scanner",
                        kind="vulnerability",
                        id=vuln_id if isinstance(vuln_id, str) else None,
                        rule_id=None,
                        pkg=pkg_name,
                        version=pkg_version,
                        severity=label,
                        file=rel_file,
                        line=None,
                        title=None,
                    )
                )
    return findings


_GITLEAKS_ARGV = [
    "gitleaks",
    "dir",
    ".",
    "--no-banner",
    "--redact",
    "--exit-code",
    "0",
    "--report-format",
    "json",
    "--report-path",
    "-",
]


def _gitleaks_finding_rows(payload: object) -> list[object] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        findings = payload.get("findings")
        if isinstance(findings, list):
            return findings
    return None


def _parse_gitleaks_json(payload: object, *, root: Path) -> list[ScannerFinding] | None:
    rows = _gitleaks_finding_rows(payload)
    if rows is None:
        return None
    findings: list[ScannerFinding] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        file_raw = item.get("File")
        if not isinstance(file_raw, str):
            continue
        rel_file = _to_rel(file_raw, root)
        if rel_file is None:
            continue
        rule_id_raw = item.get("RuleID")
        rule_id = rule_id_raw if isinstance(rule_id_raw, str) else None
        start_line = item.get("StartLine")
        line = start_line if isinstance(start_line, int) else None
        findings.append(
            ScannerFinding(
                source="gitleaks",
                kind="secret",
                id=None,
                rule_id=rule_id,
                pkg=None,
                version=None,
                severity=None,
                file=rel_file,
                line=line,
                title=None,
            )
        )
    return findings


def run_gitleaks(
    root: Path,
    *,
    timeout: int,
    run_fn=None,
) -> tuple[list[ScannerFinding], str]:
    """Run gitleaks directory scan and return normalized secret findings."""
    stdout, returncode, status = run_scanner(
        list(_GITLEAKS_ARGV),
        timeout=timeout,
        scanner_name="gitleaks",
        cwd=root,
        run_fn=run_fn,
    )
    if status == "timeout" or returncode != 0:
        return [], status
    if stdout is None:
        return [], status
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [], "error"
    findings = _parse_gitleaks_json(payload, root=root)
    if findings is None:
        return [], "error"
    return findings, "ran"


def _choose_scanners(no_scanners: bool) -> list[str]:
    """Select external scanners based on PATH and the no-scanners flag."""
    if no_scanners:
        return []
    if is_binary_on_path("trivy"):
        return ["trivy"]
    chosen: list[str] = []
    for name in ("osv-scanner", "gitleaks"):
        if is_binary_on_path(name):
            chosen.append(name)
    return chosen


_PACKAGE_ROOT = Path(__file__).resolve().parent
_AUDIT_WORKER_PROMPT_TEMPLATE = _PACKAGE_ROOT / "templates" / "audit-worker-prompt.md"
_AUDIT_MERGE_PROMPT_TEMPLATE = _PACKAGE_ROOT / "templates" / "audit-merge-prompt.md"
_AUDIT_WORKER_TOOLS = ("read", "grep", "glob", "ls")
_MERGE_FINDING_FIELDS = ("id", "file", "line", "quote", "severity", "category", "why", "verify")


@dataclass
class WorkerResult:
    """Raw reply from one audit worker agent slice."""

    slice_index: int
    reply: str | None
    failed: bool
    model: str


def _render_audit_worker_prompt(file_paths: list[str]) -> str:
    template = _AUDIT_WORKER_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    files_block = "\n".join(f"- {path}" for path in file_paths)
    return template.replace("{{ files }}", files_block)


def _default_audit_agent_factory(
    *,
    model: str,
    cwd: str,
    tools: list[str] | None = None,
    setting_sources: list[str] | None = None,
) -> object:
    from cursor_sdk import ModelSelection

    from cyclopsctl.runner import create_local_agent

    project_root = Path(cwd)
    selection = ModelSelection(id=model)
    if setting_sources is not None:
        from cyclopsctl.sdk_bridge import create_local_agent as create_with_setting_sources

        return create_with_setting_sources(
            model=selection,
            project_root=project_root,
            tools=tools,
            setting_sources=setting_sources,
        )
    return create_local_agent(
        model=selection,
        project_root=project_root,
        tools=tools,
    )


def _resolve_audit_worker_model(
    config: object,
    *,
    models_list: list[str] | None,
) -> str:
    from cyclopsctl.config import DEFAULT_MODEL, ConfigError

    raw = str(getattr(config, "worker_model", "") or "")
    if not raw.strip():
        return DEFAULT_MODEL
    worker_model = raw.strip()
    if models_list is None:
        from cursor_sdk import Cursor

        listed = [model.id for model in Cursor.models.list()]
    else:
        listed = models_list
    if worker_model not in listed:
        raise ConfigError(f"unknown audit worker model: {worker_model!r}")
    return worker_model


def _run_audit_worker_agent(
    agent: object,
    prompt: str,
    *,
    timeout_seconds: int,
    phase: str = "audit-worker",
) -> str:
    from cyclopsctl.agent_reply import joined_assistant_text
    from cyclopsctl.runner import RunBudget, send_and_wait
    from cyclopsctl.sdk_bridge import ensure_bridge_timeout_covers

    ensure_bridge_timeout_covers(float(timeout_seconds))
    budget = RunBudget(
        phase=phase,
        deadline_seconds=float(timeout_seconds),
        idle_seconds=None,
    )
    captured_run: dict[str, object] = {}

    def _capturing_send(agent_obj: object, prompt_text: str) -> object:
        send = getattr(agent_obj, "send")
        run = send(prompt_text)
        captured_run["run"] = run
        return run

    result = send_and_wait(
        agent,
        prompt,
        phase=phase,
        budget=budget,
        send_fn=_capturing_send,
    )
    reply = joined_assistant_text(captured_run.get("run")).strip()
    if not reply:
        reply = (result.result or "").strip()
    return reply


def run_workers(
    slices: list[list[str]],
    root: Path,
    config: object,
    *,
    agent_factory: object | None = None,
    models_list: list[str] | None = None,
) -> list[WorkerResult]:
    """Run one local audit worker per slice, sequentially; return raw replies."""
    worker_model = _resolve_audit_worker_model(config, models_list=models_list)
    factory = agent_factory if agent_factory is not None else _default_audit_agent_factory
    timeout_seconds = int(getattr(config, "worker_timeout_seconds", 900))
    tools = list(_AUDIT_WORKER_TOOLS)
    setting_sources: list[str] = []
    results: list[WorkerResult] = []

    for slice_index, file_paths in enumerate(slices):
        prompt = _render_audit_worker_prompt(file_paths)
        agent: object | None = None
        try:
            agent = factory(
                model=worker_model,
                cwd=str(root),
                tools=tools,
                setting_sources=setting_sources,
            )
            reply = _run_audit_worker_agent(
                agent,
                prompt,
                timeout_seconds=timeout_seconds,
            )
        except Exception:
            results.append(
                WorkerResult(
                    slice_index=slice_index,
                    reply=None,
                    failed=True,
                    model=worker_model,
                )
            )
        else:
            results.append(
                WorkerResult(
                    slice_index=slice_index,
                    reply=reply,
                    failed=False,
                    model=worker_model,
                )
            )
        finally:
            if agent is not None:
                close = getattr(agent, "close", None)
                if callable(close):
                    close()

    return results


def run_osv(
    root: Path,
    *,
    timeout: int,
    run_fn=None,
) -> tuple[list[ScannerFinding], str]:
    """Run osv-scanner and keep high/critical vulnerability rows."""
    stdout, returncode, status = run_scanner(
        list(_OSV_ARGV),
        timeout=timeout,
        scanner_name="osv-scanner",
        cwd=root,
        run_fn=run_fn,
    )
    if status == "timeout":
        return [], status
    if returncode not in (0, 1) or stdout is None:
        return [], "error"
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [], "error"
    findings = _parse_osv_json(payload, root=root)
    if findings is None:
        return [], "error"
    return findings, "ran"


def run_scanner(
    cmd: list[str],
    *,
    timeout: int,
    scanner_name: str,
    cwd: Path,
    run_fn=None,
) -> tuple[bytes | None, int | None, str]:
    """Run a scanner command and return stdout, exit code, and status string."""
    del scanner_name
    if run_fn is None:
        run_fn = _default_scanner_run_fn
    env = _build_scanner_env()
    try:
        result = run_fn(cmd, timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired:
        return None, None, "timeout"
    return _scanner_run_outcome(result)


def _audit_text_lines(raw: str) -> list[str]:
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    return [line.rstrip() for line in normalized.split("\n")]


def find_quote(
    text: str,
    quote: str,
    *,
    max_lines: int,
    reported_line: int | None = None,
) -> int | None:
    """Locate a full-line consecutive quote in ``text``; return 1-based start line."""
    quote_normalized = quote.replace("\r\n", "\n").replace("\r", "\n")
    if quote_normalized == "":
        return None

    text_lines = _audit_text_lines(text)
    quote_lines = _audit_text_lines(quote)

    if len(quote_lines) == 0 or len(quote_lines) > max_lines:
        return None

    quote_len = len(quote_lines)
    matches: list[int] = []
    last_start = len(text_lines) - quote_len
    for start in range(last_start + 1):
        if all(
            text_lines[start + offset] == quote_lines[offset] for offset in range(quote_len)
        ):
            matches.append(start + 1)

    if not matches:
        return None

    if reported_line is None:
        return matches[0]

    return min(matches, key=lambda line: (abs(line - reported_line), line))


_FINDING_LEVELS = frozenset({"high", "medium", "low"})
_FINDING_CATEGORIES = frozenset(
    {
        "injection",
        "auth",
        "deserialization",
        "path-traversal",
        "command-execution",
        "hardcoded-secret",
        "xss",
    }
)
_SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2}
_REDACTED_QUOTE = "[redacted]"


@dataclass
class AgentFinding:
    """One validated worker finding after quote checks, redaction, and dedup."""

    id: str
    slice_index: int
    file: str
    line: int
    quote: str
    severity: str
    category: str
    confidence: str
    why: str
    verify: str
    title: str


@dataclass
class DiscardedFinding:
    """A worker row rejected before it becomes an :class:`AgentFinding`."""

    reason: str
    slice_index: int
    raw: dict


def _discard_worker_row(reason: str, slice_index: int, item: object) -> DiscardedFinding:
    if isinstance(item, dict):
        raw = dict(item)
        if raw.get("category") == "hardcoded-secret" and isinstance(raw.get("quote"), str):
            raw["quote"] = _REDACTED_QUOTE
    else:
        raw = {}
    return DiscardedFinding(reason=reason, slice_index=slice_index, raw=raw)


def _schema_reject_reason(item: object) -> str | None:
    if not isinstance(item, dict):
        return "schema"
    title = item.get("title")
    severity = item.get("severity")
    category = item.get("category")
    file_value = item.get("file")
    line = item.get("line")
    quote = item.get("quote")
    confidence = item.get("confidence")
    why = item.get("why")
    verify = item.get("verify")
    if (
        not isinstance(title, str)
        or severity not in _FINDING_LEVELS
        or category not in _FINDING_CATEGORIES
        or not isinstance(file_value, str)
        or isinstance(line, bool)
        or not isinstance(line, int)
        or not isinstance(quote, str)
        or confidence not in _FINDING_LEVELS
        or not isinstance(why, str)
        or not isinstance(verify, str)
    ):
        return "schema"
    return None


def _path_in_slice(file_value: str, slice_paths: list[str], root: Path) -> str | None:
    """Return the POSIX slice path when ``file_value`` is relative and inside root."""
    if Path(file_value).is_absolute():
        return None
    posix = file_value.replace("\\", "/")
    if posix.startswith("/") or posix.startswith("../") or "/../" in posix or posix == "..":
        return None
    parts = PurePosixPath(posix).parts
    if not parts or ".." in parts:
        return None
    normalized = PurePosixPath(posix).as_posix()
    allowed = {PurePosixPath(path.replace("\\", "/")).as_posix() for path in slice_paths}
    if normalized not in allowed:
        return None
    root_resolved = root.resolve()
    try:
        resolved = (root_resolved / PurePosixPath(normalized)).resolve()
        resolved.relative_to(root_resolved)
    except (OSError, ValueError):
        return None
    return normalized


def validate_worker_findings(
    results: list[WorkerResult],
    slices: list[list[str]],
    root: Path,
    config: AuditConfig,
) -> tuple[list[AgentFinding], list[DiscardedFinding]]:
    """Validate worker JSON into kept findings and discarded rows.

    Missing JSON marks that worker result failed and skips the slice.
    Kept rows are deduplicated on ``(file, quote)`` before redaction, with
    the higher severity winning and the earlier appearance keeping its id.
    """
    from cyclopsctl.tasks.parse_prd import ParsePrdError, extract_json_text

    discarded: list[DiscardedFinding] = []
    pending: list[AgentFinding] = []
    dedup_index: dict[tuple[str, str], int] = {}

    for result in results:
        if result.reply is None or not str(result.reply).strip():
            result.failed = True
            continue
        try:
            payload_text = extract_json_text(result.reply)
            payload = json.loads(payload_text)
        except (ParsePrdError, json.JSONDecodeError, ValueError):
            result.failed = True
            continue
        if not isinstance(payload, dict) or not isinstance(payload.get("findings"), list):
            result.failed = True
            continue

        slice_paths = slices[result.slice_index] if 0 <= result.slice_index < len(slices) else []
        for item in payload["findings"]:
            schema_reason = _schema_reject_reason(item)
            if schema_reason is not None:
                discarded.append(_discard_worker_row(schema_reason, result.slice_index, item))
                continue
            assert isinstance(item, dict)
            file_value = item["file"]
            normalized = _path_in_slice(file_value, slice_paths, root)
            if normalized is None:
                discarded.append(_discard_worker_row("path", result.slice_index, item))
                continue
            file_path = root / PurePosixPath(normalized)
            try:
                text = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                discarded.append(_discard_worker_row("quote", result.slice_index, item))
                continue
            original_quote = item["quote"]
            located = find_quote(
                text,
                original_quote,
                max_lines=config.quote_max_lines,
                reported_line=item["line"],
            )
            if located is None:
                discarded.append(_discard_worker_row("quote", result.slice_index, item))
                continue
            if item["confidence"] == "low":
                discarded.append(_discard_worker_row("confidence", result.slice_index, item))
                continue
            if item["severity"] == "low":
                discarded.append(_discard_worker_row("severity", result.slice_index, item))
                continue

            stored_quote = original_quote
            if item["category"] == "hardcoded-secret":
                stored_quote = _REDACTED_QUOTE
            finding = AgentFinding(
                id="",
                slice_index=result.slice_index,
                file=normalized,
                line=located,
                quote=stored_quote,
                severity=item["severity"],
                category=item["category"],
                confidence=item["confidence"],
                why=item["why"],
                verify=item["verify"],
                title=item["title"],
            )
            key = (normalized, original_quote)
            existing_at = dedup_index.get(key)
            if existing_at is None:
                dedup_index[key] = len(pending)
                pending.append(finding)
                continue
            current = pending[existing_at]
            if _SEVERITY_RANK[finding.severity] > _SEVERITY_RANK[current.severity]:
                finding.id = current.id
                pending[existing_at] = finding

    for index, finding in enumerate(pending, start=1):
        finding.id = f"w{index}"
    return pending, discarded


@dataclass
class MergeResult:
    """Outcome of the audit merge agent."""

    status: str
    final_findings: list[AgentFinding]
    discarded_ids: list[str]


def _listed_audit_model_ids(models_list: list[str] | None) -> list[str]:
    if models_list is not None:
        return list(models_list)
    from cursor_sdk import Cursor

    return [model.id for model in Cursor.models.list()]


def _resolve_audit_merge_model(
    config: AuditConfig,
    *,
    models_list: list[str] | None,
) -> str:
    """Blank merge_model selects Grok 4.7 standard; explicit ids must be listed."""
    from cyclopsctl.config import ConfigError
    from cyclopsctl.models import GROK_MODEL_ID, _GROK_UNAVAILABLE_WARNING

    listed = _listed_audit_model_ids(models_list)
    raw = str(getattr(config, "merge_model", "") or "").strip()
    if not raw:
        if GROK_MODEL_ID not in listed:
            logger.warning(_GROK_UNAVAILABLE_WARNING)
            raise ConfigError(f"unknown audit merge model: {GROK_MODEL_ID!r}")
        return GROK_MODEL_ID
    if raw not in listed:
        raise ConfigError(f"unknown audit merge model: {raw!r}")
    return raw


def _render_audit_merge_prompt(findings: list[AgentFinding]) -> str:
    template = _AUDIT_MERGE_PROMPT_TEMPLATE.read_text(encoding="utf-8")
    payload = [{field: getattr(finding, field) for field in _MERGE_FINDING_FIELDS} for finding in findings]
    rendered = json.dumps(payload, indent=2)
    return template.replace("{{ findings_json }}", rendered)


def _cap_merge_severity(original: str, proposed: object) -> str:
    if not isinstance(proposed, str) or proposed not in _SEVERITY_RANK:
        return original
    if _SEVERITY_RANK[proposed] > _SEVERITY_RANK[original]:
        return original
    return proposed


def _apply_merge_keep(
    findings: list[AgentFinding],
    payload: object,
) -> MergeResult | None:
    if not isinstance(payload, dict) or not isinstance(payload.get("keep"), list):
        return None
    by_id = {finding.id: finding for finding in findings}
    kept_ids: list[str] = []
    seen: set[str] = set()
    for entry in payload["keep"]:
        if not isinstance(entry, dict):
            continue
        finding_id = entry.get("id")
        if not isinstance(finding_id, str) or finding_id in seen:
            continue
        original = by_id.get(finding_id)
        if original is None:
            continue
        seen.add(finding_id)
        why = entry.get("why")
        verify = entry.get("verify")
        quote = original.quote
        if original.category == "hardcoded-secret":
            quote = _REDACTED_QUOTE
        kept_ids.append(finding_id)
        by_id[finding_id] = AgentFinding(
            id=original.id,
            slice_index=original.slice_index,
            file=original.file,
            line=original.line,
            quote=quote,
            severity=_cap_merge_severity(original.severity, entry.get("severity")),
            category=original.category,
            confidence=original.confidence,
            why=why if isinstance(why, str) else original.why,
            verify=verify if isinstance(verify, str) else original.verify,
            title=original.title,
        )
    final = [by_id[finding.id] for finding in findings if finding.id in seen]
    discarded = [finding.id for finding in findings if finding.id not in seen]
    return MergeResult(status="ok", final_findings=final, discarded_ids=discarded)


def run_merge(
    findings: list[AgentFinding],
    root: Path,
    config: AuditConfig,
    *,
    agent_factory=None,
    models_list: list[str] | None = None,
) -> MergeResult:
    """Run one tool-less merge agent and apply its keep list to worker findings."""
    if len(findings) == 0:
        return MergeResult(status="skipped", final_findings=[], discarded_ids=[])

    from cyclopsctl.tasks.parse_prd import extract_json_text

    merge_model = _resolve_audit_merge_model(config, models_list=models_list)
    factory = agent_factory if agent_factory is not None else _default_audit_agent_factory
    prompt = _render_audit_merge_prompt(findings)
    timeout_seconds = int(getattr(config, "merge_timeout_seconds", 600))
    agent: object | None = None
    try:
        agent = factory(
            model=merge_model,
            cwd=str(root),
            tools=[],
            setting_sources=[],
        )
        reply = _run_audit_worker_agent(
            agent,
            prompt,
            timeout_seconds=timeout_seconds,
            phase="audit-merge",
        )
        payload_text = extract_json_text(reply)
        payload = json.loads(payload_text)
    except Exception:
        return MergeResult(status="failed", final_findings=findings, discarded_ids=[])
    finally:
        if agent is not None:
            close = getattr(agent, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.debug("audit merge agent close failed", exc_info=True)

    applied = _apply_merge_keep(findings, payload)
    if applied is None:
        return MergeResult(status="failed", final_findings=findings, discarded_ids=[])
    return applied


_FINDINGS_ROTATE_NAMES = ("findings.json", "report.md", "plan.json")


def _utc_iso8601_z(value: datetime) -> str:
    if value.tzinfo is None:
        utc = value.replace(tzinfo=timezone.utc)
    else:
        utc = value.astimezone(timezone.utc)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_finding_path(path: str | None) -> str | None:
    if path is None:
        return None
    posix = path.replace("\\", "/")
    return PurePosixPath(posix).as_posix()


def _agent_finding_to_json(finding: AgentFinding) -> dict:
    data = asdict(finding)
    data["file"] = _normalize_finding_path(finding.file) or finding.file
    return data


def _scanner_finding_to_json(finding: ScannerFinding) -> dict:
    data = asdict(finding)
    file_value = finding.file
    if isinstance(file_value, str):
        data["file"] = _normalize_finding_path(file_value)
    return data


def _discarded_finding_to_json(finding: DiscardedFinding) -> dict:
    raw = dict(finding.raw)
    file_value = raw.get("file")
    if isinstance(file_value, str):
        raw["file"] = _normalize_finding_path(file_value)
    return {
        "reason": finding.reason,
        "slice_index": finding.slice_index,
        "raw": raw,
    }


def _rotate_audit_previous(output_dir: Path) -> None:
    """Move the prior audit outputs into ``output_dir/previous/``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    previous_dir = output_dir / "previous"
    if previous_dir.exists():
        shutil.rmtree(previous_dir)
    previous_dir.mkdir(parents=True, exist_ok=True)
    for name in _FINDINGS_ROTATE_NAMES:
        source = output_dir / name
        if source.is_file():
            shutil.move(str(source), str(previous_dir / name))


def write_findings(
    output_dir: Path,
    agent_findings: list[AgentFinding],
    scanner_findings: list[ScannerFinding],
    discarded: list[DiscardedFinding],
    merge_result: MergeResult,
    plan: AuditPlan,
    scanner_errors: list[dict],
    models: dict,
    complete: bool,
    start_time: datetime,
) -> Path:
    """Write ``findings.json`` v1, rotating a prior run into ``previous/`` first."""
    findings_path = output_dir / "findings.json"
    if findings_path.is_file():
        _rotate_audit_previous(output_dir)

    files_sent = sum(len(batch) for batch in plan.slices)
    payload = {
        "version": 1,
        "complete": complete,
        "timestamp": _utc_iso8601_z(start_time),
        "models": models,
        "merge": merge_result.status,
        "coverage": {
            "files_sent": files_sent,
            "not_reviewed": plan.not_reviewed,
            "not_reviewed_sample": list(plan.not_reviewed_sample),
        },
        "scanner_errors": scanner_errors,
        "scanner_findings": [_scanner_finding_to_json(item) for item in scanner_findings],
        "agent_findings": [_agent_finding_to_json(item) for item in agent_findings],
        "discarded": [_discarded_finding_to_json(item) for item in discarded],
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = output_dir / "findings.json.tmp"
    tmp_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(findings_path)
    return findings_path


_REPORT_DISCLAIMER = (
    "Agent rows are hypotheses; scanner rows are tool matches; "
    "this command did not confirm either."
)
_MERGE_FAILED_NOTE = (
    "These agent findings were not reviewed by the merge pass."
)


def _scanner_error_line(entry: object) -> str | None:
    if not isinstance(entry, dict):
        return None
    name = entry.get("name") or entry.get("binary") or entry.get("scanner")
    if not isinstance(name, str) or not name:
        return None
    status = entry.get("status")
    if isinstance(status, str) and status:
        return f"- {name}: {status}"
    exit_code = entry.get("exit_code")
    if exit_code is None:
        exit_code = entry.get("exit")
    if isinstance(exit_code, int):
        return f"- {name}: exit {exit_code}"
    return f"- {name}: unknown"


def _scanner_finding_detail(finding: dict) -> str:
    kind = finding.get("kind")
    if kind == "secret":
        rule_id = finding.get("rule_id")
        detail = rule_id if isinstance(rule_id, str) else "—"
    else:
        severity = finding.get("severity")
        detail = severity if isinstance(severity, str) else "—"
    file_path = finding.get("file")
    file_text = file_path if isinstance(file_path, str) else "—"
    line = finding.get("line")
    version = finding.get("version")
    if isinstance(line, int):
        loc = str(line)
    elif isinstance(version, str) and version:
        loc = version
    else:
        loc = "—"
    source = finding.get("source")
    source_text = source if isinstance(source, str) else "—"
    kind_text = kind if isinstance(kind, str) else "—"
    return f"- {source_text} ({kind_text}) {detail} {file_text} {loc}"


def _render_report_markdown(data: dict, *, complete: bool) -> str:
    lines: list[str] = []
    if not complete:
        lines.append("Incomplete: interrupted.")
        lines.append("")

    scanner_findings = data.get("scanner_findings")
    if not isinstance(scanner_findings, list):
        scanner_findings = []
    agent_findings = data.get("agent_findings")
    if not isinstance(agent_findings, list):
        agent_findings = []
    discarded = data.get("discarded")
    if not isinstance(discarded, list):
        discarded = []
    failed_slices = data.get("failed_slices", 0)
    if not isinstance(failed_slices, int):
        failed_slices = 0

    lines.append("## Counts")
    lines.append(f"- Scanner findings: {len(scanner_findings)}")
    lines.append(f"- Agent findings: {len(agent_findings)}")
    lines.append(f"- Discarded: {len(discarded)}")
    lines.append(f"- Failed slices: {failed_slices}")
    lines.append("")

    coverage = data.get("coverage")
    if not isinstance(coverage, dict):
        coverage = {}
    files_sent = coverage.get("files_sent", 0)
    not_reviewed = coverage.get("not_reviewed", 0)
    sample = coverage.get("not_reviewed_sample")
    if not isinstance(sample, list):
        sample = []
    lines.append("## Coverage")
    lines.append(f"- Files sent to workers: {files_sent}")
    lines.append(f"- Not reviewed: {not_reviewed}")
    for path in sample[:50]:
        if isinstance(path, str):
            lines.append(f"- {path}")
    lines.append("")

    scanner_errors = data.get("scanner_errors")
    if not isinstance(scanner_errors, list):
        scanner_errors = []
    lines.append("## Scanners")
    if scanner_errors:
        for entry in scanner_errors:
            line = _scanner_error_line(entry)
            if line:
                lines.append(line)
    else:
        lines.append("- (none)")
    lines.append("")

    by_kind: dict[str, list[dict]] = defaultdict(list)
    for item in scanner_findings:
        if isinstance(item, dict):
            kind = item.get("kind")
            kind_key = kind if isinstance(kind, str) else "unknown"
            by_kind[kind_key].append(item)
    lines.append("## Scanner findings")
    if by_kind:
        for kind in sorted(by_kind):
            lines.append(f"### {kind}")
            for finding in by_kind[kind]:
                lines.append(_scanner_finding_detail(finding))
    else:
        lines.append("- (none)")
    lines.append("")

    lines.append("## Agent findings")
    merge_status = data.get("merge")
    if merge_status == "failed":
        lines.append(_MERGE_FAILED_NOTE)
        lines.append("")
    if agent_findings:
        for item in agent_findings:
            if not isinstance(item, dict):
                continue
            finding_id = item.get("id", "—")
            severity = item.get("severity", "—")
            category = item.get("category", "—")
            file_path = item.get("file", "—")
            line_no = item.get("line", "—")
            quote = item.get("quote", "")
            quote_text = quote if isinstance(quote, str) else ""
            why = item.get("why", "—")
            verify = item.get("verify", "—")
            lines.append(
                f"### {finding_id} ({severity}, {category}) "
                f"{file_path}:{line_no}"
            )
            lines.append("```")
            lines.append(quote_text)
            lines.append("```")
            lines.append(f"Why: {why}")
            lines.append(f"Verify: {verify}")
            lines.append("")
    else:
        lines.append("- (none)")
        lines.append("")

    lines.append(_REPORT_DISCLAIMER)
    return "\n".join(lines) + "\n"


def write_report(output_dir: Path, data: dict, complete: bool) -> Path:
    """Write human-readable ``report.md`` from assembled findings data."""
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "report.md"
    body = _render_report_markdown(data, complete=complete)
    tmp_path = output_dir / "report.md.tmp"
    tmp_path.write_text(body, encoding="utf-8")
    tmp_path.replace(report_path)
    return report_path


class AuditLog:
    """Append-only structured log for an audit run (no scanner or agent payloads)."""

    def __init__(self, path: Path) -> None:
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._handle = open(path, "a", encoding="utf-8")

    @property
    def path(self) -> Path:
        return self._path

    def _write_line(self, body: str) -> None:
        stamp = _utc_iso8601_z(datetime.now(timezone.utc))
        self._handle.write(f"{stamp} {body}\n")

    def log_plan(self, plan: AuditPlan) -> None:
        slice_count = len(plan.slices)
        file_count = sum(len(batch) for batch in plan.slices)
        self._write_line(f"plan slices={slice_count} files={file_count}")

    def log_scanner(
        self, name: str, exit_code: int | None, finding_count: int
    ) -> None:
        code_text = "none" if exit_code is None else str(exit_code)
        self._write_line(
            f"scanner name={name} exit_code={code_text} findings={finding_count}"
        )

    def log_agent(
        self, agent_id: str, role: str, slice_index: int | None
    ) -> None:
        if slice_index is None:
            slice_part = "slice_index=none"
        else:
            slice_part = f"slice_index={slice_index}"
        self._write_line(f"agent id={agent_id} role={role} {slice_part}")

    def log_discard(self, finding_id: str, reason: str) -> None:
        self._write_line(f"discard id={finding_id} reason={reason}")

    def log_warning(self, message: str) -> None:
        self._write_line(f"warning {message}")

    def close(self) -> None:
        self._handle.flush()
        self._handle.close()

    def __enter__(self) -> AuditLog:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def open_audit_log(logs_dir: Path) -> AuditLog:
    """Open a new UTC-timestamped audit log under ``logs_dir``."""
    logs_dir = logs_dir.resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    path = logs_dir / f"audit-{stamp}.log"
    return AuditLog(path)


_AUDIT_INTERRUPTED = False
_AUDIT_IN_FLIGHT: dict[str, object] = {"agent": None}
_AUDIT_AGENT_IDS: list[str] = []

_SDK_TOOLS_MESSAGE = (
    "The installed cursor-sdk cannot run a read-only agent. Upgrade cursor-sdk."
)


def _sigint_handler(signum: int, frame: object) -> None:
    """Record Ctrl+C. ``run_audit`` finishes the current step, then writes and exits 130."""
    del signum, frame
    global _AUDIT_INTERRUPTED
    _AUDIT_INTERRUPTED = True


def _audit_interrupted() -> bool:
    return _AUDIT_INTERRUPTED


def _cancel_in_flight_agent() -> None:
    agent = _AUDIT_IN_FLIGHT.get("agent")
    if agent is None:
        return
    cancel = getattr(agent, "cancel", None)
    if not callable(cancel):
        return
    try:
        cancel()
    except Exception:
        logger.debug("audit agent cancel failed", exc_info=True)


def _wrap_audit_agent_factory(inner: object):
    def factory(**kwargs: object) -> object:
        agent = inner(**kwargs)  # type: ignore[operator]
        _AUDIT_IN_FLIGHT["agent"] = agent
        _AUDIT_AGENT_IDS.append(str(getattr(agent, "agent_id", "unknown")))
        return agent

    return factory


def _path_is_under(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except (OSError, ValueError):
        return False
    return True


def _snapshot_file_manifest(root: Path, output_dir: Path) -> dict[str, tuple[float, int]]:
    """Capture mtime and size for paths outside ``output_dir``."""
    manifest: dict[str, tuple[float, int]] = {}
    for path in root.rglob("*"):
        if _path_is_under(path, output_dir):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        manifest[str(path)] = (stat.st_mtime, stat.st_size)
    return manifest


def _warn_manifest_drift(
    before: dict[str, tuple[float, int]],
    after: dict[str, tuple[float, int]],
    root: Path,
    audit_log: AuditLog | None,
) -> None:
    cyclops = root / ".cyclopsctl"
    changed: list[str] = []
    for key in sorted(set(before) | set(after)):
        if _path_is_under(Path(key), cyclops):
            continue
        if before.get(key) != after.get(key):
            changed.append(key)
    if not changed:
        return
    message = "file manifest changed outside .cyclopsctl: " + ", ".join(changed)
    logger.warning(message)
    if audit_log is not None:
        audit_log.log_warning(message)


def _explicit_audit_model_ids(config: AuditConfig) -> list[str]:
    explicit: list[str] = []
    for raw in (config.worker_model, config.merge_model):
        model_id = str(raw or "").strip()
        if model_id and model_id not in explicit:
            explicit.append(model_id)
    return explicit


def _report_payload(
    *,
    agent_findings: list[AgentFinding],
    scanner_findings: list[ScannerFinding],
    discarded: list[DiscardedFinding],
    merge_result: MergeResult,
    plan: AuditPlan,
    scanner_errors: list[dict],
    failed_slices: int,
) -> dict:
    return {
        "scanner_findings": [_scanner_finding_to_json(item) for item in scanner_findings],
        "agent_findings": [_agent_finding_to_json(item) for item in agent_findings],
        "discarded": [_discarded_finding_to_json(item) for item in discarded],
        "failed_slices": failed_slices,
        "coverage": {
            "files_sent": sum(len(batch) for batch in plan.slices),
            "not_reviewed": plan.not_reviewed,
            "not_reviewed_sample": list(plan.not_reviewed_sample),
        },
        "scanner_errors": scanner_errors,
        "merge": merge_result.status,
    }


def run_audit(args: argparse.Namespace, config: AuditConfig) -> int:
    """Run scanners, worker agents, and the merge pass. Return a process exit code."""
    global _AUDIT_INTERRUPTED
    _AUDIT_INTERRUPTED = False
    _AUDIT_IN_FLIGHT["agent"] = None
    _AUDIT_AGENT_IDS.clear()

    previous_handler = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, _sigint_handler)
    try:
        return _run_audit_body(args, config)
    finally:
        signal.signal(signal.SIGINT, previous_handler)


def _run_audit_body(args: argparse.Namespace, config: AuditConfig) -> int:
    from cyclopsctl.config import ConfigError, resolve_project_root
    from cyclopsctl.runner import sdk_supports_tools

    audit_log: AuditLog | None = None
    try:
        if not sdk_supports_tools():
            print(_SDK_TOOLS_MESSAGE)
            return 1
        try:
            config.validate()
        except ConfigError as exc:
            print(str(exc))
            return 1

        listed_models: list[str] | None = None
        explicit_ids = _explicit_audit_model_ids(config)
        if explicit_ids:
            listed_models = _listed_audit_model_ids(None)
            for model_id in explicit_ids:
                if model_id not in listed_models:
                    print(model_id)
                    return 1

        if _audit_interrupted():
            return 130

        root = resolve_project_root(getattr(args, "project_root", None))
        output_dir = root / ".cyclopsctl" / "audit"
        logs_dir = root / ".cyclopsctl" / "logs"
        files = list(walk_source_files(root, max_file_bytes=config.max_file_bytes))
        plan = rank_and_slice(
            files,
            root,
            max_slices=config.max_slices,
            files_per_slice=config.files_per_slice,
        )
        models = _resolved_audit_models(config)
        chosen = _choose_scanners(bool(getattr(args, "no_scanners", False)))

        if bool(getattr(args, "dry_run", False)):
            _print_plan_summary(plan, models, _scanner_availability())
            return 0

        if _audit_interrupted():
            return 130

        manifest_before = _snapshot_file_manifest(root, output_dir)
        write_plan(output_dir / "plan.json", plan, models, chosen)
        audit_log = open_audit_log(logs_dir)
        audit_log.log_plan(plan)

        start_time = datetime.now(timezone.utc)
        scanner_findings: list[ScannerFinding] = []
        scanner_errors: list[dict] = []
        kept: list[AgentFinding] = []
        discarded: list[DiscardedFinding] = []
        failed_slices = 0
        merge_result = MergeResult(status="skipped", final_findings=[], discarded_ids=[])

        def _emit(*, complete: bool, code: int) -> int:
            if merge_result.status == "skipped":
                agent_findings = kept
            else:
                agent_findings = merge_result.final_findings
            write_findings(
                output_dir,
                agent_findings,
                scanner_findings,
                discarded,
                merge_result,
                plan,
                scanner_errors,
                models,
                complete,
                start_time,
            )
            write_report(
                output_dir,
                _report_payload(
                    agent_findings=agent_findings,
                    scanner_findings=scanner_findings,
                    discarded=discarded,
                    merge_result=merge_result,
                    plan=plan,
                    scanner_errors=scanner_errors,
                    failed_slices=failed_slices,
                ),
                complete,
            )
            manifest_after = _snapshot_file_manifest(root, output_dir)
            _warn_manifest_drift(manifest_before, manifest_after, root, audit_log)
            return code

        def _interrupted_exit() -> int:
            _cancel_in_flight_agent()
            return _emit(complete=False, code=130)

        if _audit_interrupted():
            return _interrupted_exit()

        timeout = int(config.scanner_timeout_seconds)
        runners = {
            "trivy": run_trivy,
            "osv-scanner": run_osv,
            "gitleaks": run_gitleaks,
        }
        for name in chosen:
            if _audit_interrupted():
                return _interrupted_exit()
            run = runners.get(name)
            if run is None:
                continue
            findings, status = run(root, timeout=timeout)
            exit_code = 0 if status == "ran" else None
            audit_log.log_scanner(name, exit_code, len(findings))
            scanner_findings.extend(findings)
            if status != "ran":
                scanner_errors.append({"name": name, "status": status})

        if _audit_interrupted():
            return _interrupted_exit()

        if not chosen:
            return _emit(complete=True, code=0)

        factory = _wrap_audit_agent_factory(_default_audit_agent_factory)
        try:
            worker_results = run_workers(
                plan.slices,
                root,
                config,
                agent_factory=factory,
                models_list=listed_models,
            )
        except ConfigError as exc:
            print(str(exc))
            return 1

        worker_ids = list(_AUDIT_AGENT_IDS)
        while len(worker_ids) < len(worker_results):
            worker_ids.append("unknown")
        for result, agent_id in zip(worker_results, worker_ids):
            audit_log.log_agent(agent_id, "worker", result.slice_index)

        if _audit_interrupted():
            return _interrupted_exit()

        kept, discarded = validate_worker_findings(worker_results, plan.slices, root, config)
        for item in discarded:
            raw_id = item.raw.get("id")
            finding_id = raw_id if isinstance(raw_id, str) and raw_id else item.reason
            audit_log.log_discard(finding_id, item.reason)
        failed_slices = sum(1 for result in worker_results if result.failed)
        every_slice_failed = bool(worker_results) and failed_slices == len(worker_results)

        if _audit_interrupted():
            return _interrupted_exit()

        if every_slice_failed:
            return _emit(complete=True, code=2)

        ids_before_merge = len(_AUDIT_AGENT_IDS)
        merge_result = run_merge(
            kept,
            root,
            config,
            agent_factory=factory,
            models_list=listed_models,
        )
        if len(_AUDIT_AGENT_IDS) > ids_before_merge:
            audit_log.log_agent(_AUDIT_AGENT_IDS[-1], "merge", None)

        if _audit_interrupted():
            return _interrupted_exit()

        merge_required = merge_result.status == "failed"
        code = 2 if merge_required else 0
        return _emit(complete=True, code=code)
    finally:
        if audit_log is not None:
            audit_log.close()