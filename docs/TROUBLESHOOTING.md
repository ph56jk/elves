# Troubleshooting Elves

The most useful first distinction is where a failure happened:

- **before a job id is printed**: usually local configuration, Claude login, or the Archil client;
- **during a job**: inspect the live state with `uv run elves watch <job>`;
- **after a job**: inspect the stored state with `uv run elves jobs` and `uv run elves report <job>`.

The sections below list the concrete symptom first, then the usual cause and fix. Do not paste real API keys or report links into bug reports.

## Archil API key errors

### Symptoms

- `ARCHIL_API_KEY is not set. Add it to your .env file (see .env.example).`
- `Archil error: ...` with an authentication, authorization, `401`, or `403` message.
- `uv run elves init` fails before creating or verifying the workshop disk.

### Causes

- `.env` does not exist in the directory from which you are running Elves.
- `ARCHIL_API_KEY` is missing, empty, misspelled, or still has the placeholder value from `.env.example`.
- A stale `ARCHIL_API_KEY` is exported in your shell. Exported process environment variables win over values loaded from `.env`, so editing `.env` alone does not help in that shell.
- The key was revoked or belongs to another Archil account.

### Fix

1. Create `.env` once from the example and edit it locally:

   ```bash
   cp .env.example .env
   chmod 600 .env
   ```

2. Set a real `ARCHIL_API_KEY` in `.env`. Do not commit `.env` and do not print the key in chat, logs, screenshots, or reports.
3. If the shell may have an old value, start a new shell or clear it before retrying:

   ```bash
   unset ARCHIL_API_KEY
   uv run elves init
   ```

4. If you intentionally keep `.env` somewhere else, pass it explicitly with the command's `--env-file` option.
5. If authentication still fails, create a fresh key in Archil, replace the old one in `.env`, and retry.

## Wrong or inconsistent Archil region

### Symptoms

- Archil rejects the region value as unknown or unsupported.
- `ELVES_DISK_ID` appears to be invalid even though you remember creating the disk.
- Sandboxes or disks seem to disappear between runs.

### Causes

- `ARCHIL_REGION` is misspelled. Use the exact region spelling shown by Archil; the default in `.env.example` is `aws-us-east-1`.
- Disks and sandboxes are regional. The region used for `elves init` must be the same region used by `run`, `watch`, `jobs`, `report`, and `cleanup`.
- A shell-exported `ARCHIL_REGION` overrides the value in `.env`.

### Fix

Use one consistent region everywhere:

```bash
unset ARCHIL_REGION
uv run elves init
uv run elves jobs
```

If the existing workshop disk is deliberately in another region, set `ARCHIL_REGION` in `.env` to that region and keep the matching `ELVES_DISK_ID`. If you change to a different region on purpose, run `uv run elves init` there to create a new workshop disk; jobs and reports do not move between disks or regions.

## Sandbox creation fails with `name must be 1-63 lowercase letters`

### Symptom

Sandbox creation fails with a validation message such as:

```text
name must be 1-63 lowercase letters
```

### Cause

Archil sandbox names must be 1-63 characters long, use only lowercase letters, digits, and hyphens, and start and end with a letter or digit. Uppercase letters, underscores, spaces, and punctuation from a task or agent name are not valid literal sandbox-name characters.

### Fix

Use the current Elves orchestrator: its `sandbox_name()` helper already lowercases the generated `elves-<job>-<agent>` name, replaces invalid characters with hyphens, trims edge hyphens, and truncates it to 63 characters.

If you see this in a local patch or a custom script that creates its own sandboxes, normalize the name before calling `sandboxes.create`:

```text
lowercase it
replace every character outside a-z0-9- with -
trim leading and trailing hyphens
limit it to 63 characters
make sure the result is not empty
```

A stricter check is the regular expression `^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$`.

## A new repository is not visible yet in a second sandbox

### Symptoms

- Elf setup ends with `repo or CONTRACT.md not visible`.
- A clone from `/workshop/jobs/<job>/repo.git` says the repository or `CONTRACT.md` does not exist, even though Santa's sandbox just wrote it.
- The failure happens immediately after the PLAN phase and often disappears when retried.

### Cause

All sandboxes mount the same Archil disk, but visibility of a new object or mount update in another sandbox is not instantaneous. This is a small shared-disk propagation delay, not proof that the repository was never written.

### Fix

Wait and retry; do not create a second repository. The orchestrator already polls for `CONTRACT.md` in the shared bare repository for about 40 seconds before cloning it. If a run still hits this error:

1. Run the same `uv run elves run ...` command again.
2. Watch progress from another terminal with `uv run elves watch <job>`.
3. If it happens every time rather than rarely, verify that every command uses the same `ELVES_DISK_ID` and `ARCHIL_REGION`.

## Claude Code is not logged in

### Symptoms

- The run stops before creating sandboxes with `Claude Code is not logged in with a claude.ai account`.
- A brain log contains `Not logged in` or `Please run /login`.
- `claude auth status` does not report a logged-in `claude.ai` account.

### Cause

Real (non-mock) runs need the local Claude Code subscription login. Elves checks this before creating sandboxes so it does not spend Archil resources on a job whose brains cannot start.

### Fix

Log in interactively once:

```bash
claude
```

Use Claude Code's `/login` flow with your `claude.ai` account, then check:

```bash
claude auth status
```

Retry the Elves run after the status shows that you are logged in with `claude.ai`. To test the Archil orchestration without Claude quota, use `uv run elves run "<task>" --mock` instead.

## Claude is authenticated with a token or API key instead of `claude.ai`

### Symptom

The job refuses to start with a message like:

```text
Claude Code is not logged in with a claude.ai account (auth method: api_key). Run `claude` once and log in. Elves never uses API keys or tokens.
```

The parenthesized method can also be another non-`claude.ai` method, or the message can appear when token variables are present.

### Cause

This refusal is intentional. Elves is designed around the local Claude Code subscription login and never forwards Anthropic credentials to agents or sandboxes. `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, and `CLAUDE_CODE_OAUTH_TOKEN` are stripped from brain process environments. Using those variables to authenticate would bypass that security boundary and can also consume a different account or quota than expected.

### Fix

1. Remove token-based overrides from the shell:

   ```bash
   unset ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_CODE_OAUTH_TOKEN
   ```

   Also remove them from shell startup files or secret-loader configuration if they are re-exported automatically.

2. Do not put Anthropic keys or tokens in Elves' `.env`; that file is only for Archil and Elves settings.
3. Start `claude` interactively and sign in through the `claude.ai` account flow. If Claude Code is currently configured for key or token authentication, sign out or switch authentication in Claude Code first, then sign in with `claude.ai`.
4. Confirm that `claude auth status` reports the `claude.ai` method before retrying.

If your environment only has API-key authentication, use `--mock` for pipeline tests; real Claude mode is deliberately unavailable.

## A brain finishes without calling any tools

### Symptoms

- A run summary or report shows `tool_calls: 0` for an elf or for Santa.
- The brain produced a plausible textual answer but no files changed, no commands ran, and the job later failed or was retried.
- The result sometimes disappears on the next run.

### Cause

This is usually a startup race: Claude Code can answer before the `elves` MCP server has finished connecting, so the model does not yet see the `mcp__elves__*` tools. It was observed on early runs and is transient in most cases.

### Fix

No manual intervention is needed for a single occurrence. Elves sets `retry_on_zero_tools=True`, so a Claude brain that called no tools is retried once automatically. Check the `retries` field in the report: `retries: 1` followed by success means the built-in recovery worked.

If the retry also calls no tools:

1. Verify that the bridge command itself is installed and loadable with `uv run elves bridge --help` (this only prints help; do not run a bridge manually without a real job and sandbox id).
2. Retry the job once.
3. Inspect the failed job's report for MCP or Claude startup errors.
4. Use `--mock` to determine whether the Archil side of the pipeline is healthy while the local Claude/MCP setup is investigated.

## `expose_port` returns a bare hostname

### Symptoms

- An exposed address looks like `3000-<sandbox>.prod-aws-us-east-1-green.archil.app` rather than a complete URL.
- A browser or `curl` reports that the URL is missing a scheme when the hostname is used directly.

### Cause

Archil's `Sandbox.expose_port(port)` returns only a hostname, not `http://` or `https://`.

### Fix

Use HTTPS:

```text
https://<hostname>
```

Elves already does this in `expose_port_url()`. If you use the Archil SDK directly, prepend `https://` unless the returned value already has a scheme. Do not use plain `http://` for the exposed demo URL.

## Sandboxes disappear or linger because of TTLs

### Symptoms

- The demo app URL stops working after the keep-alive period.
- A job is still listed by `uv run elves jobs` even though its sandboxes are gone.
- After an interrupted run, the Archil dashboard or `elves cleanup` shows leftover sandboxes.

### Causes

- TTLs are deliberate. Elf sandboxes are created with a 30-minute maximum TTL and `on_timeout="delete"`.
- Santa's sandbox has a TTL large enough for the run, and once the app is live Elves shortens its remaining lifetime to the requested `--keep-alive` minutes. With `--keep-alive 0`, Santa is deleted when the run ends.
- `elves jobs` reads job history from the persistent workshop disk. A job record is not a promise that its temporary sandbox or app is still running.
- Cleanup is best-effort. A power loss, kill, or network failure can leave a sandbox until its TTL or a manual cleanup catches it.

### Fix

- For a demo that should remain visible longer, start with a larger `--keep-alive <minutes>`.
- Remove leftovers from one job:

  ```bash
  uv run elves cleanup --job <job-id>
  ```

- Remove every sandbox labelled `app=elves` in the configured region:

  ```bash
  uv run elves cleanup
  ```

  Use the unqualified form carefully: it also cleans sandboxes belonging to other concurrent Elves jobs.

An exposed app is temporary demo hosting, not durable hosting. When its sandbox is deleted, the URL stops working even though the report and job objects remain on the disk.

## Report share links expire after 7 days

### Symptom

An old report link no longer opens, or Archil reports that the share URL expired.

### Cause

Reports are shared with `expires_in=604800` seconds, exactly seven days. Expiry affects the share link, not the underlying `report.html` object on the workshop disk.

### Fix

Create a fresh seven-day link without rerunning the job:

```bash
uv run elves report <job-id>
```

This rebuilds `jobs/<job>/result/report.html` from the task, plan, board, chat, logs, and summary still stored on the shared disk, uploads it again, and prints a new share URL.

## Santa hits the 600 second planning timeout

### Symptoms

- The job fails during the PLAN phase with `Santa took longer than 600s to plan`.
- Planning appears stuck for about ten minutes and then the job fails.

### Causes

- The task is too broad or underspecified for one small workshop plan.
- `--repo` points at a large repository, so the repository tree and planning context are large.
- Claude is slow or overloaded.
- The first plan can be invalid and cause one corrective retry. Each individual planning call has a 600 second timeout, so a retry can make the complete PLAN phase take longer than ten minutes.

### Fix

1. Retry once; transient Claude slowness is the most common cause.
2. Make the task smaller and more concrete: name the app type, core routes or pages, and the expected test behavior.
3. Use fewer elves for a small app.
4. Try a smaller repository or a fresh repository instead of a very large `--repo`.
5. Remember that `uv run elves run --timeout <seconds>` controls each elf brain timeout. It does **not** change Santa's fixed 600 second planning timeout.
6. Use `--mock` when you only need to verify Archil sandbox creation, integration, reporting, and cleanup; mock mode does not call Claude at all.

If the timeout persists for a small task, keep the failure report link and the exact task text; those are the most useful artifacts for debugging the planner prompt.
