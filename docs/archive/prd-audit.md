# PRD: Repo audit

Build order step **2**. Launch this tag after `docs/archive/prd-context.md` is done, when the defaults in Tuning are accepted and the step in Before launching is done. Every factory phase waits for this one, because this phase is where the read-only agent call is added and proven. `docs/prd-factory-07-reports.md` is the factory hook that runs this command. The order is the Build order list in `docs/index.md`.

## Overview

`cyclopsctl audit` reads a repository and writes a report of suspected security problems. It does not change the repository, does not write tasks, and does not write a PRD. A later pass, outside this command, checks the report and may turn the findings that hold into a PRD.

The command is for a person who already has cyclopsctl installed and a `CURSOR_API_KEY`. It runs in any checkout. It does not need `prd.md`, a task queue, a handover, or `cyclopsctl init`.

Two cheap steps do the work that models are bad at. A Python index chooses a small set of files. Trivy runs when it is on `PATH`. When Trivy is absent, `osv-scanner` and `gitleaks` run if they are on `PATH`. Their high-severity results go straight into the report. Cursor agents then read only the chosen files. Composer does that reading. One Grok 4.7 pass then keeps or drops those agent findings. Grok does not open the repository. Scanners run before any worker, so a later agent failure still leaves scanner rows on disk.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. It does not depend on the phase-gate, cloud-executor, or pipeline-desk PRDs. When the defaults in [Tuning](#tuning) are accepted, implement it with `cyclopsctl launch --prd docs/prd-audit.md` on a new tag. Until then, do not parse it. Do not move this command into the factory package. The factory calls it as a child process.

## Before launching

The operator does this once, by hand, with no cyclopsctl process running. It is not a task, and an agent must not attempt it.

The installed `cursor-sdk` is 0.1.6. Its `AgentOptions` has no `tools` and no `disallowed_tools` field. The allowlist this command depends on does not exist in that version. `pyproject.toml` pins `cursor-sdk>=0.1.0`, so nothing forces a newer one.

```text
pip install -U cursor-sdk
python -m pytest
```

Why by hand: on Windows a running orchestrator holds the SDK bridge binary open, so an upgrade started by a task inside a run fails on the locked file, and can leave the package half-replaced under the run that is using it. Why the test run: the run loop uses this SDK for every agent. An upgrade that breaks `run` must be found before a phase is launched on it.

When the test run fails, pin the last version that passes and do not launch this phase until a version with `tools` passes.

## Rollout safety

- `cyclopsctl audit` is a new command in a new module. The run loop, the desk, and the task store are not edited.
- `create_local_agent` gains `tools` and `disallowed_tools`, both default `None`. `None` leaves the argument out of the SDK call. Every existing caller is unchanged, and a test asserts the call `run` makes is the call it made before.
- `audit` is added to `_KNOWN_COMMANDS`. No existing command name changes meaning.
- The first task checks the installed SDK for the `tools` field and stops the phase when it is absent, before any other task builds on it. It does not install anything.

## Goals

- One command writes `.cyclopsctl/audit/findings.json` and `.cyclopsctl/audit/report.md`.
- The report separates scanner matches from agent hypotheses, and lists files that were not sent to a worker.
- Agent findings that reach the report contain one or more full lines copied from the file. Python checks that. A finding can still be a wrong explanation of a real line. Agent rows are hypotheses.
- Workers cannot edit files, run shell, or spawn subagents. The SDK tool allowlist enforces that. The prompt is not the guarantee.
- A missing scanner, a failed scanner, or a failed worker does not discard the rest of the run.
- No new Python dependency and no new credential. Tests inject the agent factory and the scanner subprocess.

## Non-goals

- Fixing a finding, opening a pull request, or editing any project file.
- Writing or parsing a PRD, creating tasks, or starting `cyclopsctl run`.
- Loading `ai-context.md`, project Cursor rules, or `[routing]` from the target repo. Those tell an agent to implement work, and a project's routing must not put this command on Fable or Opus.
- Letting a model spawn subagents, search the web, or run the project's code.
- Hunting dependency CVEs or secrets with an agent. That is the scanner step. If no scanner is installed, the report says those classes were not checked.
- Semgrep, Opengrep, CodeQL, Infer, Nuclei, or any rule pack vendored into cyclopsctl.
- Git history. Scanners see the working tree only.
- A doctor check, a desk row, a phase gate, or a cloud task.
- Installing scanner binaries, or downloading anything except what those binaries do on their own when the operator has them.

## What was checked and what was not

Checked against Cursor's current Python SDK docs:

- `AgentOptions` accepts `tools`, an allowlist. `tools=["read", "grep", "glob", "ls"]` offers only those. `tools=[]` offers no built-in tools, so the model can only answer with text.
- `disallowed_tools` is the other switch. `"shell"` and `"mcp"` are capability groups. When a name is in both lists, the deny wins. An unknown name raises `BadRequestError`.
- An allowlist without the shell, edit, and subagent tools means the agent cannot run commands, edit, or spawn subagents.
- Both lists apply to local agents only and are not saved on the agent. They must be passed on create, and again on a resume.
- Model is required for a local agent. `Cursor.models.list()` returns the ids the account can use.
- `setting_sources` unset loads no project, user, or team settings in the Python SDK. `docs/archive/prd-context.md` already added the parameter to `create_local_agent`. This command passes an empty list, so a later default cannot start loading `.cursor/rules`.

Checked against the package installed in this repo:

- `cursor-sdk` 0.1.6. `Agent.create(options=None, *, client, model, api_key, name, local, cloud, idempotency_key)`. `AgentOptions` has `model`, `api_key`, `name`, `local`, `cloud`, `mcp_servers`, `agents`, `agent_id`, `idempotency_key`, and `mode`. It has no `tools` and no `disallowed_tools`. `LocalAgentOptions` has `cwd`, `setting_sources`, and `sandbox_options`.
- The newest release on PyPI is 1.5.5. Before launching covers the upgrade.
- This repo's `create_local_agent` calls `Agent.create(model=..., local=LocalAgentOptions(cwd=...))`.

Not checked, because no audit agent was started while writing this:

- Whether the upgraded package takes `tools` as a keyword of `Agent.create` or only on `AgentOptions`. The first task reads the installed package and uses the form it has. The check is the presence of the field, not a version number.
- Token totals for a 15-file slice. The caps in Tuning are the stand-in until one real run on this repository is observed.
- Two local agents on the one bridge a cyclopsctl process starts. This phase does not do that. `max_parallel` is 1.

## Tuning

These are the defaults. Change them here before parsing. The `[audit]` table and the CLI flags read the same numbers.

| Knob | Default | Meaning |
|---|---|---|
| `max_slices` | 6 | Most worker agents started in one run |
| `files_per_slice` | 15 | Most files named in one worker prompt |
| `max_file_bytes` | 100000 | Larger source files are listed as not reviewed |
| `max_parallel` | 1 | Workers at once. The only valid value is 1. One process has one SDK bridge, and that bridge is untested with two local agents |
| `worker_timeout_seconds` | 900 | Wall clock for one worker, then cancel |
| `merge_timeout_seconds` | 600 | Wall clock for the Grok pass, then cancel |
| `scanner_timeout_seconds` | 600 | Wall clock for each scanner binary |
| `quote_max_lines` | 8 | Longer quotes are discarded |
| `worker_model` | blank | Blank means the Composer standard preset `run` uses for scores 1–5, ignoring the target's `[routing]` |
| `merge_model` | blank | Blank means the Grok 4.7 standard preset `run` uses for scores 6–8, not the fast tier, ignoring the target's `[routing]` |

```toml
[audit]
max_slices = 6
files_per_slice = 15
max_file_bytes = 100000
max_parallel = 1
worker_timeout_seconds = 900
merge_timeout_seconds = 600
scanner_timeout_seconds = 600
quote_max_lines = 8
worker_model = ""
merge_model = ""
```

`cyclopsctl.toml.example` ships this table commented, the same way it ships `[cloud]`. A target with no `cyclopsctl.toml` still runs, using the defaults. Audit does not create a toml.

An explicit model id is used only when `Cursor.models.list()` returns it. Otherwise the command exits 1 before spending a worker and names the id.

## CLI

```text
cyclopsctl audit [--project-root PATH] [--yes] [--dry-run] [--no-scanners]
                 [--max-slices N]
```

`--project-root` defaults to the current directory, as on every other command.

`audit` must be added to `_KNOWN_COMMANDS`. Today an unknown first argument is rewritten to `launch`, so `cyclopsctl audit` would start a run. A test covers that rewrite.

Bare `cyclopsctl` on Windows still opens the desk. `cyclopsctl audit` does not.

| Flag | Behavior |
|---|---|
| (default, TTY) | Print the plan (slice count, file count, models, which scanners are on `PATH`). Ask `Run audit? [y/N]`. |
| `--yes` | Skip the question. |
| `--dry-run` | Print the plan. Start no agent, run no scanner, write no file. Exit 0. No API key required. |
| `--no-scanners` | Skip the scanner step even when binaries are installed. |
| `--max-slices N` | Overrides `[audit] max_slices` for this run. `0` or a negative value is a usage error. |

Non-TTY without `--yes` or `--dry-run` exits 1 and tells the operator to re-run with `--yes`. Same shape as attach init.

`--dry-run` with slices still prints the file list. It does not call `Cursor.models.list()`.

### Exit codes

| Code | When |
|---|---|
| 0 | Report written, including a report with zero findings. Also `--dry-run`, and a tree with no reviewable source. |
| 1 | Did not start: missing API key when agents are required, an SDK without `tools`, bad `[audit]`, unknown model id, `max_parallel` other than 1, non-TTY without `--yes`. The missing-key message is `Set CURSOR_API_KEY in the environment. Audit does not read .env.` The SDK message is `The installed cursor-sdk cannot run a read-only agent. Upgrade cursor-sdk.` |
| 2 | Started, and every worker failed, or the merge was required and failed. Whatever was validated is still on disk. Stderr says the agent pass failed and, when scanners ran, that the scanner section is still valid. |
| 130 | Ctrl+C. In-flight agents are cancelled. Partial output is kept and marked incomplete (`complete` is false). |

One worker failing while another succeeds is exit 0, including when the merge then succeeds or is skipped. That slice is recorded as failed inside the report.

When every kept worker finding was discarded, skip the merge, set `merge` to `skipped`, write the scanner rows, and exit 0. When every slice failed, do not call the merge, set `merge` to `failed`, and exit 2.

## What the command does not touch

- The task store, handover files, `prd.md`, phase files, desk files, and `.cyclopsctl/memory/`.
- `ai-context.md` and anything under `.cursor/`.
- The project source. A test runs the command against a fixture tree and asserts a git-style snapshot of every file outside `.cyclopsctl/audit/` is unchanged. The implementation uses a file manifest, not a real git commit.
- `[verification]`, budgets, and routing for `run`. Audit has its own timeouts.

`.cyclopsctl/` is already gitignored. Reports stay local. Scanner output and agent quotes can contain a secret, so the report never stores a matched secret (see Scanners and Workers).

Audit does not load the target `.env`. The API key is the `CURSOR_API_KEY` already in the process environment. Scanner subprocesses do not inherit the parent environment. They receive `PATH`, `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `SystemRoot`, `TEMP`, `TMP`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, and `CURL_CA_BUNDLE` when those are set, plus `GIT_TERMINAL_PROMPT=0` and `GCM_INTERACTIVE=Never`. Stdin is `DEVNULL`.

## Index

Pure Python. No model, no network, no scanner.

Skip directories, anywhere in the tree: `.git`, `.cyclopsctl`, `.cursor`, `node_modules`, `dist`, `build`, `target`, `vendor`, `.venv`, `venv`, `__pycache__`, `.next`, `coverage`. Do not follow a directory symlink. Skip a symlink that points at a file.

Skip files: `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `go.sum`, `*.min.js`, `*.pem`, `*.key`, `.env`, `.env.*`, and any file that is not valid UTF-8 or is larger than `max_file_bytes`.

Rank the remaining files. A file scores one point for each hit, then the highest scores are taken until `max_slices * files_per_slice` files are chosen:

- Path contains `auth`, `login`, `session`, `crypto`, `token`, or `secret`.
- The first 32 KB contain, as a substring, any of: `execute(`, `subprocess`, `pickle`, `yaml.load`, `eval(`, `innerHTML`, `shell=True`, `SELECT `, `os.system`, `child_process`.

This list is a ranking hint, not the bug checklist. It will miss files and it will rank boring ones. That is acceptable. Unchosen source files are counted as not reviewed.

Group chosen files by their parent directory. Fill slices up to `files_per_slice` without splitting a directory across slices when the directory fits. A directory larger than `files_per_slice` is split. Slices are ordered by the best file score in them. Slice past `max_slices` are not reviewed; their files are counted in the not-reviewed total.

If the chosen set is empty, start no agent and exit 0. Scanners still run unless `--no-scanners`. The coverage section says `No source files were sent to agents.` Scanner rows are still written when a scanner found something.

The plan saved at `.cyclopsctl/audit/plan.json` lists each slice's files, the not-reviewed count, and a sample of not-reviewed paths capped at 50.

## Scanners

Look up each binary on `PATH`. Do not install it. Do not vendor it. cwd is the project root. The environment and stdin rules are in [What the command does not touch](#what-the-command-does-not-touch).

| Binary | When | Command |
|---|---|---|
| `trivy` | Present, and `--no-scanners` was not set | `trivy fs --quiet --no-progress --skip-version-check --scanners vuln,secret,misconfig --severity HIGH,CRITICAL --format json` plus one `--skip-dirs` for each directory the index skips, then `.` |
| `osv-scanner` | `trivy` is absent | `osv-scanner scan --format json -r .` |
| `gitleaks` | `trivy` is absent | `gitleaks dir . --no-banner --redact --exit-code 0 --report-format json --report-path -` |

`trivy` covers secrets, so `gitleaks` is not also run. One vulnerability scanner runs, not both. Do not pass `--skip-db-update`. Do not run `gitleaks git`. `--report-path -` is gitleaks' stdout sentinel.

Each scanner is a subprocess with `scanner_timeout_seconds`. The log records the binary name, the exit code, and the finding count. It does not record stdout or stderr. The report's scanner line is `ran`, `skipped`, `timeout`, `invalid JSON`, or `exit <code>`.

Exit handling:

- Trivy exits 0 even when it found issues. Exit 0 with JSON is success, including zero findings. Any other exit, or stdout that is not JSON, is a scanner error. Continue.
- osv-scanner often exits 1 when it found vulnerabilities. Exit 0 or 1 is success when stdout is a JSON object with a `results` array. Any other exit, or any other stdout, is a scanner error. Continue.
- Gitleaks is passed `--exit-code 0`, so findings are not an error. A non-zero exit is a scanner error. Stdout must be a JSON array, or an object whose `findings` value is an array. Anything else is a scanner error. Continue.

Trivy JSON is the filesystem report: `Results[]` with `Target`, `Vulnerabilities`, `Secrets`, and `Misconfigurations`.

- A vulnerability row stores source `trivy`, `VulnerabilityID`, `PkgName`, `InstalledVersion`, `Severity`, and `Target`.
- A secret row stores source `trivy`, `RuleID`, `Target`, and `StartLine`. Drop every other key on that object, including `Match` and `Code`, before the object is logged or written.
- A misconfig row stores source `trivy`, `ID`, `Severity`, `Title`, and `Target`. `Title` is one line.

Store every Trivy `Target` project-relative. Drop a target that escapes the project root.

OSV JSON is `results[].packages[]`. For each vulnerability under `vulnerabilities[]`, keep one row when any of these hold:

- `database_specific.severity` or `ecosystem_specific.severity` is `HIGH` or `CRITICAL`, compared case-insensitively.
- A `severity[]` entry has a `score` that parses as a number and that number is >= 7.0.
- A `severity[]` entry has a `score` starting with `CVSS:3.0/` or `CVSS:3.1/`, and the CVSS v3.1 base score of that vector is >= 7.0. Compute that score in Python. Do not add a dependency. Ignore CVSS v2 and CVSS v4 vectors.

The row stores source `osv-scanner`, the vulnerability `id`, the package name and version, the severity word `high` or `critical` (`critical` when the numeric score is >= 9.0, otherwise `high`), and the source path. A path that is absolute is stored project-relative. Drop it when it escapes the project root.

Gitleaks JSON is an array. A secret row stores source `gitleaks`, `RuleID`, `File`, and `StartLine`. Drop `Secret`, `Match`, and every other field. Store `File` project-relative.

A vulnerability finding stores source (`trivy` or `osv-scanner`), severity, advisory id, package name, installed version, and the file the scanner named (usually a lockfile). A secret finding stores source, rule id, file, and line. It does not store the matched text. A misconfig finding stores source, check id, severity, file, and the scanner's one-line title.

Scanner findings are not sent to Grok. They are copied into the report by Python.

The first Trivy run may download its vulnerability database. That wait counts toward `scanner_timeout_seconds`. This command does not pass a skip-update flag. Stale data is worse than the wait.

## Workers

One local Cursor agent per slice, created the same way `run` creates a local agent (the process's one bridge, the operator's API key, `cwd` at the project root). Workers run one at a time. The next worker starts only after the previous one has finished or been cancelled.

Creation passes `tools=["read", "grep", "glob", "ls"]` and `setting_sources=[]`. The prompt says to open only the listed files. The allowlist cannot restrict paths, so a worker can still search the rest of the tree. `worker_timeout_seconds` is the bound on that.

The prompt is `src/cyclopsctl/templates/audit-worker-prompt.md`. It includes the slice's relative paths and the checklist below, and it asks for JSON only. It does not include `ai-context.md`, file contents pasted in advance, or scanner output.

Checklist, copied into the template:

- Injection into SQL, a shell command, a filesystem path, HTML, or a template.
- A handler that reads or changes private data with no auth check visible in the listed files.
- Unsafe deserialization or `eval` of data that can come from outside the process.
- A user-controlled path joined onto a filesystem path.
- A command executed with user-controlled text.
- A credential literal in source.

The prompt also says to skip: dependency versions, style, performance, missing tests, and anything the worker cannot quote from one of the listed files. It says not to suggest a patch.

Worker JSON, one object:

```json
{
  "findings": [
    {
      "title": "short",
      "severity": "high",
      "category": "command-execution",
      "file": "src/app.py",
      "line": 40,
      "quote": "line as it appears in the file",
      "confidence": "high",
      "why": "one sentence",
      "verify": "one sentence a later reader can check"
    }
  ]
}
```

Allowed `category`: `injection`, `auth`, `deserialization`, `path-traversal`, `command-execution`, `hardcoded-secret`, `xss`. Allowed `severity`: `high`, `medium`, `low`. Allowed `confidence`: `high`, `medium`, `low`.

Python validates each item before the merge:

- `file` is inside the slice, relative, and does not leave the project root.
- `quote` is 1 to `quote_max_lines` full lines from that file. Newlines are normalized (`CRLF` and `CR` become `LF`) and trailing whitespace on each line is ignored. Leading whitespace counts. A quote that is only a substring of a longer line is discarded. The lines must be consecutive. If the quote appears more than once, keep the match whose first line is closest to the reported line, and correct `line` to that line. If the reported line already starts one of the matches, keep that match. If the quote is not in the file, the item is discarded.
- `confidence: low` and `severity: low` are discarded.
- Any other schema miss is discarded.

For `category` `hardcoded-secret`, the quote is checked the same way and then replaced with `[redacted]` everywhere it would be stored or sent onward: the worker record, `discarded`, `findings.json`, `report.md`, and the merge prompt. The merge model does not receive the secret text.

Discarded items are kept in `findings.json` under `discarded` with a reason (`quote`, `schema`, `severity`, `confidence`, `path`). They are not in `report.md`. A count is.

JSON is taken from the reply with the same extractor parse-prd uses. A reply with no JSON discards that slice, records `slice failed`, and continues.

Assign each kept finding an id `w1`, `w2`, … before the merge. The same file and the same quote from two workers collapses to one id. Keep the higher severity.

## Merge

One local agent, `tools=[]`, Grok 4.7 standard preset, timeout `merge_timeout_seconds`. The prompt is `src/cyclopsctl/templates/audit-merge-prompt.md`. Its only input is the kept worker findings (id, file, line, quote, severity, category, why, verify). No other repository text.

The model returns:

```json
{ "keep": [ { "id": "w1", "severity": "medium", "why": "one sentence", "verify": "one sentence" } ] }
```

Python builds the agent section of the report from that list:

- An id that is not a worker finding is ignored.
- A severity higher than the worker's is lowered to the worker's.
- A finding whose id is absent from `keep` is discarded with reason `merge`.
- `file`, `line`, `quote`, and `category` are copied from the worker record. The model cannot change them.

If there are no kept worker findings, do not start the merge agent. `merge` is `skipped`. Exit 0 unless every slice failed, which is exit 2 under [Exit codes](#exit-codes).

If the merge agent fails, times out, or returns no JSON, exit 2. `findings.json` still holds the validated worker findings and the scanner findings, `merge` is `failed`, and `report.md` says the merge did not run. Those agent rows stay marked unmerged so a later reader does not treat them as reviewed.

Scanner rows are written even when the merge fails or is skipped.

## Report

`.cyclopsctl/audit/plan.json` — slices, models, scanner names, not-reviewed count.

`.cyclopsctl/audit/findings.json` — version `1`, `complete`, UTC time, models used, `merge` (`ok`, `skipped`, or `failed`), coverage, scanner errors, scanner findings, agent findings, discarded. Paths in the file are project-relative. No absolute project root.

`.cyclopsctl/audit/report.md` — short, for a person and for a later model:

1. Counts: scanner findings, agent findings, discarded, slices failed.
2. Coverage: files sent to workers, not-reviewed count, the 50-path sample.
3. Scanners: each binary ran, skipped (not installed), or failed (`timeout`, `invalid JSON`, or `exit <code>`). No scanner stdout or stderr.
4. Scanner findings.
5. Agent findings, each with id, severity, category, file, line, quote, why, and verify. Unmerged runs say these were not reviewed by the merge pass.
6. One line: agent rows are hypotheses; scanner rows are tool matches; this command did not confirm either.

If `.cyclopsctl/audit/findings.json` already exists, move the previous `findings.json`, `report.md`, and `plan.json` to `.cyclopsctl/audit/previous/` (one generation, replaced each run) and then write the new files. A crash before the new files are complete must not delete the previous pair. Write to a temp name in the same directory and replace.

`findings.json` includes `complete`. A finished run sets it true. Exit 130 sets it false, and the first line of `report.md` is `Incomplete: interrupted.`

`.cyclopsctl/logs/audit-YYYYMMDDTHHMMSSZ.log` (UTC, no colons) records the plan, each scanner's name, exit code, and finding count, each agent id, and each discard reason. It does not record scanner stdout, scanner stderr, or agent transcripts. The report does not include agent transcripts.

## Modules

| Piece | Role |
|---|---|
| `audit.py` | Index, plan, quote check, report write, orchestration |
| `templates/audit-worker-prompt.md` | Checklist and worker JSON shape |
| `templates/audit-merge-prompt.md` | Keep/drop JSON shape |
| `runner.py` | `create_local_agent` gains optional `tools` and `disallowed_tools`. Default `None` leaves the argument out, so `run` is unchanged. `sdk_supports_tools() -> bool` reports whether the installed SDK has the `tools` field |
| `config.py` | `[audit]` table |
| `cli.py` | `audit` subcommand, `_KNOWN_COMMANDS`, exit codes |
| `cyclopsctl.toml.example` | Commented `[audit]` table |

`audit.py` imports `cursor_sdk` only inside the function that creates an agent, so the index, quote check, and report writer can be tested with no SDK. Scanner execution is an injected callable. The default callable uses `subprocess`.

### What later phases import

The factory phases reuse three things from this phase. They are public names, and a later phase imports them and does not copy them.

| Name | What it does | Who uses it |
|---|---|---|
| `runner.create_local_agent(..., tools=, disallowed_tools=, setting_sources=)` | The one place a restricted local agent is created | Every factory agent, and `docs/prd-guest-machines.md` |
| `runner.sdk_supports_tools()` | True when the installed SDK has the `tools` field. Checks the field, not a version string. Imports `cursor_sdk` inside the function | The factory worker and every job pre-check |
| `audit.find_quote(text, quote, *, max_lines, reported_line=None) -> int \| None` | The full-line quote match in Workers: newline and trailing-whitespace rules, consecutive lines, nearest match. Returns the 1-based first line, or `None` | The docs report in `docs/prd-factory-07-reports.md` |
| `audit.walk_source_files(root, *, max_file_bytes)` | The Index walk: skipped directories, skipped file names, symlink rules, UTF-8 and size checks. Yields POSIX relative paths. No ranking | The docs report |

## Tests

Pytest. No real agent, no real scanner binary, no network. Cover at least:

Index and plan

- A tree with `node_modules`, a lockfile, `.env`, a 200 KB source file, a directory symlink, and one handler that calls `subprocess` selects the handler and counts the others as not reviewed. The symlink is not walked.
- Files are grouped by directory, a slice holds at most `files_per_slice`, and slices past `max_slices` are not reviewed.
- An empty tree writes a report whose coverage says no source files were sent to agents, creates no agent, and still runs scanners unless `--no-scanners`.
- `--dry-run` prints the plan, creates no file under `.cyclopsctl/audit/`, and does not call the agent factory.

Quote check

- A quote of full lines is kept, and a wrong line number is corrected to the nearest match. `CRLF` in the file still matches an `LF` quote.
- A substring of a longer line, a quote not in the file, a 9-line quote, a low severity, a low confidence, an unknown category, and a path outside the slice are discarded with those reasons.
- Two identical quotes collapse to one id.
- A kept `hardcoded-secret` quote is stored and sent to the merge prompt as `[redacted]`. The secret text is absent from `findings.json`, `report.md`, and the log.

Scanners

- A fake `trivy` JSON with one high CVE and one secret produces one vulnerability row and one secret row. The secret row has no matched text, and a `Match` value in the fixture is absent from the findings, the report, and the log.
- The trivy argv includes `--skip-dirs node_modules` and does not include `--skip-db-update`. The gitleaks argv includes `--redact`, `--exit-code 0`, and `--report-path -`.
- When the fake `trivy` is present, `osv-scanner` and `gitleaks` are not called.
- When `trivy` is absent, both of the others are called.
- An OSV vulnerability whose only severity is `CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H` is kept. One whose only severity is `CVSS:3.1/AV:L/AC:H/PR:H/UI:R/S:U/C:L/I:N/A:N` is dropped.
- Timeout and invalid JSON become a scanner error (`timeout` or `invalid JSON`) and the audit still writes agent findings. The log has the exit code and the finding count, not stdout.
- A scanner subprocess does not receive `AWS_SECRET_ACCESS_KEY` from the parent environment, and it does receive `HOME` when the parent has it.
- `--no-scanners` calls none of them. Audit does not load a target `.env`.

Agents

- `create_local_agent` called the way `run` calls it issues an SDK call with no `tools` and no `disallowed_tools` argument.
- `sdk_supports_tools()` is false against a fake options class with no `tools` field, and `cyclopsctl audit --yes` then exits 1 with the SDK message before a worker is created. It is true against a fake class that has the field.
- The worker create call receives `tools=["read", "grep", "glob", "ls"]`, an empty `setting_sources`, and the Composer preset. The merge create call receives `tools=[]`, an empty `setting_sources`, and the Grok 4.7 standard preset.
- A worker reply with no JSON fails that slice only.
- The merge prompt contains worker ids and quotes and does not contain a scanner advisory id.
- A merge `keep` entry cannot raise severity, cannot change the quote, and cannot introduce an id.
- When every kept finding is discarded, the merge agent is not started, `merge` is `skipped`, and the exit code is 0.
- When every slice fails, the merge agent is not started, scanner rows are still written, `merge` is `failed`, and the exit code is 2.
- A merge failure still writes scanner rows and validated worker rows, sets `merge` to `failed`, and exits 2.
- The target's `[routing]` is not consulted. A toml that routes every score to Opus still selects Composer and Grok 4.7 standard when `[audit]` models are blank.
- `max_parallel` other than 1 is a config error and exits 1 before a worker starts.

CLI

- `audit` is not rewritten to `launch`.
- Non-TTY without `--yes` exits 1 and writes nothing.
- A second run moves the first report to `.cyclopsctl/audit/previous/` and leaves it there if the second run exits 2 before replace.
- Exit 130 writes `complete: false` and the report starts with `Incomplete: interrupted.`
- The log file name matches `audit-YYYYMMDDTHHMMSSZ.log`.
- No file outside `.cyclopsctl/audit/` and `.cyclopsctl/logs/` changes.

## Acceptance

With fake agents and fake scanners, the tests above pass, and `python -m pytest` passes.

Manual, once, with a real key, on this repository: `cyclopsctl audit --yes --max-slices 2`. The plan names about 30 files. The command exits 0 or 2. `git status` shows no change outside `.cyclopsctl/`. `report.md` has a coverage section and a scanners section. If a scanner binary is not installed, that section says skipped, not that the repository has no dependency problems.

## Documentation

Update in the same phase: `docs/cli/` page for the command and its line in `docs/index.md`; `docs/setup/cli-configuration.md` for `[audit]` and exit codes 1, 2, and 130; the README command list and the README install section, which states the `cursor-sdk` version the command needs; `cyclopsctl.toml.example`; `pyproject.toml`, where the first task raises the `cursor-sdk` floor to the version it found installed; and a short section in both copies of the operator skill. The README and TOML-example content tests keep passing.

State in that doc: the report is input to a later review, agent rows are unconfirmed, and scanners are optional programs the operator installs.
