---
id: factory-lock
description: Factory exclusive locks
paths: src/cyclopsctl/state.py
tags: factory
---

`try_lock` / `release_lock` for `.cyclopsctl/factory/<name>.lock` live in `cyclopsctl.state` (not `tasks.lock`). See `docs/tasks/factory-file-lock.md`.