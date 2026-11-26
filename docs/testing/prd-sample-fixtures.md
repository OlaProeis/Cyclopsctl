# Sample PRD fixtures (cloud parser judgement)

Three short PRDs under `tests/fixtures/prds/` support a **one-time manual** check of the parser’s cloud assessment when `[cloud] mark_tasks = true`. Automated tests only verify structure; they do not call the real parser.

## Files

| File | Shape | Platform statement |
|------|--------|---------------------|
| `windows-game.md` | Windows-only DirectX/XInput game | Gameplay verification on a Windows PC only |
| `python-cli-library.md` | Pure Python CLI library | Acceptance via local pytest and lint only |
| `web-app-browser-and-install.md` | Web app (React + API) | Manual browser sign-up and install from scratch on a fresh machine |

Each fixture is under ~80 lines and includes `#` title, Overview, Goals, Requirements, and Verification.

## Automated check

`tests/test_prd_fixtures.py` asserts:

- All three files exist and are non-empty with required headings.
- The web-app PRD contains `browser` and `fresh machine` or `install from scratch`.
- The Windows and Python PRDs do **not** contain those phrases (so the negative manual cases stay distinct).

```bash
python -m pytest tests/test_prd_fixtures.py -q
```

No network or SDK calls.

## Manual verification (operator)

Run once per release candidate with a real `CURSOR_API_KEY`, parsing each file into a **scratch tag** (for example `cyclopsctl init --prd tests/fixtures/prds/<file>` or the equivalent parse flow).

| Fixture | Expected cloud assessment |
|---------|---------------------------|
| `windows-game.md` | `useful` false; **no** cloud tasks |
| `python-cli-library.md` | **no** cloud tasks |
| `web-app-browser-and-install.md` | `useful` true; **two or three** cloud tasks (checks only, each with a reason); every implementation task remains local |

If either Windows or Python yields a cloud task, tighten `src/cyclopsctl/templates/cloud-task-rules.md` before release.

See also `docs/tasks/parse-prd-cloud-assessment.md` and the manual bullet in `docs/archive/prd-cloud-executor.md`.