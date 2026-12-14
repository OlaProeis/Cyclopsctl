"""Pre-parse phase and cloud capability scan."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyclopsctl.cli import _build_parser
from cyclopsctl.config import CloudConfig
from cyclopsctl.prd_capabilities import (
    CAPABILITY_CHOICES_REL,
    CapabilityChoice,
    PrdCapabilityError,
    cloud_config_for_replan,
    load_capability_choice,
    resolve_prd_capabilities,
    save_capability_choice,
    scan_prd_text,
)


def _write_prd(root: Path, text: str) -> Path:
    path = root / "prd.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_plain_prd_has_no_capability_signals() -> None:
    scan = scan_prd_text("# PRD: Widget\n\nBuild a CLI. Mention the implementation phase once.\n")
    assert scan.phases is False
    assert scan.cloud is False
    assert scan.iteration is False


def test_iteration_heading_is_detected() -> None:
    scan = scan_prd_text("# PRD\n\n### Iteration\n\nImprove the score each round.\n")
    assert scan.iteration is True
    assert "Iteration" in scan.iteration_evidence


def test_fenced_iteration_heading_is_ignored() -> None:
    scan = scan_prd_text("# PRD\n\n```\n### Iteration\nleaderboard\n```\n\nShip.\n")
    assert scan.iteration is False


def test_leaderboard_matches_iteration() -> None:
    scan = scan_prd_text("# PRD\n\nTrack results on the leaderboard.\n")
    assert scan.iteration is True
    assert "leaderboard" in scan.iteration_evidence


def test_bare_score_does_not_match_iteration() -> None:
    scan = scan_prd_text("# PRD\n\nRaise the score when possible.\n")
    assert scan.iteration is False


def test_tests_must_pass_does_not_match_iteration() -> None:
    scan = scan_prd_text("# PRD\n\nThe tests must pass.\n")
    assert scan.iteration is False


def test_score_loop_heading_is_detected() -> None:
    scan = scan_prd_text("# PRD\n\n## Score loop\n\nImprove each round.\n")
    assert scan.iteration is True
    assert "Score loop" in scan.iteration_evidence


@pytest.mark.parametrize(
    "body,needle",
    [
        ("Track the best score over time.\n", "best score"),
        ("We run a score loop until done.\n", "score loop"),
        ("Keep improving until the score stabilizes.\n", "until the score"),
        ("Tune until the metric is flat.\n", "until the metric"),
        ("We maximize the score each attempt.\n", "maximize the score"),
        ("We minimise the metric each attempt.\n", "minimise the metric"),
        ("We minimize the metric over runs.\n", "minimize the metric"),
    ],
)
def test_iteration_keyword_line_patterns_match(body: str, needle: str) -> None:
    scan = scan_prd_text(f"# PRD\n\n{body}")
    assert scan.iteration is True
    assert needle in scan.iteration_evidence


def test_fenced_iteration_keyword_lines_are_ignored() -> None:
    scan = scan_prd_text(
        "# PRD\n\n```\nbest score\nleaderboard\nmaximize the score\n```\n\nShip.\n"
    )
    assert scan.iteration is False


def test_phases_heading_is_detected() -> None:
    scan = scan_prd_text("# PRD\n\n## Phases\n\n1. orient\n2. build\n")
    assert scan.phases is True
    assert "Phases" in scan.phase_evidence


def test_two_phase_headings_are_detected() -> None:
    scan = scan_prd_text("# PRD\n\n## Phase 1: Orient\n\nWork.\n\n## Phase 2: Build\n\nMore.\n")
    assert scan.phases is True


def test_one_phase_mention_is_not_a_phase_list() -> None:
    scan = scan_prd_text("# PRD: Phase 4\n\nShip the widget.\n")
    assert scan.phases is False


def test_fenced_phase_list_is_ignored() -> None:
    scan = scan_prd_text("# PRD\n\n```\n## Phase 1: Orient\n## Phase 2: Build\n```\n\nBuild the app.\n")
    assert scan.phases is False


def test_browser_pass_is_a_cloud_check() -> None:
    scan = scan_prd_text("# PRD\n\nAfter the UI exists, do a browser pass of the signup flow.\n")
    assert scan.cloud is True
    assert "browser pass" in scan.cloud_evidence


def test_word_browser_alone_is_not_a_cloud_check() -> None:
    scan = scan_prd_text("# PRD\n\nSupport the latest browser for the marketing site.\n")
    assert scan.cloud is False


def test_plain_prd_resolves_without_asking(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\nBuild a widget.\n")
    asked: list[str] = []
    lines: list[str] = []
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda prompt: asked.append(prompt) or "y",
        console=lines.append,
    )
    assert asked == []
    assert choice.allow_phases is False
    assert choice.mark_cloud is False
    assert lines == [
        "PRD text scan (no model): phases not in the file, "
        "cloud marking not in the file, iteration not in the file. "
        "The model parses the PRD when the row starts."
    ]
    assert choice.allow_iteration is False


def test_detected_phases_ask_and_default_no(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Phases\n\n- orient\n")
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "",
        console=lambda _line: None,
    )
    assert choice.allow_phases is False
    assert choice.mark_cloud is False


def test_yes_enables_only_the_detected_capability(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\nDo a browser pass of the settings screen.\n")
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "y",
        console=lambda _line: None,
    )
    assert choice.allow_phases is False
    assert choice.mark_cloud is True


def test_noninteractive_detected_prd_requires_a_flag(tmp_path: Path) -> None:
    prd = _write_prd(
        tmp_path,
        "# PRD\n\n## Phase 1: Orient\n\n## Phase 2: Build\n\nThen a browser pass.\n",
    )
    with pytest.raises(PrdCapabilityError, match="--phases") as exc:
        resolve_prd_capabilities(
            tmp_path,
            prd,
            tag="master",
            stdin_is_tty=False,
        )
    assert "--mark-cloud" in str(exc.value)


def test_flags_answer_without_a_prompt(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Phases\n\norient, then build.\n")
    asked: list[str] = []
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        allow_phases=True,
        mark_cloud=False,
        stdin_is_tty=False,
        input_fn=lambda prompt: asked.append(prompt) or "n",
        console=lambda _line: None,
    )
    assert asked == []
    assert choice.allow_phases is True
    assert choice.mark_cloud is False


def test_matching_stored_choice_is_reused(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Phases\n\norient.\n")
    first = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="build",
        allow_phases=False,
        stdin_is_tty=False,
        console=lambda _line: None,
    )
    asked: list[str] = []
    second = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="build",
        stdin_is_tty=False,
        input_fn=lambda prompt: asked.append(prompt) or "y",
        console=lambda _line: None,
    )
    assert asked == []
    assert second == first


def test_iteration_prompt_defaults_to_no(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Iteration\n\nRaise the score.\n")
    asked: list[str] = []
    lines: list[str] = []
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda prompt: asked.append(prompt) or "",
        console=lines.append,
    )
    assert asked == [
        "This PRD describes a scored loop (## Iteration). "
        "After the scaffold tasks, measure a command and add further tasks "
        "from the number? [y/N]: "
    ]
    assert choice.allow_iteration is False
    assert lines == [
        "PRD text scan (no model): phases not in the file, "
        "cloud marking not in the file, iteration off. "
        "The model parses the PRD when the row starts."
    ]


def test_iteration_yes_and_other_answers(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\nKeep a leaderboard of scores.\n")
    yes = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="yes",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "yes",
        console=lambda _line: None,
    )
    other = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="other",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "maybe",
        console=lambda _line: None,
    )
    assert yes.allow_iteration is True
    assert other.allow_iteration is False


def test_iteration_eof_cancels(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Score loop\n\n")

    def _eof(_prompt: str) -> str:
        raise EOFError

    with pytest.raises(PrdCapabilityError, match="PRD capability choice cancelled."):
        resolve_prd_capabilities(
            tmp_path,
            prd,
            tag="master",
            stdin_is_tty=True,
            input_fn=_eof,
            console=lambda _line: None,
        )


def test_iteration_noninteractive_names_flags(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\nMaximize the score each round.\n")
    with pytest.raises(PrdCapabilityError, match="--iterate") as exc:
        resolve_prd_capabilities(
            tmp_path,
            prd,
            tag="master",
            stdin_is_tty=False,
        )
    assert "--no-iterate" in str(exc.value)


def test_noninteractive_phases_and_iteration_name_iterate_flags(
    tmp_path: Path,
) -> None:
    prd = _write_prd(
        tmp_path,
        "# PRD\n\n## Phases\n\n- orient\n\n## Iteration\n\nA leaderboard.\n",
    )
    with pytest.raises(PrdCapabilityError, match="--iterate") as exc:
        resolve_prd_capabilities(
            tmp_path,
            prd,
            tag="master",
            stdin_is_tty=False,
        )
    msg = str(exc.value)
    assert "--no-iterate" in msg
    assert "--phases" in msg


def test_iteration_yes_prints_three_clause_stderr_line(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Iteration\n\n")
    lines: list[str] = []
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "y",
        console=lines.append,
    )
    assert choice.allow_iteration is True
    assert lines == [
        "PRD text scan (no model): phases not in the file, "
        "cloud marking not in the file, iteration on. "
        "The model parses the PRD when the row starts."
    ]


def test_iteration_flags_force_without_a_match_or_prompt(tmp_path: Path) -> None:
    plain = _write_prd(tmp_path, "# PRD\n\nBuild a widget.\n")
    asked: list[str] = []
    forced = resolve_prd_capabilities(
        tmp_path,
        plain,
        tag="force",
        allow_iteration=True,
        stdin_is_tty=False,
        input_fn=lambda prompt: asked.append(prompt) or "n",
        console=lambda _line: None,
    )
    matched_root = tmp_path / "matched"
    matched_root.mkdir()
    matched = _write_prd(matched_root, "# PRD\n\n## Iteration\n\n")
    declined = resolve_prd_capabilities(
        matched_root,
        matched,
        tag="decline",
        allow_iteration=False,
        stdin_is_tty=False,
        input_fn=lambda prompt: asked.append(prompt) or "y",
        console=lambda _line: None,
    )
    assert asked == []
    assert forced.allow_iteration is True
    assert declined.allow_iteration is False


def test_stored_iteration_choice_is_reused(tmp_path: Path) -> None:
    prd = _write_prd(tmp_path, "# PRD\n\n## Iteration\n\n")
    first = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="loop",
        allow_iteration=True,
        stdin_is_tty=False,
        console=lambda _line: None,
    )
    asked: list[str] = []
    second = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="loop",
        stdin_is_tty=False,
        input_fn=lambda prompt: asked.append(prompt) or "n",
        console=lambda _line: None,
    )
    assert asked == []
    assert second.allow_iteration is True
    assert second == first


def test_stored_no_forces_replan_cloud_marking_off(tmp_path: Path) -> None:
    from cyclopsctl.prd_capabilities import CapabilityChoice, save_capability_choice

    cloud = CloudConfig(mark_tasks=True, max_tasks=7)
    assert cloud_config_for_replan(tmp_path, "master", cloud) is cloud
    save_capability_choice(
        tmp_path,
        "master",
        CapabilityChoice(allow_phases=True, mark_cloud=False, prd_sha256="abc"),
    )
    forced = cloud_config_for_replan(tmp_path, "master", cloud)
    assert forced.mark_tasks is False
    assert forced.max_tasks == 7


def test_yes_writes_cloud_enabled(tmp_path: Path) -> None:
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text("cycles = 1\n\n[tasks]\nbackend = \"native\"\n", encoding="utf-8")
    prd = _write_prd(tmp_path, "# PRD\n\nDo a browser pass of the settings screen.\n")
    asked: list[str] = []
    lines: list[str] = []
    choice = resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda prompt: asked.append(prompt) or "y",
        console=lines.append,
    )
    assert choice.mark_cloud is True
    assert asked and "billed as usage" in asked[0]
    assert "GitHub" in asked[0]
    assert "commits and pushes" in asked[0]
    assert lines[0] == (
        "PRD text scan (no model): phases not in the file, "
        "cloud marking on, execution on, iteration not in the file. "
        "The model parses the PRD when the row starts."
    )
    assert "GitHub" in lines[1]
    text = toml_path.read_text(encoding="utf-8")
    assert "[cloud]\nenabled = true\n" in text
    assert 'backend = "native"' in text


def test_no_leaves_cloud_execution_off(tmp_path: Path) -> None:
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text("cycles = 1\n", encoding="utf-8")
    prd = _write_prd(tmp_path, "# PRD\n\nDo a browser pass of the settings screen.\n")
    resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "n",
        console=lambda _line: None,
    )
    assert "enabled" not in toml_path.read_text(encoding="utf-8")


def test_stored_yes_does_not_clear_an_explicit_pause(tmp_path: Path) -> None:
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text("cycles = 1\n", encoding="utf-8")
    prd = _write_prd(tmp_path, "# PRD\n\nDo a browser pass of the settings screen.\n")
    resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda _prompt: "y",
        console=lambda _line: None,
    )
    toml_path.write_text("[cloud]\nenabled = false\n", encoding="utf-8")
    resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        stdin_is_tty=True,
        input_fn=lambda _prompt: (_ for _ in ()).throw(AssertionError("should not ask")),
        console=lambda _line: None,
    )
    assert toml_path.read_text(encoding="utf-8") == "[cloud]\nenabled = false\n"


def test_mark_cloud_flag_turns_execution_on_over_a_pause(tmp_path: Path) -> None:
    toml_path = tmp_path / "cyclopsctl.toml"
    toml_path.write_text("[cloud]\nenabled = false\nmark_tasks = true\n", encoding="utf-8")
    prd = _write_prd(tmp_path, "# PRD\n\nDo a browser pass of the settings screen.\n")
    resolve_prd_capabilities(
        tmp_path,
        prd,
        tag="master",
        mark_cloud=True,
        stdin_is_tty=False,
        console=lambda _line: None,
    )
    text = toml_path.read_text(encoding="utf-8")
    assert "enabled = true" in text
    assert "mark_tasks = true" in text
    assert "enabled = false" not in text


def test_persist_cloud_enabled_leaves_an_explicit_value_when_asked(tmp_path: Path) -> None:
    from cyclopsctl.config import persist_cloud_enabled

    path = tmp_path / "cyclopsctl.toml"
    path.write_text("[cloud]\nenabled = false\n", encoding="utf-8")
    assert persist_cloud_enabled(path, enabled=True, only_if_omitted=True) is False
    assert path.read_text(encoding="utf-8") == "[cloud]\nenabled = false\n"
    assert persist_cloud_enabled(path, enabled=True) is True
    assert "enabled = true" in path.read_text(encoding="utf-8")


def _run_project(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "prompts").mkdir(parents=True)
    (root / ".cyclopsctl" / "reports").mkdir(parents=True)
    (root / "prompts" / "first.md").write_text("# First\n", encoding="utf-8")
    (root / "current-handover-prompt.md").write_text("# Task ID: 1\n", encoding="utf-8")
    (root / "update-handover-prompt.md").write_text("# Update\n", encoding="utf-8")
    (root / ".cyclopsctl" / "reports" / "complexity-report.json").write_text(
        "{}", encoding="utf-8"
    )
    return root


def _cloud_task(status: str) -> dict[str, object]:
    return {
        "id": 3,
        "title": "Walk through",
        "description": "Work",
        "status": status,
        "dependencies": [],
        "executor": "cloud",
        "executorReason": "needs a browser",
    }


def test_run_start_turns_on_omitted_cloud_execution(tmp_path: Path) -> None:
    from cyclopsctl.config import build_run_config
    from cyclopsctl.logging import DEFAULT_CYCLE_LOGGER
    from cyclopsctl.loop import _enable_cloud_after_operator_yes
    from cyclopsctl.prd_capabilities import CapabilityChoice, save_capability_choice
    from cyclopsctl.tasks.store import save_tag_tasks

    root = _run_project(tmp_path)
    toml_path = root / "cyclopsctl.toml"
    toml_path.write_text("cycles = 1\n", encoding="utf-8")
    save_capability_choice(
        root,
        "master",
        CapabilityChoice(allow_phases=False, mark_cloud=True, prd_sha256="abc"),
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [_cloud_task("pending")],
        tag="master",
        merge=False,
    )
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "tag": "master",
        }
    )
    assert cfg.cloud.enabled_specified is False
    updated = _enable_cloud_after_operator_yes(cfg, DEFAULT_CYCLE_LOGGER)
    assert updated.cloud.enabled is True
    assert "enabled = true" in toml_path.read_text(encoding="utf-8")


def test_run_start_keeps_a_pause_written_only_on_disk(tmp_path: Path) -> None:
    from cyclopsctl.config import build_run_config
    from cyclopsctl.logging import DEFAULT_CYCLE_LOGGER
    from cyclopsctl.loop import _enable_cloud_after_operator_yes
    from cyclopsctl.prd_capabilities import CapabilityChoice, save_capability_choice
    from cyclopsctl.tasks.store import save_tag_tasks

    root = _run_project(tmp_path)
    toml_path = root / "cyclopsctl.toml"
    toml_path.write_text("[cloud]\nenabled = false\n", encoding="utf-8")
    save_capability_choice(
        root,
        "master",
        CapabilityChoice(allow_phases=False, mark_cloud=True, prd_sha256="abc"),
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [_cloud_task("pending")],
        tag="master",
        merge=False,
    )
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "tag": "master",
        }
    )
    updated = _enable_cloud_after_operator_yes(cfg, DEFAULT_CYCLE_LOGGER)
    assert updated.cloud.enabled is False
    assert toml_path.read_text(encoding="utf-8") == "[cloud]\nenabled = false\n"


def test_run_start_leaves_execution_off_when_cloud_work_is_finished(tmp_path: Path) -> None:
    from cyclopsctl.config import build_run_config
    from cyclopsctl.logging import DEFAULT_CYCLE_LOGGER
    from cyclopsctl.loop import _enable_cloud_after_operator_yes
    from cyclopsctl.prd_capabilities import CapabilityChoice, save_capability_choice
    from cyclopsctl.tasks.store import save_tag_tasks

    root = _run_project(tmp_path)
    toml_path = root / "cyclopsctl.toml"
    original = "cycles = 1\n"
    toml_path.write_text(original, encoding="utf-8")
    save_capability_choice(
        root,
        "master",
        CapabilityChoice(allow_phases=False, mark_cloud=True, prd_sha256="abc"),
    )
    save_tag_tasks(
        root / ".cyclopsctl" / "tasks" / "tasks.json",
        [_cloud_task("done")],
        tag="master",
        merge=False,
    )
    cfg = build_run_config(
        {
            "cycles": 1,
            "project_root": root,
            "first_prompt": root / "prompts" / "first.md",
            "current_handover": root / "current-handover-prompt.md",
            "update_handover": root / "update-handover-prompt.md",
            "tag": "master",
        }
    )
    updated = _enable_cloud_after_operator_yes(cfg, DEFAULT_CYCLE_LOGGER)
    assert updated.cloud.enabled is False
    assert toml_path.read_text(encoding="utf-8") == original


def test_load_v1_choice_without_allow_iteration_is_false(tmp_path: Path) -> None:
    path = tmp_path / CAPABILITY_CHOICES_REL
    path.parent.mkdir(parents=True)
    path.write_text(
        (
            '{\n'
            '  "version": 1,\n'
            '  "tags": {\n'
            '    "master": {\n'
            '      "allowPhases": true,\n'
            '      "markCloud": false,\n'
            '      "prdSha256": "deadbeef"\n'
            "    }\n"
            "  }\n"
            "}\n"
        ),
        encoding="utf-8",
    )
    choice = load_capability_choice(tmp_path, "master")
    assert choice is not None
    assert choice.allow_iteration is False


def test_save_capability_choice_round_trip_includes_allow_iteration(
    tmp_path: Path,
) -> None:
    save_capability_choice(
        tmp_path,
        "build",
        CapabilityChoice(
            allow_phases=True,
            mark_cloud=False,
            prd_sha256="cafe",
            allow_iteration=True,
        ),
    )
    path = tmp_path / CAPABILITY_CHOICES_REL
    data = path.read_text(encoding="utf-8")
    assert '"allowIteration": true' in data
    reloaded = load_capability_choice(tmp_path, "build")
    assert reloaded is not None
    assert reloaded.allow_iteration is True


def test_load_capability_choice_rejects_non_boolean_allow_iteration(tmp_path: Path) -> None:
    path = tmp_path / CAPABILITY_CHOICES_REL
    path.parent.mkdir(parents=True)
    path.write_text(
        (
            '{\n'
            '  "version": 1,\n'
            '  "tags": {\n'
            '    "master": {\n'
            '      "allowPhases": true,\n'
            '      "markCloud": false,\n'
            '      "allowIteration": "yes",\n'
            '      "prdSha256": "deadbeef"\n'
            "    }\n"
            "  }\n"
            "}\n"
        ),
        encoding="utf-8",
    )
    with pytest.raises(PrdCapabilityError, match="non-boolean"):
        load_capability_choice(tmp_path, "master")


def test_capability_flags_default_to_unset() -> None:
    parser = _build_parser()
    omitted = parser.parse_args(["bootstrap"])
    assert omitted.allow_phases is None
    assert omitted.mark_cloud is None
    assert omitted.allow_iteration is None
    enabled = parser.parse_args(["init", "--phases", "--no-mark-cloud"])
    assert enabled.allow_phases is True
    assert enabled.mark_cloud is False
    assert enabled.allow_iteration is None
    iterate = parser.parse_args(["bootstrap", "--iterate"])
    assert iterate.allow_iteration is True
    decline = parser.parse_args(["launch", "--no-iterate"])
    assert decline.allow_iteration is False
    yes_only = parser.parse_args(["bootstrap", "--yes"])
    assert yes_only.allow_iteration is None
    yes_init = parser.parse_args(["init", "--yes", "--iterate"])
    assert yes_init.yes is True
    assert yes_init.allow_iteration is True
    with pytest.raises(SystemExit):
        parser.parse_args(["bootstrap", "--phases", "--no-phases"])
    with pytest.raises(SystemExit):
        parser.parse_args(["init", "--iterate", "--no-iterate"])


def test_resolve_project_setup_config_carries_allow_iteration(tmp_path: Path) -> None:
    from cyclopsctl.project_setup import resolve_project_setup_config

    root = tmp_path / "repo"
    root.mkdir()
    config = resolve_project_setup_config(project_root=root, allow_iteration=True)
    assert config.allow_iteration is True
