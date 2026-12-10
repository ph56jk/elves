"""Load a task description from inline text or a UTF-8 task file."""

from __future__ import annotations

from pathlib import Path

MAX_TASK_FILE_CHARS = 20_000


def _stripped_non_empty(text: str, source: str) -> str:
    stripped = text.strip()
    if not stripped:
        raise ValueError(f"{source} is empty after stripping whitespace.")
    return stripped


def resolve_task(task: str | None, task_file: Path | None) -> str:
    """Resolve the task text from exactly one of ``task`` or ``task_file``.

    Inline text and file contents are stripped before use. Task files must be
    UTF-8 text files of at most 20,000 characters.
    """
    if task is not None and task_file is not None:
        raise ValueError("Pass exactly one task source: got both task and task_file.")
    if task is None and task_file is None:
        raise ValueError("Pass exactly one task source: got neither task nor task_file.")

    if task is not None:
        return _stripped_non_empty(task, "task")

    assert task_file is not None
    path = Path(task_file)
    if path.is_dir():
        raise ValueError(f"Task file is a directory, not a file: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Task file not found: {path}") from exc
    except IsADirectoryError as exc:
        raise ValueError(f"Task file is a directory, not a file: {path}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"Task file is not valid UTF-8: {path} ({exc})") from exc

    if len(text) > MAX_TASK_FILE_CHARS:
        raise ValueError(
            f"Task file is too large: {path} has {len(text):,} characters "
            f"(limit {MAX_TASK_FILE_CHARS:,})."
        )
    return _stripped_non_empty(text, f"task file {path}")
