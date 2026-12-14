# Archil / MCP notes for Elves (verified with archil 0.27.0, mcp 2.3.0, Claude Code 2.1.341)

Everything below was read from the installed packages with `inspect` or measured live on 2026-12-10.

## Archil SDK (sandboxes)

- Explicit client: `archil.Archil(api_key=..., region=...)` with `.disks`, `.sandboxes`, `.exec`, `.images`, `.tokens`.
- `client.disks.create(name=...) -> CreateDiskResult` (`.disk`, `.token`; the token is never stored). `client.disks.get(id) -> Disk`.
- `client.sandboxes.create(*, name, vcpu_count, mem_size_mib, base_image, image_id, env, max_ttl_seconds, idle_ttl_seconds, on_timeout: 'pause'|'delete', max_concurrent_execs, network, ports, mounts: list[SandboxMountSpec], labels: dict[str,str], desktop, wait=True) -> Sandbox`
- `client.sandboxes.get(id) -> Sandbox`; `client.sandboxes.list(*, disk, labels, name, name_prefix) -> list[Sandbox]`
- `archil.SandboxMountSpec(disk, path=None, subdirectory=None, read_only=False, conditional=False, queue_ms=None)`
- Mount mode: every sandbox of a job (Santa, forks, created elves) mounts `jobs/<id>` with a plain read-write `SandboxMountSpec` (`elves/archil_client.py`; no `read_only`, `conditional` or `queue_ms`). The SDK docstring calls a plain mount exclusive (it takes the disk's root delegation) and `conditional` the mode for concurrent writers. Elves has not tried `conditional` mounts. In Run `#10`, 6 forked elves pushed 8 branches to `/workshop/repo.git` through their mounts and Santa merged all 8.
- `Sandbox.exec(command, *, cwd, terminal, env, timeout_seconds, on_output, collect_output) -> SandboxProcessResult(status, stdout, stderr, exit_code, exit_reason)`; blocking.
- `Sandbox.run(command, *, cwd, ...) -> SandboxProcess` (background; `.wait()`, `.kill()`, `.output()`, `.send_input()`, `.close_stdin()`, `.disconnect()`). Elves calls `.disconnect()` on the app process so the app keeps running in Santa's sandbox after the CLI exits.
- `Sandbox.files` (`SandboxFiles`) has exactly two methods, both work through `run()` and `cat`:
  - `upload_file(local_path, remote_path, *, mode=None)` (remote path must be absolute; writes a temp file next to the target, then `mv` for an atomic replace; creates parent directories)
  - `download_file(remote_path, local_path)` (remote path must be absolute)
  - There is no list/stat/delete on `files`; the bridge uses `exec` with a small `python3` script for `list_files`, `grep`, and `read_file`'s symlink-escape check.
- `Sandbox.expose_port(port) -> str` returns a **hostname** (no scheme), for example `3000-<id>.prod-aws-us-east-1-green.archil.app`; use `https://<hostname>`.
- Other `Sandbox` members: `stop(wait=True)`, `delete()`, `pause`, `resume`, `fork`, `checkpoint`, `set_timeout`, `list_ports`, `unexpose_port`, `create_port_token`, `labels`, `id`, `status`.
- `Sandbox.fork(*, name=None, labels=None, wait=True)`. Its docstring says three things:
  - "A running sandbox is paused for the snapshot and resumed once the fork is accepted; a paused or stopped sandbox is left as it is."
  - Resuming the source is best effort.
  - "The fork keeps this sandbox's labels unless `labels` replaces them; `{}` clears them."

  `Sandbox.start(*, wait=True)` and `stop(*, wait=True)` exist alongside `pause`/`resume`. Elves' fork spawn stops Santa, forks each elf with replacement labels, starts any fork that comes back stopped, and starts Santa again.
- `Disk.list_objects(prefix, *, recursive, ...) -> ListObjectsResult` (not a list: use `.objects`, each with `.key`). `Disk.put_object(key, body, content_type)`, `get_object(key) -> bytes`, `append_object(key, body)` (max 1 MiB per call), `share(key, *, expires_in) -> ShareUrl` (`.url`; signed bearer URL, at most 604800 s).

### Fork, stop and start (archil 0.27.0 source, and what the live runs showed; Elves' fork spawn depends on them)

- `Sandbox.fork(*, name=None, labels=None, wait=True) -> Sandbox`. The request body has only `name`, `labels` and `checkpoint` (`ForkSandboxRequest`); the SDK source shows no more, so what a child inherits is the server's doing. Observed in the two recorded runs that ship with Elves (Runs `#8` and `#10`): each fork had Santa's `/work` checkout (the fork path runs no `git clone`; the elves started work in `/work`) and the per-job `jobs/<id>` mount (they pushed their branches to `/workshop/repo.git`), and, since `_bound_fork_lifetime` refuses any other value, reported `on_timeout="delete"`. Elves passes the full label set (a fork keeps its parent's labels unless `labels` replaces them; `{}` clears them) and calls `set_timeout(elf_ttl)` on each fork, because Santa's TTL covers the whole pipeline.
- A running source is paused for the snapshot and resumed once the fork is accepted; a stopped source is left stopped. Elves stops Santa once, forks every elf in parallel, then starts Santa again and restarts the dashboard server (stopping kills its processes).
- `fork_sandbox` is sent with `retry="connect"`: it is never resent once it may have been applied. A timeout can therefore leave a child that exists but was never returned. With `wait=True`, a child that never reaches `running` raises `archil.errors.SandboxStartError`, whose `latest` attribute is the child as the SDK's internal async object: synchronicity translates return values into blocking wrappers, not exception attributes, so `latest.stop()` and `latest.delete()` only create coroutines. Elves only records `latest`'s usage (the cost estimate keeps that row unless a fresh elf takes the slot) and, before falling back to fresh sandboxes, deletes every sandbox labelled with this run's token except Santa, the child included.
- `start`, `stop`, `pause` and `resume` return a **new** `Sandbox` object. The old handle keeps working for `exec` and `run` (`_moved()` drops its process connection, and the next call reconnects by id), but its `status` is stale. `start`/`stop` are retried on transient errors, so a `start` failure that still surfaces is real: Elves then fails the job (`SantaRestartError`) instead of letting elves work for a Santa that cannot merge.
- Capacity: `create`, `start`, `resume` and `fork` keep retrying while the region has no capacity (HTTP 429, or 503 `no_capacity`/`runtime_retryable`) for `max_throttle_wait` seconds, 10 by default (`ARCHIL_MAX_THROTTLE_WAIT` in the process environment changes it). Elves leaves that default, but Santa's restart after the fork, the one start whose failure ends the job, tries again on such a refusal for up to `180 s` more (5 s, doubling to 30 s; `SANTA_RESTART_CAPACITY_WAIT_S`), then fails with `SantaRestartError`. Only offline tests exercise this retry: the two bundled fork runs (`#8`, `#10`) predate it and restarted Santa at the first try.

### Measured live fork spike (2026-12-10)

Measured directly against Archil in `aws-us-east-1` with a sandbox holding a `/workshop` per-job mount and an `http.server` on exposed port `8080`:

| Mode | Wall time | Result | Notes |
|---|---|---|---|
| **(A) Fresh `create_elf_sandbox`** | `0.73 s` (`0.86 s` Santa) | PASS (`running`, `on_timeout="delete"`) | `/workshop` mounted; `set_timeout(1800)` returned without error |
| **(B) `santa.fork()` while `running` (x3 parallel)** | `2.36 s` | **FAIL (`ArchilApiError`)** | `"sandbox has mounted disks: disk ... is mounted at /workshop; stop the sandbox before forking it"` |
| **(C) `santa.pause()` -> `fork()` (x3 parallel)** | `1.55 s` | **FAIL (`ArchilApiError`)** | Same mounted-disk error (`stop the sandbox before forking it`) |
| **(D) `santa.stop()` -> `fork()` (x3 parallel) -> `start()`** | `12.39 s` total (`stop` `3.30 s`, 3x `fork` `1.49 s`, `start` `4.99 s`) | **PASS** | All 3 forks came back `running`; after restarting `http.server 8080`, the already-exposed port `8080` URL returned HTTP `200` without re-calling `expose_port(8080)` |

Therefore `_spawn_elves_via_fork()` **must** keep its `stop -> fork -> start` sequence (plus restarting the dashboard HTTP server) whenever the `/workshop` disk is mounted; running or paused forks cannot be used with a mounted disk.

## Archil features Elves does not use yet, and why

The feature descriptions in these rows come from the installed archil 0.27.0 docstrings, signatures and models; the reasons describe Elves' current design. They are not live measurements and not verdicts against the features.

| Feature | What archil 0.27.0 provides | Why Elves does not use it yet |
|---|---|---|
| **Port tokens** | `Sandbox.create_port_token(port, ttl=...) -> CreatedSandboxPortToken` authorizes HTTP access to one port without making it public. `ttl` is a duration such as `"1h"` or `"30m"`, up to `"8760h"` (365 days); omit it for no expiration. The secret and hostname are returned only on creation, and clients send the secret in the `X-Archil-Token` header. Token metadata can be listed; `delete_port_token` revokes a token for new connections while existing connections remain open. | Elves currently treats the app as a user-facing URL: `expose_port()` returns a hostname, Elves stores `https://<hostname>` in `app_url`, prints it, renders it as a link and QR code, and the QA/acceptance checks fetch it. A plain browser link or QR code cannot attach `X-Archil-Token`, so private port tokens need a user-facing handoff flow before they can replace the public URL. |
| **Pause and idle TTL** | Sandboxes accept `idle_ttl_seconds` and `on_timeout` (`'pause'` or `'delete'`) at creation, and `set_timeout(timeout, idle_ttl_seconds=...)` can update the TTL values later. `pause()` and `resume()` are separate lifecycle calls, and `fork()` leaves an already paused or stopped source as it is. For `desktop=True`, the creation docstring says the default is no idle expiry, a 4-hour session cap, and viewer traffic that does not count as activity. | Elves uses TTLs as a deletion backstop, not as a way to keep dormant state: sandboxes are created with `max_ttl_seconds` and `on_timeout="delete"`, and `_bound_fork_lifetime()` refuses a fork whose action is not `"delete"`. Idle expiry and pause-on-timeout would need a defined resume and ownership story for a job whose CLI may already have exited; direct `pause()`/`resume()` likewise has no role in the current stop -> fork -> start spawn sequence. |
| **`Disk.grep`** | `Disk.grep(directory=..., pattern=...)` is a constant-time parallel grep across files on the disk. The pattern is ripgrep syntax; the API supports recursion, multiline matches, globs, file types, context lines, concurrency, `max_results` and `max_duration_seconds`. Its `stopped_reason` is `completed`, `incomplete`, `max_results`, `deadline` or `list_failed`, so callers can tell complete results from capped or partial ones. | The grep the agents need is over the source checkout in each sandbox's local `/work`, which is not a file tree on the shared Archil disk. The shared disk holds control objects, logs, reports and the bare `repo.git`, not the agents' editable source tree; laptop-side control reads already use bounded object reads. `Disk.grep` is a possible future control-plane search feature, not a replacement for the sandbox bridge's `grep`. |
| **`archil.git`** | `archil.git` is a Git-hosting client enabled in the Archil console and configured with `Archil(git_endpoint=...)` or `ARCHIL_GIT_URL`; without an endpoint, calls raise `ArchilGitError` with code `not_configured` before any request. It provides hosted repositories, refs/tree/blob/log/compare reads, commits without a clone (serialized with pushes; optional `expected_head` refuses a commit unless it is the branch head), copy-on-write repository forks, scoped expiring git tokens and webhooks, synchronously or through `.aio`. | Elves' synchronization loop is deliberately local to one job: Santa and the elves push and fetch `/workshop/repo.git`, a bare repository in the same per-job directory their mounts already share. That path needs no console-enabled endpoint, extra git-token distribution or cross-job repository lifecycle, and Santa exports every ref of its `/work` checkout — unshallowed first for shallow `--repo` runs — as `jobs/<id>/export/repo.bundle` for `elves pull`. Hosted Git is a candidate for durable or cross-job collaboration, but the current single-job transport does not need it. |

## MCP SDK (mcp 2.x)

- `FastMCP` was renamed: `from mcp.server.mcpserver import MCPServer`. `MCPServer("elves").add_tool(fn, name=..., description=...)`, `.run(transport="stdio")`, `await server.list_tools()`.
- stdout carries the protocol, so the bridge logs to stderr only.

## Claude Code flags that matter

`-p`, `--tools ""` (no built-in tools), `--mcp-config <file>`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"`, `--model sonnet`, `--output-format stream-json --verbose`. Tools show up as `mcp__elves__<tool>`.
Run it with `stdin=DEVNULL`, otherwise it can wait on the terminal.

## Phase 1 live results (scripts/smoke_bridge.py)

| Step | Result |
|---|---|
| 5a `elves init` | PASS. Disk `elves-workshop` created; only the `ELVES_DISK_ID=` line of `.env` was changed (unit tested byte for byte, permissions kept at 0600). |
| 5b sandbox | PASS. `node:24-bookworm`, 2 vCPU, 4096 MiB, labels `app=elves, job=<id>, agent=elf-smoke`, `max_ttl_seconds=900`, `on_timeout=delete`. Startup 0.84 s to 1.64 s. `/workshop` is mounted. |
| 5c brain | PASS. Claude (`--tools ""`) called `bash` and `chat_say` through the bridge. `hello.js` exists in the sandbox, `node` printed `elf ready` there, no `hello.js` on the laptop, chat message `elf ready` stored at `jobs/<job>/chat/`. About 9 s end to end. |
| 5d `--bare` | **FAIL, do not use.** `--bare` never reads OAuth or keychain, so the run ends with "Not logged in · Please run /login" (exit 1). Elves must run without `--bare`. |
| 5e `expose_port` | PASS. Returned a hostname; `curl https://<hostname>` from the laptop returned HTTP 200 with the directory listing containing `hello.js`. |
| 5f cleanup | PASS. The sandbox is stopped and deleted in a `finally` block (TTL is a second safety net). |

### Bridge latency (client-side, includes the round trip to the sandbox)

| Tool | ms |
|---|---|
| bash (`echo` + `node --version`) | 1737 (first call), 572 (`node hello.js`) |
| write_file | 719 |
| read_file | 469 |
| edit_file | 937 (download + upload) |
| list_files | 490 |
| grep | 496 |
| chat_say | 497 (247 in the smoke run) |
| chat_read | 723 |
| board_update | 492 |
| bridge start (process start to MCP `initialize` reply) | about 1.65 s |

The bridge also writes the same numbers to `jobs/<job>/logs/<agent>.jsonl` on the disk.

### Flakiness seen

- On the very first run Claude reported having no tools (the MCP server had not finished connecting) and one `sandbox.exec` raised `ConnectionError: Process connection closed before exit`. Both disappeared on re-run. The smoke script now retries `exec` and retries the brain once when it called no tool. The orchestrator (phase 2) does the same: `exec_with_retry()` retries transient connection errors for up to 3 attempts with 1 s and 2 s backoff (never an ordinary non-zero exit), and elf and Santa repair brains are retried once after zero tool calls.
