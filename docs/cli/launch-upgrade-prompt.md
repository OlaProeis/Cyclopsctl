# Launch project-upgrade prompt

Interactive `cyclopsctl launch` for the **run** action offers a pending project upgrade before PRD-change handling. `maybe_offer_upgrade_at_launch` in `launcher.py` calls `assess_project_upgrade` and, only after a yes, `apply_project_upgrade`. Those imports stay inside the function so `launcher` does not load `upgrade` at import time.

Doctor and models actions return before this check. Bootstrap does too.

## When it runs

| Situation | What launch does |
|-----------|------------------|
| `--no-upgrade-prompt` | Returns immediately. Does not assess. |
| Corrupt `.cyclopsctl/project.json` | One stderr warning. Launch continues. |
| Recorded layout newer than this install | One stderr warning. Launch continues. Does not apply. |
| `needs_upgrade` is false | Silent. |
| No TTY, `--plain`, or `--yes` | One stderr line: layout `v<from> -> v<to>`, pending count, and ``run `cyclopsctl upgrade` ``. Does not read stdin. |
| A cyclopsctl run or agent session is active | Stderr hint only. Does not ask. |
| Interactive TTY, not `--yes` | Prints pending migration ids and affected paths, then `Run project upgrade now?` (default no). |

A yes applies the upgrade, prints applied migration ids and backup paths, and `run_launch` calls `gather_launch_status` again so later steps see the new layout. If `apply_project_upgrade` raises `ProjectMetadataError` or `OSError`, launch catches it, prints the error to stderr cleanly, and continues rather than aborting with a traceback. A no continues the launch with the status already gathered.

`--yes` still skips other launch confirms. It does not apply the upgrade by itself.

## Flag

```bash
cyclopsctl launch --no-upgrade-prompt
```

`cli.py` passes `no_upgrade_prompt` into `run_launch`.

## Tests

`tests/test_launcher.py` (`-k upgrade`) stubs `assess_project_upgrade`. Cases: decline, confirm and re-gather, non-interactive, `--yes`, `--no-upgrade-prompt`, doctor and models, and an active run or agent session.
