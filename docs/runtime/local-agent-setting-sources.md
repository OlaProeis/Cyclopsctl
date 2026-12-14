# Local agent `setting_sources`

Run-loop agents must not load Cursor **project / user / team** settings from the SDK. Phase policy already lives in composed prompts (`ai-context.md`, handovers, workflow rules). Loading `.cursor/rules` into the agent would duplicate `alwaysApply` rules and widen the context window without benefit.

## Factory (`sdk_bridge.create_local_agent`)

`src/cyclopsctl/sdk_bridge.py` exposes `create_local_agent`, which wraps `Agent.create` with `LocalAgentOptions(cwd=project_root, …)`.

| `setting_sources` argument | SDK call |
|--------------------------|----------|
| `None` (default) | `setting_sources` omitted from `LocalAgentOptions` (same shape as before this feature) |
| `[]` (or any list) | Passed through to `LocalAgentOptions` |

`src/cyclopsctl/runner.py` still defines `create_local_agent` for parse/analyze/replan and other non-run-loop callers; it does **not** pass `setting_sources`. Bootstrap and factory agents (later PRDs) call `sdk_bridge.create_local_agent` with explicit lists when needed.

## Run loop (`loop.py`)

Normal cycles use **`RunLoopCycleSession`**, a `CycleSession` subclass that creates implementation, update, and verify-fix agents via `sdk_bridge.create_local_agent(..., setting_sources=agent_setting_sources)`.

`_make_default_cycle_session` (used from `run_cycles` when no custom `session_factory` is set):

- Default **`setting_sources`** come from **`parallel_schedule.run_loop_setting_sources()`**, which returns `[]`.
- When **`setting_sources=None`** is passed explicitly, a plain **`CycleSession`** is used instead (no empty list). Clean-main checkout cleanup uses this so that path stays unchanged relative to the generic factory.

Parallel worktree members use the same `make_session` factory, so batch agents also get `[]`.

Fact nudges and same-agent update / verify-fix rounds reuse an existing handle and do not open a new agent.

## Tests

`tests/test_sdk_bridge.py` asserts default vs `[]` `LocalAgentOptions` behavior and that `RunLoopCycleSession` forwards an empty list on implementation startup.