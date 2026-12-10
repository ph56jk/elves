"""Shared in-memory fakes for the offline tests."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace


class MemDisk:
    """Minimal stand-in for an Archil Disk (object API)."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    def put_object(self, key, body, content_type=None):
        self.store[key] = body.encode() if isinstance(body, str) else bytes(body)

    def get_object(self, key):
        if key not in self.store:
            raise KeyError(key)
        return self.store[key]

    def append_object(self, key, body, content_type=None):
        self.store[key] = self.store.get(key, b"") + bytes(body)

    def list_objects(self, prefix=None, *, recursive=False, **_):
        prefix = prefix or ""
        objects, prefixes = [], set()
        for key in sorted(self.store):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix):]
            if not recursive and "/" in rest:
                prefixes.add(prefix + rest.split("/", 1)[0] + "/")
            else:
                objects.append(SimpleNamespace(key=key, size=len(self.store[key])))
        return SimpleNamespace(objects=objects, common_prefixes=sorted(prefixes), is_truncated=False)


@dataclass
class FakeResult:
    exit_code: int = 0
    status: str = "completed"
    stdout: str = ""
    stderr: str = ""


class FakeSandbox:
    """Records commands; ``fail_on`` makes matching commands exit non-zero."""

    _counter = 0

    def __init__(self, fail_on: str | None = None) -> None:
        FakeSandbox._counter += 1
        self.id = f"sbx-{FakeSandbox._counter}"
        self.fail_on = fail_on
        self.commands: list[str] = []
        self.stopped = False
        self.deleted = False

    def exec(self, command, **_):
        self.commands.append(command)
        if self.fail_on and self.fail_on in command:
            return FakeResult(exit_code=1, stderr=f"simulated failure for {self.fail_on}")
        return FakeResult(stdout="ok\n")

    def stop(self, **_):
        self.stopped = True

    def delete(self):
        self.deleted = True


class FakeSandboxes:
    def __init__(self, owner) -> None:
        self.owner = owner

    def create(self, **kwargs):
        box = FakeSandbox(fail_on=self.owner.fail_on if kwargs.get("labels", {}).get("agent") != "santa" else None)
        box.kwargs = kwargs
        self.owner.created.append(box)
        return box


class FakeClient:
    def __init__(self, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.created: list[FakeSandbox] = []
        self.sandboxes = FakeSandboxes(self)
