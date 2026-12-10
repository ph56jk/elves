"""Elves command line interface."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.text import Text

from . import __version__
from .config import ConfigError, Settings, load_settings, require_archil_key, require_disk_id

app = typer.Typer(name="elves", no_args_is_help=True, help="Santa's workshop for coding agents.")
console = Console()
err = Console(stderr=True)


def _version(value: bool) -> None:
    if value:
        console.print(f"elves {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(False, "--version", callback=_version, is_eager=True, help="Show version and exit."),
) -> None:
    """Santa's workshop for coding agents."""


def _fail(message: str, *, soft_wrap: bool = False) -> None:
    err.print(Text(message, style="red"), soft_wrap=soft_wrap)
    raise typer.Exit(1)


def _interactive() -> bool:
    """True when a person can answer a question (not in CI, pipes or tests)."""
    return sys.stdin.isatty()


def _fail_friendly(exc: BaseException, prefix: str | None = None) -> None:
    """Print a short secret-safe error (and any actionable hint) instead of a traceback."""
    from .errors import format_friendly_error

    message, hint = format_friendly_error(exc)
    if prefix:
        message = f"{prefix}: {message}"
    if hint:
        message = f"{message} Hint: {hint}"
    _fail(message, soft_wrap=True)


def _checked_settings(env_file: Path) -> Settings:
    """Load settings and fail early, with the file to edit, on a missing/placeholder key or an unknown region."""
    from . import preflight

    settings = load_settings(env_file)
    preflight.check_archil_key(settings, env_file)
    preflight.check_region(settings)
    return settings


@app.command()
def init(env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file.")) -> None:
    """Create the shared "elves-workshop" disk, reuse an existing one, or verify ELVES_DISK_ID."""
    from . import preflight
    from .archil_client import create_workshop_disk, find_workshop_disks, open_workshop_disk

    try:
        settings = _checked_settings(env_file)
        if settings.elves_disk_id:
            disk = preflight.open_disk_or_explain(settings, open_workshop_disk)
            console.print(f"Workshop disk ready: [bold]{disk.id}[/bold]")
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
    except ConfigError as exc:
        _fail_friendly(exc)
    except Exception as exc:
        _fail_friendly(exc)


@app.command()
def bridge(
    job: str = typer.Option(..., "--job", help="Job id."),
    agent: str = typer.Option(..., "--agent", help="Agent name, for example elf-1."),
    sandbox: str = typer.Option(..., "--sandbox", help="Sandbox id this agent controls."),
    cwd: str = typer.Option("/work", "--cwd", help="Working directory inside the sandbox."),
    env_file: Optional[Path] = typer.Option(None, "--env-file", help="Path of the .env file."),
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
        run_bridge_stdio(BridgeCore(box, disk, job_id=job, agent=agent, cwd=cwd))
    except Exception as exc:
        _fail_friendly(exc)


@app.command()
def cleanup(
    job: Optional[str] = typer.Option(None, "--job", help="Only delete sandboxes of this job (see `elves jobs`)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask before deleting the sandboxes of every job."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Delete one job's sandboxes (--job), or every sandbox labelled app=elves, including running jobs."""
    from . import preflight
    from .archil_client import cleanup_sandboxes, create_client, list_elves_sandboxes

    question = None
    try:
        settings = _checked_settings(env_file)
        client = create_client(settings)
        if job is None and not yes and _interactive():
            boxes = list_elves_sandboxes(client)
            if not boxes:
                console.print(f"No Elves sandboxes in {settings.archil_region}.")
                return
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
        deleted, failed = cleanup_sandboxes(client, job_id=job)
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


@app.command()
def run(
    task: Optional[str] = typer.Argument(None, help="The coding task."),
    task_file: Optional[Path] = typer.Option(None, "--task-file", help="Read the coding task from a UTF-8 file."),
    best_of: int = typer.Option(
        1, "--best-of", min=1, help="Try N independent implementations and keep the best (currently unavailable)."
    ),
    elves: int = typer.Option(3, "--elves", min=1, max=10, help="Number of elves."),
    repo: Optional[str] = typer.Option(None, "--repo", help="Git URL to start from (default: a fresh repo)."),
    mock: bool = typer.Option(False, "--mock", help="Use scripted mock elves instead of Claude (no LLM calls, no Claude quota)."),
    keep_alive: int = typer.Option(30, "--keep-alive", help="Minutes Santa's sandbox (and the app) stays up."),
    timeout: int = typer.Option(1200, "--timeout", help="Per-elf brain timeout in seconds."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Hand a task to Santa and a team of elves."""
    from . import preflight
    from .orchestrator import OrchestratorError, run_job
    from .task_loader import resolve_task

    try:
        task_text = resolve_task(task, task_file)
    except (ValueError, FileNotFoundError) as exc:
        _fail(str(exc), soft_wrap=True)
        return

    if best_of > 1:
        from .best_of import fork_cost_note

        _fail(
            "--best-of is not available yet: safe integration requires orchestrator support. "
            + fork_cost_note(best_of),
            soft_wrap=True,
        )
        return

    try:
        settings = load_settings(env_file)
        preflight.check_run(settings, env_file, mock=mock)
        result = run_job(
            settings,
            task_text,
            elves=elves,
            repo_url=repo,
            mock=mock,
            keep_alive_minutes=keep_alive,
            brain_timeout=timeout,
            env_file=env_file.resolve(),
            console=console,
        )
    except (ConfigError, OrchestratorError) as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc)
        return
    console.print(
        f"Job [bold]{result.job_id}[/bold]: {result.status} in {result.duration_seconds:.0f}s"
        + (f" | app {result.app_url}" if result.app_url else "")
        + (f" | report {result.report_url}" if result.report_url else ""),
        soft_wrap=True,
    )
    if result.status != "done":
        raise typer.Exit(1)


@app.command()
def watch(
    job: str = typer.Argument(..., help="Job id."),
    interval: float = typer.Option(1.5, "--interval", help="Refresh interval in seconds."),
    once: bool = typer.Option(False, "--once", help="Print one frame and exit."),
    until_done: bool = typer.Option(False, "--until-done", help="Exit when the job finishes."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Live view of a job (reads the shared disk only)."""
    from .archil_client import open_workshop_disk
    from .watch import watch_job

    try:
        disk = open_workshop_disk(_checked_settings(env_file))
        watch_job(disk, job, interval=interval, once=once, until_done=until_done, console=console)
    except ConfigError as exc:
        _fail_friendly(exc)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        _fail_friendly(exc)


@app.command()
def jobs(env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file.")) -> None:
    """List jobs stored on the workshop disk."""
    from rich.table import Table

    from .archil_client import open_workshop_disk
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
    for j in found:
        table.add_row(
            j.job_id, j.status, j.mode, j.task[:40], (j.app_url or "-")[:36], "yes" if j.report_url else "-"
        )
    console.print(table if found else "No jobs yet.")


@app.command()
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
            console.out(render_report_markdown(collect_report_data(disk, job)), end="", highlight=False)
            return
        url = publish_report(disk, job)
    except ConfigError as exc:
        _fail_friendly(exc)
        return
    except Exception as exc:
        _fail_friendly(exc, "Could not build the report")
        return
    console.print(f"Report for [bold]{job}[/bold]: {url}", soft_wrap=True)
