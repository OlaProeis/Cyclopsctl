---
id: doctor-lean-toolchain
description: Doctor Lean 4 Lake toolchain check
paths: src/cyclopsctl/doctor.py
tags: doctor, lean
---

`check_lean_toolchain` runs only when `lakefile.lean` or `lakefile.toml` exists at the project root or under `lean/`; otherwise doctor emits no Lean rows. Injectable `which` and `runner` (`lean_runner` on `run_diagnostics`). See `docs/cli/doctor-lean-toolchain.md`.