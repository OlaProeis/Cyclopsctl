# PRD: Factory listener

Factory sequence **1 of 8**. Launch this tag first. The full order is the Factory sequence list in `docs/index.md`. Sequences 2 through 8 are other PRDs. This file does not require them.

## Overview

Add `cyclopsctl factory listen`. While it runs, it polls GitHub with the `gh` CLI already logged in on the machine, writes a local registry of open issues and pull requests, and records which of those appeared after the first snapshot.

The first successful snapshot is a baseline. Those items are stored and are not events the factory should act on. A later poll emits an opened event only for a number that was absent. Items this command itself would have opened (matching author, label, branch prefix, or body marker) are stored as ignored.

This command does not bind a port, does not call Grok, and does not start an agent. Grok Build automations consume GitHub events inside Grok. Their webhook is an address Grok receives on. They are not a client of this process.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. It does not depend on `docs/prd-parallel.md`, `docs/prd-audit.md`, or `docs/prd-iteration.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-01-listener.md` on a new tag.

`docs/prd-factory-02-floor.md` is sequence 2. It calls `listen_once`. This PRD is the poll, the registry, and the self filter.

## Problem

What the code does today:

- `_KNOWN_COMMANDS` in `src/cyclopsctl/cli.py` has no `factory` entry. An unknown first argument is rewritten to `launch`, so `cyclopsctl factory` would start a run.
- Nothing in `src/cyclopsctl/` shells out to `gh`, parses a GitHub owner/name from `origin`, or stores issues and pull requests.
- The desk, the task queue, and `cyclopsctl run` are unchanged by GitHub activity. A new issue sits on GitHub until a person pastes it into a PRD.

## Goals

- `cyclopsctl factory listen --once` writes `.cyclopsctl/factory/registry.json` and exits 0.
- The first write marks every current open item `baseline`, or `ignored` when a self rule matches. It emits one `baseline` event, not one opened event per item.
- A second poll emits `opened` for a new number, `updated` when the tracked fields change, and `closed` when a stored open item is absent from the open snapshot.
- Self rules are applied in code from the snapshot fields. A prompt cannot override them.
- `cyclopsctl factory status` reads the registry and does not call `gh`.
- Tests inject the `gh` and `git` runners. No network, no real `gh`, no Cursor API key.

## Non-goals

- A listening socket, a public URL, or a webhook handler.
- A Grok automation, a Grok API client, or any prompt.
- Classification, a TUI, a setup wizard, task files, worktrees, commits, pushes, or pull-request creation. `docs/prd-factory-02-floor.md` owns those.
- GitHub hosts other than `github.com`.
- More than 200 open issues and 200 open pull requests in one snapshot.
- Closing, labeling, or commenting on GitHub.
- Editing the task store, handover files, desk files, or the project source.
- A new Python dependency. JSON uses the stdlib. `write_atomic` in `src/cyclopsctl/state.py` writes the registry.

## Terms

- **Baseline:** an item present on the first successful snapshot. Disposition `baseline`.
- **Opened:** a number that appears on a later snapshot. Disposition `open`, unless a self rule sets `ignored`.
- **Self item:** author login equals the authenticated `gh` login or an entry in `ignoreAuthors`, or a label is `cyclopsctl-factory`, or a pull-request head ref starts with `factory/`, or the body contains a line `Cyclopsctl-Factory-Job: <digits>`.
- **Snapshot:** the issues and pull requests `gh` returned for one poll.

## Command

`factory` is a `_KNOWN_COMMANDS` entry. `cyclopsctl factory` must not be rewritten to `launch`.

```text
cyclopsctl factory listen [--project-root PATH] [--once] [--interval SECONDS]
cyclopsctl factory status [--project-root PATH] [--format json|plain]
```

Bare `cyclopsctl factory` prints the subcommand help to stdout and exits 0. It does not poll and does not open a window. The floor in `docs/prd-factory-02-floor.md` replaces that bare-TTY behavior later.

`--project-root` defaults to the current directory.

| Invocation | Behavior |
|---|---|
| `listen --once` | One snapshot. Exit 0 on success. Exit 1 on a startup or poll error. Write nothing when the poll errors before a registry exists. |
| `listen` | Hold the listener lock and call the same poll on a loop. Sleep `intervalSeconds` between polls, in 1-second steps so Ctrl+C lands within a second. A poll error after a registry exists prints the error, appends an `error` event, keeps the registry, and waits for the next interval. |
| `--interval SECONDS` | This process only. Integer >= 60. Overrides config. `0` or a negative value is a usage error, exit 1. |
| `status` | No lock, no `gh`. Plain text is the default. |
| `status --format json` | The registry document. |

### Exit codes

| Code | When |
|---|---|
| 0 | `--once` wrote a registry. A loop ends only by Ctrl+C, which is 130, not 0. `status` found a registry. Bare `factory` help. |
| 1 | `gh` or `git` missing, auth failed, origin missing or not `github.com`, registry repo does not match origin, bad config, usage error, lock held, `status` with no registry. `--once` also uses 1 when the poll itself fails. |
| 130 | Ctrl+C during `listen`. The registry stays at the last successful poll. |

No `CURSOR_API_KEY` check. Listen does not load the project `.env`.

## Repository and login

`detect_repo` runs git and accepts only these origin shapes, with an optional `.git` suffix and an optional trailing slash:

- `https://github.com/<owner>/<repo>`
- `ssh://git@github.com/<owner>/<repo>`
- `git@github.com:<owner>/<repo>`

Anything else exits 1 and includes the origin string. Owner and repo are the two path segments. A missing `origin` exits 1 with `no origin remote`.

The git runner is an injected callable. The default runs `git -C <project-root>` with `GIT_TERMINAL_PROMPT=0` and stdin `DEVNULL`. The argv for origin is `remote get-url origin`. The argv for the work-tree check is `rev-parse --is-inside-work-tree`. A non-repo exits 1.

Login is `gh api user --jq .login`. Empty stdout exits 1 with `gh auth login`. The default `gh` runner uses `GH_PROMPT_DISABLED=1` and stdin `DEVNULL`, and it does not inherit `CURSOR_API_KEY` stripping beyond what the parent already has. It does inherit the environment, because `gh` needs its own credential store. Stdout and stderr are captured. A non-zero exit includes the first stderr line in the process error. `gh` not found (`FileNotFoundError`) exits 1 with `gh was not found on PATH. Install GitHub CLI and run gh auth login.`

## Config

Path: `.cyclopsctl/factory/config.json`. Listen never creates or rewrites this file.

A missing file uses the defaults. A present file is JSON, version `1`. `tomllib` is not used. Extra top-level keys (`floor`, `setupComplete`, and anything else) are ignored and left on disk because listen does not write the file.

```json
{
  "version": 1,
  "listen": {
    "intervalSeconds": 14400,
    "watchIssues": true,
    "watchPulls": true,
    "openLimit": 200,
    "ignoreAuthors": []
  }
}
```

| Key | Rule |
|---|---|
| `version` | Integer `1`. Anything else exits 1. |
| `listen` | Object. Missing object uses defaults. |
| `intervalSeconds` | Integer >= 60. Default 14400. |
| `watchIssues`, `watchPulls` | Booleans. Both false exits 1 with `Watch issues or pull requests.` |
| `openLimit` | Integer from 1 to 200 inclusive. Default 200. |
| `ignoreAuthors` | Array of non-empty strings. Default `[]`. The authenticated login is always added in memory and does not have to appear here. |
| Any other key inside `listen` | Exit 1, name the key. |

`--interval` still overrides `intervalSeconds` for that process.

## GitHub snapshot

One poll, when the corresponding watch flag is true:

```text
gh issue list --repo OWNER/REPO --state open --limit N --json number,title,body,author,createdAt,updatedAt,labels,url
gh pr list --repo OWNER/REPO --state open --limit N --json number,title,body,author,createdAt,updatedAt,labels,url,headRefName,baseRefName,isDraft
```

`N` is `openLimit`. A disabled watch skips that command and treats that side as an empty list. It does not close items of that kind already in the registry. Closing happens only for a kind that was fetched. This stops a `watchIssues: false` poll from marking every stored issue closed.

Parse with `json.loads`. A non-zero `gh` exit or invalid JSON fails the poll. Failed poll behavior is in Command.

Each row becomes one snapshot item:

| Field | Source |
|---|---|
| `kind` | `issue` or `pull` |
| `number` | JSON `number`, integer > 0 |
| `title` | string, empty string when missing |
| `url` | string |
| `body` | first 20000 characters. `bodyTruncated` true when the source was longer |
| `author` | `author.login` when `author` is an object, otherwise `""` |
| `labels` | sorted list of `labels[].name` strings |
| `createdAt`, `updatedAt` | strings as GitHub returned them |
| `headRefName`, `baseRefName` | pull requests only. Issues store JSON `null` |
| `isDraft` | pull requests only. Issues store false |

A row with a missing or non-integer `number` fails the poll. Duplicate numbers inside one list fail the poll.

When the returned list length equals `openLimit`, the poll result is `truncated: true` for that kind. The registry still saves those rows. Stderr gets one line: `issue list truncated at 200` or `pull list truncated at 200`.

## Self filter

`self_ignore_reason(item, login, ignore_authors) -> str | None`. First match wins:

| Order | Reason | Match |
|---|---|---|
| 1 | `author` | `item.author` equals `login` or any `ignoreAuthors` entry. Comparison is case-sensitive. An empty author matches nothing. |
| 2 | `label` | a label equals `cyclopsctl-factory` |
| 3 | `branch` | kind `pull` and `headRefName` starts with `factory/` |
| 4 | `body` | a line matches `^Cyclopsctl-Factory-Job: [0-9]+$` |

`origin` is `factory` when the reason is one of those four. `origin` is `external` when the reason is null. Reason `operator` is not produced here. Listen leaves an existing `operator` reason in place, and the item stays `ignored`.

## Registry

`.cyclopsctl/factory/registry.json`, version `1`, written with `write_atomic` only after a successful poll. Load failures (missing file is not a failure for listen; invalid JSON, a non-object, or `version` other than 1) exit 1 and do not overwrite the file.

```json
{
  "version": 1,
  "repo": "owner/name",
  "login": "octocat",
  "bootstrapped": true,
  "items": {
    "issue:12": {
      "kind": "issue",
      "number": 12,
      "title": "Crash on empty input",
      "url": "https://github.com/owner/name/issues/12",
      "body": "...",
      "bodyTruncated": false,
      "author": "someone",
      "labels": [],
      "headRefName": null,
      "baseRefName": null,
      "isDraft": false,
      "createdAt": "2026-12-01T10:00:00Z",
      "updatedAt": "2026-12-01T10:00:00Z",
      "firstSeenAt": "2026-12-01T12:00:00Z",
      "lastSeenAt": "2026-12-01T12:00:00Z",
      "state": "open",
      "disposition": "baseline",
      "origin": "external",
      "ignoreReason": null,
      "fingerprint": "<sha256>"
    }
  }
}
```

Item id is `issue:<number>` or `pull:<number>`.

`fingerprint` is the sha256 hex of the UTF-8 JSON, with `sort_keys` true and compact separators, of this object only: `title`, `body`, `labels`, `headRefName`, `baseRefName`, `isDraft`, `author`.

Listen owns those fields and `kind`, `number`, `url`, `bodyTruncated`, `createdAt`, `updatedAt`, `firstSeenAt`, `lastSeenAt`, `state`, `fingerprint`. On an update it may change `disposition`, `origin`, and `ignoreReason` only under the rules below. Every other key on an item (`class`, `confidence`, `summary`, `action`, `classifiedAt`, `jobState`, `pullNumber`, `landedSha`, `landedBranch`, and any key this PRD does not name) is copied from the previous item onto the saved item. A full-document rewrite that drops unknown keys is a bug.

`firstSeenAt` is set once. `lastSeenAt` changes on every successful poll that still sees the item. Timestamps written by this command are UTC `YYYY-MM-DDTHH:MM:SSZ` from an injected clock.

`repo` is `owner/name`. When the file exists and `repo` differs from the detected origin, exit 1 with `registry is for <repo>` and do not poll. A login change updates `login`, recomputes self rules, and appends one event `{"type":"login","login":"<new>"}`.

## Snapshot apply

`apply_snapshot(registry, snapshot, now) -> (registry, events)` is pure. No I/O.

`registry` may be null for the first poll. Null starts an empty document and `bootstrapped` false.

For each snapshot item whose id is new:

| `bootstrapped` before this poll | Self reason | Disposition | Event type |
|---|---|---|---|
| false | null | `baseline` | none (the summary event covers them) |
| false | set | `ignored` | none |
| true | null | `open` | `opened` |
| true | set | `ignored` | `ignored` |

The first successful poll sets `bootstrapped` true after items are stored, and its event list is exactly one object: `type` `baseline`, with counts `issues`, `pulls`, `ignored`, and `truncated`. Per-item opened events are not emitted on that poll.

For an id that already exists and is in the snapshot:

- Refresh listen-owned fields. Keep `firstSeenAt`. Set `state` to `open`.
- Copy preserved keys.
- When the self reason is set, set disposition `ignored`, `ignoreReason` to that reason, and `origin` to `factory`. Emit `ignored` only when the previous disposition was not `ignored`.
- When the self reason is null and `ignoreReason` is `operator`, leave disposition `ignored` and leave `origin` unchanged. Emit nothing for the filter.
- When the self reason is null and `ignoreReason` was `author`, `label`, `branch`, or `body`, set disposition `open`, `ignoreReason` null, and `origin` `external`. Emit `opened`.
- When the disposition is `baseline`, the self reason is null, and the fingerprint changed, leave disposition `baseline` and emit `updated`.
- When the disposition is `open` and the fingerprint changed, leave disposition `open` and emit `updated`.
- When the disposition is any other string, including `landed`, the self reason is null, and the item is still in the snapshot, leave that disposition unchanged. Emit `updated` when the fingerprint changed.
- A fingerprint match emits neither `updated` nor `opened`.

For a stored item with `state` `open` whose kind was fetched in this poll and whose id is absent from the snapshot: set `state` and disposition to `closed`, set `lastSeenAt` to `now`, and emit `closed`. Do not delete the item. Preserved keys stay.

A closed item that appears again follows the "id already exists" rules, except disposition becomes `open` (or `ignored` when a self reason matches) even if it used to be `baseline`. Emit `opened` or `ignored`.

Sort events by id after the single baseline summary. `opened`, `updated`, `closed`, and `ignored` use this shape:

```json
{"at":"2026-12-01T12:00:00Z","type":"opened","id":"issue:12","kind":"issue","number":12,"title":"Crash on empty input","reason":null}
```

`reason` is the self reason for `ignored`, otherwise null. `updated` and `closed` use the same shape.

## Events

Append-only `.cyclopsctl/factory/events.jsonl`. One JSON object per line, UTF-8, newline terminated. Listen appends the events from `apply_snapshot` after the registry write succeeds. A crash between the two leaves a registry ahead of the log. The next poll repairs nothing in the log. Status does not read the log.

An `error` event is `{"at":"...","type":"error","message":"<one line>"}`. The message is the exception text with newlines replaced by spaces, clipped to 300 characters. No registry write on that path.

## Lock

Both the listen loop and a later floor call `try_lock` on `.cyclopsctl/factory/listener`. That function locks `.cyclopsctl/factory/listener.lock` via `lock_path_for`.

`listen_once` does not take the lock. `listen` (the CLI loop and `--once`) takes it before the first poll and releases it on the way out, including on exit 1 and on Ctrl+C. When `try_lock` returns false, exit 1 with `factory listener already running` and do not call `gh`.

`try_lock` is re-entrant in the thread that holds it. `release_lock` drops it on the first release. Nested calls must not release early. The CLI holds the lock in one place, around the loop.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/__init__.py` | Package marker. Importing it does not import `cursor_sdk` or the run loop |
| `src/cyclopsctl/factory/config.py` | `load_listen_config` |
| `src/cyclopsctl/factory/git_repo.py` | `detect_repo` |
| `src/cyclopsctl/factory/github.py` | `gh` argv, JSON rows, login |
| `src/cyclopsctl/factory/registry.py` | load, save, `apply_snapshot`, `self_ignore_reason`, fingerprint |
| `src/cyclopsctl/factory/listen.py` | `listen_once`, CLI loop, event append |
| `src/cyclopsctl/cli.py` | `factory` subcommand and `_KNOWN_COMMANDS` |

`listen_once(project_root, *, now, gh, git) -> ListenResult` detects the repo, loads config, fetches the snapshot, loads the registry, calls `apply_snapshot`, saves, and appends events. The runners are keyword arguments so tests pass fakes. The default runners are the production ones.

A registry save uses `write_atomic`. Event append opens the file with append mode and creates parent directories.

## Tests

Pytest. No network, no `gh` binary, no git binary, no SDK. Temporary directories.

`tests/test_factory_repo.py`

- The three origin shapes yield the same owner and repo, including a `.git` suffix.
- `https://gitlab.com/owner/repo` exits as a detect error and includes the URL.
- A missing origin is an error whose message contains `no origin remote`.

`tests/test_factory_registry.py`

- A null registry plus two issues and one self-authored pull becomes `bootstrapped` true, dispositions `baseline` or `ignored`, and the only event is `baseline` with `ignored` 1.
- The next snapshot adds one issue and changes a baseline title. Events are `opened` for the new issue and `updated` for the title. The baseline disposition stays `baseline`.
- An item missing from a fetched kind becomes `closed` and remains in `items`.
- A closed item that returns becomes `open` and emits `opened`.
- Author, label, `factory/` head, and a body line `Cyclopsctl-Factory-Job: 12` each set `ignored` and `origin` `factory`. A line that merely mentions the marker mid-sentence does not match.
- `ignoreReason` `operator` survives a snapshot that no longer matches a self rule.
- A previous item key `class` with value `bug` is still `bug` after a title change.
- A fingerprint-stable poll emits no `updated` event.
- `watchIssues` false does not close a stored issue when the issue list was not fetched. The function receives a snapshot that says which kinds were fetched. A missing kind is not an empty kind.

`tests/test_factory_listen.py`

- `--once` with fake runners writes the registry and one baseline line in `events.jsonl`.
- A fake `gh` failure on the first poll leaves no registry file.
- A fake `gh` failure on the second poll leaves the first registry bytes unchanged and appends an `error` event.
- A registry whose `repo` is `other/repo` does not call `gh`.
- `openLimit` 1 with two returned rows is a truncated poll. The implementation passes `--limit 1` and, when the fake returns one row because that is what `gh` would do, `truncated` is true. The test fake returns a list of length 1 and a flag is unnecessary: truncation is `len(rows) == openLimit`.
- Config `intervalSeconds` 30 exits 1 before `gh`.
- An unknown `listen` key exits 1. A top-level `floor` object does not.
- Listen does not create `config.json`.

`tests/test_factory_cli.py`

- `factory` is not rewritten to `launch`. Bare `factory` exits 0 and does not create `.cyclopsctl/factory/`.
- `status` with no registry exits 1.
- `status --format json` prints `bootstrapped`.
- A second `listen --once` while the lock is held exits 1 with `factory listener already running` and does not change the registry. The test holds `try_lock` on `.cyclopsctl/factory/listener` in-process. That is the same lock, and `try_lock` is re-entrant in one thread, so the test holds it from a second thread.

Importing `cyclopsctl.factory` in a subprocess does not put `cursor_sdk` in `sys.modules`. Follow the shape of `tests/test_desk_import_boundary.py`.

## Acceptance

```bash
python -m pytest tests/test_factory_repo.py tests/test_factory_registry.py tests/test_factory_listen.py tests/test_factory_cli.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. In a GitHub checkout where `gh auth status` already succeeds: `cyclopsctl factory listen --once`. `status` prints the open counts. A second `--once` prints no opened lines when GitHub did not gain an item. `git status` shows no change outside `.cyclopsctl/factory/`.

## Documentation

Update in the same phase:

- `docs/cli/factory-listen.md` — the command, the baseline rule, the self filter, the registry path, and exit codes. One line in `docs/index.md` under CLI.
- The README command list: one line for `cyclopsctl factory listen`.
- Both operator skills, `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` and `.cursor/skills/cyclopsctl/SKILL.md`. A short subsection that states the command polls `gh`, the first snapshot is a baseline, and self items stay ignored.

The phase-PRD bullet for this file is already in `docs/index.md`. Do not add a second one.

State in that doc: the listener does not open a port, and it does not act on items that were already open when the registry was first written.
