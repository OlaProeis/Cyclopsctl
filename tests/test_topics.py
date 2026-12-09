"""Topic frontmatter parser and file loader."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from cyclopsctl.topics import (
    TOPIC_INDEX_END,
    TOPIC_INDEX_START,
    TopicFile,
    generate_topic_index_block,
    load_all_topics,
    load_topic,
    parse_topic_frontmatter,
    read_topic_index,
    rewrite_topic_index_file,
    resolve_topics,
    write_topic_index,
)

_WELL_FORMED = """\
---
id: desk
description: Desk queue and the Windows TUI
paths: src/cyclopsctl/desk.py, src/cyclopsctl/desk_tui.py
tags: desk, tui
---

Sentences an agent needs before editing those paths.
"""


def test_well_formed_topic_returns_all_fields() -> None:
    topic = parse_topic_frontmatter(_WELL_FORMED, "desk")
    assert topic.error is None
    assert topic.id == "desk"
    assert topic.description == "Desk queue and the Windows TUI"
    assert topic.paths == [
        "src/cyclopsctl/desk.py",
        "src/cyclopsctl/desk_tui.py",
    ]
    assert topic.tags == ["desk", "tui"]
    assert topic.body == "\nSentences an agent needs before editing those paths.\n"
    assert topic.char_count == len(_WELL_FORMED)


def test_id_not_matching_filename_stem_sets_error() -> None:
    topic = parse_topic_frontmatter(_WELL_FORMED, "phases")
    assert topic.error is not None
    assert "filename stem" in topic.error


def test_missing_paths_key_sets_error() -> None:
    text = """\
---
id: desk
description: Desk queue and the Windows TUI
---

Body
"""
    topic = parse_topic_frontmatter(text, "desk")
    assert topic.error is not None
    assert "paths" in topic.error


def test_unknown_key_sets_error() -> None:
    text = """\
---
id: desk
description: Desk queue and the Windows TUI
paths: src/foo.py
extra: nope
---

Body
"""
    topic = parse_topic_frontmatter(text, "desk")
    assert topic.error is not None
    assert "unknown" in topic.error


def test_paths_with_parent_traversal_sets_error() -> None:
    text = """\
---
id: desk
description: Desk queue and the Windows TUI
paths: src/../secret.py
---

Body
"""
    topic = parse_topic_frontmatter(text, "desk")
    assert topic.error is not None
    assert ".." in topic.error


def test_absolute_path_in_paths_sets_error() -> None:
    text = """\
---
id: desk
description: Desk queue and the Windows TUI
paths: /etc/passwd
---

Body
"""
    topic = parse_topic_frontmatter(text, "desk")
    assert topic.error is not None
    assert "relative" in topic.error


def test_description_over_160_chars_sets_error() -> None:
    long_desc = "x" * 161
    text = f"""\
---
id: desk
description: {long_desc}
paths: src/foo.py
---

Body
"""
    topic = parse_topic_frontmatter(text, "desk")
    assert topic.error is not None
    assert "160" in topic.error


def test_tags_absent_returns_empty_list() -> None:
    text = """\
---
id: desk
description: Desk queue and the Windows TUI
paths: src/foo.py
---

Body
"""
    topic = parse_topic_frontmatter(text, "desk")
    assert topic.error is None
    assert topic.tags == []


def test_char_count_includes_full_file_including_frontmatter() -> None:
    topic = parse_topic_frontmatter(_WELL_FORMED, "desk")
    assert topic.char_count == len(_WELL_FORMED)


def test_load_all_topics_missing_directory_returns_empty(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-dir"
    assert load_all_topics(missing) == []


def test_load_all_topics_includes_errored_entries(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    good = topics_dir / "good.md"
    good.write_text(
        """\
---
id: good
description: OK topic
paths: src/a.py
---

Good body.
""",
        encoding="utf-8",
    )
    bad = topics_dir / "bad.md"
    bad.write_text(
        """\
---
id: bad
description: Missing paths on purpose
---

Bad body.
""",
        encoding="utf-8",
    )
    loaded = load_all_topics(topics_dir)
    assert len(loaded) == 2
    by_id = {t.id: t for t in loaded}
    assert by_id["good"].error is None
    assert by_id["bad"].error is not None


def test_load_topic_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "desk.md"
    path.write_text(_WELL_FORMED, encoding="utf-8")
    topic = load_topic(path)
    assert topic.error is None
    assert topic.id == "desk"


def _write_topic(
    topics_dir: Path,
    topic_id: str,
    *,
    description: str,
    paths: list[str],
    tags: list[str] | None = None,
    body: str = "Body.\n",
) -> None:
    tags_line = ""
    if tags:
        tags_line = f"\ntags: {', '.join(tags)}"
    text = f"""\
---
id: {topic_id}
description: {description}
paths: {', '.join(paths)}{tags_line}
---

{body}"""
    (topics_dir / f"{topic_id}.md").write_text(text, encoding="utf-8")


def test_resolve_path_overlap_selects_matching_topic_only(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(
        topics_dir,
        "alpha",
        description="Alpha module",
        paths=["src/cyclopsctl/desk.py"],
    )
    _write_topic(
        topics_dir,
        "beta",
        description="Beta module",
        paths=["src/cyclopsctl/loop.py"],
    )
    selected, dropped = resolve_topics(
        ["src/cyclopsctl/desk.py"],
        "",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == ["alpha"]
    assert dropped == []


def test_resolve_ranks_by_path_overlap_count(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(
        topics_dir,
        "b-wide",
        description="Two paths",
        paths=["src/a.py", "src/b.py"],
    )
    _write_topic(
        topics_dir,
        "a-narrow",
        description="One path",
        paths=["src/a.py"],
    )
    selected, dropped = resolve_topics(
        ["src/a.py", "src/b.py"],
        "",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == ["b-wide", "a-narrow"]
    assert dropped == []


def test_resolve_topics_per_task_limit_moves_second_to_dropped(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(topics_dir, "one", description="One", paths=["src/x.py"])
    _write_topic(topics_dir, "two", description="Two", paths=["src/x.py"])
    selected, dropped = resolve_topics(
        ["src/x.py"],
        "",
        "",
        "",
        topics_dir,
        topics_per_task=1,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == ["one"]
    assert dropped == ["two"]


def test_resolve_topic_over_per_file_char_limit_dropped(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    big_body = "x" * 500
    _write_topic(
        topics_dir,
        "big",
        description="Big body",
        paths=["src/match.py"],
        body=big_body,
    )
    _write_topic(
        topics_dir,
        "small",
        description="Small",
        paths=["src/match.py"],
        body="ok\n",
    )
    selected, dropped = resolve_topics(
        ["src/match.py"],
        "",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=200,
        topics_max_chars=10_000,
    )
    assert selected == ["small"]
    assert "big" in dropped


def test_resolve_topics_max_chars_budget_drops_remaining_matches(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    pad = "y" * 80
    _write_topic(
        topics_dir,
        "first",
        description="First",
        paths=["src/shared.py"],
        body=f"{pad}\n",
    )
    _write_topic(
        topics_dir,
        "second",
        description="Second",
        paths=["src/shared.py"],
        body=f"{pad}\n",
    )
    first_chars = load_topic(topics_dir / "first.md").char_count
    second_chars = load_topic(topics_dir / "second.md").char_count
    budget = first_chars + second_chars - 10
    selected, dropped = resolve_topics(
        ["src/shared.py"],
        "",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=budget,
    )
    assert selected == ["first"]
    assert dropped == ["second"]


def test_resolve_with_paths_ignores_tag_only_match(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(
        topics_dir,
        "tagged",
        description="Tagged only",
        paths=["src/other.py"],
        tags=["desk"],
    )
    selected, dropped = resolve_topics(
        ["src/cyclopsctl/desk.py"],
        "desk",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == []
    assert dropped == []


def test_resolve_empty_paths_tag_match(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(
        topics_dir,
        "desk",
        description="Desk queue",
        paths=["src/cyclopsctl/desk.py"],
        tags=["desk"],
    )
    selected, dropped = resolve_topics(
        [],
        "Improve desk queue",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == ["desk"]
    assert dropped == []


def test_resolve_empty_paths_no_match_returns_empty_lists(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(
        topics_dir,
        "cloud",
        description="Cloud executor",
        paths=["src/cloud.py"],
        tags=["cloud"],
    )
    selected, dropped = resolve_topics(
        [],
        "Unrelated work",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == []
    assert dropped == []


def test_resolve_stopword_only_overlap_scores_zero_no_match(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(
        topics_dir,
        "weak",
        description="the and for",
        paths=["src/none.py"],
    )
    selected, dropped = resolve_topics(
        [],
        "the only",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == []
    assert dropped == []


def test_resolve_errored_topic_goes_to_dropped(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    (topics_dir / "broken.md").write_text(
        """\
---
id: broken
description: Missing paths on purpose
---

Body
""",
        encoding="utf-8",
    )
    _write_topic(
        topics_dir,
        "good",
        description="Good topic",
        paths=["src/ok.py"],
    )
    selected, dropped = resolve_topics(
        ["src/ok.py"],
        "",
        "",
        "",
        topics_dir,
        topics_per_task=2,
        topic_max_chars=10_000,
        topics_max_chars=10_000,
    )
    assert selected == ["good"]
    assert "broken" in dropped


def _topic_file(
    topic_id: str,
    description: str,
    paths: list[str],
    *,
    error: str | None = None,
) -> TopicFile:
    return TopicFile(
        id=topic_id,
        description=description,
        paths=paths,
        tags=[],
        body="",
        char_count=0,
        error=error,
    )


def test_read_topic_index_returns_inner_content_when_markers_present() -> None:
    text = "\n".join(
        [
            "# AI Context",
            TOPIC_INDEX_START,
            "- `desk` — Desk queue. Paths: `src/a.py`",
            TOPIC_INDEX_END,
        ]
    )
    assert read_topic_index(text) == "- `desk` — Desk queue. Paths: `src/a.py`"


def test_read_topic_index_returns_none_when_markers_absent() -> None:
    assert read_topic_index("# AI Context\n\nNo markers.\n") is None


def test_generate_topic_index_block_matches_documented_format() -> None:
    topics = [
        _topic_file("beta", "Beta module", ["src/b.py"]),
        _topic_file("alpha", "Alpha module", ["src/a.py", "src/c.py"]),
        _topic_file("bad", "Broken", [], error="invalid"),
    ]
    block = generate_topic_index_block(topics)
    assert block == "\n".join(
        [
            TOPIC_INDEX_START,
            "- `alpha` — Alpha module. Paths: `src/a.py`, `src/c.py`",
            "- `beta` — Beta module. Paths: `src/b.py`",
            TOPIC_INDEX_END,
        ]
    )


def _minimal_policy_form(*, conventions_body: str = "modularity", include_markers: bool = False) -> str:
    lines = [
        "# AI Context",
        "",
        "## Start here",
        "",
        "topic one",
        "",
        "## Conventions",
        "",
        conventions_body,
        "",
        "## Tech Stack",
        "",
        "Python",
        "",
    ]
    if include_markers:
        stack_idx = lines.index("## Tech Stack")
        lines[stack_idx:stack_idx] = [
            TOPIC_INDEX_START,
            "- old line",
            TOPIC_INDEX_END,
            "",
        ]
    return "\n".join(lines)


def test_write_topic_index_replaces_existing_markers_on_policy_form() -> None:
    text = _minimal_policy_form(include_markers=True)
    topics = [_topic_file("desk", "Desk queue", ["src/desk.py"])]
    out = write_topic_index(text, topics)
    assert "- old line" not in out
    assert "- `desk` — Desk queue. Paths: `src/desk.py`" in out
    assert read_topic_index(out) == "- `desk` — Desk queue. Paths: `src/desk.py`"


def test_write_topic_index_inserts_after_conventions_when_markers_missing() -> None:
    text = _minimal_policy_form()
    topics = [_topic_file("loop", "Run loop", ["src/loop.py"])]
    out = write_topic_index(text, topics)
    conv_idx = out.index("## Conventions")
    stack_idx = out.index("## Tech Stack")
    between = out[conv_idx:stack_idx]
    assert TOPIC_INDEX_START in between
    assert "- `loop` — Run loop. Paths: `src/loop.py`" in between


def test_write_topic_index_appends_at_end_when_no_conventions_heading() -> None:
    text = "\n".join(
        [
            "# AI Context",
            "",
            "## Start here",
            "",
            "only start",
            "",
        ]
    )
    topics = [_topic_file("solo", "Solo topic", ["src/solo.py"])]
    out = write_topic_index(text, topics)
    assert out.endswith(
        "\n".join(
            [
                TOPIC_INDEX_START,
                "- `solo` — Solo topic. Paths: `src/solo.py`",
                TOPIC_INDEX_END,
                "",
            ]
        )
    )


def test_write_topic_index_leaves_old_form_unchanged_without_markers() -> None:
    text = "\n".join(
        [
            "# AI Context",
            "",
            "## Conventions",
            "",
            "legacy",
            "",
        ]
    )
    topics = [_topic_file("x", "X", ["src/x.py"])]
    assert write_topic_index(text, topics) == text


def test_rewrite_topic_index_file_writes_when_changed(tmp_path: Path) -> None:
    ai_context = tmp_path / "ai-context.md"
    ai_context.write_text(_minimal_policy_form(), encoding="utf-8")
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(topics_dir, "alpha", description="Alpha", paths=["src/a.py"])
    assert rewrite_topic_index_file(ai_context, topics_dir) is True
    assert "- `alpha` — Alpha. Paths: `src/a.py`" in ai_context.read_text(encoding="utf-8")


def test_rewrite_topic_index_file_false_when_unchanged(tmp_path: Path) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(topics_dir, "alpha", description="Alpha", paths=["src/a.py"])
    text = write_topic_index(
        _minimal_policy_form(),
        [load_topic(topics_dir / "alpha.md")],
    )
    ai_context = tmp_path / "ai-context.md"
    ai_context.write_text(text, encoding="utf-8")
    assert rewrite_topic_index_file(ai_context, topics_dir) is False


def test_rewrite_topic_index_file_false_when_file_missing(tmp_path: Path) -> None:
    ai_context = tmp_path / "missing.md"
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    assert rewrite_topic_index_file(ai_context, topics_dir) is False


def test_resolve_logs_when_topics_attached_or_dropped(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    topics_dir = tmp_path / "topics"
    topics_dir.mkdir()
    _write_topic(topics_dir, "alpha", description="Alpha", paths=["src/a.py"])
    with caplog.at_level(logging.INFO):
        resolve_topics(
            ["src/a.py"],
            "",
            "",
            "",
            topics_dir,
            topics_per_task=2,
            topic_max_chars=10_000,
            topics_max_chars=10_000,
            task_id="42",
        )
    assert any(
        "Attached topics task=42" in record.getMessage() for record in caplog.records
    )