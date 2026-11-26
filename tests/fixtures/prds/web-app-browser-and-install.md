# PRD: CloudLedger — multi-tenant expense web app

## Overview

CloudLedger is a **web application** (React front end, Node API, PostgreSQL) for small teams to track shared expenses. Production runs on HTTPS behind a reverse proxy. Some acceptance criteria cannot be satisfied by unit tests alone: reviewers must exercise the product in a real **browser** and validate a clean deployment on a **fresh machine**.

**Platform:** Web (browser client + server); deployment verified on a new host.

## Goals

- Sign-up and login with email verification and role-based workspaces.
- CRUD for expenses, categories, and CSV export.
- Documented Docker Compose stack for self-hosting.

## Requirements

1. Implement sign-up, email verification link, login, and logout with HTTP-only session cookies.
2. Build expense list and create forms with client-side validation mirrored on the API.
3. Add workspace invite flow and read-only guest role.
4. Ship `docker-compose.yml` plus `.env.example` for API, web, and database services.
5. Write operator docs for TLS, backups, and environment variables.

## Verification

**Automated (local CI):**

```bash
npm run test --workspace=web
npm run test --workspace=api
docker compose -f docker-compose.ci.yml up --abort-on-container-exit
```

**Manual checks (required before release):**

1. **Browser walk-through:** On staging, open Chrome or Firefox, complete the full **browser** sign-up flow (register, click verification email link, log in, create one expense, log out). Capture notes; automation does not replace this step.
2. **Install from scratch:** Provision a **fresh machine** (VM or cloud instance with only the base OS). Clone the repo, copy `.env.example` to `.env`, run `docker compose up -d`, and confirm the app loads over HTTPS from that host with no pre-existing Node or Postgres install on the system.

Both manual checks must pass in addition to CI. Implementation tasks remain local; only these verification steps imply human or cloud-assisted execution.