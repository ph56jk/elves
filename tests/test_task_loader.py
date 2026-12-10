from pathlib import Path

import pytest

from elves.task_loader import MAX_TASK_FILE_CHARS, resolve_task


def test_inline_task_is_returned_stripped():
    assert resolve_task("  Build a tiny app.\n", None) == "Build a tiny app."
    assert resolve_task(task="\tWrite tests.  ", task_file=None) == "Write tests."


@pytest.mark.parametrize("text", ["", "   ", "\n\t  \r\n"])
def test_inline_task_must_not_be_empty_after_stripping(text):
    with pytest.raises(ValueError, match="empty after stripping"):
        resolve_task(text, None)


def test_exactly_one_source_is_required(tmp_path):
    path = tmp_path / "task.md"
    path.write_text("file task", encoding="utf-8")
    with pytest.raises(ValueError, match="exactly one task source"):
        resolve_task(None, None)
    with pytest.raises(ValueError, match="exactly one task source"):
        resolve_task("inline task", path)


def test_file_task_is_read_as_utf8_and_stripped(tmp_path):
    path = tmp_path / "task.md"
    path.write_text("\n  Build a smörgåsbord API with tests.  \n", encoding="utf-8")
    assert resolve_task(None, path) == "Build a smörgåsbord API with tests."


@pytest.mark.parametrize("text", ["", "   \n\t"])
def test_file_task_must_not_be_empty_after_stripping(tmp_path, text):
    path = tmp_path / "empty.md"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="empty after stripping"):
        resolve_task(None, path)


def test_missing_file_raises_friendly_file_not_found(tmp_path):
    path = tmp_path / "missing-task.md"
    with pytest.raises(FileNotFoundError, match="Task file not found"):
        resolve_task(None, path)


def test_directory_raises_value_error(tmp_path):
    directory = tmp_path / "tasks"
    directory.mkdir()
    with pytest.raises(ValueError, match="directory, not a file"):
        resolve_task(None, directory)


def test_file_over_character_limit_raises_value_error(tmp_path):
    path = tmp_path / "too-large.md"
    path.write_text("x" * (MAX_TASK_FILE_CHARS + 1), encoding="utf-8")
    with pytest.raises(ValueError, match="too large"):
        resolve_task(None, path)


def test_file_at_character_limit_is_allowed(tmp_path):
    path = tmp_path / "at-limit.md"
    text = "é" * MAX_TASK_FILE_CHARS
    path.write_text(text, encoding="utf-8")
    assert len(path.read_bytes()) > MAX_TASK_FILE_CHARS
    assert resolve_task(None, path) == text


def test_invalid_utf8_raises_friendly_value_error(tmp_path):
    path = tmp_path / "not-utf8.md"
    path.write_bytes(b"valid prefix \xff invalid")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        resolve_task(None, path)


@pytest.mark.parametrize("name", ["secret-santa.md", "todo-api.md", "url-shortener.md"])
def test_example_tasks_are_non_empty_and_mention_port_3000(name):
    path = Path(__file__).resolve().parents[1] / "examples" / name
    text = path.read_text(encoding="utf-8")
    assert text.strip()
    assert "port 3000" in text
    assert "npm install && npm start" in text
    assert resolve_task(None, path) == text.strip()
