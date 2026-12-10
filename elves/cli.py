"""Elves command line interface."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from . import __version__
from .config import ConfigError, load_settings, require_archil_key, require_disk_id, update_env_disk_id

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


def _fail(message: str) -> None:
    err.print(f"[red]{message}[/red]")
    raise typer.Exit(1)


@app.command()
def init(env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file.")) -> None:
    """Create the shared "elves-workshop" disk (or verify the existing one)."""
    from .archil_client import create_workshop_disk, open_workshop_disk

    try:
        settings = load_settings(env_file)
        require_archil_key(settings)
        if settings.elves_disk_id:
            disk = open_workshop_disk(settings)
            console.print(f"Workshop disk ready: [bold]{disk.id}[/bold]")
            return
        disk_id, _ = create_workshop_disk(settings)
        update_env_disk_id(env_file, disk_id)
        console.print(f"Created workshop disk [bold]{disk_id}[/bold] and saved it as ELVES_DISK_ID in {env_file}.")
    except ConfigError as exc:
        _fail(str(exc))
    except Exception as exc:
        _fail(f"Archil error: {type(exc).__name__}: {exc}")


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
        _fail(str(exc))
        return
    run_bridge_stdio(BridgeCore(box, disk, job_id=job, agent=agent, cwd=cwd))


@app.command()
def cleanup(
    job: Optional[str] = typer.Option(None, "--job", help="Only delete sandboxes of this job."),
    env_file: Path = typer.Option(Path(".env"), "--env-file", help="Path of the .env file."),
) -> None:
    """Delete every sandbox labelled app=elves."""
    from .archil_client import cleanup_sandboxes, create_client

    try:
        settings = load_settings(env_file)
        deleted = cleanup_sandboxes(create_client(settings), job_id=job)
    except ConfigError as exc:
        _fail(str(exc))
        return
    except Exception as exc:
        _fail(f"Archil error: {type(exc).__name__}: {exc}")
        return
    console.print(f"Deleted {len(deleted)} sandbox(es).")


def _phase2(name: str) -> None:
    console.print(f"[yellow]`elves {name}` arrives in phase 2.[/yellow]")


@app.command()
def run(task: str = typer.Argument(..., help="The coding task."), elves: int = typer.Option(3, "--elves")) -> None:
    """Hand a task to Santa and a team of elves (phase 2)."""
    _phase2("run")


@app.command()
def watch(job: str = typer.Argument(..., help="Job id.")) -> None:
    """Live view of a job (phase 2)."""
    _phase2("watch")


@app.command()
def jobs() -> None:
    """List jobs on the workshop disk (phase 2)."""
    _phase2("jobs")


@app.command()
def report(job: str = typer.Argument(..., help="Job id.")) -> None:
    """Show the report of a job (phase 2)."""
    _phase2("report")
