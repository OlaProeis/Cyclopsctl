# Factory GitHub snapshot and login

`cyclopsctl.factory.github` calls the GitHub CLI (`gh`) for the authenticated login and for open issues and pull requests on a poll (`docs/archive/prd-factory-01-listener.md`). Registry, locking, and `listen_once` are out of scope here.

## API

| Symbol | Role |
|--------|------|
| `GhError` | `gh` missing, auth failure, bad exit, invalid JSON, or bad row shape. |
| `get_login(gh_runner=None)` | Returns login via `gh api user --jq .login`. |
| `fetch_snapshot(owner, repo, config, *, gh_runner=None)` | Returns a `Snapshot` for enabled watch flags. |
| `Snapshot` | `issues`, `pulls`, `*_fetched`, `*_truncated` flags. |
| `SnapshotItem` | Normalized issue or pull row (see PRD field table). |
| `GhRunner` | `Callable[[list[str]], CompletedProcess[str]]` for tests. |
| `default_gh_runner` | Production runner passed into `listen_once` when `gh` is omitted. |

Default `gh_runner` runs `gh` with `GH_PROMPT_DISABLED=1`, full inherited environment, stdin `DEVNULL`, and captured stdout/stderr. `FileNotFoundError` becomes `GhError` with the install/auth message from the PRD.

## Login

- Empty stdout after success → `GhError('gh auth login')`.
- Non-zero exit → `GhError` with the first non-empty stderr line.

## Snapshot fetch

Respects `ListenConfig.watchIssues` and `watchPulls` from `cyclopsctl.factory.config`. A disabled watch skips the corresponding `gh` call, sets `issues_fetched` or `pulls_fetched` to false, and leaves that side empty (no implicit close in the registry).

Enabled kinds use:

```text
gh issue list --repo OWNER/REPO --state open --limit N --json number,title,body,author,createdAt,updatedAt,labels,url
gh pr list --repo OWNER/REPO --state open --limit N --json …,headRefName,baseRefName,isDraft
```

`N` is `config.openLimit`. Rows are parsed with `json.loads`; non-zero exit or invalid JSON raises `GhError`.

Normalization:

- `number` must be a positive integer; duplicates in one list fail.
- `author` from `author.login` when `author` is an object, else `""`.
- `labels` — sorted `labels[].name` strings.
- `body` — first 20 000 characters; `bodyTruncated` when longer.
- Issues: `headRefName` / `baseRefName` `None`, `isDraft` false.
- Pulls: ref names and `isDraft` from JSON.

When `len(rows) == openLimit`, the matching `*_truncated` flag is true and stderr gets one line: `issue list truncated at N` or `pull list truncated at N`.

## Tests

`tests/test_factory_listen.py` — injectable `gh_runner` for login, truncation at `openLimit`, skipped issue fetch when `watchIssues` is false, invalid JSON, duplicate or string `number`, and `--limit` in argv.

## Related

- `docs/tasks/factory-git-repo.md` — `owner` / `repo` from `origin`
- `docs/setup/factory-config.md` — `ListenConfig` watch flags and `openLimit`
- `docs/archive/prd-factory-01-listener.md` — listener PRD