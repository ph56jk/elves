"""Derive a per-job ledger of Archil operations from the state recorded on the workshop disk.

The disk is the only complete artifact old jobs leave behind. It does not record every SDK call the orchestrator made,
so the ledger is deliberately split into exact facts (sandboxes, object bytes, exposed endpoints, share links) and
minimum bridge-operation counts derived from the audited tool log. UI text must keep that distinction visible.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urlsplit

from .models import LogEvent
from .workshop import (
    MAX_LOG_BYTES,
    job_prefix,
    listed_size,
    read_job_meta,
    read_object,
    read_result,
)

# Minimum sandbox.exec count implied by one successful audited bridge call of each type. read_file/edit_file use one
# exec for the symlink scan and one for the bounded download helper; write_file itself uses files.upload_file instead.
# exec_with_retry may add repetitions, and orchestrator setup/merge/test execs are outside these logs, so the total is
# a lower bound rather than a claim of exact API billing operations.
_EXEC_WEIGHTS = {
    "bash": 1,
    "read_file": 2,
    "edit_file": 2,
    "list_files": 1,
    "grep": 1,
}
_UPLOAD_TOOLS = {"write_file", "edit_file"}


@dataclass(frozen=True)
class ArchilLedger:
    """Operations and resources evidenced by one job's recorded metadata, logs, summary and disk objects."""

    sandboxes_total: int = 0
    sandboxes_created: int | None = None
    sandboxes_forked: int | None = None
    execs: int = 0
    uploads: int = 0
    disk_objects: int = 0
    disk_bytes: int = 0
    disk_truncated: bool = False
    ports_exposed: int = 0
    ports: tuple[int, ...] = ()
    share_links: int = 0


def _nonnegative_int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _noun(count: int, singular: str) -> str:
    if count == 1:
        return f"{count} {singular}"
    suffix = "es" if singular.endswith(("s", "x", "ch", "sh")) else "s"
    return f"{count} {singular}{suffix}"


def format_bytes(size: int) -> str:
    """Human-readable binary byte count, matching the disk tree's compact style."""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def list_job_objects(disk: Any, job_id: str) -> tuple[list[Any], bool]:
    """Objects under ``jobs/<job_id>/`` and whether Archil says the listing was truncated."""
    listing = disk.list_objects(f"{job_prefix(job_id)}/", recursive=True)
    return list(getattr(listing, "objects", None) or []), bool(getattr(listing, "is_truncated", False))


def _sandbox_counts(meta: Any, summary: dict[str, Any]) -> tuple[int, int | None, int | None]:
    usages = getattr(meta, "sandboxes", None) if meta is not None else None
    total = len(usages) if usages else 0
    if not total:
        raw_usage = summary.get("sandbox_usage")
        if isinstance(raw_usage, (list, tuple)):
            total = len(raw_usage)
    if not total:
        total = _nonnegative_int(summary.get("sandboxes_used"))

    spawn_mode = str(summary.get("spawn_mode") or "")
    if not total or spawn_mode not in {"create", "fork"}:
        return total, None, None
    if spawn_mode == "create":
        return total, total, 0
    return total, 1, max(0, total - 1)


def _event_operation_counts(event: Any) -> tuple[int, int]:
    if getattr(event, "kind", "tool") != "tool":
        return 0, 0
    tool = str(getattr(event, "tool", "") or "")
    execs = _EXEC_WEIGHTS.get(tool, 0)
    if tool == "chat_say":
        args = getattr(event, "args", {})
        if isinstance(args, dict) and args.get("attach_commit") is True:
            execs += 1
    # A failed write/edit may have been rejected before any upload call; only a successful audited call proves one.
    uploads = int(tool in _UPLOAD_TOOLS and getattr(event, "ok", True) is not False)
    return execs, uploads


def _operation_counts(tool_logs: dict[str, list[Any]]) -> tuple[int, int]:
    execs = 0
    uploads = 0
    for events in tool_logs.values():
        for event in events:
            event_execs, event_uploads = _event_operation_counts(event)
            execs += event_execs
            uploads += event_uploads
    return execs, uploads


def _operation_counts_from_objects(disk: Any, job_id: str, objects: list[Any]) -> tuple[int, int]:
    """Count audited operations one log object at a time, without materializing every event for ``elves disk``."""
    prefix = f"{job_prefix(job_id)}/logs/"
    execs = 0
    uploads = 0
    for obj in objects:
        key = str(getattr(obj, "key", "") or "")
        if not key.startswith(prefix) or not key.endswith(".jsonl"):
            continue
        try:
            raw = read_object(disk, key, MAX_LOG_BYTES, size=listed_size(obj)).decode("utf-8", "replace")
        except Exception:
            continue
        for line in raw.splitlines():
            try:
                event = LogEvent.model_validate(json.loads(line))
            except Exception:
                continue
            event_execs, event_uploads = _event_operation_counts(event)
            execs += event_execs
            uploads += event_uploads
    return execs, uploads


def _http_url(value: Any) -> SplitResult | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return parsed


def _port_number(parsed: SplitResult) -> int | None:
    host = parsed.hostname or ""
    prefix = host.split("-", 1)[0]
    if prefix.isascii() and prefix.isdigit():
        return int(prefix)
    return None


def _port_counts(meta: Any, summary: dict[str, Any]) -> tuple[int, tuple[int, ...]]:
    values = [
        summary.get("app_url"),
        summary.get("dashboard_url"),
        getattr(meta, "app_url", None) if meta is not None else None,
        getattr(meta, "dashboard_url", None) if meta is not None else None,
    ]
    endpoints: dict[str, SplitResult] = {}
    for value in values:
        parsed = _http_url(value)
        if parsed is not None:
            endpoints[str(parsed.hostname).lower()] = parsed
    numbers = sorted({number for number in (_port_number(parsed) for parsed in endpoints.values()) if number is not None})
    return len(endpoints), tuple(numbers)


def _share_count(meta: Any, summary: dict[str, Any]) -> int:
    values = [
        summary.get("report_url"),
        getattr(meta, "report_url", None) if meta is not None else None,
    ]
    links = {value.strip() for value in values if _http_url(value) is not None}
    return len(links)


def build_archil_ledger(
    disk: Any,
    job_id: str,
    *,
    meta: Any = None,
    summary: dict[str, Any] | None = None,
    tool_logs: dict[str, list[Any]] | None = None,
    objects: list[Any] | None = None,
    listing_truncated: bool = False,
) -> ArchilLedger:
    """Build the best-effort ledger for one job.

    callers that already loaded metadata/logs (the report) pass them in, so deriving the ledger does not download them
    twice. ``objects`` likewise lets ``elves disk`` share one listing with the object-tree renderer.
    """
    if meta is None:
        meta = read_job_meta(disk, job_id)
    if summary is None:
        summary = read_result(disk, job_id) or {}
    if not isinstance(summary, dict):
        summary = {}
    if objects is None:
        objects, listing_truncated = list_job_objects(disk, job_id)
    if tool_logs is None:
        execs, uploads = _operation_counts_from_objects(disk, job_id, objects)
    else:
        execs, uploads = _operation_counts(tool_logs)

    total, created, forked = _sandbox_counts(meta, summary)
    ports_exposed, ports = _port_counts(meta, summary)
    sizes = [size for size in (listed_size(obj) for obj in objects) if size is not None and size >= 0]
    return ArchilLedger(
        sandboxes_total=total,
        sandboxes_created=created,
        sandboxes_forked=forked,
        execs=execs,
        uploads=uploads,
        disk_objects=len(objects),
        disk_bytes=sum(sizes),
        disk_truncated=listing_truncated,
        ports_exposed=ports_exposed,
        ports=ports,
        share_links=_share_count(meta, summary),
    )


def format_recorded_execs(count: int) -> str:
    """Format a lower-bound exec count without suggesting fake precision."""
    suffix = "+" if count else ""
    return f"{count}{suffix} recorded exec{'' if count == 1 else 's'}"


def format_sandbox_breakdown(ledger: ArchilLedger) -> str:
    """The created/forked split when known, otherwise only the total sandbox count."""
    if ledger.sandboxes_created is None or ledger.sandboxes_forked is None:
        return _noun(ledger.sandboxes_total, "sandbox")
    return f"{ledger.sandboxes_created} created + {ledger.sandboxes_forked} forked"


def format_operation_counts(ledger: ArchilLedger) -> str:
    """Recorded bridge operation counts, labelled as lower bounds where appropriate."""
    return f"{format_recorded_execs(ledger.execs)} · {_noun(ledger.uploads, 'upload')}"


def format_storage_counts(ledger: ArchilLedger) -> str:
    """Disk, port and share facts in one compact middle-dot separated line."""
    objects = _noun(ledger.disk_objects, "disk object")
    if ledger.disk_truncated:
        objects = "at least " + objects
    storage = f"{objects} ({format_bytes(ledger.disk_bytes)})"
    if ledger.ports and ledger.ports_exposed == len(ledger.ports):
        ports = "ports " + ", ".join(str(port) for port in ledger.ports)
    else:
        ports = _noun(ledger.ports_exposed, "exposed port")
        if ledger.ports:
            ports += " (" + ", ".join(str(port) for port in ledger.ports) + ")"
    return f"{storage} · {ports} · {_noun(ledger.share_links, 'share link')}"


def format_archil_ledger_line(ledger: ArchilLedger) -> str:
    """One terminal-friendly ledger header for ``elves disk``."""
    sandboxes = _noun(ledger.sandboxes_total, "sandbox")
    if ledger.sandboxes_created is not None and ledger.sandboxes_forked is not None:
        sandboxes += f" ({ledger.sandboxes_created} created, {ledger.sandboxes_forked} forked)"
    return (
        f"Archil ledger: {sandboxes} · {format_operation_counts(ledger)} · {format_storage_counts(ledger)}"
    )
