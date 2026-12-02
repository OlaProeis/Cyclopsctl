# Iteration capability prompt

`resolve_prd_capabilities` in `prd_capabilities.py` takes `allow_iteration: bool | None = None`. `None` means the flag was omitted. `--yes` does not set it. CLI flags on `launch`, `init`, and `bootstrap` are documented in [`docs/cli/iteration-capability-flags.md`](../cli/iteration-capability-flags.md).

## When it asks

A TTY asks only when `scan_prd_text` set `iteration` and no stored answer applies (no choice for the tag, or `prdSha256` does not match the PRD bytes). The question, default no:

```text
This PRD describes a scored loop (<evidence>). After the scaffold tasks, measure a command and add further tasks from the number? [y/N]:
```

`y` and `yes` are yes. Empty input and any other text are no. EOF raises `PrdCapabilityError` with `PRD capability choice cancelled.`

A non-TTY match with no flag and no stored answer raises `PrdCapabilityError` and names `--iterate` and `--no-iterate`.

`allow_iteration=True` forces yes even when the scan did not match. `allow_iteration=False` forces no when it did. A stored choice whose hash still matches is reused when `allow_phases`, `mark_cloud`, and `allow_iteration` are all omitted, including a stored no.

## Stderr

After a new choice is saved, stderr is three clauses in this order. Cloud still appends `, execution on` when marking is on:

```text
PRD capabilities: phases off, cloud marking off, iteration off.
```

`iteration on` when the answer was yes. The early hash-reuse return does not print this line.

## Tests

`tests/test_prd_capabilities.py` (`-k iteration`): prompt text, default no, stored reuse, non-TTY error (including combined with phases), three-clause off/on lines, and flag forcing. Matrix: `docs/testing/prd-capabilities-tests.md`.
