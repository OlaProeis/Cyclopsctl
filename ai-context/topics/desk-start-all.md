---
id: desk-start-all
description: Sequential desk start-all, skip toggle, and idle code reload
paths: src/cyclopsctl/desk_session.py, tests/test_desk_session.py
tags: desk
---

`start-all` builds the pipeline from the first orchestrator row that is not `completed` or `skipped`, and refuses to pass a leading `stopped` or `needs_operator` row. `enqueue_toggle_skip` refuses live and `completed` rows. `code_changed_on_disk` re-stats at most every 5 seconds; `reload_if_idle` returns `checkout is busy` while busy. See `docs/tasks/desk-start-all.md`.
