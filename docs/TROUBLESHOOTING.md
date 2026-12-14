# Troubleshooting Elves

The most useful first distinction is where a failure happened:

- **before a job id is printed**: usually local configuration, Claude login, or the Archil client;
- **during a job**: inspect the live state with `uv run elves watch <job>`;
- **after a job**: inspect the stored state with `uv run elves jobs` and `uv run elves report <job>`.

The sections below list the concrete symptom first, then the usual cause and fix. Do not paste real API keys or report links into bug reports.

## Archil API key errors

### Symptoms

- `ARCHIL_API_KEY is not set. Add it to your .env file (see .env.example).`
- `ARCHIL_API_KEY looks like an Anthropic API key` or `... OpenAI API key` (Elves never prints secret values).
- `ARCHIL_API_KEY in .env contains whitespace, control characters, or surrounding quotes (value omitted).`
- `Archil error: ...` with an authentication, authorization, `401`, or `403` message.
- `uv run elves init` fails before creating or verifying the workshop disk.

### Causes

- `.env` does not exist in the directory from which you are running Elves, and `ARCHIL_API_KEY` is not exported in your shell.
- `ARCHIL_API_KEY` is missing, empty, misspelled, or still has a placeholder value (`key-...`, `your-archil-api-key`, `changeme`, etc.).
- An Anthropic (`sk-ant-...`) or OpenAI (`sk-...`) key was pasted into `ARCHIL_API_KEY=` instead of an Archil key, or surrounding quotes/whitespace/newlines were left in the value.
- A stale `ARCHIL_API_KEY` is exported in your shell (process environment variables override `.env`, so editing `.env` alone does not help in that shell).
- The key was revoked or belongs to another Archil account.

### Fix

1. Create `.env` once from the example and edit it locally:

   ```bash
   cp .env.example .env
   chmod 600 .env
   ```

2. Set a real `ARCHIL_API_KEY` in `.env` (or export it in your shell; `elves run` forwards resolved settings to bridges via a private temporary `0600` file). Do not commit `.env` and do not print the key in chat, logs, screenshots, or reports.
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
- `ARCHIL_REGION` is exported in your shell with a stale value that differs from `.env` (in which case the exported value wins for `elves run` and every child via `child.env`).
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

- Elf setup ends with `repo or CONTRACT.md not visible`. This wait exists only on the fresh-sandbox fallback. Forked elves inherit Santa's `/work` clone and never wait for the repository.
- A clone from `/workshop/repo.git` (which maps to `jobs/<job>/repo.git` on the shared disk) says the repository or `CONTRACT.md` does not exist, even though Santa's sandbox just wrote it.
- The failure happens immediately after the PLAN phase and often disappears when retried.

### Cause

All sandboxes mount the same Archil disk, but visibility of a new object or mount update in another sandbox is not instantaneous. Elves has not measured the cause (every sandbox mounts the disk in plain mode, which the SDK documents as exclusive, see [ARCHIL_NOTES.md](ARCHIL_NOTES.md)); it is not proof that the repository was never written.

### Fix

Wait and retry; do not create a second repository. The orchestrator already polls for `CONTRACT.md` in the shared bare repository for about 40 seconds before cloning it. If a run still hits this error:

1. Run the same `uv run elves run ...` command again.
2. Watch progress from another terminal with `uv run elves watch <job>`.
3. If it happens every time rather than rarely, verify that every command uses the same `ELVES_DISK_ID` and `ARCHIL_REGION`.

## `Fork spawn unavailable (...); falling back to fresh sandboxes.`

### Symptom

A yellow line appears after `>> Forking Santa into N elf sandbox(es) in parallel`, and the run continues with `>> Spawning N elf sandbox(es) in parallel`.

### Cause

Elves first tries to stop Santa's sandbox, fork it once per elf, and start it again. Any error in that path is caught: an Archil error, a fork that could not be started, or a failed git setup inside a fork. Elves then deletes the forks it made and creates fresh elf sandboxes instead. The job's `summary.json` records `spawn_mode: "create"`.

### Fix

Nothing is required: the fallback is the original, tested spawn path. If it happens on every run, note the error text in the yellow line and check `uv run elves ps --job <job-id>` for leftover forks after the job ends (the job's own cleanup and `uv run elves cleanup --job <job-id>` delete them by label).

## `live dashboard unavailable (...); the job continues without it`

### Cause

Starting `python3 -m http.server 8080` in Santa's sandbox, or exposing port 8080, failed. The dashboard is best effort and never fails a job.

### Fix

Follow the run with `uv run elves watch <job-id>` instead. The report link at the end still works. After a fork spawn, the dashboard server is restarted together with Santa; if the dashboard URL stops answering only after the spawn, use `elves watch` for the rest of that run.

## `No git bundle found for job ...` from `elves pull`

### Cause

`export/repo.bundle` (previously `result/repo.bundle`) is written after integration, updated after QA repairs, and exported best-effort on failure when commits already exist in `/work`. These jobs have no bundle:
- jobs that failed or were cancelled before `CONTRACT.md` was committed (or where Santa's sandbox could not be reached);
- jobs from before `elves pull` existed. A yellow `Could not export git bundle` line during the run means the export itself failed.

### Fix

Pull a job that got past initial setup (or see the error output if it failed early). To see what an early failure did, use `uv run elves report <job-id>`: it lists commits and tool calls.

## Claude Code is not logged in

### Symptoms

- The run stops before creating sandboxes with `The job failed: Claude Code is not logged in with a claude.ai account. ...`.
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

The job refuses to start, before any sandbox is created, with:

```text
The job failed: Claude Code is not logged in with a claude.ai account (auth method: api_key). Run `claude` once and log in. Elves never uses API keys or tokens. Hint: Run `claude`, log in with a claude.ai account, then try again.
```

The parenthesized method can also be another non-`claude.ai` method. It is omitted when Claude Code reports no login at all.

### Cause

This refusal is intentional. Elves is designed around the local Claude Code subscription login and never forwards Anthropic credentials to agents or sandboxes. The check runs `claude auth status` with the same minimal allowlisted environment as the brains, so `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` are not visible to it or to any brain. The method shown is therefore Claude Code's **stored** login. Token variables in your shell neither cause this refusal nor fix it.

### Fix

1. Start `claude` interactively and sign in through the `claude.ai` account flow. If Claude Code is currently configured for key or token authentication, sign out or switch authentication in Claude Code first, then sign in with `claude.ai`.
2. Confirm that `claude auth status` reports `"authMethod": "claude.ai"` before retrying.
3. Do not put Anthropic keys or tokens in Elves' `.env`; that file is only for Archil and Elves settings. Unsetting `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `CLAUDE_CODE_OAUTH_TOKEN` in your shell is good hygiene, but Elves ignores them either way.

If your environment only has API-key authentication, use `--mock` for pipeline tests; real Claude mode is deliberately unavailable.

## Codex CLI is not installed or not logged in

### Symptoms

- Running `elves run ... --team claude:1,codex:1` (or `elves doctor`) reports `Codex CLI (codex) is not installed or not on PATH`, `Codex is not logged in`, or refuses API-key auth with `billing_risk`.

### Causes & Fix

- **`codex` binary missing:** Install Codex CLI (`npm install -g @openai/codex`) and sign in with a ChatGPT account, or omit `codex` from `--team`.
- **Not logged in / API-key auth:** Run `codex login` with your ChatGPT subscription (verify with `codex login status`). Elves rejects metered `OPENAI_API_KEY` / API-key billing auth (`filter_env` strips `OPENAI_*`).

## Invalid `--repo` URL

### Symptoms

- `elves run ... --repo <value>` exits 1 before creating any sandbox with `Invalid --repo URL ...: use a git URL such as https://github.com/owner/repo.git or git@github.com:owner/repo.git.` or `--repo URL must not start with '-'`.

### Causes & Fix

- `validate_repo_url()` accepts only `https://`, `http://`, `ssh://`, or `git://` URLs with both a hostname and a repository path, or SCP-style git remotes (`git@github.com:owner/repo.git`).
- Bare strings (`not-a-url`), hostless URLs (`https://`), local `file://` or `ftp://` URLs, `ext::` helper transports, whitespace, control characters, and leading `-` flags are rejected. Pass a valid remote git URL or omit `--repo` to start a fresh repository.

## A brain finishes without calling any tools

### Symptoms

- The job fails with `elves failed: elf-N: ...`, and the elf is missing from the report's "What each agent did" section. An agent with no tool calls and no commits is left out of that section.
- The brain produced a plausible textual answer but no files changed and no commands ran.
- The problem sometimes disappears on the next run.

The per-elf counters live only in `jobs/<job>/result/summary.json`, under `elf_results.<elf>.tool_calls` and `elf_results.<elf>.retries`. Neither the HTML nor the Markdown report shows them, and no CLI command prints that object. Santa's repair-brain counters are not stored at all.

### Causes

- **Startup race (transient):** Claude Code can answer before the `elves` MCP server has finished connecting, so the model does not yet see the `mcp__elves__*` tools. This was observed on early runs.
- **The bridge failed to start:** verify that the executable the MCP config starts (`bridge_command()`) is present next to your virtualenv Python (for example `.venv/bin/elves`) or on `PATH`, and check `elves doctor --offline` for local auth or binary issues.

### Fix

No manual intervention is needed for a single occurrence. Elves sets `retry_on_zero_tools=True`, so a Claude brain that called no tools is retried once automatically, with a fresh full timeout. In `summary.json`, `retries: 1` together with `ok: true` means the built-in recovery worked.

If the retry also calls no tools:

1. Check `uv run elves doctor --offline` (or verify `ARCHIL_API_KEY` / `ARCHIL_REGION` in `.env` or your shell).
2. Verify that the executable the MCP config starts is present and loadable: `.venv/bin/elves bridge --help` (this only prints help; do not run a bridge manually without a real job and sandbox id).
3. Retry the job once.
4. Check the failed job's report: its Error section contains the last few lines of the brain's output. Claude stream events are logged with `kind="stream"` and are not shown in reports.
5. Use `--mock` to check whether the Archil side of the pipeline is healthy while you investigate the local Claude/MCP setup.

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

- TTLs are deliberate. Elf sandboxes start with `elf_ttl_seconds(brain_timeout)` = `max(1800, 2 * brain_timeout + 600)` seconds and `on_timeout="delete"`.
- Santa's sandbox starts with `santa_ttl_seconds(brain_timeout, keep_alive)` (covering planning, two elf brain windows, install/tests, up to two repair rounds, slack, plus `keep_alive * 60` seconds). Once the app answers, Elves calls `set_timeout(keep_alive * 60)` best-effort; a failure only prints a warning. With `--keep-alive 0`, Santa is deleted when the run ends.
- A `depends_on` plan runs several waves on the same elf sandboxes, and a wave with more elves than `ELVES_MAX_BRAINS` runs its brains in batches. Before each wave, Elves raises (never lowers) the TTL of every elf sandbox, also those that sit the wave out, and Santa's to cover it, best-effort.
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

  Use the unqualified form carefully: it also deletes sandboxes belonging to other concurrent Elves jobs, including kept-alive Santa sandboxes, so any live demo app stops working.

- Each run's own `finally` block already deletes the job's labelled sandboxes and lists any it could not delete under `remaining_sandboxes` in `jobs/<job>/result/summary.json` (and in an orange warning in the terminal).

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

- The job fails during the PLAN phase with `Job failed: PlanningError: Santa could not produce a valid plan: Santa took longer than 600s to plan`.
- Planning appears stuck for about **twenty** minutes and then the job fails.

### Causes

- The task is too broad or underspecified for one small workshop plan.
- `--repo` points at a large repository, so the repository tree and planning context are large.
- Claude is slow or overloaded.
- A planning timeout counts as a failed attempt, exactly like an invalid plan. Santa gets one corrective retry with another 600-second timeout, so two slow answers fail the job after about 2 x 600 seconds. A timeout in one attempt plus an invalid plan in the other also fails the job.

### Fix

1. Retry once; transient Claude slowness is the most common cause.
2. Make the task smaller and more concrete: name the app type, core routes or pages, and the expected test behavior.
3. Use fewer elves for a small app.
4. Try a smaller repository or a fresh repository instead of a very large `--repo`.
5. Remember that `uv run elves run --timeout <seconds>` controls each elf brain timeout. It does **not** change Santa's fixed 600-second timeouts for planning or for repair rounds.
6. Use `--mock` when you only need to verify Archil sandbox creation, integration, reporting, and cleanup; mock mode does not call Claude at all.

If the timeout persists for a small task, keep the failure report link and the exact task text; those are the most useful artifacts for debugging the planner prompt.
