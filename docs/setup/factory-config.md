# Factory listener JSON configuration

The factory **listener** reads `.cyclopsctl/factory/config.json` at the project root (`docs/archive/prd-factory-01-listener.md`). Later factory phases add more top-level keys (`setupComplete`, `floor`, `scout`); **listen never creates or rewrites this file**.

## Loader

| Symbol | Module |
|--------|--------|
| `ListenConfig` | `cyclopsctl.factory.config` |
| `FactoryConfigError` | same |
| `load_listen_config(project_root)` | same |

`load_listen_config` uses `json.loads` and the stdlib only. A missing file returns default `ListenConfig`. Callers map `FactoryConfigError` to exit code 1.

## Document shape (version 1)

Top-level keys other than `version` and `listen` are ignored on read (for example `floor`, `scout`, `setupComplete`).

```json
{
  "version": 1,
  "listen": {
    "intervalSeconds": 14400,
    "watchIssues": true,
    "watchPulls": true,
    "openLimit": 200,
    "ignoreSelf": true,
    "ignoreAuthors": []
  }
}
```

| Key | Rule |
|-----|------|
| `version` | Must be integer `1`. |
| `listen` | Optional object. Missing → all listen defaults. |
| `intervalSeconds` | Integer ≥ 60 (default 14400). |
| `watchIssues`, `watchPulls` | Booleans. Both `false` raises `FactoryConfigError` with message `Watch issues or pull requests.` |
| `openLimit` | Integer from 1 through 200 inclusive (default 200). |
| `ignoreSelf` | Boolean (default `true`). |
| `ignoreAuthors` | Array of non-empty strings (default `[]`). |
| Any other key inside `listen` | `FactoryConfigError`; the exception message is the unknown key name. |

CLI `--interval` overrides `intervalSeconds` for one process only (wired in a later task).

## Defaults (`ListenConfig`)

| Field | Default |
|-------|---------|
| `intervalSeconds` | `14400` |
| `watchIssues` | `true` |
| `watchPulls` | `true` |
| `openLimit` | `200` |
| `ignoreSelf` | `true` |
| `ignoreAuthors` | `[]` |

## Tests

`tests/test_factory_listen.py -k config` — missing file defaults, no file creation, validation errors, ignored top-level keys.

## Related

- `docs/cli/factory-cli.md` — `cyclopsctl factory` entry point
- `docs/archive/prd-factory-01-listener.md` — listener PRD