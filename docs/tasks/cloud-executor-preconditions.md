# Cloud executor preconditions

Git and configuration checks in `cloud_executor.py` before starting a cloud SDK run. Run-loop hold output and dry-run display are separate tasks; see `docs/archive/prd-cloud-executor.md`.

## Types

| Type | Role |
|------|------|
| `PreconditionFailure(reason, advice)` | Blocking failure with operator-facing reason and remediation |
| `PreconditionCheck` | One dashboard row: name, pass/fail, detail, advice |
| `RepoInfo(head_sha, repo_url)` | Full `HEAD` SHA and HTTPS-normalised origin URL when `needsRepo` checks pass |

## `list_precondition_checks`

```text
list_precondition_checks(task, cloud_config, project_root, *, run_git=subprocess.run)
  -> list[PreconditionCheck]
```

Reports every check, including ones after the first failure, so the run window can show what already passed. `[cloud] enabled` is always included. A `needsRepo` task also reports the git repository, `origin`, a clean working tree, and whether `HEAD` is on `origin`, even when the executor is off. A dirty tree does not hide a missing push.

`check_preconditions` still returns only the first failure and does not run git until `[cloud]` is enabled.

## `check_preconditions`

```text
check_preconditions(task, cloud_config, project_root, *, run_git=subprocess.run)
  -> PreconditionFailure | RepoInfo | None
```

Evaluation order (`git push` is the only network call):

1. **`CloudConfig.is_configured()`** — when false: reason `cloud executor is not enabled`, advice `set [cloud] enabled = true in cyclopsctl.toml`. No git calls.
2. **Non-`needsRepo` tasks** — return `None` immediately (no git calls).
3. **`needsRepo` only:**
   - `git remote get-url origin` must succeed. `not a git repository` in git's stderr is reason `not a git repository` (advice `create a git repo, commit, and push, then run again`). Any other failure is reason `no origin remote` (advice `add an origin remote and push, then run again`). Git missing is reason `git is not available`.
   - Origin must be GitHub (`github.com`). Otherwise reason `origin is not a GitHub repository`. No commit or push runs.
   - `git status --porcelain --untracked-files=all` — lines outside `.cyclopsctl/` and secret files (`.env`, `*.pem`, `*.key`) are staged in chunks via `task_commit.git_add_commands(paths)` (keeping each `git add --` command line under the Windows 32,767-character limit), committed (`Publish local work for the cloud agent.`), and `git push -u origin HEAD` runs. `OSError` from `git add` or `git commit` (including WinError 206) is reported as a `PreconditionFailure` rather than aborting the run. A clean tree whose `HEAD` is already on `origin` is left untouched. A failing status command is ignored.
   - After that publish, `git branch -r --contains HEAD` must include a ref starting with `origin/`. A failed push is reason `could not push to GitHub: …`.
4. **Success** — `git rev-parse HEAD` and `normalize_repo_url` on the origin URL; return `RepoInfo`.

Injectable `run_git` matches the tuple-keyed pattern used in `tests/test_cloud_executor.py`.

## `normalize_repo_url`

Rewrites remotes to a credential-free HTTPS URL without a `.git` suffix:

| Input form | Output |
|------------|--------|
| `git@host:owner/repo.git` | `https://host/owner/repo` |
| `ssh://git@host/owner/repo.git` | `https://host/owner/repo` |
| `https://user:token@host/owner/repo.git` | `https://host/owner/repo` |
| `https://host/owner/repo.git` | `https://host/owner/repo` |

## Related docs

- `tasks/cloud-executor-paths.md` — brief/result/record layout and attempt JSON
- `tasks/cloud-config.md` — `[cloud] enabled` and `is_configured()`
- `tasks/cloud-fields.md` — per-task `needsRepo`

## Tests

`tests/test_cloud_executor.py` — fake `run_git` by argument tuple, dirty-tree cases (including `.cyclopsctl/` ignore), the full check list when cloud is disabled but the repo is ready, and parametrized `normalize_repo_url`.