# Parse-PRD: confirm vague warnings and record them

After schema checks and the PRD excerpt filter, a parse with surviving warnings asks before it writes tasks. The task list is already built. Empty warnings persist as before and do not prompt. Warnings are not copied into `tasks.json`, `tasks show`, the desk queue, or the handover.

## When the parse asks

Each surviving warning is one question. Stderr shows the quoted sentence, the reason, the model's replacement sentences, then **Leave it as written** and **Cancel the parse**. The default is leave: Enter, `y`, or `yes` keeps that sentence. A number picks that replacement. `n`, `no`, `cancel`, or the cancel number throws the parse away. A bad number asks again.

A picked answer replaces that excerpt in the PRD and in any task text that quotes it. Tasks listed in `taskIds` that do not already contain the answer get `Decision: …` appended to `details`. Other sentences stay as they are. Cancel writes nothing, including when an earlier warning in the same parse already had an answer.

| Condition | Behavior |
|-----------|----------|
| stdin is a TTY and `assume_yes` is false | One question per warning, as above. Enter leaves the sentence and still saves. Cancel raises `ParseCancelled`. EOF cancels. |
| `assume_yes` is true, or stdin is not a TTY | No prompt. Warnings are printed, then one stderr line says they were accepted because nobody was there to answer. Every warning is left as written. The PRD is not edited. |

A cancel raises `ParseCancelled` (not `ParsePrdError`). There is no repair retry and no second model call, and tasks are not written. Callers restore tag state when a new-tag pipeline had switched tags, print `Parse cancelled; task store unchanged.`, and exit **1** — see [parse-prd-cancel-restore.md](./parse-prd-cancel-restore.md).

## Where the flag comes from

`assume_yes` is on `ParsePrdConfig` and `NativeTaskBackend.parse_prd`. `run_new_tag_pipeline` passes `NewTagPipelineConfig.assume_yes`, so launch `--yes` and desk setup (`assume_yes=True`) reach the parse. `cyclopsctl bootstrap --yes` sets `BootstrapConfig.assume_yes`. Init passes its existing `--yes` into `parse_prd` the same way. `--yes` still does not answer the phase or cloud capability questions.

## Accepted-warning file

On continue, tasks are saved as usual, then the parse overwrites `.cyclopsctl/tasks/parse-warnings/<tag>.json` with `prd` (project-relative when possible), the real tag, `accepted: true`, and the warning objects. Each object gains `decision`: `leave` or `choice`. A choice also stores `choice`, the sentence that was written. The filename comes from `sanitize_tag_filename` in `tasks/tag_filename.py`, which strips path separators and `..` so other features can reuse it. The JSON `tag` field stays the real tag.

When a choice changes the PRD, the write keeps the file's existing newline style. If that tag already has a phase or cloud answer in `capability-choices.json`, the stored PRD hash is updated to the new bytes so the next parse does not ask those questions again.
