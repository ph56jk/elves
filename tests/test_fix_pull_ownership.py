"""A failed pull must never delete what another pull, or the user, put in its destination during the download.

pull_job decided whether it owned the destination before downloading the bundle (up to 1 GiB, with no progress),
then took whatever was there with mkdir(exist_ok=True). When git clone refused the folder that had been filled
meanwhile, the rollback removed it: another terminal's finished checkout and the user's edits were deleted.
"""

from __future__ import annotations

import pytest

from elves.pull import bundle_key, pull_job
from fakes import MemDisk
from test_pull_hardening import _bundle, _disk_with


class _DuringDownload(MemDisk):
    """Runs ``hook`` once inside get_object, where a real pull spends its time (the SDK buffers the whole bundle)."""

    def __init__(self, hook):
        super().__init__()
        self.hook = hook

    def get_object(self, key):
        data = super().get_object(key)
        hook, self.hook = self.hook, None
        if hook:
            hook()
        return data


@pytest.mark.parametrize("dest_before", ["missing", "empty folder"])
def test_a_losing_pull_never_deletes_the_checkout_and_edits_made_during_its_download(tmp_path, dest_before):
    bundle = _bundle(tmp_path, {"README.md": "# app\n", "server.js": "ok\n"})
    dest = tmp_path / "job-1"
    if dest_before == "empty folder":
        dest.mkdir()

    def other_terminal():  # a second `elves pull job-1` finishes first, and the user starts editing its checkout
        pull_job(_disk_with("job-1", bundle), "job-1", dest=dest)
        (dest / "my-notes.txt").write_text("mine", encoding="utf-8")

    slow = _DuringDownload(other_terminal)
    slow.put_object(bundle_key("job-1"), bundle, "application/octet-stream")
    with pytest.raises(FileExistsError, match="already exists and is not an empty directory"):
        pull_job(slow, "job-1", dest=dest)
    assert (dest / "server.js").is_file()
    assert (dest / "my-notes.txt").read_text(encoding="utf-8") == "mine"
