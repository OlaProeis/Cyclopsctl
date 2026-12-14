# Factory listener (`cyclopsctl factory listen`)

The factory listener polls GitHub with the **`gh` CLI** (already logged in on the machine), maintains a local registry of open issues and pull requests, and records which items appeared **after** the first snapshot. It does **not** bind a port, does not run webhooks, and does not start agents or call Grok.

Items that were **already open** when the registry was first written are **baseline**: the factory should not treat them as new work. Only numbers that appear on a later poll get `opened` events (unless a self rule marks them `ignored`).

Config defaults and validation live in `docs/setup/factory-config.md`. CLI dispatch and import boundaries are in `docs/cli/factory-cli.md`.

## Commands

```text
cyclopsctl factory listen [--project-root PATH] [--once] [--interval SECONDS]
cyclopsctl factory status [--project-root PATH] [--format json|plain]
```

Bare `cyclopsctl factory` prints subcommand help to stdout and exits **0**. It does not poll and does not create `.cyclopsctl/factory/`.

`--project-root` defaults to the current directory.

Listen does **not** load the project `.env` and does **not** require `CURSOR_API_KEY`.

### `listen`

| Invocation | Behavior |
|------------|----------|
| `listen --once` | Takes the **listener** lock, runs one poll (`listen_once`), releases the lock. Exit **0** on success. Exit **1** on startup or poll error before a registry exists (nothing written). |
| `listen` | Takes the listener lock and polls in a loop. Sleeps `intervalSeconds` between polls in **1-second** steps so Ctrl+C lands within about a second. A poll error **after** a registry exists prints the error, appends an `error` event, keeps the registry, and waits for the next interval. |
| `--interval SECONDS` | **This process only.** Integer **≥ 60**. Overrides `listen.intervalSeconds` in config. `0`, negative, or **&lt; 60** is a usage error, exit **1**. |

Before the first poll, the command resolves the GitHub repo from `git` `origin` (github.com only), checks `gh auth`, and loads `.cyclopsctl/factory/config.json` if present (listen never creates or rewrites that file).

### `status`

| Invocation | Behavior |
|------------|----------|
| `status` | Reads `.cyclopsctl/factory/registry.json` only — **no** listener lock, **no** registry lock, **no** `gh`. Default **plain** text: repo, login, `bootstrapped`, per-kind open counts with disposition breakdown. |
| `status --format json` | Prints the full registry document (pretty JSON). |

Missing registry prints `no registry` and exits **1**.

## Baseline rule

The **first successful snapshot** bootstraps the registry:

- Every open item from that poll is stored with disposition **`baseline`** (external items) or **`ignored`** when a self rule matches.
- The event log gets **one** summary event of type **`baseline`** (counts for issues, pulls, ignored, truncated). It does **not** emit one `opened` event per item on that poll.
- After bootstrap, a **new** number in a later snapshot gets disposition **`open`** and an **`opened`** event, unless a self rule applies.

The listener therefore does **not** act on issues or pull requests that were already open when the registry was first written. Later phases consume `opened`, `updated`, `closed`, and `ignored` events for genuinely new or changed work.

## Self filter

`self_ignore_reason` applies **four rules in order**; **first match wins**:

| Order | Reason | Match |
|-------|--------|--------|
| 1 | `author` | `item.author` equals any entry in `ignoreAuthors`, or equals the authenticated `gh` login when **`ignoreSelf`** is true. Comparison is **case-sensitive**. An empty author matches nothing. |
| 2 | `label` | A label equals `cyclopsctl-factory`. |
| 3 | `branch` | Kind `pull` and `headRefName` starts with `factory/`. |
| 4 | `body` | A line matches `^Cyclopsctl-Factory-Job: [0-9]+$`. |

When a rule matches, the item is stored as **`ignored`** with `origin` **`factory`**. Self items stay **`ignored`** on every future poll as long as the rules still match.

### `ignoreSelf` (single-maintainer repos)

In `.cyclopsctl/factory/config.json`, **`ignoreSelf` defaults to `true`**. With the default, issues and pull requests authored by the logged-in `gh` user are treated as self items (`reason` **`author`**) and never surface as factory work.

Set **`ignoreSelf` to `false`** when one maintainer still wants their **own issues** to be **`open`**. Pull requests the factory opened remain **`ignored`** via the **`branch`** rule (`factory/` prefix) and the **`body`** marker line when present.

## Registry path

| Path | Role |
|------|------|
| `.cyclopsctl/factory/registry.json` | Version **1** document: `repo`, `login`, `bootstrapped`, and `items` keyed by `issue:<n>` or `pull:<n>`. Written only after a **successful** poll via atomic replace. |
| `.cyclopsctl/factory/events.jsonl` | Append-only event log; appended under the registry lock after each successful registry write. |

If a registry file exists and its `repo` field does not match the checkout’s detected `owner/name`, listen exits **1** with `registry is for <repo>` and does not call `gh`.

## Registry lock

All **writers** of `registry.json` go through **`update_registry`**: take the registry lock, load, run a pure `mutate`, save with `write_atomic`, append events to `events.jsonl`, release the lock.

- Lock file: **`.cyclopsctl/factory/registry.lock`** (via `lock_path_for` on the `registry` name).
- Retries **`try_lock`** every **50 ms** for up to **5 seconds**; then **`RegistryBusy`** → message **`registry is busy`**, no write.
- **`listen_once`** fetches from `gh` **before** taking the registry lock so slow network calls do not block other writers for seconds.

**Readers do not take the registry lock.** `write_atomic` replaces the file in one step, so `status` and other read-only callers see either the previous document or the complete new one.

## Listener lock

The **listener** lock decides which **one process** may poll at a time. It is **separate** from the registry lock.

- Lock file: **`.cyclopsctl/factory/listener.lock`** (via `lock_path_for` on the `listener` name).
- `listen` and `listen --once` call **`take_listener_lock`** before the first poll and release on exit (including exit **1** and Ctrl+C).
- Retries every **50 ms** for up to **2 seconds**; if still held → exit **1** with **`factory listener already running`** and **no** `gh` call.

Later factory phases (for example the desk worker) share this lock so only one poller runs.

## Exit codes

| Code | When |
|------|------|
| **0** | `listen --once` wrote a registry successfully; `status` found a registry; bare `factory` help. A `listen` loop ends only on Ctrl+C (**130**), not **0**. |
| **1** | `gh` or `git` missing; `gh` auth failed; no `origin` or origin not `github.com`; registry `repo` mismatch; bad or invalid config; usage error (including invalid `--interval`); **listener** lock still held; **registry** busy; `status` with no registry; `--once` poll failure (including before any registry exists). Poll/startup errors print a one-line message on stderr. |
| **130** | Ctrl+C during `listen` loop. The registry stays at the last successful poll. |

## Related

- `docs/cli/factory-cli.md` — argv, lazy import, tests
- `docs/setup/factory-config.md` — `load_listen_config` and defaults
- `docs/archive/prd-factory-01-listener.md` — phase PRD
- `docs/tasks/factory-listen.md` — `listen_once`, `take_listener_lock`, `listen_loop`