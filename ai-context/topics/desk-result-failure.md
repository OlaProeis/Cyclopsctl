---
id: desk-result-failure
description: Desk failure_class fingerprint
paths: src/cyclopsctl/desk_run.py
tags: desk
---

`run_with_result` adds `failure_class` and a 16-hex `failure_fingerprint` to the desk result, overlaying `RunOutcomeReport` (`exception`, `cycles_finished`, `task_id`, `reason`, `internal_error_bundle`) populated by `cli._execute_loaded_run`. `sharing_lock` and `RunInterruptedError` are not passed to `classify_exception`. `orchestrator_internal` reuses `existing_bundle` or writes the crash bundle and puts its filename in `reason` and `internal_error_bundle`. `write_registration` records optional `run_start_porcelain` so `failure_recovery.recover_failed_run` protects pre-existing dirty files. Classify and the bundle writer are imported only on that path. See `docs/tasks/desk-result-failure.md`.
