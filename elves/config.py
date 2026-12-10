"""Configuration loading for Elves.

The only local secret is the ``.env`` file. It is loaded with python-dotenv and never printed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""


EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")  # the choices of `claude --effort`


class Settings(BaseModel):
    archil_api_key: str | None = None
    archil_region: str = "aws-us-east-1"
    elves_disk_id: str | None = None
    elves_model: str = "sonnet"
    elves_santa_model: str = "opus"
    elves_santa_effort: str = "medium"  # `claude --effort` for Santa's planning and repair calls
    elves_elf_effort: str = "medium"  # `claude --effort` for every elf brain

    def __repr__(self) -> str:  # never leak the key
        key = "<set>" if self.archil_api_key else "<unset>"
        return (
            f"Settings(archil_api_key={key}, archil_region={self.archil_region!r}, "
            f"elves_disk_id={self.elves_disk_id!r}, elves_model={self.elves_model!r}, "
            f"elves_santa_model={self.elves_santa_model!r}, elves_santa_effort={self.elves_santa_effort!r}, "
            f"elves_elf_effort={self.elves_elf_effort!r})"
        )

    __str__ = __repr__


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from ``env_path`` (default ``./.env``) and the process environment.

    File values are merged explicitly instead of mutating ``os.environ``; process environment variables win.
    """
    file_values = dotenv_values(dotenv_path=env_path if env_path is not None else Path.cwd() / ".env")
    env = {**file_values, **os.environ}
    kwargs: dict[str, object] = {
        "archil_api_key": _clean(env.get("ARCHIL_API_KEY")),
        "elves_disk_id": _clean(env.get("ELVES_DISK_ID")),
    }
    for field, var in (
        ("archil_region", "ARCHIL_REGION"),
        ("elves_model", "ELVES_MODEL"),
        ("elves_santa_model", "ELVES_SANTA_MODEL"),
    ):
        value = _clean(env.get(var))
        if value:
            kwargs[field] = value
    for field, var in (("elves_santa_effort", "ELVES_SANTA_EFFORT"), ("elves_elf_effort", "ELVES_ELF_EFFORT")):
        value = _clean(env.get(var))
        if value:
            if value.lower() not in EFFORT_LEVELS:
                raise ConfigError(f"{var} must be one of {', '.join(EFFORT_LEVELS)}; got {value!r}")
            kwargs[field] = value.lower()
    return Settings(**kwargs)


def require_archil_key(settings: Settings) -> str:
    if not settings.archil_api_key:
        raise ConfigError("ARCHIL_API_KEY is not set. Add it to your .env file (see .env.example).")
    return settings.archil_api_key


def require_disk_id(settings: Settings) -> str:
    if not settings.elves_disk_id:
        raise ConfigError("ELVES_DISK_ID is not set. Run `elves init` to create the workshop disk.")
    return settings.elves_disk_id


_DISK_LINE = re.compile(rb"^\s*ELVES_DISK_ID\s*=")


def update_env_disk_id(env_path: Path, disk_id: str) -> None:
    """Set the ``ELVES_DISK_ID=`` line in ``env_path`` and leave every other byte untouched.

    The file's permissions are preserved. If the line is missing it is appended.
    """
    path = Path(env_path)
    mode = path.stat().st_mode & 0o7777 if path.exists() else 0o600
    data = path.read_bytes() if path.exists() else b""
    new_line = f"ELVES_DISK_ID={disk_id}".encode()
    lines = data.splitlines(keepends=True)
    replaced = False
    for i, line in enumerate(lines):
        if _DISK_LINE.match(line):
            ending = b"\r\n" if line.endswith(b"\r\n") else b"\n" if line.endswith(b"\n") else b""
            lines[i] = new_line + ending
            replaced = True
            break
    if not replaced:
        if lines and not lines[-1].endswith(b"\n"):
            lines[-1] += b"\n"
        lines.append(new_line + b"\n")
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"".join(lines))
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
