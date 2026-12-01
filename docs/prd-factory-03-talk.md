# PRD: Factory talk

Factory sequence **3 of 8**. Launch this tag after sequence 2. The order is the Factory sequence list in `docs/index.md`.

## Overview

After the floor classifies an open issue or pull request, post one GitHub comment. The comment names the author, states the class, and states that a person still approves any code change.

A high-confidence bug, a feature, and a security item get that notice only. An unclear item, a question, or a low-confidence item also gets one to three questions. While those questions are unanswered, the approve key does not start a job.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-factory-03-talk.md` on a new tag, after `docs/prd-factory-02-floor.md` is done. Classification, the registry, and the issue job already exist. This PRD adds the comment and the wait.

## Problem

What sequence 2 does:

- A read-only agent stores `class`, `confidence`, `summary`, and Python sets `action`.
- `a` on `propose-fix` starts the issue job. `a` on `human` prints `Left for a person. The factory does not start this class.` and writes nothing.
- Nothing calls `gh issue comment` or `gh pr comment`.
- The listener preserves item keys it does not own.

## Goals

- One comment per open item, after classification, when `floor.talk` is true.
- The comment contains `@<author>` when the author login is non-empty, the class, the confidence, the summary, and the sentence `A person still approves any code change.`
- Unclear, question, and low-confidence items get one to three questions. `talkState` is `waiting` until a later comment from someone other than the factory login.
- `a` on a `propose-fix` row with `talkState` `waiting` does not start a job.
- A failed post does not start a job. `p` retries that post.
- Tests inject `gh` and the agent. No network.

## Non-goals

- Editing the issue body, the pull-request body, labels, or reviewers.
- A second comment on the same item.
- Re-running classification after a reply.
- Turning a feature or a security item into a job because the author replied.
- Comments on `baseline`, `ignored`, or `closed` items.
- A new GitHub token. The `gh` runner from sequence 1 is the client.

## Config

`floor.talk` is a boolean on `.cyclopsctl/factory/config.json`. Missing means true. The wizard checklist in `factory/wizard.py` gains a row `Reply on GitHub`, default on, bound to `floor.talk`.

`talk` false skips every post and leaves the sequence 2 approve path unchanged.

## When a comment is posted

The floor posts at most one item per tick, on the same thread as the keys. The item must have disposition `open`, a stored `class`, no `talkState`, and `floor.talk` true.

The registry `login` is the factory login. A missing registry skips the post and prints `No registry.`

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

The agent uses the same read-only tool list and Composer preset as classification in sequence 2. Timeout 120 seconds. No API key: skip the agent, and for a row that needs questions use that same single default question. The notice-only rows do not need the agent.

## Comment body

Write the body to the job-less file `.cyclopsctl/factory/talk/<kind>-<number>.md`, then:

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

The marker line is `Cyclopsctl-Factory-Talk:` plus the item id. It is not the `Cyclopsctl-Factory-Job:` marker. A talk comment must not make the listener ignore the item.

## State

On a successful post, load comments:

```text
gh issue view NUMBER --repo OWNER/REPO --json comments
gh pr view NUMBER --repo OWNER/REPO --json comments
```

Find the comment whose body contains the marker line and whose `author.login` equals the factory login. Store `talkCommentId` from `id`, `talkCommentUrl` from `url`, and `talkPostedAt` from that comment's `createdAt`. `talkState` is `waiting` when questions were included, otherwise `posted`. Store `talkQuestions` as the array that was posted.

A non-zero `gh` exit sets `talkState` to `failed` and `talkReason` to the first stderr line, clipped to 300 characters. Leave `talkCommentId` unset.

A later poll, once per floor tick, checks at most five items whose `talkState` is `waiting`. A comment counts as a reply when its `createdAt` is strictly greater than `talkPostedAt` and its `author.login` is non-empty and different from the factory login. Then set `talkState` to `replied` and `talkReplyExcerpt` to the first 500 characters of that body. The first matching comment wins.

`p` retries an item whose `talkState` is `failed`. It does nothing on any other state. The footer lists `p` only in that case.

## Approve

Sequence 2's `a` table still runs, with one extra refusal in front of it:

| Condition | Result |
|---|---|
| `talk` true, `talkState` missing, class already stored | `Comment has not been posted.` Do not start a job |
| `talkState` `failed` | `Comment failed. Press p to post again.` Do not start a job |
| `talkState` `waiting` and action `propose-fix` | `Waiting for a reply.` Do not start a job |
| `talkState` `posted` or `replied`, or `talk` false | The sequence 2 table |

A reply does not change `class` or `action`. A feature stays on the human row.

The detail pane adds talk state, the questions, and the reply excerpt.

## Modules

| Piece | Role |
|---|---|
| `src/cyclopsctl/factory/talk.py` | Question gate, body, post, reply check |
| `src/cyclopsctl/factory/floor.py` | One post per tick, `p`, the extra approve refusal |
| `src/cyclopsctl/factory/wizard.py` | The new checklist row |
| `src/cyclopsctl/factory/config.py` | `talk` boolean, default true when the key is missing |
| `src/cyclopsctl/templates/factory-talk-prompt.md` | Question JSON shape |

## Tests

Pytest. Injected `gh` and agent. No network.

`tests/test_factory_talk.py`

- A high-confidence bug produces a body with `@someone`, the class, `A person still approves any code change.`, and `Cyclopsctl-Factory-Talk: issue:12`. The body has no `Reply to these questions` block. `talkState` is `posted`.
- An empty author omits the `@` prefix.
- A low-confidence bug with model questions `["A?","B?"]` stores `waiting` and both numbered lines.
- A feature with model questions `["Ship it?"]` stores `posted` and the body has no question block.
- Two invalid model replies store the default question and `waiting`.
- `a` while `waiting` on a `propose-fix` row does not create `.cyclopsctl/factory/jobs/`.
- A later comment from `someone` sets `replied`. A comment from the factory login does not.
- A failed `gh issue comment` sets `failed` and does not set `talkCommentId`. `p` posts once.
- `talk` false does not call `gh`.
- The body does not contain the line prefix `Cyclopsctl-Factory-Job:`.

## Acceptance

```bash
python -m pytest tests/test_factory_talk.py tests/test_factory_floor.py tests/test_factory_classify.py
```

`python -m pytest` passes.

Manual, once, not part of the agent test budget. On a test issue you opened, classify it from the floor and confirm one comment appears, the author is mentioned, and a second poll does not add a second factory comment.

## Documentation

Update in the same phase: a short section in `docs/cli/factory-floor.md` for the comment and the `p` key, plus the README factory line if it still says the floor never comments. One line is enough in the existing factory floor doc. Do not add a second Factory sequence bullet.

State in that doc: the factory comments once, questions block only a job that would otherwise start, and a feature stays with a person.
