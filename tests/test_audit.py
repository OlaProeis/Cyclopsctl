"""Tests for the read-only audit command (config first)."""

from __future__ import annotations

import json
import os
import re
import sys
import textwrap
from pathlib import Path

import pytest

from cyclopsctl.audit import open_audit_log
from cyclopsctl.config import AuditConfig, ConfigError, parse_audit_config

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_TOML = REPO_ROOT / "cyclopsctl.toml.example"


def test_parse_audit_config_defaults_without_section():
    file_cfg = tomllib.loads("[run]\ncycles = 1\n")
    cfg = parse_audit_config({}, file_cfg)
    assert cfg == AuditConfig()


def test_audit_config_validate_rejects_max_parallel_not_one():
    cfg = parse_audit_config(
        {},
        tomllib.loads(
            textwrap.dedent(
                """
                [audit]
                max_parallel = 2
                """
            )
        ),
    )
    with pytest.raises(ConfigError, match="max_parallel must be 1"):
        cfg.validate()


def test_parse_audit_config_loads_all_fields():
    body = textwrap.dedent(
        """
        [audit]
        max_slices = 3
        files_per_slice = 10
        max_file_bytes = 50000
        max_parallel = 1
        worker_timeout_seconds = 1200
        merge_timeout_seconds = 300
        scanner_timeout_seconds = 400
        quote_max_lines = 4
        worker_model = "composer-2.5"
        merge_model = "grok-model"
        """
    )
    cfg = parse_audit_config({}, tomllib.loads(body))
    assert cfg.max_slices == 3
    assert cfg.files_per_slice == 10
    assert cfg.max_file_bytes == 50000
    assert cfg.max_parallel == 1
    assert cfg.worker_timeout_seconds == 1200
    assert cfg.merge_timeout_seconds == 300
    assert cfg.scanner_timeout_seconds == 400
    assert cfg.quote_max_lines == 4
    assert cfg.worker_model == "composer-2.5"
    assert cfg.merge_model == "grok-model"
    cfg.validate()


def test_cyclopsctl_toml_example_includes_audit_config():
    text = EXAMPLE_TOML.read_text(encoding="utf-8")
    assert "[audit]" in text
    assert "max_slices" in text


def test_cli_subcommand_audit_in_known_commands():
    from cyclopsctl.cli import _KNOWN_COMMANDS

    assert "audit" in _KNOWN_COMMANDS


def test_cli_subcommand_audit_argv_not_rewritten_to_launch():
    from cyclopsctl.cli import _normalize_argv

    argv = ["audit", "some-arg"]
    assert _normalize_argv(argv) == argv


def test_cli_subcommand_non_tty_without_yes_exits_one_and_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.cli import main

    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.stdout.isatty", lambda: False)

    code = main(["audit", "--project-root", str(root)])
    captured = capsys.readouterr()

    assert code == 1
    assert "Re-run with --yes to run audit non-interactively." in captured.err
    audit_dir = root / ".cyclopsctl" / "audit"
    assert not audit_dir.exists()


def test_cli_subcommand_max_slices_zero_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    from cyclopsctl.cli import main

    code = main(["audit", "--max-slices", "0", "--dry-run"])
    captured = capsys.readouterr()

    assert code == 1
    assert "--max-slices must be a positive integer" in captured.err


def test_walk_source_files_skips_ignored_paths_and_oversized(tmp_path: Path) -> None:
    from cyclopsctl.audit import walk_source_files

    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("ignored", encoding="utf-8")
    (tmp_path / "Cargo.lock").write_text("lock", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    (tmp_path / ".env.local").write_text("SECRET=2", encoding="utf-8")
    (tmp_path / "big.txt").write_bytes(b"x" * (200 * 1024))
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")

    max_bytes = 100 * 1024
    result = list(walk_source_files(tmp_path, max_file_bytes=max_bytes))
    assert result == ["src/app.py"]


def test_walk_source_files_skips_non_utf8(tmp_path: Path) -> None:
    from cyclopsctl.audit import walk_source_files

    (tmp_path / "bad.bin").write_bytes(b"\xff\xfe")
    (tmp_path / "ok.txt").write_text("hello", encoding="utf-8")

    result = sorted(walk_source_files(tmp_path, max_file_bytes=1_000_000))
    assert result == ["ok.txt"]


def test_walk_source_files_skips_directory_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import walk_source_files

    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "inside.py").write_text("x = 1", encoding="utf-8")
    nested_str = os.path.normcase(os.path.normpath(str(nested)))
    real_islink = os.path.islink

    def _islink(path: str | os.PathLike[str]) -> bool:
        if os.path.normcase(os.path.normpath(str(path))) == nested_str:
            return True
        return real_islink(path)

    monkeypatch.setattr(os.path, "islink", _islink)

    result = list(walk_source_files(tmp_path, max_file_bytes=1_000_000))
    assert result == []


def test_walk_source_files_skips_file_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import walk_source_files

    target = tmp_path / "target.py"
    target.write_text("x = 1", encoding="utf-8")
    link = tmp_path / "link.py"
    link.write_text("via symlink", encoding="utf-8")
    link_str = os.path.normcase(os.path.normpath(str(link)))
    real_islink = os.path.islink

    def _islink(path: str | os.PathLike[str]) -> bool:
        if os.path.normcase(os.path.normpath(str(path))) == link_str:
            return True
        return real_islink(path)

    monkeypatch.setattr(os.path, "islink", _islink)

    result = list(walk_source_files(tmp_path, max_file_bytes=1_000_000))
    assert result == ["target.py"]


def test_walk_source_files_skips_dot_env_production(tmp_path: Path) -> None:
    from cyclopsctl.audit import walk_source_files

    (tmp_path / ".env.production").write_text("SECRET=prod", encoding="utf-8")
    (tmp_path / "main.py").write_text("pass", encoding="utf-8")

    result = sorted(walk_source_files(tmp_path, max_file_bytes=1_000_000))
    assert result == ["main.py"]


def test_cli_subcommand_dry_run_calls_print_plan_not_run_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.cli import main

    root = tmp_path / "repo"
    root.mkdir()
    calls: dict[str, int] = {"print_plan": 0, "run_audit": 0}

    def _print_plan(args: object) -> None:
        del args
        calls["print_plan"] += 1

    def _run_audit(args: object, config: object) -> int:
        del args, config
        calls["run_audit"] += 1
        return 0

    monkeypatch.setattr("cyclopsctl.cli._audit_print_plan", _print_plan)
    monkeypatch.setattr("cyclopsctl.cli._audit_run_audit", _run_audit)

    code = main(["audit", "--dry-run", "--project-root", str(root)])

    assert code == 0
    assert calls == {"print_plan": 1, "run_audit": 0}


def test_rank_and_slice_puts_content_hit_in_first_slice(tmp_path: Path) -> None:
    from cyclopsctl.audit import rank_and_slice

    (tmp_path / "risky.py").write_text("import subprocess\n", encoding="utf-8")
    (tmp_path / "plain.py").write_text("x = 1\n", encoding="utf-8")

    plan = rank_and_slice(
        ["risky.py", "plain.py"],
        tmp_path,
        max_slices=2,
        files_per_slice=15,
    )

    assert plan.slices
    assert "risky.py" in plan.slices[0]
    assert plan.slices[0][0] == "risky.py"


def test_rank_and_slice_splits_directory_larger_than_files_per_slice(
    tmp_path: Path,
) -> None:
    from cyclopsctl.audit import rank_and_slice

    source = tmp_path / "pkg"
    source.mkdir()
    files: list[str] = []
    for index in range(20):
        name = f"pkg/mod_{index:02d}.py"
        (tmp_path / "pkg" / f"mod_{index:02d}.py").write_text("x = 1\n", encoding="utf-8")
        files.append(name)

    plan = rank_and_slice(files, tmp_path, max_slices=4, files_per_slice=15)

    assert len(plan.slices) == 2
    assert sum(len(batch) for batch in plan.slices) == 20
    assert plan.not_reviewed == 0


def test_rank_and_slice_max_slices_one_leaves_overflow_unreviewed(
    tmp_path: Path,
) -> None:
    from cyclopsctl.audit import rank_and_slice

    files: list[str] = []
    for index in range(20):
        name = f"f_{index:02d}.py"
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
        files.append(name)

    plan = rank_and_slice(files, tmp_path, max_slices=1, files_per_slice=15)

    assert plan.not_reviewed >= 5
    assert sum(len(batch) for batch in plan.slices) + plan.not_reviewed == 20
    assert len(plan.slices) <= 1


def test_rank_and_slice_write_plan_json_contains_slices_and_not_reviewed(
    tmp_path: Path,
) -> None:
    import json

    from cyclopsctl.audit import rank_and_slice, write_plan

    (tmp_path / "a.py").write_text("print(1)\n", encoding="utf-8")
    plan = rank_and_slice(["a.py"], tmp_path, max_slices=1, files_per_slice=15)
    plan_path = tmp_path / "plan.json"
    write_plan(plan_path, plan, {"worker": "composer"}, ["bandit"])

    payload = json.loads(plan_path.read_text(encoding="utf-8"))
    assert payload["slices"] == plan.slices
    assert payload["not_reviewed"] == plan.not_reviewed
    assert "not_reviewed_sample" in payload
    assert payload["models"] == {"worker": "composer"}
    assert payload["scanner_names"] == ["bandit"]


def test_rank_and_slice_not_reviewed_sample_capped_at_50(tmp_path: Path) -> None:
    from cyclopsctl.audit import rank_and_slice

    files: list[str] = []
    for index in range(60):
        name = f"n_{index:02d}.py"
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
        files.append(name)

    plan = rank_and_slice(files, tmp_path, max_slices=1, files_per_slice=1)

    assert plan.not_reviewed == 59
    assert len(plan.not_reviewed_sample) == 50


def test_find_quote_two_line_match_returns_one_based_start():
    from cyclopsctl.audit import find_quote

    text = "alpha\nbeta line\ngamma\nbeta line\ndelta\n"
    quote = "beta line\ngamma"
    assert find_quote(text, quote, max_lines=10) == 2


def test_find_quote_crlf_text_lf_quote_still_matches():
    from cyclopsctl.audit import find_quote

    text = "one\r\ntwo\r\nthree\r\n"
    quote = "two\nthree"
    assert find_quote(text, quote, max_lines=10) == 2


def test_find_quote_trailing_spaces_on_text_line_still_matches():
    from cyclopsctl.audit import find_quote

    text = "hello   \nworld\n"
    quote = "hello\nworld"
    assert find_quote(text, quote, max_lines=10) == 1


def test_find_quote_substring_of_longer_line_returns_none():
    from cyclopsctl.audit import find_quote

    text = "prefix hello suffix\n"
    quote = "hello"
    assert find_quote(text, quote, max_lines=10) is None


def test_find_quote_missing_returns_none():
    from cyclopsctl.audit import find_quote

    text = "only this\n"
    quote = "not here"
    assert find_quote(text, quote, max_lines=10) is None


def test_find_quote_exceeds_max_lines_returns_none():
    from cyclopsctl.audit import find_quote

    text = "a\nb\nc\n"
    quote = "a\nb\nc"
    assert find_quote(text, quote, max_lines=2) is None


def test_find_quote_reported_line_prefers_nearest_match():
    from cyclopsctl.audit import find_quote

    text = "hit\nmiss\nhit\nmiss\n"
    quote = "hit"
    assert find_quote(text, quote, max_lines=1, reported_line=3) == 3


def test_find_quote_reported_line_on_match_start_wins():
    from cyclopsctl.audit import find_quote

    text = "first\nsecond\nfirst\nsecond\n"
    quote = "first\nsecond"
    assert find_quote(text, quote, max_lines=10, reported_line=1) == 1


def test_find_quote_empty_quote_returns_none():
    from cyclopsctl.audit import find_quote

    assert find_quote("anything\n", "", max_lines=10) is None


def test_run_scanner_injected_run_fn_returns_stdout(tmp_path: Path) -> None:
    import subprocess

    from cyclopsctl.audit import run_scanner

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        return b"{}", 0

    stdout, returncode, status = run_scanner(
        ["echo"],
        timeout=30,
        scanner_name="test",
        cwd=tmp_path,
        run_fn=_fake_run_fn,
    )

    assert stdout == b"{}"
    assert returncode == 0
    assert status != "timeout"


def test_run_scanner_timeout_status(tmp_path: Path) -> None:
    import subprocess

    from cyclopsctl.audit import run_scanner

    def _timeout_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        raise subprocess.TimeoutExpired(cmd=["scan"], timeout=1)

    stdout, returncode, status = run_scanner(
        ["scan"],
        timeout=1,
        scanner_name="test",
        cwd=tmp_path,
        run_fn=_timeout_run_fn,
    )

    assert stdout is None
    assert returncode is None
    assert status == "timeout"


def test_build_scanner_env_excludes_aws_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import _build_scanner_env

    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "shh")
    monkeypatch.setenv("PATH", "/bin")

    env = _build_scanner_env()

    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env.get("PATH") == "/bin"


def test_build_scanner_env_includes_home_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import _build_scanner_env

    monkeypatch.setenv("HOME", "/home/tester")
    monkeypatch.setenv("PATH", "/bin")

    env = _build_scanner_env()

    assert env.get("HOME") == "/home/tester"


def test_build_scanner_env_always_sets_git_terminal_prompt() -> None:
    from cyclopsctl.audit import _build_scanner_env

    env = _build_scanner_env()

    assert env.get("GIT_TERMINAL_PROMPT") == "0"
    assert env.get("GCM_INTERACTIVE") == "Never"


def _trivy_skip_dirs() -> list[str]:
    from cyclopsctl.audit import _SKIP_DIR_NAMES

    return sorted(_SKIP_DIR_NAMES)


def _trivy_fixture_json(*, target: str = "src/app.py") -> bytes:
    import json

    payload = {
        "Results": [
            {
                "Target": target,
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2024-1234",
                        "PkgName": "openssl",
                        "InstalledVersion": "1.1.1",
                        "Severity": "HIGH",
                    }
                ],
                "Secrets": [
                    {
                        "RuleID": "aws-access-key-id",
                        "StartLine": 7,
                        "Match": "abc",
                        "Code": "xyz",
                    }
                ],
            }
        ]
    }
    return json.dumps(payload).encode("utf-8")


def test_run_trivy_parses_vulnerability_and_secret_rows(tmp_path: Path) -> None:
    from dataclasses import asdict

    from cyclopsctl.audit import run_trivy

    captured_cmd: list[str] = []

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del timeout, cwd, env
        captured_cmd[:] = cmd
        return _trivy_fixture_json(), 0

    findings, status = run_trivy(
        tmp_path,
        _trivy_skip_dirs(),
        timeout=30,
        run_fn=_fake_run_fn,
    )

    assert status == "ran"
    vulns = [f for f in findings if f.kind == "vulnerability"]
    secrets = [f for f in findings if f.kind == "secret"]
    assert len(vulns) == 1
    assert len(secrets) == 1
    assert vulns[0].id == "CVE-2024-1234"
    assert vulns[0].severity == "high"
    secret_dict = asdict(secrets[0])
    assert "Match" not in secret_dict
    assert "Code" not in secret_dict
    assert secrets[0].rule_id == "aws-access-key-id"
    assert secrets[0].line == 7


def test_run_trivy_argv_includes_skip_dirs_not_skip_db_update(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_trivy

    captured_cmd: list[str] = []

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del timeout, cwd, env
        captured_cmd[:] = cmd
        return _trivy_fixture_json(), 0

    run_trivy(tmp_path, _trivy_skip_dirs(), timeout=30, run_fn=_fake_run_fn)

    assert "--skip-db-update" not in captured_cmd
    assert "--skip-dirs" in captured_cmd
    assert "node_modules" in captured_cmd
    assert captured_cmd[-1] == "."


def test_run_trivy_drops_target_outside_root(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_trivy

    outside = tmp_path.parent / "outside_trivy_target.txt"
    outside.write_text("x", encoding="utf-8")

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        return _trivy_fixture_json(target=str(outside)), 0

    findings, status = run_trivy(
        tmp_path,
        _trivy_skip_dirs(),
        timeout=30,
        run_fn=_fake_run_fn,
    )

    assert status == "ran"
    assert findings == []


_OSV_HIGH_VECTOR = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
_OSV_LOW_VECTOR = "CVSS:3.1/AV:L/AC:H/PR:H/UI:R/S:U/C:L/I:N/A:N"


def _osv_fixture_json(*, score: str, source: str = "requirements.txt") -> bytes:
    import json

    payload = {
        "results": [
            {
                "source": {"path": source, "type": "lockfile"},
                "packages": [
                    {
                        "package": {
                            "name": "example",
                            "version": "1.2.3",
                            "ecosystem": "PyPI",
                        },
                        "vulnerabilities": [
                            {
                                "id": "GHSA-osv-test",
                                "severity": [{"type": "CVSS_V3", "score": score}],
                            }
                        ],
                    }
                ],
            }
        ]
    }
    return json.dumps(payload).encode("utf-8")


def test_osv_cvss31_base_score_critical_and_low_vectors() -> None:
    from cyclopsctl.audit import compute_cvss31_base_score

    high = compute_cvss31_base_score(_OSV_HIGH_VECTOR)
    low = compute_cvss31_base_score(_OSV_LOW_VECTOR)
    assert high is not None and high >= 9.0
    assert low is not None and low < 7.0
    assert compute_cvss31_base_score("CVSS:2.0/AV:N/AC:L/Au:N/C:P/I:P/A:P") is None


def test_osv_keeps_high_cvss_vector_and_drops_low(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_osv

    (tmp_path / "requirements.txt").write_text("example==1.2.3\n", encoding="utf-8")

    def _run(score: str):
        def _fake_run_fn(
            cmd: list[str],
            *,
            timeout: int,
            cwd: Path,
            env: dict[str, str],
        ) -> tuple[bytes, int]:
            del timeout, cwd, env
            assert cmd == ["osv-scanner", "scan", "--format", "json", "-r", "."]
            return _osv_fixture_json(score=score), 0

        return run_osv(tmp_path, timeout=30, run_fn=_fake_run_fn)

    kept, kept_status = _run(_OSV_HIGH_VECTOR)
    dropped, dropped_status = _run(_OSV_LOW_VECTOR)

    assert kept_status == "ran"
    assert len(kept) == 1
    assert kept[0].source == "osv-scanner"
    assert kept[0].kind == "vulnerability"
    assert kept[0].id == "GHSA-osv-test"
    assert kept[0].pkg == "example"
    assert kept[0].version == "1.2.3"
    assert kept[0].severity == "critical"
    assert kept[0].file == "requirements.txt"
    assert dropped_status == "ran"
    assert dropped == []


def test_osv_exit_code_one_is_success_and_two_is_error(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_osv

    def _fake_success(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        return _osv_fixture_json(score=_OSV_HIGH_VECTOR), 1

    findings, status = run_osv(tmp_path, timeout=30, run_fn=_fake_success)
    assert status == "ran"
    assert len(findings) == 1

    def _fake_failure(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        return _osv_fixture_json(score=_OSV_HIGH_VECTOR), 2

    findings, status = run_osv(tmp_path, timeout=30, run_fn=_fake_failure)
    assert status == "error"
    assert findings == []


def _gitleaks_fixture_json(*, as_object: bool = False) -> bytes:
    import json

    row = {
        "RuleID": "generic-api-key",
        "File": "src/app.py",
        "StartLine": 12,
        "Secret": "s3cr3t",
        "Match": "m",
    }
    if as_object:
        payload: object = {"findings": [row]}
    else:
        payload = [row]
    return json.dumps(payload).encode("utf-8")


def test_run_gitleaks_argv_includes_redact_exit_code_and_report_path(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_gitleaks

    captured_cmd: list[str] = []

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del timeout, cwd, env
        captured_cmd[:] = cmd
        return _gitleaks_fixture_json(), 0

    run_gitleaks(tmp_path, timeout=30, run_fn=_fake_run_fn)

    assert "--redact" in captured_cmd
    assert "--exit-code" in captured_cmd
    assert "0" in captured_cmd
    assert "--report-path" in captured_cmd
    assert "-" in captured_cmd


def test_run_gitleaks_drops_secret_and_match_from_normalized_row(tmp_path: Path) -> None:
    from dataclasses import asdict

    from cyclopsctl.audit import run_gitleaks

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x\n", encoding="utf-8")

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        return _gitleaks_fixture_json(), 0

    findings, status = run_gitleaks(tmp_path, timeout=30, run_fn=_fake_run_fn)

    assert status == "ran"
    assert len(findings) == 1
    row = asdict(findings[0])
    assert "Secret" not in row
    assert "Match" not in row
    assert findings[0].source == "gitleaks"
    assert findings[0].rule_id == "generic-api-key"
    assert findings[0].file == "src/app.py"
    assert findings[0].line == 12


def test_run_gitleaks_accepts_findings_object_wrapper(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_gitleaks

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x\n", encoding="utf-8")

    def _fake_run_fn(
        cmd: list[str],
        *,
        timeout: int,
        cwd: Path,
        env: dict[str, str],
    ) -> tuple[bytes, int]:
        del cmd, timeout, cwd, env
        return _gitleaks_fixture_json(as_object=True), 0

    findings, status = run_gitleaks(tmp_path, timeout=30, run_fn=_fake_run_fn)

    assert status == "ran"
    assert len(findings) == 1
    assert findings[0].rule_id == "generic-api-key"


def test_choose_scanners_prefers_trivy_without_gitleaks(monkeypatch: pytest.MonkeyPatch) -> None:
    from cyclopsctl.audit import _choose_scanners

    def _which(name: str) -> bool:
        return name == "trivy"

    monkeypatch.setattr("cyclopsctl.audit.is_binary_on_path", _which)

    assert _choose_scanners(no_scanners=False) == ["trivy"]


def test_choose_scanners_osv_and_gitleaks_when_trivy_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import _choose_scanners

    present = {"osv-scanner", "gitleaks"}

    def _which(name: str) -> bool:
        return name in present

    monkeypatch.setattr("cyclopsctl.audit.is_binary_on_path", _which)

    assert _choose_scanners(no_scanners=False) == ["osv-scanner", "gitleaks"]


def test_choose_scanners_gitleaks_no_scanners_returns_empty() -> None:
    from cyclopsctl.audit import _choose_scanners

    assert _choose_scanners(no_scanners=True) == []


AUDIT_WORKER_PROMPT = (
    REPO_ROOT / "src" / "cyclopsctl" / "templates" / "audit-worker-prompt.md"
)


def test_audit_worker_prompt_template_exists_and_contents() -> None:
    assert AUDIT_WORKER_PROMPT.is_file()
    text = AUDIT_WORKER_PROMPT.read_text(encoding="utf-8")
    assert "injection" in text
    assert "subprocess" in text
    assert '"confidence"' in text
    assert "{{ files }}" in text or "{files}" in text


AUDIT_MERGE_PROMPT = (
    REPO_ROOT / "src" / "cyclopsctl" / "templates" / "audit-merge-prompt.md"
)


def test_audit_merge_prompt_template_exists_and_contents() -> None:
    assert AUDIT_MERGE_PROMPT.is_file()
    text = AUDIT_MERGE_PROMPT.read_text(encoding="utf-8")
    assert '"keep"' in text
    assert "severity" in text
    assert "{{ findings_json }}" in text or "{findings_json}" in text
    assert "advisory" not in text.lower()


class _WorkerFakeRun:
    def __init__(self, *, result: str) -> None:
        from cursor_sdk import RunResult

        self._result = RunResult(
            id="run-1",
            agent_id="agent-1",
            status="finished",
            result=result,
        )

    def wait(self) -> object:
        return self._result


class _WorkerFakeAgent:
    def __init__(self, *, result: str = '{"findings":[]}') -> None:
        self.agent_id = "agent-1"
        self._result = result

    def send(self, prompt: str) -> _WorkerFakeRun:
        del prompt
        return _WorkerFakeRun(result=self._result)

    def close(self) -> None:
        return None


def test_run_workers_success_collects_reply(tmp_path: Path) -> None:
    from cyclopsctl.audit import WorkerResult, run_workers
    from cyclopsctl.config import AuditConfig

    def _factory(**kwargs: object) -> _WorkerFakeAgent:
        del kwargs
        return _WorkerFakeAgent()

    results = run_workers(
        [["src/a.py"]],
        tmp_path,
        AuditConfig(),
        agent_factory=_factory,
        models_list=["composer-2.5"],
    )

    assert len(results) == 1
    assert results[0] == WorkerResult(
        slice_index=0,
        reply='{"findings":[]}',
        failed=False,
        model="composer-2.5",
    )


def test_run_workers_timeout_marks_slice_failed(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_workers
    from cyclopsctl.config import AuditConfig
    from cyclopsctl.runner import AgentRunError, RunFailureKind, RUN_FAILURE_EXIT_CODE

    class _TimeoutAgent:
        agent_id = "agent-1"

        def send(self, prompt: str) -> object:
            del prompt
            raise AgentRunError(
                "timed out",
                kind=RunFailureKind.RUN,
                exit_code=RUN_FAILURE_EXIT_CODE,
                budget_exceeded=True,
            )

        def close(self) -> None:
            return None

    def _factory(**kwargs: object) -> _TimeoutAgent:
        del kwargs
        return _TimeoutAgent()

    results = run_workers(
        [["src/a.py"]],
        tmp_path,
        AuditConfig(),
        agent_factory=_factory,
        models_list=["composer-2.5"],
    )

    assert len(results) == 1
    assert results[0].failed is True
    assert results[0].reply is None


def test_run_workers_passes_tools_and_setting_sources_to_factory(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_workers
    from cyclopsctl.config import AuditConfig

    captured: list[dict[str, object]] = []

    def _factory(**kwargs: object) -> _WorkerFakeAgent:
        captured.append(dict(kwargs))
        return _WorkerFakeAgent()

    run_workers(
        [["src/a.py"]],
        tmp_path,
        AuditConfig(),
        agent_factory=_factory,
        models_list=["composer-2.5"],
    )

    assert len(captured) == 1
    assert captured[0]["tools"] == ["read", "grep", "glob", "ls"]
    assert captured[0]["setting_sources"] == []


def test_run_workers_unknown_worker_model_raises_config_error(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_workers
    from cyclopsctl.config import AuditConfig

    cfg = AuditConfig(worker_model="not-a-real-model")

    with pytest.raises(ConfigError, match="not-a-real-model"):
        run_workers(
            [["src/a.py"]],
            tmp_path,
            cfg,
            models_list=["composer-2.5"],
        )


def _validate_worker_case(
    tmp_path: Path,
    *,
    source: str,
    findings: list[dict],
    replies: list[str] | None = None,
    newline: str = "\n",
):
    import json

    from cyclopsctl.audit import WorkerResult, validate_worker_findings

    source_path = tmp_path / "src" / "app.py"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(source.replace("\n", newline).encode("utf-8"))
    if replies is None:
        replies = [json.dumps({"findings": findings})]
    results = [
        WorkerResult(slice_index=index, reply=reply, failed=False, model="test")
        for index, reply in enumerate(replies)
    ]
    slices = [["src/app.py"] for _ in replies]
    kept, discarded = validate_worker_findings(results, slices, tmp_path, AuditConfig())
    return kept, discarded


def test_validate_worker_full_line_quote_corrects_nearest_line(tmp_path: Path) -> None:
    source = "alpha\ntarget line\nbeta\ntarget line\n"
    kept, discarded = _validate_worker_case(
        tmp_path,
        source=source,
        findings=[
            {
                "title": "dup",
                "severity": "high",
                "category": "command-execution",
                "file": "src/app.py",
                "line": 1,
                "quote": "target line",
                "confidence": "high",
                "why": "runs a command",
                "verify": "read the line",
            }
        ],
    )
    assert discarded == []
    assert len(kept) == 1
    assert kept[0].id == "w1"
    assert kept[0].line == 2
    assert kept[0].quote == "target line"


def test_validate_worker_substring_quote_discarded(tmp_path: Path) -> None:
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="prefix hello suffix\n",
        findings=[
            {
                "title": "partial",
                "severity": "high",
                "category": "xss",
                "file": "src/app.py",
                "line": 1,
                "quote": "hello",
                "confidence": "high",
                "why": "markup",
                "verify": "read the line",
            }
        ],
    )
    assert kept == []
    assert len(discarded) == 1
    assert discarded[0].reason == "quote"


def test_validate_worker_low_confidence_discarded(tmp_path: Path) -> None:
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="os.system(cmd)\n",
        findings=[
            {
                "title": "maybe",
                "severity": "high",
                "category": "command-execution",
                "file": "src/app.py",
                "line": 1,
                "quote": "os.system(cmd)",
                "confidence": "low",
                "why": "uncertain",
                "verify": "read the line",
            }
        ],
    )
    assert kept == []
    assert [row.reason for row in discarded] == ["confidence"]


def test_validate_worker_low_severity_discarded(tmp_path: Path) -> None:
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="os.system(cmd)\n",
        findings=[
            {
                "title": "minor",
                "severity": "low",
                "category": "command-execution",
                "file": "src/app.py",
                "line": 1,
                "quote": "os.system(cmd)",
                "confidence": "high",
                "why": "low impact",
                "verify": "read the line",
            }
        ],
    )
    assert kept == []
    assert [row.reason for row in discarded] == ["severity"]


def test_validate_worker_unknown_category_discarded(tmp_path: Path) -> None:
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="os.system(cmd)\n",
        findings=[
            {
                "title": "style",
                "severity": "high",
                "category": "style",
                "file": "src/app.py",
                "line": 1,
                "quote": "os.system(cmd)",
                "confidence": "high",
                "why": "nits",
                "verify": "read the line",
            }
        ],
    )
    assert kept == []
    assert [row.reason for row in discarded] == ["schema"]


def test_validate_worker_file_outside_slice_discarded(tmp_path: Path) -> None:
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="os.system(cmd)\n",
        findings=[
            {
                "title": "elsewhere",
                "severity": "high",
                "category": "command-execution",
                "file": "src/other.py",
                "line": 1,
                "quote": "os.system(cmd)",
                "confidence": "high",
                "why": "wrong file",
                "verify": "read the line",
            }
        ],
    )
    assert kept == []
    assert [row.reason for row in discarded] == ["path"]


def test_validate_worker_dedup_keeps_higher_severity_and_earlier_id(tmp_path: Path) -> None:
    import json

    quote = "os.system(cmd)"
    medium = {
        "title": "medium hit",
        "severity": "medium",
        "category": "command-execution",
        "file": "src/app.py",
        "line": 1,
        "quote": quote,
        "confidence": "medium",
        "why": "first slice",
        "verify": "read the line",
    }
    high = {
        "title": "high hit",
        "severity": "high",
        "category": "command-execution",
        "file": "src/app.py",
        "line": 99,
        "quote": quote,
        "confidence": "high",
        "why": "second slice",
        "verify": "read the line",
    }
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="os.system(cmd)\n",
        findings=[],
        replies=[
            json.dumps({"findings": [medium]}),
            json.dumps({"findings": [high]}),
        ],
    )
    assert discarded == []
    assert len(kept) == 1
    assert kept[0].id == "w1"
    assert kept[0].severity == "high"
    assert kept[0].title == "high hit"
    assert kept[0].slice_index == 1
    assert kept[0].line == 1


def test_validate_worker_hardcoded_secret_quote_redacted(tmp_path: Path) -> None:
    secret = "password = 's3cret-token-xyz'"
    kept, discarded = _validate_worker_case(
        tmp_path,
        source=secret + "\n",
        findings=[
            {
                "title": "secret",
                "severity": "high",
                "category": "hardcoded-secret",
                "file": "src/app.py",
                "line": 1,
                "quote": secret,
                "confidence": "low",
                "why": "literal credential",
                "verify": "read the line",
            },
            {
                "title": "secret kept",
                "severity": "high",
                "category": "hardcoded-secret",
                "file": "src/app.py",
                "line": 1,
                "quote": secret,
                "confidence": "high",
                "why": "literal credential",
                "verify": "read the line",
            },
        ],
    )
    assert len(discarded) == 1
    assert discarded[0].reason == "confidence"
    assert discarded[0].raw["quote"] == "[redacted]"
    assert len(kept) == 1
    assert kept[0].quote == "[redacted]"
    blob = repr(kept) + repr(discarded)
    assert secret not in blob
    assert "s3cret-token-xyz" not in blob


def test_validate_worker_crlf_source_lf_quote_kept(tmp_path: Path) -> None:
    kept, discarded = _validate_worker_case(
        tmp_path,
        source="one\ntwo\nthree\n",
        newline="\r\n",
        findings=[
            {
                "title": "crlf",
                "severity": "medium",
                "category": "injection",
                "file": "src/app.py",
                "line": 2,
                "quote": "two\nthree",
                "confidence": "high",
                "why": "joined lines",
                "verify": "read the lines",
            }
        ],
    )
    assert discarded == []
    assert len(kept) == 1
    assert kept[0].line == 2
    assert kept[0].quote == "two\nthree"


def test_run_workers_blank_model_ignores_routing_toml(tmp_path: Path) -> None:
    from cyclopsctl.audit import run_workers
    from cyclopsctl.config import parse_audit_config

    body = textwrap.dedent(
        """
        [routing]
        [[routing.rules]]
        min_score = 1
        max_score = 10
        model = "claude-opus-4-20250514"

        [audit]
        worker_model = ""
        """
    )
    cfg = parse_audit_config({}, tomllib.loads(body))
    captured_models: list[str] = []

    def _factory(*, model: str, **kwargs: object) -> _WorkerFakeAgent:
        del kwargs
        captured_models.append(model)
        return _WorkerFakeAgent()

    run_workers(
        [["src/a.py"]],
        tmp_path,
        cfg,
        agent_factory=_factory,
        models_list=["composer-2.5", "claude-opus-4-20250514"],
    )

    assert captured_models == ["composer-2.5"]


_SCANNER_ADVISORY_ID = "GHSA-advisory-fixture-15"


def _merge_finding(**overrides: object):
    from cyclopsctl.audit import AgentFinding

    fields: dict[str, object] = {
        "id": "w1",
        "slice_index": 0,
        "file": "src/app.py",
        "line": 4,
        "quote": "os.system(cmd)",
        "severity": "medium",
        "category": "command-execution",
        "confidence": "high",
        "why": "worker why",
        "verify": "worker verify",
        "title": _SCANNER_ADVISORY_ID,
    }
    fields.update(overrides)
    return AgentFinding(**fields)


class _MergeFakeAgent:
    def __init__(self, *, result: str) -> None:
        self.agent_id = "agent-merge"
        self._result = result
        self.prompts: list[str] = []

    def send(self, prompt: str) -> _WorkerFakeRun:
        self.prompts.append(prompt)
        return _WorkerFakeRun(result=self._result)

    def close(self) -> None:
        return None


def _run_merge_case(tmp_path: Path, findings: list, reply: str, *, fail: bool = False):
    from cyclopsctl.audit import run_merge
    from cyclopsctl.config import AuditConfig

    created: list[object] = []
    calls: list[dict[str, object]] = []

    def _factory(**kwargs: object) -> _MergeFakeAgent:
        calls.append(dict(kwargs))
        if fail:
            raise RuntimeError("merge agent failed")
        agent = _MergeFakeAgent(result=reply)
        created.append(agent)
        return agent

    result = run_merge(
        findings,
        tmp_path,
        AuditConfig(),
        agent_factory=_factory,
        models_list=["grok-4.7"],
    )
    return result, calls, created


def test_run_merge_empty_findings_skips_without_agent(tmp_path: Path) -> None:
    result, calls, _created = _run_merge_case(tmp_path, [], "{}")
    assert result.status == "skipped"
    assert result.final_findings == []
    assert result.discarded_ids == []
    assert calls == []


def test_run_merge_caps_severity_at_worker_level(tmp_path: Path) -> None:
    finding = _merge_finding(severity="medium")
    reply = json.dumps(
        {
            "keep": [
                {
                    "id": "w1",
                    "severity": "high",
                    "why": "merged why",
                    "verify": "merged verify",
                }
            ]
        }
    )
    result, _calls, _created = _run_merge_case(tmp_path, [finding], reply)
    assert result.status == "ok"
    assert len(result.final_findings) == 1
    assert result.final_findings[0].severity == "medium"
    assert result.final_findings[0].why == "merged why"
    assert result.final_findings[0].verify == "merged verify"
    assert result.final_findings[0].file == finding.file
    assert result.final_findings[0].line == finding.line
    assert result.final_findings[0].quote == finding.quote
    assert result.final_findings[0].category == finding.category
    assert result.discarded_ids == []


def test_run_merge_unknown_keep_id_ignored(tmp_path: Path) -> None:
    first = _merge_finding(id="w1")
    second = _merge_finding(id="w2", line=8)
    reply = json.dumps(
        {
            "keep": [
                {"id": "not-a-finding", "severity": "high", "why": "nope", "verify": "nope"},
                {"id": "w1", "severity": "low", "why": "kept", "verify": "check"},
            ]
        }
    )
    result, _calls, _created = _run_merge_case(tmp_path, [first, second], reply)
    assert result.status == "ok"
    assert [item.id for item in result.final_findings] == ["w1"]
    assert result.final_findings[0].severity == "low"
    assert result.discarded_ids == ["w2"]


def test_run_merge_failure_returns_original_findings(tmp_path: Path) -> None:
    finding = _merge_finding()
    result, _calls, _created = _run_merge_case(tmp_path, [finding], "{}", fail=True)
    assert result.status == "failed"
    assert result.final_findings == [finding]
    assert result.discarded_ids == []


def test_run_merge_prompt_omits_scanner_advisory_ids(tmp_path: Path) -> None:
    finding = _merge_finding(category="hardcoded-secret", quote="[redacted]")
    reply = json.dumps({"keep": []})
    _result, _calls, created = _run_merge_case(tmp_path, [finding], reply)
    assert created
    prompt = created[0].prompts[0]
    assert _SCANNER_ADVISORY_ID not in prompt
    assert "advisory" not in prompt.lower()
    assert finding.id in prompt
    assert finding.why in prompt


def test_run_merge_factory_receives_empty_tools_and_setting_sources(tmp_path: Path) -> None:
    finding = _merge_finding()
    reply = json.dumps(
        {"keep": [{"id": "w1", "severity": "medium", "why": "kept", "verify": "check"}]}
    )
    _result, calls, _created = _run_merge_case(tmp_path, [finding], reply)
    assert len(calls) == 1
    assert calls[0]["tools"] == []
    assert calls[0]["setting_sources"] == []
    assert calls[0]["model"] == "grok-4.7"
    assert calls[0]["cwd"] == str(tmp_path)


def test_run_merge_all_discarded_before_merge_skips(tmp_path: Path) -> None:
    result, calls, _created = _run_merge_case(tmp_path, [], "{}")
    assert result.status == "skipped"
    assert calls == []


def _write_findings_kwargs(**overrides: object) -> dict[str, object]:
    from datetime import datetime, timezone

    from cyclopsctl.audit import AuditPlan, MergeResult

    base: dict[str, object] = {
        "agent_findings": [],
        "scanner_findings": [],
        "discarded": [],
        "merge_result": MergeResult(status="skipped", final_findings=[], discarded_ids=[]),
        "plan": AuditPlan(slices=[["src/a.py", "lib/b.py"]], not_reviewed=1, not_reviewed_sample=["other.py"]),
        "scanner_errors": [],
        "models": {"worker": "composer-2.5", "merge": "grok-4.7"},
        "complete": True,
        "start_time": datetime(2025, 6, 1, 12, 0, 0, tzinfo=timezone.utc),
    }
    base.update(overrides)
    return base


def _call_write_findings(output_dir: Path, **overrides: object):
    from cyclopsctl.audit import write_findings

    kwargs = _write_findings_kwargs(**overrides)
    return write_findings(output_dir, **kwargs)  # type: ignore[arg-type]


def _collect_path_strings(node: object) -> list[str]:
    paths: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "file" and isinstance(value, str):
                paths.append(value)
            paths.extend(_collect_path_strings(value))
    elif isinstance(node, list):
        for item in node:
            paths.extend(_collect_path_strings(item))
    return paths


def test_write_findings_first_call_writes_complete(tmp_path: Path) -> None:
    out_dir = tmp_path / "audit"
    path = _call_write_findings(out_dir)
    assert path == out_dir / "findings.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert payload["complete"] is True
    assert payload["merge"] == "skipped"
    assert payload["coverage"]["files_sent"] == 2
    assert path.is_file()


def test_write_findings_second_call_rotates_previous(tmp_path: Path) -> None:
    from cyclopsctl.audit import MergeResult

    out_dir = tmp_path / "audit"
    _call_write_findings(out_dir, complete=True)
    _call_write_findings(
        out_dir,
        complete=False,
        merge_result=MergeResult(status="failed", final_findings=[], discarded_ids=[]),
    )
    previous_path = out_dir / "previous" / "findings.json"
    assert previous_path.is_file()
    previous_payload = json.loads(previous_path.read_text(encoding="utf-8"))
    assert previous_payload["complete"] is True
    current_payload = json.loads((out_dir / "findings.json").read_text(encoding="utf-8"))
    assert current_payload["complete"] is False
    assert current_payload["merge"] == "failed"


def test_write_findings_replace_crash_keeps_previous(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path as PathCls

    out_dir = tmp_path / "audit"
    first_path = _call_write_findings(out_dir, complete=True)
    first_payload = json.loads(first_path.read_text(encoding="utf-8"))

    original_replace = PathCls.replace

    def _replace_raises(self: PathCls, target: PathCls) -> PathCls:
        if self.name == "findings.json.tmp":
            raise OSError("simulated crash during replace")
        return original_replace(self, target)

    monkeypatch.setattr(PathCls, "replace", _replace_raises)

    with pytest.raises(OSError, match="simulated crash"):
        _call_write_findings(out_dir, complete=False)

    assert not (out_dir / "findings.json").is_file()
    previous_path = out_dir / "previous" / "findings.json"
    assert previous_path.is_file()
    assert json.loads(previous_path.read_text(encoding="utf-8")) == first_payload


def test_write_findings_paths_are_relative(tmp_path: Path) -> None:
    from cyclopsctl.audit import DiscardedFinding, MergeResult, ScannerFinding

    agent = _merge_finding(file="src\\app.py")
    scanner = ScannerFinding(
        source="trivy",
        kind="vulnerability",
        id="CVE-2024-1",
        rule_id=None,
        pkg="pkg",
        version="1.0",
        severity="high",
        file="lib\\deps.py",
        line=10,
        title=None,
    )
    discarded = DiscardedFinding(
        reason="path",
        slice_index=0,
        raw={"file": "nested\\bad.py", "quote": "x"},
    )
    out_dir = tmp_path / "audit"
    _call_write_findings(
        out_dir,
        agent_findings=[agent],
        scanner_findings=[scanner],
        discarded=[discarded],
        merge_result=MergeResult(status="ok", final_findings=[agent], discarded_ids=[]),
    )
    payload = json.loads((out_dir / "findings.json").read_text(encoding="utf-8"))
    for file_path in _collect_path_strings(payload):
        assert not file_path.startswith("/")
        assert ":" not in file_path[:3]
    assert payload["agent_findings"][0]["file"] == "src/app.py"
    assert payload["scanner_findings"][0]["file"] == "lib/deps.py"
    assert payload["discarded"][0]["raw"]["file"] == "nested/bad.py"


def _write_report_data(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "version": 1,
        "merge": "ok",
        "coverage": {
            "files_sent": 2,
            "not_reviewed": 1,
            "not_reviewed_sample": ["other.py"],
        },
        "scanner_errors": [{"name": "trivy", "status": "ran"}],
        "scanner_findings": [
            {
                "source": "trivy",
                "kind": "vulnerability",
                "id": "CVE-2024-1",
                "rule_id": None,
                "pkg": "pkg",
                "version": "1.0",
                "severity": "high",
                "file": "lib/deps.py",
                "line": None,
                "title": None,
            }
        ],
        "agent_findings": [
            {
                "id": "w1",
                "slice_index": 0,
                "file": "src/app.py",
                "line": 4,
                "quote": "eval(user_input)",
                "severity": "high",
                "category": "injection",
                "confidence": "high",
                "why": "unsafe eval",
                "verify": "grep eval",
                "title": "w1",
            }
        ],
        "discarded": [],
        "failed_slices": 0,
    }
    base.update(overrides)
    return base


def _call_write_report(
    output_dir: Path,
    *,
    complete: bool = True,
    **data_overrides: object,
) -> str:
    from cyclopsctl.audit import write_report

    data = _write_report_data(**data_overrides)
    path = write_report(output_dir, data, complete)
    return path.read_text(encoding="utf-8")


def test_write_report_injection_and_trivy(tmp_path: Path) -> None:
    out_dir = tmp_path / "audit"
    text = _call_write_report(out_dir)
    assert "injection" in text
    assert "trivy" in text
    assert (out_dir / "report.md").is_file()


def test_write_report_incomplete_first_line(tmp_path: Path) -> None:
    out_dir = tmp_path / "audit"
    text = _call_write_report(out_dir, complete=False)
    first_line = text.splitlines()[0]
    assert first_line == "Incomplete: interrupted."


def test_write_report_merge_failed_note(tmp_path: Path) -> None:
    out_dir = tmp_path / "audit"
    text = _call_write_report(out_dir, merge="failed")
    assert "merge pass" in text.lower()


def test_write_report_redacted_quote(tmp_path: Path) -> None:
    out_dir = tmp_path / "audit"
    secret = "AKIASECRETKEYDO_NOT_LEAK"
    agent_findings = [
        {
            "id": "w2",
            "slice_index": 0,
            "file": "src/config.py",
            "line": 1,
            "quote": "[redacted]",
            "severity": "high",
            "category": "hardcoded-secret",
            "confidence": "high",
            "why": "secret in source",
            "verify": "rotate key",
            "title": "w2",
        }
    ]
    text = _call_write_report(out_dir, agent_findings=agent_findings)
    assert "[redacted]" in text
    assert secret not in text


def test_write_report_disclaimer_last_line(tmp_path: Path) -> None:
    out_dir = tmp_path / "audit"
    text = _call_write_report(out_dir)
    last_line = text.rstrip("\n").splitlines()[-1]
    assert "hypotheses" in last_line


_AUDIT_LOG_SCANNER_STDOUT_FIXTURE = (
    '{"Results":[{"Target":".","Vulnerabilities":[{"VulnerabilityID":"CVE-1"}]}]}'
)


def test_audit_log_open_creates_timestamped_filename(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    audit_log = open_audit_log(logs_dir)
    audit_log.close()
    files = list(logs_dir.iterdir())
    assert len(files) == 1
    assert re.fullmatch(r"audit-\d{8}T\d{6}Z\.log", files[0].name)


def test_audit_log_scanner_line_without_stdout(tmp_path: Path) -> None:
    audit_log = open_audit_log(tmp_path)
    audit_log.log_scanner("trivy", 0, 3)
    log_path = audit_log.path
    audit_log.close()
    text = log_path.read_text(encoding="utf-8")
    assert "trivy" in text
    assert "0" in text
    assert "3" in text
    assert _AUDIT_LOG_SCANNER_STDOUT_FIXTURE not in text


def test_audit_log_discard_line(tmp_path: Path) -> None:
    audit_log = open_audit_log(tmp_path)
    audit_log.log_discard("w1", "quote")
    log_path = audit_log.path
    audit_log.close()
    text = log_path.read_text(encoding="utf-8")
    assert "w1" in text
    assert "quote" in text


def test_audit_log_creates_missing_logs_directory(tmp_path: Path) -> None:
    logs_dir = tmp_path / "nested" / "logs"
    assert not logs_dir.exists()
    audit_log = open_audit_log(logs_dir)
    audit_log.close()
    assert logs_dir.is_dir()


def _run_audit_namespace(root: Path, **overrides: object):
    import argparse

    values: dict[str, object] = {
        "project_root": root,
        "dry_run": False,
        "no_scanners": False,
        "yes": True,
        "max_slices": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _manifest_outside_cyclops(root: Path) -> dict[str, tuple[float, int]]:
    from cyclopsctl.audit import _snapshot_file_manifest

    output_dir = root / ".cyclopsctl" / "audit"
    snap = _snapshot_file_manifest(root, output_dir)
    cyclops = str(root / ".cyclopsctl")
    return {key: value for key, value in snap.items() if not key.startswith(cyclops)}


def test_run_audit_sdk_without_tools_returns_one_and_skips_agents(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cyclopsctl.audit import run_audit

    created: list[object] = []

    def _factory(**kwargs: object) -> object:
        created.append(kwargs)
        raise AssertionError("agent factory should not run")

    monkeypatch.setattr("cyclopsctl.runner.sdk_supports_tools", lambda: False)
    monkeypatch.setattr("cyclopsctl.audit._default_audit_agent_factory", _factory)

    code = run_audit(_run_audit_namespace(tmp_path), AuditConfig())
    captured = capsys.readouterr()

    assert code == 1
    assert "cannot run a read-only agent" in captured.out
    assert created == []
    assert not (tmp_path / ".cyclopsctl" / "audit").exists()


def test_run_audit_second_run_moves_report_to_previous(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cyclopsctl.audit import run_audit

    monkeypatch.setattr("cyclopsctl.runner.sdk_supports_tools", lambda: True)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    args = _run_audit_namespace(tmp_path, no_scanners=True)
    config = AuditConfig()

    assert run_audit(args, config) == 0
    first = (tmp_path / ".cyclopsctl" / "audit" / "report.md").read_text(encoding="utf-8")
    assert run_audit(args, config) == 0
    previous = tmp_path / ".cyclopsctl" / "audit" / "previous" / "report.md"
    assert previous.is_file()
    assert previous.read_text(encoding="utf-8") == first
    assert (tmp_path / ".cyclopsctl" / "audit" / "report.md").is_file()


def test_run_audit_sigint_marks_report_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal

    from cyclopsctl.audit import _sigint_handler, open_audit_log, run_audit

    monkeypatch.setattr("cyclopsctl.runner.sdk_supports_tools", lambda: True)
    real_open = open_audit_log

    def _open(logs_dir: Path):
        audit_log = real_open(logs_dir)
        _sigint_handler(signal.SIGINT, None)
        return audit_log

    monkeypatch.setattr("cyclopsctl.audit.open_audit_log", _open)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    code = run_audit(
        _run_audit_namespace(tmp_path, no_scanners=True),
        AuditConfig(),
    )
    report = (tmp_path / ".cyclopsctl" / "audit" / "report.md").read_text(encoding="utf-8")
    findings = json.loads(
        (tmp_path / ".cyclopsctl" / "audit" / "findings.json").read_text(encoding="utf-8")
    )

    assert code == 130
    assert findings["complete"] is False
    assert report.startswith("Incomplete: interrupted.")


def test_run_audit_every_slice_failed_returns_two(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import WorkerResult, run_audit

    monkeypatch.setattr("cyclopsctl.runner.sdk_supports_tools", lambda: True)
    monkeypatch.setattr("cyclopsctl.audit._choose_scanners", lambda no_scanners: ["trivy"])
    monkeypatch.setattr(
        "cyclopsctl.audit.run_trivy",
        lambda root, *, timeout, run_fn=None: ([], "ran"),
    )
    merge_calls: list[object] = []

    def _workers(slices, root, config, **kwargs):
        del root, config, kwargs
        return [
            WorkerResult(slice_index=index, reply=None, failed=True, model="composer-2.5")
            for index, _batch in enumerate(slices)
        ]

    def _merge(*args, **kwargs):
        merge_calls.append(args)
        raise AssertionError("merge should be skipped")

    monkeypatch.setattr("cyclopsctl.audit.run_workers", _workers)
    monkeypatch.setattr("cyclopsctl.audit.run_merge", _merge)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    code = run_audit(_run_audit_namespace(tmp_path), AuditConfig())

    assert code == 2
    assert merge_calls == []


def test_run_audit_file_manifest_outside_cyclops_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import run_audit

    monkeypatch.setattr("cyclopsctl.runner.sdk_supports_tools", lambda: True)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    before = _manifest_outside_cyclops(tmp_path)

    code = run_audit(
        _run_audit_namespace(tmp_path, no_scanners=True),
        AuditConfig(),
    )
    after = _manifest_outside_cyclops(tmp_path)

    assert code == 0
    assert before == after


def test_run_audit_dry_run_writes_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.cli import main

    monkeypatch.setattr("sys.stdout.isatty", lambda: False)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    code = main(["audit", "--dry-run", "--project-root", str(tmp_path)])

    assert code == 0
    assert not (tmp_path / ".cyclopsctl" / "audit").exists()
    assert list(tmp_path.rglob("*")) == [tmp_path / "app.py"]


def test_run_audit_blank_models_ignore_routing_toml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cyclopsctl.audit import run_audit

    (tmp_path / "cyclopsctl.toml").write_text(
        textwrap.dedent(
            """
            [routing]
            [[routing.rules]]
            min_score = 1
            max_score = 10
            model = "claude-opus-4-20250514"

            [audit]
            worker_model = ""
            merge_model = ""
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text("os.system(cmd)\n", encoding="utf-8")
    captured: list[str] = []

    def _factory(*, model: str, tools=None, **kwargs: object):
        del kwargs
        captured.append(model)
        if tools == []:
            return _MergeFakeAgent(
                result=json.dumps(
                    {"keep": [{"id": "w1", "severity": "medium", "why": "y", "verify": "v"}]}
                )
            )
        return _WorkerFakeAgent(
            result=json.dumps(
                {
                    "findings": [
                        {
                            "title": "shell",
                            "severity": "medium",
                            "category": "command-execution",
                            "file": "app.py",
                            "line": 1,
                            "quote": "os.system(cmd)",
                            "confidence": "high",
                            "why": "shell",
                            "verify": "read it",
                        }
                    ]
                }
            )
        )

    monkeypatch.setattr("cyclopsctl.runner.sdk_supports_tools", lambda: True)
    monkeypatch.setattr("cyclopsctl.audit._choose_scanners", lambda no_scanners: ["trivy"])
    monkeypatch.setattr(
        "cyclopsctl.audit.run_trivy",
        lambda root, *, timeout, run_fn=None: ([], "ran"),
    )
    monkeypatch.setattr("cyclopsctl.audit._default_audit_agent_factory", _factory)
    monkeypatch.setattr(
        "cyclopsctl.audit._listed_audit_model_ids",
        lambda models_list: ["composer-2.5", "grok-4.7", "claude-opus-4-20250514"],
    )
    config = parse_audit_config({}, tomllib.loads((tmp_path / "cyclopsctl.toml").read_text(encoding="utf-8")))

    code = run_audit(_run_audit_namespace(tmp_path), config)

    assert code == 0
    assert captured == ["composer-2.5", "grok-4.7"]