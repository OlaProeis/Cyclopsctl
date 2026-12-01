# PRD capability scan (`scan_prd_text`)

Local text scan in `src/cyclopsctl/prd_capabilities.py` before PRD parse. It does not call the model. Fenced code blocks are stripped with the same ````.*?```` regex used for phases and cloud.

## `PrdCapabilityScan`

| Field | Meaning |
|-------|---------|
| `phases` / `phase_evidence` | Phase-list signals (headings or two numbered phase lines) |
| `cloud` / `cloud_evidence` | Checks that fit a cloud agent (browser pass, clean VM, etc.) |
| `iteration` / `iteration_evidence` | Scored-loop / iteration PRD signals (iteration phase) |

Evidence strings are the first matching line in document order, whitespace-normalized and clipped to 120 characters (`_clip`).

## Iteration patterns

Applied line-by-line on fence-stripped text (see `docs/prd-iteration.md` for the full iteration phase):

- Heading: `#{1,3} Iteration` or `Score loop` (markdown heading line)
- Keywords: `leaderboard`, `best score`, `score loop`, `until the score|metric`, `maximize|minimise the score|metric` (US spellings included)

Bare `score` alone does not match. Phrases such as "The tests must pass" do not match.

## Operator flow (partial)

`resolve_prd_capabilities` still uses only **phases** and **cloud** for prompts and CLI flags (`--phases`, `--mark-cloud`). Stored fields including `allowIteration` are documented in `docs/tasks/capability-choices.md`. Iteration operator flow (`--iterate`, stderr third clause) is implemented in later iteration tasks.

## Tests

`tests/test_prd_capabilities.py` — phase and cloud cases plus iteration heading, fenced ignore, `leaderboard`, and non-matches for bare `score` and "The tests must pass".