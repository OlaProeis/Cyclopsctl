"""Topic frontmatter parser and file loader."""

from __future__ import annotations

from pathlib import Path

from cyclopsctl.topics import load_all_topics, load_topic, parse_topic_frontmatter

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