# Multi-part assistant replies and task JSON extraction

Long parse and analyze runs sometimes split one assistant answer into multiple text segments. Using only the terminal SDK `RunResult.result` drops earlier segments and can leave validators staring at a dependency array instead of the full `{"tasks":[...]}` object.

## `joined_assistant_text`

| Item | Location |
|------|----------|
| Module | `src/cyclopsctl/agent_reply.py` |
| Tests | `tests/test_agent_reply.py` |

`joined_assistant_text(run_result) -> str` assembles assistant prose in order:

1. **`conversation_json()`** on the run handle — walks assistant `message.content` text blocks. Read this **before** `agent.close()`. `conversation_json` is `GetRunConversation`; after `CloseAgent` the call fails, the exception is discarded, and the fallback is `Run.result`, which is only the last assistant segment.
2. **`iter_text()`** when the stream API is available.
3. **Fallback** — `run_result.result` when no conversation/stream is exposed (injected `send_fn` / `wait_fn` test doubles and simple `RunResult` mocks).

Adjacent segments that repeat a boundary token (for example `72","` at the end of one segment and the start of the next) are joined once. A punctuation-only overlap shorter than four characters is left as written.

`parse_prd._call_parse_agent_once` and `analyze._call_analyze_agent_once` capture the live run from `send` and read `joined_assistant_text` before `agent.close()` (conversation segments first, then `Run.result` when the joined string is empty). Repair prompts include that full joined text. Replan and the iteration planner read the same way.

## `extract_json_text` preferences

Shared implementation lives in `src/cyclopsctl/tasks/parse_prd.py` (imported by `tasks/analyze.py`).

- If the reply, or the first markdown fence, starts with `{` or `[`, decode that value. On `JSONDecodeError`, raise `ParsePrdError` with the decoder message, line, column, and a short snippet. Do not scan inward.
- A decoded fragment (dependency array, one task object, `[]`) with further text after it is not the document. Keep scanning for a real object.
- Inward scan is for prose that has a complete object beside it. Prefer an object whose `tasks` or `complexityAnalysis` value is a list.
- A warnings array, one task object, or `[]` is not the document. A dependency string array before the real object is still skipped.

## Testing

`tests/test_agent_reply.py` covers two conversation parts that join into valid task JSON, `RunResult`-only fallback, and extraction when a string array appears before the real `tasks` object.