# Local agent tool allowlists

Factory and audit agents need a restricted built-in toolset (`read`, `grep`, etc.) without changing how the normal run loop creates agents. This is gated on the installed `cursor-sdk` exposing `tools` on `AgentOptions`.

## `sdk_supports_tools()` (`runner.py`)

Lazy-imports `AgentOptions` and returns `hasattr(AgentOptions, "tools")`. Call sites that must run without importing `cursor_sdk` at module load (indexing, report writers) use this probe before passing allowlists.

## `create_local_agent` (`runner.py`, `sdk_bridge.py`)

Both factories accept optional keyword arguments:

| Argument | Default | SDK behavior |
|----------|---------|--------------|
| `tools` | `None` | Omitted from the create call (unchanged default toolset) |
| `disallowed_tools` | `None` | Omitted from the create call |

When either is not `None` and `sdk_supports_tools()` is true, `apply_agent_tool_create_kwargs` attaches them to the `Agent.create` kwargs dict:

- If `inspect.signature(Agent.create)` includes `tools` or `disallowed_tools`, those kwargs are passed directly.
- Otherwise they are merged into an `options` mapping (current `cursor-sdk` 1.5.x places allowlists on `AgentOptions`, not on `LocalAgentOptions`).

Callers that omit both arguments produce the same `Agent.create` shape as before this feature. The run loop does not pass tool lists today.

## Dependency pin

`pyproject.toml` lower-bounds `cursor-sdk` to the version used when the gate was added (tool fields on `AgentOptions`).

## Tests

`tests/test_sdk_bridge.py` covers `sdk_supports_tools`, default omission of tool kwargs, forwarding when supported, and lazy import of `cursor_sdk` inside the probe.