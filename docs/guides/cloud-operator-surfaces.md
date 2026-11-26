# Cloud operator surfaces

User-facing entry points for Cursor cloud executor tasks (`executor: "cloud"`). Runtime and parser behavior live under `docs/runtime/cloud-executor.md` and the `docs/tasks/cloud-*.md` modules; this page maps **where operators read** without digging into implementation.

## Three layers (keep in sync)

| Surface | What operators learn |
|---------|----------------------|
| `README.md` | **Cloud tasks** subsection: `[cloud] enabled`, usage billing, exit **6**, `tasks list` / `show` hints; exit code table row **6**; pre-parse `--mark-cloud` defaults to no; yes sets `[cloud] enabled = true`; `enabled = false` pauses |
| `docs/tasks/parse-prd.md` | Four cloud fields, `cloudAssessment`, `{{cloud_task_rules}}`, `mark_tasks` / `max_tasks`, post-parse `Cloud assessment:` report |
| `docs/tasks/tasks-cli.md` | Conditional **Executor** column on `list`; plain `show` executor reason, needs-repo, result path (`docs/tasks/cloud-cli-display.md`) |
| `.cursor/skills/cyclopsctl/SKILL.md` | Identical **Cloud tasks (held run, exit code 6)** section in repo and `src/cyclopsctl/templates/skills/cyclopsctl/SKILL.md` |

`cyclopsctl.toml.example` documents `[cloud]` keys; `docs/setup/cli-configuration.md` covers TOML and exit **6**.

## Operator playbook (skill summary)

| Situation | Action |
|-----------|--------|
| Run stopped with exit **6** | Read stderr held-task lines — enable `[cloud]`, commit/push for `needsRepo`, or cancel unwanted cloud tasks |
| Unwanted cloud task | `cyclopsctl tasks set-status --id=<id> --status=cancelled` |
| Stop parser marking cloud | `[cloud] mark_tasks = false`, then re-parse (`bootstrap` or `launch --prd …`) |
| Inspect before run | `tasks list` (Executor column when present), `tasks show <id>`; after parse, `Cloud assessment:` lines from bootstrap/init |

## Content tests

`tests/test_cyclopsctl_toml_example.py` — both SKILL copies share the same cloud section text, mention `exit code 6` and `set-status`, and `docs/tasks/parse-prd.md` mentions `cloudAssessment`.

`tests/test_readme_docs.py` — README structure checks (unchanged scenarios; cloud section is additive).

## Related hubs

- `docs/guides/user-documentation.md` — phased and cloud surface layout
- `docs/runtime/cloud-executor.md` — executor hub
- `docs/tasks/cloud-held-exit.md` — exit 6 semantics