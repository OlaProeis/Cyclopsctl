## Cloud verification tasks

Some PRD checks cannot be done by a coding agent with only a local shell checkout.
When marking is enabled, follow **Step 1** (whole-PRD assessment) then **Step 2** (mark
only when the assessment passes).

### Step 1 — assess the PRD as a whole

Add a top-level `cloudAssessment` object next to `tasks` (and `phases` when present):

```json
"cloudAssessment": { "useful": false, "reason": "The product is a Windows-only game. A Linux machine cannot run it." }
```

Set `useful` to `true` only when **both** of these hold; otherwise set `useful` to `false`
and give a one-sentence `reason`:

1. **The thing to be checked runs on Ubuntu Linux.** Web apps, services, and portable
   command-line tools or libraries qualify. Software for **Windows** or macOS only does
   not (e.g. a Windows game, Windows API desktop software, an iOS or Android app).
   Anything that needs hardware a VM lacks (GPU, sound devices, controllers) does not.
   When the PRD does not make the platform clear, the answer is `false`.
2. **The PRD itself asks for a check a local coding agent cannot make from the checkout
   alone.** Qualifying checks: using the running product through its GUI or in a browser;
   installing and running the project on a machine that never had it. Do not invent
   checks the PRD does not ask for.

### Step 2 — mark tasks (only when `cloudAssessment.useful` is `true`)

- A cloud task **checks**; it never implements. Output is a written report; it changes
  nothing in the repo. Tasks that create or change code, config, or docs have no
  `executor`.
- Set `executor` to `"cloud"` only for checks of the two kinds in Step 1. Do not mark a
  task cloud because it is hard, slow, or uncertain if the project's tests can verify it
  locally.
- Set `executorReason` to one sentence stating what about this check cannot be done
  locally.
- Use as few cloud tasks as the PRD's checks need. One user-flow walk-through is one
  task, not one per screen. Do not mark more than **{{max_tasks}}** cloud tasks.
- Set `needsRepo` to `true` when the check needs the project code on the remote machine.
- Set `resultPath` when the PRD names the file the result belongs in.
- For a cloud task, `details` is the brief the cloud agent acts on; `testStrategy` states
  what the report must show (the usual local automated-test rule does not apply).
- A cloud task with `needsRepo` sees only what has been pushed. Make it depend on the work
  it checks and prefer placing it at the end of the queue.
- A check that would otherwise sit in a task's `manualVerification` may become its own
  cloud task (depending on the original) when it is one of the two kinds in Step 1.
  Other heavy checks stay in `manualVerification`.

When `cloudAssessment.useful` is `false`, emit **no** task with `executor` and omit
`cloudAssessment` only if there are no cloud tasks (either omit it or set `useful` false
with a reason — include `cloudAssessment` whenever you might mark cloud tasks).