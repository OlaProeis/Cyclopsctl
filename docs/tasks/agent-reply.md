# Multi-part assistant replies and task JSON extraction

Long parse and analyze runs sometimes split one assistant answer into multiple text segments. Using only the terminal SDK `RunResult.result` drops earlier segments and can leave validators staring at a dependency array instead of the full `{"tasks":[...]}` object.

## `joined_assistant_text`

| Item | Location |
|------|----------|
| Module | `src/cyclopsctl/agent_reply.py` |
| Tests | `tests/test_agent_reply.py` |

`joined_assistant_text(run_result) -> str` assembles assistant prose in order:

1. **`conversation_json()`** on the run handle — walks assistant `message.content` text blocks.
2. **`iter_text()`** when the stream API is available.
3. **Fallback** — `run_result.result` when no conversation/stream is exposed (injected `send_fn` / `wait_fn` test doubles and simple `RunResult` mocks).

`parse_prd._call_parse_agent_once` and `analyze._call_analyze_agent_once` capture the live run from `send` and read `joined_assistant_text` (conversation segments first, then `SendRunResult.result` when the joined string is empty). Repair prompts include that full joined text. Replan callers are unchanged.

## `extract_json_text` preferences

Shared implementation lives in `src/cyclopsctl/tasks/parse_prd.py` (imported by `tasks/analyze.py`).

After optional markdown-fence extraction:

- Scan for `{` and prefer the first decodable object that contains a **`tasks`** or **`complexityAnalysis`** array (so analyze keeps working).
- When bracket-scanning, **skip bare string arrays** (e.g. `["99","66"]`) so a dependency list inside a split reply is not mistaken for the root payload.
- Otherwise decode left-to-right at each `{` or `[`, still skipping bare string arrays.

## Testing

`tests/test_agent_reply.py` covers two conversation parts that join into valid task JSON, `RunResult`-only fallback, and extraction when a string array appears before the real `tasks` object.