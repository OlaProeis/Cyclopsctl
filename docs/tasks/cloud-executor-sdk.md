# Cloud executor SDK wrappers

`cloud_executor.py` is the only module that calls `cursor_sdk` for cloud agents. Importing the module does not load the SDK. The attempt loop is `run_cloud_attempt` / `poll_run` (`cloud-executor-attempt.md`).

## `CloudSdk`

Dataclass of callables: `create_agent`, `send`, `get_run`, `cancel_run`, `resume_agent`, `list_runs`.

`CloudSdk.real(client)` imports `cursor_sdk` and binds `Agent.create`, `agent.send`, `Agent.get_run`, `Agent.cancel_run`, `Agent.resume`, and `Agent.list_runs` to that client. Tests pass fakes instead of `real`.

## Create arguments

`build_create_kwargs(task, tag, cloud_config, record, repo_info)` returns keyword arguments for create:

- `name` is `cyclopsctl <tag> task <id>`.
- `idempotency_key` comes from the attempt record.
- `cloud` is `CloudAgentOptions` with `auto_create_pr=False` and `work_on_current_branch=False`. `needsRepo` uses one `CloudRepository` (`url` from `RepoInfo`, `starting_ref` the current branch, or the commit SHA when the checkout is detached). Otherwise `repos` is `[]`.
- `model` is set only when `[cloud] model` is non-blank.

Optional `repository_cls` and `cloud_options_cls` replace the SDK types so tests do not import `cursor_sdk`.

## Retry and errors

`call_with_retry(fn, *, deadline, backoff_seconds, sleep, logger)` retries while the exception has `is_retryable` true or its class name is `RateLimitError`. Wait is `retry_after` when present, otherwise the next value from the run's `retry_backoff_seconds`. `deadline` is a `time.monotonic` timestamp; once it has passed, the last error is raised. Any other exception is final on the first call. An optional `monotonic` argument is for tests.

`describe_sdk_error` appends `help_url` when the exception type is `IntegrationNotConnectedError`, and logs `request_id` when a logger is passed.

`classify_agent_gone` is true for `NotFoundError` / `UnknownAgentError`, HTTP status 404, codes `not_found` / `notfound`, or a message containing "not found". Reattach uses this to drop a missing agent or run.
