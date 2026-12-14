"""Recorded job snapshots: save a finished job from the workshop disk, serve it back offline.

``elves export JOB`` copies the objects of ``jobs/<job_id>/`` (task, plan, metadata, board, chat, tool logs,
results, reports and the ``export/repo.bundle`` git bundle) into one gzip-compressed JSON file. Only the bare
``repo.git/`` internals are left out: the bundle carries the same history. :class:`SnapshotDisk` serves such a file
through the read-only part of the object API that ``elves watch --replay``, ``elves report``, ``elves receipts``,
``elves disk`` and ``elves pull`` use, so ``elves demo`` can replay a real run on a laptop with no Archil key:
nothing is executed, no sandbox is created and no LLM is called.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import io
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .archil_client import redact_secrets
from .pull import validate_job_id
from .workshop import job_prefix, listed_size, read_object

SNAPSHOT_FORMAT = "elves-job-snapshot"
SNAPSHOT_VERSION = 1
SNAPSHOT_SUFFIX = ".snapshot.json.gz"

# A snapshot file may come from anywhere (`elves demo FILE`): bound what the laptop reads and inflates.
MAX_SNAPSHOT_FILE_BYTES = 64 * 1024 * 1024
MAX_SNAPSHOT_JSON_BYTES = 256 * 1024 * 1024
MAX_SNAPSHOT_OBJECTS = 20_000
MAX_OBJECT_BYTES = 64 * 1024 * 1024
MAX_KEY_CHARS = 512

# Left out of an export: the bare repository the elves pushed to (thousands of small git objects). The git bundle in
# export/repo.bundle holds every branch and commit of it.
SKIPPED_PREFIXES = ("repo.git/",)
# Text objects are passed through the same secret redaction as logs and reports before they leave the disk.
TEXT_SUFFIXES = (".json", ".jsonl", ".md", ".html", ".txt", ".csv", ".log")

_KEY_RE = re.compile(r"[A-Za-z0-9._@+=,~-][A-Za-z0-9._@+=,~ /-]*")


class SnapshotError(ValueError):
    """The snapshot file is missing, malformed, too large, or not an Elves job snapshot."""


class SnapshotReadOnlyError(PermissionError):
    """A recorded snapshot is read-only: replaying a job never writes anything."""


def _check_key(rel: str) -> str:
    if (
        not isinstance(rel, str)
        or not rel
        or len(rel) > MAX_KEY_CHARS
        or not _KEY_RE.fullmatch(rel)
        or rel.startswith("/")
        or rel.endswith("/")
        or any(part in {"", ".", ".."} for part in rel.split("/"))
    ):
        raise SnapshotError(f"Snapshot object key {rel!r} is not a safe relative key.")
    return rel


class SnapshotDisk:
    """Read-only, in-memory stand-in for an Archil ``Disk`` that serves one recorded job.

    It implements the calls the read paths of Elves make (``get_object``, ``head_object``, ``list_objects``); every
    write (``put_object``, ``append_object``, ``delete_object``, ``share``) raises :class:`SnapshotReadOnlyError`.
    """

    def __init__(self, job_id: str, objects: dict[str, bytes]) -> None:
        self.job_id = validate_job_id(job_id)
        prefix = f"{job_prefix(job_id)}/"
        self.id = f"snapshot:{job_id}"
        self._objects = {prefix + _check_key(rel): bytes(data) for rel, data in objects.items()}

    def get_object(self, key: str) -> bytes:
        try:
            return self._objects[key]
        except KeyError:
            raise FileNotFoundError(key) from None

    def head_object(self, key: str) -> Any:
        data = self._objects.get(key)
        if data is None:
            return None
        return SimpleNamespace(size=len(data), etag=None, content_type=None, last_modified=None)

    def object_exists(self, key: str) -> bool:
        return key in self._objects

    def list_objects(self, prefix: str | None = None, *, recursive: bool = False, **_: Any) -> Any:
        prefix = prefix or ""
        objects: list[Any] = []
        prefixes: set[str] = set()
        for key in sorted(self._objects):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            if not recursive and "/" in rest:
                prefixes.add(prefix + rest.split("/", 1)[0] + "/")
            else:
                objects.append(SimpleNamespace(key=key, size=len(self._objects[key])))
        return SimpleNamespace(
            objects=objects, common_prefixes=sorted(prefixes), is_truncated=False, key_count=len(objects), prefix=prefix
        )

    def _read_only(self, *_: Any, **__: Any) -> Any:
        raise SnapshotReadOnlyError("This is a recorded job snapshot: it is read-only.")

    put_object = append_object = delete_object = share = _read_only


@dataclass
class JobSnapshot:
    """One recorded job: its objects (keys relative to ``jobs/<job_id>/``) plus where and when it was exported."""

    job_id: str
    objects: dict[str, bytes]
    exported_at: str = ""
    source: dict[str, str] = field(default_factory=dict)
    note: str = ""
    skipped: dict[str, int] = field(default_factory=dict)  # prefix -> number of objects left out of the export

    def disk(self) -> SnapshotDisk:
        return SnapshotDisk(self.job_id, self.objects)

    @property
    def total_bytes(self) -> int:
        return sum(len(data) for data in self.objects.values())


def _redact_text_object(rel: str, data: bytes) -> bytes:
    if not rel.lower().endswith(TEXT_SUFFIXES):
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    return redact_secrets(text).encode("utf-8")


def export_job_snapshot(
    disk: Any,
    job_id: str,
    *,
    exported_at: str | None = None,
    source: dict[str, str] | None = None,
    note: str = "",
) -> JobSnapshot:
    """Read every object of ``jobs/<job_id>/`` (except :data:`SKIPPED_PREFIXES`) into a :class:`JobSnapshot`.

    Read-only on the disk. Text objects are secret-redacted; binary objects (the git bundle) are copied verbatim.
    """
    validate_job_id(job_id)
    prefix = f"{job_prefix(job_id)}/"
    listing = disk.list_objects(prefix, recursive=True)
    objects: dict[str, bytes] = {}
    skipped: dict[str, int] = {}
    total = 0
    for obj in getattr(listing, "objects", None) or []:
        key = str(getattr(obj, "key", ""))
        if not key.startswith(prefix) or key.endswith("/"):
            continue
        rel = key[len(prefix) :]
        skip = next((p for p in SKIPPED_PREFIXES if rel.startswith(p)), None)
        if skip is not None:
            skipped[skip] = skipped.get(skip, 0) + 1
            continue
        _check_key(rel)
        if len(objects) >= MAX_SNAPSHOT_OBJECTS:
            raise SnapshotError(f"Job {job_id} has more than {MAX_SNAPSHOT_OBJECTS} objects; refusing to export it.")
        data = _redact_text_object(rel, read_object(disk, key, MAX_OBJECT_BYTES, size=listed_size(obj)))
        total += len(data)
        if total > MAX_SNAPSHOT_JSON_BYTES // 2:
            raise SnapshotError(f"Job {job_id} is larger than {MAX_SNAPSHOT_JSON_BYTES // 2} bytes; refusing to export it.")
        objects[rel] = data
    if not objects:
        raise FileNotFoundError(f"No objects found on the workshop disk for job {job_id} ({prefix}).")
    stamp = exported_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return JobSnapshot(
        job_id=job_id, objects=objects, exported_at=stamp, source=dict(source or {}), note=note, skipped=skipped
    )


def dump_snapshot(snapshot: JobSnapshot) -> bytes:
    """Serialize ``snapshot`` to gzip-compressed JSON (deterministic: sorted keys, no gzip timestamp)."""
    payload = {
        "format": SNAPSHOT_FORMAT,
        "version": SNAPSHOT_VERSION,
        "job_id": snapshot.job_id,
        "exported_at": snapshot.exported_at,
        "source": snapshot.source,
        "note": snapshot.note,
        "skipped": snapshot.skipped,
        "objects": {rel: base64.b64encode(snapshot.objects[rel]).decode("ascii") for rel in sorted(snapshot.objects)},
    }
    raw = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(raw)
    return buffer.getvalue()


def write_snapshot(snapshot: JobSnapshot, path: Path) -> int:
    """Write ``snapshot`` to ``path`` atomically (temp file + replace); returns the number of bytes written."""
    data = dump_snapshot(snapshot)
    if len(data) > MAX_SNAPSHOT_FILE_BYTES:  # export accepts more raw bytes than load: never write a file demo refuses
        raise SnapshotError(
            f"The snapshot would be {len(data)} bytes compressed, more than the {MAX_SNAPSHOT_FILE_BYTES} bytes that "
            "`elves demo` loads; nothing was written."
        )
    path = Path(path)
    parent = path.parent if str(path.parent) else Path(".")
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".elves-snapshot-", dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return len(data)


def _inflate(blob: bytes) -> bytes:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(blob), mode="rb") as gz:
            raw = gz.read(MAX_SNAPSHOT_JSON_BYTES + 1)
    except EOFError as exc:  # valid gzip that stops early: a cut-off download or copy
        raise SnapshotError(f"The snapshot file is incomplete; it ends early (an interrupted download?) ({exc}).") from exc
    except (OSError, gzip.BadGzipFile) as exc:
        raise SnapshotError(f"Not a gzip-compressed Elves snapshot ({exc}).") from exc
    if len(raw) > MAX_SNAPSHOT_JSON_BYTES:
        raise SnapshotError(f"The snapshot inflates to more than {MAX_SNAPSHOT_JSON_BYTES} bytes; refusing to load it.")
    return raw


def parse_snapshot(blob: bytes) -> JobSnapshot:
    """Validate and decode the bytes of a snapshot file (see :func:`dump_snapshot`)."""
    if len(blob) > MAX_SNAPSHOT_FILE_BYTES:
        raise SnapshotError(f"The snapshot file is larger than {MAX_SNAPSHOT_FILE_BYTES} bytes.")
    try:
        payload = json.loads(_inflate(blob).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"The snapshot is not valid JSON ({exc}).") from exc
    if not isinstance(payload, dict) or payload.get("format") != SNAPSHOT_FORMAT:
        raise SnapshotError("This file is not an Elves job snapshot (made by `elves export`).")
    if payload.get("version") != SNAPSHOT_VERSION:
        raise SnapshotError(
            f"Unsupported snapshot version {payload.get('version')!r}; this Elves reads version {SNAPSHOT_VERSION}."
        )
    job_id = payload.get("job_id")
    try:
        validate_job_id(job_id)
    except ValueError as exc:
        raise SnapshotError(str(exc)) from exc
    raw_objects = payload.get("objects")
    if not isinstance(raw_objects, dict) or not raw_objects:
        raise SnapshotError("The snapshot holds no objects.")
    if len(raw_objects) > MAX_SNAPSHOT_OBJECTS:
        raise SnapshotError(f"The snapshot holds more than {MAX_SNAPSHOT_OBJECTS} objects.")
    objects: dict[str, bytes] = {}
    for rel, encoded in raw_objects.items():
        _check_key(rel)
        if not isinstance(encoded, str):
            raise SnapshotError(f"Snapshot object {rel!r} is not base64 text.")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SnapshotError(f"Snapshot object {rel!r} is not valid base64.") from exc
        if len(data) > MAX_OBJECT_BYTES:
            raise SnapshotError(f"Snapshot object {rel!r} is larger than {MAX_OBJECT_BYTES} bytes.")
        objects[rel] = data

    def _strings(value: Any) -> dict[str, str]:
        return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}

    skipped = payload.get("skipped")
    return JobSnapshot(
        job_id=job_id,
        objects=objects,
        exported_at=str(payload.get("exported_at") or ""),
        source=_strings(payload.get("source")),
        note=str(payload.get("note") or ""),
        skipped={str(k): int(v) for k, v in skipped.items() if isinstance(v, int)} if isinstance(skipped, dict) else {},
    )


def resolve_snapshot_path(path: Path) -> Path:
    """``path`` itself, or for a folder (such as elves/demo_data) its newest ``*.snapshot.json.gz`` by name."""
    path = Path(path)
    if path.is_dir():
        found = sorted(path.glob(f"*{SNAPSHOT_SUFFIX}"), reverse=True)
        if not found:
            raise SnapshotError(f"{path} is a folder with no *{SNAPSHOT_SUFFIX} file in it.")
        return found[0]
    return path


def load_snapshot(path: Path) -> JobSnapshot:
    """Read and validate a snapshot file written by :func:`write_snapshot` / ``elves export`` (or a folder of them)."""
    path = resolve_snapshot_path(path)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise SnapshotError(f"Snapshot file {path} does not exist.") from None
    if size > MAX_SNAPSHOT_FILE_BYTES:
        raise SnapshotError(f"Snapshot file {path} is larger than {MAX_SNAPSHOT_FILE_BYTES} bytes.")
    return parse_snapshot(path.read_bytes())


def default_snapshot_name(job_id: str) -> str:
    return f"{validate_job_id(job_id)}{SNAPSHOT_SUFFIX}"


def bundled_snapshots() -> list[Path]:
    """Recorded runs shipped inside the package (``elves/demo_data/*.snapshot.json.gz``), newest name first."""
    folder = Path(__file__).resolve().parent / "demo_data"
    if not folder.is_dir():
        return []
    return sorted(folder.glob(f"*{SNAPSHOT_SUFFIX}"), reverse=True)


def find_bundled_snapshot(name: str) -> Path | None:
    """The bundled recording whose job id contains ``name`` (``secret-santa``, ``1611Z``), or None if none does.

    Raises SnapshotError when several do, naming them: ``elves demo 2026`` should not pick one silently."""
    wanted = name.strip().lower()
    if not wanted:
        return None
    found = [path for path in bundled_snapshots() if wanted in path.name.removesuffix(SNAPSHOT_SUFFIX).lower()]
    if len(found) > 1:
        names = ", ".join(path.name.removesuffix(SNAPSHOT_SUFFIX) for path in found)
        raise SnapshotError(f"{name!r} matches several bundled recordings: {names}. Give more of the name.")
    return found[0] if found else None


def bundled_snapshot_names() -> list[str]:
    """Job ids of the bundled recordings, newest first: what `elves demo NAME` accepts."""
    return [path.name.removesuffix(SNAPSHOT_SUFFIX) for path in bundled_snapshots()]
