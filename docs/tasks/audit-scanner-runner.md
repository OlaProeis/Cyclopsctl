# Audit scanner subprocess runner

External scanners (Trivy, OSV, Gitleaks) run as short-lived subprocesses under `cyclopsctl.audit`. This module owns the shared runner, filtered environment, and normalized row types; per-scanner JSON parsing lives alongside (for example `run_trivy` in `docs/tasks/audit-trivy.md`).

## Types

- **`ScannerFinding`** — one normalized row (`source`, `kind`, optional `id` / `rule_id` / `pkg` / `version` / `severity` / `file` / `line` / `title`). `kind` is one of `vulnerability`, `secret`, `misconfig`.
- **`ScannerResult`** — per-scanner summary (`name`, `status`, `finding_count`) for orchestration output.

## Environment (`_build_scanner_env`)

Scanner children never inherit the full parent environment. Only these keys are copied when present:

`PATH`, `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `SystemRoot`, `TEMP`, `TMP`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`.

Always set:

- `GIT_TERMINAL_PROMPT=0`
- `GCM_INTERACTIVE=Never`

No logging of stdout/stderr at this layer.

## `run_scanner`

```python
from pathlib import Path
from cyclopsctl.audit import run_scanner

stdout, returncode, status = run_scanner(
    ["trivy", "fs", "."],
    timeout=400,
    scanner_name="trivy",
    cwd=project_root,
    run_fn=None,  # optional inject for tests
)
```

| Return | Meaning |
|--------|---------|
| `(bytes, int, "ok")` | Process finished; exit code 0 |
| `(bytes, int, "error")` | Process finished; non-zero exit |
| `(None, None, "timeout")` | `subprocess.TimeoutExpired` |

Default `run_fn` calls `subprocess_util.run_bytes` with `cwd`, filtered `env`, and `timeout`. Callers may inject `run_fn(cmd, *, timeout, cwd, env)` that returns a `CompletedProcess` or a `(stdout_bytes, returncode)` tuple. The runner does not parse JSON.

## `is_binary_on_path`

Thin `shutil.which` wrapper used by scanner selection (`_choose_scanners` in `docs/tasks/audit-gitleaks.md`).

## Related docs

- CLI and timeouts: `docs/setup/audit-config.md` (`scanner_timeout_seconds`).
- Product scope: `docs/archive/prd-audit.md`.
- Inventory and agents: `docs/tasks/audit-walk-source-files.md`, `docs/tasks/audit-plan.md`, `docs/tasks/audit-find-quote.md`.
- Trivy JSON: `docs/tasks/audit-trivy.md`.
- Gitleaks and selection: `docs/tasks/audit-gitleaks.md`.

## Tests

`tests/test_audit.py -k scanner` — injected `run_fn` success and timeout, env allowlist (no `AWS_SECRET_ACCESS_KEY`), optional `HOME`, and forced `GIT_TERMINAL_PROMPT`.