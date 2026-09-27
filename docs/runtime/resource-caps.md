# Resource caps for agent child processes

Caps the parallelism and heap size of build/test tools the agent runs (`cargo test`, `make`, `cmake`, `go`, `node`, `pytest -n auto`). The Windows SDK bridge spawns the agent with the orchestrator's environment and shell commands inherit it, so environment knobs set before bridge launch apply to the entire process tree without touching the target repository.

This is the mitigation for RAM exhaustion on 32 GB hosts: `cargo test` alone defaults to one rustc/linker per core.

## Configuration

| Setting | Default | CLI | Env vars set |
|---------|---------|-----|--------------|
| `enabled` | `true` | — | disables all caps except `extra_env` |
| `max_build_jobs` | `min(cpu_count // 2, RAM / 3 GB)`, clamped to the project's `.cargo/config.toml` `[build] jobs` | `--max-build-jobs N` | `CARGO_BUILD_JOBS`, `MAKEFLAGS=-jN`, `CMAKE_BUILD_PARALLEL_LEVEL`, `GOFLAGS=-p=N` |
| `max_test_threads` | `2` | `--max-test-threads N` | `RUST_TEST_THREADS`, `PYTEST_XDIST_AUTO_NUM_WORKERS` |
| `node_max_old_space_mb` | `4096` | — | `NODE_OPTIONS=--max-old-space-size=N` |
| `max_memory_gb` | 65 % of RAM on Windows (≥ 8 GB hosts); off elsewhere; `0` disables | `--max-memory-gb GB` | none — hard Windows Job Object limit, plus a per-process cap of half (see below) |

Host values come from `host.py` (`GlobalMemoryStatusEx` / `/proc/meminfo`); see [`orchestrator-verification.md`](orchestrator-verification.md) for the derivation and the bridge-death recovery that uses the same data.
| `extra_env` | `{}` | — | any additional `KEY = "value"` pairs |

`0` disables a single knob. `CYCLOPSCTL_MAX_BUILD_JOBS` / `CYCLOPSCTL_MAX_TEST_THREADS` are also exported so prompts and scripts can read the effective values.

```toml
[resources]
max_build_jobs = 4
max_test_threads = 2
node_max_old_space_mb = 4096

[resources.extra_env]
UV_THREADPOOL_SIZE = "4"
```

## Behavior

`cli._run_command` calls `resources.apply_resource_env` **before** `managed_sdk_bridge` / `Agent.create`. Existing operator values win (an exported `CARGO_BUILD_JOBS` is kept); `NODE_OPTIONS` is appended to rather than replaced. The effective caps are logged at run start and rendered into the handover's **Test & Resource Budget** block so the agent does not override them.

`cyclopsctl doctor` (`check_resource_caps`) warns when a heavy build marker (`Cargo.toml`, `CMakeLists.txt`, `Makefile`, `go.mod`, Gradle) is present and no explicit `[resources]` section exists. When WSL is installed it adds a hint about `.wslconfig` `memory=` — VMs and WSL distros are outside any process-tree control.

## Hard memory ceiling (Windows Job Object)

Environment caps are cooperative: a tool that ignores them is not bounded. `max_memory_gb` adds a real ceiling on Windows:

- `cli._run_command` calls `sdk_bridge.configure_bridge_memory_cap` with the byte value; `launch_bridge_for_windows` then assigns the freshly spawned bridge PID to a Job Object created by `job_object.assign_memory_capped_job` (`JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`).
- Every descendant — bridge → agent → `cargo`/`node`/`pytest` — inherits the job. Committed memory across the whole tree cannot exceed the cap; an allocation past it fails and the offending process dies instead of the host swapping or Cursor crashing.
- Closing the job (bridge `close`, or the second-Ctrl+C hard exit in `kill_active_bridges`) terminates every member deterministically, replacing the best-effort `taskkill /T` walk that misses orphans.
- Assignment failures (already in a non-nestable job, missing privileges) log a warning and fall back to env-only caps. `0` or omitting the key disables the ceiling. Non-Windows platforms ignore it; use cgroups/`ulimit` there.

A VM or WSL distro launched by a test is still outside the tree; `doctor` hints at `.wslconfig` for that case.

```toml
[resources]
max_memory_gb = 20   # on a 32 GB host
```

## Modules

| Module | Role |
|--------|------|
| `resources.py` | `ResourcesConfig`, `parse_resources_config`, `resource_env`, `apply_resource_env`, `detect_heavy_build_markers`, summaries |
| `job_object.py` | ctypes Job Object wrapper: `assign_memory_capped_job`, `JobHandle.terminate/close` |
| `sdk_bridge.py` | `configure_bridge_memory_cap`, assigns the bridge PID after `Popen`, `ManagedBridge.job` |
| `cli.py` | Applies env and configures the cap before bridge launch; `--max-build-jobs`, `--max-test-threads`, `--max-memory-gb` |
| `doctor.py` | `check_resource_caps` |
| `prompt.py` | `render_resource_lines` inside the handover budget block |

## Tests

- `tests/test_resources.py` — parsing, env generation, operator-value precedence, doctor warning
- `tests/test_phase3_structural.py` — `max_memory_gb` parsing, job object kill-on-close and limit enforcement (Windows-only), `ManagedBridge.close` releases the job
