"""Thin helpers around the Archil SDK: workshop disk and elf sandboxes."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import is_dataclass, replace
from typing import TYPE_CHECKING, Any, Callable

from .config import Settings, require_archil_key, require_disk_id
from .preflight import WORKSHOP_DISK_NAME, region_error

if TYPE_CHECKING:
    import archil

log = logging.getLogger(__name__)


def _sdk() -> Any:
    """The Archil SDK, imported on first use.

    Importing it takes seconds (httpx, pydantic models, ...), and most of Elves imports this module only for
    ``redact_secrets``: the zero-key ``elves demo`` and ``elves doctor --offline`` never talk to Archil, so they
    no longer pay for it.
    """
    import archil

    return archil


def __getattr__(name: str) -> Any:
    """``archil_client.archil`` still names the SDK module (PEP 562), imported on first use like ``_sdk()``."""
    if name == "archil":
        return _sdk()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


DEFAULT_IMAGE = "node:24-bookworm"
DEFAULT_VCPU = 2
DEFAULT_MEM_MIB = 4096


def create_client(settings: Settings) -> archil.Archil:
    key = require_archil_key(settings)
    archil = _sdk()
    try:
        return archil.Archil(api_key=key, region=settings.archil_region)
    except ValueError as exc:  # archil 0.27: 'Unknown region "x". Valid regions: ...'
        if "region" not in str(exc).lower():
            raise
        raise region_error(settings.archil_region) from exc


def find_workshop_disks(settings: Settings, name: str = WORKSHOP_DISK_NAME) -> list[Any]:
    """Existing disks called ``name`` in the configured region (``elves init`` reuses one instead of duplicating)."""
    client = create_client(settings)
    return [disk for disk in client.disks.list(name=name) if getattr(disk, "name", name) == name]


def create_workshop_disk(settings: Settings, name: str = WORKSHOP_DISK_NAME) -> tuple[str, Any]:
    """Create the shared disk. Returns ``(disk_id, disk)``. The creation token is never stored."""
    client = create_client(settings)
    result = client.disks.create(name=name)
    disk = result.disk
    return disk.id, disk


def open_workshop_disk(settings: Settings) -> Any:
    client = create_client(settings)
    return client.disks.get(require_disk_id(settings))


def create_elf_sandbox(
    client: archil.Archil,
    disk: Any,
    *,
    name: str,
    job_id: str,
    agent: str,
    base_image: str = DEFAULT_IMAGE,
    vcpu_count: int = DEFAULT_VCPU,
    mem_size_mib: int = DEFAULT_MEM_MIB,
    max_ttl_seconds: int = 1800,
    mount_path: str = "/workshop",
    subdirectory: str | None = None,
    extra_labels: dict[str, str] | None = None,
) -> Any:
    """Start a sandbox that mounts only this job's workshop directory. Always labelled and TTL-limited."""
    labels = {**(extra_labels or {}), "app": "elves", "job": job_id, "agent": agent}
    mount_sub = f"jobs/{job_id}" if subdirectory is None else (subdirectory or None)
    archil = _sdk()
    return client.sandboxes.create(
        name=name,
        base_image=base_image,
        vcpu_count=vcpu_count,
        mem_size_mib=mem_size_mib,
        max_ttl_seconds=max_ttl_seconds,
        on_timeout="delete",
        labels=labels,
        mounts=[archil.SandboxMountSpec(disk=disk, path=mount_path, subdirectory=mount_sub)],
    )


# A token prefix starts where no letter or digit precedes it. Not ``\b``: "_" is a word character, so ``\bghp_`` missed
# "GITHUB_TOKEN_ghp_..." and "?token_ghp_..." and left them in clear in chat, tool logs and the report.
_TOKEN_START = r"(?<![A-Za-z0-9])"
_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(_TOKEN_START + r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"(?i)" + _TOKEN_START + r"bearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(_TOKEN_START + r"gh[pousr]_[A-Za-z0-9]{8,}"),
    re.compile(_TOKEN_START + r"github_pat_[A-Za-z0-9_]{16,}"),
    re.compile(_TOKEN_START + r"(?:bot)?\d{6,15}:[A-Za-z0-9_-]{25,}"),
]


def redact_url_userinfo(text: str) -> str:
    """Replace credentials in HTTP(S) URL userinfo with ``[REDACTED]``."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1[REDACTED]@", text)


_KEY_SECRET_RE = re.compile(_TOKEN_START + r"key-[A-Za-z0-9_\-]{8,}")
# ``make_job_id`` starts with ``YYYYMMDD-HHMMZ-`` and appends a hyphenated task slug. A key-looking slug component
# inside such a public identifier is prose, not a credential; anywhere else the same characters remain secret-shaped.
_GENERATED_JOB_ID_RE = re.compile(r"[0-9]{8}-[0-9]{4}Z-[A-Za-z0-9._-]{1,185}\Z")
_JOB_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_MAX_JOB_ID_CHARS = 200  # keep in step with validate_job_id's [A-Za-z0-9][A-Za-z0-9._-]{0,199}


def _job_id_token_containing(text: str, start: int, end: int) -> str | None:
    """Return the bounded contiguous job-id-charset token around ``start:end``, if it is a generated job id."""
    left = start
    for _ in range(_MAX_JOB_ID_CHARS):
        if left == 0 or text[left - 1] not in _JOB_ID_CHARS:
            break
        left -= 1
    else:
        return None  # longer than any valid job id even before the key-shaped match

    right = end
    for _ in range(_MAX_JOB_ID_CHARS):
        if right == len(text) or text[right] not in _JOB_ID_CHARS:
            break
        right += 1
    else:
        return None  # dot or other valid-id characters continue beyond the length limit

    candidate = text[left:right]
    if len(candidate) <= _MAX_JOB_ID_CHARS and ".." not in candidate and _GENERATED_JOB_ID_RE.fullmatch(candidate):
        return candidate
    return None


def _redact_key_secret(match: re.Match[str]) -> str:
    if _job_id_token_containing(match.string, match.start(), match.end()) is not None:
        return match.group(0)
    return "[REDACTED]"


def redact_secrets(text: str) -> str:
    """Replace anything that looks like a token or API key with ``[REDACTED]``."""
    text = redact_url_userinfo(text)
    text = _KEY_SECRET_RE.sub(_redact_key_secret, text)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text


_TRANSIENT_MARKERS = ("connection_closed", "process connection closed", "reset by peer", "connection reset")


def is_transient_error(exc: BaseException) -> bool:
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    message = str(exc).lower()
    return any(marker in message for marker in _TRANSIENT_MARKERS)


# archil 0.27 raises these before it sent the start (the endpoint fetch or the socket open failed): nothing ran.
# Any failure of an opened process channel, before or after the runtime acknowledged the start, reads
# "connection_closed: ..." or "Process connection closed before ...", and the runtime keeps a started process running.
_NOT_STARTED_PREFIXES = ("process connection failed", "process connection opening cancelled")


# One bridge file read can legitimately print the base64 encoding of a 5 MB file (~6.7 MB); keep ordinary uses whole
# while a hostile or runaway process can never grow the laptop-side result without bound. The cap is per stream.
MAX_EXEC_STREAM_BYTES = 8 * 1024 * 1024


class _BoundedExecOutput:
    """Streaming stdout/stderr collector with a fixed memory budget per stream.

    The Archil SDK's own ``collect_output=True`` appends every byte to an unbounded string before ``exec`` returns.
    This handler receives the same chunks, keeps exact output while it fits, and otherwise keeps the head and tail.
    """

    def __init__(self, max_bytes: int | None = None) -> None:
        self.half = max(1, (MAX_EXEC_STREAM_BYTES if max_bytes is None else max_bytes) // 2)
        self.reset()

    def reset(self) -> None:
        self.seen = False
        self._next_offset = 0
        self._head = {"stdout": bytearray(), "stderr": bytearray()}
        self._tail = {"stdout": bytearray(), "stderr": bytearray()}
        self._total = {"stdout": 0, "stderr": 0}

    def __call__(self, output: Any) -> None:
        if output.offset < self._next_offset:  # a retried attempt is a new process whose offsets restart at zero
            self.reset()
        self.seen = True
        data = bytes(output.data)
        self._next_offset = output.offset + len(data)
        stream = "stderr" if output.stream == "stderr" else "stdout"
        self._total[stream] += len(data)

        head = self._head[stream]
        room = self.half - len(head)
        if room > 0:
            head += data[:room]
            data = data[room:]
        if not data:
            return
        if len(data) >= self.half:
            self._tail[stream] = bytearray(data[-self.half :])
            return
        tail = self._tail[stream]
        tail += data
        if len(tail) > self.half:
            del tail[: len(tail) - self.half]

    def text(self, stream: str) -> str:
        head, tail = self._head[stream], self._tail[stream]
        dropped = self._total[stream] - len(head) - len(tail)
        if dropped <= 0:
            return (bytes(head) + bytes(tail)).decode("utf-8-sig", "replace")
        return (
            f"{bytes(head).decode('utf-8-sig', 'replace')}\n... [truncated {dropped} bytes] ...\n"
            f"{bytes(tail).decode('utf-8', 'replace')}"
        )


def _result_with_output(result: Any, stdout: str, stderr: str) -> Any:
    """Copy an exec result with replacement stdout/stderr, preserving the SDK result type when possible."""
    if is_dataclass(result) and not isinstance(result, type):
        return replace(result, stdout=stdout, stderr=stderr)
    archil = _sdk()
    return archil.SandboxProcessResult(
        status=getattr(result, "status", "completed"),
        stdout=stdout,
        stderr=stderr,
        exit_code=getattr(result, "exit_code", None),
        exit_reason=getattr(result, "exit_reason", None),
    )


def _may_have_started(exc: BaseException) -> bool:
    """Whether a failed ``sandbox.exec`` may already have run its command (a prefix match: a write that failed
    mid-run reads "connection_closed: Process connection failed")."""
    return not str(exc).lower().startswith(_NOT_STARTED_PREFIXES)


def exec_with_retry(
    sandbox: Any,
    command: str,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    timeout_seconds: int | None = None,
    retries: int = 3,
    backoff_seconds: float = 1.0,
    on_output: Any = None,
    collect_output: bool | None = None,
    rerun_safe: bool = True,
    on_retry: Callable[[], None] | None = None,
) -> Any:
    """``sandbox.exec`` that retries transient connection errors (never a plain non-zero exit).

    Pass ``rerun_safe=False`` for a command that must not run twice (a clone, a commit, an agent's command): it is
    then retried only when its connection never opened, since one lost later may have left it running.
    ``on_retry`` runs just before each new attempt: that is a new process, so ``on_output`` state can be dropped.

    Unless ``collect_output=False`` was requested, output is collected through a bounded streaming handler and the
    SDK's own collector is disabled. Small outputs are returned exactly; oversized outputs keep their head and tail.
    """
    kwargs: dict[str, Any] = {}
    if cwd is not None:
        kwargs["cwd"] = cwd
    if env is not None:
        kwargs["env"] = env
    if timeout_seconds is not None:
        kwargs["timeout_seconds"] = timeout_seconds

    captured = None if collect_output is False else _BoundedExecOutput()
    if captured is None:
        if on_output is not None:
            kwargs["on_output"] = on_output
        if collect_output is not None:
            kwargs["collect_output"] = collect_output
    else:
        if on_output is None:
            kwargs["on_output"] = captured
        else:

            def relayed_output(output: Any) -> Any:
                captured(output)
                return on_output(output)

            kwargs["on_output"] = relayed_output
        kwargs["collect_output"] = False

    attempt = 0
    while True:
        if captured is not None:
            captured.reset()
        try:
            result = sandbox.exec(command, **kwargs)
            if captured is not None and captured.seen:
                result = _result_with_output(result, captured.text("stdout"), captured.text("stderr"))
            return result
        except Exception as exc:
            attempt += 1
            if attempt >= retries or not is_transient_error(exc) or (not rerun_safe and _may_have_started(exc)):
                raise
            time.sleep(backoff_seconds * (2 ** (attempt - 1)))
            if on_retry is not None:
                on_retry()


_DELETE_RETRY_MARKERS = ("409", "conflict", "stopping", "in use", "dependent fork", "child sandbox")


def _agent_label(box: Any) -> str:
    labels = getattr(box, "labels", None)
    if isinstance(labels, dict) and "agent" in labels:
        return str(labels["agent"])
    kwargs = getattr(box, "kwargs", None)
    if isinstance(kwargs, dict):
        klabels = kwargs.get("labels")
        if isinstance(klabels, dict) and "agent" in klabels:
            return str(klabels["agent"])
    return ""


def _deletion_order(boxes: list[Any]) -> list[Any]:
    """Delete elf/child sandboxes before Santa so Archil never rejects deleting a parent with dependent forks."""
    return sorted(boxes, key=lambda box: _agent_label(box) == "santa")


def _is_retryable_delete_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return is_transient_error(exc) or any(marker in message for marker in _DELETE_RETRY_MARKERS)


def safe_delete_sandbox(sandbox: Any, *, retries: int = 3, backoff_seconds: float = 0.5) -> bool:
    """Stop (ignoring errors) then delete a sandbox, retrying transient/state conflicts."""
    try:
        sandbox.stop()
    except Exception as exc:
        log.debug("stop failed: %s", exc)
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            sandbox.delete()
            return True
        except Exception as exc:
            if attempt + 1 >= attempts or not _is_retryable_delete_error(exc):
                log.warning("could not delete sandbox: %s", exc)
                return False
            time.sleep(backoff_seconds * (2**attempt))
    return False


def expose_port_url(sandbox: Any, port: int) -> str:
    """Expose a port and return a full https URL (the SDK returns a bare hostname)."""
    host = sandbox.expose_port(port)
    return host if host.startswith(("http://", "https://")) else f"https://{host}"


def _list_job_sandboxes(client: Any, job_id: str, run_token: str | None = None) -> list[Any]:
    wanted = {"app": "elves", "job": job_id, **({"run": run_token} if run_token else {})}
    list_fn = getattr(getattr(client, "sandboxes", None), "list", None)
    if callable(list_fn):
        return list_fn(labels=wanted)
    boxes = []
    for box in getattr(client, "created", []):
        labels = getattr(box, "kwargs", {}).get("labels", {})
        if all(labels.get(key) == value for key, value in wanted.items()):
            boxes.append(box)
    return boxes


_GONE_STATUSES = {"deleting", "deleted"}


def _is_gone(box: Any) -> bool:
    """True for a sandbox already on its way out (SDK ``status``; the test fakes use a ``deleted`` flag)."""
    return bool(getattr(box, "deleted", False)) or getattr(box, "status", None) in _GONE_STATUSES


def cleanup_job_sandboxes(
    client: Any,
    job_id: str,
    *,
    keep_ids: set[str] | None = None,
    rounds: int = 4,
    backoff_seconds: float = 1.0,
    run_token: str | None = None,
) -> tuple[list[str], list[str]]:
    """Delete every sandbox labelled for ``job_id`` except ``keep_ids``; returns ``(deleted, remaining)``.

    With ``run_token`` only sandboxes of that one run are touched, so a second process that happens to use the same
    job id never loses its sandboxes to this one's final cleanup.
    """
    keep = set(keep_ids or ())
    deleted: set[str] = set()
    remaining: set[str] = set()
    attempts = max(1, rounds)
    for round_index in range(attempts):
        boxes = [
            box
            for box in _list_job_sandboxes(client, job_id, run_token)
            if box.id not in keep and not _is_gone(box)
        ]
        if not boxes:
            return sorted(deleted), []
        remaining = {box.id for box in boxes}
        for box in _deletion_order(boxes):
            if safe_delete_sandbox(box):
                deleted.add(box.id)
        if round_index + 1 < attempts:
            time.sleep(backoff_seconds)
    return sorted(deleted), sorted(remaining - deleted)


def list_elves_sandboxes(client: archil.Archil, *, job_id: str | None = None) -> list[Any]:
    """Every sandbox labelled ``app=elves`` (optionally for one job)."""
    labels = {"app": "elves", **({"job": job_id} if job_id else {})}
    return list(client.sandboxes.list(labels=labels))


def cleanup_sandboxes(
    client: archil.Archil, *, job_id: str | None = None, only_ids: set[str] | None = None
) -> tuple[list[str], list[str]]:
    """Stop and delete every sandbox labelled ``app=elves`` (optionally for one job); returns ``(deleted, failed)``.

    ``only_ids`` limits the deletes to the sandboxes a confirmation question listed.
    """
    deleted: list[str] = []
    failed_boxes: list[Any] = []
    active = [
        box
        for box in list_elves_sandboxes(client, job_id=job_id)
        if not _is_gone(box) and (only_ids is None or box.id in only_ids)
    ]
    for sandbox in _deletion_order(active):
        if safe_delete_sandbox(sandbox):
            deleted.append(sandbox.id)
        else:
            failed_boxes.append(sandbox)
    if failed_boxes and deleted:
        time.sleep(0.5)
        still_failed: list[Any] = []
        for sandbox in failed_boxes:
            if safe_delete_sandbox(sandbox):
                deleted.append(sandbox.id)
            else:
                still_failed.append(sandbox)
        failed_boxes = still_failed
    failed = [box.id for box in failed_boxes]
    if failed:  # a sandbox deleted after the listing (by its run's cleanup, its TTL) fails too: report what is left
        try:
            listed = {box.id for box in list_elves_sandboxes(client, job_id=job_id) if not _is_gone(box)}
        except Exception:  # cannot check: report them all
            listed = set(failed)
        failed = [sid for sid in failed if sid in listed]
    return deleted, failed
