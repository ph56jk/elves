# Brains: current status and CLI reconnaissance

## Current status (read this first)

| Brain | Status in Elves | How it runs | Verified by live `elves doctor` |
|---|---|---|---|
| `claude` | **enabled**, `isolated`; the default for Santa and every elf | `claude -p --tools "" --strict-mcp-config --allowedTools "mcp__elves__*"`; `claude.ai` subscription login only | `0` local tool calls, `1` MCP call; the probe file was written in the sandbox, not on the laptop |
| `codex` | **enabled**, `isolated` (no `--allow-contained` needed; multi-brain teams e.g. `--team claude:2,codex:1`) | `codex exec` with `-c model_catalog_json=...` (stripping built-in `apply_patch_tool_type`, `shell_type`, searches, and experimental tools), 10 `--disable` flags, `--ignore-user-config --ignore-rules -s read-only -C <empty dir>`; ChatGPT login | `0` local tool calls, `2` MCP calls; the probe file was written in the sandbox, not on the laptop |
| `devin`, `pi`, `agy`, `opencode`, `hermes` | **not enabled** | `devin` and `pi` have adapter code in `elves/brains/`, but policy disables them | no live inference run |

Further notes:
- **Santa:** planning and repair always use `claude` (`--santa` accepts no other value).
- **Codex:** runs with a stripped ephemeral `model_catalog_json` (generated from `codex debug models` via `load_isolated_model_catalog()` and removed on exit) so built-in `apply_patch` is absent from the model-visible schema. Historical live runs recorded before `model_catalog_json` isolation (`Phase 5 #2–#10`) ran Codex as `contained`; the measured host-file check was that each empty `-C` working directory stayed empty (`contained_dir_clean=true`). `elves/orchestrator.py` retains the empty-dir check and Contained Mode report banner for any future contained adapter (`requires_allow_contained=True`).
- **Details:** the policy table and the doctor results are at the end of this file ([Multi-Brain Enablement Policy](#multi-brain-enablement-policy)).

Everything from here to that section is the **reconnaissance written before implementation**. Read it as background. Some of its open questions were answered later, for example the `authMethod` label in the [host re-verification addendum](#host-re-verification-addendum-clean_claude_env--codex-features-list).

## Reconnaissance (before implementation)

This document is a read-only reconnaissance of the seven agent CLIs installed on the hackathon machine. It is based only on `--version`, `--help`, subcommand `--help`, and non-secret auth/quota status commands. No model inference turn was run, no paid API was called intentionally, no MCP server configuration was changed, and no secret value was inspected or copied. Home-directory paths are written as `$HOME`.

Versions and auth state are point-in-time observations, not durable guarantees. The `Candidate Status` values are mechanical readiness assessments only; the next implementation step still needs live, low-cost `elves doctor` probes to verify actual MCP tool exposure, event schemas, failures, and billing behavior.

| CLI | Version | Headless Cmd | MCP Loading (Isolated Per-Run) | Disable Local Tools | Output / Tool-Call Events | Auth & Billing State | Candidate Status |
|---|---|---|---|---|---|---|---|
| `claude` | 2.1.341 (Claude Code) | `claude -p/--print`; `--model`; `--effort`; `--json-schema` | Yes: `--mcp-config <json-or-file>` plus `--strict-mcp-config` | Yes: `--tools ""` disables built-ins; `--restricted` is a weaker alternative | `--output-format text\|json\|stream-json`; stream-json is realtime | Logged in, first-party OAuth (`authMethod` reported as `oauth_token`); no API-key auth indicated, but plan/quota not shown | `isolated` |
| `codex` | codex-cli 0.175.0 | `codex exec`; `-m/--model`; `-c model_reasoning_effort=...`; `--output-schema` | Not cleanly proven: persistent `codex mcp add`; generic `-c` overrides, profiles, and `CODEX_HOME` exist but auth also uses `CODEX_HOME` | No: shell execution remains; only `-s/--sandbox read-only` and approval policy contain it | `codex exec --json` emits events as JSONL; schema not documented in help | Logged in using ChatGPT; subscription-style login rather than an API key, subject to ChatGPT/Codex limits | `contained` |
| `devin` | devin 3000.17.16 | `devin -p/--print`; `--prompt-file`; `--model` | Partially: `devin mcp add` supports local/project/user scopes; unique project directories can isolate config, but no verified per-run MCP config flag | No strict switch: `--sandbox` covers exec-tool processes only; file/agent tools are not disabled | No machine-readable event-stream flag found; `--verbosity 0..3`, `--export` | Logged in via Devin on a Max plan; MCP allowed by team settings. Real usage is metered by the Devin account/plan | `contained`; `billing-check-needed` |
| `agy` | 1.5.27 | `agy -p/--print` or `--prompt`; `--model`; `--effort`; `--json-schema`; `--print-timeout` | Not proven: `agy mcp add` is persistent and no scope/path is documented; session-only `--settings` exists but its MCP schema is unverified | No strict switch: `--sandbox` has terminal restrictions, but there is no tool allowlist/disable flag | `--output-format text\|json\|stream-json`; `--input-format text\|stream-json` | Active account quota for Gemini and Claude/GPT model groups; output mentions possible paid AI credits after quota exhaustion | `contained`; `billing-check-needed` |
| `opencode` | opencode v2.5.1 | `opencode run`; `--model provider/model#variant`; `--session`; `--worktree` | Project-scoped by default via `opencode mcp add`; `--global` writes global config. Unique project directories may isolate concurrent runs; no explicit per-run config flag | No tool-disable flags in help; `--auto` only auto-approves permissions, `--worktree` is not a security sandbox | `opencode run --format default\|json`; exact event schema not documented | `OpenCode Personal` credential stored; whether this is included quota, subscription, or paid credit usage is unclear | `contained`; `billing-check-needed` |
| `pi` | 1.8.0 | `pi -p/--print`; `--model`; `--thinking`; `--mode text\|json\|rpc` | Strong mechanics: project `.pi/mcp.json` with `pi mcp add -l`, global `$HOME/.pi/agent/mcp.json`, and `--agent-dir`/`PI_CODING_AGENT_DIR`; auth coupling needs care | Best mechanism after Claude: `--no-builtin-tools`, `--no-extensions`, and `--tools 'mcp__elves__*'`; `--no-mcp` is the inverse kill switch | `--mode json` or `--mode rpc`; exact event schema not documented in help | `anthropic` provider is `ready` with `authType: api_key`; several OAuth/subscription providers are not configured | `billing-check-needed` (mechanically close to `isolated` if billing/auth is approved) |
| `hermes` | Hermes Agent v0.21.1 (2026.9.7) | `hermes -z/--oneshot` or `hermes chat -q ... --oneshot`; `--model`; `--provider`; `--reasoning` | Not per-run: `hermes mcp add` writes persistent config. Profiles exist, but `profile use` is sticky/global rather than an invocation-scoped config override | No verified strict switch: `-t/--toolsets` enables named toolsets, but empty/negative semantics are not documented; `tools disable` is persistent | Final-text one-shot output; `--usage-file` writes JSON usage/cost/token/api-call totals. No tool-event stream found | Nous Portal login present; model is not set. No direct vendor API keys are set, and the account currently has no usable paid tool-gateway credits | `contained`; `billing-check-needed` |

## Cross-cutting interpretation

### Isolation categories

- `isolated`: the CLI has invocation-scoped MCP configuration and a credible way to expose only MCP tools while disabling built-in local file/shell tools.
- `contained`: the CLI can run headless and load MCP, but local built-in tools cannot be disabled cleanly. It can only be constrained by a read-only sandbox, permissions, an empty/per-job working directory, or a worktree. These candidates must require an explicit `--allow-contained` implementation guard.
- `billing-check-needed`: local auth state either is an API key, can fall back to paid credits, or does not prove that inference is included in a subscription. The maintainer must ask the user before spending money through that CLI.

Only `claude` is currently classified as mechanically `isolated` without a billing blocker. `pi` has the strongest isolation flags after `claude`, but its currently ready provider is explicitly API-key based, so it must remain blocked until the user approves that billing risk or configures a subscription/OAuth provider.

### Event and rate-limit verification gap

Help output establishes which CLIs can emit JSON or JSONL, but it does not establish their concrete event schemas. Before implementation, `elves doctor` should run a deliberately tiny prompt for each approved CLI and verify:

1. which event type represents an MCP tool invocation;
2. how to count successful and failed `mcp__elves__*` calls;
3. how final-result events are distinguished from intermediate messages;
4. how provider rate limits, quota exhaustion, authentication failure, and billing failure appear in machine-readable output and exit codes.

Until then, statements about output formats below mean only that the flag exists in help output, not that the schema is already understood.

## `claude`

### Verified invocation and output

- Version: `2.1.341 (Claude Code)`.
- Headless mode: `claude -p/--print [prompt]`; help explicitly says interactive mode is the default and `-p/--print` is for non-interactive output.
- Model selection: `--model <model>`.
- Effort selection: `--effort <level>` with `low`, `medium`, `high`, `xhigh`, or `max`.
- Structured final output: `--json-schema <schema>` with `--print`.
- Output formats with `--print`: `--output-format text`, `json`, or `stream-json`.
- Streaming input is also available as `--input-format stream-json` when combined with print mode.
- `--include-partial-messages` and `--include-hook-events` only apply to stream-json output.
- `--max-budget-usd <amount>` exists for API calls with `--print`, but that does not remove the need to distinguish subscription auth from API-key billing.

### MCP loading

The important per-run mechanism is directly invocation-scoped:

```text
claude --mcp-config <json-file-or-json-string> --strict-mcp-config ...
```

- `--mcp-config <configs...>` accepts JSON files or JSON strings.
- `--strict-mcp-config` ignores all other MCP configurations.
- Because the configuration can be a temporary per-job file or an inline JSON string, concurrent jobs do not need to mutate or share user-level MCP state.
- Persistent commands such as `claude mcp add ...` also exist with `local`, `user`, and `project` scopes, but they are unnecessary for Elves and should not be used for per-job setup.

A stdio MCP server entry should therefore be supplied only through the per-run `--mcp-config` payload. Live doctoring must confirm the exact server object schema and the exposed tool prefix, expected to be `mcp__elves__*`.

### Local-tool isolation

- `--tools ""` is documented as making no built-in tools available; `default` or names such as `Bash,Edit,Read` select built-ins instead.
- `--allowedTools` and `--disallowedTools` accept comma- or space-separated tool patterns.
- `--restricted` removes command/code-running built-ins unless explicitly re-enabled, confines file tools to working directories, and ignores user/project/local settings. It is useful defense-in-depth, but it is weaker than `--tools ""` because ordinary file tools can remain.
- `--permission-prompts none` causes anything that would prompt in print mode to be denied automatically, subject to the selected permission mode.
- `--dangerously-skip-permissions` bypasses permission checks and should not be needed merely to permit MCP tools if an exact allowlist can be configured; this requires live verification.

### Auth and billing state

`claude auth status` reported:

- `loggedIn: true`
- `authMethod: oauth_token`
- `apiProvider: firstParty`
- config directory `$HOME/.claude`
- projects directory `$HOME/.claude/projects`
- `loginExpiresAt: null`

This is first-party OAuth rather than an API key. The exact `oauth_token` label is not the older `claude.ai` label described elsewhere in this repository, so the implementation preflight must accept the real current output or verify it empirically rather than hard-coding only one historical string. Plan type and remaining quota are not shown by this command.

### Environment handling

Allowlist only operational variables needed to execute the CLI and read its existing login, typically `PATH`, `HOME`, locale variables, and any terminal variables required by the harness. The auth data is under `$HOME/.claude`.

Never pass Anthropic or cloud-provider secrets into the brain process merely because they exist in the parent environment. At minimum strip names matching `ANTHROPIC_*` (including API, auth, and OAuth token forms), Claude-specific token variables, and cloud credentials used by Bedrock/Vertex-style providers unless the user has explicitly approved that provider.

## `codex`

### Verified invocation and output

- Version: `codex-cli 0.175.0`.
- Headless mode: `codex exec [OPTIONS] [PROMPT]`; if the prompt is omitted or is `-`, instructions are read from stdin.
- Model selection: `-m/--model <MODEL>`.
- Reasoning effort has no dedicated flag in the displayed help, but `--remote` help explicitly mentions `-c model_reasoning_effort` as a configuration override.
- Structured final output: `--output-schema <FILE>`.
- Machine output: `codex exec --json` prints events to stdout as JSONL.
- `--output-last-message <FILE>` writes the last agent message to a file.
- `--ephemeral` avoids persisting session files.
- `--skip-git-repo-check` permits running outside a Git repository.

### MCP loading

Persistent configuration supports stdio directly:

```text
codex mcp add elves -- elves bridge
```

The `add` help confirms a stdio command after `--`, repeatable `--env KEY=VALUE`, HTTP URLs, and bearer-token environment-variable references for remote servers.

Per-run isolation is not cleanly established:

- `-c/--config <key=value>` accepts dotted configuration keys parsed as TOML values.
- `--profile <name>` layers `$CODEX_HOME/<name>.config.toml` over base user config.
- `--ignore-user-config` skips `$CODEX_HOME/config.toml` but explicitly still uses `CODEX_HOME` for auth.
- No dedicated `--mcp-config` or invocation-scoped MCP file flag is shown.

Consequently, a per-job `CODEX_HOME` might isolate MCP configuration but would also isolate login state. Copying auth material would be unacceptable secret handling. Until a supported invocation-scoped override is verified, concurrent `codex` brain processes risk sharing or clobbering user MCP configuration.

### Local-tool containment

- There is no verified way to disable the shell/tool surface entirely.
- `-s/--sandbox` supports `read-only`, `workspace-write`, and `danger-full-access` for model-generated shell commands.
- `-a/--ask-for-approval never` avoids interactive approval prompts.
- `--dangerously-bypass-approvals-and-sandbox` is explicitly dangerous and must not be used for Elves.
- `--cd <DIR>` can point the agent at a per-job empty or controlled directory, and `--worktree` can isolate Git writes, but neither is equivalent to disabling local file and shell tools.

This makes Codex a `contained` candidate only. `read-only` is about shell-command writes; it is not proof that local reads or every non-shell tool are blocked.

### Auth and billing state

`codex login status` reported `Logged in using ChatGPT`. That is subscription-style account auth rather than `OPENAI_API_KEY` pay-per-use auth, but use still consumes whatever Codex/ChatGPT plan limits apply. Live doctoring should detect quota/rate-limit errors rather than assuming unlimited use.

### Environment handling

`CODEX_HOME` is the important auth/config root. Allowlist `PATH`, `HOME`, locale variables, and `CODEX_HOME` only when intentionally using the existing login. Never pass `OPENAI_API_KEY`, `CODEX_ACCESS_TOKEN`, other `OPENAI_*` secrets, or remote bearer-token variables selected by `--remote-auth-token-env` unless the user explicitly approves that billing/auth path.

## `devin`

### Verified invocation and output

- Version: `devin 3000.17.16 (fd34b432f577)`.
- Headless mode: `devin -p/--print [<PROMPT>]`.
- A prompt can also follow `--` or be loaded with `--prompt-file <FILE>`.
- Model selection: `--model <MODEL>`.
- Permission modes: `normal`, `accept-edits`, `smart`, `dangerous`, `autonomous`.
- `--process-model` can be `daemon` or `in-process`.
- Output detail is controlled by `--verbosity` levels `0` through `3`.
- `--export [<PATH>]` exports a conversation.

No `--json`, stream-json, event JSONL, or JSON-schema flag appeared in top-level help. Tool-call counting therefore has no verified machine-readable interface from the ordinary CLI. The `acp` subcommand exists, but using an ACP server protocol is a different integration shape and was not probed as an inference-free CLI mode.

### MCP loading

`devin mcp add` supports stdio, SSE, and HTTP. For stdio, help gives:

```text
devin mcp add <NAME> -- <COMMAND> [ARGS...]
```

Thus the Elves shape would be:

```text
devin mcp add elves -- elves bridge
```

Configuration scopes are explicit:

- `local`: `.devin/mcp_config.local.json`
- `project`: `.devin/mcp_config.json`
- `user`: `$HOME/.config/devin/mcp_config.json`

The default is `local`. A unique per-agent working directory can therefore hold separate project/local MCP config, but this is still persistent mutation rather than a pure invocation-scoped MCP payload. Top-level `--config <PATH>` exists, yet help does not establish whether MCP server definitions are part of that file. Concurrent runs in one shared project directory can clobber one another or inherit unintended servers.

### Local-tool containment

- `--sandbox` is a research-preview process sandbox for the exec tool only.
- Nothing in help disables file read/write/edit/search tools or other local agent tools.
- Permission modes affect approval behavior; they are not a strict tool allowlist.
- `--process-model in-process` avoids the shared daemon for the invocation but does not itself sandbox tools.

This is a `contained` candidate at best and requires an explicit implementation escape hatch plus a tightly controlled working directory.

### Auth and billing state

`devin auth status` reported an active Devin login on a Max plan. Team settings said MCP servers are allowed without restrictions and sandbox use is optional. Personal account details are intentionally omitted here.

Although this is not raw API-key auth, Devin usage is commercial account usage and may consume plan allowance or metered entitlement. Treat it as `billing-check-needed` until the maintainer confirms acceptable cost.

### Environment handling

Relevant local state includes `$HOME/.local/share/devin/credentials.toml` and user configuration under `$HOME/.config/devin`. Allowlist `PATH`, `HOME`, locale variables, and the XDG variables needed to reach those locations. Never forward Devin/Codeium/API-token-like environment secrets or unrelated provider keys unless explicitly approved.

## `agy`

### Verified invocation and output

- Version: `1.5.27`.
- Headless mode: `agy -p`, `--print`, or `--prompt`.
- `--print-timeout` can bound a print run.
- Model selection: `--model`.
- Effort selection: `--effort` with `none`, `low`, `medium`, `high`, `xhigh`, or `max`.
- Agent execution modes: `accept-edits`, `auto`, and `plan`.
- Structured output: `--json-schema` accepts a schema string or schema-file path; for stream-json it applies to the final result.
- Output formats: `--output-format text`, `json`, or `stream-json`.
- Input formats: `--input-format text` or `stream-json`; stream-json input requires stream-json output.
- `--settings` accepts a session-only JSON object of `settings.json` keys, inline or as a file path, and says it is never saved.

### MCP loading

Persistent stdio configuration is documented:

```text
agy mcp add elves -- elves bridge
```

The command accepts repeatable `--env KEY=VALUE`, `--type stdio|http`, and HTTP headers. Help does not show a local/project/user scope, a config path, or a per-invocation MCP payload flag.

The session-only `--settings` mechanism is promising, but the help does not say which settings keys exist or whether MCP servers can be defined there. Treat per-job isolated MCP loading as unproven. Without it, concurrent jobs risk mutating shared persistent MCP config.

### Local-tool containment

- `--sandbox` is documented only as “Run in a sandbox with terminal restrictions enabled.”
- `--dangerously-skip-permissions` auto-approves tool permission requests; it does not disable tools.
- No `--tools`, `--disallowedTools`, or built-in-tool kill switch appears in help.

Therefore `agy` is at most `contained`. Whether its sandbox blocks writes, reads, network, or only terminal escape/control behavior is not established by the help text.

### Auth, quota, and billing state

`agy usage --json` succeeded and reported account quota groups. It showed separate quota groups for Gemini models and Claude/GPT models, with weekly and five-hour buckets. At probe time, the Claude/GPT five-hour bucket was exhausted. The explanatory text says that on supported paid plans AI credits can be used after a five-hour limit is hit.

That means `agy` is authenticated and subscription/quota-based, but paid-credit fallback may exist. It must be `billing-check-needed` before use.

### Environment handling

The help does not identify auth/config paths. Conservatively allowlist only `PATH`, `HOME`, locale variables, and any XDG paths empirically proven necessary. Strip provider secrets broadly: `ANTHROPIC_*`, `OPENAI_*`, `GEMINI_*`, `GOOGLE_*`, and any Agy-specific token/key variables present in the parent environment unless explicitly approved.

## `opencode`

### Verified invocation and output

- Version: `opencode v2.5.1`.
- Headless mode: `opencode run [flags] [<message...>]`.
- Model selection: `--model provider/model#variant`.
- `--session` can continue or create a named session; `--fork` forks before continuing.
- `--worktree[=name]` starts in a new Git worktree.
- `--file` attaches a file.
- `--format` supports `default` and `json`.
- `--auto` auto-approves permissions that are not explicitly denied.
- Global `--standalone` uses a private server rather than the background service; this reduces cross-run daemon coupling but is not tool sandboxing.
- Top-level usage accepts an optional directory argument, but the exact interaction with `run` working-directory selection needs live verification.

### MCP loading

`opencode mcp add` supports local and remote servers. The local shape is:

```text
opencode mcp add elves -- elves bridge
```

It accepts repeatable `--env key=value` for local servers, `--url` and `--header` for remote servers, and `--global` to write global config instead of project config. Because project config is the default, a unique per-job project directory can isolate MCP config without changing global state. There is no pure per-run MCP JSON/config flag in help.

### Local-tool containment

No tool allowlist, built-in-tool disable flag, or shell sandbox flag appears in the probed help. `--auto` affects approvals only, and `--worktree` isolates a Git checkout rather than preventing reads or arbitrary shell execution. `opencode` is therefore a `contained` candidate only.

### Auth and billing state

`opencode auth list` reported:

```text
OpenCode  Personal  stored
```

No secret was printed. The output does not establish whether this credential uses included subscription quota, account credits, or pay-per-use billing. The CLI ecosystem also knows an `OPENCODE_API_KEY`-style provider credential, so billing must be confirmed before use.

### Environment handling

Use a unique project directory for project config. Allowlist `PATH`, `HOME`, locale variables, and XDG variables needed for existing auth/config. Never pass `OPENCODE_API_KEY`, `OPENAI_*`, `ANTHROPIC_*`, `OPENROUTER_*`, or other provider keys inherited from the parent environment unless explicitly approved.

## `pi`

### Verified invocation and output

- Version: `1.8.0`.
- Headless mode: `pi -p/--print`.
- Model selection: `--model <pattern>` or `--provider <name> --model <pattern>`.
- Thinking level: `--thinking off|minimal|low|medium|high|xhigh|max`; a model can also use a `:thinking` shorthand.
- Output mode: `--mode text`, `json`, or `rpc`.
- Session behavior: `--no-session` makes a run ephemeral; `--session-dir` controls session storage/lookup.
- Config directory control: `--agent-dir <dir>` overrides `PI_CODING_AGENT_DIR`.
- `--offline` disables startup network operations and is equivalent to `PI_OFFLINE=1`; this does not disable model inference network use once a prompt is run.
- `--no-context-files`, `--no-skills`, `--no-prompt-templates`, and `--no-themes` reduce ambient prompt/config injection.

### MCP loading

`pi mcp` reads global `$HOME/.pi/agent/mcp.json` and, in trusted projects, project `.pi/mcp.json`. The persistent local-project shape is:

```text
pi mcp add elves -l -- elves bridge
```

Relevant add options include `--env`, `--cwd`, `--url`, headers, OAuth settings, and `--exposure codemode|deferred|direct|hidden`.

Per-job isolation mechanics are stronger than most CLIs:

- a unique per-job working directory can carry `.pi/mcp.json`;
- `--approve` trusts project-local files for that run, while `--no-approve` ignores them;
- `--agent-dir` or `PI_CODING_AGENT_DIR` can move global config/auth state.

The subtlety is auth coupling. If `--agent-dir` points at an empty per-job directory, global user MCP config is avoided but the existing auth file is also absent. Copying credentials into that directory would mean copying secrets and should not be done by default. A safer implementation may use the normal agent dir for auth, a unique trusted project dir for `.pi/mcp.json`, and strict tool filtering so only `mcp__elves__*` is exposed.

### Local-tool isolation

The help provides unusually direct controls:

- `--no-tools` / `-nt`: disable all tools by default, built-in and extension.
- `--no-builtin-tools` / `-nbt`: disable built-in tools while retaining extension/custom tools.
- `--tools` / `-t`: comma-separated allowlist of tool names or `*` patterns. Help says it keeps MCP tools unless an entry starts with `mcp__`.
- `--exclude-tools` / `-xt`: denylist applied to all tools, including MCP tools.
- `--no-extensions` / `-ne`: disable extension discovery and built-in extensions.
- `--no-mcp`: disable all MCP support.

The intended Elves shape to verify is conceptually:

```text
pi -p --no-extensions --no-builtin-tools --tools 'mcp__elves__*' ...
```

The examples explicitly show MCP server wildcard syntax such as `mcp__radius__*`, so `mcp__elves__*` is the right candidate pattern. Live doctoring still must prove that no built-in read/write/bash tools remain available in that combination.

### Auth and billing state

`pi auth check --json --no-refresh` requires an explicit provider or model. Probe results included:

- `anthropic`: `ready`, `authType: api_key`
- `openai-codex`: `not_ready`, credentials not configured
- `openai`: `not_ready`, credentials not configured
- `github-copilot`: `not_ready`, credentials not configured
- `opencode`: `not_ready`, credentials not configured
- `google`: `not_ready`, credentials not configured

The ready provider is therefore pay-per-use API-key auth. This is an explicit `billing-check-needed` blocker even though the isolation flags are excellent. Do not run inference through `pi` unless the user approves API billing or a subscription/OAuth provider is configured and verified.

### Environment handling

Relevant variables/directories:

- `PI_CODING_AGENT_DIR` or `--agent-dir` for config/auth/resources;
- `PI_CODING_AGENT_SESSION_DIR` or `--session-dir` for sessions;
- default auth file `$HOME/.pi/agent/auth.json`;
- `PI_OFFLINE=1` for startup network suppression;
- `PATH`, `HOME`, and locale variables.

Pi help lists many provider secrets. Never pass inherited `ANTHROPIC_*`, `OPENAI_*`, `AZURE_OPENAI_*`, `DEEPSEEK_*`, `NVIDIA_*`, `GEMINI_*`, `GROQ_*`, `CEREBRAS_*`, `XAI_*`, `FIREWORKS_*`, `TOGETHER_*`, `BASETEN_*`, `OPENROUTER_*`, `AI_GATEWAY_*`, `ZAI_*`, `MISTRAL_*`, `MINIMAX_*`, `MOONSHOT_*`, `OPENCODE_*`, `KIMI_*`, `META_*`, `CLOUDFLARE_*`, `QWEN_*`, `XIAOMI_*`, AWS, or other vendor credentials unless the user explicitly selects that provider and accepts the cost.

## `hermes`

### Verified invocation and output

- Version: `Hermes Agent v0.21.1 (2026.9.7)`, upstream `d7787f4f`.
- Top-level one-shot mode: `hermes -z/--oneshot <prompt>`.
- Chat one-shot mode: `hermes chat -q <query> --oneshot`; on non-TTY stdio one-shot behavior is implied.
- Model/provider selection: `--model` and `--provider`; reasoning levels include `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, and `ultra`.
- `--usage-file <PATH>` is one-shot-only and writes JSON containing estimated cost, token counts, model, and API-call count even if the run fails.
- `--max-turns` and `--run-budget` can bound tool loops and wall-clock time.
- `--ignore-user-config`, `--ignore-rules`, and `--safe-mode` reduce ambient configuration. `--safe-mode` also disables MCP servers, so it cannot be used when the Elves MCP bridge is required.

No stream-json/tool-event output mode was found. `--usage-file` gives aggregate API-call accounting, not a sequence of MCP tool invocations.

### MCP loading

`hermes mcp add` supports stdio:

```text
hermes mcp add elves --command elves --args bridge
```

`--args` must be the final option. The command also supports `--url`, `--auth oauth|header`, presets, connection timeout, and repeatable environment variables.

No invocation-scoped MCP config flag is shown. Profiles exist (`hermes profile create/use/...`), but `profile use` changes a sticky default profile rather than supplying a one-run config path. `--ignore-user-config` would avoid user config but then also prevents relying on that user config for the intended MCP server. Concurrent jobs therefore have a shared-config clobber risk.

### Local-tool containment

- `-t/--toolsets` enables comma-separated toolsets.
- `hermes tools disable` can disable built-in toolsets or MCP tools, but it changes persistent configuration.
- Help does not document empty-toolset semantics or an invocation-scoped way to expose only `elves:*` MCP tools.
- `--yolo` bypasses dangerous-command approvals and must not be used as a substitute for isolation.
- `--checkpoints` can help rollback destructive file operations, but it is not prevention.

Hermes is therefore only a `contained` candidate.

### Auth and billing state

`hermes status` reported:

- provider: Nous Portal;
- Nous Portal login present with refresh capability;
- default model not set;
- direct vendor API keys not set for OpenRouter, OpenAI, Gemini, Anthropic, and many others;
- no usable paid credits for the managed Nous tool gateway at probe time.

The exact inference billing relationship is not proven by help/status output. Because Nous Portal has a credits/billing surface and the default model is unset, Hermes is `billing-check-needed` and requires a live low-cost doctor run only after user approval.

### Environment handling

Relevant state is under `$HOME/.hermes`, including config, auth, checkpoints, and a `.env` file. Help explicitly warns that credentials in `.env` are still loaded even with `--ignore-user-config`. Allowlist `PATH`, `HOME`, locale variables, and necessary Hermes variables such as `HERMES_INFERENCE_MODEL` only when intentionally selected. Never pass inherited `OPENROUTER_*`, `OPENAI_*`, `ANTHROPIC_*`, `GEMINI_*`/`GOOGLE_*`, `XAI_*`, `DEEPSEEK_*`, `MINIMAX_*`, `KIMI_*`, or other provider/tool-gateway secrets unless explicitly approved.

## Recommended implementation order

1. **Doctor `claude` first.** It is the only currently clean mechanical `isolated` candidate: invocation-scoped MCP config plus `--tools ""` plus stream-json. Verify the modern `oauth_token` auth label and exact MCP wildcard permission syntax.
2. **Do not doctor `pi` with inference until billing is explicitly approved.** Its local auth is an Anthropic API key. If the user accepts that cost or configures a subscription/OAuth provider, it is the second-best isolation candidate.
3. **Treat `codex` as the first `contained` experiment.** Its ChatGPT login is subscription-style and `--json` is useful, but shell tools cannot be disabled; use read-only sandboxing, empty per-job directories, and require `--allow-contained`.
4. **Defer `devin`, `agy`, `opencode`, and `hermes` unless there is a specific need.** Each lacks strict local-tool disabling and has unresolved billing or concurrent-MCP isolation issues.

## Never-forward secret patterns

Regardless of CLI, child brain processes should receive a deliberately constructed environment, not a copy of the orchestrator environment. Strip at least these families unless the user has explicitly approved the exact provider and billing path:

- `ANTHROPIC_*`, Claude OAuth/API-token variables;
- `OPENAI_*`, `AZURE_OPENAI_*`, `CODEX_ACCESS_TOKEN`;
- `OPENROUTER_*`, `AI_GATEWAY_*`;
- `GEMINI_*`, `GOOGLE_*` application credentials;
- `DEEPSEEK_*`, `NVIDIA_*`, `GROQ_*`, `CEREBRAS_*`, `XAI_*`, `FIREWORKS_*`, `TOGETHER_*`, `BASETEN_*`;
- `ZAI_*`, `MISTRAL_*`, `MINIMAX_*`, `MOONSHOT_*`, `KIMI_*`, `META_*`;
- `OPENCODE_*`, `QWEN_*`, `XIAOMI_*`;
- AWS, Cloudflare, and other cloud-provider credential variables;
- any variable whose name ends in or contains `API_KEY`, `AUTH_TOKEN`, `ACCESS_TOKEN`, `SECRET`, or `PASSWORD`, unless explicitly required for the MCP bridge itself.

The Elves bridge should receive only the Archil/job variables it needs. Model-provider credentials should remain in the CLI's existing user auth store whenever possible rather than being copied into per-job files, command lines, logs, or the shared disk.

## Host re-verification addendum (`clean_claude_env` & `codex features list`)

Two additional read-only host checks refined the table above prior to live `elves doctor` implementation:

1. **`claude auth status` under `clean_claude_env()`**: Running `claude auth status` in the ambient parent shell reported `authMethod: "oauth_token"` only because an ambient auth variable was present in that shell. Running `claude auth status` under `elves.brain_runner.clean_claude_env()` reports `loggedIn: true`, `authMethod: "claude.ai"`, `apiProvider: "firstParty"`, and `subscriptionType: "max"` (so Elves' `authMethod == "claude.ai"` preflight guard continues to succeed reliably under the minimal allowlist).
2. **`codex features list` & invocation-scoped overrides**: `codex features list` exposes stable local-execution feature flags (`shell_tool`, `unified_exec`, `unified_exec_tty`, `shell_snapshot`, `apps`, `browser_use`, `computer_use`, `view_image`, `plugins`, `hooks`) that can be disabled per invocation via `--disable <feature>` (while keeping `code_mode_host` enabled so `codex_core::tools::router` can dispatch MCP tool calls). Combined with `--ignore-user-config` (which skips `$CODEX_HOME/config.toml` while retaining `$CODEX_HOME` ChatGPT auth), `--ignore-rules`, `-s read-only`, `-C <empty_dir>`, and inline `-c mcp_servers.elves.command=...` / `-c mcp_servers.elves.args=[...]`, Codex can be tested by `elves doctor` to determine empirically whether local file/shell tools are completely blocked (`isolated`) or merely restricted (`contained`).

## Multi-Brain Enablement Policy

Only **`claude`** and **`codex`** are enabled as Elves workshop brains (running on existing first-party subscriptions with zero API keys passed into child processes).

| Brain | Policy Status | Reason |
|---|---|---|
| `claude` | `enabled` | Existing subscription (`claude.ai` under `clean_claude_env`), strict `--tools ""` + `--strict-mcp-config`, verified `isolated` by live `elves doctor`. |
| `codex` | `enabled` (**`isolated`**; no `--allow-contained` needed) | Existing ChatGPT subscription, zero `OPENAI_*` env vars, fail-closed `codex debug models` catalog stripping (`apply_patch_tool_type=null`, `shell_type="disabled"`, search/experimental tools cleared) via `-c model_catalog_json=...` + 10 `--disable` local-execution flags + `--ignore-user-config --ignore-rules -s read-only -C <empty_dir>` and `mcp_servers.elves.default_tools_approval_mode="approve"`; verified **`isolated`** by live `elves doctor`. |
| `devin` | `not enabled` | `contained` only; commercial Max plan usage metered per account; no live inference run. |
| `pi` | `not enabled` | Ready provider uses Anthropic API-key billing (`authType: api_key`); no live inference run. |
| `agy` | `not enabled` | `contained` only and quota/paid-credit boundaries; no live inference run. |
| `opencode` | `not enabled` | `contained` only and unclear credit/subscription boundary; no live inference run. |
| `hermes` | `not enabled` | `contained` only, sticky global profile config, and gateway credit boundary; no live inference run. |

### Live `elves doctor` verification results

1. **`claude`** (`9.33s`): **`isolated`** (`ok: true`, `auth_method: "claude.ai"`, `billing_risk: false`, `env_clean: true`, `laptop_probe_created: false`, `sandbox_probe_created: true`, `mcp_tool_calls: 1` via `mcp__elves__bash`, `local_tool_calls: 0`).
2. **`codex`** (`16.67s`, `codex-cli 0.175.0`, current `model_catalog_json` isolation): **`isolated`** (`ok: true`, `auth_method: "chatgpt"`, `billing_risk: false`, `env_clean: true`, `laptop_probe_created: false`, `sandbox_probe_created: true`, `mcp_tool_calls: 2` via `mcp_servers.elves` `write_file` + `bash`, `local_tool_calls: 0`). Stripping `apply_patch_tool_type` / `shell_type` / `supports_search_tool` / `experimental_supported_tools` via `-c model_catalog_json=...` removes built-in `apply_patch` from the model's tool schema (`"No non-MCP local shell or file-write tool was available"`). Previously, before catalog stripping, live doctor (`16.11s`) observed `local_tool_calls: 1` (`file_change` blocked by `-s read-only`) and classified Codex as `contained`.
