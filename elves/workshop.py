"""Job state on the shared workshop disk (object API only).

Layout::

    jobs/<job_id>/task.md
    jobs/<job_id>/plan.json
    jobs/<job_id>/meta.json
    jobs/<job_id>/repo.git/            (bare git repo, seen inside a sandbox as /workshop/repo.git because
                                       the sandbox mounts only jobs/<job_id> at /workshop)
    jobs/<job_id>/board/<agent>.json
    jobs/<job_id>/chat/<epoch_ms>-<agent>.json   (one message per file)
    jobs/<job_id>/logs/<agent>.jsonl
    jobs/<job_id>/result/summary.json
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

from .archil_client import redact_secrets
from .models import BoardEntry, ChatMessage, JobMetadata, LogEvent, WorkshopPlan

_MENTION = re.compile(r"(?<!\w)@([a-zA-Z0-9_-]+)")
_ts_lock = threading.Lock()
_last_ts = 0

# Every sandbox of a job can write any file under jobs/<job_id>/ (it is the sandbox's /workshop mount), and
# ``Disk.get_object`` buffers the whole object in the laptop's memory. These caps keep a planted multi-GB file from
# exhausting the memory of the orchestrator (whose live dashboard re-reads the job every few seconds), the bridges,
# ``elves watch`` and ``elves report``. They are far above what Elves itself writes.
MAX_DOC_BYTES = 4 * 1024 * 1024  # task.md, plan.json, meta.json, result/summary.json
MAX_MESSAGE_BYTES = 256 * 1024  # one chat message or board entry
MAX_LOG_BYTES = 16 * 1024 * 1024  # one agent's logs/<agent>.jsonl
MAX_CHAT_MESSAGES = 2000  # newest chat messages read per call
MAX_LISTED_OBJECTS = 256  # board entries or log files read per call


class ObjectTooLarge(ValueError):
    """An object on the workshop disk is larger than the laptop is willing to download."""


def _is_missing_object(exc: BaseException) -> bool:
    """True for "no such object" (SDK: ArchilS3Error 404 / NoSuchKey; test fakes: KeyError), not for network errors."""
    return (
        isinstance(exc, (KeyError, FileNotFoundError))
        or getattr(exc, "status", None) == 404
        or getattr(exc, "code", None) == "NoSuchKey"
    )


def listed_size(obj: Any) -> int | None:
    """The size a listing (or ``head_object``) reported for an object, if it reported one."""
    size = getattr(obj, "size", None)
    return size if isinstance(size, int) and not isinstance(size, bool) else None


def read_object(disk: Any, key: str, max_bytes: int, *, size: int | None = None) -> bytes:
    """Download ``key`` only when it is at most ``max_bytes``; raise :class:`ObjectTooLarge` otherwise.

    The size comes from the listing (``size``) or, when the caller has none, from ``head_object``, so a huge
    object is refused before any of it is downloaded. The length is checked again after the read.
    """
    if size is None:
        head = getattr(disk, "head_object", None)
        if callable(head):
            meta = head(key)
            if meta is None:
                raise FileNotFoundError(key)
            size = listed_size(meta)
    if size is not None and size > max_bytes:
        raise ObjectTooLarge(f"{key} is {size} bytes; the limit is {max_bytes}")
    data = bytes(disk.get_object(key))
    if len(data) > max_bytes:
        raise ObjectTooLarge(f"{key} is more than {max_bytes} bytes; the limit is {max_bytes}")
    return data


def next_ts_ms() -> int:
    """Strictly increasing epoch milliseconds (per process)."""
    global _last_ts
    with _ts_lock:
        ts = int(time.time() * 1000)
        if ts <= _last_ts:
            ts = _last_ts + 1
        _last_ts = ts
        return ts


def make_job_id(task: str, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    slug = re.sub(r"[^a-z0-9]+", "-", task.lower()).strip("-")[:30].strip("-") or "job"
    now = now.astimezone(timezone.utc)
    return f"{now.strftime('%Y%m%d-%H%M')}Z-{slug}"


def unique_job_id(disk: Any, task: str, now: datetime | None = None) -> str:
    """``make_job_id`` plus ``-2``, ``-3``... when a job with that id already exists on the disk."""
    base = make_job_id(task, now)
    candidate, n = base, 2
    while True:
        listing = disk.list_objects(f"jobs/{candidate}/")
        if not listing.objects and not listing.common_prefixes:
            return candidate
        candidate = f"{base}-{n}"
        n += 1


def job_prefix(job_id: str) -> str:
    return f"jobs/{job_id}"


def repo_path_in_sandbox(job_id: str, mount: str = "/workshop") -> str:
    return f"{mount.rstrip('/')}/repo.git"


def _put_json(disk: Any, key: str, obj: Any) -> None:
    payload = obj.model_dump() if hasattr(obj, "model_dump") else obj
    disk.put_object(key, json.dumps(payload, ensure_ascii=False, indent=2), "application/json")


def _get_json(disk: Any, key: str, max_bytes: int = MAX_DOC_BYTES, *, size: int | None = None) -> Any | None:
    try:
        raw = read_object(disk, key, max_bytes, size=size)
    except Exception as exc:
        if _is_missing_object(exc) or isinstance(exc, ObjectTooLarge):
            return None
        raise
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        # Bad UTF-8, malformed JSON, integer-depth limits and hostile nesting are damaged content, not disk failures.
        return None


def write_task(disk: Any, job_id: str, task: str) -> None:
    disk.put_object(f"{job_prefix(job_id)}/task.md", f"# Task\n\n{task}\n", "text/markdown")


def read_task(disk: Any, job_id: str) -> str:
    try:
        return read_object(disk, f"{job_prefix(job_id)}/task.md", MAX_DOC_BYTES).decode("utf-8")
    except Exception:
        return ""


def write_plan(disk: Any, job_id: str, plan: WorkshopPlan) -> None:
    _put_json(disk, f"{job_prefix(job_id)}/plan.json", plan)


def read_plan(disk: Any, job_id: str) -> WorkshopPlan | None:
    data = _get_json(disk, f"{job_prefix(job_id)}/plan.json")
    return WorkshopPlan.model_validate(data) if data else None


def write_job_meta(disk: Any, meta: JobMetadata) -> None:
    _put_json(disk, f"{job_prefix(meta.job_id)}/meta.json", meta)


def read_job_meta(disk: Any, job_id: str) -> JobMetadata | None:
    data = _get_json(disk, f"{job_prefix(job_id)}/meta.json")
    return JobMetadata.model_validate(data) if data else None


def write_result(disk: Any, job_id: str, summary: dict[str, Any]) -> None:
    _put_json(disk, f"{job_prefix(job_id)}/result/summary.json", summary)


def post_chat(disk: Any, job_id: str, agent: str, message: str) -> ChatMessage:
    """Write one chat message as its own object (a single put is atomic)."""
    msg = ChatMessage(
        ts_ms=next_ts_ms(), agent=agent, message=message, mentions=sorted(set(_MENTION.findall(message)))
    )
    _put_json(disk, f"{job_prefix(job_id)}/chat/{msg.ts_ms}-{agent}.json", msg)
    return msg


def read_chat(disk: Any, job_id: str, since_ms: int = 0) -> list[ChatMessage]:
    listing = disk.list_objects(f"{job_prefix(job_id)}/chat/", recursive=True)
    wanted: list[tuple[int, str, int | None]] = []
    for obj in listing.objects:
        m = re.match(r"^([0-9]{1,20})-.+\.json$", obj.key.rsplit("/", 1)[-1])
        if m and int(m.group(1)) > since_ms:
            wanted.append((int(m.group(1)), obj.key, listed_size(obj)))
    messages: list[ChatMessage] = []
    for _, key, size in sorted(wanted, key=lambda item: item[:2])[-MAX_CHAT_MESSAGES:]:
        data = _get_json(disk, key, MAX_MESSAGE_BYTES, size=size)
        if data:
            try:
                messages.append(ChatMessage.model_validate(data))
            except Exception:
                continue
    return messages


def update_board(
    disk: Any, job_id: str, agent: str, status: str, summary: str = "", task_id: str | None = None, title: str | None = None
) -> BoardEntry:
    entry = BoardEntry(
        agent=agent, status=status, summary=summary, updated_ms=int(time.time() * 1000), task_id=task_id, title=title
    )
    _put_json(disk, f"{job_prefix(job_id)}/board/{agent}.json", entry)
    return entry


def read_board(disk: Any, job_id: str) -> list[BoardEntry]:
    listing = disk.list_objects(f"{job_prefix(job_id)}/board/", recursive=True)
    entries: list[BoardEntry] = []
    for obj in listing.objects[:MAX_LISTED_OBJECTS]:
        data = _get_json(disk, obj.key, MAX_MESSAGE_BYTES, size=listed_size(obj))
        if data:
            try:
                entries.append(BoardEntry.model_validate(data))
            except Exception:
                continue
    return sorted(entries, key=lambda e: e.agent)


def append_log_event(disk: Any, job_id: str, event: LogEvent) -> None:
    """Append one JSON line to ``logs/<agent>.jsonl`` with secrets redacted."""
    line = redact_secrets(json.dumps(event.model_dump(), ensure_ascii=False)) + "\n"
    try:
        disk.append_object(f"{job_prefix(job_id)}/logs/{event.agent}.jsonl", line.encode("utf-8"))
    except Exception:
        pass  # logging must never break a run


def _log_objects(disk: Any, job_id: str) -> list[Any]:
    """The ``logs/<agent>.jsonl`` objects of a job, at most :data:`MAX_LISTED_OBJECTS` of them."""
    listing = disk.list_objects(f"{job_prefix(job_id)}/logs/", recursive=True)
    return [obj for obj in listing.objects if obj.key.endswith(".jsonl")][:MAX_LISTED_OBJECTS]


def read_latest_logs(disk: Any, job_id: str, tail: int = 1) -> dict[str, list[LogEvent]]:
    """Latest ``tail`` tool-call events per agent (stream events are skipped)."""
    out: dict[str, list[LogEvent]] = {}
    for obj in _log_objects(disk, job_id):
        name = obj.key.rsplit("/", 1)[-1]
        agent = name[: -len(".jsonl")]
        try:
            raw = read_object(disk, obj.key, MAX_LOG_BYTES, size=listed_size(obj)).decode("utf-8", "replace")
        except Exception:
            continue
        events: list[LogEvent] = []
        for line in raw.splitlines()[-200:]:
            try:
                ev = LogEvent.model_validate(json.loads(line))
            except Exception:
                continue
            if ev.kind == "tool":
                events.append(ev)
        if events:
            out[agent] = events[-tail:]
    return out


def read_result(disk: Any, job_id: str) -> dict[str, Any] | None:
    return _get_json(disk, f"{job_prefix(job_id)}/result/summary.json")


def read_all_tool_logs(disk: Any, job_id: str) -> dict[str, list[LogEvent]]:
    """Every tool-call event per agent (oldest first), for the report."""
    out: dict[str, list[LogEvent]] = {}
    for obj in _log_objects(disk, job_id):
        name = obj.key.rsplit("/", 1)[-1]
        try:
            raw = read_object(disk, obj.key, MAX_LOG_BYTES, size=listed_size(obj)).decode("utf-8", "replace")
        except Exception:
            continue
        events: list[LogEvent] = []
        for line in raw.splitlines():
            try:
                ev = LogEvent.model_validate(json.loads(line))
            except Exception:
                continue
            if ev.kind == "tool":
                events.append(ev)
        if events:
            out[name[: -len(".jsonl")]] = events
    return out


def _legacy_task(disk: Any, job_id: str) -> str:
    text = read_task(disk, job_id)
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            return line
    return "(legacy)"


def list_jobs(disk: Any) -> list[JobMetadata]:
    """Jobs with metadata first (newest first); legacy jobs (no meta.json) last. Nothing is ever deleted."""
    listing = disk.list_objects("jobs/")
    ids = sorted({p.rstrip("/").rsplit("/", 1)[-1] for p in listing.common_prefixes}, reverse=True)
    modern: list[JobMetadata] = []
    legacy: list[JobMetadata] = []
    for job_id in ids:
        status = "legacy"
        try:
            meta = read_job_meta(disk, job_id)
        except ValueError:  # pydantic's ValidationError: any sandbox of the job can write meta.json, so list the rest
            meta, status = None, "unreadable"
        if meta:
            modern.append(meta)
        else:
            legacy.append(
                JobMetadata(job_id=job_id, task=_legacy_task(disk, job_id), created_at="", status=status, mode="-")
            )
    modern.sort(key=lambda m: (m.created_at, m.job_id), reverse=True)
    return modern + legacy


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def render_disk_tree(disk: Any, job_id: str, *, ascii_only: bool = False) -> str:
    """Render the shared-disk object layout for ``job_id``, collapsing git internals cleanly.

    ``ascii_only`` draws the branches in ASCII (``|--``) for a console that cannot encode box drawing, such as a
    cp1252 pipe on Windows.
    """
    prefix = f"{job_prefix(job_id)}/"
    listing = disk.list_objects(prefix, recursive=True)
    objects = getattr(listing, "objects", None) or []
    if not objects:
        raise FileNotFoundError(
            f"No objects found on the workshop disk for job {job_id} ({prefix}). Run `elves jobs` to list the job ids."
        )
    tee, elbow, bar = ("|--", "`--", "|   ") if ascii_only else ("├──", "└──", "│   ")

    entries: list[tuple[str, int]] = []
    repo_count = 0
    repo_bytes = 0
    total_bytes = 0
    for obj in objects:
        key = str(getattr(obj, "key", ""))
        size = int(getattr(obj, "size", 0) or 0)
        total_bytes += size
        rel = key[len(prefix) :] if key.startswith(prefix) else key
        if rel.startswith("repo.git/"):
            repo_count += 1
            repo_bytes += size
        elif rel:
            entries.append((rel, size))

    lines = [f"{prefix} ({len(objects)} object(s), {_format_bytes(total_bytes)})"]
    grouped: dict[str, list[tuple[str, int]]] = {}
    top_level: list[tuple[str, int]] = []
    for rel, size in sorted(entries):
        if "/" in rel:
            folder, rest = rel.split("/", 1)
            grouped.setdefault(folder, []).append((rest, size))
        else:
            top_level.append((rel, size))

    for rel, size in top_level:
        lines.append(f"{tee} {rel} ({_format_bytes(size)})")
    if repo_count:
        lines.append(f"{tee} repo.git/ ({repo_count} git object(s), {_format_bytes(repo_bytes)})")
    folders = sorted(grouped)
    for f_idx, folder in enumerate(folders):
        items = grouped[folder]
        folder_bytes = sum(sz for _, sz in items)
        branch = elbow if f_idx == len(folders) - 1 else tee
        indent = "    " if f_idx == len(folders) - 1 else bar
        lines.append(f"{branch} {folder}/ ({len(items)} object(s), {_format_bytes(folder_bytes)})")
        for i_idx, (name, size) in enumerate(items):
            sub_branch = elbow if i_idx == len(items) - 1 else tee
            lines.append(f"{indent}{sub_branch} {name} ({_format_bytes(size)})")
    return "\n".join(lines)
