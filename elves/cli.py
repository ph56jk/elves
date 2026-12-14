"""Elves command line interface."""

from __future__ import annotations

import codecs
import errno
import json
import math
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.text import Text

from . import __version__
from .bench import bench_command
from .capacity import MAX_ELVES
from .config import (
    ConfigError,
    Settings,
    load_settings,
    require_archil_key,
    require_disk_id,
)
from .hands import hands_command
from .term import FontSafeConsole, safe_text, terminal_safe


def _hide_flag_type_labels() -> None:
    """Typer 0.29 prints ``<bool>`` after every on/off flag in --help (``--no-open <bool>``), as if it took a value.

    Flags take no value, so show no type for them; options with a value keep theirs (``<path>``, ``<float>``).
    Older Typer versions have no ``display_type_rich`` and need nothing.
    """
    option = getattr(getattr(typer, "core", None), "TyperOption", None)
    show = getattr(option, "display_type_rich", None)
    if show is None or getattr(show, "_elves_flags_hidden", False):
        return

    def display_type_rich(self, ctx):
        return None if getattr(self, "is_bool_flag", False) else show(self, ctx)

    display_type_rich._elves_flags_hidden = True
    option.display_type_rich = display_type_rich


_hide_flag_type_labels()

app = typer.Typer(name="elves", no_args_is_help=False, help="Santa's workshop for coding agents.")
console = FontSafeConsole()  # a classic Windows console window gets square boxes its fonts draw (term.py)
err = FontSafeConsole(stderr=True)

# {elves} is how to type `elves` here: `uv run elves` in a clone, where it is not on PATH (preflight.elves_command).
_SETUP_NEXT_STEPS = (
    "Set ARCHIL_API_KEY in .env (in a checkout: cp .env.example .env first).",
    "Create the shared workshop disk: {elves} init.",
    'Try scripted elves on Archil: {elves} run --mock "Build a tiny app".',
)
_AFTER_INIT_NEXT_STEPS = (
    'Try scripted elves on Archil: {elves} run --mock "Build a tiny app".',
    "Watch with {elves} watch JOB_ID or the printed live dashboard URL.",
    "Inspect with {elves} report JOB_ID; pull code with {elves} pull JOB_ID.",
)


def _bundled_demo_available() -> bool:
    """True when this installation carries at least one zero-key demo recording."""
    from importlib import import_module

    try:
        snapshot = import_module("elves.snapshot")
    except ModuleNotFoundError as exc:
        if exc.name == "elves.snapshot":
            return False
        raise
    return bool(snapshot.bundled_snapshots())


def _print_next_steps(
    steps: tuple[str, str, str],
    *,
    leading_blank: bool = False,
    show_demo_step: bool = False,
    output: Console = console,
) -> None:
    from .preflight import elves_command

    elves = elves_command()
    if leading_blank:
        output.print()
    output.print(Text("What to do next:", style="bold"))
    if show_demo_step:
        output.print(safe_text(f"  0. No Archil key yet? {elves} demo"))
    for number, step in enumerate(steps, start=1):
        output.print(safe_text(f"  {number}. {step.format(elves=elves)}"))


def _version(value: bool) -> None:
    if value:
        console.print(f"elves {__version__}")
        raise typer.Exit()


def _tolerate_unencodable_output() -> None:
    """Print '?' for a character the output's code page cannot encode, instead of crashing mid-command.

    On Windows a redirected or piped stdout (``> run.log``, ``| tee``, Git Bash/mintty, CI) is cp1252 with the
    ``surrogateescape`` handler (``strict`` under PYTHONIOENCODING=cp1252), so a '→' or an emoji in an elf's commit
    subject or in Santa's plan raised UnicodeEncodeError. The encoding is kept, so ``run_progress.can_draw`` still
    picks the ASCII glyph fallbacks; a UTF-8 stream is left exactly as it is.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            encodes_everything = codecs.lookup(stream.encoding).name.startswith("utf")  # utf-8, utf-16, ...
            if not encodes_everything and stream.errors in ("strict", "surrogateescape"):
                stream.reconfigure(errors="replace")
        except (AttributeError, LookupError, TypeError, ValueError, OSError):
            pass  # no encoding or reconfigure() (a test double), or a closed stream: leave it as it is


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", callback=_version, is_eager=True, help="Show version and exit."),
) -> None:
    """Santa's workshop for coding agents."""
    _tolerate_unencodable_output()
    if os.name == "nt":
        # Windows looks for a bare program name (claude, codex, node, git) in the current directory before PATH, in
        # shutil.which and CreateProcess alike; this variable turns that off for the whole process and its children.
        # A folder pulled from a job holds agent-written files, so a committed claude.cmd must never be started.
        os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")
    if ctx.invoked_subcommand is None:
        _print_next_steps(_SETUP_NEXT_STEPS, show_demo_step=_bundled_demo_available())
        typer.echo(ctx.get_help())


def _fail(message: str, *, soft_wrap: bool = False, before_exit: Callable[[], None] | None = None) -> None:
    err.print(safe_text(message, style="red"), soft_wrap=soft_wrap)
    if before_exit is not None:
        before_exit()
    raise typer.Exit(1)


def _interactive() -> bool:
    """True when a person can answer a question (not in CI, pipes or tests)."""
    return sys.stdin.isatty()


def _fail_friendly(
    exc: BaseException, prefix: str | None = None, *, before_exit: Callable[[], None] | None = None
) -> None:
    """Print a short secret-safe error (and any actionable hint) instead of a traceback."""
    from .errors import format_friendly_error

    message, hint = format_friendly_error(exc)
    if prefix:
        message = f"{prefix}: {message}"
    if hint:
        message = f"{message} Hint: {hint}"
    _fail(message, soft_wrap=True, before_exit=before_exit)


def _parse_elves_option(value: str) -> int | str:
    cleaned = value.strip().lower()
    if cleaned == "auto":
        return "auto"
    try:
        parsed = int(cleaned, 10)
    except ValueError:
        pass
    else:
        if 1 <= parsed <= MAX_ELVES:
            return parsed
    raise ValueError(f"--elves must be between 1 and {MAX_ELVES} or 'auto'; got {value!r}.")


def _checked_settings(env_file: Path) -> Settings:
    """Load settings and fail early, with the file to edit, on a missing/placeholder key or an unknown region."""
    from . import preflight

    settings = load_settings(env_file)
    preflight.check_archil_key_or_point_at_demo(settings, env_file)
    preflight.check_region(settings)
    return settings


@app.command(rich_help_panel="Start")
def demo(
    snapshot: Optional[Path] = typer.Argument(
        None,
        help=(
            "A job snapshot from `elves export`, a folder of them, or part of a bundled recording's name: "
            "`north-pole` is real Run #10 (6 elves, the default), `secret-santa` real Run #8 (3 elves)."
        ),
    ),
    speed: Optional[float] = typer.Option(
        None, "--speed", help="Replay speed multiplier (default: play the whole run in about 30 seconds)."
    ),
    no_replay: bool = typer.Option(False, "--no-replay", help="Skip the animated replay; print the final dashboard frame."),
    report_path: Path = typer.Option(
        Path("elves-demo-report.html"), "--report", help="Where to write the HTML report (a file, or a folder to put it in)."
    ),
    no_open: bool = typer.Option(False, "--no-open", help="Do not open the report in a browser."),
    pull_dest: Optional[Path] = typer.Option(
        None, "--pull", help="Also import the code the elves wrote from the recorded git bundle into this folder."
    ),
) -> None:
    """Start here: replay a recorded real run offline. No Archil key, no sandboxes, no LLM calls."""
    from .demo import DemoError, run_demo
    from .snapshot import (
        SnapshotError,
        bundled_snapshot_names,
        bundled_snapshots,
        find_bundled_snapshot,
        load_snapshot,
        resolve_snapshot_path,
    )

    if speed is not None and (not math.isfinite(speed) or speed <= 0):
        _fail("--speed must be a positive number.", soft_wrap=True)
        return
    if snapshot is None:
        bundled = bundled_snapshots()
        if not bundled:
            _fail(
                "No recorded run is bundled with this copy of Elves. Export one from your workshop disk with "
                "`elves export JOB` (needs ARCHIL_API_KEY) and pass the file: `elves demo FILE`.",
                soft_wrap=True,
            )
            return
        snapshot = bundled[0]
        source_label = f"bundled recording {snapshot.name}"
    elif not snapshot.exists() and snapshot.name == str(snapshot):  # a bare name such as `secret-santa`
        try:
            found = find_bundled_snapshot(str(snapshot))
        except SnapshotError as exc:
            _fail(str(exc), soft_wrap=True)
            return
        if found is None:
            names = ", ".join(bundled_snapshot_names()) or "none"
            _fail(f"{snapshot} is neither a file nor a folder, nor part of a bundled recording's name ({names}).", soft_wrap=True)
            return
        snapshot = found
        source_label = f"bundled recording {snapshot.name}"
    else:
        try:
            snapshot = resolve_snapshot_path(snapshot)  # a folder such as elves/demo_data plays its newest recording
        except SnapshotError as exc:
            _fail(str(exc), soft_wrap=True)
            return
        source_label = str(snapshot)
    try:
        recorded = load_snapshot(snapshot)
        run_demo(
            recorded,
            console=console,
            source_label=source_label,
            speed=speed,
            replay=not no_replay,
            report_path=report_path,
            open_browser=not no_open and _interactive(),
            pull_dest=pull_dest,
        )
    except (SnapshotError, DemoError) as exc:
        _fail(str(exc), soft_wrap=True)
    except Exception as exc:
        if _stdout_gone():  # `elves demo | head`: the reader left, so there is nobody to explain anything to
            raise typer.Exit(1) from None
        _fail_friendly(exc, "Could not play the demo")


def _closed_pipe(error: BaseException) -> bool:
    """``error``, raised by a write to stdout, says that the reader of its pipe left: EPIPE (BrokenPipeError), or
    EINVAL while stdout is a pipe (on Windows, a write to a pipe whose reader has gone; BrokenPipeError for a write
    still pending as it leaves). On a file, EINVAL is a write error like any other. Ask before stdout may have been
    pointed at the null device."""
    if not isinstance(error, OSError) or error.errno not in (errno.EPIPE, errno.EINVAL):
        return False
    if error.errno == errno.EPIPE:
        return True
    try:
        return stat.S_ISFIFO(os.fstat(sys.stdout.fileno()).st_mode)
    except (OSError, ValueError):
        return False


def _stdout_gone(closed_pipe: bool = False) -> bool:
    """True when stdout can no longer be written: a write's error said that its pipe closed (``closed_pipe``; an
    unbuffered stdout drops what it could not write, so a flush then succeeds), or a flush fails. Later writes then
    go to the null device."""
    if not closed_pipe:
        try:
            sys.stdout.flush()
            return False
        except (OSError, ValueError):
            pass
    try:  # keep the interpreter's final flush from printing "Exception ignored ... BrokenPipeError" (and exit 120)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError):
        pass
    return True


def _print_after_the_run(print_it: Callable[[], None]) -> tuple[bool, Exception | None]:
    """Call ``print_it``, which writes to stdout once a run has finished: ``(the reader left, error to warn about)``.

    A reader that left (a pager quit, a ``head -n`` that ended inside the summary) is no failed run. On Linux and
    macOS Rich answers the closed pipe itself: it mutes ``console``, points stdout at the null device and raises
    SystemExit(1). On Windows the write raises OSError EINVAL (or BrokenPipeError, for a write still pending as the
    reader leaves; Rich answers that one), which Rich lets through. Either way ``console`` ends muted and stdout is
    gone. A stdout that fails otherwise (a full disk under ``> run.log``, an I/O error, EINVAL on a file) has a reader
    still there: its error is returned for a warning, as is any other error. When its buffer cannot be flushed either,
    it is muted and sent to the null device too (an unbuffered one has nothing left to flush). Rich keeps what it
    could not write and writes it again on its next print, so after such an error nothing more may go to
    ``console``."""
    was_quiet = console.quiet
    try:
        print_it()
    except SystemExit:
        if was_quiet or not console.quiet:
            raise
        return True, None
    except Exception as exc:
        closed_pipe = _closed_pipe(exc)  # asked first: stdout may go to the null device next
        if (console.quiet and not was_quiet) or _stdout_gone(closed_pipe):
            console.quiet = True  # stdout cannot be written any more: drop the rest of it
            if isinstance(exc, OSError) and not closed_pipe:
                return False, exc  # a full disk, say: tell the reader on stderr why the output stops
            return True, None
        return False, exc
    return False, None


@app.command(rich_help_panel="Start")
def init(env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file.")) -> None:
    """Create the shared "elves-workshop" disk, reuse an existing one, or verify ELVES_DISK_ID."""
    from . import preflight
    from .archil_client import create_workshop_disk, find_workshop_disks, open_workshop_disk

    key_error = False
    try:
        settings = load_settings(env_file)
        try:
            preflight.check_archil_key(settings, env_file)
        except ConfigError:
            key_error = True
            raise
        preflight.check_region(settings)
        if settings.elves_disk_id:
            disk = preflight.open_disk_or_explain(settings, open_workshop_disk)
            console.print(f"Workshop disk ready: [bold]{disk.id}[/bold]")
            _print_next_steps(_AFTER_INIT_NEXT_STEPS, leading_blank=True)
            return
        existing = preflight.pick_workshop_disk(find_workshop_disks(settings), settings.archil_region)
        if existing is not None:
            disk_id = existing.id
            console.print(
                f"Found the existing workshop disk [bold]{disk_id}[/bold] in {settings.archil_region}; reusing it."
            )
        else:
            disk_id, _ = create_workshop_disk(settings)
            console.print(f"Created workshop disk [bold]{disk_id}[/bold] in {settings.archil_region}.")
        preflight.save_disk_id(env_file, disk_id)
        console.print(f"Saved it as ELVES_DISK_ID in {env_file}.", soft_wrap=True)
        _print_next_steps(_AFTER_INIT_NEXT_STEPS, leading_blank=True)
    except ConfigError as exc:
        _fail_friendly(
            exc,
            before_exit=(
                lambda: _print_next_steps(
                    _SETUP_NEXT_STEPS,
                    leading_blank=True,
                    show_demo_step=_bundled_demo_available(),
                    output=err,
                )
                if key_error
                else None
            ),
        )
    except Exception as exc:
        _fail_friendly(exc)


@app.command(hidden=True)
def bridge(
    job: str = typer.Option(..., "--job", help="Job id."),
    agent: str = typer.Option(..., "--agent", help="Agent name, for example elf-1."),
    sandbox: str = typer.Option(..., "--sandbox", help="Sandbox id this agent controls."),
    cwd: str = typer.Option("/work", "--cwd", help="Working directory inside the sandbox."),
    env_file: Optional[Path] = typer.Option(None, "--env-file", help="Path of the .env file."),
    team: str = typer.Option("", "--team", help="Comma-separated agent names that @mentions may use."),
    read_only: bool = typer.Option(
        False, "--read-only", help="Expose only read-only review tools (no bash, write_file, or edit_file)."
    ),
) -> None:
    """Run the MCP stdio bridge for one agent (started by Claude Code, not by hand)."""
    from .archil_client import create_client, open_workshop_disk
    from .bridge import BridgeCore, run_bridge_stdio

    try:
        settings = load_settings(env_file)
        require_archil_key(settings)
        require_disk_id(settings)
        client = create_client(settings)
        disk = open_workshop_disk(settings)
        box = client.sandboxes.get(sandbox)
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc)
        return
    try:
        roster = [name for name in team.split(",") if name] or None
        run_bridge_stdio(BridgeCore(box, disk, job_id=job, agent=agent, cwd=cwd, team=roster), read_only=read_only)
    except Exception as exc:
        _fail_friendly(exc)


@app.command(rich_help_panel="Tools")
def cleanup(
    job: Optional[str] = typer.Option(None, "--job", help="Only delete sandboxes of this job (see `elves jobs`)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask before deleting the sandboxes of every job."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Delete one job's sandboxes (--job), or every sandbox labelled app=elves, including running jobs."""
    from . import preflight
    from .archil_client import cleanup_sandboxes, create_client, list_elves_sandboxes

    question = None
    confirmed: set[str] | None = None  # the sandboxes the question lists
    try:
        settings = _checked_settings(env_file)
        client = create_client(settings)
        if job is None and not yes and _interactive():
            boxes = list_elves_sandboxes(client)
            if not boxes:
                console.print(f"No Elves sandboxes in {settings.archil_region}.")
                return
            confirmed = {box.id for box in boxes}
            question = (
                f"Delete {preflight.describe_sandboxes(boxes)} in {settings.archil_region}? "
                "This also stops running jobs and live demo apps"
            )
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc)
        return
    if question is not None:
        typer.confirm(question, abort=True)
    try:
        if confirmed is None:
            deleted, failed = cleanup_sandboxes(client, job_id=job)
        else:  # exactly what the user confirmed: a run started while the question waited is not part of the answer
            deleted, failed = cleanup_sandboxes(client, job_id=job, only_ids=confirmed)
    except Exception as exc:
        _fail_friendly(exc)
        return
    if deleted or failed:
        console.print(f"Deleted {len(deleted)} sandbox(es).")
    else:
        scope = f"app=elves, job={job}" if job else "app=elves"
        console.print(f"Deleted 0 sandbox(es): none labelled {scope} in {settings.archil_region}.", soft_wrap=True)
    if failed:
        _fail(
            f"Could not delete {len(failed)} sandbox(es): {', '.join(failed)}. Run the command again in a minute; "
            "Archil deletes them when their TTL ends in any case.",
            soft_wrap=True,
        )


@app.command(rich_help_panel="Start")
def run(
    task: Optional[str] = typer.Argument(None, help="The coding task."),
    task_file: Optional[Path] = typer.Option(None, "--task-file", help="Read the coding task from a UTF-8 file."),
    issue: Optional[str] = typer.Option(None, "--issue", help="Fetch a public GitHub issue URL as the task."),
    elves: str = typer.Option("auto", "--elves", help="Number of elves (1-19) or 'auto' for Santa to decide."),
    team: Optional[str] = typer.Option(None, "--team", help="Comma-separated brain team spec, e.g. claude:2,codex:2."),
    santa: str = typer.Option("claude", "--santa", help="Planner brain to use for Santa.", hidden=True),
    allow_contained: bool = typer.Option(False, "--allow-contained", help="Allow brains classified as contained instead of isolated."),
    no_qa: bool = typer.Option(False, "--no-qa", help="Skip the post-showtime automated QA verification loop."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Git URL to start from (default: a fresh repo)."),
    mock: bool = typer.Option(False, "--mock", help="Use scripted mock elves instead of Claude (no LLM calls, no Claude quota)."),
    keep_alive: int = typer.Option(30, "--keep-alive", help="Minutes Santa's sandbox (and the app) stays up."),
    timeout: int = typer.Option(1200, "--timeout", help="Per-elf brain timeout in seconds."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
    no_keep_awake: bool = typer.Option(
        False, "--no-keep-awake", help="Do not inhibit laptop sleep while waiting on the run."
    ),
    notify: Optional[str] = typer.Option(
        None,
        "--notify",
        help="Send a completion alert to 'ntfy:<topic>' or 'telegram' (off by default).",
    ),
    review: bool = typer.Option(
        False,
        "--review",
        help="Run a cross-brain read-only branch review before merging (off by default).",
    ),
) -> None:
    """Hand a task to Santa and a team of elves."""
    from . import preflight
    from .issue_loader import IssueLoadError, fetch_github_issue, format_issue_as_task
    from .orchestrator import OrchestratorError, run_job
    from .task_loader import resolve_task

    if issue is not None:
        if task is not None or task_file is not None:
            _fail("Pass exactly one task source: --issue cannot be combined with inline task or --task-file.", soft_wrap=True)
            return
    else:
        try:
            task_text = resolve_task(task, task_file)
        except (ValueError, FileNotFoundError) as exc:
            message = str(exc)
            if isinstance(exc, ValueError):
                if task is None and task_file is None:
                    message += ' Hint: Pass a task description, --task-file PATH, or --issue URL (e.g. `uv run elves run "Build a todo API"`).'
                elif task is not None and not task.strip():
                    message += " Hint: Pass a non-empty task description, --task-file PATH, or --issue URL."
            _fail(message, soft_wrap=True)
            return

    try:
        parsed_elves = _parse_elves_option(elves)
    except ValueError as exc:
        _fail(str(exc), soft_wrap=True)
        return

    from . import notify as notify_mod

    notify_target = None
    if notify is not None:
        try:
            notify_target = notify_mod.parse_notify_target(notify)
        except ValueError as exc:
            _fail(str(exc), soft_wrap=True)
            return

    if repo is not None:
        from .repo_inspect import validate_repo_url

        try:
            repo = validate_repo_url(repo)
        except ValueError as exc:
            _fail(str(exc), soft_wrap=True)
            return

    try:
        if notify_target is not None and notify_target.kind == "telegram":
            notify_mod.resolve_telegram_credentials(env_file=env_file)
        settings = load_settings(env_file)
        preflight.check_run(settings, env_file, mock=mock)
    except Exception as exc:
        _fail_friendly(exc)
        return

    # Only once every local check passed: --issue costs a GitHub API request (unauthenticated, rate limited).
    source_issue: dict | None = None
    if issue is not None:
        try:
            loaded_issue = fetch_github_issue(issue)
        except IssueLoadError as exc:
            _fail(str(exc), soft_wrap=True)
            return
        task_text = format_issue_as_task(loaded_issue)
        source_issue = loaded_issue.to_metadata(repo_url=repo)
        if repo is None:
            console.print(safe_text(f"Tip: pass --repo {loaded_issue.repo_url} to start from that repository.", style="dim"), soft_wrap=True)

    from .archil_client import redact_secrets
    from .keep_awake import keep_awake
    from .run_summary import print_run_summary

    with keep_awake(
        "Elves run waiting on agents and Archil sandboxes",
        enabled=not no_keep_awake,
        # The message quotes the inhibitor's own stderr: print it literally, never as Rich markup.
        on_warning=lambda msg: err.print(Text.assemble(("Warning:", "yellow"), " ", terminal_safe(msg)), soft_wrap=True),
    ):
        try:
            result = run_job(
                settings,
                task_text,
                elves=parsed_elves,
                team=team,
                santa_brain=santa,
                allow_contained=allow_contained,
                enable_qa=not no_qa,
                repo_url=repo,
                mock=mock,
                keep_alive_minutes=keep_alive,
                brain_timeout=timeout,
                env_file=env_file.resolve(),
                console=console,
                source_issue=source_issue,
                enable_review=review,
            )
        except (ConfigError, OrchestratorError) as exc:
            _fail_friendly(exc)
            return
        except Exception as exc:
            _fail_friendly(exc)
            return
        # Still inside the keep-awake block: an idle laptop must not sleep before the summary is printed and
        # the alert (the one network call a walk-away user is waiting for) has gone out. Outside run_job's handler:
        # failing to print the summary is no failed Archil or brain run, so it gets no "try again" hint (a paid
        # rerun), and the alert still goes out first.
        stdout_gone, summary_error = _print_after_the_run(
            lambda: print_run_summary(console, result, show_qr=_interactive())
        )
        if notify_target is not None:
            try:
                notify_mod.send_notification(notify_target, result, env_file=env_file)
            except KeyboardInterrupt:  # Ctrl+C on a hung alert skips it, like a failed delivery: same exit status
                err.print(
                    safe_text(f"Warning: {notify_target.display} notification skipped (interrupted).", style="yellow"),
                    soft_wrap=True,
                )
            except Exception as exc:
                err.print(
                    safe_text(
                        f"Warning: could not send {notify_target.display} notification ({redact_secrets(str(exc))}).",
                        style="yellow",
                    ),
                    soft_wrap=True,
                )
            else:
                sent = safe_text(f"Sent completion alert via {notify_target.display}.", style="dim")
                sent_error = summary_error  # then stdout's console would write what it could not write again, and fail
                if sent_error is None and not stdout_gone:
                    stdout_gone, sent_error = _print_after_the_run(lambda: console.print(sent))
                if sent_error is not None:
                    err.print(sent)
    if stdout_gone:
        raise typer.Exit(1)  # the reader left: nobody to tell anything more, as for `elves demo | head`
    if summary_error is not None:
        err.print(
            safe_text(
                f"Warning: could not print the run summary ({type(summary_error).__name__}: "
                f"{redact_secrets(str(summary_error))}); the run itself finished: {result.status}.",
                style="yellow",
            ),
            soft_wrap=True,
        )
    if result.status != "done":
        raise typer.Exit(1)


app.command(name="bench", rich_help_panel="Tools")(bench_command)  # options and help live in elves/bench.py


@app.command(rich_help_panel="Watch")
def watch(
    job: str = typer.Argument(..., help="Job id."),
    interval: float = typer.Option(1.5, "--interval", help="Refresh interval in seconds."),
    once: bool = typer.Option(False, "--once", help="Print one frame and exit."),
    until_done: bool = typer.Option(False, "--until-done", help="Exit when the job finishes."),
    replay: bool = typer.Option(False, "--replay", help="Replay a finished job chronologically from recorded disk timestamps."),
    speed: float = typer.Option(20.0, "--speed", help="Playback speed multiplier when using --replay."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Live view (or timestamped `--replay`) of a job, reading the shared disk only."""
    from .archil_client import open_workshop_disk
    from .watch import replay_job, watch_job

    if not math.isfinite(interval) or interval <= 0:
        _fail("--interval must be a positive number.", soft_wrap=True)
        return
    if not math.isfinite(speed) or speed <= 0:
        _fail("--speed must be a positive number.", soft_wrap=True)
        return
    if replay and once:
        _fail("--replay cannot be combined with --once.", soft_wrap=True)
        return

    try:
        disk = open_workshop_disk(_checked_settings(env_file))
        if replay:
            replay_interval = 0.25 if interval == 1.5 else interval
            replay_job(disk, job, speed=speed, interval=replay_interval, console=console)
        else:
            watch_job(disk, job, interval=interval, once=once, until_done=until_done, console=console)
    except ConfigError as exc:
        _fail_friendly(exc)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        _fail_friendly(exc)


@app.command(rich_help_panel="Watch")
def jobs(env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file.")) -> None:
    """List jobs stored on the workshop disk."""
    from rich.table import Table

    from .archil_client import open_workshop_disk
    from .term import encodable
    from .workshop import list_jobs

    try:
        found = list_jobs(open_workshop_disk(_checked_settings(env_file)))
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc)
        return
    table = Table("Job", "Status", "Mode", "Task", "App", "Report")
    table.columns[0].no_wrap = True

    def cell(value: str) -> Text:  # literal, and writable on a cp1252 pipe (Rich makes only its borders ASCII)
        return safe_text(encodable(value, console.encoding))

    for j in found:
        table.add_row(  # meta.json is writable from every sandbox of the job: print it literally
            cell(j.job_id),
            cell(j.status),
            cell(j.mode),
            cell(j.task[:40]),
            cell((j.app_url or "-")[:36]),
            "yes" if j.report_url else "-",
        )
    console.print(table if found else "No jobs yet.")


@app.command(rich_help_panel="Start")
def doctor(
    brains: Optional[str] = typer.Option(None, "--brains", help="Comma-separated brains to check (default: enabled brains)."),
    offline: bool = typer.Option(False, "--offline", help="Check CLI install, env filtering, and auth only without Archil probes."),
    json_output: bool = typer.Option(False, "--json", help="Print the doctor report as JSON."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Verify brain isolation, auth safety, and sandbox bridge readiness."""
    brain_list = None
    if brains is not None:
        if not brains.strip():
            _fail("--brains must not be empty.", soft_wrap=True)
            return
        brain_list = [item.strip() for item in brains.split(",")]
        if any(not item for item in brain_list):
            _fail("--brains must not contain empty entries.", soft_wrap=True)
            return

    try:
        if offline:
            settings = load_settings(env_file)
        else:
            settings = _checked_settings(env_file)
            require_disk_id(settings)
        from .doctor import doctor_next_steps, doctor_ready, format_doctor_table, run_doctor

        report = run_doctor(
            settings,
            brains=brain_list,
            offline=offline,
            env_file=env_file.resolve() if env_file.exists() else None,
        )
        if json_output:
            console.out(json.dumps(report.to_dict(), indent=2), highlight=False)
        else:
            console.print(format_doctor_table(report))
            for step in doctor_next_steps(report):
                console.print(Text(f"- {step}"), soft_wrap=True)
        if not doctor_ready(report, brains_explicit=brain_list is not None):
            raise typer.Exit(1)
    except typer.Exit:
        raise
    except Exception as exc:
        _fail_friendly(exc)


@app.command(rich_help_panel="Results")
def report(
    job: str = typer.Argument(..., help="Job id."),
    markdown: bool = typer.Option(False, "--markdown", help="Print the report as Markdown instead of publishing HTML."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Rebuild report.html for a job, or print report.md content with --markdown."""
    from .archil_client import open_workshop_disk
    from .report import collect_report_data, publish_report
    from .report_md import render_report_markdown

    try:
        disk = open_workshop_disk(_checked_settings(env_file))
        if markdown:
            console.out(terminal_safe(render_report_markdown(collect_report_data(disk, job))), end="", highlight=False)
            return
        url = publish_report(disk, job)
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not build the report")
        return
    console.print(f"Report for [bold]{job}[/bold]: {url}", soft_wrap=True)


@app.command(rich_help_panel="Results")
def receipts(
    job: str = typer.Argument(..., help="Job id."),
    json_output: bool = typer.Option(False, "--json", help="Print claim receipts as JSON."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Verify agent chat and board claims against stored disk and git bundle truth."""
    from .archil_client import open_workshop_disk
    from .pull import validate_job_id
    from .receipts import format_receipts_table, inspect_bundle_facts, verify_job_receipts
    from .report import collect_report_data

    try:
        validate_job_id(job)
    except ValueError as exc:
        _fail(str(exc), soft_wrap=True)
        return
    try:
        disk = open_workshop_disk(_checked_settings(env_file))
        data = collect_report_data(disk, job)
        verified_report = data.receipts or verify_job_receipts(
            data, bundle_facts=inspect_bundle_facts(disk, job)
        )
        if verified_report.error:  # the report's fallback hid a failure; here it must not read as "no claims"
            verified_report = verify_job_receipts(data, bundle_facts=inspect_bundle_facts(disk, job))
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not inspect receipts")
        return
    # Not meta.json alone: jobs from older versions have none, so any stored record or the bundle counts, and before
    # saying "not found" one listing confirms the job's folder is empty (it may hold only objects reports do not read).
    records = (data.task, data.plan, data.summary, data.board, data.chat, data.tool_logs)
    if data.meta is None and not any(records) and not verified_report.bundle_inspected:
        from .workshop import job_prefix

        try:
            listing = disk.list_objects(f"{job_prefix(job)}/")
        except Exception as exc:
            _fail_friendly(exc, "Could not inspect receipts")
            return
        if not listing.objects and not listing.common_prefixes:
            _fail(
                f"Job {job} was not found on the workshop disk (no metadata or records). "
                "Run `elves jobs` to list the stored jobs.",
                soft_wrap=True,
            )
            return

    if json_output:
        console.out(json.dumps(verified_report.to_dict(), indent=2), highlight=False)
        return
    if verified_report.total == 0:
        console.print(safe_text(f"No verifiable claims recorded for job {job}."), soft_wrap=True)
        return
    console.print(format_receipts_table(verified_report))
    console.print(safe_text(verified_report.summary_line(), style="dim"), soft_wrap=True)


@app.command(rich_help_panel="Watch")
def say(
    job: str = typer.Argument(..., help="Running job id."),
    message: str = typer.Argument(..., help="Message for the elves (@elf-N, @santa, @all)."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Send a high-priority operator message into a running job's shared chat."""
    from .archil_client import open_workshop_disk
    from .say import post_human_message

    try:
        disk = open_workshop_disk(_checked_settings(env_file))
        posted = post_human_message(disk, job, message)
    except (ConfigError, ValueError) as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not send message")
        return
    console.print(safe_text(f"Posted to {job} as {posted.agent} at {posted.ts_ms}."), soft_wrap=True)
    # Secret redaction also catches ordinary words ("bearer authentication"): say so, without echoing the text.
    # sanitize_say_message is redact_secrets(terminal_safe(text)).strip(), so this differs only where redaction acted.
    if posted.message != terminal_safe(message).strip():
        console.print(
            safe_text("Note: part of your message looked like a secret and was stored as [REDACTED].", style="yellow"),
            soft_wrap=True,
        )


@app.command(rich_help_panel="Results")
def pull(
    job: str = typer.Argument(..., help="Job id."),
    dest: Optional[Path] = typer.Argument(None, help="Destination directory (default: ./<job-id>)."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Import finished code from the Archil disk git bundle without running any agent code locally."""
    from .archil_client import open_workshop_disk
    from .pull import pull_job

    try:
        pulled = pull_job(open_workshop_disk(_checked_settings(env_file)), job, dest=dest)
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not pull the job repository")
        return
    console.print(
        safe_text(
            f"Pulled job {pulled.job_id} -> {pulled.dest} ({pulled.commits} commit(s), "
            f"{len(pulled.branches)} branch(es), {pulled.bundle_bytes} bytes).",
            style="bold green",
        ),
        soft_wrap=True,
    )
    # Branch names and commit subjects were written by agents: strip terminal control sequences (OSC 52 etc.).
    if pulled.branches:
        console.print(safe_text("Branches: " + ", ".join(pulled.branches)), soft_wrap=True)
    if pulled.graph:
        console.print(safe_text(pulled.graph), soft_wrap=False)
    for warning in pulled.warnings:
        console.print(safe_text(f"Warning: {warning}", style="yellow"), soft_wrap=True)
    if pulled.patch_notes_path is not None:
        console.print(safe_text(f"Patch notes: {pulled.patch_notes_path}"), soft_wrap=True)
    console.print(
        Text("Security: zero agent code was executed locally; imported from Archil disk git bundle.", style="dim"),
        soft_wrap=True,
    )


@app.command(rich_help_panel="Watch")
def ps(
    job: Optional[str] = typer.Option(None, "--job", help="Only list sandboxes of this job."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """List active Elves sandboxes labelled app=elves on Archil."""
    from rich.table import Table

    from .archil_client import create_client, list_elves_sandboxes

    try:
        settings = _checked_settings(env_file)
        boxes = list_elves_sandboxes(create_client(settings), job_id=job)
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc)
        return
    if not boxes:
        scope = f"app=elves, job={job}" if job else "app=elves"
        console.print(f"No sandboxes labelled {scope} in {settings.archil_region}.", soft_wrap=True)
        return
    table = Table("Name", "Sandbox ID", "Job", "Agent", "Status", "TTL")
    for box in boxes:
        labels = getattr(box, "labels", None) or getattr(box, "kwargs", {}).get("labels", {}) or {}
        ttl = getattr(box, "max_ttl_seconds", None)
        table.add_row(
            str(getattr(box, "name", "") or "-"),
            str(getattr(box, "id", "") or "-"),
            str(labels.get("job", "-")),
            str(labels.get("agent", "-")),
            str(getattr(box, "status", None) or "-"),
            f"{ttl}s" if ttl is not None else "-",
        )
    console.print(table)


@app.command(rich_help_panel="Watch")
def disk(
    job: str = typer.Argument(..., help="Job id."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Show the job's object layout on the shared Archil workshop disk."""
    from .archil_client import open_workshop_disk
    from .archil_ledger import build_archil_ledger, format_archil_ledger_line, list_job_objects
    from .run_progress import can_draw
    from .term import encodable
    from .workshop import render_disk_tree

    try:
        workshop_disk = open_workshop_disk(_checked_settings(env_file))
        objects, truncated = list_job_objects(workshop_disk, job)
        ledger = build_archil_ledger(workshop_disk, job, objects=objects, listing_truncated=truncated)
        # Box glyphs only where the console can encode them: on Windows a pipe or redirect is usually cp1252
        tree = render_disk_tree(workshop_disk, job, ascii_only=not can_draw(console, "├─└│"))
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not inspect workshop disk")
        return
    console.print(safe_text(encodable(format_archil_ledger_line(ledger), console.encoding), style="bold"))
    # Object keys are file names agents chose: print them literally, with ? for what the console cannot encode
    console.print(safe_text(encodable(tree, console.encoding)), soft_wrap=False)


app.command(name="hands", rich_help_panel="Tools")(hands_command)


@app.command(name="export", rich_help_panel="Results")
def export_job(
    job: str = typer.Argument(..., help="Job id (see `elves jobs`)."),
    out: Optional[str] = typer.Argument(
        None,
        help="Snapshot file to write, or a folder to put it in; a trailing / creates the folder "
        "(default: ./<job>.snapshot.json.gz).",
    ),
    note: str = typer.Option("", "--note", help="A short note stored in the snapshot and shown by `elves demo`."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Save a finished job from the workshop disk to one file for `elves demo` (reads the disk only)."""
    from .archil_client import open_workshop_disk
    from .snapshot import SnapshotError, default_snapshot_name, export_job_snapshot, write_snapshot

    try:
        settings = _checked_settings(env_file)
        target = Path(out) if out else Path(default_snapshot_name(job))
        # `elves export JOB elves/demo_data` writes <job>.snapshot.json.gz inside it; `exports/` creates the folder first
        if target.is_dir() or (out or "").endswith(("/", "\\")):
            target = target / default_snapshot_name(job)
        recorded = export_job_snapshot(
            open_workshop_disk(settings), job, source={"region": settings.archil_region}, note=note
        )
        size = write_snapshot(recorded, target)
    except (ConfigError, SnapshotError) as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not export the job")
        return
    skipped = sum(recorded.skipped.values())
    console.print(
        safe_text(
            f"Exported {job}: {len(recorded.objects)} object(s), {recorded.total_bytes} bytes -> {target} ({size} bytes"
            f" compressed{f'; left out {skipped} repo.git object(s), the git bundle keeps the history' if skipped else ''}).",
            style="bold green",
        ),
        soft_wrap=True,
    )
    console.print(safe_text(f"Replay it anywhere, no key needed: elves demo {target}", style="dim"), soft_wrap=True)

