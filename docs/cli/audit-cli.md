# Audit CLI

`cyclopsctl audit` runs a **read-only** security and quality review of a project. It does not change source files, the task queue, handover files, or `ai-context.md`. Output lives under `.cyclopsctl/audit/` and in timestamped lines under `.cyclopsctl/logs/`.

The command combines optional external **scanners** (when installed on `PATH`) with local Cursor **worker** and **merge** agents that read a ranked slice of source files. Use the report as **input to a later human or agent review** — **agent rows are unconfirmed hypotheses**; scanner rows are tool matches that still need triage. This command does not prove a finding is a real issue.

## Command

```bash
cyclopsctl audit --project-root /path/to/repo
cyclopsctl audit --yes
cyclopsctl audit --dry-run
cyclopsctl audit --no-scanners
cyclopsctl audit --max-slices 4
```

| Flag | Effect |
|------|--------|
| `--project-root PATH` | Repository root (default `.`) |
| `--yes` / `-y` | Skip the interactive `Run audit? [y/N]` prompt after the plan is printed |
| `--dry-run` | Print the plan (slice count, file count, models, which scanner binaries are on `PATH`), then exit **0** without starting agents, scanners, or writing output |
| `--no-scanners` | Skip scanner subprocesses even when binaries are installed |
| `--max-slices N` | Override `[audit].max_slices` from `cyclopsctl.toml` for this run (`0` or negative is a usage error) |

### Interactive behavior

- **TTY, default:** prints the plan, then asks `Run audit? [y/N]`. Anything other than `y` / `yes` exits **0** without writing files.
- **Non-TTY** without `--yes` or `--dry-run`:** prints `Re-run with --yes to run audit non-interactively.` on stderr and exits **1** (no output files).
- **`--dry-run`:** no `CURSOR_API_KEY` required.

Audit does **not** load the project `.env`. Set `CURSOR_API_KEY` in the environment before a real run. The message when the key is missing is: `Set CURSOR_API_KEY in the environment. Audit does not read .env.`

## Scanners (optional)

Scanners are **optional programs the operator installs** — cyclopsctl does not download or vendor them. When present on `PATH` and `--no-scanners` is not set, the run may invoke `trivy`, or (when Trivy is absent) `osv-scanner` and/or `gitleaks` according to the built-in selection rules. Each scanner has a wall-clock timeout from `[audit].scanner_timeout_seconds`.

If no scanner binary is available, the audit still runs worker agents when the plan includes reviewable files.

## Output

After a full run (not `--dry-run`), expect:

| Path | Role |
|------|------|
| `.cyclopsctl/audit/report.md` | Human-readable summary — **start here for review** |
| `.cyclopsctl/audit/findings.json` | Machine-readable v1 findings (coverage, scanners, agents, discarded rows) |
| `.cyclopsctl/audit/plan.json` | Slice plan and not-reviewed sample |
| `.cyclopsctl/logs/audit-*.log` | Structured run log (no scanner stdout or agent transcripts) |

A second run moves the previous `report.md`, `findings.json`, and `plan.json` into `.cyclopsctl/audit/previous/`.

### What `report.md` contains

1. Optional **Incomplete** banner when the run was interrupted.
2. **Counts** — scanner findings, agent findings, discarded rows, failed worker slices.
3. **Coverage** — how many files were sent to agents and how many were not reviewed (with a sample of paths).
4. **Scanners** — status per scanner (`ran`, `skipped`, `timeout`, and similar).
5. **Scanner findings** — grouped tool matches (severity / rule / file / line).
6. **Agent findings** — id, severity, category, file, line, quote, rationale, and verify hints. If the merge step failed, a note says those rows were not merge-reviewed.
7. **Disclaimer** — agent rows are hypotheses; scanner rows are tool output; neither is confirmed by this command alone.

Matched secrets are not stored verbatim in the report (`[redacted]` where applicable).

## Exit codes

| Code | When |
|------|------|
| **0** | Report written (including zero findings), successful `--dry-run`, declined confirmation on TTY, or no reviewable source after planning |
| **1** | Did not start: missing `CURSOR_API_KEY` when agents are required, `cursor-sdk` without read-only agent `tools` support, invalid `[audit]` or unknown model id, `max_parallel` not `1`, non-TTY without `--yes`, bad `--max-slices`, or other startup guard. SDK too old: `The installed cursor-sdk cannot run a read-only agent. Upgrade cursor-sdk.` |
| **2** | Run started but **every** worker slice failed, or merge was required and failed; partial validated output may still be on disk |
| **130** | Ctrl+C — in-flight agents cancelled; partial output kept with `complete: false` / incomplete banner |

Exit codes **1**, **2**, and **130** are specific to `cyclopsctl audit`. They differ from `cyclopsctl run` / `launch` exit codes documented in `docs/setup/cli-configuration.md`.

## Configuration

Optional `[audit]` keys in `cyclopsctl.toml` tune slicing, timeouts, and models. Defaults and validation are documented in [`docs/setup/cli-configuration.md`](../setup/cli-configuration.md#security-audit-audit-and-exit-codes) and [`docs/setup/audit-config.md`](../setup/audit-config.md).

Requires **cursor-sdk ≥ 1.5.5** (the floor pinned in cyclopsctl's `pyproject.toml`) so local agents can run with a read-only tool allowlist.

## Related

- PRD: `docs/archive/prd-audit.md`
- Orchestration behavior: `docs/tasks/audit-run.md`