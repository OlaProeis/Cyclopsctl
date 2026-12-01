"""Path overlap and exclusivity helpers (parallel PRD task 7)."""

from __future__ import annotations

import pytest

from cyclopsctl.tasks.paths import (
    is_exclusive,
    normalize_task_paths,
    paths_overlap,
    task_paths_overlap_any,
    validate_normalize_path_entry,
)
from cyclopsctl.tasks.store import TaskStoreValidationError


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("src", "src", True),
        ("src/foo.py", "src/foo.py", True),
        ("src", "src/foo.py", True),
        ("src/foo.py", "src", True),
        ("src/app.py", "src/app2.py", False),
        ("docs", "src/app.py", False),
    ],
)
def test_paths_overlap_entry_cases(left: str, right: str, expected: bool) -> None:
    assert paths_overlap(left, right) is expected
    assert paths_overlap([left], [right]) is expected


def test_paths_overlap_across_lists() -> None:
    assert paths_overlap(["src/a.py", "tests/"], ["docs/readme.md"]) is False
    assert paths_overlap(["src/a.py", "tests/"], ["src/a.py", "other/x.py"]) is True
    assert paths_overlap(["src"], ["lib/util.py", "src/module/x.py"]) is True


def test_task_paths_overlap_any_against_set() -> None:
    candidate = ["src/foo.py", "tests/test_foo.py"]
    batch = [
        ["src/bar.py"],
        ["docs/index.md"],
    ]
    assert task_paths_overlap_any(candidate, batch) is False

    batch_with_touch = [
        ["src/bar.py"],
        ["src/foo.py"],
    ]
    assert task_paths_overlap_any(candidate, batch_with_touch) is True


@pytest.mark.parametrize(
    "task",
    [
        {"id": 1, "title": "no key"},
        {"id": 2, "title": "empty", "paths": []},
    ],
)
def test_is_exclusive_when_missing_or_empty(task: dict) -> None:
    assert is_exclusive(task) is True


def test_is_exclusive_when_paths_present() -> None:
    assert is_exclusive({"id": 3, "paths": ["src/a.py"]}) is False


def test_is_exclusive_non_list_paths_is_not_exclusive() -> None:
    assert is_exclusive({"id": 4, "paths": "src/a.py"}) is False


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret.py",
        "C:/Windows/foo.py",
        "/etc/passwd",
        "src\\bad.py",
        ".env",
        ".env/local",
        ".cyclopsctl/tasks/tasks.json",
    ],
)
def test_path_normalization_rejects_forbidden_entries(bad_path: str) -> None:
    with pytest.raises(TaskStoreValidationError):
        validate_normalize_path_entry(bad_path, task_id="1", index=0)


def test_normalize_task_paths_dedupes_and_strips_trailing_slash() -> None:
    paths = normalize_task_paths(
        ["src/a.py", "src/a.py", "src/b.py/", "docs/readme.md"],
        task_id=1,
        required=True,
    )
    assert paths == ["src/a.py", "src/b.py", "docs/readme.md"]