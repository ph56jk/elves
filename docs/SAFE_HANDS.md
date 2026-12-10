# Safe hands: Claude Code with no local tools

`elves hands` is the smallest useful piece of Elves. There is no Santa, no plan and no team. You get one interactive Claude Code session whose only hands are one disposable Archil sandbox:

```bash
uv run elves hands
```

Claude Code starts in your terminal as usual, but with **every built-in tool removed**. It cannot run `Bash`, `Read`, `Edit`, `Write` or `WebFetch` on your laptop. Its only tools are the nine Elves MCP tools, and each of them runs inside the sandbox. You can let it install packages, run test suites, start servers and rewrite files without approving each step, because none of that happens on your machine. When you quit, Elves saves `/work` as a git bundle that you can import with `elves pull`, then deletes the sandbox.

## Why

A coding agent is useful only if it can execute: install, build, test, run the app. Today that gives you two choices:

- **Approve every command.** This is safe, but slow, and after the fiftieth `npm test` you stop reading the prompts.
- **Auto-approve everything** (`--dangerously-skip-permissions`). This is fast, but agent-written code, `postinstall` scripts and anything a prompt injection talks the model into then run as you, next to your SSH keys, browser profile and other repositories.

Safe hands removes the trade-off: **there is nothing local left to approve.** The model's tools are pre-approved (`--allowedTools "mcp__elves__*"`), and the worst they can damage is a throwaway sandbox with a time limit.

## Quick start

You need the same setup as the rest of Elves: `uv sync`, an `ARCHIL_API_KEY` in `.env`, `uv run elves init`, and Claude Code logged in with a `claude.ai` subscription (`claude auth status` reports `"authMethod": "claude.ai"`). Like the rest of Elves, it targets macOS and Linux; Windows is untested.

```bash
uv run elves hands                                          # empty repo in /work, start typing
uv run elves hands "Build a tiny wish-list API with tests" --port 3000
uv run elves hands --repo https://github.com/you/project.git "Fix the failing tests"
uv run elves hands --print-config > hands.json              # for another MCP client
```

Example output (produced with the offline test fakes; the ids, paths, times and URL are placeholders):

```text
>> Safe hands: job 20261210-1435Z-hands
>> Sandbox sbx-1: node:24-bookworm, 2 vCPU, 4 GiB, labels app=elves job=20261210-1435Z-hands agent=hands; Archil deletes it after 120 min at the latest.
>> /work: fresh git repository (branch main)
>> Port 3000 is public at https://3000-sbx-1.sandbox.example
>> Watch its tool calls from another terminal: uv run elves watch 20261210-1435Z-hands
>> Starting Claude Code with no local tools; its only hands are the Elves MCP tools in that sandbox:
   claude 'Build a tiny wish-list API with tests' --tools '' --mcp-config /tmp/elves-hands-wqrbz05k/mcp-hands.json --strict-mcp-config --allowedTools 'mcp__elves__*' --append-system-prompt '<safe-hands brief>'

   ... your Claude Code session ...

>> Saved /work as branch hands-snapshot at 0123456 in a git bundle; import it without running agent code: uv run elves pull 20261210-1435Z-hands
>> Deleted sandbox sbx-1 after 23m 41s (~$0.075 Archil compute estimate).
```

## How it works

```mermaid
flowchart LR
  subgraph LAPTOP["Your laptop"]
    HANDS["elves hands<br/>preflight, lifecycle, cleanup"]
    CLAUDE["claude (interactive)<br/>--tools '' --strict-mcp-config<br/>--allowedTools mcp__elves__*"]
    BRIDGE["elves bridge<br/>MCP stdio, agent=hands"]
  end

  subgraph ARCHIL["Archil"]
    BOX["One hands sandbox<br/>/work checkout, TTL, labels"]
    DISK[("Workshop disk<br/>jobs/job-id: meta, board, logs, result/repo.bundle")]
    URL["Optional public URL<br/>--port"]
  end

  HANDS -->|create, set up /work, snapshot, delete| BOX
  HANDS -->|starts with an empty cwd and a filtered env| CLAUDE
  CLAUDE <-->|its only tools| BRIDGE
  BRIDGE -->|bash, read/write/edit, list, grep| BOX
  BRIDGE -->|chat, board, audit log| DISK
  BOX -->|mounts only jobs/job-id at /workshop| DISK
  BOX -->|expose_port| URL
```

1. **Preflight, before any sandbox exists.** Elves checks `ARCHIL_API_KEY`, `ARCHIL_REGION` and `ELVES_DISK_ID`, finds the `elves` executable that Claude will start as the bridge, and confirms that stdin and stdout are a terminal and that `claude` is logged in with `claude.ai`. Bad options (`--ttl 0`, `--port 70000`, a prompt that starts with `-`) are rejected here too.
2. **One sandbox.** `create_elf_sandbox()` creates it with the same defaults as every elf: `node:24-bookworm`, 2 vCPUs, 4096 MiB, `on_timeout="delete"`, a TTL of `--ttl` minutes (default `120`), and the labels `app=elves`, `job=<job>`, `agent=hands`, `mode=hands` and `run=<random token>`. It mounts only `jobs/<job>` at `/workshop`.
3. **`/work`.** Elves sets up a git identity and either clones `--repo` (inside the sandbox, so local SSH keys and credential helpers are not used; credentials in an HTTPS URL are removed from the stored `origin`) or creates a fresh repository with one empty commit on `main`.
4. **Claude Code.** Elves writes the bridge config and a private `child.env` (mode `0600`, holding the Archil settings the bridge needs) into a fresh `elves-hands-*` temporary directory, then starts `claude` from an empty subdirectory of it with a filtered environment (next section).
5. **Exit.** When Claude Code exits (`/exit`, Ctrl+D, or a crash), or when `elves hands` gets SIGTERM or SIGHUP, Elves:
   - commits `/work` to a `hands-snapshot` branch,
   - writes `git bundle create --all` to `/workshop/result/repo.bundle`, which the workshop disk stores as `jobs/<job>/result/repo.bundle`,
   - deletes the sandbox,
   - looks up any other sandbox carrying this run's label (for example one whose create call was interrupted) and deletes it too,
   - records the final status and cost estimate in `meta.json`,
   - removes the temporary directory.

## The exact Claude Code command

```text
claude [PROMPT] --tools "" --mcp-config <tmp>/mcp-hands.json --strict-mcp-config \
       --allowedTools "mcp__elves__*" --append-system-prompt <safe-hands brief> [--model MODEL]
```

| Part | Why |
|---|---|
| `--tools ""` | Removes every built-in tool, including `Bash`, `Read`, `Edit`, `Write`, `Glob`, `Grep`, `WebFetch` and `WebSearch`. These are the tools that would act on the laptop. |
| `--mcp-config <tmp>/mcp-hands.json` | Configures one MCP server, `elves`, which runs `elves bridge --job <job> --agent hands --sandbox <id> --cwd /work --env-file <tmp>/child.env --team hands`. |
| `--strict-mcp-config` | Ignores every other MCP server: user, project and plugin servers and connectors. |
| `--allowedTools "mcp__elves__*"` | Pre-approves the Elves tools, so there is no permission prompt for each `npm install`. Approving is safe here because the tools act only on the sandbox. |
| `--append-system-prompt` | Tells the model where it is: no local tools, `/work` in a Debian sandbox with Node 24, Python 3 and git, the public URL for `--port`, the TTL, and that `/work` is saved at exit. |
| Working directory | An empty private directory, so the `.claude/settings.json` hooks, `CLAUDE.md` and `.mcp.json` of whatever repository you ran the command from are never loaded. |
| Environment | The brain allowlist (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TERM`, `SHELL`, `TMPDIR`, `LC_*`, `XDG_*`, `ELVES_*`) plus terminal display variables (`COLORTERM`, `TERM_PROGRAM`, `TERM_PROGRAM_VERSION`, `NO_COLOR`, `FORCE_COLOR`), `CLAUDE_CONFIG_DIR`, and proxy and CA settings. Nothing else is passed (no `ARCHIL_*`, `ANTHROPIC_*`, `GITHUB_TOKEN` or `SSH_AUTH_SOCK`), and a secret-looking name is dropped even when it matches the allowlist (for example `ELVES_SECRET`). |

Elves never passes `-p`, `--bare` (which drops the `claude.ai` login) or `--dangerously-skip-permissions`. The full command line is printed before launch, with the long brief shortened to `<safe-hands brief>`.

## What the model can and cannot reach

| It can, inside the sandbox | It cannot |
|---|---|
| Run any shell command in `/work` (`bash`, up to 600 s per call, output bounded) | Run a command on your laptop |
| Read, write and edit files anywhere in the sandbox (`read_file` is capped at 5 MB) | Read or write a file on your laptop |
| Install packages, run tests, start servers in the background | See your environment variables, SSH keys, cloud credentials or Archil API key |
| Use the network from the sandbox | Use MCP servers or connectors you configured elsewhere |
| Write chat, board and audit entries to this job's folder on the workshop disk | Read other jobs: the sandbox mounts only `jobs/<job>` |

## Getting the code back

The bundle holds every ref in `/work`. `hands-snapshot` is your branch tip plus everything uncommitted (files listed in `.gitignore`, such as `node_modules`, are left out). The checked-out branch and the index inside the sandbox are not changed. `elves pull` clones the bundle with `git clone`, which runs no agent code:

```bash
uv run elves pull 20261210-1435Z-hands wishlist
cd wishlist
git log --oneline origin/hands-snapshot     # the state of /work when you quit
git switch -c mine origin/hands-snapshot    # take it over
```

Pass `--no-snapshot` to skip this step. With `--keep`, the snapshot is still saved, and the sandbox stays alive until its TTL.

## Other MCP clients: `--print-config`

```bash
uv run elves hands --print-config
```

Elves creates and prepares the sandbox in the same way, prints a standard `mcpServers` block on **stdout** (all other messages go to stderr, so `> hands.json` works), and then holds the sandbox:

```json
{
  "mcpServers": {
    "elves": {
      "command": "/path/to/elves/.venv/bin/elves",
      "args": ["bridge", "--job", "20261210-1435Z-hands", "--agent", "hands", "--sandbox", "<sandbox id>",
               "--cwd", "/work", "--env-file", "/path/to/elves/.env", "--team", "hands"]
    }
  }
}
```

- Paste it into Claude Desktop, Cursor, Windsurf or a project `.mcp.json`. VS Code's `mcp.json` calls the block `servers` instead of `mcpServers`.
- The JSON contains **no secret**. The bridge reads the Archil key from the absolute `--env-file` path. For that reason, `--print-config` refuses to start if that file does not hold the same `ARCHIL_API_KEY`, `ARCHIL_REGION` and `ELVES_DISK_ID` that the command itself used (for example, when the key exists only in your shell).
- The sandbox stays up until you press **Enter or Ctrl+C**. If stdin is not a terminal, it stays up until the TTL or SIGTERM. Then the snapshot is saved and the sandbox is deleted as usual. `--keep` returns at once instead and leaves the sandbox until its TTL; delete it sooner with `uv run elves cleanup --job <job>`.
- For Claude Code, save the JSON and run `claude --tools "" --strict-mcp-config --mcp-config hands.json --allowedTools "mcp__elves__*"`. Plain `elves hands` does this for you.
- **Other clients keep their own built-in tools.** Elves adds sandboxed hands, but it cannot remove a client's terminal or file tools. Turn those off in the client if the sandbox should be its only hands. Only the Claude Code session that `elves hands` starts is guaranteed to have no local tools.

## Lifecycle and cleanup

| What happens | Result |
|---|---|
| You quit Claude Code | Snapshot, delete, exit with Claude Code's own status |
| Ctrl+C inside Claude Code | Claude Code's own behaviour (interrupt the turn, or quit after a second press). `elves hands` ignores it while Claude runs. |
| Ctrl+C or SIGTERM while the sandbox is being set up, or SIGTERM or SIGHUP during the session | Claude Code is stopped, then the snapshot is saved (if `/work` is ready), the sandbox is deleted, and the command exits with `130` |
| A clone or setup step fails | The sandbox is deleted. The error names the step; URL credentials and tokens are redacted. |
| A second Ctrl+C during cleanup | Elves warns once, and quits on the next press. `uv run elves cleanup --job <job>` finishes the job. |
| The sandbox cannot be deleted | Elves names it and the cleanup command, and exits with `1` |
| Power loss or `kill -9` | Archil deletes the sandbox when its TTL ends (`--ttl`, default 120 minutes) |

A session is a normal Elves job on the workshop disk with `mode=hands`:

- `uv run elves jobs` lists it.
- `uv run elves watch <job>` shows the session's latest tool call live, with the sandbox id, board and cost estimate.
- `uv run elves ps --job <job>` lists its sandbox.
- `uv run elves disk <job>` shows its objects.

## Security model

What `elves hands` guarantees:

- **No local tools.** The model's tool list is the nine Elves tools and nothing else (`--tools ""`, `--strict-mcp-config`, `--allowedTools "mcp__elves__*"`). Each tool runs through `Sandbox.exec`, `Sandbox.files`, or the disk object API. These are the same tool flags that `elves doctor` verifies live (`0` local tool calls) for elf brains.
- **No secrets for the model.** `claude` gets the filtered environment above. The Archil key is only in the mode-`0600` `child.env` inside a mode-`0700` temporary directory, which only the bridge reads and which is removed at exit. The printed config holds no secret.
- **No project configuration from your current directory.** Claude starts from an empty directory, so hooks, MCP servers and instructions in the repository you happen to be in are not loaded.
- **Bounded lifetime.** The sandbox has labels, a TTL and `on_timeout="delete"`. It is deleted at exit and reconciled by its run label, and `elves cleanup --job <job>` is the manual fallback.
- **Per-job isolation.** The sandbox mounts only `jobs/<job>` of the workshop disk.

What it does not cover. Be precise about these when you demo it:

- **You are still you.** Lines you type in Claude Code's `!` bash mode, and files you attach with `@`, are your own actions on your laptop. They are not tools the model can call.
- **Trusted local programs.** Claude Code itself, the `elves bridge` process, and your user-level Claude Code settings (for example hooks in `~/.claude/settings.json`, which you wrote) run on the laptop as before.
- **The sandbox is not a vault.** It has outbound network access, and a prompt injection in a cloned repository or a fetched page can steer the model. The blast radius is the sandbox, this job's folder on the disk, and the `--port` URL. Do not paste secrets into the session or the repository.
- **Public URLs.** `--port` makes that port public over HTTPS while the sandbox lives.
- **Other MCP clients** keep whatever built-in tools they have (see `--print-config` above).

See also the project-wide [security model](SECURITY.md).

## Options

| Option | Default | Meaning |
|---|---|---|
| `PROMPT` | none | First message for the Claude Code session |
| `--print-config` | off | Print the MCP config for another client and hold the sandbox |
| `--repo URL` | a fresh repository | Clone this URL into `/work` inside the sandbox |
| `--port PORT` | none | Expose this sandbox port as a public HTTPS URL |
| `--ttl MINUTES` | `120` | Archil deletes the sandbox after this long in any case (`1`-`1440`) |
| `--model MODEL` | Claude Code's default | Model for the session |
| `--keep` | off | Leave the sandbox running at exit until its TTL |
| `--no-snapshot` | off | Do not save `/work` as a git bundle at exit |
| `--env-file PATH` | `.env` | Configuration file |

The [CLI reference](CLI.md) has the full text.

## Troubleshooting

| Message | Fix |
|---|---|
| `` `elves hands` starts Claude Code interactively and needs a terminal `` | Run it in a terminal, or use `--print-config` |
| `Claude Code is not logged in with a claude.ai account` | Run `claude`, then `/login` with your subscription. `ANTHROPIC_*` keys are ignored on purpose. |
| `... is set in your shell but missing from (or different in) .../.env` | `--print-config` only: copy the value into that file, or `unset` it |
| `Could not clone ...` | Use an HTTPS URL that the sandbox can read. Your local SSH agent and credential helpers are not available there. |
| `Could not delete sandbox(es) ...` | `uv run elves cleanup --job <job>`. Archil also deletes it at its TTL. |
| A tool call fails after a long session | The TTL ended and Archil deleted the sandbox. Start a new session with a larger `--ttl`. |
| Claude Code asks whether to trust the folder | Each session starts in a new, empty temporary folder, so Claude Code may ask. Nothing in it can run; accept it. |

## Tests

`tests/test_hands.py` runs offline with in-memory fakes for the Archil client, sandbox and disk, and with a stand-in for the `claude` process that inspects what it would receive while the sandbox is live. The tests cover:

- the exact flags and environment;
- the labels, TTL and mount;
- the bridge config, and that `elves bridge` accepts it;
- secret redaction;
- `--print-config` (pure JSON on stdout, holding and releasing the sandbox, the `.env` check);
- `--keep`, `--port`, `--no-snapshot`;
- cleanup after Ctrl+C, setup failures, snapshot failures, failed deletes, and an interrupted create;
- exit codes;
- how a session appears in `elves jobs` and `elves watch`.

The setup and snapshot shell scripts also run against real local `git` (in a scratch `HOME`). These tests check that the bundle clones, that uncommitted work lands on `hands-snapshot`, and that the checked-out branch is untouched. There is no live Archil test for `elves hands` yet. The sandbox, bridge and cleanup calls it uses are the same ones exercised live by `tests/test_live_mock.py` and `elves doctor`.
