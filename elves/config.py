"""Configuration loading for Elves.

The only local secret is the ``.env`` file. It is loaded with python-dotenv and never printed.
"""

from __future__ import annotations

import os
import re
import tempfile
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
    elves_max_brains: int = 8
    elves_stall_timeout_seconds: int = 300

    def __repr__(self) -> str:  # never leak the key
        key = "<set>" if self.archil_api_key else "<unset>"
        return (
            f"Settings(archil_api_key={key}, archil_region={self.archil_region!r}, "
            f"elves_disk_id={self.elves_disk_id!r}, elves_model={self.elves_model!r}, "
            f"elves_santa_model={self.elves_santa_model!r}, "
            f"elves_santa_effort={self.elves_santa_effort!r}, "
            f"elves_elf_effort={self.elves_elf_effort!r}, "
            f"elves_max_brains={self.elves_max_brains!r}, "
            f"elves_stall_timeout_seconds={self.elves_stall_timeout_seconds!r})"
        )

    __str__ = __repr__


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


_VALID_EFFORTS = set(EFFORT_LEVELS)


def _clean_effort(value: str | None, var: str) -> str | None:
    value = _clean(value)
    if value is None:
        return None
    effort = value.lower()
    if effort not in _VALID_EFFORTS:
        valid = ", ".join(EFFORT_LEVELS)
        raise ConfigError(f"{var} must be one of {valid}; got {value!r}.")
    return effort



def _clean_int(value: str | None, var: str, minimum: int) -> int | None:
    value = _clean(value)
    if value is None:
        return None
    try:
        parsed = int(value, 10)
    except ValueError as exc:
        raise ConfigError(f"{var} must be an integer >= {minimum}; got {value!r}.") from exc
    if parsed < minimum:
        raise ConfigError(f"{var} must be an integer >= {minimum}; got {value!r}.")
    return parsed


def load_settings(env_path: Path | None = None) -> Settings:
    """Load settings from ``env_path`` (default ``./.env``) and the process environment.

    File values are merged explicitly instead of mutating ``os.environ``; non-empty process environment variables
    win (an empty ``export ARCHIL_API_KEY=`` must not hide the value in the file).
    """
    file_values = dotenv_values(dotenv_path=env_path if env_path is not None else Path.cwd() / ".env")
    env = {**file_values, **{key: value for key, value in os.environ.items() if value.strip()}}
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
    for field, var in (
        ("elves_santa_effort", "ELVES_SANTA_EFFORT"),
        ("elves_elf_effort", "ELVES_ELF_EFFORT"),
    ):
        value = _clean_effort(env.get(var), var)
        if value:
            kwargs[field] = value
    for field, var, minimum in (
        ("elves_max_brains", "ELVES_MAX_BRAINS", 1),
        ("elves_stall_timeout_seconds", "ELVES_STALL_TIMEOUT", 30),
    ):
        value = _clean_int(env.get(var), var, minimum)
        if value is not None:
            kwargs[field] = value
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


def _on_windows() -> bool:
    return os.name == "nt"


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
    # A fresh sibling created with O_EXCL: a pre-existing file or symlink is never followed.
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(b"".join(lines))
            fh.flush()
            os.fsync(fh.fileno())
        if not _on_windows():
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
