# PRD: Factory floor on the desk

Build order step **3**. Launch this tag after `docs/archive/prd-factory-01-listener.md` and `docs/archive/prd-audit.md` are done. The order is the Build order list in `docs/index.md`.

## Overview

The pipeline desk becomes the factory window. There is no second TUI.

This phase adds the parts that let a person see what came in:

- `cyclopsctl factory setup` asks which factory actions are on and writes the config.
- `cyclopsctl factory work` is a background worker. It holds the listener lock, polls GitHub on the interval, and classifies new items with a read-only agent.
- The desk gains a factory pane below the queue: a status line, the open items, and a detail view. The desk reads files. It never calls `gh` and never starts an agent.
- `cyclopsctl factory ignore` and `cyclopsctl factory promote` do from a shell what the pane keys do.

Nothing in this phase starts code work. A classified item says `human` in its action column until `docs/prd-factory-03-jobs.md` is built. That PRD adds the approve path, the issue job, and the land.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-02-floor.md` on a new tag. The poll, the registry, `update_registry`, the self filter, and `listen_once` already exist. This PRD calls them. `create_local_agent` already accepts `setting_sources`, from `docs/archive/prd-context.md`, and `tools`, from `docs/archive/prd-audit.md`.

## Problem

What the code does after the listener ships:

- `cyclopsctl factory listen` writes `.cyclopsctl/factory/registry.json` and `.cyclopsctl/factory/events.jsonl`. The first snapshot is baseline. Self items are `ignored`. Unknown item keys are preserved across polls.
- Nothing classifies an item, and nothing asks the operator which factory actions are on.
- The desk (`desk.py`, `desk_session.py`, `desk_tui.py`) shows `queue.json` rows and manual runs. Its keys are `a`, `d`, `s`, `g`, `x`, Space, `j`, `k`, the arrows, and `q`. It does not read `.cyclopsctl/factory/`.
- The desk has two threads. The TUI thread draws and reads keys. The session thread applies queue changes and watches children. `try_lock` keeps its handles per thread.

An earlier draft of this PRD built a separate floor window for Windows. That window polled, classified, and ran jobs on the thread that also read keys, so a 180-second classification froze the keys. It tracked children by pid. It also left the operator with two windows to watch. This PRD replaces that design.

## Goals

- `cyclopsctl factory setup` writes `.cyclopsctl/factory/config.json` with `setupComplete` true, on any platform with a terminal.
- `cyclopsctl factory work` polls and classifies without a terminal, on any platform.
- A local read-only agent may set `class` and `summary`. Python sets `action`. The model cannot set `action`.
- With the factory set up, the desk shows one factory status line at all times and the open items when there are any. `f` moves focus between the queue and the factory pane.
- With the factory not set up, the desk draws exactly what it draws today.
- A failure inside the factory pane code does not stop the desk from drawing the queue or supervising a run.
- The desk starts the worker when the factory is set up, unless the operator turned that off.
- Tests inject `gh`, `git`, the agent factory, the process starter, and the clock. No network and no live Cursor call.

## Non-goals

- Starting a job, landing a pull request, or opening a pull request. `docs/prd-factory-03-jobs.md` owns those.
- Commenting on GitHub. `docs/prd-factory-04-talk.md` owns that.
- A second window, a second key reader, or a floor process that owns a terminal.
- A `gh` call or an agent call from the desk process, except the setup questions the operator opens with `c`.
- Classifying baseline, ignored, or closed items.
- Starting work on a feature, a question, a security item, or a low-confidence bug. There is no override key.
- Binding a port or calling Grok.
- A model that decides `action`.
- Deduplication, label edits on other people's items, review agents, visual checks, check repair, chat intake, and error-tracker intake.
- Changing what `a`, `d`, `s`, `g`, `x`, Space, or `q` do while the queue has focus.

## Rollout safety

This phase edits the desk, and the desk supervises the run that builds this phase. The install is editable. A desk that restarts mid-phase loads the half-built code.

- The desk checks one thing before it touches factory code: `.cyclopsctl/factory/config.json` exists and its `setupComplete` is true. It reads that file with the stdlib. When the check fails, the desk imports nothing from `cyclopsctl.factory`, draws no factory line, and starts no worker.
- Do not run `cyclopsctl factory setup` on the checkout that is building this phase until the tag is finished. Until then that check fails, and the desk behaves as it does today.
- The desk imports `cyclopsctl.factory.inbox` inside the function that builds the pane, not at module import. Every call from the desk into factory code sits in a `try` that catches `Exception`. On a failure the pane is one line, `Factory pane error: <first line>`, the error goes to `desk.log`, and the queue view, the keys, and run supervision continue.
- The worker start in the session thread sits in its own `try`, after the existing tick steps. An exception there cannot skip `_reap` or `_pump_waiting`.
- `create_local_agent` is called with `tools` and `setting_sources`. The run loop's own calls do not change.
- `tests/test_desk_import_boundary.py` keeps passing. Importing `cyclopsctl.factory.inbox` does not import `cursor_sdk`.
- Existing desk tests keep passing unchanged. A desk test in this phase renders the desk with no factory config and compares the output to a render made before the factory pane existed.

## Terms

- **Worker:** the `cyclopsctl factory work` process. It is the one poller while it runs.
- **Pane:** the factory section of the desk.
- **Focus:** `queue` or `factory`. It decides which keys act.
- **Set up:** `config.json` exists and `setupComplete` is true.

## Config

`.cyclopsctl/factory/config.json` version `1`. The listener reads `listen` and ignores every other top-level key. Setup is the only writer.

```json
{
  "version": 1,
  "setupComplete": true,
  "listen": {
    "intervalSeconds": 14400,
    "watchIssues": true,
    "watchPulls": true,
    "openLimit": 200,
    "ignoreSelf": true,
    "ignoreAuthors": []
  },
  "floor": {
    "classify": true,
    "classifyPerPoll": 10,
    "autoStartWorker": true
  }
}
```

`load_floor_config` validates after the listener validation of `listen` has passed:

| Key | Rule |
|---|---|
| `setupComplete` | Boolean. Missing counts as false. |
| `floor` | Object. Required once setup is complete. |
| `classify` | Boolean. |
| `classifyPerPoll` | Integer from 1 to 50. Default 10. The most classifications the worker starts between two polls. |
| `autoStartWorker` | Boolean. Default true. |
| Any other key inside `floor` | Exit 1, name the key. Later phases add their own keys to this table. |

Top-level keys this PRD does not name, such as `scout`, are not validated here.

## Setup

```text
cyclopsctl factory setup [--project-root PATH]
```

Setup needs a terminal. Without one it exits 1 with `factory setup needs a terminal.` and writes nothing. It runs on every platform.

Startup calls `detect_repo` and the login request from the listener modules. A failure prints that error and exits 1. Nothing is written. Setup then prints the repository and the login.

The questions are sequential `input()` prompts, the same pattern as the desk's add-row prompts. The input function and the print function are injected in tests. Empty input keeps the default. A yes/no question accepts `y`, `yes`, `n`, and `no` in any case and asks again for anything else. `q`, or end of input, exits 0 and writes nothing.

| Question | Default | Stored as |
|---|---|---|
| `Watch issues? [Y/n]` | yes | `listen.watchIssues` |
| `Watch pull requests? [Y/n]` | yes | `listen.watchPulls` |
| `Ignore items you open yourself (<login>)? [Y/n]` | yes | `listen.ignoreSelf` |
| `Classify new items with an agent? [Y/n]` | yes | `floor.classify` |
| `Poll every how many hours? [4]` | 4 | Integer 1 through 168. `listen.intervalSeconds = hours * 3600` |
| `Start the factory worker with the desk? [Y/n]` | yes | `floor.autoStartWorker` |

An existing file supplies the defaults instead of the table's. Both watch answers `no` prints `Watch issues or pull requests.` and asks the two watch questions again.

After the questions, setup prints what the factory does not do, so the operator does not look for a switch:

```text
Not available:
  Deduplicate reports
  Write labels on other people's items
  Remote reproduction
  Two factory jobs at once
  Second agent reviewing a diff
  Visual checks on a preview
  Repair a failed GitHub check
  Error tracking, chat intake, fleet migrations
```

Then it prints the answers and asks `Write this setup? [Y/n]`. Yes writes `config.json` with `setupComplete` true via `write_atomic`. The write keeps `listen.openLimit` and `listen.ignoreAuthors` from the previous file, or the listener defaults. It copies every top-level key it does not own, such as `scout`, onto the new document unchanged. It does not reset the registry.

Later phases add questions to this list. Each PRD says where its questions go.

## Worker

```text
cyclopsctl factory work [--project-root PATH] [--once] [--interval SECONDS]
```

The worker needs no terminal and runs on every platform.

Startup, in order:

1. Load the config. Not set up exits 1 with `Run cyclopsctl factory setup first.`
2. `detect_repo`. A failure exits 1.
3. Take the listener lock with the listener's `take_listener_lock`, which retries for 2 seconds. A lock still held exits 1 with `factory listener already running`. A worker and a `factory listen` process cannot run together.
4. `load_project_env(project_root)`, so a `CURSOR_API_KEY` that lives only in `.env` reaches the classifier.

The loop runs in 1-second steps so Ctrl+C lands within a second. Each step does the first of these that applies:

| Order | Condition | Step |
|---|---|---|
| 1 | The poll deadline has passed, or `.cyclopsctl/factory/poll.request` exists | Delete the request file. Call `listen_once`. Set the deadline to now plus `intervalSeconds`. Reset the classification budget to `classifyPerPoll`. |
| 2 | `classify` is true, the budget is above zero, and an item is eligible | Classify one item. Subtract one from the budget. |
| 3 | Otherwise | Sleep one second. |

The first step of a new worker is always a poll.

The worker reloads `config.json` when its modification time changes. A load error keeps the previous config and stores the message as `lastError`.

A poll error after a registry exists appends an `error` event, keeps the registry, and waits for the next deadline, as the listen loop does. A poll error before a registry exists does the same in the loop. With `--once` it exits 1.

`--once` runs one poll, then classifies until the budget is spent or no item is eligible, then exits 0. `--interval` overrides `intervalSeconds` for this process, with the listener's rule.

Ctrl+C releases the lock and exits 130.

The worker writes `.cyclopsctl/factory/worker.json` with `write_atomic` after each poll and whenever a field changes:

```json
{
  "version": 1,
  "pid": 4242,
  "startedAt": "2026-12-08T10:00:00Z",
  "lastPollAt": "2026-12-08T10:00:03Z",
  "nextPollAt": "2026-12-08T14:00:03Z",
  "classify": "ok",
  "lastError": null
}
```

`classify` is `ok`, `off`, `needs key`, or `needs sdk`. The file is a display aid. Whether a worker is running is decided by probing the listener lock, not by this file and not by the pid.

The worker log is whatever the process prints. The desk redirects it to `.cyclopsctl/logs/factory-work.log`.

## Classification

An item is eligible when its disposition is `open`, it has no `class`, and its `classifyAttempts` is below 3. The lowest `kind` then `number` goes first.

The agent is local. The call is `create_local_agent` with `tools=["read", "grep", "glob", "ls"]`, `setting_sources=[]`, and the Composer standard preset `run` uses for scores 1–5. The project's `[routing]` is not read. Timeout 180 seconds, then cancel. `cwd` is the project root.

The worker opens the SDK bridge with `managed_sdk_bridge(project_root)` when it has an item to classify and closes it when no eligible item is left. An idle worker holds no bridge process.

| Condition | Result |
|---|---|
| No `CURSOR_API_KEY` | Do not call the agent. Leave `class` unset. `worker.json` `classify` is `needs key`. |
| The installed SDK does not accept `tools` | Do not call the agent. `classify` is `needs sdk`. `docs/archive/prd-audit.md` supplies the check. |
| The agent fails to start, errors, or times out | Add one to `classifyAttempts`. After the third, store `class` `unclear`, `confidence` `low`, `summary` `classifier failed`. |

Prompt file: `src/cyclopsctl/templates/factory-classify-prompt.md`. It includes the kind, number, title, body, labels, and, for a pull request, the head and base branch names. It asks for one JSON object and no other text:

```json
{"class":"bug","confidence":"high","summary":"Empty input crashes the parser."}
```

`class` is `bug`, `feature`, `question`, `security`, or `unclear`. `confidence` is `high` or `low`. `summary` is one sentence, at most 240 characters.

Invalid JSON, an unknown class, or a missing summary sends one repair message that quotes the error. A second failure stores `class` `unclear`, `confidence` `low`, `summary` `classifier reply was not valid JSON`.

Python then sets `action` and ignores any `action` field on the model object. `decide_action` is a pure function:

| Condition | `action` |
|---|---|
| class `bug`, confidence `high`, kind `issue`, issue pipeline on | `propose-fix` |
| class `bug`, confidence `high`, kind `pull`, pull pipeline on, item is not a draft, cached check is `success` | `land-experimental` |
| anything else | `human` |

In this phase both pipeline inputs are the constant false, so every item is `human`. `docs/prd-factory-03-jobs.md` supplies the two settings and the check cache. The table is here so the rule has one home.

The worker stores `class`, `confidence`, `summary`, `action`, and `classifiedAt` on the registry item through `update_registry`. A later poll keeps them.

## Inbox

`src/cyclopsctl/factory/inbox.py` is what the desk and the shell verbs share. It imports no SDK and runs no `gh`.

`load_inbox(project_root, *, now) -> Inbox | None` returns `None` when the factory is not set up. Otherwise it reads `config.json`, `registry.json`, and `worker.json`, probes the listener lock, and returns:

- the repository and the login
- the worker state: `running` when the listener lock is held by another process, otherwise `stopped`, plus `nextPollAt`, `classify`, and `lastError`
- the counts of `baseline`, `open`, `ignored`, and `closed`
- the rows: every item with disposition `open`, then every item with disposition `baseline`, each ordered by kind then number

A missing or unreadable `registry.json` gives zero counts and no rows. It is not an error.

The probe is `try_lock` then `release_lock` on `.cyclopsctl/factory/listener`. It is safe only in a process that never holds that lock, because a probe by the holder would release the holder's own lock. The desk never holds it. The worker does not call `load_inbox`. The probe holds the lock for an instant, which is why a real taker retries for 2 seconds.

Two actions, both through `update_registry`:

| Function | Rule |
|---|---|
| `ignore_item(project_root, item_id)` | On an `open` or `baseline` item, set disposition `ignored` and `ignoreReason` `operator`. Append an `ignored` event with `reason` `operator`. Any other disposition is an error and writes nothing. |
| `promote_item(project_root, item_id)` | On a `baseline` item, set disposition `open`. Append a `queued` event. Any other disposition is an error and writes nothing. |

A promoted item has no `class`, so the worker classifies it on its next step.

The shell verbs call those functions:

```text
cyclopsctl factory ignore ID [--project-root PATH]
cyclopsctl factory promote ID [--project-root PATH]
```

`ID` is `issue:<number>` or `pull:<number>`. Exit 0 on a change. Exit 1 on an unknown id, a wrong disposition, a missing registry, or `registry is busy`.

`cyclopsctl factory status` plain output gains the class and the action after each open row. `--format json` is still the registry document.

## Desk pane

The pane exists only when the factory is set up.

### What is drawn

Below the queue table and the manual runs, above the footer:

```text
Factory  owner/name  worker running  next poll 3h12m  open 2  baseline 14  ignored 3  closed 1
```

The worker part is `worker running`, `worker stopped`, or `worker failed`. The poll part is omitted when the worker is not running. `lastError`, when set, follows as one dim line.

The item table is drawn when there is at least one open row, or when the factory has focus. Columns: kind, number, title, class, action, state. `b` switches the table to the baseline rows and back. Ignored and closed items are never rows. The table shows at most eight rows, scrolled so the selected row is visible. A row count line says how many are hidden.

The class column shows the stored class, or `needs key`, `needs sdk`, or nothing while the item waits for the worker. The state column is empty in this phase.

Enter toggles a detail block for the selected row: url, author, labels, class, confidence, summary, action, and the first 20 lines of the body.

With queue focus, the footer key line gains `f factory`. With factory focus, the footer key line is:

```text
f queue  j/k move  Enter detail  y promote  n ignore  b baseline  r poll  c setup  q quit
```

### Keys

`DeskTUI` holds a `focus` value, `queue` at start.

| Key | Focus | Action |
|---|---|---|
| `f` | either | Switch focus. When the factory is not set up, stay on the queue and show `Factory is not set up. Run cyclopsctl factory setup.` |
| `j` / `k` / Up / Down | factory | Move the row selection |
| Enter | factory | Toggle the detail block |
| `b` | factory | Toggle baseline rows |
| `y` | factory | On a baseline row, `promote_item`. On any other row, show `Left for a person.` and write nothing |
| `n` | factory | `ignore_item` on the selected row |
| `r` | factory | When the worker is running, create `.cyclopsctl/factory/poll.request`. Otherwise show `Factory worker is not running.` |
| `c` | factory | Stop the Live view, run the setup questions in this process, start the Live view again. Same suspend pattern as add-row |
| `a`, `d`, `s`, `g`, `x`, Space | factory | Ignored |
| `q` | either | Quit the desk, as today |
| every existing queue key | queue | Unchanged |

`promote_item` and `ignore_item` run on the session thread through the existing command queue, so a busy registry lock does not hold the key thread. A failure becomes the pane's inline error.

Later phases add keys for factory focus only: `y` on more rows, `p`, `m`, and `u`.

### Worker supervision

The session thread checks every 5 seconds, after its existing tick steps. It starts a worker when all of these hold: the factory is set up, `floor.autoStartWorker` is true, the desk has no live worker child, and the listener lock probe finds the lock free.

```text
<sys.executable> -m cyclopsctl factory work --project-root <project-root>
```

The child has no window (`detached_console_popen_kwargs()`), stdin `DEVNULL`, and stdout and stderr appended to `.cyclopsctl/logs/factory-work.log`. Its environment is the desk's, without `IDE_ENV_VARIABLES`, the bridge variables, `CYCLOPSCTL_DESK_RUN_ID`, and `CYCLOPSCTL_DESK_DIR`.

A worker child that exits within 15 seconds, twice in a row, stops the auto-start for this desk process. The pane says `worker failed`, and the next line names the log file. Leaving the setup questions with a written config clears that state.

On quit the desk calls `terminate()` on the worker child it started and waits at most 2 seconds. It does not touch a worker it did not start. A desk that dies leaves its worker running. The next desk sees the lock held and starts no second one.

A desk that a run started minimized follows the same rule. The operator who does not want a worker behind every desk answers `no` to the auto-start question and runs `cyclopsctl factory work` when wanted.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/config.py` | Extend with `load_floor_config`. Keep `load_listen_config` behavior |
| `src/cyclopsctl/factory/setup.py` | Questions and the config write. No SDK |
| `src/cyclopsctl/factory/work.py` | Worker loop, `worker.json`, poll request |
| `src/cyclopsctl/factory/classify.py` | Prompt, parse, `decide_action` |
| `src/cyclopsctl/factory/inbox.py` | `load_inbox`, `ignore_item`, `promote_item`. No SDK, no `gh` |
| `src/cyclopsctl/templates/factory-classify-prompt.md` | Classifier prompt |
| `src/cyclopsctl/desk_tui.py` | Focus, pane render, factory keys, footer |
| `src/cyclopsctl/desk_session.py` | Factory commands on the session thread, worker supervision |
| `src/cyclopsctl/cli.py` | `factory setup`, `factory work`, `factory ignore`, `factory promote` |

`classify.py` imports `cursor_sdk` only inside the function that creates an agent. `work.py` imports `classify.py` only when it has an item to classify.

## Tests

Pytest. No network, no real `gh`, no real agent, no console window, no real child process.

`tests/test_factory_config.py`

- A file with only `listen` still loads in the listener helper, and the floor helper reports setup incomplete.
- `classifyPerPoll` 0 and 51 fail the load. An unknown `floor` key fails the load and names the key.
- A top-level `scout` object does not fail the floor load.

`tests/test_factory_setup.py`

- Accepting every default writes `setupComplete` true, `classify` true, `autoStartWorker` true, `ignoreSelf` true, and `intervalSeconds` 14400.
- `q` at the first question writes no file. End of input writes no file.
- Both watch answers `no` asks again and does not write until one is `yes`.
- An existing file with `ignoreAuthors` `["bot"]` and a top-level `scout` object keeps both after a rewrite.
- A non-terminal exits 1 and does not call `gh`.
- A `detect_repo` failure writes no file.

`tests/test_factory_work.py`

- Not set up exits 1 and does not take the lock.
- A held listener lock exits 1 with `factory listener already running` and does not call `gh`.
- The first step polls. A `poll.request` file causes a second poll before the deadline and is deleted.
- With `classifyPerPoll` 2 and three eligible items, two are classified before the next poll and the third after it.
- `--once` polls once, classifies, and exits 0. A failing first poll exits 1.
- A poll failure in the loop appends an `error` event and the loop continues to the next deadline on the injected clock.
- `worker.json` holds `nextPollAt` equal to the poll time plus the interval.
- The bridge context is entered when an item is eligible and exited when none is left. With nothing to classify it is never entered.
- A `.env` holding `CURSOR_API_KEY` in the project root makes the key visible to the classifier.

`tests/test_factory_classify.py`

- The create call receives the read-only tool list, an empty `setting_sources`, and the Composer preset. A toml that routes every score to Opus still selects Composer.
- Model JSON `{"class":"feature","confidence":"high","summary":"Add a button.","action":"propose-fix"}` is stored as action `human`.
- `decide_action` returns `propose-fix` for a high-confidence bug issue when the issue pipeline input is true, and `human` when it is false.
- `decide_action` returns `human` for a high-confidence bug pull request with check `pending`, and `land-experimental` with check `success` and the pull pipeline input true.
- Two invalid replies store `unclear`.
- A missing API key does not call the agent factory and leaves `class` absent.
- Three agent failures store `unclear` with summary `classifier failed`. Two leave `class` absent.
- A baseline item and an ignored item are not eligible.

`tests/test_factory_inbox.py`

- Not set up returns `None`.
- The rows hide ignored and closed items and list open rows before baseline rows.
- `ignore_item` sets `ignoreReason` `operator` and appends the event. On a closed item it raises and the registry bytes are unchanged.
- `promote_item` sets a baseline item `open` and appends `queued`. On an open item it raises.
- A listener lock held from a second thread reports the worker `running`.
- Importing `cyclopsctl.factory.inbox` in a subprocess does not put `cursor_sdk` in `sys.modules`.

`tests/test_factory_desk_pane.py`

- With no factory config, the rendered desk equals the render the same queue produced before this phase, and `cyclopsctl.factory` is not in `sys.modules` afterwards.
- With the factory set up and one open row, the render contains the status line and the row. The queue table is still present.
- `f` moves focus. With factory focus, `a` does not start the add-row prompts, `s` does not call `start_all_queued`, and `j` moves the factory selection.
- With queue focus, `y`, `n`, `b`, `r`, and `c` do nothing, and `a` still starts the add-row prompts.
- `f` with no factory config shows `Factory is not set up. Run cyclopsctl factory setup.` and focus stays `queue`.
- `y` on a baseline row sends a promote command. `y` on an open row shows `Left for a person.`
- `r` with the worker running creates `poll.request`. With it stopped, no file is created.
- An inbox loader that raises renders `Factory pane error:` and the queue table, and the next key still moves the queue cursor.
- The session starts one worker when the factory is set up and the lock is free, and none when `autoStartWorker` is false or the lock is held.
- Two injected worker exits inside 15 seconds on the fake clock stop further starts.
- Quit calls `terminate()` on the worker the session started.
- A worker-start function that raises does not prevent `_reap` from running in the same tick.

`tests/test_factory_cli.py`

- `factory setup`, `factory work`, `factory ignore`, and `factory promote` are not rewritten to `launch`.
- Bare `factory` still prints help and exits 0.

## Acceptance

```bash
python -m pytest tests/test_factory_config.py tests/test_factory_setup.py tests/test_factory_work.py tests/test_factory_classify.py tests/test_factory_inbox.py tests/test_factory_desk_pane.py tests/test_factory_cli.py tests/test_factory_registry.py tests/test_factory_listen.py tests/test_desk_import_boundary.py
```

`python -m pytest` passes. The existing desk tests pass without edits.

Manual, once, not part of the agent test budget, after the tag is finished. In a GitHub checkout: `cyclopsctl factory setup`, accept the defaults. Open the desk with bare `cyclopsctl`. The factory line shows `worker running`. Every current item is baseline, so the item table is empty until `f` then `b`. Promote one baseline item with `y`, and confirm it gets a class within a few minutes. Quit. `git status` shows no branch change and no change outside `.cyclopsctl/`.

## Documentation

Update in the same phase:

- `docs/cli/factory-floor.md` — setup questions, the worker, classification, the pane, the keys, and the two verbs. One line in `docs/index.md` under CLI.
- `docs/runtime/pipeline-desk.md` and `docs/tasks/desk-tui.md` — the focus key, the factory keys, the worker child, and the rule that the pane is absent until setup.
- `docs/setup/cli-configuration.md` does not gain a `[factory]` table. State there that factory settings live in `.cyclopsctl/factory/config.json`, written by `cyclopsctl factory setup`.
- The README command list: one line for `cyclopsctl factory setup` and one for `cyclopsctl factory work`.
- Both operator skills, next to the listener subsection.

The phase-PRD bullet for this file is already in `docs/index.md`. Do not add a second one.

State in that doc: the desk is the factory window, the worker is the only process that polls or classifies, and nothing in this phase starts code work.
