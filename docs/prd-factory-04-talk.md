# PRD: Factory talk

Build order step **5**. Launch this tag after `docs/prd-factory-03-jobs.md` is done. The order is the Build order list in `docs/index.md`.

## Overview

After the worker classifies an open issue or pull request, it posts one GitHub comment. The comment names the author, states the class, and states that a person still approves any code change.

A high-confidence bug, a feature, and a security item get that notice only. An unclear item, a question, or a low-confidence item also gets one to three questions. While those questions are unanswered, approve does not start a job.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-04-talk.md` on a new tag. Classification, the registry, the worker, the factory pane, and the approve command already exist. This PRD adds the comment and the wait.

## Problem

What the earlier phases do:

- The worker stores `class`, `confidence`, and `summary`, and Python sets `action`.
- `approve` on `propose-fix` starts the issue job. On `human` it prints `Left for a person. The factory does not start this class.` and writes nothing.
- Nothing calls `gh issue comment` or `gh pr comment`, except the one land comment.
- The listener preserves item keys it does not own.
- The desk never calls `gh`. The worker is the process that does.

## Goals

- One comment per open item, after classification, when `floor.talk` is true.
- The comment contains `@<author>` when the author login is non-empty, the class, the confidence, the summary, and the sentence `A person still approves any code change.`
- Unclear, question, and low-confidence items get one to three questions. `talkState` is `waiting` until a later comment from someone other than the factory login.
- `approve` on a `propose-fix` row with `talkState` `waiting` does not start a job.
- A failed post does not start a job. `p` in the factory pane asks the worker to post again.
- Turning talk on does not comment on items that were classified before it was turned on.
- Tests inject `gh` and the agent. No network.

## Non-goals

- Editing the issue body, the pull-request body, labels, or reviewers.
- A second comment on the same item.
- Re-running classification after a reply.
- Turning a feature or a security item into a job because the author replied.
- Comments on `baseline`, `ignored`, or `closed` items.
- A new GitHub token. The listener's `gh` runner is the client.
- A `gh` call from the desk.
- Commenting on a scout candidate, or leaving out the approve sentence because `scout.autoApprove` is true.
- Reading `lessons.jsonl`. Putting a repeated signal or a lesson sentence into the comment.
- Changing `class`, `confidence`, or `action` because a signal repeated or because a reply arrived.

## Rollout safety

A comment is public and cannot be taken back by a rollback. Two rules keep this phase from posting before the operator has said yes:

- `floor.talk` missing means **false**. A config written by an earlier phase has no `talk` key. Finishing this phase therefore posts nothing. The operator turns talk on by answering the new setup question.
- Setup stores `floor.talkSince`, the UTC time at which talk was last switched from off to on. The worker comments only on an item whose `classifiedAt` is later than `talkSince`. Items already sitting in the pane get no comment.

The worker loop gains one step. The desk gains one key in factory focus and one refusal in the `y` table. No file outside `src/cyclopsctl/factory/`, the two desk modules, `cli.py`, tests, and docs is edited.

## Config

`floor` gains two keys:

| Key | Rule |
|---|---|
| `talk` | Boolean. Missing counts as false. |
| `talkSince` | UTC `YYYY-MM-DDTHH:MM:SSZ` string, or absent. Required when `talk` is true. Written by setup, not by hand. |

Setup gains one question, after the pipeline questions:

| Question | Default | Stored as |
|---|---|---|
| `Comment on new items on GitHub? [y/N]` | no | `floor.talk` |

When the answer changes `talk` from false or missing to true, setup writes `talkSince` as the current time. When `talk` was already true, setup keeps the stored `talkSince`. When the answer is no, setup removes `talkSince`.

`talk` false skips every post and every reply check, and leaves the approve path of `docs/prd-factory-03-jobs.md` unchanged.

## When a comment is posted

The worker loop gains a step between the poll step and the classification step. It posts at most one comment per loop step.

An item is due when all of these hold: `floor.talk` is true, disposition is `open`, a `class` is stored, `classifiedAt` is later than `floor.talkSince`, and the item has no `talkState`.

The registry `login` is the factory login.

## Questions

Prompt file: `src/cyclopsctl/templates/factory-talk-prompt.md`. The user message contains the kind, number, title, body, class, confidence, and summary. The reply is one JSON object:

```json
{"questions": ["What is the smallest input that crashes?"]}
```

`questions` is an array of one to three strings. Each string is one line, 1 to 200 characters.

Python overrides the model before the comment is built:

| Class and confidence | Questions in the comment |
|---|---|
| `bug` and `high` | none |
| `feature` or `security` | none |
| `unclear`, `question`, or confidence `low` | the model list, or one repair if the list is empty or invalid |

A second invalid reply uses one question: `What is the smallest case that shows this?`

The agent uses the same read-only tool list, empty `setting_sources`, and Composer preset as classification. Timeout 120 seconds. No API key, or an SDK without `tools`: skip the agent, and for a row that needs questions use that same single default question. The notice-only rows do not call the agent.

## Comment body

Write the body to `.cyclopsctl/factory/talk/<kind>-<number>.md`, then:

```text
gh issue comment NUMBER --repo OWNER/REPO --body-file PATH
gh pr comment NUMBER --repo OWNER/REPO --body-file PATH
```

Use the issue command when `kind` is `issue`. Use the pull command when `kind` is `pull`.

Notice body:

```text
@AUTHOR Cyclopsctl factory classified this as CLASS (CONFIDENCE).

SUMMARY

A person still approves any code change. The factory does not push the default branch.

Cyclopsctl-Factory-Talk: KIND:NUMBER
```

Omit the `@AUTHOR ` prefix when the author login is empty. `CLASS`, `CONFIDENCE`, `SUMMARY`, `KIND`, and `NUMBER` come from the registry item.

When the question list is non-empty, insert this block after the summary paragraph and before the approve sentence:

```text
Reply to these questions before the factory will take this further:

1. FIRST
2. SECOND
```

One numbered line per question.

The marker line is `Cyclopsctl-Factory-Talk:` plus the item id. It is not the `Cyclopsctl-Factory-Job:` marker. A talk comment must not make the listener ignore the item. The listener's body rule reads the item body, not comments.

## State

On a successful post, load comments:

```text
gh issue view NUMBER --repo OWNER/REPO --json comments
gh pr view NUMBER --repo OWNER/REPO --json comments
```

Find the comment whose body contains the marker line and whose `author.login` equals the factory login. Store `talkCommentId` from `id`, `talkCommentUrl` from `url`, and `talkPostedAt` from that comment's `createdAt`. `talkState` is `waiting` when questions were included, otherwise `posted`. Store `talkQuestions` as the array that was posted. All of it goes through `update_registry`.

A non-zero `gh` exit on the post sets `talkState` to `failed` and `talkReason` to the first stderr line, clipped to 300 characters. Leave `talkCommentId` unset. A failed item is not due again until the operator asks.

A post that succeeded while the comment load failed stores `talkState` `posted` or `waiting`, `talkPostedAt` as the worker's clock time, and no `talkCommentId`. The item is never posted twice.

### Replies

After each poll, the worker checks every item whose `talkState` is `waiting`, oldest `talkPostedAt` first, at most 20 per poll, with the comment-load command above. A comment counts as a reply when its `createdAt` is strictly greater than `talkPostedAt` and its `author.login` is non-empty and different from the factory login. Then set `talkState` to `replied` and `talkReplyExcerpt` to the first 500 characters of that body. The first matching comment wins.

A reply is therefore seen at the next poll. `r` in the factory pane asks for that poll now.

### Retry

`retry_talk(project_root, item_id)` in `inbox.py` removes `talkState` and `talkReason` from an item whose `talkState` is `failed`, through `update_registry`. The item is then due again, and the worker posts on its next step. On any other state it is an error and writes nothing.

```text
cyclopsctl factory talk retry ID [--project-root PATH]
```

Exit 0 on a change, exit 1 otherwise. `p` in the factory pane calls the same function on the session thread for the selected row. It does nothing on a row whose `talkState` is not `failed`. The footer lists `p retry` only when the selected row is `failed`.

## Approve

The approve table of `docs/prd-factory-03-jobs.md` still runs, with these refusals in front of the `propose-fix` and `land-experimental` rows. The baseline row is not affected.

| Condition | Result |
|---|---|
| `talk` true, the item is due for a comment and has none yet | `Comment has not been posted.` Do not start a job |
| `talkState` `failed` | `Comment failed. Press p to post again.` Do not start a job |
| `talkState` `waiting` and action `propose-fix` | `Waiting for a reply.` Do not start a job |
| `talkState` `posted` or `replied`, or `talk` false, or the item was classified before `talkSince` | The existing table |

The `approve` command and the `y` key in the factory pane both apply these rows. The command is the authority.

A reply does not change `class` or `action`. A feature stays on the human row.

The detail block adds talk state, the questions, and the reply excerpt.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/talk.py` | Due rule, question gate, body, post, reply check |
| `src/cyclopsctl/factory/work.py` | The post step and the reply check after a poll |
| `src/cyclopsctl/factory/inbox.py` | `retry_talk`, talk fields in the row |
| `src/cyclopsctl/factory/approve.py` | The extra refusals |
| `src/cyclopsctl/factory/setup.py` | The new question and `talkSince` |
| `src/cyclopsctl/factory/config.py` | `talk`, `talkSince` |
| `src/cyclopsctl/desk_tui.py` | `p`, the refusals in the `y` table, detail lines |
| `src/cyclopsctl/cli.py` | `factory talk retry` |
| `src/cyclopsctl/templates/factory-talk-prompt.md` | Question JSON shape |

## Tests

Pytest. Injected `gh` and agent. No network.

`tests/test_factory_talk.py`

- A config with no `talk` key loads with talk false, and the worker step calls `gh` zero times.
- A high-confidence bug produces a body with `@someone`, the class, `A person still approves any code change.`, and `Cyclopsctl-Factory-Talk: issue:12`. The body has no `Reply to these questions` block. `talkState` is `posted`.
- An empty author omits the `@` prefix.
- A low-confidence bug with model questions `["A?","B?"]` stores `waiting` and both numbered lines.
- A feature with model questions `["Ship it?"]` stores `posted`, the body has no question block, and the agent factory is not called.
- Two invalid model replies store the default question and `waiting`.
- An item whose `classifiedAt` is earlier than `talkSince` is not due and gets no comment.
- Setup that turns talk on writes `talkSince` as the injected time. A second setup run with talk still on keeps the first value.
- `approve` while `waiting` on a `propose-fix` row does not create `.cyclopsctl/factory/jobs/`.
- `approve` on a `propose-fix` row classified before `talkSince` is not refused by the talk rows.
- A later comment from `someone` sets `replied`. A comment from the factory login does not.
- A failed `gh issue comment` sets `failed` and does not set `talkCommentId`. `retry_talk` clears it, and the next worker step posts once.
- A successful post followed by a failed comment load stores `posted` and is not posted again on the next step.
- The worker posts at most one comment per loop step when three items are due.
- `talk` false does not call `gh` for a comment or a reply check.
- The body does not contain the line prefix `Cyclopsctl-Factory-Job:`.

`tests/test_factory_desk_pane.py`

- `p` on a `failed` row sends a retry command. `p` on a `posted` row sends nothing.
- `y` on a `propose-fix` row whose `talkState` is `waiting` shows `Waiting for a reply.` and spawns nothing.

## Acceptance

```bash
python -m pytest tests/test_factory_talk.py tests/test_factory_approve.py tests/test_factory_work.py tests/test_factory_desk_pane.py tests/test_factory_setup.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. Turn talk on in setup. On a test issue opened after that, by another account or with `listen.ignoreSelf` false, wait for the worker to classify it and confirm one comment appears, the author is mentioned, and a second poll does not add a second factory comment. Confirm no older open issue received a comment.

## Documentation

Update in the same phase: a section in `docs/cli/factory-floor.md` for the comment, `talkSince`, and the `p` key, plus the README factory lines if they say the factory never comments. Do not add a second Build order bullet.

State in that doc: the factory comments once, only on items classified after talk was turned on, questions block only a job that would otherwise start, and a feature stays with a person.
