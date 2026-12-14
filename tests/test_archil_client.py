"""Offline unit tests for ``elves/archil_client.py`` helpers (errors, redaction, retry, cleanup)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import archil
import pytest

import elves.archil_client as archil_client
from elves.config import Settings
from elves.preflight import PreflightError


class _FakeDisksAPI:
    def __init__(self) -> None:
        self.items: list[Any] = []
        self.created_names: list[str] = []
        self.got_ids: list[str] = []

    def list(self, *, name: str | None = None) -> list[Any]:
        return list(self.items)

    def create(self, *, name: str) -> Any:
        self.created_names.append(name)
        disk = SimpleNamespace(id="disk-new-1", name=name)
        return SimpleNamespace(disk=disk)

    def get(self, disk_id: str) -> Any:
        self.got_ids.append(disk_id)
        return SimpleNamespace(id=disk_id, name="elves-workshop")


class _FakeSandboxesAPI:
    def __init__(self, boxes: list[Any] | None = None) -> None:
        self.boxes = list(boxes or [])
        self.created_calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.created_calls.append(kwargs)
        return SimpleNamespace(id="sb-new", kwargs=kwargs)

    def list(self, *, labels: dict[str, str] | None = None) -> list[Any]:
        wanted = labels or {}
        matched = []
        for box in self.boxes:
            box_labels = getattr(box, "labels", None) or getattr(box, "kwargs", {}).get("labels", {})
            if all(box_labels.get(k) == v for k, v in wanted.items()):
                matched.append(box)
        return matched


class _FakeClient:
    def __init__(self, boxes: list[Any] | None = None) -> None:
        self.disks = _FakeDisksAPI()
        self.sandboxes = _FakeSandboxesAPI(boxes)


class _FakeSandbox:
    def __init__(
        self,
        box_id: str,
        *,
        agent: str = "elf-1",
        job: str = "job-1",
        run: str | None = None,
        status: str = "running",
        deleted: bool = False,
        stop_exc: Exception | None = None,
        delete_excs: list[Exception] | None = None,
    ) -> None:
        self.id = box_id
        self.labels = {"app": "elves", "job": job, "agent": agent, **({"run": run} if run else {})}
        self.status = status
        self.deleted = deleted
        self.stop_exc = stop_exc
        self.delete_excs = list(delete_excs or [])
        self.stop_calls = 0
        self.delete_calls = 0

    def stop(self) -> None:
        self.stop_calls += 1
        if self.stop_exc is not None:
            raise self.stop_exc

    def delete(self) -> None:
        self.delete_calls += 1
        if self.delete_excs:
            raise self.delete_excs.pop(0)
        self.deleted = True


def test_create_client_translates_region_error_and_reraises_other(monkeypatch: pytest.MonkeyPatch) -> None:
    def bad_archil(*, api_key: str, region: str) -> Any:
        if region == "bad-region":
            raise ValueError('Unknown region "bad-region". Valid regions: aws-us-east-1')
        raise ValueError("other init failure")

    monkeypatch.setattr(archil_client.archil, "Archil", bad_archil)
    with pytest.raises(PreflightError, match="is not an Archil region"):
        archil_client.create_client(Settings(archil_api_key="key-test", archil_region="bad-region"))

    with pytest.raises(ValueError, match="other init failure"):
        archil_client.create_client(Settings(archil_api_key="key-test", archil_region="aws-us-east-1"))


def test_disk_helpers_filter_exact_name_and_delegate(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_client = _FakeClient()
    fake_client.disks.items = [
        SimpleNamespace(id="d1", name="elves-workshop"),
        SimpleNamespace(id="d2", name="elves-workshop-other"),
    ]
    monkeypatch.setattr(archil_client, "create_client", lambda s: fake_client)
    settings = Settings(archil_api_key="key-test", elves_disk_id="d1")

    found = archil_client.find_workshop_disks(settings)
    assert [d.id for d in found] == ["d1"]

    disk_id, disk = archil_client.create_workshop_disk(settings)
    assert disk_id == "disk-new-1" and disk.name == "elves-workshop"

    opened = archil_client.open_workshop_disk(settings)
    assert opened.id == "d1" and fake_client.disks.got_ids == ["d1"]


def test_create_elf_sandbox_protects_core_labels_and_sets_mount() -> None:
    client = _FakeClient()
    disk = SimpleNamespace(id="d-main")
    archil_client.create_elf_sandbox(
        client,  # type: ignore[arg-type]
        disk,
        name="elves-j1-elf-1",
        job_id="j1",
        agent="elf-1",
        extra_labels={"app": "hijacked", "job": "other", "agent": "rogue", "run": "r-42"},
    )
    call = client.sandboxes.created_calls[-1]
    assert call["on_timeout"] == "delete"
    assert call["labels"] == {"app": "elves", "job": "j1", "agent": "elf-1", "run": "r-42"}
    assert isinstance(call["mounts"][0], archil.SandboxMountSpec)
    assert call["mounts"][0].subdirectory == "jobs/j1"

    archil_client.create_elf_sandbox(
        client,  # type: ignore[arg-type]
        disk,
        name="elves-j1-root",
        job_id="j1",
        agent="santa",
        subdirectory="",
    )
    assert client.sandboxes.created_calls[-1]["mounts"][0].subdirectory is None


def test_redact_secrets_covers_openai_codex_fine_grained_github_and_url_userinfo() -> None:
    samples = [
        "sk-ant-api03-abcdefghijklmnop",
        "sk-proj-abcdefghijklmnopqrstuvwxyz123456",
        "sk-svcacct-abcdefghijklmnopqrstuvwxyz123456",
        "sk-1234567890abcdefghijklmnop",
        "key-archil-secret-value-999",
        "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "ghp_1234567890abcdef",
        "github_pat_11AAAAA0A0123456789abcdef",
    ]
    joined = " | ".join(samples)
    out = archil_client.redact_secrets(joined)
    for secret in samples:
        assert secret not in out
    assert out.count("[REDACTED]") == len(samples)

    assert archil_client.redact_url_userinfo("https://user:secretpass@github.com/repo.git") == (
        "https://[REDACTED]@github.com/repo.git"
    )
    ordinary = "sk-anteater key-short bearer of news ghp_123 regular text"
    assert archil_client.redact_secrets(ordinary) == ordinary


def test_exec_with_retry_retries_transient_errors_and_forwards_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(archil_client.time, "sleep", sleeps.append)

    class _FakeExecBox:
        def __init__(self, errors: list[Exception]) -> None:
            self.errors = list(errors)
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def exec(self, command: str, **kwargs: Any) -> str:
            self.calls.append((command, kwargs))
            if self.errors:
                raise self.errors.pop(0)
            return "ok"

    assert archil_client.is_transient_error(ConnectionError("drop"))
    assert archil_client.is_transient_error(RuntimeError("connection reset by peer"))
    assert not archil_client.is_transient_error(RuntimeError("command exited 1"))

    cb = object()
    box = _FakeExecBox([ConnectionError("drop"), RuntimeError("process connection closed")])
    res = archil_client.exec_with_retry(
        box,
        "npm test",
        cwd="/work",
        env={"FOO": "1"},
        timeout_seconds=30,
        retries=3,
        backoff_seconds=0.25,
        on_output=cb,
        collect_output=False,
    )
    assert res == "ok"
    assert sleeps == [0.25, 0.5]
    assert box.calls[-1][1] == {
        "cwd": "/work",
        "env": {"FOO": "1"},
        "timeout_seconds": 30,
        "on_output": cb,
        "collect_output": False,
    }

    non_transient = _FakeExecBox([ValueError("bad command")])
    with pytest.raises(ValueError, match="bad command"):
        archil_client.exec_with_retry(non_transient, "bad", retries=3, backoff_seconds=0.1)
    assert len(non_transient.calls) == 1


def test_safe_delete_expose_port_and_cleanup_ordering(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archil_client.time, "sleep", lambda s: None)

    assert archil_client.expose_port_url(SimpleNamespace(expose_port=lambda p: "3000-host.archil.app"), 3000) == (
        "https://3000-host.archil.app"
    )
    assert archil_client.expose_port_url(SimpleNamespace(expose_port=lambda p: "http://localhost:3000"), 3000) == (
        "http://localhost:3000"
    )

    order: list[str] = []
    parent_santa = _FakeSandbox(
        "sb-santa",
        agent="santa",
        run="r1",
        stop_exc=RuntimeError("already stopped"),
        delete_excs=[RuntimeError("409 dependent fork")],
    )
    elf = _FakeSandbox("sb-elf", agent="elf-1", run="r1")
    gone = _FakeSandbox("sb-gone", agent="elf-2", run="r1", status="deleting")
    other_run = _FakeSandbox("sb-other", agent="elf-3", run="r2")

    class _TrackingBox(_FakeSandbox):
        def delete(self) -> None:
            order.append(self.id)
            super().delete()

    parent_santa.__class__ = _TrackingBox
    elf.__class__ = _TrackingBox
    client = _FakeClient([parent_santa, elf, gone, other_run])

    deleted, remaining = archil_client.cleanup_job_sandboxes(
        client,
        "job-1",
        keep_ids={"sb-elf"},
        run_token="r1",
        rounds=2,
        backoff_seconds=0.0,
    )
    assert deleted == ["sb-santa"] and remaining == []
    assert not elf.deleted and not other_run.deleted and gone.delete_calls == 0

    # First pass deletes elf-1 first; Santa exhausts safe_delete_sandbox retries (3x 409) then succeeds on pass 2.
    santa_2 = _FakeSandbox("sb-s2", agent="santa", delete_excs=[RuntimeError("409 conflict")] * 3)
    elf_2 = _FakeSandbox("sb-e2", agent="elf-1")
    gone_2 = _FakeSandbox("sb-g2", agent="elf-2", deleted=True)
    del_order: list[str] = []

    class _OrderBox(_FakeSandbox):
        def delete(self) -> None:
            del_order.append(self.id)
            super().delete()

    santa_2.__class__ = _OrderBox
    elf_2.__class__ = _OrderBox
    c2 = _FakeClient([santa_2, elf_2, gone_2])
    d2, f2 = archil_client.cleanup_sandboxes(c2, job_id="job-1")  # type: ignore[arg-type]
    assert del_order[0] == "sb-e2"
    assert sorted(d2) == ["sb-e2", "sb-s2"] and f2 == []


def test_redact_secrets_catches_a_token_joined_to_a_word_by_an_underscore() -> None:
    """`\\b` before a prefix fails after "_" (a word character), so these came back in clear (phase8, cycle 6)."""
    ghp = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    joined = [
        f"x_{ghp}",
        f"GITHUB_TOKEN_{ghp}",
        f"https://example.test/hook?token_{ghp}",
        "MY_KEY_sk-proj-abcdefghijklmnopqrstuvwxyz123456",
        "ARCHIL_key-archil-secret-value-999",
        "auth_Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "id_github_pat_11AAAAA0A0123456789abcdef",
        "BOT_TOKEN_123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw",
    ]
    for text in joined:
        out = archil_client.redact_secrets(text)
        assert "[REDACTED]" in out, text
        assert not any(part in out for part in (ghp, "abcdefghijklmnopqrstuvwxyz123456", "archil-secret", "eyJhbGci",
                                                "11AAAAA0A", "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw")), out
    # a prefix inside a longer word is still prose, and a key-shaped slug inside a generated job id stays readable
    ordinary = "task-1234567890abcdefghijklmnop monkey-business-plan-2026 xghp_1234567890abcdefgh 20261210-1340Z-turkey-dinner"
    assert archil_client.redact_secrets(ordinary) == ordinary
