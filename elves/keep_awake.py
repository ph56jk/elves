"""Best-effort idle-sleep inhibition while long-running Elves commands wait on sandboxes."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from .brains.base import which_absolute

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
_LINUX_HOLDER_CODE = "import sys; sys.stdin.read()"
_POLL_DELAY_SECONDS = 0.02
_WAIT_TIMEOUT_SECONDS = 1.0


@dataclass(frozen=True)
class KeepAwakeStatus:
    """Outcome of attempting to keep the local laptop awake."""

    active: bool
    backend: str
    warning: str | None = None


def _clean_reason(reason: str) -> str:
    collapsed = " ".join(str(reason or "Elves run in progress").split())
    return (collapsed or "Elves run in progress")[:120]


def _warn(on_warning: Callable[[str], None] | None, message: str) -> str:
    if on_warning is not None:
        try:
            on_warning(message)
        except Exception:
            pass
    return message


def _read_stderr_snippet(proc: Any) -> str:
    stderr = getattr(proc, "stderr", None)
    if stderr is None:
        return ""
    try:
        raw = stderr.read()
    except Exception:
        return ""
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = str(raw or "")
    return " ".join(text.split())[:160]


def _close_stream(stream: Any) -> None:
    if stream is None:
        return
    try:
        stream.close()
    except OSError:
        pass


def _release_process(proc: Any, *, close_stdin_first: bool = False) -> None:
    try:
        if close_stdin_first:
            _close_stream(getattr(proc, "stdin", None))
            try:
                proc.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                pass
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=_WAIT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=_WAIT_TIMEOUT_SECONDS)
                except Exception:
                    pass
            except Exception:
                pass
    finally:
        _close_stream(getattr(proc, "stdin", None))
        _close_stream(getattr(proc, "stderr", None))


def _default_windows_setter() -> Callable[[int], int] | None:
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    kernel32 = getattr(windll, "kernel32", None)
    if kernel32 is None:
        return None
    return getattr(kernel32, "SetThreadExecutionState", None)


@contextmanager
def keep_awake(
    reason: str = "Elves run in progress",
    *,
    enabled: bool = True,
    on_warning: Callable[[str], None] | None = None,
    platform: str | None = None,
    which: Callable[[str], str | None] = which_absolute,
    popen: Callable[..., Any] = subprocess.Popen,
    sleep: Callable[[float], None] = time.sleep,
    poll_delay: float = _POLL_DELAY_SECONDS,
    set_execution_state: Callable[[int], int] | None = None,
    python_executable: str | None = None,
    pid: int | None = None,
) -> Iterator[KeepAwakeStatus]:
    """Keep the host awake during ``run`` / ``hands`` on Linux, macOS, and Windows (best-effort).

    Never raises if the platform tool is unavailable or fails; invokes ``on_warning`` and yields
    control anyway so long jobs are never blocked by power-management setup. ``which`` looks in absolute
    ``PATH`` folders only: the run may start inside a pulled agent tree, and a '.' or empty entry would start
    its ``./caffeinate``.
    """
    if not enabled:
        yield KeepAwakeStatus(active=False, backend="disabled")
        return

    plat = (platform if platform is not None else sys.platform).lower()

    if plat == "darwin":
        caffeinate = which("caffeinate")
        if not caffeinate:
            msg = _warn(on_warning, "caffeinate was not found; the laptop may sleep during this run.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        current_pid = os.getpid() if pid is None else pid
        try:
            proc = popen(
                [caffeinate, "-i", "-w", str(current_pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            msg = _warn(on_warning, f"Could not start caffeinate ({exc}); continuing anyway.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        try:
            if poll_delay > 0:
                sleep(poll_delay)
            rc = proc.poll()
        except BaseException:  # e.g. Ctrl+C in the start-up poll: never leave caffeinate running
            _release_process(proc)
            raise
        if rc is not None:
            detail = _read_stderr_snippet(proc)
            _release_process(proc)
            suffix = f": {detail}" if detail else f" (exit {rc})"
            msg = _warn(on_warning, f"caffeinate exited early{suffix}; continuing anyway.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        try:
            yield KeepAwakeStatus(active=True, backend="caffeinate")
        finally:
            _release_process(proc)
        return

    if plat.startswith("linux"):
        inhibit = which("systemd-inhibit")
        if not inhibit:
            msg = _warn(on_warning, "systemd-inhibit was not found; the laptop may sleep during this run.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        py_exe = python_executable if python_executable is not None else sys.executable
        cmd = [
            inhibit,
            "--what=idle",
            "--who=Elves",
            f"--why={_clean_reason(reason)}",
            "--mode=block",
            py_exe,
            "-c",
            _LINUX_HOLDER_CODE,
        ]
        try:
            proc = popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            msg = _warn(on_warning, f"Could not start systemd-inhibit ({exc}); continuing anyway.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        try:
            if poll_delay > 0:
                sleep(poll_delay)
            rc = proc.poll()
        except BaseException:  # e.g. Ctrl+C in the start-up poll: never leave systemd-inhibit running
            _release_process(proc, close_stdin_first=True)
            raise
        if rc is not None:
            detail = _read_stderr_snippet(proc)
            _release_process(proc, close_stdin_first=True)
            suffix = f": {detail}" if detail else f" (exit {rc})"
            msg = _warn(on_warning, f"systemd-inhibit could not hold idle lock{suffix}; continuing anyway.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        try:
            yield KeepAwakeStatus(active=True, backend="systemd-inhibit")
        finally:
            _release_process(proc, close_stdin_first=True)
        return

    if plat == "win32":
        setter = set_execution_state if set_execution_state is not None else _default_windows_setter()
        if setter is None:
            msg = _warn(on_warning, "SetThreadExecutionState is unavailable; the laptop may sleep during this run.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        try:
            prev = setter(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
        except Exception as exc:
            msg = _warn(on_warning, f"SetThreadExecutionState failed ({exc}); continuing anyway.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        if prev == 0:
            msg = _warn(on_warning, "SetThreadExecutionState did not accept sleep inhibition; continuing anyway.")
            yield KeepAwakeStatus(active=False, backend="unavailable", warning=msg)
            return
        try:
            yield KeepAwakeStatus(active=True, backend="SetThreadExecutionState")
        finally:
            try:
                setter(ES_CONTINUOUS)
            except Exception:
                pass
        return

    msg = _warn(on_warning, f"Keep-awake is unsupported on platform {plat!r}; continuing anyway.")
    yield KeepAwakeStatus(active=False, backend="unsupported", warning=msg)
