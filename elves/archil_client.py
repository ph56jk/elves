"""Thin helpers around the Archil SDK: workshop disk and elf sandboxes."""

from __future__ import annotations

import logging
from typing import Any

import archil

from .config import Settings, require_archil_key, require_disk_id

log = logging.getLogger(__name__)

DEFAULT_IMAGE = "node:24-bookworm"


def create_client(settings: Settings) -> archil.Archil:
    return archil.Archil(api_key=require_archil_key(settings), region=settings.archil_region)


def create_workshop_disk(settings: Settings, name: str = "elves-workshop") -> tuple[str, Any]:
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
    vcpu_count: int = 2,
    mem_size_mib: int = 4096,
    max_ttl_seconds: int = 1800,
    mount_path: str = "/workshop",
    extra_labels: dict[str, str] | None = None,
) -> Any:
    """Start a sandbox that mounts the workshop disk. Always labelled and TTL-limited."""
    labels = {"app": "elves", "job": job_id, "agent": agent}
    if extra_labels:
        labels.update(extra_labels)
    return client.sandboxes.create(
        name=name,
        base_image=base_image,
        vcpu_count=vcpu_count,
        mem_size_mib=mem_size_mib,
        max_ttl_seconds=max_ttl_seconds,
        on_timeout="delete",
        labels=labels,
        mounts=[archil.SandboxMountSpec(disk=disk, path=mount_path)],
    )


def cleanup_sandboxes(client: archil.Archil, *, job_id: str | None = None) -> list[str]:
    """Stop and delete every sandbox labelled ``app=elves`` (optionally for one job)."""
    labels = {"app": "elves"}
    if job_id:
        labels["job"] = job_id
    deleted: list[str] = []
    for sandbox in client.sandboxes.list(labels=labels):
        sid = sandbox.id
        try:
            try:
                sandbox.stop()
            except Exception as exc:  # already stopped / being deleted
                log.debug("stop failed for %s: %s", sid, exc)
            sandbox.delete()
            deleted.append(sid)
        except Exception as exc:
            log.warning("could not delete sandbox %s: %s", sid, exc)
    return deleted
