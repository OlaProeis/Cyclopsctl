---
id: verification-plan
description: Targeted, full, and skip verification command resolution
paths: src/cyclopsctl/verification.py, tests/test_verification_tiers.py
tags: verification
---

`resolve_verification_plan` chooses targeted, full, or skip from task paths and changed files. Docs-only skip inspects `changed_paths` only. A single `src/<mod>.rs` becomes `cargo test <mod>`; other Rust files use `cargo test -p`. Pytest file lists cap at 25. The cycle loop does not call this yet (`docs/runtime/verification-plan.md`).
