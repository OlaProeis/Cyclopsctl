# PRD Example: Shorty — Minimal URL Shortener API

> **This is an example PRD showing what to write and how much detail to include.**
> Use it as a template when writing your own `prd.md`.
>
> **Key principle:** Write your PRD the way you would brief a senior developer who is smart but knows nothing about your project. Leave nothing important up to interpretation. The parser turns this document into tasks, and task quality is directly proportional to PRD quality.
>
> **Before you start writing:** Draft your PRD interactively with Opus. Talk through your goals, ask it to challenge your scope, poke holes in the requirements, and help you think through edge cases. Then clean it up into this format. A PRD written in 20 minutes of conversation with Opus will generate far better tasks than one written in isolation.

---

## Overview

Shorty is a minimal URL shortener REST API. A user submits a long URL and gets back a short code (e.g. `abc123`). Visiting the short URL redirects to the original. This is a focused Phase 1 build: no user accounts, no analytics dashboard, no custom slugs. The goal is a working, tested, deployable API that covers the core loop.

**Why this exists:** A lightweight internal tool for sharing links on a team Slack without relying on third-party services.

**Who uses it:** Developers on the team, via API calls or a future frontend (Phase 2).

> **Tip:** Write a crisp overview. One paragraph. What is it, who uses it, and why does it exist. No fluff.

---

## Tech stack

Be explicit. The parser uses this to name files, pick libraries, and make architectural decisions. If you leave the stack open, you will get inconsistent choices across tasks.

- **Language:** Python 3.11
- **Web framework:** FastAPI
- **Database:** SQLite via SQLAlchemy (async, with `aiosqlite`)
- **Migrations:** Alembic
- **Short code generation:** `secrets.token_urlsafe(6)` — 6-character URL-safe random string
- **Testing:** pytest + pytest-asyncio + httpx (async test client)
- **Config:** pydantic-settings, reads from `.env`
- **Entry point:** `uvicorn app.main:app`
- **Project layout:**
  ```
  shorty/
  ├── app/
  │   ├── main.py          # FastAPI app factory and lifespan
  │   ├── config.py        # Settings via pydantic-settings
  │   ├── database.py      # Async SQLAlchemy engine and session factory
  │   ├── models.py        # SQLAlchemy ORM models
  │   ├── schemas.py       # Pydantic request/response schemas
  │   ├── crud.py          # DB operations (create, get, list)
  │   └── routers/
  │       ├── links.py     # POST /links, GET /links
  │       └── redirect.py  # GET /{code}
  ├── alembic/             # Migrations
  ├── tests/
  │   ├── conftest.py      # Async test client and in-memory DB fixture
  │   ├── test_links.py    # Link CRUD endpoint tests
  │   └── test_redirect.py # Redirect endpoint tests
  ├── .env.example
  ├── pyproject.toml
  └── README.md
  ```

> **Tip:** List exact file paths and a directory tree. The parser will put the right code in the right place instead of inventing its own structure.

---

## Phase 1 scope

**In scope for this PRD:**

- Project scaffold: FastAPI app, SQLite DB, Alembic migrations, config
- `POST /links` — create a short link from a long URL
- `GET /links` — list all links (id, code, original URL, created_at)
- `GET /{code}` — redirect to the original URL (HTTP 302)
- `GET /links/{code}` — fetch link metadata (no redirect)
- `DELETE /links/{code}` — soft-delete a link (sets `deleted_at`; redirect returns 410)
- Input validation: reject non-HTTP(S) URLs, blank input
- Error responses: structured JSON with `detail` field
- Full pytest test suite for all endpoints
- `.env` config for `DATABASE_URL` and `BASE_URL`

**Explicitly out of scope for Phase 1:**

- User accounts, authentication, or API keys
- Custom slugs (user-chosen short codes)
- Click tracking or analytics
- Expiry / TTL on links
- Rate limiting
- Any frontend or UI
- Deployment scripts or Docker

> **Tip:** The out-of-scope list is as important as the in-scope list. It stops agents from gold-plating and keeps tasks focused. Be specific about what to skip.

---

## Data model

**Table: `links`**

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER PRIMARY KEY | auto-increment |
| `code` | VARCHAR(16) UNIQUE NOT NULL | 6-char URL-safe random string |
| `original_url` | TEXT NOT NULL | validated HTTP/HTTPS URL |
| `created_at` | DATETIME NOT NULL | UTC, set on insert |
| `deleted_at` | DATETIME NULL | soft delete; NULL means active |

No other tables in Phase 1.

> **Tip:** Define the schema explicitly. If you leave it vague, each task will make different assumptions and they won't compose cleanly.

---

## API contract

### `POST /links`

Create a short link.

**Request body:**
```json
{ "url": "https://example.com/very/long/path" }
```

**Response 201:**
```json
{
  "code": "abc123",
  "short_url": "http://localhost:8000/abc123",
  "original_url": "https://example.com/very/long/path",
  "created_at": "2026-06-08T17:00:00Z"
}
```

**Validation errors (422):** blank URL, non-HTTP/HTTPS scheme.

---

### `GET /links`

List all active (non-deleted) links, newest first.

**Response 200:**
```json
[
  { "code": "abc123", "original_url": "https://...", "short_url": "http://...", "created_at": "..." }
]
```

---

### `GET /{code}`

Redirect to the original URL.

- Active link: HTTP 302, `Location` header set to `original_url`
- Deleted link: HTTP 410 with `{ "detail": "Link has been deleted" }`
- Unknown code: HTTP 404 with `{ "detail": "Link not found" }`

---

### `GET /links/{code}`

Fetch link metadata without redirecting.

- Response 200: same shape as the create response
- 404 if not found; 410 if deleted

---

### `DELETE /links/{code}`

Soft-delete a link by setting `deleted_at = now()`.

- Response 204 on success
- 404 if not found
- 409 if already deleted

---

## Configuration

Read from `.env` (via pydantic-settings in `app/config.py`):

| Key | Default | Description |
|-----|---------|-------------|
| `DATABASE_URL` | `sqlite+aiosqlite:///./shorty.db` | SQLAlchemy async DB URL |
| `BASE_URL` | `http://localhost:8000` | Prepended to codes when generating `short_url` |

---

## Error handling

All error responses use the same shape:
```json
{ "detail": "Human-readable message" }
```

FastAPI validation errors (422) use its default format. All exceptions should be caught at the router level and returned as structured JSON, never as raw Python tracebacks.

---

## Testing requirements

- All tests use an in-memory SQLite DB (`sqlite+aiosqlite:///:memory:`) via a conftest fixture. No test should touch the file-system DB.
- Use `httpx.AsyncClient` with the FastAPI app mounted as transport (no live server).
- Tests must be runnable with `pytest` from the project root.
- Required test coverage:
  - `POST /links`: happy path, duplicate URL (should succeed and create a new code), invalid URL schemes (`ftp://`, empty string)
  - `GET /links`: empty list, list with multiple entries, deleted links should not appear
  - `GET /{code}`: redirect to correct URL, 404 on unknown, 410 on deleted
  - `GET /links/{code}`: happy path, 404, 410
  - `DELETE /links/{code}`: success, 404, 409 on already-deleted

> **Tip:** Spell out exactly what to test and what the edge cases are. "Write tests for the endpoints" produces weak tests. Specific assertions produce real coverage.

---

## Success criteria

The build is complete when:

1. `pytest` passes with no errors from a clean checkout (after `pip install -e ".[dev]"`)
2. Running `uvicorn app.main:app` starts without errors against a fresh DB
3. `POST /links` with a valid URL returns 201 with a `code` and `short_url`
4. `GET /{code}` returns a 302 redirect to the correct URL
5. `DELETE /links/{code}` followed by `GET /{code}` returns 410
6. `GET /links` does not include deleted links

---

## What Phase 2 would cover

*A later product increment is a new PRD and a new tag (`cyclopsctl launch --prd prd-phase2.md`). Phase gates inside one PRD are a different tool, described below.*

Phase 2 PRD would add: API key authentication, per-key link ownership, click tracking (impressions table, `GET /links/{code}/stats`), custom slugs, and link expiry. Bug fixes and any rough edges discovered during Phase 1 testing would be included at the top of the Phase 2 PRD as explicit requirements.

---

## Asking for phase gates, cloud checks, or a scored loop

The Shorty PRD above is a plain PRD. `cyclopsctl init` prints `PRD capabilities: phases off, cloud marking off, iteration off` and builds one local queue. One heading that mentions a phase, the word "browser" in passing, or casual talk about a score does not opt in.

Before parse, cyclopsctl reads `prd.md` on disk. It asks only when it finds a real phase list, a check a local checkout cannot do, or prose that describes a scored loop with measurable attempts. Each question defaults to **no**. Yes records the choice for that tag and that PRD body in `.cyclopsctl/tasks/capability-choices.json`, and the same answer is reused until the PRD text changes. `--yes` does not answer these questions. A script or CI run must pass the flag; otherwise parse stops and names the flag to use.

Text inside a fenced block is ignored by that read. The blocks below are the wording to copy **out** of the fence when you want cyclopsctl to ask. Leaving them fenced keeps this file a plain PRD.

These flags exist on `init`, `bootstrap`, and `launch`. Adding a desk row for an empty tag asks the same questions.

### Phase gates

Use a phase list when later work in **this** tag should wait until an earlier batch is finished. Any one of these shapes counts: a heading whose text is only `Phases`, `Phase plan`, or `Phase list`, or at least two headings or list items that start with `Phase 1`, `Phase 2`, and so on.

```markdown
## Phases

1. Library — the data layer and its tests
2. HTTP API — routes, only after the library exists
```

```markdown
## Phase 1: Library

Models, CRUD, and the pytest fixtures.

## Phase 2: HTTP API

Routers and endpoint tests. This phase starts after Phase 1 is done.
```

```markdown
- Phase 1: Library — models and CRUD
- Phase 2: HTTP API — routers on top of the library
```

Say what each phase delivers, and that a later phase depends on the earlier one. Do not add a task whose only job is "run the gate".

Answering yes, or passing `--phases`, makes the parser put every task in one of those names. Cyclopsctl then writes `.cyclopsctl/tasks/phases.json` with gates `G0`, `G1`, and so on. Each default gate has replan turned on and no command. When every task in the phase is done or cancelled, the gate passes. If another phase follows, a replan agent may adjust that next phase before it starts. To make the gate check something, edit `phases.json` between runs and set `mechanical` to a command (exit 0 passes). Set `"human": true` when the run should stop for `cyclopsctl phases decide`. `--no-phases` parses the same PRD with no gates.

```bash
cyclopsctl init --phases
cyclopsctl bootstrap --no-phases
```

### Cloud checks

A cloud task is a check. It runs on a Cursor-hosted Ubuntu machine with a desktop and a browser, writes a report, and does not change the repo. Most PRDs have none. Skip this when the product is Windows-only or macOS-only, or when pytest on the checkout is enough to accept the work.

Describe the check with wording like the lines in this block. Those lines are what the pre-parse read looks for:

```markdown
Release check: a browser walk-through of the signup page once the server is running.
Click through the form and confirm the success message.

Also install the project on a clean Ubuntu machine that has never seen the repo
and confirm the test suite passes there. A GUI walk-through of the settings
screen, driving a browser, a browser pass, or a fresh Ubuntu install are the
same kind of check.
```

Say what the report must show. When the check needs the project code, say so: the cloud agent only sees commits you have pushed.

Answering yes, or passing `--mark-cloud`, lets the parser mark those checks with `executor: "cloud"` and sets `[cloud] enabled = true` in `cyclopsctl.toml`. The next run executes them on Grok 4.7 high. Billing is normal Cursor usage on `CURSOR_API_KEY`. The project must be on GitHub. Before the cloud agent starts, the run commits and pushes outstanding project files so the agent sees the current code. Files under `.cyclopsctl` and `.env` stay uncommitted. A private repository must be granted to the Cursor GitHub app. Set `enabled = false` to pause without removing the tasks. `--no-mark-cloud` parses with no cloud tasks and leaves the switch alone. After parse, read the `Cloud assessment:` lines before you start a run. `[cloud] mark_tasks = false` also stops a later replan from adding cloud tasks.

```bash
cyclopsctl init --mark-cloud
cyclopsctl launch --prd prd.md --no-mark-cloud
```

### Iteration (scored loop)

Use this when scaffold tasks are not enough: cyclopsctl should run a command after each attempt, compare the number to prior attempts, and add more tasks while the score improves or caps allow. Most one-shot PRDs like Shorty have no loop.

Describe the loop with wording like the lines in these blocks. Those lines are what the pre-parse read looks for:

```markdown
## Score loop

Measure `pytest --benchmark-only` after each attempt. Maximize the score each
round and keep a leaderboard of attempts until the score stops improving.
```

```markdown
### Iteration

Tune the service until the metric meets the target. Track the best score over time.
```

```markdown
- Keep improving until the metric is flat.
- We minimize the metric each attempt.
```

Iteration v2 adds optional screening, confirmation runs, improvement margins, spend caps, and research or Lean path lists in `cyclopsctl.toml`. Measure output can include `valid` and named `constraints` when a screen or domain check fails. Copy the blocks below when you want those knobs; they stay inert while fenced.

```markdown
## Research score loop

Screen with `python -m pytest tests/test_oracle.py -q` before the full benchmark.
Measure `pytest --benchmark-only`. Maximize the score each round until the metric
plateaus. Keep a leaderboard of attempts with confirm runs 2, min_delta 0.25, and
max_cost 150.
```

```toml
[iteration]
confirm_runs = 2
min_delta = 0.25
max_cost = 150.0
screen_timeout_seconds = 120
check_timeout_seconds = 300
protected_paths = ["tests/oracle/**", "benchmarks/**"]
preserve_paths = ["docs/experiments/**"]
pivot_after = 1
domain = "research"
```

```markdown
### Iteration (Lean)

Check `cyclopsctl lean check --lean-dir formal` before measure.
Measure `cyclopsctl lean measure --lean-dir formal`. Maximize the
score until the metric meets the target. Track the best score across attempts.
```

```toml
[iteration]
domain = "lean"
protected_paths = ["formal/statements/**"]
preserve_paths = ["formal/proofs/**"]
pivot_after = 2
```

```bash
cyclopsctl lean check --lean-dir formal --format plain
cyclopsctl lean measure --lean-dir formal
```

Say what to measure (a shell command), whether higher or lower is better, and when to stop adding attempts. The parser persists an objective in `.cyclopsctl/tasks/objectives.json` and tags follow-on tasks with `attempt` numbers. During a run, cyclopsctl measures, plans new tasks, and can restore the winning git tree when the loop stops.

Answering yes, or passing `--iterate`, turns iteration on for parse: the model must return a measurable objective and cyclopsctl saves it with the scaffold queue. `--no-iterate` parses without an objective; replace mode drops an existing objective for the tag. `--yes` does not answer the iteration question. A non-interactive run must pass `--iterate` or `--no-iterate`; otherwise parse stops and names those flags.

```bash
cyclopsctl init --iterate
cyclopsctl launch --prd prd.md --no-iterate
```
