# Audit source file walk

`cyclopsctl.audit.walk_source_files` is the shared, pure-Python inventory pass for the read-only audit command and later factory phases. The function does not call agents, rank files, or write `plan.json`. Ranking and `plan.json` live in `docs/tasks/audit-plan.md`.

## API

```python
from pathlib import Path
from cyclopsctl.audit import walk_source_files

for rel in walk_source_files(Path("."), max_file_bytes=100_000):
    print(rel)  # POSIX path relative to root, e.g. "src/app.py"
```

| Parameter | Role |
|-----------|------|
| `root` | Project root; resolved before walking |
| `max_file_bytes` | Skip files larger than this size |

## Skip rules

**Directories (name match, any depth):** `.git`, `.cyclopsctl`, `.cursor`, `node_modules`, `dist`, `build`, `target`, `vendor`, `.venv`, `venv`, `__pycache__`, `.next`, `coverage`. `os.walk` uses `followlinks=False`; matching dirs are pruned from `dirnames`. Directory entries that are symlinks are not descended.

**Files by exact name:** `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `Cargo.lock`, `poetry.lock`, `go.sum`.

**Files by name pattern:** `.env`, any name starting with `.env.`, suffix `.min.js`, suffix `.pem`, suffix `.key`.

**Other file skips:** file symlinks; size above `max_file_bytes`; bytes that are not valid UTF-8 (read in binary, decode as UTF-8).

## Related docs

- `[audit]` size default: `docs/setup/audit-config.md` (`max_file_bytes`).
- Ranking and `plan.json`: `docs/tasks/audit-plan.md`.
- CLI entry (orchestration still lands in later tasks): `docs/cli/audit-cli.md`.
- PRD: `docs/archive/prd-audit.md`.

## Tests

`tests/test_audit.py -k walk_source` — ignored paths and oversize files, non-UTF-8 binary, directory and file symlinks (symlink cases use `monkeypatch` on `os.path.islink` so Windows runs without symlink privilege), and `.env.production` exclusion.