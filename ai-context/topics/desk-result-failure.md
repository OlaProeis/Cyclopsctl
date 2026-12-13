---
id: desk-result-failure
description: Desk result failure_class, fingerprint, and internal-error bundle filename
paths: src/cyclopsctl/desk_run.py, tests/test_desk.py
tags: desk
---

`run_with_result` adds `failure_class` and a 16-hex `failure_fingerprint` to the desk result. `sharing_lock` and `RunInterruptedError` are not passed to `classify_exception`. `orchestrator_internal` writes the crash bundle and puts its filename in `reason` and `internal_error_bundle`. Classify and the bundle writer are imported only on that path. See `docs/tasks/desk-result-failure.md`.
