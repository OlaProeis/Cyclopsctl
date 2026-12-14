# Audit run orchestration (`run_audit` / `print_plan`)

`cyclopsctl.audit.run_audit` wires the existing audit pieces into one command. `cyclopsctl audit` calls it from `cli.py` after the TTY / `--yes` gates and `[audit]` load. `--dry-run` stays in the CLI: it calls `print_plan` and returns 0 without `run_audit`, so no `.cyclopsctl/audit/` files are written. `run_audit` itself also returns 0 immediately when `args.dry_run` is set.

## Sequence

1. `sdk_supports_tools()` is false: print `The installed cursor-sdk cannot run a read-only agent. Upgrade cursor-sdk.` and return 1. No agents are created.
2. `AuditConfig.validate()` raises: print the error and return 1.
3. Non-blank `worker_model` or `merge_model`: list models once. An id that is not listed is printed and the command returns 1. Blank models stay on the built-in defaults (`composer-2.5` and Grok 4.7) and do not read the target repo's `[routing]`.
4. `walk_source_files` + `rank_and_slice`.
5. Snapshot mtimes and sizes outside `.cyclopsctl/audit/`, then `write_plan` (`plan.json`).
6. `open_audit_log` under `.cyclopsctl/logs/` and `log_plan`.
7. `_choose_scanners` and `run_trivy` / `run_osv` / `run_gitleaks`. Each scanner is logged. An empty choice skips workers and merge, still writes `findings.json` and `report.md` with no findings, and returns 0.
8. `run_workers`, `validate_worker_findings`, then `run_merge` unless every slice failed.
9. `write_findings` and `write_report` with `complete=True`.
10. Compare the file snapshot. Any path outside `.cyclopsctl/` whose mtime or size changed is a warning on the logger and a `warning` line in the audit log.

## Exit codes

| Code | When |
|------|------|
| 0 | Finished run, dry-run, or scanners skipped |
| 1 | SDK cannot take a tool allowlist, invalid audit config, or unknown explicit model id |
| 2 | Every worker slice failed (merge is not called), or `MergeResult.status` is `failed` |
| 130 | SIGINT. The handler sets a module flag. After the current step, an in-flight agent is cancelled, findings and the report are written with `complete` false, and `report.md` starts with `Incomplete: interrupted.` |

## `print_plan`

`print_plan(args)` loads `[audit]`, ranks the tree, and prints slice count, file count (paths inside slices), worker and merge model names, and whether `trivy`, `osv-scanner`, and `gitleaks` are on `PATH`. It does not write files.

## Tests

`tests/test_audit.py` covers the SDK refusal, `previous/` rotation on a second run, SIGINT incomplete report, exit 2 when every slice fails, an unchanged source manifest outside `.cyclopsctl/`, dry-run with no audit output, and blank `[audit]` models ignoring a routing table that selects Opus.
