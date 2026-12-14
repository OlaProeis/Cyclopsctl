## Iteration objective (scored loop)

When the operator enabled the iteration loop for this parse, return a top-level
`objective` object beside `tasks` (and `phases` / `warnings` when present).

### Copy from the PRD — do not invent

- `measure` — a single command line the PRD states for scoring. Copy it verbatim.
  Do not invent a command.
- `check` — copy only when the PRD states a separate check command. Omit `check`
  when the PRD does not state one.
- `direction` — `max` when a higher score is better, `min` when a lower score is
  better. Do not guess when the PRD does not say which.
- `target` — copy only when the PRD states a finite numeric goal. Omit `target`
  otherwise.
- `screen` — copy only when the PRD states a separate screen command. Omit
  `screen` when the PRD does not state one. It is one line of at most 400
  characters with no newline. Do not emit JSON `null`.
- `confirmRuns`, `minDelta`, `maxCost` — copy only when the PRD states them.
  `confirmRuns` is an integer >= 1, `minDelta` is a finite number >= 0, and
  `maxCost` is a finite number > 0. Otherwise omit those keys. Do not emit
  JSON `null`.
- `protectedPaths`, `preservePaths` — copy only when the PRD states path globs.
  Each value is a list of relative POSIX globs (forward slashes, no `..`).
  `preservePaths` must not cover `.git` or `.cyclopsctl`, and the two lists
  must not share an identical pattern. Otherwise omit those keys. Do not invent
  globs and do not emit JSON `null`.
- `checkTimeoutSeconds`, `screenTimeoutSeconds`, `pivotAfter` — copy only when
  the PRD states them. Each is an integer >= 1. Otherwise omit those keys. Do
  not emit JSON `null`.
- `domain` — copy only when the PRD states `default`, `research`, or `lean`.
  Otherwise omit `domain`. Do not guess a research or Lean loop, and do not
  emit JSON `null`.
- `maxAttempts`, `plateau`, `maxFailures`, `deadline` — copy only when the PRD
  states them. Otherwise omit those keys. `deadline` may be JSON `null` when the
  PRD says there is no deadline.

### Scaffold tasks only

Emit normal implementation tasks that make `measure` runnable, and make `check`
runnable when `check` is set. Do **not** create tasks whose job is to retry the
loop, improve the score, or re-run the measure command for iteration bookkeeping.
Iteration retries are handled by cyclopsctl after the scaffold is done.

### Forbidden on iteration parses

- Do not set `attempt` on any task.
- Do not set `executor`, `executorReason`, `needsRepo`, or `resultPath` on tasks
  for iteration scaffolding (same cloud-marking rules as a normal parse still
  apply when cloud marking is enabled).

### Example shape

```json
{
  "tasks": [],
  "objective": {
    "measure": "python score.py",
    "check": "python -m pytest",
    "direction": "max",
    "target": 0.95,
    "maxAttempts": 8,
    "plateau": 2,
    "maxFailures": 2,
    "deadline": "2027-02-10T23:00:00+01:00",
    "protectedPaths": ["src/score.py"],
    "preservePaths": ["notes/**"],
    "checkTimeoutSeconds": 120,
    "screenTimeoutSeconds": 60,
    "pivotAfter": 3,
    "domain": "research"
  }
}
```

A Lean PRD that states a lower-is-better score and a Lean domain looks the same
with `"direction": "min"` and `"domain": "lean"`. Copy those keys only when the
PRD states them.

`check`, `target`, `screen`, `confirmRuns`, `minDelta`, `maxCost`,
`protectedPaths`, `preservePaths`, `checkTimeoutSeconds`,
`screenTimeoutSeconds`, `pivotAfter`, `domain`, `maxAttempts`, `plateau`,
`maxFailures`, and `deadline` may be omitted when the PRD does not state them.