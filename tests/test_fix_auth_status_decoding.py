"""``check_auth`` must read ``claude auth status`` as UTF-8, whatever the Windows code page.

``default_auth_runner`` (behind every adapter's ``check_auth``: ``elves doctor`` and the non-Claude preflight) ran the
command with ``text=True`` and no encoding, so Python decoded the CLI's UTF-8 with the locale code page (cp1252 on
Western Windows). A byte that code page does not define, such as 0x90 in "Đ" (C4 90), killed the reader thread:
``stdout`` came back ``None`` and a logged-in user was reported as "claude auth status did not return JSON".
"""

from __future__ import annotations

import json
import locale
import subprocess
import sys

import pytest

import elves.brains.base as base
from elves.brains.claude import ClaudeAdapter

# What `claude auth status` prints for a subscription login, in raw UTF-8. The organization name is account data.
STATUS = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "orgName": "Đức's Organization"}


@pytest.fixture
def windows_code_page(monkeypatch):
    """Decode as a Western Windows laptop does: ``text=True`` without an encoding uses the locale code page."""
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252")


def test_a_logged_in_user_with_a_non_ascii_org_name_is_logged_in(monkeypatch, windows_code_page):
    data = json.dumps(STATUS, ensure_ascii=False).encode("utf-8")
    child = f"import sys\nsys.stdout.buffer.write({data!r})\n"
    real_run = subprocess.run
    seen: dict = {}

    def claude(argv, **kwargs):
        # The very arguments default_auth_runner passes: only the program is swapped for one that prints the status.
        seen.update(kwargs)
        return real_run([sys.executable, "-c", child], **kwargs)

    monkeypatch.setattr(base.subprocess, "run", claude)
    status = ClaudeAdapter().check_auth()
    assert (status.logged_in, status.auth_method, status.detail) == (True, "claude.ai", "Claude subscription login")
    assert (seen.get("encoding"), seen.get("errors")) == ("utf-8", "replace")
