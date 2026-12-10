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
        snapshot = self.store.copy()  # the live dashboard thread may write while another thread lists
        for key in sorted(snapshot):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix):]
            if not recursive and "/" in rest:
                prefixes.add(prefix + rest.split("/", 1)[0] + "/")
            else:
                objects.append(SimpleNamespace(key=key, size=len(snapshot[key])))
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


def _share(self, key, expires_in=None):
    return SimpleNamespace(url=f"https://share.invalid/{key}?exp={expires_in}", expires_in=expires_in)


MemDisk.share = _share


class _Files:
    def __init__(self) -> None:
        self.uploaded: dict[str, bytes] = {}

    def upload_file(self, local_path, remote_path, *, mode=None):
        from pathlib import Path

        self.uploaded[remote_path] = Path(local_path).read_bytes()

    def download_file(self, remote_path, local_path):
        from pathlib import Path

        Path(local_path).write_bytes(self.uploaded[remote_path])


class _Proc:
    def __init__(self) -> None:
        self.disconnected = False

    def disconnect(self):
        self.disconnected = True

    def kill(self):
        pass


class ScriptedSandbox(FakeSandbox):
    """A sandbox whose answers depend on shared ``state`` (used to script merge conflicts and failing tests)."""

    def __init__(self, state: dict, **kwargs) -> None:
        super().__init__()
        self.state = state
        self.files = _Files()
        self.kwargs = kwargs
        self.runs: list[tuple[str, dict, _Proc]] = []  # background processes started with run()
        self.exposed: list[int] = []

    def exec(self, command, **kwargs):
        self.commands.append(command)
        st = self.state
        if "git merge --no-ff" in command and "origin/elf-2" in command and st.get("conflict") and not st.get("healed"):
            return FakeResult(exit_code=1, stdout="CONFLICT (content): Merge conflict in server.js")
        if "--diff-filter=U" in command:
            return FakeResult(stdout="" if st.get("healed") or not st.get("conflict") else "server.js\n")
        if command.startswith("git diff --name-only"):
            by_ref = st.get("diff_files_by_ref") or {}
            for ref, files_out in by_ref.items():
                if ref in command:
                    return FakeResult(stdout=files_out)
            return FakeResult(stdout="")
        if command.startswith("npm test"):
            fails = st.get("test_fail_until_heals", 0)
            if st.get("heals", 0) < fails:
                return FakeResult(exit_code=1, stdout="not ok 1 - something broke")
            return FakeResult(stdout="ok 1 - all good")
        if command.startswith("git log --graph"):
            return FakeResult(stdout=st.get("merge_graph", ""))
        if command.startswith("git log --format"):
            return FakeResult(stdout="abc1234 feat: some work\n")
        if "urllib.request" in command:
            return FakeResult(stdout="200\n")
        env = kwargs.get("env") or {}
        if "ELVES_DEPTH" in env:
            return FakeResult(stdout="[]\n")
        if "ELVES_LIMIT" in env:  # the bridge's bounded read helper: serve files written through upload_file
            import base64

            data = self.files.uploaded.get(env["ELVES_PATH"])
            if data is None:
                return FakeResult(exit_code=2, stderr="No such file or directory")
            if len(data) > int(env["ELVES_LIMIT"]):
                return FakeResult(exit_code=3, stderr="file is too large")
            return FakeResult(stdout=base64.b64encode(data).decode("ascii"))
        return FakeResult(stdout="ok\n")

    def run(self, command, **kwargs):
        proc = _Proc()
        self.runs.append((command, kwargs, proc))
        return proc

    def expose_port(self, port):
        self.exposed.append(port)
        return f"{port}-fake.example.app"

    def set_timeout(self, *a, **k):
        pass


class ScriptedClient(FakeClient):
    def __init__(self, state: dict) -> None:
        super().__init__()
        self.state = state
        outer = self

        class _Boxes:
            def create(self, **kwargs):
                box = ScriptedSandbox(outer.state, **kwargs)
                box.kwargs = kwargs
                outer.created.append(box)
                return box

        self.sandboxes = _Boxes()
