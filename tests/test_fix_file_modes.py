"""Regression tests: ``write_file`` and ``edit_file`` keep a file's mode and write through in-tree symlinks.

Every write goes through the Archil SDK's ``files.upload_file``, which writes a temporary file next to the target,
``chmod``s it to the mode it is given and renames it onto the path (``mv -f``). The bridge always gave 0644, so
rewriting ``scripts/test.sh`` (git mode 100755) left it non-executable and ``git add -A`` committed the mode change,
and editing ``CLAUDE.md -> AGENTS.md`` replaced the link with a regular file while AGENTS.md kept the old text. The
upload fakes ignore ``mode`` and write in place, so the suite could not see either.
"""

from __future__ import annotations

import base64
import json
import os
import posixpath
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from elves import bridge as bridge_module
from elves.bridge import BridgeCore

from fakes import FakeResult, MemDisk


class SdkLikeSandbox:
    """An in-memory sandbox whose ``files.upload_file`` does what the SDK's does: a fresh file with exactly the given
    mode is renamed onto the path, replacing a symlink there instead of following it. The bridge's symlink scan and
    read helper are answered from the same state, the way the real scripts would answer them."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.modes: dict[str, int] = {}
        self.links: dict[str, str] = {}
        self.files = self

    def follow(self, path: str) -> str:
        """``path`` with every symlink in it resolved, as the kernel resolves it."""
        for _ in range(40):
            parts = [part for part in path.split("/") if part]
            for index in range(len(parts)):
                prefix = "/" + "/".join(parts[: index + 1])
                if prefix in self.links:
                    target = self.links[prefix]
                    base = target if target.startswith("/") else posixpath.join(posixpath.dirname(prefix), target)
                    path = posixpath.normpath(posixpath.join(base, *parts[index + 1 :]))
                    break
            else:
                return path
        raise AssertionError(f"symlink loop at {path}")

    def upload_file(self, local_path, remote_path, *, mode=None):
        self.links.pop(remote_path, None)  # mv -f onto a symlink replaces the link itself
        self.data[remote_path] = Path(local_path).read_bytes()
        self.modes[remote_path] = mode  # chmod "$ARCHIL_FILE_MODE" on the temporary file, which rename keeps

    def exec(self, command, **kwargs):
        env = kwargs.get("env") or {}
        path = env["ELVES_PATH"]
        if "ELVES_DEPTH" in env:  # the symlink scan: links in the path, then the mode of the file it names
            parts = [part for part in path.split("/") if part]
            found = [
                {"index": index, "target": self.links[current]}
                for index in range(len(parts))
                if (current := "/" + "/".join(parts[: index + 1])) in self.links
            ]
            return FakeResult(stdout=json.dumps(found) + "\n" + json.dumps(self.modes.get(self.follow(path))) + "\n")
        if "ELVES_LIMIT" in env:  # the read helper opens the path, so it reads through links
            real = self.follow(path)
            if real not in self.data:
                return FakeResult(exit_code=2, stderr="No such file or directory\n")
            return FakeResult(stdout=base64.b64encode(self.data[real]).decode("ascii"))
        raise AssertionError(f"unexpected exec: {command}")


def make_core(box: SdkLikeSandbox) -> BridgeCore:
    return BridgeCore(box, MemDisk(), job_id="j", agent="elf-1", cwd="/work")


def test_edit_file_and_write_file_keep_an_executable_executable():
    box = SdkLikeSandbox()
    box.data["/work/scripts/test.sh"] = b"#!/bin/sh\necho hi\n"
    box.modes["/work/scripts/test.sh"] = 0o755
    core = make_core(box)

    assert core.edit_file("scripts/test.sh", "echo hi", "echo bye").startswith("Edited")
    assert box.modes["/work/scripts/test.sh"] == 0o755  # was 0o644
    assert core.write_file("scripts/test.sh", "#!/bin/sh\necho again\n").startswith("Wrote")
    assert box.modes["/work/scripts/test.sh"] == 0o755
    assert box.data["/work/scripts/test.sh"] == b"#!/bin/sh\necho again\n"


def test_new_files_are_still_created_0644():
    box = SdkLikeSandbox()

    assert make_core(box).write_file("src/new.js", "export {}\n").startswith("Wrote")
    assert box.modes["/work/src/new.js"] == 0o644


def test_edit_file_and_write_file_write_through_an_in_tree_symlink():
    box = SdkLikeSandbox()
    box.data["/work/AGENTS.md"] = b"old rules\n"
    box.modes["/work/AGENTS.md"] = 0o644
    box.links["/work/CLAUDE.md"] = "AGENTS.md"
    core = make_core(box)

    assert core.edit_file("CLAUDE.md", "old", "new").startswith("Edited /work/CLAUDE.md")
    assert box.links == {"/work/CLAUDE.md": "AGENTS.md"}  # was replaced by a regular file
    assert box.data["/work/AGENTS.md"] == b"new rules\n"  # was left unedited
    assert core.write_file("CLAUDE.md", "rewritten\n").startswith("Wrote 10 bytes to /work/CLAUDE.md")
    assert box.links == {"/work/CLAUDE.md": "AGENTS.md"}
    assert box.data == {"/work/AGENTS.md": b"rewritten\n"}


def test_write_file_never_writes_through_a_link_that_leaves_its_root():
    box = SdkLikeSandbox()
    box.data["/etc/hosts"] = b"127.0.0.1 localhost\n"
    box.modes["/etc/hosts"] = 0o644
    box.links["/work/hosts"] = "/etc/hosts"

    assert make_core(box).write_file("hosts", "pwned\n").startswith("Wrote")
    assert box.data["/etc/hosts"] == b"127.0.0.1 localhost\n"
    assert box.data["/work/hosts"] == b"pwned\n" and "/work/hosts" not in box.links  # the link is replaced, as before


# ----------------------------------------------------------------------------- the real symlink scan helper
def run_scan(path: Path) -> list:
    script = bridge_module._LINK_SCAN_SCRIPT
    env = {**os.environ, "ELVES_SCRIPT": script, "ELVES_PATH": str(path), "ELVES_DEPTH": "1"}
    done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    return [json.loads(line) for line in done.stdout.splitlines()]


def test_the_link_scan_helper_reports_the_mode_of_the_regular_file_a_path_names(tmp_path):
    script = tmp_path / "run.sh"
    script.write_bytes(b"#!/bin/sh\necho hi\n")
    script.chmod(0o755)

    assert run_scan(script) == [[], stat.S_IMODE(script.stat().st_mode) & 0o777]
    if os.name != "nt":  # Windows has no executable bit
        assert run_scan(script)[1] == 0o755
    assert run_scan(tmp_path / "missing.sh") == [[], None]
    assert run_scan(tmp_path) == [[], None]  # a directory has no file mode to keep


@pytest.mark.skipif(os.name == "nt", reason="creating symlinks needs extra privileges on Windows")
def test_the_link_scan_helper_reports_the_mode_through_a_symlink(tmp_path):
    (tmp_path / "run.sh").write_bytes(b"#!/bin/sh\necho hi\n")
    (tmp_path / "run.sh").chmod(0o755)
    (tmp_path / "link.sh").symlink_to("run.sh")

    assert run_scan(tmp_path / "link.sh") == [[{"index": 0, "target": "run.sh"}], 0o755]


# ------------------------------------------------- a link target whose ".." follows a link (final-review finding)
class KernelLikeSandbox(SdkLikeSandbox):
    """Resolves links one component at a time, as the kernel does: in ``sub/../b.txt`` the link ``sub`` is
    followed before ``..`` applies, so the bridge's resolution on paper (normpath of the joined target) differs."""

    def follow(self, path: str) -> str:
        parts = [part for part in path.split("/") if part]
        resolved, hops = "/", 0
        while parts:
            part = parts.pop(0)
            if part == "..":
                resolved = posixpath.dirname(resolved) or "/"
            elif part != ".":
                candidate = posixpath.join(resolved, part)
                if candidate in self.links:
                    hops += 1
                    assert hops < 40, "symlink loop"
                    target = self.links[candidate]
                    parts = [p for p in target.split("/") if p] + parts
                    resolved = "/" if target.startswith("/") else resolved
                else:
                    resolved = candidate
        return resolved


def _layout_where_paper_and_kernel_disagree() -> KernelLikeSandbox:
    box = KernelLikeSandbox()
    box.links["/work/sub"] = "x/y"  # a directory link
    box.links["/work/a"] = "sub/../b.txt"  # the kernel reaches /work/x/b.txt; normpath on paper says /work/b.txt
    box.data["/work/x/b.txt"], box.modes["/work/x/b.txt"] = b"the real target\n", 0o755
    box.data["/work/b.txt"], box.modes["/work/b.txt"] = b"an unrelated file\n", 0o644
    return box


def test_a_link_whose_target_climbs_out_of_another_link_never_edits_an_unrelated_file():
    box = _layout_where_paper_and_kernel_disagree()
    core = make_core(box)

    assert "1 replacement" in core.edit_file("a", "the real target", "edited")
    assert core.write_file("a", "written\n").startswith("Wrote")

    assert box.data["/work/b.txt"] == b"an unrelated file\n"  # never the file the resolution on paper names
    assert box.modes["/work/b.txt"] == 0o644
    assert box.data["/work/a"] == b"written\n" and box.modes["/work/a"] == 0o755  # as before: at the path itself
