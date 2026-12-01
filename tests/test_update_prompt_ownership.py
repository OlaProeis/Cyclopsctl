"""Template policy: cyclopsctl owns per-task status and git commits."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = REPO_ROOT / "src" / "cyclopsctl" / "templates"

UPDATE_PROMPT_PATHS = (
    REPO_ROOT / "update-handover-prompt.md",
    TEMPLATES_DIR / "update-handover-prompt.md",
    TEMPLATES_DIR / "workflow-update-handover-prompt.md",
)

IMPLEMENTATION_CONTEXT = TEMPLATES_DIR / "workflow-ai-context.md"

_SET_STATUS_RUN_RE = re.compile(
    r"cyclopsctl\s+tasks\s+set-status\s+--id=",
    re.IGNORECASE,
)
_FORBIDS_SET_STATUS_RE = re.compile(
    r"do not.*cyclopsctl\s+tasks\s+set-status",
    re.IGNORECASE | re.DOTALL,
)
_FORBIDS_COMMIT_RE = re.compile(
    r"do not.*git\s+commit",
    re.IGNORECASE | re.DOTALL,
)
_IMPLEMENTATION_FORBIDS_COMMIT_RE = re.compile(
    r"DO NOT:.{0,80}git\s+commit",
    re.IGNORECASE | re.DOTALL,
)


@pytest.mark.parametrize("path", UPDATE_PROMPT_PATHS, ids=lambda p: p.name)
def test_update_prompts_forbid_set_status_and_commit(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert _FORBIDS_SET_STATUS_RE.search(text), f"{path}: must forbid cyclopsctl tasks set-status"
    assert _FORBIDS_COMMIT_RE.search(text), f"{path}: must forbid git commit"
    assert not _SET_STATUS_RUN_RE.search(text), (
        f"{path}: must not include a runnable set-status example"
    )


def test_implementation_prompt_forbids_commit() -> None:
    text = IMPLEMENTATION_CONTEXT.read_text(encoding="utf-8")
    assert _IMPLEMENTATION_FORBIDS_COMMIT_RE.search(text), (
        "workflow-ai-context.md must forbid git commit in Implementation Phase Rules"
    )