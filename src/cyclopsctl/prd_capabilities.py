"""Pre-parse scan for phase lists and cloud-shaped checks.

A plain PRD starts immediately with both capabilities off. A PRD that names
phases, or that asks for a check a local checkout cannot do, asks once before
parse. The answer is stored per tag so later replans keep it.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from cyclopsctl.config import CloudConfig
from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.lock import task_store_lock

CAPABILITY_CHOICES_REL = Path(".cyclopsctl/tasks/capability-choices.json")
_CHOICES_VERSION = 1

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_PHASES_HEADING_RE = re.compile(
    r"(?im)^[ \t]{0,3}#{1,3}[ \t]+(?:phases|phase plan|phase list)[ \t]*$"
)
_PHASE_NUMBER_HEADING_RE = re.compile(
    r"(?im)^[ \t]{0,3}#{1,3}[ \t]+phase[ \t]+\d+\b[^\n]*"
)
_PHASE_NUMBER_ITEM_RE = re.compile(
    r"(?im)^[ \t]*(?:[-*+]|\d+[.)])[ \t]+phase[ \t]+\d+\b[^\n]*"
)
_ITERATION_HEADING_RE = re.compile(
    r"(?im)^[ \t]{0,3}#{1,3}[ \t]+(?:Iteration|Score loop)[ \t]*$"
)
_ITERATION_LINE_RES = (
    re.compile(r"(?i)\bleaderboard\b"),
    re.compile(r"(?i)\bbest score\b"),
    re.compile(r"(?i)\bscore loop\b"),
    re.compile(r"(?i)until the (?:score|metric)\b"),
    re.compile(
        r"(?i)\b(?:maximize|maximise|minimize|minimise) the (?:score|metric)\b"
    ),
)
_CLOUD_LINE_RES = (
    re.compile(r"(?i)click(?:ing)? through"),
    re.compile(r"(?i)browser (?:pass|qa|session|test|walk-?through|walkthrough)"),
    re.compile(r"(?i)driv(?:e|ing) (?:a |the )?browser"),
    re.compile(r"(?i)clean (?:ubuntu|linux )?(?:machine|install|vm)"),
    re.compile(r"(?i)fresh ubuntu"),
    re.compile(r"(?i)machine that (?:has )?never (?:had|seen)"),
    re.compile(r"(?i)(?:gui|ui) (?:check|test|walk-?through|walkthrough|pass)"),
    re.compile(r"(?i)through its (?:gui|ui|browser)"),
)


class PrdCapabilityError(ValueError):
    """A PRD capability needs an explicit yes or no before parse."""


@dataclass(frozen=True)
class PrdCapabilityScan:
    """What a local read of the PRD found. Evidence is one short line."""

    phases: bool
    phase_evidence: str
    cloud: bool
    cloud_evidence: str
    iteration: bool
    iteration_evidence: str


@dataclass(frozen=True)
class CapabilityChoice:
    """Operator decision for one tag and one PRD body."""

    allow_phases: bool
    mark_cloud: bool
    prd_sha256: str
    allow_iteration: bool = False


def scan_prd_text(text: str) -> PrdCapabilityScan:
    """Return phase-list and cloud-check signals, ignoring fenced code blocks."""
    visible = _FENCE_RE.sub("", text)
    phase_evidence = _phase_evidence(visible)
    cloud_evidence = _cloud_evidence(visible)
    iteration_evidence = _iteration_evidence(visible)
    return PrdCapabilityScan(
        phases=bool(phase_evidence),
        phase_evidence=phase_evidence,
        cloud=bool(cloud_evidence),
        cloud_evidence=cloud_evidence,
        iteration=bool(iteration_evidence),
        iteration_evidence=iteration_evidence,
    )


def scan_prd_file(path: Path) -> PrdCapabilityScan:
    return scan_prd_text(path.read_text(encoding="utf-8"))


def prd_content_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_capability_choice(project_root: Path, tag: str) -> CapabilityChoice | None:
    """Return the stored choice for ``tag``, or None when the tag has none."""
    path = _choices_path(project_root)
    if not path.is_file():
        return None
    document = _load_document(path)
    entry = document.get("tags", {}).get(tag)
    if not isinstance(entry, dict):
        return None
    return _choice_from_entry(entry, tag=tag)


def refresh_capability_prd_hash(project_root: Path, tag: str, prd_path: Path) -> None:
    """Point a stored choice at the PRD bytes on disk, keeping the same answers.

    A warning choice rewrites one sentence after the choice was saved. The next
    parse should not ask the phase and cloud questions again for that edit.
    """
    choice = load_capability_choice(project_root, tag)
    if choice is None:
        return
    digest = prd_content_sha256(prd_path)
    if choice.prd_sha256 == digest:
        return
    save_capability_choice(project_root, tag, replace(choice, prd_sha256=digest))


def save_capability_choice(
    project_root: Path,
    tag: str,
    choice: CapabilityChoice,
) -> None:
    """Write ``choice`` for ``tag``, leaving other tags in the file alone."""
    path = _choices_path(project_root)
    with task_store_lock(path):
        document = _load_document(path) if path.is_file() else {"version": _CHOICES_VERSION, "tags": {}}
        tags = document.get("tags")
        if not isinstance(tags, dict):
            tags = {}
        tags[tag] = {
            "allowPhases": choice.allow_phases,
            "markCloud": choice.mark_cloud,
            "allowIteration": choice.allow_iteration,
            "prdSha256": choice.prd_sha256,
        }
        document["version"] = _CHOICES_VERSION
        document["tags"] = tags
        write_atomic(path, json.dumps(document, indent=2) + "\n")


def cloud_config_for_replan(
    project_root: Path,
    tag: str,
    cloud: CloudConfig,
) -> CloudConfig:
    """Apply a stored "no cloud marking" answer on top of ``[cloud] mark_tasks``.

    A missing choice leaves ``cloud`` unchanged. A stored no forces marking off.
    A stored yes still respects an explicit ``mark_tasks = false`` in the config.
    """
    choice = load_capability_choice(project_root, tag)
    if choice is None or choice.mark_cloud:
        return cloud
    if cloud.mark_tasks:
        return replace(cloud, mark_tasks=False)
    return cloud


def resolve_prd_capabilities(
    project_root: Path,
    prd_path: Path,
    *,
    tag: str,
    allow_phases: bool | None = None,
    mark_cloud: bool | None = None,
    allow_iteration: bool | None = None,
    stdin_is_tty: bool | None = None,
    input_fn: Callable[[str], str] | None = None,
    console: Callable[[str], None] | None = None,
) -> CapabilityChoice:
    """Scan ``prd_path``, ask when needed, and store the choice for ``tag``.

    ``allow_phases``, ``mark_cloud``, and ``allow_iteration`` are explicit flags.
    ``None`` means the flag was omitted. ``--yes`` is not an input: a script
    never accepts a detected capability unless the matching flag is set.

    A stored choice whose PRD hash still matches is reused when every flag is
    omitted, so a desk setup child does not ask again.
    """
    resolved = prd_path if prd_path.is_absolute() else (project_root / prd_path)
    resolved = resolved.resolve()
    if not resolved.is_file():
        raise PrdCapabilityError(f"PRD file not found: {resolved}")

    scan = scan_prd_file(resolved)
    digest = prd_content_sha256(resolved)
    stored = load_capability_choice(project_root, tag)
    stored_matches = stored is not None and stored.prd_sha256 == digest
    if (
        stored_matches
        and stored is not None
        and allow_phases is None
        and mark_cloud is None
        and allow_iteration is None
    ):
        return stored

    is_tty = sys.stdin.isatty() if stdin_is_tty is None else stdin_is_tty
    ask = input_fn or input
    emit = console or _default_console
    stored_phases = stored.allow_phases if stored_matches and stored is not None else None
    stored_cloud = stored.mark_cloud if stored_matches and stored is not None else None
    stored_iteration = (
        stored.allow_iteration if stored_matches and stored is not None else None
    )
    if not is_tty:
        blocked = _noninteractive_blocks(
            scan,
            allow_phases=allow_phases,
            mark_cloud=mark_cloud,
            allow_iteration=allow_iteration,
            stored_phases=stored_phases,
            stored_cloud=stored_cloud,
            stored_iteration=stored_iteration,
        )
        if blocked:
            raise PrdCapabilityError(" ".join(blocked))

    phases_on = _decide(
        detected=scan.phases,
        explicit=allow_phases,
        stored=stored_phases,
        is_tty=is_tty,
        evidence=scan.phase_evidence,
        kind="phases",
        ask=ask,
    )
    cloud_on = _decide(
        detected=scan.cloud,
        explicit=mark_cloud,
        stored=stored_cloud,
        is_tty=is_tty,
        evidence=scan.cloud_evidence,
        kind="cloud",
        ask=ask,
    )
    iteration_on = _decide(
        detected=scan.iteration,
        explicit=allow_iteration,
        stored=stored_iteration,
        is_tty=is_tty,
        evidence=scan.iteration_evidence,
        kind="iteration",
        ask=ask,
    )
    choice = CapabilityChoice(
        allow_phases=phases_on,
        mark_cloud=cloud_on,
        prd_sha256=digest,
        allow_iteration=iteration_on,
    )
    save_capability_choice(project_root, tag, choice)
    if cloud_on:
        from cyclopsctl.config import DEFAULT_CONFIG_FILENAME, persist_cloud_enabled

        persist_cloud_enabled(project_root / DEFAULT_CONFIG_FILENAME, enabled=True)
    emit(
        _capability_scan_line(
            scan,
            phases_on=phases_on,
            cloud_on=cloud_on,
            iteration_on=iteration_on,
        )
    )
    if cloud_on:
        from cyclopsctl.cloud_executor import CLOUD_PUBLISH_WARNING

        emit(CLOUD_PUBLISH_WARNING)
    return choice


def _noninteractive_blocks(
    scan: PrdCapabilityScan,
    *,
    allow_phases: bool | None,
    mark_cloud: bool | None,
    allow_iteration: bool | None,
    stored_phases: bool | None,
    stored_cloud: bool | None,
    stored_iteration: bool | None,
) -> list[str]:
    blocked: list[str] = []
    if scan.phases and allow_phases is None and stored_phases is None:
        blocked.append(_noninteractive_message("phases", scan.phase_evidence))
    if scan.cloud and mark_cloud is None and stored_cloud is None:
        blocked.append(_noninteractive_message("cloud", scan.cloud_evidence))
    if scan.iteration and allow_iteration is None and stored_iteration is None:
        blocked.append(_noninteractive_message("iteration", scan.iteration_evidence))
    return blocked


def _decide(
    *,
    detected: bool,
    explicit: bool | None,
    stored: bool | None,
    is_tty: bool,
    evidence: str,
    kind: str,
    ask: Callable[[str], str],
) -> bool:
    if explicit is not None:
        return explicit
    if stored is not None:
        return stored
    if not detected:
        return False
    if not is_tty:
        raise PrdCapabilityError(_noninteractive_message(kind, evidence))
    try:
        answer = ask(_question(kind, evidence))
    except EOFError as exc:
        raise PrdCapabilityError("PRD capability choice cancelled.") from exc
    return answer.strip().lower() in {"y", "yes"}


def _question(kind: str, evidence: str) -> str:
    if kind == "phases":
        return (
            f"This PRD names phases ({evidence}). "
            "Create phase gates for this tag? [y/N]: "
        )
    if kind == "iteration":
        return (
            f"This PRD describes a scored loop ({evidence}). "
            "After the scaffold tasks, measure a command and add further tasks "
            "from the number? [y/N]: "
        )
    from cyclopsctl.cloud_executor import CLOUD_PUBLISH_WARNING

    return (
        f"This PRD has checks that fit a cloud agent ({evidence}). "
        "Mark those as cloud tasks? They run on a Cursor cloud agent "
        "using Grok 4.7 high and are billed as usage. "
        f"{CLOUD_PUBLISH_WARNING} [y/N]: "
    )


def _noninteractive_message(kind: str, evidence: str) -> str:
    if kind == "phases":
        return (
            f"This PRD names phases ({evidence}). "
            "Re-run with --phases to create gates, or --no-phases to parse without them."
        )
    if kind == "iteration":
        return (
            f"This PRD describes a scored loop ({evidence}). "
            "Re-run with --iterate to create the loop, or --no-iterate to parse without it."
        )
    from cyclopsctl.cloud_executor import CLOUD_PUBLISH_WARNING

    return (
        f"This PRD has checks that fit a cloud agent ({evidence}). "
        f"{CLOUD_PUBLISH_WARNING} "
        "Re-run with --mark-cloud to mark them, or --no-mark-cloud to parse without cloud tasks."
    )


def _capability_scan_line(
    scan: PrdCapabilityScan,
    *,
    phases_on: bool,
    cloud_on: bool,
    iteration_on: bool,
) -> str:
    """One line for the desk add prompt. This scan does not call a model."""

    def clause(label: str, *, on: bool, detected: bool, extra: str = "") -> str:
        if not detected and not on:
            return f"{label} not in the file"
        state = "on" if on else "off"
        return f"{label} {state}{extra}"

    execution = ", execution on" if cloud_on else ""
    return (
        "PRD text scan (no model): "
        f"{clause('phases', on=phases_on, detected=scan.phases)}, "
        f"{clause('cloud marking', on=cloud_on, detected=scan.cloud, extra=execution)}, "
        f"{clause('iteration', on=iteration_on, detected=scan.iteration)}. "
        "The model parses the PRD when the row starts."
    )


def _default_console(message: str) -> None:
    print(f"cyclopsctl: {message}", file=sys.stderr)


def _phase_evidence(text: str) -> str:
    heading = _PHASES_HEADING_RE.search(text)
    if heading is not None:
        return _clip(heading.group(0))
    numbered = list(_PHASE_NUMBER_HEADING_RE.finditer(text))
    if len(numbered) >= 2:
        return _clip(numbered[0].group(0))
    items = list(_PHASE_NUMBER_ITEM_RE.finditer(text))
    if len(items) >= 2:
        return _clip(items[0].group(0))
    return ""


def _cloud_evidence(text: str) -> str:
    for line in text.splitlines():
        if any(pattern.search(line) for pattern in _CLOUD_LINE_RES):
            return _clip(line)
    return ""


def _iteration_evidence(text: str) -> str:
    patterns = (_ITERATION_HEADING_RE, *_ITERATION_LINE_RES)
    for line in text.splitlines():
        if any(pattern.search(line) for pattern in patterns):
            return _clip(line)
    return ""


def _clip(value: str) -> str:
    compact = " ".join(value.split())
    if len(compact) <= 120:
        return compact
    return compact[:117] + "..."


def _choices_path(project_root: Path) -> Path:
    return (project_root.resolve() / CAPABILITY_CHOICES_REL).resolve()


def _load_document(path: Path) -> dict:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PrdCapabilityError(f"capability choices file contains invalid JSON: {path}") from exc
    if not isinstance(loaded, dict):
        raise PrdCapabilityError(f"capability choices file must be a JSON object: {path}")
    version = loaded.get("version")
    if version != _CHOICES_VERSION:
        raise PrdCapabilityError(
            f"capability choices file version must be {_CHOICES_VERSION} (got: {version!r})"
        )
    if "tags" not in loaded:
        loaded["tags"] = {}
    if not isinstance(loaded["tags"], dict):
        raise PrdCapabilityError(f"capability choices tags must be an object: {path}")
    return loaded


def _choice_from_entry(entry: dict, *, tag: str) -> CapabilityChoice:
    try:
        allow_phases = entry["allowPhases"]
        mark_cloud = entry["markCloud"]
        digest = entry["prdSha256"]
    except KeyError as exc:
        raise PrdCapabilityError(
            f"capability choice for tag {tag!r} is missing {exc.args[0]}"
        ) from exc
    if not isinstance(allow_phases, bool) or not isinstance(mark_cloud, bool):
        raise PrdCapabilityError(
            f"capability choice for tag {tag!r} has a non-boolean flag"
        )
    raw_iteration = entry.get("allowIteration", False)
    if not isinstance(raw_iteration, bool):
        raise PrdCapabilityError(
            f"capability choice for tag {tag!r} has a non-boolean flag"
        )
    if not isinstance(digest, str) or not digest:
        raise PrdCapabilityError(
            f"capability choice for tag {tag!r} has an invalid prdSha256"
        )
    return CapabilityChoice(
        allow_phases=allow_phases,
        mark_cloud=mark_cloud,
        prd_sha256=digest,
        allow_iteration=raw_iteration,
    )
