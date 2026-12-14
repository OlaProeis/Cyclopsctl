# Factory registry snapshot apply

Pure merge of a GitHub `Snapshot` into the listener registry document. No file I/O, no lock, and no login-change detection (`docs/archive/prd-factory-01-listener.md`). Persist via `update_registry` (`docs/tasks/factory-registry-io.md`).

## API

`apply_snapshot(registry, snapshot, now, *, login=None, ignore_authors=None, ignore_self=True) -> (document, events)` in `cyclopsctl.factory.registry`.

`registry` may be `None`. That starts `{"version": 1, "repo": "", "login": "", "bootstrapped": False, "items": {}}`. The input dict is copied; the caller’s object is not mutated. `login`, when passed, is stored on the document and used with `ignore_authors` and `ignore_self` for `self_ignore_reason`. When `login` is omitted, the stored `login` is used. Item id is `issue:<number>` or `pull:<number>`.

## First poll

When `bootstrapped` is false, each fetched snapshot item is stored as `baseline` (no self reason) or `ignored` (self reason set). `origin` is `external` or `factory`. `ignoreReason` is the reason or null. `state` is `open`. `firstSeenAt` and `lastSeenAt` are `now`.

After those items are stored, `bootstrapped` becomes true. The event list is exactly one object: `type` `baseline`, with `issues`, `pulls`, `ignored`, and `truncated`. `truncated` is true when either snapshot truncation flag is true. Counts include only kinds that were fetched. Per-item events from that poll are dropped.

## Later polls

A new id is `open` with an `opened` event, or `ignored` with an `ignored` event (`reason` set).

An id already in the snapshot keeps `firstSeenAt`, refreshes listen-owned fields, sets `lastSeenAt` to `now` and `state` to `open`, and copies every other key (`class`, `talkState`, and anything else this phase does not set).

Self-reason rules on an existing id:

| Condition | Disposition | Event |
|-----------|-------------|--------|
| Self reason set | `ignored`, `origin` `factory` | `ignored` only when the previous disposition was not `ignored` |
| Self reason null and `ignoreReason` is `operator` | stays `ignored`; origin unchanged | none for the filter |
| Self reason null and `ignoreReason` was `author`, `label`, `branch`, or `body` | `open`, `ignoreReason` null, `origin` `external` | `opened` |
| Disposition `baseline` or `open`, fingerprint changed | unchanged | `updated` |
| Any other disposition (including `landed`) still in the snapshot, fingerprint changed | unchanged | `updated` |
| Fingerprint unchanged and no filter transition | unchanged | none |

A stored item with `state` `open` whose kind was fetched and whose id is absent becomes `state` `closed`, disposition `closed`, `lastSeenAt` `now`, and emits `closed`. The item is not deleted.

A closed item that appears again is not `baseline`. Disposition becomes `open` or `ignored`, with `opened` or `ignored`. An `operator` reason still stays `ignored`.

`issues_fetched` false skips issues entirely: they are not updated and not closed. The same applies to pulls. A missing kind is not an empty kind.

Non-baseline events are sorted by item id string. `opened`, `updated`, `closed`, and `ignored` share `at`, `type`, `id`, `kind`, `number`, `title`, and `reason` (`reason` is the self reason for `ignored`, otherwise null).

## Tests

`tests/test_factory_registry.py` — baseline poll, title update that keeps `baseline`, close and reopen, the four self rules, `ignore_self` false, `operator` survival, preserved `class` and `talkState`, stable fingerprint, and `issues_fetched` false.
