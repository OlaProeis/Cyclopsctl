"""Native PRD parsing via Cursor SDK (phase-5 task 4)."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cursor_sdk import ModelSelection, SDKModel

from cyclopsctl.agent_reply import joined_assistant_text
from cyclopsctl.phases.definitions import (
    PhaseDefinition,
    PhaseGate,
    PhasesConfig,
    load_phases_definitions,
    resolve_phases_json_path,
)
from cyclopsctl.phases.validation import validate_phased_tasks
from cyclopsctl.project_setup import write_last_parsed_prd
from cyclopsctl.state import write_atomic
from cyclopsctl.tasks.lock import task_store_lock
from cyclopsctl.tasks.bootstrap_model import (
    bootstrap_model_attempt_chain,
    should_fallback_bootstrap_model,
)
from cyclopsctl.config import CloudConfig
from cyclopsctl.tasks.models import (
    DEFAULT_MAX_TASKS,
    DEFAULT_PARSE_MODEL,
    resolve_parse_model,
)
from cyclopsctl.runner import (
    AgentRunError,
    CreateAgentFn,
    SendFn,
    WaitFn,
    bootstrap_progress_writer,
    create_local_agent,
    invoke_send,
    send_and_wait,
)
from cyclopsctl.tasks.cli import ALLOWED_STATUSES
from cyclopsctl.tasks.cloud_fields import CLOUD_EXECUTOR, normalize_cloud_fields
from cyclopsctl.tasks.paths import normalize_prd_text, normalize_task_paths
from cyclopsctl.tasks.store import (
    DEFAULT_TAG,
    TaskStore,
    TaskStoreValidationError,
    ensure_native_layout,
    optional_task_phase_from_raw,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
PARSE_PRD_TEMPLATE = PACKAGE_ROOT / "templates" / "parse-prd-prompt.md"
CLOUD_TASK_RULES_TEMPLATE = PACKAGE_ROOT / "templates" / "cloud-task-rules.md"

_JSON_FENCE_RE = re.compile(
    r"```(?:json)?\s*\n?(.*?)\n?```",
    re.DOTALL | re.IGNORECASE,
)

KNOWN_OPTIONAL_FIELDS = (
    "phase",
    "executor",
    "executorReason",
    "needsRepo",
    "resultPath",
    "manualVerification",
    "paths",
)

_CLOUD_OPTIONAL_KEYS = frozenset(
    {"executor", "executorReason", "needsRepo", "resultPath"}
)


class ParsePrdError(RuntimeError):
    """PRD parse pipeline failure."""


PARSE_CANCELLED_USER_MESSAGE = "Parse cancelled; task store unchanged."


class ParseCancelled(Exception):
    """Operator declined to save a parse that still has vagueness warnings."""


@dataclass(frozen=True)
class CloudAssessment:
    """Top-level parser reply assessment for cloud task marking."""

    useful: bool
    reason: str


@dataclass(frozen=True)
class ParsePrdResult:
    """Outcome of a successful PRD parse run (assessment is not stored in tasks.json)."""

    cloud_assessment: CloudAssessment | None = None


@dataclass(frozen=True)
class ParsePrdConfig:
    """Options for a native PRD parse run."""

    max_tasks: int | None = DEFAULT_MAX_TASKS
    parse_model: str = DEFAULT_PARSE_MODEL
    api_key: str | None = None
    mark_tasks: bool = False
    cloud_max_tasks: int = 5
    allow_phases: bool = True
    assume_yes: bool = False


def _log_parse_progress(message: str) -> None:
    print(f"cyclopsctl parse-prd: {message}", file=sys.stderr)


def _substitute_placeholders(text: str, mapping: dict[str, str]) -> str:
    rendered = text
    for key, value in mapping.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
    return rendered


def load_parse_prd_template() -> str:
    """Load the bundled parse-prd prompt template."""
    if not PARSE_PRD_TEMPLATE.is_file():
        raise ParsePrdError(f"parse-prd template not found: {PARSE_PRD_TEMPLATE}")
    return PARSE_PRD_TEMPLATE.read_text(encoding="utf-8")


def load_cloud_task_rules_template() -> str:
    """Load the bundled cloud task marking rules template."""
    if not CLOUD_TASK_RULES_TEMPLATE.is_file():
        raise ParsePrdError(
            f"cloud-task-rules template not found: {CLOUD_TASK_RULES_TEMPLATE}"
        )
    return CLOUD_TASK_RULES_TEMPLATE.read_text(encoding="utf-8")


def render_cloud_task_rules(max_tasks: int) -> str:
    """Render cloud marking rules for parse/replan prompts (``{{max_tasks}}`` cap)."""
    template = load_cloud_task_rules_template()
    return _substitute_placeholders(
        template,
        {"max_tasks": str(max_tasks)},
    ).strip()


def _collapse_blank_lines_after_cloud_slot(text: str) -> str:
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


PHASE_RULES_ON = """## Phases

When the PRD defines named phases (stages, milestones, or an ordered phase list):

- Include a top-level `phases` array of phase name strings, in the order the PRD
  gives them. Example: `"phases": ["orient", "build", "close"]`.
- Set every task's `phase` to exactly one of those names.
- Dependencies may only point at tasks in the same phase or an earlier phase.
- **Never emit gates as tasks.** Gate checks (G0, G1, …) are not implementation
  tasks. Do not create tasks whose only job is a phase gate.

When the PRD does not define phases, omit both the `phases` array and every
task `phase` field."""

PHASE_RULES_OFF = """## Phases

Do not emit a top-level `phases` array. Do not set `phase` on any task. Treat every task as unphased, even if the PRD uses the words phase, stage, or milestone."""

PHASE_FIELD_ON = (
    "`phase` (string, only when the PRD defines phases) — the phase name this task "
    "belongs to. Must be one of the names in the top-level `phases` array. Omit "
    "`phase` when the PRD does not define phases."
)

PHASE_FIELD_OFF = (
    "Do not set `phase`. Phase gates are disabled for this parse."
)

PHASE_OUTPUT_ON = (
    "When phases are enabled, also include the top-level `phases` array described above. "
    "Do not include gate objects; cyclopsctl assigns default gates."
)

PHASE_OUTPUT_OFF = "Do not include a `phases` array or a `phase` field on any task."


def render_parse_prd_prompt(
    *,
    prd_content: str,
    max_tasks: int | None = None,
    mark_tasks: bool = False,
    cloud_max_tasks: int | None = None,
    allow_phases: bool = True,
) -> str:
    """Render the parse-prd template with PRD content and optional task cap."""
    template = load_parse_prd_template()
    max_suffix = ""
    if max_tasks is not None and max_tasks > 0:
        max_suffix = f" Do not produce more than **{max_tasks}** parent tasks."
    cap = cloud_max_tasks if cloud_max_tasks is not None else CloudConfig().max_tasks
    cloud_rules = render_cloud_task_rules(cap) if mark_tasks else ""
    rendered = _substitute_placeholders(
        template,
        {
            "PRD_CONTENT": prd_content.strip(),
            "MAX_TASKS_SUFFIX": max_suffix,
            "cloud_task_rules": cloud_rules,
            "phase_rules": PHASE_RULES_ON if allow_phases else PHASE_RULES_OFF,
            "phase_field_rule": PHASE_FIELD_ON if allow_phases else PHASE_FIELD_OFF,
            "phase_output_clause": PHASE_OUTPUT_ON if allow_phases else PHASE_OUTPUT_OFF,
        },
    )
    return _collapse_blank_lines_after_cloud_slot(rendered)


def render_repair_prompt(
    *,
    invalid_response: str,
    error_message: str,
    allow_phases: bool = True,
) -> str:
    """Build a one-shot repair prompt after invalid JSON or schema failure."""
    if allow_phases:
        phase_clause = (
            "When the PRD defines phases, also include a top-level `phases` array of "
            "phase name strings in order, and set each task `phase` to one of those names. "
            "Do not emit gates as tasks. "
        )
    else:
        phase_clause = "Do not include a phases array or a phase field on any task. "
    return (
        "Your previous response could not be parsed as valid task JSON.\n\n"
        f"Validation error: {error_message}\n\n"
        "Previous response:\n"
        f"{invalid_response.strip()}\n\n"
        "Return corrected JSON only — no markdown fences or commentary. "
        "Use the same schema: a JSON object with a `tasks` array. "
        "Each warning may include `choices` (one to four replacement sentences) "
        "and `taskIds` (positive task id numbers). "
        f"{phase_clause}"
        "Task ids must be sequential integers starting at 1. "
        'Every task `status` must be "pending". '
        "A task must not depend on a task in a later phase."
    )


def _is_bare_string_array(payload: Any) -> bool:
    return (
        isinstance(payload, list)
        and bool(payload)
        and all(isinstance(item, str) for item in payload)
    )


def _is_preferred_task_or_analysis_object(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    tasks = payload.get("tasks")
    if isinstance(tasks, list) and not _is_bare_string_array(tasks):
        return True
    analysis = payload.get("complexityAnalysis")
    return isinstance(analysis, list)


def _find_preferred_json_slice(text: str) -> str | None:
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            payload, end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if _is_preferred_task_or_analysis_object(payload):
            return text[index : index + end]
    return None


def _extract_json_from_brackets(stripped: str) -> str:
    decoder = json.JSONDecoder()
    last_error: json.JSONDecodeError | None = None
    for index, char in enumerate(stripped):
        if char not in "{[":
            continue
        try:
            payload, end = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError as exc:
            last_error = exc
            continue
        if _is_bare_string_array(payload):
            continue
        return stripped[index : index + end]
    if last_error is not None:
        raise ParsePrdError(
            f"agent response contains truncated or invalid JSON: {last_error}"
        ) from last_error
    raise ParsePrdError("agent response does not contain JSON")


def extract_json_text(response_text: str) -> str:
    """Extract a JSON payload from an agent response."""
    stripped = response_text.strip()
    if not stripped:
        raise ParsePrdError("agent returned an empty response")

    fence_match = _JSON_FENCE_RE.search(stripped)
    if fence_match:
        return fence_match.group(1).strip()

    preferred = _find_preferred_json_slice(stripped)
    if preferred is not None:
        return preferred

    return _extract_json_from_brackets(stripped)


def _resolve_parse_project_root(project_root: Path | None) -> Path:
    return (project_root or Path.cwd()).resolve()


def _normalize_task_record(
    task: Any,
    *,
    index: int,
    project_root: Path,
    require_paths: bool = False,
) -> dict[str, Any]:
    if not isinstance(task, dict):
        raise TaskStoreValidationError(f"task at index {index} must be a JSON object")

    task_id = task.get("id")
    if task_id is None:
        raise TaskStoreValidationError(f"task at index {index} is missing id")
    try:
        numeric_id = int(task_id)
    except (TypeError, ValueError) as exc:
        raise TaskStoreValidationError(f"task id must be an integer: {task_id!r}") from exc

    title = task.get("title")
    if not isinstance(title, str) or not title.strip():
        raise TaskStoreValidationError(f"task {numeric_id} is missing title")

    status = task.get("status")
    if not isinstance(status, str) or not status.strip():
        raise TaskStoreValidationError(f"task {numeric_id} is missing status")
    normalized_status = status.strip()
    if normalized_status not in ALLOWED_STATUSES:
        allowed = ", ".join(sorted(ALLOWED_STATUSES))
        raise TaskStoreValidationError(
            f"task {numeric_id} has invalid status {normalized_status!r}; "
            f"allowed: {allowed}"
        )

    dependencies = task.get("dependencies", [])
    if dependencies is None:
        dependencies = []
    if not isinstance(dependencies, list):
        raise TaskStoreValidationError(
            f"task {numeric_id} dependencies must be a list"
        )

    normalized: dict[str, Any] = {
        "id": numeric_id,
        "title": title.strip(),
        "description": str(task.get("description") or "").strip(),
        "details": str(task.get("details") or "").strip(),
        "testStrategy": str(task.get("testStrategy") or "").strip(),
        "priority": str(task.get("priority") or "medium").strip(),
        "dependencies": [str(dep) for dep in dependencies],
        "status": normalized_status,
    }

    for field in KNOWN_OPTIONAL_FIELDS:
        if field == "phase":
            if "phase" in task or task.get("phase") is not None:
                phase = optional_task_phase_from_raw(
                    task.get("phase"), task_id=numeric_id
                )
                if phase is not None:
                    normalized["phase"] = phase
        elif field == "manualVerification":
            manual_verification = str(task.get("manualVerification") or "").strip()
            if manual_verification:
                normalized["manualVerification"] = manual_verification
        elif field == "paths":
            if require_paths or "paths" in task:
                paths = normalize_task_paths(
                    task.get("paths"),
                    task_id=numeric_id,
                    required=require_paths,
                )
                if paths or require_paths or "paths" in task:
                    normalized["paths"] = paths
        elif field in _CLOUD_OPTIONAL_KEYS and field in task:
            normalized[field] = task[field]

    normalized = normalize_cloud_fields(normalized, project_root=project_root)

    if task.get("complexity") is not None:
        try:
            normalized["complexity"] = int(task["complexity"])
        except (TypeError, ValueError):
            pass

    return normalized


def validate_parsed_tasks(
    tasks: list[dict[str, Any]],
    *,
    project_root: Path | None = None,
    require_paths: bool = False,
) -> list[dict[str, Any]]:
    """Validate agent-produced tasks: sequential ids from 1 and allowed statuses."""
    if not tasks:
        raise TaskStoreValidationError("parsed task list is empty")

    root = _resolve_parse_project_root(project_root)
    normalized = [
        _normalize_task_record(
            task,
            index=index,
            project_root=root,
            require_paths=require_paths,
        )
        for index, task in enumerate(tasks)
    ]
    ids = [task["id"] for task in normalized]
    expected = list(range(1, len(normalized) + 1))
    if ids != expected:
        raise TaskStoreValidationError(
            f"task ids must be sequential starting at 1; got {ids}"
        )
    _validate_dependencies(normalized)
    return normalized


def _validate_dependencies(tasks: list[dict[str, Any]]) -> None:
    """Reject dependencies that can never be satisfied.

    Within a freshly parsed batch every dependency must name another task in
    the same batch (ids are renumbered from 1, so references outside the batch
    are model hallucinations) and a task may not depend on itself.
    """
    known = {str(task["id"]) for task in tasks}
    for task in tasks:
        task_id = str(task["id"])
        for dep in task["dependencies"]:
            if dep == task_id:
                raise TaskStoreValidationError(f"task {task_id} depends on itself")
            if dep not in known:
                raise TaskStoreValidationError(
                    f"task {task_id} depends on unknown task {dep!r} "
                    f"(valid ids: 1-{len(tasks)})"
                )


def parse_tasks_payload(
    payload: Any,
    *,
    project_root: Path | None = None,
    require_paths: bool = True,
) -> list[dict[str, Any]]:
    """Parse and validate tasks from decoded JSON."""
    if isinstance(payload, list):
        tasks_raw = payload
    elif isinstance(payload, dict):
        tasks_raw = payload.get("tasks")
        if not isinstance(tasks_raw, list):
            raise TaskStoreValidationError("JSON object must include a tasks array")
    else:
        raise TaskStoreValidationError("parsed JSON must be an object or array")

    return validate_parsed_tasks(
        tasks_raw,
        project_root=project_root,
        require_paths=require_paths,
    )


def parse_tasks_response(response_text: str) -> list[dict[str, Any]]:
    """Extract JSON from an agent response and validate task records."""
    tasks, _phases, _assessment, _warnings = interpret_parse_response(response_text)
    return tasks


def parse_cloud_assessment(raw: Any) -> CloudAssessment | None:
    """Parse a ``cloudAssessment`` object from decoded JSON."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TaskStoreValidationError("cloudAssessment must be a JSON object")
    useful_raw = raw.get("useful")
    if not isinstance(useful_raw, bool):
        raise TaskStoreValidationError(
            "cloudAssessment.useful must be a boolean"
        )
    reason_raw = raw.get("reason")
    if reason_raw is None:
        reason = ""
    elif not isinstance(reason_raw, str):
        raise TaskStoreValidationError(
            "cloudAssessment.reason must be a string"
        )
    else:
        reason = reason_raw.strip()
    return CloudAssessment(useful=useful_raw, reason=reason)


def extract_cloud_assessment_from_payload(payload: Any) -> CloudAssessment | None:
    """Return parsed assessment when the payload includes ``cloudAssessment``."""
    if not isinstance(payload, dict) or "cloudAssessment" not in payload:
        return None
    return parse_cloud_assessment(payload.get("cloudAssessment"))


def validate_cloud_marking(
    tasks: list[dict[str, Any]],
    assessment: CloudAssessment | None,
    cloud_config: CloudConfig,
) -> None:
    """Enforce code-level cloud marking rules (raises ``ParsePrdError``)."""
    cloud_tasks = [t for t in tasks if t.get("executor") == CLOUD_EXECUTOR]
    has_executor = any(t.get("executor") for t in tasks)

    if not cloud_config.mark_tasks and has_executor:
        raise ParsePrdError(
            "cloud marking rule (mark_tasks disabled): "
            "task executor is not allowed when mark_tasks is false"
        )

    if not cloud_tasks:
        return

    if assessment is None:
        raise ParsePrdError(
            "cloud marking rule (cloudAssessment required): "
            "cloud tasks require a top-level cloudAssessment object"
        )
    if not assessment.useful:
        raise ParsePrdError(
            "cloud marking rule (cloudAssessment.useful): "
            "cloudAssessment.useful must be true when marking cloud tasks"
        )
    if not assessment.reason.strip():
        raise ParsePrdError(
            "cloud marking rule (cloudAssessment.reason): "
            "cloudAssessment.reason must be a non-empty string"
        )
    if len(cloud_tasks) > cloud_config.max_tasks:
        raise ParsePrdError(
            "cloud marking rule (max_tasks): "
            f"at most {cloud_config.max_tasks} cloud tasks allowed; "
            f"got {len(cloud_tasks)}"
        )


_MAX_WARNING_CHOICES = 4
_MAX_CHOICE_LENGTH = 500
_TASK_TEXT_FIELDS = (
    "title",
    "description",
    "details",
    "testStrategy",
    "manualVerification",
)


@dataclass(frozen=True)
class ParseWarning:
    """One PRD vagueness warning from the parse model."""

    prd_excerpt: str
    reason: str
    choices: tuple[str, ...] = ()
    task_ids: tuple[int, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "prdExcerpt": self.prd_excerpt,
            "reason": self.reason,
        }
        if self.choices:
            payload["choices"] = list(self.choices)
        if self.task_ids:
            payload["taskIds"] = list(self.task_ids)
        return payload


def _parse_warning_choices(
    item: dict[str, Any],
    index: int,
    excerpt: str,
) -> tuple[str, ...]:
    if "choices" not in item or item.get("choices") is None:
        return ()
    raw = item.get("choices")
    if not isinstance(raw, list):
        raise TaskStoreValidationError(f"warnings[{index}].choices must be an array")
    if not raw:
        return ()
    if len(raw) > _MAX_WARNING_CHOICES:
        raise TaskStoreValidationError(
            f"warnings[{index}].choices must have at most {_MAX_WARNING_CHOICES} sentences"
        )
    excerpt_collapsed = " ".join(excerpt.split())
    choices: list[str] = []
    for choice_index, choice in enumerate(raw):
        if not isinstance(choice, str) or not choice.strip():
            raise TaskStoreValidationError(
                f"warnings[{index}].choices[{choice_index}] must be a non-empty string"
            )
        text = " ".join(choice.split())
        if len(text) > _MAX_CHOICE_LENGTH:
            raise TaskStoreValidationError(
                f"warnings[{index}].choices[{choice_index}] is longer than {_MAX_CHOICE_LENGTH} characters"
            )
        if text == excerpt_collapsed:
            raise TaskStoreValidationError(
                f"warnings[{index}].choices[{choice_index}] repeats the PRD excerpt"
            )
        if text in choices:
            raise TaskStoreValidationError(
                f"warnings[{index}].choices repeats {text!r}"
            )
        choices.append(text)
    return tuple(choices)


def _parse_warning_task_ids(item: dict[str, Any], index: int) -> tuple[int, ...]:
    if "taskIds" not in item or item.get("taskIds") is None:
        return ()
    raw = item.get("taskIds")
    if not isinstance(raw, list):
        raise TaskStoreValidationError(f"warnings[{index}].taskIds must be an array")
    ids: list[int] = []
    for task_index, value in enumerate(raw):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise TaskStoreValidationError(
                f"warnings[{index}].taskIds[{task_index}] must be a positive integer"
            )
        if value in ids:
            raise TaskStoreValidationError(
                f"warnings[{index}].taskIds repeats {value}"
            )
        ids.append(value)
    return tuple(ids)


def parse_warnings_raw(raw: Any) -> list[ParseWarning]:
    """Validate the top-level ``warnings`` array from decoded JSON."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TaskStoreValidationError("warnings must be an array")
    parsed: list[ParseWarning] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise TaskStoreValidationError(f"warnings[{index}] must be a JSON object")
        excerpt_raw = item.get("prdExcerpt")
        reason_raw = item.get("reason")
        if not isinstance(excerpt_raw, str) or not excerpt_raw.strip():
            raise TaskStoreValidationError(
                f"warnings[{index}].prdExcerpt must be a non-empty string"
            )
        if not isinstance(reason_raw, str) or not reason_raw.strip():
            raise TaskStoreValidationError(
                f"warnings[{index}].reason must be a non-empty string"
            )
        excerpt = normalize_prd_text(excerpt_raw.strip())
        parsed.append(
            ParseWarning(
                prd_excerpt=excerpt,
                reason=reason_raw.strip(),
                choices=_parse_warning_choices(item, index, excerpt),
                task_ids=_parse_warning_task_ids(item, index),
            )
        )
    return parsed


def extract_warnings_from_payload(payload: Any) -> list[ParseWarning]:
    """Return validated warnings; missing key is treated as ``[]``."""
    if not isinstance(payload, dict):
        return []
    if "warnings" not in payload:
        return []
    return parse_warnings_raw(payload.get("warnings"))


PARSE_WARNINGS_REL = Path(".cyclopsctl/tasks/parse-warnings")

_UNATTENDED_WARNINGS = (
    "accepted vagueness warnings because nobody was there to answer"
)


def _normalization_map(text: str) -> tuple[str, list[int]]:
    """Return normalized text and the raw index of each normalized character."""
    raw_of_newline: list[int] = []
    newline_chars: list[str] = []
    index = 0
    while index < len(text):
        if text.startswith("\r\n", index):
            newline_chars.append("\n")
            raw_of_newline.append(index)
            index += 2
        elif text[index] == "\r":
            newline_chars.append("\n")
            raw_of_newline.append(index)
            index += 1
        else:
            newline_chars.append(text[index])
            raw_of_newline.append(index)
            index += 1
    normalized = "".join(newline_chars)
    out_chars: list[str] = []
    out_raw: list[int] = []
    cursor = 0
    length = len(normalized)
    while cursor < length:
        line_start = cursor
        while cursor < length and normalized[cursor] != "\n":
            cursor += 1
        line_end = cursor
        kept = line_end
        while kept > line_start and normalized[kept - 1] in " \t":
            kept -= 1
        for position in range(line_start, kept):
            out_chars.append(normalized[position])
            out_raw.append(raw_of_newline[position])
        if cursor < length and normalized[cursor] == "\n":
            out_chars.append("\n")
            out_raw.append(raw_of_newline[cursor])
            cursor += 1
    return "".join(out_chars), out_raw


def replace_prd_excerpt(text: str, excerpt: str, replacement: str) -> tuple[str, bool]:
    """Replace every occurrence of ``excerpt`` in ``text``.

    Matching ignores trailing spaces on a line and ``CRLF`` versus ``LF``.
    Returns the new text and whether anything changed.
    """
    needle = normalize_prd_text(excerpt)
    if not needle:
        return text, False
    normalized, raw_of = _normalization_map(text)
    spans: list[tuple[int, int]] = []
    start = 0
    while True:
        found = normalized.find(needle, start)
        if found < 0:
            break
        end = found + len(needle)
        raw_start = raw_of[found]
        raw_end = raw_of[end] if end < len(raw_of) else len(text)
        spans.append((raw_start, raw_end))
        start = end
    if not spans:
        return text, False
    for raw_start, raw_end in reversed(spans):
        text = text[:raw_start] + replacement + text[raw_end:]
    return text, True


def apply_warning_choice(
    tasks: Sequence[dict[str, Any]],
    warning: dict[str, Any],
    choice: str,
) -> list[dict[str, Any]]:
    """Put ``choice`` into the tasks that quote the warning or are listed on it."""
    excerpt = str(warning.get("prdExcerpt") or "")
    listed = {int(task_id) for task_id in warning.get("taskIds") or []}
    updated: list[dict[str, Any]] = []
    for task in tasks:
        copy = dict(task)
        for field in _TASK_TEXT_FIELDS:
            value = copy.get(field)
            if isinstance(value, str):
                replaced, _changed = replace_prd_excerpt(value, excerpt, choice)
                copy[field] = replaced
        task_id = copy.get("id")
        if isinstance(task_id, int) and not isinstance(task_id, bool) and task_id in listed:
            details = str(copy.get("details") or "")
            if choice not in details:
                details = details.rstrip()
                copy["details"] = (
                    f"{details}\n\nDecision: {choice}".strip()
                    if details
                    else f"Decision: {choice}"
                )
        updated.append(copy)
    return updated


def _read_warning_line(prompt: str) -> str:
    print(prompt, file=sys.stderr, end="", flush=True)
    return sys.stdin.readline()


def _ask_warning_choice(
    index: int,
    total: int,
    warning: dict[str, Any],
    read_line: Callable[[str], str],
) -> str | None:
    """Return the replacement sentence, or None to leave the PRD sentence.

    Raises ``ParseCancelled`` when the operator cancels or the stream ends.
    """
    choices = [str(choice) for choice in warning.get("choices") or []]
    excerpt = str(warning.get("prdExcerpt") or "")
    reason = str(warning.get("reason") or "")
    print(f"{index}/{total}. {excerpt}", file=sys.stderr)
    print(f"   {reason}", file=sys.stderr)
    for number, choice in enumerate(choices, start=1):
        print(f"   {number}) {choice}", file=sys.stderr)
    leave_number = len(choices) + 1
    cancel_number = len(choices) + 2
    print(f"   {leave_number}) Leave it as written", file=sys.stderr)
    print(f"   {cancel_number}) Cancel the parse", file=sys.stderr)
    while True:
        line = read_line(f"   Choice [{leave_number}]: ")
        if line == "":
            raise ParseCancelled(
                "parse cancelled: vagueness warnings were not accepted"
            )
        picked = line.strip().lower()
        if picked in {"", "y", "yes"}:
            print("   Using: Leave it as written", file=sys.stderr)
            return None
        if picked in {"n", "no", "cancel"}:
            raise ParseCancelled(
                "parse cancelled: vagueness warnings were not accepted"
            )
        if picked.isdigit():
            number = int(picked)
            if 1 <= number <= len(choices):
                chosen = choices[number - 1]
                print(f"   Using: {chosen}", file=sys.stderr)
                return chosen
            if number == leave_number:
                print("   Using: Leave it as written", file=sys.stderr)
                return None
            if number == cancel_number:
                raise ParseCancelled(
                    "parse cancelled: vagueness warnings were not accepted"
                )
        print(
            f"   Enter a number from 1 to {cancel_number}.",
            file=sys.stderr,
        )


def _leave_warning_records(
    warnings: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    return [{**dict(warning), "decision": "leave"} for warning in warnings]


def resolve_parse_warnings(
    warnings: Sequence[dict[str, Any]],
    tasks: list[dict[str, Any]],
    *,
    prd_text: str,
    assume_yes: bool,
    stdin_is_tty: bool | None = None,
    read_line: Callable[[str], str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """Ask one question per warning, then keep the parsed tasks.

    A picked answer replaces that PRD sentence and the same words in the tasks
    that quote it or list it in ``taskIds``. Leave-it-as-written saves the
    queue without editing. Cancel raises ``ParseCancelled`` before any save.

    ``--yes`` and a non-TTY leave every warning as written and do not ask.
    Returns recorded warnings, tasks, and the new PRD text when it changed.
    """
    if not warnings:
        return [], tasks, None
    interactive = sys.stdin.isatty() if stdin_is_tty is None else stdin_is_tty
    if assume_yes or not interactive:
        for index, warning in enumerate(warnings, start=1):
            print(f"{index}. {warning.get('prdExcerpt', '')}", file=sys.stderr)
            print(f"   {warning.get('reason', '')}", file=sys.stderr)
        _log_parse_progress(_UNATTENDED_WARNINGS)
        return _leave_warning_records(warnings), tasks, None

    reader = read_line or _read_warning_line
    recorded: list[dict[str, Any]] = []
    updated_tasks = tasks
    updated_prd = prd_text
    prd_changed = False
    total = len(warnings)
    for index, warning in enumerate(warnings, start=1):
        choice = _ask_warning_choice(index, total, warning, reader)
        record = dict(warning)
        if choice is None:
            record["decision"] = "leave"
        else:
            record["decision"] = "choice"
            record["choice"] = choice
            replaced, changed = replace_prd_excerpt(
                updated_prd,
                str(warning.get("prdExcerpt") or ""),
                choice,
            )
            if changed:
                updated_prd = replaced
                prd_changed = True
            updated_tasks = apply_warning_choice(updated_tasks, warning, choice)
        recorded.append(record)
    return recorded, updated_tasks, updated_prd if prd_changed else None


def _write_prd_preserving_newlines(path: Path, updated_lf: str) -> None:
    """Write ``updated_lf`` without flipping the file's existing newline style."""
    disk = path.read_bytes()
    newline = "\r\n" if b"\r\n" in disk else "\n"
    payload = updated_lf.replace("\r\n", "\n").replace("\n", newline)
    write_atomic(path, payload, newline="")


def write_accepted_parse_warnings(
    project_root: Path,
    *,
    tag: str,
    prd: Path,
    warnings: Sequence[dict[str, Any]],
) -> Path:
    """Overwrite ``.cyclopsctl/tasks/parse-warnings/<tag>.json`` for this tag."""
    from cyclopsctl.tasks.tag_filename import sanitize_tag_filename

    directory = project_root.resolve() / PARSE_WARNINGS_REL
    path = directory / f"{sanitize_tag_filename(tag)}.json"
    try:
        prd_value = prd.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        prd_value = str(prd.resolve())
    payload = {
        "prd": prd_value,
        "tag": tag,
        "accepted": True,
        "warnings": [dict(item) for item in warnings],
    }
    write_atomic(
        path,
        json.dumps(payload, indent=2) + "\n",
    )
    return path


def filter_warnings_by_prd(
    warnings: Sequence[ParseWarning],
    prd_content: str,
) -> list[ParseWarning]:
    """Drop warnings whose excerpt is not a substring of the PRD."""
    prd_norm = normalize_prd_text(prd_content)
    kept: list[ParseWarning] = []
    for warning in warnings:
        excerpt_norm = normalize_prd_text(warning.prd_excerpt)
        if excerpt_norm in prd_norm:
            kept.append(warning)
    return kept


def _phase_names_from_payload(payload: Any) -> list[str] | None:
    """Return ordered phase names, or None when the payload has no phases key."""
    if not isinstance(payload, dict) or "phases" not in payload:
        return None
    raw = payload.get("phases")
    if not isinstance(raw, list) or not raw:
        raise TaskStoreValidationError("phases must be a non-empty array of phase names")
    names: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if isinstance(item, dict):
            item = item.get("name")
        if not isinstance(item, str) or not item.strip():
            raise TaskStoreValidationError(
                f"phases[{index}] must be a non-empty phase name"
            )
        name = item.strip()
        if name in seen:
            raise TaskStoreValidationError(f"duplicate phase name {name!r}")
        seen.add(name)
        names.append(name)
    return names


def interpret_parse_response(
    response_text: str,
    *,
    project_root: Path | None = None,
    cloud_config: CloudConfig | None = None,
    prd_content: str | None = None,
) -> tuple[
    list[dict[str, Any]],
    list[str] | None,
    CloudAssessment | None,
    list[dict[str, Any]],
]:
    """Extract tasks, optional phase names, cloud assessment, and warnings from a reply."""
    json_text = extract_json_text(response_text)
    try:
        payload = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise ParsePrdError(f"invalid JSON in agent response: {exc}") from exc
    try:
        assessment = extract_cloud_assessment_from_payload(payload)
        warnings = extract_warnings_from_payload(payload)
        tasks = parse_tasks_payload(payload, project_root=project_root)
        phases = _phase_names_from_payload(payload)
    except TaskStoreValidationError as exc:
        raise ParsePrdError(str(exc)) from exc
    marking = cloud_config if cloud_config is not None else CloudConfig(mark_tasks=False)
    validate_cloud_marking(tasks, assessment, marking)
    if prd_content is not None:
        warnings = filter_warnings_by_prd(warnings, prd_content)
    return tasks, phases, assessment, [w.to_dict() for w in warnings]


def _phases_config_for_names(tag: str, names: Sequence[str]) -> PhasesConfig:
    phases = tuple(
        PhaseDefinition(
            name=name,
            gate=PhaseGate(id=f"G{index}", replan=True),
        )
        for index, name in enumerate(names)
    )
    return PhasesConfig(tag=tag, phases=phases)


def _task_has_phase(task: dict[str, Any]) -> bool:
    phase = task.get("phase")
    return isinstance(phase, str) and bool(phase.strip())


def enforce_phase_rules(
    tasks: list[dict[str, Any]],
    phase_names: list[str] | None,
    *,
    tag: str,
    phases_config: PhasesConfig | None = None,
    allow_phases: bool = True,
) -> None:
    """Reject unknown task phases and dependencies that point at a later phase."""
    if not allow_phases and (phase_names or any(_task_has_phase(task) for task in tasks)):
        raise ParsePrdError(
            "phase rules disabled: phases and task phase fields are not allowed for this parse"
        )
    config = phases_config
    if config is None and phase_names:
        config = _phases_config_for_names(tag, phase_names)
    if config is None:
        if any(isinstance(task.get("phase"), str) and str(task.get("phase")).strip() for task in tasks):
            raise ParsePrdError(
                "tasks include phase but the response has no phases array"
            )
        return
    errors = validate_phased_tasks(config, tasks)
    if errors:
        raise ParsePrdError("; ".join(errors))


def _default_phases_document_entry(names: Sequence[str]) -> dict[str, Any]:
    return {
        "phases": [
            {"name": name, "gate": {"id": f"G{index}", "replan": True}}
            for index, name in enumerate(names)
        ]
    }


def write_default_phases_if_absent(
    project_root: Path,
    *,
    tag: str,
    phase_names: Sequence[str],
) -> bool:
    """Write G0, G1, … gates for ``tag`` when ``phases.json`` has no entry yet.

    Returns True when a new tag entry was written. Existing tag entries are left
    unchanged. ``replan`` is true and ``mechanical`` is omitted.
    """
    path = resolve_phases_json_path(project_root)
    with task_store_lock(path):
        document: dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ParsePrdError(f"phases file contains invalid JSON: {path}") from exc
            if not isinstance(loaded, dict):
                raise ParsePrdError(f"phases file must be a JSON object: {path}")
            document = loaded
        if tag in document:
            return False
        document[tag] = _default_phases_document_entry(phase_names)
        write_atomic(path, json.dumps(document, indent=2) + "\n")
        return True


def remap_tasks_for_append(
    existing: list[dict[str, Any]],
    new_tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Offset appended task ids and in-batch dependencies after existing tasks."""
    if not existing:
        return new_tasks

    offset = max(int(task["id"]) for task in existing)
    id_map = {str(index): str(index + offset) for index in range(1, len(new_tasks) + 1)}
    remapped: list[dict[str, Any]] = []
    for task in new_tasks:
        copy = dict(task)
        copy["id"] = int(task["id"]) + offset
        remapped_deps: list[str] = []
        for dep in task.get("dependencies", []) or []:
            dep_str = str(dep)
            remapped_deps.append(id_map.get(dep_str, dep_str))
        copy["dependencies"] = remapped_deps
        remapped.append(copy)
    return existing + remapped


def persist_parsed_tasks(
    store: TaskStore,
    tasks: list[dict[str, Any]],
    *,
    tag: str,
    append: bool,
) -> None:
    """Write validated tasks to native storage (replace or append)."""
    store.ensure_native_layout()
    if append:
        try:
            existing = store.load_tag_tasks(tag)
        except Exception:
            existing = []
        merged = remap_tasks_for_append(existing, tasks)
        store.save_tag_tasks(merged, tag=tag, merge=True)
    else:
        store.save_tag_tasks(tasks, tag=tag, merge=True)


def _resolve_api_key(explicit: str | None) -> str:
    key = explicit or os.environ.get("CURSOR_API_KEY", "").strip()
    if not key:
        raise ParsePrdError(
            "CURSOR_API_KEY is required for native PRD parsing "
            "(set it in the environment or project .env)"
        )
    return key


def _call_parse_agent_once(
    *,
    project_root: Path,
    prompt: str,
    model: ModelSelection,
    api_key: str,
    create_agent: CreateAgentFn | None,
    send_fn: SendFn | None,
    wait_fn: WaitFn | None,
) -> str:
    agent = create_local_agent(
        model=model,
        project_root=project_root,
        api_key=api_key,
        create_agent=create_agent,
    )
    captured_run: dict[str, Any] = {}

    def _capturing_send(agent_obj: Any, prompt_text: str) -> Any:
        run = invoke_send(agent_obj, prompt_text, send_fn)
        captured_run["run"] = run
        return run

    progress = bootstrap_progress_writer(_log_parse_progress)
    try:
        result = send_and_wait(
            agent,
            prompt,
            phase="parse-prd",
            send_fn=_capturing_send,
            wait_fn=wait_fn,
            on_activity=progress,
        )
    except AgentRunError:
        raise
    finally:
        progress.flush()
        close = getattr(agent, "close", None)
        if callable(close):
            close()

    response = joined_assistant_text(captured_run.get("run")).strip()
    if not response:
        response = (result.result or "").strip()
    if not response:
        raise ParsePrdError("agent completed without returning task JSON")
    return response


def _call_parse_agent(
    *,
    project_root: Path,
    prompt: str,
    parse_model: str,
    api_key: str,
    create_agent: CreateAgentFn | None,
    send_fn: SendFn | None,
    wait_fn: WaitFn | None,
    list_models: Callable[..., list[SDKModel]] | None,
) -> str:
    candidates = bootstrap_model_attempt_chain(
        parse_model,
        api_key=api_key,
        list_models=list_models,
        grok_effort="xhigh",
    )
    last_exc: AgentRunError | None = None
    for index, model in enumerate(candidates):
        try:
            return _call_parse_agent_once(
                project_root=project_root,
                prompt=prompt,
                model=model,
                api_key=api_key,
                create_agent=create_agent,
                send_fn=send_fn,
                wait_fn=wait_fn,
            )
        except AgentRunError as exc:
            last_exc = exc
            remaining = candidates[index + 1 :]
            if should_fallback_bootstrap_model(
                exc, attempted=model, remaining=remaining
            ):
                _log_parse_progress(
                    f"{model.id} unavailable; retrying with {remaining[0].id}"
                )
                continue
            raise ParsePrdError(str(exc)) from exc
    if last_exc is not None:
        raise ParsePrdError(str(last_exc)) from last_exc
    raise ParsePrdError("no bootstrap model candidates available")


def parse_prd_with_cursor(
    project_root: Path,
    prd_path: Path,
    *,
    tag: str | None = None,
    append: bool = False,
    config: ParsePrdConfig | None = None,
    create_agent: CreateAgentFn | None = None,
    send_fn: SendFn | None = None,
    wait_fn: WaitFn | None = None,
    list_models: Callable[..., list[SDKModel]] | None = None,
) -> ParsePrdResult:
    """
    Parse a PRD into native task storage using the Cursor SDK.

    On invalid JSON or schema failure, retries once with a repair prompt.
    Writes ``last-parsed-prd.json`` only after successful persistence.
    """
    cfg = config or ParsePrdConfig()
    resolved_root = project_root.resolve()
    resolved_prd = prd_path.resolve()
    if not resolved_prd.is_file():
        raise ParsePrdError(f"PRD file not found: {resolved_prd}")

    prd_content = resolved_prd.read_text(encoding="utf-8")
    if not prd_content.strip():
        raise ParsePrdError(f"PRD file is empty: {resolved_prd}")

    store = TaskStore(resolved_root, backend="native")
    active_tag = tag or store.current_tag() or DEFAULT_TAG

    api_key = _resolve_api_key(cfg.api_key)
    candidates = bootstrap_model_attempt_chain(
        cfg.parse_model,
        api_key=api_key,
        list_models=list_models,
        grok_effort="xhigh",
    )
    primary = candidates[0] if candidates else resolve_parse_model(
        cfg.parse_model,
        api_key=api_key,
        list_models=list_models,
        log_fn=_log_parse_progress,
    )
    chain_note = (
        f" → {candidates[1].id} fallback"
        if len(candidates) > 1
        else ""
    )

    cap_part = (
        f", max {cfg.max_tasks} tasks"
        if cfg.max_tasks is not None and cfg.max_tasks > 0
        else ", model-chosen task count"
    )
    _log_parse_progress(
        f"parsing {resolved_prd.name} into tag {active_tag!r} "
        f"(model={primary.id}{cap_part}{chain_note})"
    )

    prompt = render_parse_prd_prompt(
        prd_content=prd_content,
        max_tasks=cfg.max_tasks,
        mark_tasks=cfg.mark_tasks,
        cloud_max_tasks=cfg.cloud_max_tasks,
        allow_phases=cfg.allow_phases,
    )
    response = _call_parse_agent(
        project_root=resolved_root,
        prompt=prompt,
        parse_model=cfg.parse_model,
        api_key=api_key,
        create_agent=create_agent,
        send_fn=send_fn,
        wait_fn=wait_fn,
        list_models=list_models,
    )

    existing_phases = load_phases_definitions(resolved_root, active_tag)
    cloud_marking = CloudConfig(
        mark_tasks=cfg.mark_tasks,
        max_tasks=cfg.cloud_max_tasks,
    )
    cloud_assessment: CloudAssessment | None = None

    def _accept(
        response_text: str,
    ) -> tuple[list[dict[str, Any]], list[str] | None, list[dict[str, Any]]]:
        nonlocal cloud_assessment
        tasks, phase_names, cloud_assessment, warnings = interpret_parse_response(
            response_text,
            project_root=resolved_root,
            cloud_config=cloud_marking,
            prd_content=prd_content,
        )
        ignore_new_phases = append and existing_phases is not None
        if ignore_new_phases and phase_names:
            _log_parse_progress(
                f"ignoring phases from parse output; tag {active_tag!r} "
                "already has phase definitions"
            )
            phase_names = None
        validation_config = existing_phases if ignore_new_phases or (
            existing_phases is not None and not phase_names
        ) else None
        if existing_phases is not None and phase_names and not append:
            validation_config = existing_phases
            phase_names = None
        enforce_phase_rules(
            tasks,
            phase_names,
            tag=active_tag,
            phases_config=validation_config,
            allow_phases=cfg.allow_phases,
        )
        return tasks, phase_names, warnings

    try:
        tasks, phase_names, warnings = _accept(response)
    except ParsePrdError as first_error:
        _log_parse_progress("invalid JSON from agent; retrying once with repair prompt")
        repair_prompt = render_repair_prompt(
            invalid_response=response,
            error_message=str(first_error),
            allow_phases=cfg.allow_phases,
        )
        repair_response = _call_parse_agent(
            project_root=resolved_root,
            prompt=repair_prompt,
            parse_model=cfg.parse_model,
            api_key=api_key,
            create_agent=create_agent,
            send_fn=send_fn,
            wait_fn=wait_fn,
            list_models=list_models,
        )
        try:
            tasks, phase_names, warnings = _accept(repair_response)
        except ParsePrdError as second_error:
            raise ParsePrdError(
                f"PRD parse failed after repair retry: {second_error}"
            ) from second_error

    warnings, tasks, new_prd = resolve_parse_warnings(
        warnings,
        tasks,
        prd_text=prd_content,
        assume_yes=cfg.assume_yes,
    )
    if phase_names and cfg.allow_phases:
        write_default_phases_if_absent(
            resolved_root,
            tag=active_tag,
            phase_names=phase_names,
        )
    persist_parsed_tasks(store, tasks, tag=active_tag, append=append)
    if new_prd is not None:
        _write_prd_preserving_newlines(resolved_prd, new_prd)
        from cyclopsctl.prd_capabilities import refresh_capability_prd_hash

        refresh_capability_prd_hash(resolved_root, active_tag, resolved_prd)
    if warnings:
        write_accepted_parse_warnings(
            resolved_root,
            tag=active_tag,
            prd=resolved_prd,
            warnings=warnings,
        )
    write_last_parsed_prd(resolved_root, resolved_prd, tag=active_tag)
    if cloud_assessment is not None:
        _log_parse_progress(
            "cloudAssessment: "
            f"useful={cloud_assessment.useful}, reason={cloud_assessment.reason!r}"
        )
    _log_parse_progress(f"saved {len(tasks)} tasks to tag {active_tag!r}")
    return ParsePrdResult(cloud_assessment=cloud_assessment)
