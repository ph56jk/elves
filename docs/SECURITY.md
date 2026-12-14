# Elves security notes

This document describes the security posture implemented by the current code. It is intentionally specific about what is enforced in software, what is only a prompt-level instruction, and where the remaining risks are.

## Security goal and threat model

The primary security goal is:

> A task, repository, dependency, or model-generated piece of code must not execute on the user's laptop, and Elves must not turn the user's Claude subscription login or Archil API key into credentials usable by agent code.

### Assets

- the Archil API key in the local `.env` file;
- the Claude Code `claude.ai` subscription login stored by Claude Code on the laptop;
- the integrity and confidentiality of the laptop;
- the contents of the shared Archil disk, including job code, chat, logs and reports;
- Archil sandbox capacity and Claude subscription quota;
- the integrity of the final git repository and exposed demo application.

### Adversaries and trust boundaries

Elves is designed for a single trusted laptop user running semi-trusted or untrusted coding workloads. Relevant adversaries/accidents include:

- malicious or simply incorrect model output;
- prompt injection embedded in the user's task or in a cloned repository;
- malicious dependencies or install/test/start scripts;
- accidental inclusion of tokens in command output, logs or reports;
- a person who obtains a report or app URL but has no Archil account access.

The trusted computing base is large and explicit:

- the laptop OS, user account, Python environment, Elves code, Claude Code installation and MCP SDK;
- the Archil control plane, sandbox isolation, disk implementation and share-link implementation;
- the local network path to Archil and Anthropic/Claude services.

Elves does **not** attempt to protect against a compromised laptop, a compromised Archil control plane, or vulnerabilities in Claude Code/Archil themselves.

## Guarantees and controls

### 1. Agent-written code does not run on the laptop

The bridge exposed to a brain has no local-shell tool. Its tools are implemented as follows:

- `bash` calls `sandbox.exec(...)` with the configured working directory inside that agent's Archil sandbox;
- `list_files` and `grep` send a small Python helper to `python3` inside the sandbox; they do not walk the laptop filesystem;
- `write_file` and `edit_file` upload bytes with `sandbox.files.upload_file` through local temporary files as data. `read_file` and `edit_file` read through a small Python helper run in the sandbox: it opens the file without blocking (`O_NONBLOCK`), checks with `fstat` that it is a regular file of at most 5 MB, and never returns more than that, so `/dev/zero`, FIFOs or huge sparse files cannot fill the laptop's disk or memory (`sandbox.files.download_file` streams without any limit and is not used). `edit_file` performs a string replacement locally, but the bytes are not executed, and it applies the same root and symlink-escape checks as `read_file`;
- chat, board and log operations use the Archil disk object API.

Real-mode Claude brains are started with `--tools ""`, `--strict-mcp-config` and `--allowedTools "mcp__elves__*"`. That disables Claude Code's built-in local tools and restricts the process to the MCP server configured by Elves. Codex runs with a fail-closed ephemeral `model_catalog_json` (`codex debug models` stripped of `apply_patch_tool_type`, `shell_type`, web search, and experimental tools), all 10 local-execution `--disable` flags, `--ignore-user-config`, `--ignore-rules`, `-s read-only`, and an empty `-C` directory, so both Claude and Codex are empirically `isolated` (`0` local tool calls in live `elves doctor`). Any adapter classified as `contained` requires `--allow-contained` and runs the post-run empty-directory verification check. Santa's planning call reads untrusted text (the task and a `--repo` file tree), so it runs with `--tools ""`, `--strict-mcp-config` and an empty MCP config from a fresh temporary directory: it gets no tools at all, and none of the user's own MCP servers, connectors or project settings from the current directory. The brain process itself and the bridge process do run on the laptop, but they are trusted orchestration code; the commands and file payloads they relay execute only in sandboxes.

Mock mode follows the same rule: the mock process is local Python code, but every command it asks for is executed through `BridgeCore` in its sandbox.

### 2. Claude authentication stays as the laptop subscription login

Elves deliberately does not use Anthropic API keys for agent brains:

- `clean_claude_env()` builds a minimal allowlist environment (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `TERM`, `SHELL`, `TMPDIR`, `CLAUDE_CONFIG_DIR`, `HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`, `https_proxy`, `http_proxy`, `no_proxy`, `NODE_EXTRA_CA_CERTS`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, plus `LC_*`, `XDG_*`, and `ELVES_*` prefixes) for planning, elf, repair and QA brain processes; a secret-looking name (for example `ELVES_GITHUB_API_KEY`) is denied even inside an allowed prefix (the wave elves of every brain get theirs from `elves/brains/base.py::filter_env()`: the same names, with each brain's own config folder in place of `CLAUDE_CONFIG_DIR` (`CODEX_HOME`, `PI_CODING_AGENT_DIR`), and the same secret-name denial taking precedence over every allow rule). On Windows (`os.name == "nt"`), both `clean_claude_env()` and `filter_env()` match keys case-insensitively and additionally preserve Windows runtime variables (`SYSTEMROOT`, `WINDIR`, `COMSPEC`, `PATHEXT`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `APPDATA`, `LOCALAPPDATA`, `TEMP`, `TMP`), with secret-name denial still taking precedence. Anthropic tokens (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `ANTHROPIC_AUTH_TOKEN`), `ARCHIL_*`, and unrelated local secrets (`GITHUB_TOKEN`, cloud keys, etc.) are excluded. A proxy URL can embed a password; it only reaches the local brain process, never a sandbox. When such Anthropic variables are set, Elves names them (never their values) in its refusal or in a one-line notice;
- `load_settings()` reads `.env` via `dotenv_values()` and merges with `os.environ` in memory without mutating the parent process environment;
- the Claude preflight runs before a non-mock job creates any sandbox: `claude auth status` is executed with that cleaned environment. The orchestrator accepts only `authMethod == "claude.ai"` and otherwise fails fast;
- Claude is never invoked with `--bare`, because the measured behavior of `--bare` is that it does not read the OAuth/keychain login and instead asks for `/login`;
- brain commands use stdin `DEVNULL`, so they cannot interactively prompt the user for a login.

This means Elves relies on Claude Code's normal local subscription session. Elves does not copy that session into sandboxes or export it as an environment variable.

The Archil key never appears in a brain's environment. During `elves run`, the orchestrator writes the resolved Archil settings to a private temporary `child.env` file (`0600`) via `write_child_env_file()` and passes only that file's `--env-file` path to the bridge and mock-elf children (and deletes it with the temporary brain directory in `finally`). So shell-exported `ARCHIL_*` values work as expected without exposing `ARCHIL_*` in brain environments.

### 3. Sandboxes are labelled, bounded and cleaned up

Every sandbox created by the orchestrator goes through `create_elf_sandbox()` and therefore has:

- labels including `app=elves`, `job=<job_id>`, `agent=<santa|elf-N>` and a random per-process `run=<token>` (the final reconcile deletes only sandboxes with this run's token, so two processes that end up with the same job id cannot delete each other's sandboxes);
- `on_timeout="delete"`;
- a finite `max_ttl_seconds` (`elf_ttl_seconds(brain_timeout)` scales as `max(1800, 2 * brain_timeout + 600)` for elf sandboxes; `santa_ttl_seconds(brain_timeout, keep_alive_minutes)` covers the full pipeline plus keep-alive for Santa);
- only this job's prefix mounted at `/workshop` via `SandboxMountSpec(disk=disk, path="/workshop", subdirectory=f"jobs/{job_id}")` (per-job mount isolation).

**Forked elves are the exception to "goes through `create_elf_sandbox()`".** With the preferred fork spawn, each elf sandbox is made by `santa.fork(name=..., labels=...)`:

- its labels are replaced with `app=elves`, `job=<job_id>`, `agent=elf-N` and `run=<token>`, so the reconcile and `elves cleanup` find it exactly like a created one;
- it inherits Santa's image, size, per-job `/workshop` mount and configuration, including Santa's (longer) TTL;
- the orchestrator then calls `set_timeout(elf_ttl_seconds(brain_timeout))` on it; if that call fails, or the fork reports an `on_timeout` other than `delete`, the fork spawn is rejected and the run falls back to fresh sandboxes (see below).

Runs `#8` and `#10` confirm it indirectly: `_bound_fork_lifetime` refuses a fork whose `on_timeout` is not `"delete"` (the SDK reads `"pause"` when the server omits it), and both runs recorded `spawn_mode=fork`, so the server reported `"delete"` for every fork. The orchestrator's `finally` cleanup and the label reconcile still delete forks like any other elf sandbox.

`create_elf_sandbox()` does not pass an `env` parameter, so Elves does not inject `ARCHIL_API_KEY` or Claude-related variables into sandboxes. Forks start from Santa's sandbox, which was created the same way. Within the parts Elves controls, secrets can enter a sandbox only if the user, repository, task or generated code puts them there; this says nothing about what the base image or Archil runtime itself exposes.

The orchestrator tracks every sandbox it creates. Its `finally` block stops and deletes elf sandboxes in parallel and deletes Santa's sandbox unless this was a successful run with positive `--keep-alive`. It then reconciles by label: every remaining sandbox labelled `app=elves, job=<job_id>` (except a kept-alive Santa) is deleted, with retries, and any survivors are printed and recorded as `remaining_sandboxes` in `summary.json`. In the keep-alive case, the orchestrator attempts to shorten Santa's timeout to the requested number of minutes and relies on Archil to delete it when that timeout expires.

Forked elves (the default spawn path) do not go through `create_elf_sandbox()`: `Sandbox.fork()` takes no TTL or `on_timeout`, so a fork starts from Santa's long TTL. Each fork gets `set_timeout(elf_ttl_seconds(...))` right away; if that call fails, or the fork reports an `on_timeout` other than `delete`, the fork spawn is rejected, the forks are deleted, and the run falls back to fresh sandboxes created as above.

SIGINT raises `KeyboardInterrupt` normally; in the main thread SIGTERM is also converted into `KeyboardInterrupt`. Both therefore enter the same cleanup path rather than bypassing it. The cancel event is set first so brain subprocesses are terminated and elf setups stop between steps. While the cleanup runs, the first extra Ctrl+C only prints a warning with the fallback `uv run elves cleanup --job <job>` command; the next one quits. As a second safety net, `elves cleanup` lists sandboxes by the `app=elves` label (optionally narrowed to one job) and deletes them; without `--job` it asks for confirmation in an interactive terminal (skip with `--yes`) and exits 1 listing any sandbox it could not delete.

Cleanup is best-effort at the application layer: deletion errors are logged, but the Archil TTL/delete configuration remains the infrastructure-level backstop if the CLI crashes, is killed with `SIGKILL`, or the laptop loses power.

### 4. `.env` handling is narrow and permission-preserving

- `.env` is excluded by the repository `.gitignore`.
- `load_settings()` reads `ARCHIL_API_KEY`, `ARCHIL_REGION`, `ELVES_DISK_ID`, `ELVES_MODEL`, `ELVES_SANTA_MODEL`, `ELVES_SANTA_EFFORT`, `ELVES_ELF_EFFORT`, `ELVES_MAX_BRAINS`, and `ELVES_STALL_TIMEOUT` with `dotenv_values()`; existing process environment variables win over file values. Bridges and mock elves receive resolved settings through the temporary `0600` `child.env` file (or `--env-file` when run directly) rather than inheriting `ARCHIL_*` in their environment.
- `Settings.__repr__`/`__str__` render the Archil key as `<set>` or `<unset>`, not as its value.
- The token returned when Archil creates a disk is never stored by `create_workshop_disk()`.
- `elves init` updates only the first line matching `ELVES_DISK_ID=`. `update_env_disk_id()` works byte-by-byte, preserves CRLF endings and unrelated lines, preserves the file mode, uses mode `0600` for a newly created file, writes a temporary sibling and atomically replaces the original with `os.replace()`.
- The generated `.gitignore` for a freshly seeded app also excludes `.env`. Existing repositories supplied with `--repo` are responsible for their own ignore rules.

### 5. Secrets are redacted in operational logs, errors, and published reports

`redact_secrets()` and `redact_url_userinfo()` strip HTTP(S) URL userinfo credentials plus common token shapes seen in this project: Anthropic-style `sk-ant-...`, `key-...`, bearer tokens and GitHub `gh[pousr]_...` tokens. Redaction is applied at several layers:

- bridge audit entries redact tool arguments and errors before appending to `logs/<agent>.jsonl`;
- `append_log_event()` redacts the complete serialized line for log writers that use that helper;
- the brain runner redacts every streamed output line before storing tails or stream events;
- orchestrator error messages, install/test output copied into the in-memory result, failure details sent into Santa repair prompts, and CLI errors formatted by `format_friendly_error()` are redacted (three best-effort console warnings still print raw exception text: a failed report publish, a failed `set_timeout`, and a failed sandbox reconciliation);
- bare `--repo` clones immediately scrub any embedded URL userinfo from `origin` in the shared `repo.git/config`;
- both `render_report_html()` and `render_report_markdown()` pass free-text fields (task description, plan task descriptions, chat messages, board summaries, contracts, errors, and tool-log previews) through `public_text()` (`redact_secrets(redact_url_userinfo(...))`) before publishing.

This is a best-effort secrecy control, not a data-loss-prevention system. It recognizes only URL userinfo and the regex shapes above; unknown secret formats, split tokens, or encoded secrets can still slip through, so users and agents must not paste secrets into tasks, repositories, or chat.

### 6. The HTML report is escaped and self-contained

The report renderer treats job data as untrusted text:

- dynamic values (task, plan, contract, board, chat, tool logs, and errors) are passed through `html.escape(..., quote=True)` and contain no clickable hyperlinks;
- hyperlinks are emitted only for a validated `http://` or `https://` `app_url` on the "Open live app" card button (`target="_blank" rel="noopener noreferrer"`); any non-HTTP(S) scheme (such as `javascript:`) is rendered strictly as escaped plain text;
- mention highlighting is inserted only after the message has been escaped, and mention names are restricted by regex to letters, digits, underscore and hyphen;
- `publish_report()` still writes `jobs/<job_id>/result/report.html` for the in-job dashboard, but the seven-day share link points to an identical `shared-reports/<job_id>/report.html` object outside every job sandbox's mount, so a same-job elf cannot replace the published report after it is rendered;
- the page uses inline CSS and no JavaScript or external assets, reducing both tracking and supply-chain surface.

Escaping is an XSS/integrity control. It does not remove confidential information, which is why the redaction limitation above matters.

### 7. Input validation and output bounding

Additional defensive measures in the current implementation:

- plan validation rejects absolute paths, `.`/`..` ownership, overlapping owned paths, duplicate or non-slug task ids (lowercase letters, digits and single hyphens, at most 48 characters), wrong agent assignments, invalid ports, empty install/test/start commands, multi-line or non-printable commands, and (in real planning) any plan where not exactly one elf owns `package.json`;
- ownership of `CONTRACT.md` is reserved for Santa;
- bridge path normalization rejects NUL bytes;
- large command/file outputs are truncated to at most about 30,000 characters, keeping head and tail; the `bash` tool keeps only the head and tail of each stream while it streams in (about 128 KB per stream), so endless output cannot grow the bridge's memory, and it caps the agent-chosen `timeout_seconds` at 600;
- `list_files`/`grep` skip `.git`, `node_modules`, `__pycache__` and `.venv`, cap their scan output, and execute inside the sandbox;
- audit logging failures are deliberately non-fatal so a disk logging problem does not break the tool call or create a nested failure loop.

These checks improve robustness. They are not a complete sandboxing policy by themselves.

## Static analysis

Last run in this worktree on 2026-12-14:

- `uvx bandit -r elves -q` — exit 1: 63 findings (0 high, 3 medium, 60 low) across 18,873 lines; 0 `#nosec` suppressions.
- `uv export --locked --format requirements-txt --no-hashes --output-file /tmp/elves-locked-requirements.txt`, then `uvx pip-audit -r /tmp/elves-locked-requirements.txt` — export exit 0, audit exit 0: `No known vulnerabilities found`. pip-audit skipped only the local editable `elves` package because it is not on PyPI.
- `rg -n --no-heading 'shell\s*=\s*True' elves tests` — exit 1, no matches.
- `rg -n --no-heading '\b(os\.system|os\.popen|subprocess\.[A-Za-z_]+\(|subprocess\.Popen\()' elves` — exit 0, 8 matches; manual trace showed argv-list process launches without shell interpretation.
- `rg -n --no-heading '\b(import yaml|from yaml|yaml\.|import pickle|pickle\.|import marshal|marshal\.|import shelve|shelve\.)|(^|[^.A-Za-z0-9_])(eval|exec)\(' elves` — exit 1, no matches.
- `rg -n --no-heading '\b(extractall|extract\(|tarfile|zipfile|shutil\.unpack_archive)\b' elves` — exit 1, no matches.
- `rg -n --no-heading '\.get_object\(' elves` — exit 0, one match: `elves/workshop.py:68`, inside the size-capped `read_object()` wrapper.
- `rg -n --no-heading '(innerHTML|Markup\(|<script|javascript:)' elves/report.py elves/report_visuals.py elves/live.py` — exit 1, no matches.

Bandit triage: B404/B603/B607 are required local brain, git, or power-management process launches and use argv lists rather than a shell. B108 is the doctor probe's random canary path, not temporary secret storage. B101 assertions guard internal invariants rather than validating untrusted input. B105 is an environment-variable name, not a stored password. B311 is deterministic sample-report data, not cryptographic randomness. B110/B112 are deliberate best-effort logging/cleanup paths or skips for malformed untrusted records; they do not bypass sandbox, secret-redaction, size-cap, or git-checkout enforcement. No finding is suppressed in source.

Manual review during the same audit fixed three issues that static dependency scanning does not cover: mutable report share objects (`tests/test_security_report_integrity.py`), symlinks hidden on non-HEAD pull branches (`tests/test_security_pull_branches.py`), and uncapped/unchecked watch reads from the shared disk (`tests/test_security_watch_bounds.py`).

## What Elves deliberately does NOT do

This section lists design non-goals enforced in code (and where a boundary intentionally stops), paired with implementation and offline test locations:

1. **Does not let brains execute local shell commands or edit laptop files directly.** Planning and worker brains run with strict MCP/tool isolation (`elves/santa.py`, `elves/brains/claude.py`, `elves/brains/codex.py::strip_model_catalog`), routing workspace commands and file I/O through `elves/bridge.py` inside per-job Archil sandboxes (`tests/test_fix_planning_isolation.py::test_planning_call_uses_strict_empty_mcp_config`, `tests/test_brains.py::test_strip_model_catalog_removes_local_patch_shell_and_search_tools`, `tests/test_security_audit.py::test_bridge_bash_is_sent_to_the_sandbox_not_executed_on_the_host`).
2. **Does not forward `ARCHIL_*`, `ANTHROPIC_*`, `OPENAI_*`, or other host secret variables to brains.** `elves/config.py::load_settings` leaves `os.environ` untouched, and `elves/brain_runner.py::clean_claude_env` / `elves/brains/base.py::filter_env` allowlist only operational variables while denying secret prefixes and fragments (`tests/test_env_isolation.py::test_clean_claude_env_uses_minimal_allowlist_with_fake_base`, `tests/test_brains.py::test_filter_env_secret_denial_wins_over_explicit_extras`, `tests/test_security_audit.py::test_clean_claude_env_strips_anthropic_credentials_but_keeps_path`).
3. **Does not enable contained-only or API-metered CLI adapters by default.** `devin` (`elves/brains/devin.py`) and `pi` (`elves/brains/pi.py`) stay disabled in `elves/brains/__init__.py` (`tests/test_brains.py::test_adapter_registry_metadata`).
4. **Does not execute git hooks, filter drivers, submodules, or escaping symlinks during `elves pull`.** `elves/pull.py::pull_job` verifies bundle trees before checkout with user/system git config disabled and strict git flags, and persists `core.symlinks=false` so symlinks on every imported branch stay plain files (`tests/test_pull_hardening.py::test_pull_runs_no_filter_driver_or_hook_from_any_git_config`, `tests/test_pull_hardening.py::test_pull_checks_out_symlinks_as_plain_files_and_flags_escaping_ones`, `tests/test_security_pull_branches.py::test_pull_disables_symlinks_even_when_only_a_non_head_branch_has_one`). It also refuses, writing nothing, a tree that holds a folder git would open as a repository of its own (a `HEAD` beside `objects` and `refs`, or beside `commondir`), in HEAD's tree and in the tree of every other imported branch and tag: git reads that folder's config as soon as anyone runs git inside it, and a `core.fsmonitor` there runs a command on a plain `git status` (`tests/test_fix_pull_embedded_git_dir.py::test_pull_refuses_an_embedded_git_repository_and_writes_nothing`, `tests/test_fix_pull_embedded_git_dir.py::test_pull_refuses_an_embedded_git_repository_at_another_ref`). A bundle without a HEAD commit (`elves hands --repo` of an empty repository writes one) is imported refs-only, every ref checked the same way.
5. **Does not rewrite unrelated `.env` lines, embed API keys in MCP config, or serve `repo.bundle` from `result/`.** `elves init` writes only `ELVES_DISK_ID` atomically (`tests/test_security_audit.py::test_update_env_disk_id_preserves_bytes_mode_and_does_not_log_content`), MCP configs reference `--env-file` paths rather than keys (`tests/test_security_audit.py::test_mcp_config_carries_no_key_material`), `repo.bundle` is written under `export/` (`elves/pull.py::BUNDLE_DIR`, `tests/test_fix_bundle_not_public.py::test_bundle_key_and_sandbox_path_are_outside_the_served_result_folder`), and `elves/archil_client.py::redact_secrets` scrubs matched credentials across logs and HTML/Markdown reports (`tests/test_security_audit.py::test_redact_secrets_inside_json_shell_commands_and_tracebacks`).
6. **Does not allow unbounded planning/repair loops, unbounded disk reads, or cross-job mounts.** Planning retries once (`tests/test_docs_consistency.py::test_planning_timeout_counts_as_a_failed_attempt_and_is_retried_once`), integration repairs cap at `MAX_HEAL_ROUNDS = 2`, `elves/workshop.py::read_object` enforces per-object size limits, and each sandbox mounts only `jobs/<job_id>`.
7. **Does not implement multi-user RBAC, authenticated proxies, or hard OS-level file ACLs within a single job.** Single-user bearer-link and shared-`/workshop` limits remain explicitly documented in Known limitations below.
8. **Does not send phone notifications unless `--notify` is passed, and never forwards Telegram/ntfy env vars to agent brains.** `elves/brains/base.py::filter_env` strips `ELVES_TELEGRAM_*`, `TELEGRAM_*`, `ELVES_NTFY_*`, and `*_BOT_TOKEN`, `elves/notify.py::parse_notify_target` rejects `telegram:<token>` on CLI argv, `elves/archil_client.py::redact_secrets` scrubs Telegram bot tokens (`tests/test_notify.py`), and HTTP delivery disables redirects (`follow_redirects=False`). Note: public `ntfy.sh` topics are unauthenticated broadcast channels carrying bearer app/report links, so pick a high-entropy random topic name if you use `ntfy:<topic>`.
9. **Does not expose write or shell tools to peer reviewers under `--review`.** `elves bridge --read-only` (`elves/bridge.py::READ_ONLY_TOOL_NAMES`) omits `bash`, `write_file`, `edit_file`, and `board_update`, leaving only read and chat tools; review crashes or timeouts degrade cleanly to `skipped` without blocking the run (`tests/test_review.py`).

## Known limitations

1. **Agent code can use the sandbox network.** The code does not pass a restrictive `network` policy when creating sandboxes. Subject to Archil defaults, agent commands may clone repositories, install packages, or contact arbitrary network services. They can therefore exfiltrate anything present in their sandbox, including the repository and any shared-disk data they can read. Do not place secrets in the task, repository, chat or shared disk.
2. **Report share links are bearer URLs valid for 7 days.** `publish_report()` calls `disk.share(..., expires_in=604800)` on the `shared-reports/<job_id>/report.html` copy outside the job mount. Anyone possessing the URL can read the report until expiry. Elves does not implement per-viewer authentication or revocation; `elves report` can mint additional fresh links.
3. **The exposed app is also a bearer-access network service.** `expose_port()` makes the selected port reachable at a public Archil hostname. Elves adds no application-level authentication, authorization or traffic filtering. The demo app remains available while Santa's sandbox remains alive.
   - **The live dashboard is a second bearer-access service.** At the start of every run Santa's sandbox runs `python3 -m http.server 8080 --directory /workshop/result` and exposes port 8080. Anyone with the URL can read every file in that folder (`live.html`, `index.html`, `report.html`, `summary.json`), which includes the task text, plan, chat and redacted tool-call previews, from the first seconds of the run until Santa's sandbox is deleted. The pages are rendered by the same escaping and `public_text()` redaction as the report. However, the server publishes whatever is in the folder: because every sandbox in the job mounts `jobs/<job_id>` at `/workshop`, an elf in the same job could place its own file there and have it served from the dashboard hostname (other jobs' prefixes remain isolated by the per-job mount). In particular an elf can replace `live.html` or `index.html`, so treat the dashboard page as job-controlled content. The seven-day report share link does **not** point at this mutable dashboard copy; it uses the separate `shared-reports/` object described above. The git bundle that `elves pull` downloads is written to `/workshop/export/repo.bundle`, outside the served folder, so the repository history is not published (jobs from older versions kept it in `result/` and served it). Port 8080 is reserved, so plans cannot use it for the app. Starting the dashboard is best effort and never fails a job.
4. **Mock mode and real mode measure different things.** Mock mode is deterministic and uses no Claude quota, but it writes a fixed tiny Node application; it proves the infrastructure path, not model ability. Real mode uses Claude for planning, every elf brain and every repair round, and its output quality/security varies with the model and prompt.
5. **Real mode consumes Claude subscription quota.** One run can invoke Claude:
   - up to twice for planning (the initial attempt plus one validation retry);
   - for every wave task, on up to 19 elves (`--elves auto` or `N`), and once more for each task whose first attempt fails (on another enabled brain kind if there is one, otherwise on the same brain kind);
   - up to two QA verification rounds (unless `--no-qa`);
   - up to three Santa repair rounds: two for merge conflicts or failing tests, plus one after a failed QA round. All of them are counted together as "Repair rounds".

   Elf and repair brains can additionally be retried once when they call no tools. Elf brains default to 1200 seconds per attempt, and planning/repair brains have a fixed 600-second timeout. Large tasks can therefore consume substantial quota and time.
6. **There is no multi-user authentication or authorization model.** Elves is a single-user CLI. Whoever can use the local `.env` Archil key can open the same disk and control sandboxes under that Archil account. Job chat agents are labels, not authenticated users.
7. **Same-job sandboxes share `/workshop` (`jobs/<job_id>`).** Per-job mount isolation (`subdirectory=f"jobs/{job_id}"`) keeps other jobs' prefixes invisible through the mount, but every sandbox belonging to the *same* job mounts `/workshop` read/write so agents can push/pull `/workshop/repo.git` and Santa can serve `/workshop/result`. Archil mounted filesystem behavior does not provide per-agent ACLs within a single job.
8. **File ownership is not technically enforced.** Santa validates that the plan assigns disjoint ownership and prompts tell each elf to edit only its own files, but the bridge does not enforce that policy. Any elf can write outside its owned paths inside its own sandbox, and can push branches because the shared bare repository is writable from its sandbox. Santa's merge/test phase is the integration safety net, not a mandatory access-control system. The **ownership guard** makes violations visible after the fact: before each merge, the files the branch changed are compared with its planned `owns` paths. Any file outside them is posted in chat and listed in the report's "Ownership guard" table, but the merge still goes ahead.
9. **Secret redaction is regex-based and incomplete.** Unknown token formats, split tokens, base64-wrapped secrets, secrets in binary data, and secrets intentionally placed in task/chat/plan text can survive into stored artifacts or reports.
10. **Cleanup depends on both the CLI and Archil.** The `finally` path handles ordinary failures and SIGINT/SIGTERM, and TTLs provide a backstop, but a failed Archil delete call can still leave a sandbox until its timeout. Job objects on the shared disk are intentionally retained.
11. **Generated code is not security-reviewed.** Install, test and start commands are model- or plan-controlled and run in the sandbox. Tests passing does not mean the application is secure, and cloned third-party repositories/dependencies are not scanned before execution.
12. **`elves pull` brings agent-written files to the laptop.** It downloads `export/repo.bundle` (re-exported after QA repairs, and exported best-effort on failure when commits exist; legacy jobs fall back to `result/repo.bundle`) with the disk object API and clones it with user/system git config disabled, fsck enabled, symlinks checked out as plain files (with `core.symlinks=false` persisted for later branch checkouts), and submodules disabled, so the pull itself executes no agent code. The checked-out files are still untrusted model output: review them before running `npm install`, `npm test`, or `npm start` on the laptop.
13. **The laptop trust boundary depends on process isolation weaknesses not being present.** Claude and bridge processes are local trusted code, but they handle untrusted text. A vulnerability in Claude Code, the MCP SDK, Python, or the terminal rendering path is outside Elves' threat model. Within Elves, text that comes from sandboxes or the shared disk (chat, board, commit subjects, file names, brain output) is printed with C0/C1 control characters removed (`elves/term.py`), so it cannot send terminal escape sequences such as OSC 52 clipboard writes, and it is never parsed as Rich markup. The laptop reads shared-disk objects with size caps (`elves/workshop.py::read_object`): 4 MiB per JSON document, 256 KiB per chat message, 16 MiB per tool log, the newest 2000 chat messages, 1 GiB per git bundle.
14. **Human operator chat messages (`you`) are not authenticated against same-job sandboxes.** Job chat objects are stored under `jobs/<job_id>/chat/` (mounted read/write at `/workshop/chat/` in every sandbox of that job). Code running inside a same-job sandbox can therefore in theory write a `<ts_ms>-you.json` object with `"agent": "you"` and spoof a message from `elves say` (which `elves/bridge.py` labels and prioritizes for elves and `elves/say.py::format_operator_notes_for_santa` includes in Santa prompts). Treat `elves say` as a single-user steering convenience, not a tamper-proof trust boundary.

## Known limitations and hardening roadmap

Status as of 2026-12-10: updated to reflect the hardening and review fixes merged on `main` against [the hardening log](HARDENING_LOG.md).

### Fixed on `main`

- **P0-1 (Per-job filesystem mount isolation):** `create_elf_sandbox()` mounts `SandboxMountSpec(disk=disk, path="/workshop", subdirectory=f"jobs/{job_id}")`, so sandboxes only see their own job's prefix as `/workshop` rather than the root of the shared disk.
- **P0-2 (Shell injection via task id / merge ref):** `validate_plan()` enforces strict lowercase-slug `TaskSpec.id` values and printable single-line integration commands, and `_integrate()` quotes full commit messages and refs with `shlex.quote()`.
- **P0-3 (Brain environment secret inheritance):** `clean_claude_env()` / `filter_env()` use a minimal allowlist with secret-prefix/fragment denial, and `load_settings()` uses `dotenv_values()` without mutating `os.environ`.
- **P0-4 (`--repo` URL credentials):** `run_job()` scrubs userinfo from the cloned bare remote config and `redact_secrets()` always applies `redact_url_userinfo()`.
- **P0-5 (Public report redaction):** both HTML and Markdown report renderers pass free-text fields through `public_text()`, untrusted text emits zero links, and only validated `http://`/`https://` `app_url` values get an "Open live app" link.
- **P0-6 (Reconciled sandbox cleanup & retried deletes):** `safe_delete_sandbox()` retries transient/conflict delete failures and `cleanup_job_sandboxes()` reconciles leftover `app=elves` sandboxes for the job during `finally`.
- **P1-1 (Missing elf branch):** `_integrate()` verifies that `origin/<agent>` exists before merging, only starts a conflict repair when a merge is actually in progress or files are unmerged, and after every merge requires a clean worktree and that the branch is an ancestor of `HEAD`.
- **P1-2 (Santa's integration branch and dirty tree) - partially fixed:** the clean-tree and ancestry checks above run after each **merge** only. Nothing verifies that `HEAD` is still the main branch, and nothing re-checks the worktree after an install/test repair round. A repair that fixes tests without committing can still pass the tests while `git push origin main` pushes code without the fix. See the open items below.
- **P1-10 (`package.json` ownership rule):** `validate_plan()` enforces that when a Node root package is expected (including real Claude planning), at most/exactly one elf owns `package.json`.
- **Bridge path hardening & CLI redaction (P2-5 partial):** `resolve_sandbox_path()` rejects relative `..` escapes outside working roots (absolute paths are accepted as explicit sandbox paths), `read_file` and `edit_file` reject paths outside the working roots and symlinks escaping their root, `write_file` never writes through such a link (it replaces the link at its path instead), `list_files` errors on missing paths, `write_file` audits UTF-8 byte lengths, and CLI commands route failures through redacted `format_friendly_error()`.

- **Second security audit (2026-12-10):** shared-disk reads from the laptop are size-capped, so a sandbox cannot exhaust the CLI's memory (and with it the cleanup in `finally`) by planting a huge object; the git bundle moved out of the publicly served `result/` folder; a fork whose TTL cannot be shortened or whose `on_timeout` is not `delete` is rejected; agent text is stripped of terminal control sequences and never parsed as Rich markup (a `[/x]` in QA output could fail a finished job); `http_check` never follows a redirect from the agent-built app (no SSRF to the laptop's localhost or LAN); `clean_claude_env()` applies the secret-name denial; and the contained-brain check reports a removed or replaced working directory as not clean.

### Deliberately open in this phase

1. **Prompt injection from `--repo` content.** A cloned repository can contain text that a model mistakes for instructions. Repository content remains adversarial model input that can influence file choices, chat messages, test interpretation and repair behavior. Roadmap: keep reinforcing data-vs-instruction boundaries in prompts.
2. **Regex-only secret redaction & bearer share links.** `public_text()` relies on regexes (`redact_url_userinfo` + `_SECRET_PATTERNS`), and `disk.share(..., expires_in=604800)` still creates bearer URLs valid for 7 days. Roadmap: integrate a vetted secret scanner, make external sharing opt-in, and consider omitting raw chat/logs from public reports.
3. **Same-job shared mount.** Sandboxes within a single job still share read/write access to `jobs/<job_id>` at `/workshop`.

### Open P1 and P2 leftovers

- **Process and shared-state concurrency (P1-3 through P1-6):** brain completion depends on stdout EOF and decodes with `errors="replace"`; chat keys/cursors use monotonic timestamps; bridge and stream writers append to the same JSONL object; job id reservation remains check-then-act.
- **Integration verification (P1-2 remainder):** verify that Santa is on the main branch and that the worktree is clean after every repair round, before `git push origin main`.
- **Plan normalization & lower-risk hardening:** `_norm_path()` does not yet collapse duplicate slashes or nested `./` segments; MCP config files do not force mode `0600` (`child.env` does use `O_EXCL` + `0600`); `.env` updates use `tempfile.mkstemp()` (`O_EXCL`) + `os.replace()`; some numeric CLI bounds (`--timeout`, `--keep-alive`) allow arbitrary positive/zero integers.

These are accepted hackathon-phase limitations, not assurances of safety.

## Practical safe-use guidance

- Run Elves only for workloads appropriate for a hackathon/demo single-user trust model.
- Treat tasks, cloned repositories, dependencies and generated applications as untrusted.
- Do not put production secrets or personal data into tasks, repositories, chat or the shared disk.
- Use `--mock` when demonstrating orchestration without spending Claude quota.
- Use `--keep-alive 0` when the exposed app and the live dashboard should disappear with the run (the `repo.bundle` for `elves pull` is outside `result/`, not publicly served, and stays on the shared disk either way).
- Treat code fetched with `elves pull` as untrusted: read it before running anything from it on the laptop. The dashboard URL is printed at the start, so treat it like the report link and do not post it publicly during a recording unless the task is harmless.
- Share report URLs only with intended viewers and assume they remain usable for seven days.
- After abnormal termination, run `elves cleanup --job <job_id>` or `elves cleanup` and verify that no unexpected sandboxes remain.
