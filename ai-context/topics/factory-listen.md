---
id: factory-listen
description: Factory listen loop
paths: src/cyclopsctl/factory/listen.py
tags: factory
---

`listen_once` polls GitHub and updates the factory registry; `listen_loop` holds the listener lock for long-running mode. See `docs/tasks/factory-listen.md` and `docs/cli/factory-cli.md`.