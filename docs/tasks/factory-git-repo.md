# Factory GitHub repository detection

`cyclopsctl.factory.git_repo` resolves the **owner** and **repository** name for the factory listener from the checkout’s `origin` remote (`docs/archive/prd-factory-01-listener.md`). Login, `gh`, registry, and config are out of scope here.

## API

| Symbol | Role |
|--------|------|
| `RepoError` | Checkout is not a GitHub repo with a usable `origin`. |
| `detect_repo(project_root, *, git_runner=None)` | Returns `(owner, repo)`. |
| `GitRunner` | `Callable[[Path, list[str]], CompletedProcess[str]]` for tests. |

Default `git_runner` runs `git -C <project_root> …` with `GIT_TERMINAL_PROMPT=0`, stdin `DEVNULL`, and captured stdout/stderr. `FileNotFoundError` becomes `RepoError('git was not found on PATH')`.

## Git checks

1. `git rev-parse --is-inside-work-tree` — non-zero → `RepoError` (not a git repository).
2. `git remote get-url origin` — non-zero or empty stdout → `RepoError('no origin remote')`.

## Accepted `origin` URLs

Only `github.com` remotes are accepted (stdlib `re`):

| Form | Example |
|------|---------|
| HTTPS | `https://github.com/<owner>/<repo>` |
| SSH URL | `ssh://git@github.com/<owner>/<repo>` |
| SCP-style SSH | `git@github.com:<owner>/<repo>` |

Optional trailing `.git` and `/` on the repo segment are stripped. The path after the host must be **exactly** two segments (`owner`, `repo`). Any other host (for example GitLab) raises `RepoError` and includes the full origin string in the message.

## Tests

`tests/test_factory_repo.py` — three URL shapes map to the same pair, `.git` stripping, non-GitHub origin, empty origin, and failed `rev-parse` (injectable `git_runner`).

## Related

- `docs/cli/factory-cli.md` — `cyclopsctl factory` entry point
- `docs/setup/factory-config.md` — listener JSON config
- `docs/archive/prd-factory-01-listener.md` — listener PRD