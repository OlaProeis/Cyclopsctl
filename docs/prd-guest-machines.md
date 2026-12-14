# PRD: Local guest machines

Build order step **10**, the last one. Launch this tag only after the factory phases in the Build order list in `docs/index.md` are done. It needs `docs/archive/prd-audit.md` for the restricted agent call. It does not change the factory and it does not change the cloud executor.

## Overview

Add `cyclopsctl guests` so a check can run on machines cyclopsctl starts on the operator's computer. A Windows check runs in a Hyper-V virtual machine when the host is Windows, and in a libvirt virtual machine when the host is Linux. A Linux check that is only a command runs in a Docker container, one image per distro named in config. The model is a local Cursor agent using `CURSOR_API_KEY`. The agent never receives a Cursor-hosted virtual machine.

The cloud executor stays the path for a check that belongs on Cursor's Ubuntu machine. This command is the path for a Windows desktop, and for a Linux command on a distro other than that Ubuntu machine. A Debian graphical desktop is not part of this phase. Ubuntu is Debian-based, and a second clickable Debian box would repeat the cloud machine. Distro coverage for commands comes from the container list.

This document is a **phase PRD**. It does not replace `docs/archive/prd.md`. Implement it with `cyclopsctl launch --prd docs/prd-guest-machines.md` on a new tag, after the factory phases. The cloud executor already refuses Windows and macOS machines and refuses self-hosted Cursor workers. This PRD does not reopen those decisions.

### Tool survey before the first task

The harness that clicks the Windows desktop was surveyed on 3 December 2026. The factory will take long enough that a better harness may exist by the time this tag starts. The first implementation task re-reads this section, checks the projects named below, and writes the chosen command into `[guests.windows] harness_command`. That choice may replace the default. It may not change the guest contract, the Hyper-V or libvirt steps, the evidence directory, or the rule that the agent has no host shell.

Defaults from that survey, used when the re-check finds nothing that fits the contract better:

| Host | Guest | Default harness | Why this one |
|---|---|---|---|
| Windows Pro, Enterprise, or Education | Windows desktop | [HyperHand](https://github.com/n2ns/hyper-hand), an MCP server on localhost | It drives a Hyper-V console from the host, including the sign-in screen, and it was tried on Windows 10 guests. The agent does not receive the guest password. |
| Linux with libvirt | Windows desktop | Whichever surveyed tool drives the guest console from the host without opening it on a LAN | HyperHand does not run on Linux. An in-guest MCP is allowed only as that survey's fallback, and only on a socket bound to the guest and forwarded to `127.0.0.1` on the host. |
| Either | Linux command | None. Docker runs the command. | A shell result does not need a desktop or a model. |

Recorded and rejected for the default, still worth a second look at implementation time:

- [sandbox-mcp](https://github.com/shanselman/sandbox-mcp) boots a disposable Windows 11 desktop and throws it away. It requires Windows 11 24H2 Pro, Enterprise, or Education. The machine this PRD was written on is Windows 10, so it is not the default. If the factory host is Windows 11 24H2 when work starts, it can replace HyperHand without a change to the contract, because cyclopsctl only needs start, copy in, click, collect, and destroy.
- [Windows-MCP](https://github.com/CursorTouch/Windows-MCP) and Microsoft's Hybrid Computer Use drive the Windows session they are installed in. Installed on the operator's desktop, they click that desktop. They are allowed inside a guest. They are not allowed on the host session.
- Holm and computer-use-mcp start a Debian desktop in Docker. They are not a Windows machine, and they are not a new Linux family next to the cloud agent's Ubuntu. They are out of this phase.

## Problem

What the code does after the factory phases:

- `create_local_agent` accepts `tools`, `disallowed_tools`, and `setting_sources`, each default `None`. `sdk_supports_tools()` says whether the installed SDK can restrict an agent.
- A cloud task runs on a Cursor-hosted Ubuntu machine. Cyclopsctl cannot choose that machine's Ubuntu release. The cloud executor's non-goals exclude Windows, macOS, and self-hosted Cursor workers.
- A local agent has a shell and files in the project checkout. It has no computer-use tool. Giving it a host shell during a guest check would let it ignore the guest and act on the operator's session.
- Nothing in `src/cyclopsctl/` starts Hyper-V, libvirt, or a pinned Docker image for a check.
- Docker is already how this operator runs containers. A Windows container is a headless server image that shares the host kernel. It has no desktop, so it cannot host an installer or a window. This command does not create one.

## Goals

- `cyclopsctl guests doctor` reports the host, the hypervisor, the Windows VM and its `clean` checkpoint, the harness command, and the Docker images, without starting a VM, a container, or an agent.
- `cyclopsctl guests run` restores the Windows guest to `clean`, starts it, copies one artifact in, and runs one local agent whose only way to click is the harness MCP. The agent has no host shell.
- The same command on Linux uses libvirt for that Windows guest. Missing `virsh` fails the Windows guest and still runs the Docker matrix.
- `cyclopsctl guests test` runs one command in each configured Linux image and does not start an agent.
- One guest run at a time. A second run exits 1 while the lock is held.
- Ctrl+C stops the agent, stops the VM, restores `clean`, and exits 130.
- Tests inject the PowerShell, `virsh`, Docker, and agent runners. No hypervisor, no Docker daemon, and no Cursor call in pytest.

## Non-goals

- A Cursor-hosted VM, a self-hosted Cursor worker, or `env.type` of `cloud`, `pool`, or `machine`.
- Downloading a Windows ISO, installing Windows, or activating Windows. The operator builds the golden VM once. Cyclopsctl checks it and uses it.
- A Windows container, Docker Desktop's Windows-container mode, or a Docker image that wraps QEMU.
- Driving the operator's own desktop session.
- A Debian, Fedora, or Alpine graphical desktop. Linux coverage in this phase is the command matrix.
- Changing the cloud executor, the factory, the task queue, or handover files.
- More than one Windows guest at a time, and more than one container from the matrix at a time.
- Judging the agent's prose. A finished run stores the result and the artifacts. A person reads them.
- Copying `.env`, `CURSOR_API_KEY`, or the guest password into the guest or into the agent prompt.
- A new Python dependency. PowerShell, `virsh`, and `docker` are programs the operator already has. The harness is a separate program named in config.

## Rollout safety

- `guests` is a new command in a new package. The run loop, the desk, the factory, and the task store are not edited.
- `create_local_agent` gains `mcp_servers`, default `None`, which leaves the argument out of the SDK call. Every existing caller is unchanged.
- No test and no task starts a VM, a container, or the harness. The manual checks in Acceptance are the operator's.
- A guest run does not take the factory job lock and does not consult the desk. Its agent cannot edit the checkout or run a host command, so it can run beside either.

## Terms

- **Golden VM:** the operator's Windows virtual machine, stopped between runs, with a checkpoint named `clean` taken after the desktop has logged on once.
- **Harness:** the MCP server that can see that guest's desktop and click it. It is not the Cursor agent.
- **Matrix:** the list of Linux container images and the one command run in each.
- **Artifact:** one file or directory the operator names. Cyclopsctl copies it in. The agent does not.

## Command

`guests` is a `_KNOWN_COMMANDS` entry. `cyclopsctl guests` must not be rewritten to `launch`.

```text
cyclopsctl guests doctor [--project-root PATH]
cyclopsctl guests run [--project-root PATH] [--artifact PATH] [--brief PATH]
cyclopsctl guests test [--project-root PATH] [--artifact PATH]
```

Bare `cyclopsctl guests` prints the subcommand help and exits 0.

`--project-root` defaults to the current directory. `--artifact` is required for `run` and optional for `test`. `--brief` defaults to `.cyclopsctl/guests/brief.md` when that file exists, and is required for `run` when it does not.

| Invocation | Behavior |
|---|---|
| `doctor` | Read-only checks. Exit 0 when every configured guest can run. Exit 1 when a configured guest is missing a prerequisite. A guest whose table is absent is not a failure. |
| `run` | Windows guest, then the matrix if `[guests.linux]` is present. |
| `test` | The matrix only. No VM and no agent. |

### Exit codes

| Code | When |
|---|---|
| 0 | Doctor found nothing missing. `run` or `test` finished every configured guest. Help. |
| 1 | Usage error, missing prerequisite, lock held, harness failure, a matrix image failure, or an agent that did not finish. |
| 130 | Ctrl+C. The VM is stopped and restored to `clean` when this process started it. |

A matrix image that fails does not skip the remaining images. The command exits 1 after the list if any image failed.

## Config

`[guests]` in `cyclopsctl.toml`. Absent means the command's doctor reports `guests disabled` and exits 0, and `run` and `test` exit 1 with `guests are disabled`.

```toml
[guests]
enabled = false
model = ""

[guests.windows]
vm_name = "cyclops-win"
checkpoint = "clean"
harness_command = ""
harness_url = "http://127.0.0.1:8765/mcp"
boot_timeout_seconds = 180
memory_startup_mb = 4096

[guests.linux]
images = ["ubuntu:24.04", "debian:12-slim", "fedora:41", "alpine:3.21"]
command = "echo ok"
timeout_seconds = 600
memory = "2g"
cpus = "2"
```

| Key | Rule |
|---|---|
| `enabled` | Boolean. Default false when the table is missing. |
| `model` | Empty selects the Composer standard preset. A non-empty value is a Cursor model id passed to the local agent. |
| `vm_name`, `checkpoint` | Non-empty strings. The checkpoint name is an exact match. |
| `harness_command` | Command line cyclopsctl starts and later kills. Empty means the operator started the harness and cyclopsctl only checks `harness_url`. |
| `harness_url` | `http://127.0.0.1` or `http://localhost` only. Any other host is a configuration error. |
| `boot_timeout_seconds` | Integer from 30 to 900. |
| `memory_startup_mb` | Integer. Doctor warns below 4096. It does not resize the VM. |
| `images` | One to eight image references. Each must contain a tag after `:`. `latest` is a configuration error. |
| `command` | One command string. The container's shell runs it. Empty is a configuration error when the table is present. |
| `timeout_seconds` | Integer from 30 to 3600, per image. |
| `memory`, `cpus` | Passed to `docker run`. Defaults `2g` and `2`. |

Validation lives next to the other TOML tables in `config.py`. A bad value fails at load with the key name.

## What cyclopsctl owns

The harness and the hypervisor stay outside the package. Cyclopsctl owns the order of operations and the files under `.cyclopsctl/guests/`.

```text
.cyclopsctl/guests/run.lock
.cyclopsctl/guests/brief.md
.cyclopsctl/guests/runs/<utc>/result.md
.cyclopsctl/guests/runs/<utc>/matrix/<image-slug>.log
.cyclopsctl/guests/runs/<utc>/evidence/
```

`<utc>` is `YYYYMMDDTHHMMSSZ`. `<image-slug>` replaces `/` and `:` with `-`. The lock is `try_lock` on `.cyclopsctl/guests/run` from `src/cyclopsctl/tasks/lock.py`, which locks `run.lock`. It is non-blocking. The operating system drops it when the process dies, so there is no stale lock to detect. Nothing deletes the lock file. Deleting it while another process holds it would let a second run start.

`result.md` begins with the guest name, the checkpoint that was restored, the artifact path, and the agent text. Evidence files keep the names the harness wrote. Cyclopsctl does not rewrite screenshots.

## Windows guest on a Windows host

The host must be Windows Pro, Enterprise, or Education. Home has no Hyper-V. Doctor reads the edition and says so. The Hyper-V services and the PowerShell module must be present. Doctor runs these probes and prints each line. `run` uses the same probes and exits 1 on the first failure.

| Probe | Pass |
|---|---|
| Edition | `Win32_OperatingSystem.Caption` contains `Pro`, `Enterprise`, or `Education` |
| Feature | `Get-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V` state is `Enabled` |
| Service | `Get-Service vmms` status is `Running` |
| Module | `Get-Command Get-VM` succeeds |
| VM | `Get-VM -Name <vm_name>` returns one VM of generation 2 |
| Firmware | Secure Boot is on |
| Memory | Startup memory is at least `memory_startup_mb` |
| Services | Integration service `Guest Service Interface` is enabled. Heartbeat is present. |
| Session | Enhanced session transport is off for this run. HyperHand's console input does not see an enhanced session. |
| Network | The default is no connected adapter. A connected adapter is a doctor warning, not a failure. `run` does not disconnect an adapter the operator attached. |
| Checkpoint | `Get-VMCheckpoint -VMName <vm_name> -Name <checkpoint>` returns one checkpoint |
| Harness URL | The URL host is loopback |

Cyclopsctl does not enable the Windows feature and does not reboot the host.

### Golden VM, built once by the operator

The VM is generation 2, Secure Boot on, two virtual processors, 4096 MB startup RAM, and a virtual hard disk large enough for the product under test. Guest Service Interface is enabled so `Copy-VMFile` works. After the first interactive logon, Windows is set to log on that user automatically. The automatic-logon password stays in the guest. It is not written to `cyclopsctl.toml` or to the brief. Take the checkpoint only after that desktop is idle and the harness, if it needs an in-guest piece, is installed:

```powershell
Checkpoint-VM -Name cyclops-win -SnapshotName clean
```

Leave the VM off. Cyclopsctl refuses a VM that is running at the start of `run`. The operator stops it. Cyclopsctl does not stop a VM it did not start, except during its own Ctrl+C path.

### One Windows run

PowerShell is `powershell.exe -NoProfile -NonInteractive -Command`. Each call has a timeout of `boot_timeout_seconds`. Failure text from stderr is the command's error.

1. Take the guest lock.
2. `Restore-VMCheckpoint -VMName <vm_name> -Name <checkpoint> -Confirm:$false`.
3. `Start-VM -Name <vm_name>`.
4. Poll until the heartbeat integration service reports OK, or until `boot_timeout_seconds`. A timeout runs the cleanup below and exits 1.
5. `Copy-VMFile -Name <vm_name> -SourcePath <artifact> -DestinationPath C:\cyclops\in\<name> -CreateFullPath -FileSource Host -Force`. A directory is copied file by file under that destination. The destination is always under `C:\cyclops\in\`.
6. Start `harness_command` when it is non-empty. Wait until `harness_url` accepts a connection, up to 30 seconds.
7. Start the local agent as below. Its brief names `C:\cyclops\in\<name>` and the harness tools. It does not name a host path except the brief's own instructions.
8. Write `result.md` and copy new files from the harness evidence directory into `evidence/`.
9. Cleanup: cancel the agent if it is still running, stop the harness process this command started, `Stop-VM -Name <vm_name> -TurnOff`, then `Restore-VMCheckpoint` again so the disk matches `clean`. A cleanup error is printed and the command still exits with the run's code.

`Stop-VM -TurnOff` is deliberate. A graceful shutdown can sit on a dialog the agent left open. The following restore throws that disk away.

Ctrl+C during steps 2 through 8 runs step 9 and exits 130. Ctrl+C during step 9 exits 130 after the attempts already made.

## Windows guest on a Linux host

Doctor and `run` use `virsh` when the host is not Windows. The domain name is `vm_name`. The snapshot name is `checkpoint`.

| Probe | Pass |
|---|---|
| `virsh` | `virsh version` exits 0 |
| Domain | `virsh dominfo <vm_name>` exits 0 and reports the domain shut off |
| Snapshot | `virsh snapshot-list <vm_name> --name` includes `<checkpoint>` |
| Display | The domain XML graphics element is SPICE or VNC on `127.0.0.1` only |
| Copy-in | The domain XML has a filesystem mount with target `cyclops` |

The golden image uses a qcow2 disk, the virtio drivers, and that filesystem tag. The guest maps it to `C:\cyclops\in`. Cyclopsctl copies the artifact into the host directory that backs the mount, after the snapshot revert and before the domain starts, so the copy does not depend on the guest network.

The run steps match the Windows host, with these commands:

```text
virsh snapshot-revert <vm_name> <checkpoint>
virsh start <vm_name>
```

Ready means `virsh qemu-agent-command <vm_name> '{"execute":"guest-ping"}'` returns, or `boot_timeout_seconds` elapses. The qemu guest agent is part of the golden image. Cleanup is `virsh destroy <vm_name>` and then the same snapshot revert. Destroy is the same choice as `Stop-VM -TurnOff`.

When `virsh` is missing, `run` prints `Windows guest needs libvirt on this host.` and continues to the matrix. `doctor` prints the same line and exits 1 if `[guests.windows]` is present.

The harness command is the Linux-host choice from the survey. The URL rule is the same loopback rule.

## Linux command matrix

`test`, and `run` after the Windows guest, walks `images` in order. For each image:

```text
docker run --rm --network none --memory <memory> --cpus <cpus>
  --mount type=bind,src=<artifact-dir>,dst=/work,readonly
  <image> sh -c <command>
```

A file artifact is mounted at `/work/artifact` instead of a directory at `/work`. The working directory in the container is `/work`. The container has no host environment and no `.env`. Stdout and stderr go to `matrix/<image-slug>.log`. The log's first line is the image reference and the exit code.

A missing image is pulled once. A pull failure is that image's failure and the walk continues. Cyclopsctl does not build images and does not pass `--privileged`.

`test` never starts a VM or an agent. `run` records the matrix exit codes in `result.md` after the agent section.

## Local agent

The agent exists only for `guests run`, and only when the Windows guest reached the harness step. Create it with `create_local_agent`, the one function the rest of cyclopsctl uses. The names below are the Python SDK's:

- `cwd` is the project root.
- `model` is `[guests] model`, or the Composer standard preset when that is empty.
- `mcp_servers` has one entry, `guest`, url `harness_url`. `create_local_agent` gains this parameter in this phase.
- `tools=["read", "grep", "glob", "ls", "mcp"]`. `"mcp"` is the SDK's capability group for the tools an MCP server adds. Without it the allowlist would hide the harness.
- `disallowed_tools=["shell"]`. The deny wins over the allowlist, so a later change to the allowlist cannot hand the agent a host shell.
- `setting_sources=[]`.
- No `cloud` option.

`run` checks `sdk_supports_tools()` before it restores the guest. False exits 1 with `The installed cursor-sdk cannot run a restricted agent. Upgrade cursor-sdk.` and starts no VM. An agent that could not be restricted would have a host shell.

The prompt is the brief, then a fixed trailer cyclopsctl appends:

```text
The Windows desktop is the guest harness, not this computer.
The artifact is C:\cyclops\in\<name> inside the guest.
Do not ask for a host shell. Write the outcome in the final message.
```

The run budget for this agent is `boot_timeout_seconds` plus 30 minutes. Idle timeout is 5 minutes. Those two numbers are constants in the guest runner, not TOML, until a later change has a reason. Interrupt and cleanup are the Windows section above.

The API key stays in the cyclopsctl process environment. It is not an argument, a prompt line, or a guest file.

## Modules

| Module | Role |
|---|---|
| `guests/config.py` | Parse `[guests]`, `[guests.windows]`, and `[guests.linux]` |
| `guests/doctor.py` | Probes and the text report |
| `guests/hyperv.py` | PowerShell probes and the Windows-host run steps |
| `guests/libvirt.py` | `virsh` probes and the Linux-host run steps |
| `guests/matrix.py` | Docker command list and log files |
| `guests/runner.py` | Lock, order, agent, cleanup |
| `cli.py` | `guests` subcommand |

`hyperv.py` and `libvirt.py` take a command runner. Tests pass a fake. The production runner is `subprocess` with a timeout and no shell on the Linux host. The Windows host uses `powershell.exe -NoProfile -NonInteractive -Command` because the Hyper-V module is a PowerShell module. The command string is built from a fixed list of parameters, not from the brief.

## Tests

Pytest with fake PowerShell, fake `virsh`, fake Docker, and a fake agent. No real hypervisor and no real Docker.

- Doctor on a Windows fake that is Home exits 1 and the report names the edition.
- Doctor passes when generation, Secure Boot, heartbeat, Guest Service Interface, checkpoint, and a loopback harness URL are present.
- A harness URL of `http://10.0.0.8/mcp` fails config load.
- `images` containing `ubuntu:latest` fails config load.
- `run` calls restore, start, copy, agent, turn off, restore, in that order. The agent factory receives `disallowed_tools` containing `shell`, `tools` containing `mcp` and not `shell`, one `mcp_servers` entry, and no cloud option.
- `run` with `sdk_supports_tools()` false exits 1 and does not call PowerShell.
- `create_local_agent` called without `mcp_servers` issues the SDK call it issued before this phase.
- The lock file still exists after a run. A second process can take the lock after the first has exited.
- A heartbeat that never becomes OK does not start the agent, and the fake records turn off and restore.
- Ctrl+C after start records turn off and restore and raises the interrupt used by the rest of the CLI for exit 130.
- A second `run` while the lock is held exits 1 and does not call PowerShell.
- On a Linux fake with no `virsh`, `run` records no domain start and still runs every matrix image.
- One matrix image exiting 1 still runs the next image. The command's exit is 1. Both logs exist.
- `test` does not call the agent factory.

## Acceptance

With the fakes, the tests above pass, and `python -m pytest` passes.

Manual, once, on a Windows Pro or Enterprise host that already has the golden VM: `cyclopsctl guests doctor` exits 0, then `cyclopsctl guests run --artifact` a small file and a one-line brief. The VM ends stopped. `Get-VMCheckpoint` still has `clean`. `result.md` exists. `git status` shows no change outside `.cyclopsctl/guests/`.

Manual, once, on a Linux host with Docker: `cyclopsctl guests test` runs each configured image. A Linux host with libvirt is checked the same way as the Windows manual run when a golden domain exists. A Linux host without libvirt prints the prerequisite line and still finishes the matrix.

## Documentation

Update in the same phase: a `docs/cli/` page for `guests`, its line in `docs/index.md`, `[guests]` in `docs/setup/cli-configuration.md` and `cyclopsctl.toml.example`, and a short subsection in both copies of the operator skill. The README command list gains `guests` only. State there that the cloud executor remains the Cursor Ubuntu machine, that this command never starts one, and that the operator builds the Windows VM once.

The tool-survey section of this PRD stays. The implementation records the harness it actually started in the cli page, including the date of the re-check.
