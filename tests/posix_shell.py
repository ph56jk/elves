"""Shared ``posix_shell()`` test helper: a real POSIX shell on Linux/macOS and on Windows.

Git for Windows ships ``sh.exe`` next to ``git.exe`` (``<root>/bin`` or ``<root>/usr/bin``), so real-git
test harnesses can run the bridge's shell command strings there too. ``sh`` is not on Windows PATH,
which is why plain ``shutil.which("sh")`` is not enough.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def posix_shell() -> str | None:
    """Path to a POSIX shell executable, or ``None`` when neither ``sh`` nor Git for Windows' is present."""
    if os.name != "nt":
        return shutil.which("sh")
    git = shutil.which("git")
    if git is None:
        return None
    for base in Path(git).resolve().parents[:3]:  # <root>/cmd/git.exe, <root>/mingw64/bin/git.exe, ...
        for shell in (base / "bin" / "sh.exe", base / "usr" / "bin" / "sh.exe"):
            if shell.is_file():
                return str(shell)
    return None
