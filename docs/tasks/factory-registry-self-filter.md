# Factory registry self-filter and fingerprint

Pure helpers in `cyclopsctl.factory.registry`. `apply_snapshot` uses them to skip factory-originated GitHub items and to detect content changes (`docs/tasks/factory-registry-apply-snapshot.md`). Registry I/O and `update_registry` stay out of scope here (`docs/archive/prd-factory-01-listener.md`).

## API

| Symbol | Role |
|--------|------|
| `self_ignore_reason(item, login, ignore_authors, *, ignore_self=True)` | First matching ignore reason, or `None` when the item is treated as external. |
| `fingerprint(item)` | SHA-256 hex of compact JSON over seven tracked fields. |

`item` may be a `dict` or a dataclass (for example `SnapshotItem` from `cyclopsctl.factory.github`). Field access goes through a shared normalizer.

## Self filter

Rules are evaluated in order; the first match wins:

| Reason | Match |
|--------|--------|
| `author` | `item.author` equals any entry in `ignore_authors`, or equals `login` when `ignore_self` is true. Case-sensitive; empty author matches nothing. |
| `label` | Any label equals `cyclopsctl-factory`. |
| `branch` | `kind` is `pull` and `headRefName` starts with `factory/`. |
| `body` | A whole line matches `^Cyclopsctl-Factory-Job: [0-9]+$` (substring matches do not count). |

When every rule misses, the return is `None` (external origin in the listener PRD).

## Fingerprint

The digest uses JSON with `sort_keys=True` and `separators=(',', ':')` over exactly:

`title`, `body`, `labels`, `headRefName`, `baseRefName`, `isDraft`, `author`

Keys outside that set (for example `number`, `url`) do not affect the fingerprint.

## Tests

`tests/test_factory_registry.py` — author, label, branch, and body rules; fingerprint stability and change detection; dataclass items.