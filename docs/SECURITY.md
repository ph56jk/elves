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
- `read_file`, `write_file` and `edit_file` move bytes with `sandbox.files.download_file` and `upload_file` through local temporary files as data. `edit_file` performs a string replacement locally, but the bytes are not executed;
- chat, board and log operations use the Archil disk object API.

Real-mode Claude brains are started with `--tools ""`, `--strict-mcp-config` and `--allowedTools "mcp__elves__*"`. That disables Claude Code's built-in local tools and restricts the process to the MCP server configured by Elves. The brain process itself and the bridge process do run on the laptop, but they are trusted orchestration code; the commands and file payloads they relay execute only in sandboxes.

Mock mode follows the same rule: the mock process is local Python code, but every command it asks for is executed through `BridgeCore` in its sandbox.

### 2. Claude authentication stays as the laptop subscription login

Elves deliberately does not use Anthropic API keys for agent brains:

- `clean_claude_env()` removes `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` and `ANTHROPIC_AUTH_TOKEN` from the environment of planning, elf and repair brain processes;
- the Claude preflight runs before a non-mock job creates any sandbox: `claude auth status` is executed with that cleaned environment. The orchestrator accepts only `authMethod == "claude.ai"` and otherwise fails fast;
- Claude is never invoked with `--bare`, because the measured behavior of `--bare` is that it does not read the OAuth/keychain login and instead asks for `/login`;
- brain commands use stdin `DEVNULL`, so they cannot interactively prompt the user for a login.

This means Elves relies on Claude Code's normal local subscription session. Elves does not copy that session into sandboxes or export it as an environment variable. Only the three Anthropic token variables above are explicitly stripped; unrelated variables in the user's environment are still inherited by local brain processes.

### 3. Sandboxes are labelled, bounded and cleaned up

Every sandbox created by the orchestrator goes through `create_elf_sandbox()` and therefore has:

- labels including `app=elves`, `job=<job_id>` and `agent=<santa|elf-N>`;
- `on_timeout="delete"`;
- a finite `max_ttl_seconds` (1800 seconds for elf sandboxes; Santa starts with at least 1800 seconds and possibly more to cover the requested demo lifetime);
- the shared disk mounted at `/workshop`.

`create_elf_sandbox()` does not pass an `env` parameter, so Elves does not inject `ARCHIL_API_KEY` or Claude-related variables into sandboxes. Within the parts Elves controls, secrets can enter a sandbox only if the user, repository, task or generated code puts them there; this says nothing about what the base image or Archil runtime itself exposes.

The orchestrator tracks every sandbox it creates. Its `finally` block stops and deletes elf sandboxes in parallel and deletes Santa's sandbox unless this was a successful run with positive `--keep-alive`. In the keep-alive case, the orchestrator attempts to shorten Santa's timeout to the requested number of minutes and relies on Archil to delete it when that timeout expires.

SIGINT raises `KeyboardInterrupt` normally; in the main thread SIGTERM is also converted into `KeyboardInterrupt`. Both therefore enter the same cleanup path rather than bypassing it. The cancel event is set first so brain subprocesses are terminated. As a second safety net, `elves cleanup` lists sandboxes by the `app=elves` label (optionally narrowed to one job) and deletes them.

Cleanup is best-effort at the application layer: deletion errors are logged, but the Archil TTL/delete configuration remains the infrastructure-level backstop if the CLI crashes, is killed with `SIGKILL`, or the laptop loses power.

### 4. `.env` handling is narrow and permission-preserving

- `.env` is excluded by the repository `.gitignore`.
- `load_settings()` reads `ARCHIL_API_KEY`, `ARCHIL_REGION`, `ELVES_DISK_ID`, `ELVES_MODEL` and `ELVES_SANTA_MODEL` with `python-dotenv`; existing process environment variables win over file values.
- `Settings.__repr__`/`__str__` render the Archil key as `<set>` or `<unset>`, not as its value.
- The token returned when Archil creates a disk is never stored by `create_workshop_disk()`.
- `elves init` updates only the first line matching `ELVES_DISK_ID=`. `update_env_disk_id()` works byte-by-byte, preserves CRLF endings and unrelated lines, preserves the file mode, uses mode `0600` for a newly created file, writes a temporary sibling and atomically replaces the original with `os.replace()`.
- The generated `.gitignore` for a freshly seeded app also excludes `.env`. Existing repositories supplied with `--repo` are responsible for their own ignore rules.

### 5. Secrets are redacted in operational logs and derived report data

`redact_secrets()` is a regex-based filter covering common token shapes seen in this project: Anthropic-style `sk-ant-...`, `key-...`, bearer tokens and GitHub `gh[pousr]_...` tokens. It is applied at several layers:

- bridge audit entries redact tool arguments and errors before appending to `logs/<agent>.jsonl`;
- `append_log_event()` redacts the complete serialized line for log writers that use that helper;
- the brain runner redacts every streamed output line before storing tails or stream events;
- orchestrator error messages, install/test output copied into the in-memory result, and failure details sent into Santa repair prompts are redacted;
- reports are generated from these stored logs/results, so operational tool data and orchestrator error text have already passed through redaction when they appear in `report.html`.

This is a best-effort secrecy control, not a data-loss-prevention system. It recognizes only the regexes above. Free-form user/task text, plan text, contracts, board summaries and chat messages are not independently redacted when the report is rendered; users and agents must not paste secrets into those fields.

### 6. The HTML report is escaped and self-contained

The report renderer treats job data as untrusted text:

- dynamic values are passed through `html.escape(..., quote=True)`;
- links are emitted only for `http://` or `https://` URLs, so a `javascript:` URL in metadata is rendered as text rather than as a hyperlink;
- mention highlighting is inserted only after the message has been escaped, and mention names are restricted by regex to letters, digits, underscore and hyphen;
- the page uses inline CSS and no JavaScript or external assets, reducing both tracking and supply-chain surface.

Escaping is an XSS/integrity control. It does not remove confidential information, which is why the redaction limitation above matters.

### 7. Input validation and output bounding

Additional defensive measures in the current implementation:

- plan validation rejects absolute paths, `.`/`..` ownership, overlapping owned paths, duplicate task ids, wrong agent assignments, invalid ports and empty start/test commands;
- ownership of `CONTRACT.md` is reserved for Santa;
- bridge path normalization rejects NUL bytes;
- large command/file outputs are truncated to at most about 30,000 characters, keeping head and tail;
- `list_files`/`grep` skip `.git`, `node_modules`, `__pycache__` and `.venv`, cap their scan output, and execute inside the sandbox;
- audit logging failures are deliberately non-fatal so a disk logging problem does not break the tool call or create a nested failure loop.

These checks improve robustness. They are not a complete sandboxing policy by themselves.

## Known limitations

1. **Agent code can use the sandbox network.** The code does not pass a restrictive `network` policy when creating sandboxes. Subject to Archil defaults, agent commands may clone repositories, install packages, or contact arbitrary network services. They can therefore exfiltrate anything present in their sandbox, including the repository and any shared-disk data they can read. Do not place secrets in the task, repository, chat or shared disk.
2. **Report share links are bearer URLs valid for 7 days.** `publish_report()` calls `disk.share(..., expires_in=604800)`. Anyone possessing the URL can read the report until expiry. Elves does not implement per-viewer authentication or revocation; `elves report` can mint additional fresh links.
3. **The exposed app is also a bearer-access network service.** `expose_port()` makes the selected port reachable at a public Archil hostname. Elves adds no application-level authentication, authorization or traffic filtering. The demo app remains available while Santa's sandbox remains alive.
4. **Mock mode and real mode measure different things.** Mock mode is deterministic and uses no Claude quota, but it writes a fixed tiny Node application; it proves the infrastructure path, not model ability. Real mode uses Claude for planning, every elf brain and every repair round, and its output quality/security varies with the model and prompt.
5. **Real mode consumes Claude subscription quota.** One run can invoke Claude up to twice for planning (the initial attempt plus one validation retry), once per elf in parallel, and once for each of up to two Santa repair rounds; elf and repair brains can additionally be retried once when they call no tools. The CLI allows up to ten elves and defaults to a 1200-second timeout per brain, so large tasks can consume substantial quota and time.
6. **There is no multi-user authentication or authorization model.** Elves is a single-user CLI. Whoever can use the local `.env` Archil key can open the same disk and control sandboxes under that Archil account. Job chat agents are labels, not authenticated users.
7. **Every sandbox mounts the whole shared disk.** The mount is `/workshop` for the disk as a whole, not a per-job subdirectory. Cooperative agents are expected to use their own `/work` clone, but a malicious agent shell command could browse or modify other job prefixes on the shared disk. Archil object-level job state and mounted filesystem behavior do not provide per-agent ACLs here.
8. **File ownership is not technically enforced.** Santa validates that the plan assigns disjoint ownership and prompts tell each elf to edit only its own files, but the bridge does not enforce that policy. Any elf can write outside its owned paths inside its own sandbox, and can push branches because the shared bare repository is writable from its sandbox. Santa's merge/test phase is the integration safety net, not a mandatory access-control system.
9. **Secret redaction is regex-based and incomplete.** Unknown token formats, split tokens, base64-wrapped secrets, secrets in binary data, and secrets intentionally placed in task/chat/plan text can survive into stored artifacts or reports.
10. **Cleanup depends on both the CLI and Archil.** The `finally` path handles ordinary failures and SIGINT/SIGTERM, and TTLs provide a backstop, but a failed Archil delete call can still leave a sandbox until its timeout. Job objects on the shared disk are intentionally retained.
11. **Generated code is not security-reviewed.** Install, test and start commands are model- or plan-controlled and run in the sandbox. Tests passing does not mean the application is secure, and cloned third-party repositories/dependencies are not scanned before execution.
12. **The laptop trust boundary depends on process isolation weaknesses not being present.** Claude and bridge processes are local trusted code, but they handle untrusted text. A vulnerability in Claude Code, the MCP SDK, Python, or the terminal rendering path is outside Elves' threat model.

## Known limitations and hardening roadmap

Status as of 2026-12-10: checked against the current `main` branch and its git history. No P0, P1 or P2 implementation finding in [the code review](CODE_REVIEW.md) is fixed on `main` yet. The fixed review item is test gap 1: `tests/test_security_audit.py` now exists (commit `6d117b2`) and covers current boundary behavior offline. That is test coverage, not a vulnerability fix.

The other P0 findings remain open on the currently merged code but are implementation hardening work rather than accepted limitations: shell-injection validation (P0-2), brain-environment inheritance (P0-3), credentials in `--repo` URLs (P0-4), and cleanup reconciliation (P0-6). They are not restated as roadmap items here.

### Deliberately open in this phase

1. **Whole-disk read-write mounts (P0-1).** Every sandbox still mounts the whole shared disk at `/workshop` with write access. A malicious or mistaken elf can read or modify every job on that disk, not only its own checkout. Roadmap: mount only a per-job subdirectory or per-job disk, and minimize the mutable shared filesystem.
2. **Prompt injection from `--repo` content.** A cloned repository can contain text that a model mistakes for instructions. Even with correct shell quoting, repository content is adversarial model input and can influence file choices, chat messages, test interpretation and repair behavior. Roadmap: treat repository text explicitly as data in prompts, separate trusted orchestrator instructions from repository content, and avoid letting model output expand its own privileges.
3. **Public report redaction is incomplete (P0-5).** HTML escaping is present, but escaping is not redaction. Chat, board summaries, plans, contracts, errors and command previews can still be copied verbatim into a report shared through a bearer URL, and the regex redactor recognizes only a few token shapes. Roadmap: redact free text at write and render boundaries, use a vetted secret scanner, consider making public sharing opt-in, and consider omitting raw chat/logs from public reports.

### Open P1 and P2 leftovers

- **Integration verification (P1-1, P1-2):** missing elf branches can still be misread as successful merges, and Santa's branch, committed state and clean worktree are not verified after repair.
- **Process and shared-state concurrency (P1-3 through P1-6):** brain completion still depends on stdout EOF without process-group cleanup; chat keys/cursors are timestamp-based across processes; bridge and stream writers append to the same JSONL object; job id reservation remains check-then-act.
- **Lifecycle and resource controls (P1-7 through P1-9, P1-12):** elf TTL does not follow `--timeout`, ambiguous non-idempotent commands can be retried, keep-alive shortening failure is only a warning, and tool inputs/output collection remain effectively unbounded.
- **Validation and persistence (P1-10, P1-11):** the promised exactly-one-`package.json`-owner rule is not enforced, and important metadata/result/log write failures can still be swallowed.
- **Lower-risk hardening (P2-1 through P2-7):** MCP config files are not explicitly written mode `0600`; `.env` rewrite lacks `O_EXCL`/fsync and permission warnings; CLI timeout/keep-alive values are unbounded; report summary data is not defensively typed; some CLI exception paths print raw details; executable discovery assumes a virtualenv layout; corrupt shared objects are silently omitted rather than surfaced.

These are accepted hackathon-phase limitations, not assurances of safety. The P0 items should be fixed before Elves is used with sensitive repositories, secrets, or production data.

## Practical safe-use guidance

- Run Elves only for workloads appropriate for a hackathon/demo single-user trust model.
- Treat tasks, cloned repositories, dependencies and generated applications as untrusted.
- Do not put production secrets or personal data into tasks, repositories, chat or the shared disk.
- Use `--mock` when demonstrating orchestration without spending Claude quota.
- Use `--keep-alive 0` when the exposed app should disappear with the run.
- Share report URLs only with intended viewers and assume they remain usable for seven days.
- After abnormal termination, run `elves cleanup --job <job_id>` or `elves cleanup` and verify that no unexpected sandboxes remain.
