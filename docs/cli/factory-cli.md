# Factory CLI (`cyclopsctl factory`)

GitHub **factory listener** operator surface (`docs/archive/prd-factory-01-listener.md`). Poll logic lives in `cyclopsctl.factory.listen`; this document covers CLI parsing and dispatch only.

## argv and import boundary

- `factory` is listed in `_KNOWN_COMMANDS` so `cyclopsctl factory …` is not rewritten to `launch factory …`.
- Parser registration lives in `cli._register_factory_cli` (no import of `cyclopsctl.factory` at CLI module load).
- `_factory_command` is the only dispatch path; it performs `import cyclopsctl.factory` so a broken in-progress factory module cannot break `run`, `launch`, or `--help`.
- `src/cyclopsctl/factory/__init__.py` is a package marker only (no `cursor_sdk` or run-loop imports).

## Commands

```text
cyclopsctl factory listen [--project-root PATH] [--once] [--interval SECONDS]
cyclopsctl factory status [--project-root PATH] [--format json|plain]
```

`--project-root` defaults to the current directory.

| Invocation | Behavior |
|------------|----------|
| `cyclopsctl factory` | Subcommand help on stdout, exit 0. Does not create `.cyclopsctl/factory/`. |
| `cyclopsctl factory listen --once` | Takes the **listener** lock, runs one `listen_once`, releases the lock, exit 0 on success. Exceptions print the message and exit 1. Does not load the project `.env`. |
| `cyclopsctl factory listen` | Takes the listener lock and runs `listen_loop` until Ctrl+C (exit 130). `ListenerBusy` exits 1 with `factory listener already running`. |
| `cyclopsctl factory status` | Read-only `load_registry`; no lock and no `gh`. Missing registry prints `no registry` and exits 1. |

### `--interval`

Optional on `listen`. Integer seconds, must be **≥ 60**; `0`, negative, or `< 60` is a usage error (exit 1). When set, overrides `listen.intervalSeconds` from config for **this process only** (see `docs/setup/factory-config.md`). When omitted, the loop uses `load_listen_config` defaults.

### `status --format`

- **`plain`** (default): repo, login, `bootstrapped`, then per-kind open counts, e.g. `issues: 5 (3 baseline, 2 open, 1 ignored)` and `pulls: 0 (0 baseline)`. Implemented in `status_factory()` / `format_factory_status_plain()` in `listen.py`.
- **`json`**: full registry document (`json.dumps`, indent 2), exit 0.

### Exit codes

| Code | When |
|------|------|
| 0 | `--once` succeeded, `status` found a registry, bare `factory` help |
| 1 | Poll or startup error, usage/`--interval` error, listener lock held, `status` with no registry |
| 130 | Ctrl+C during `listen` loop |

## Tests

`tests/test_factory_cli.py` — `_KNOWN_COMMANDS` / argv normalization, bare `factory`, status without registry, JSON `bootstrapped`, listener lock vs `listen --once`, `--interval` validation.

## Related

- `docs/tasks/factory-listen.md` — `listen_once`, `take_listener_lock`, `listen_loop`
- `docs/setup/factory-config.md` — `.cyclopsctl/factory/config.json` and `load_listen_config`
- `docs/tasks/factory-git-repo.md` — `detect_repo()` for GitHub `origin`
- `docs/cli/cli-entrypoint.md` — `_KNOWN_COMMANDS`
- `docs/archive/prd-factory-01-listener.md` — listener PRD