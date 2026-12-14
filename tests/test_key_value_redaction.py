"""Regression tests for job ids that contain the English words ``key-value``."""

from __future__ import annotations

import json

from elves.archil_client import redact_secrets
from elves.snapshot import export_job_snapshot
from fakes import MemDisk


def test_key_value_job_id_survives_redaction_and_snapshot_export():
    job_id = "20261214-1200Z-build-a-key-value-store"
    pull_line = f"Pull: uv run elves pull {job_id}"

    assert redact_secrets(job_id) == job_id
    assert redact_secrets("20261214-1200Z-key-value-store") == "20261214-1200Z-key-value-store"
    assert redact_secrets(f"{job_id}-2") == f"{job_id}-2"

    secret = "key-value-0123456789abcdef"
    disk = MemDisk()
    disk.put_object(f"jobs/{job_id}/task.md", f"# Task\n\nBuild {job_id}\n")
    disk.put_object(
        f"jobs/{job_id}/result/summary.json",
        json.dumps({"job_id": job_id, "pull": pull_line, "leak": f"token {secret}"}),
    )

    recorded = export_job_snapshot(disk, job_id)

    assert job_id in recorded.objects["task.md"].decode("utf-8")
    summary = recorded.objects["result/summary.json"].decode("utf-8")
    assert job_id in summary
    assert pull_line in summary
    assert secret not in summary
    assert summary.count("[REDACTED]") == 1


def test_key_prefixed_secret_shapes_are_still_redacted():
    for secret in (
        "key-0123456789abcd",
        "key-archil-secret-token-value",
        "key-valuestore-secret",
        "key-value-0123456789abcdef",
    ):
        assert secret not in redact_secrets(f"token {secret}")


def test_key_value_secret_inside_a_non_job_hyphenated_word_is_still_redacted():
    secret = "key-value-0123456789abcdef"

    assert redact_secrets(f"not-a-job-{secret}") == "not-a-job-[REDACTED]"
    assert redact_secrets(secret) == "[REDACTED]"


def test_job_id_redaction_context_cannot_cross_a_newline():
    secret = "key-value-0123456789abcdef"
    redacted = redact_secrets(f"20261214-1200Z-build-a\n{secret}")

    assert redacted == "20261214-1200Z-build-a\n[REDACTED]"


def test_job_id_redaction_context_is_bounded_to_valid_job_id_length():
    key_text = "key-valueabc"  # shortest possible key-shaped match: ``key-`` plus eight characters
    valid_prefix = "20261214-1200Z-" + "a" * 172 + "-"
    overlong_prefix = "20261214-1200Z-" + "a" * 173 + "-"
    assert len(valid_prefix) + len(key_text) == 200
    assert len(overlong_prefix) + len(key_text) == 201

    assert redact_secrets(valid_prefix + key_text) == valid_prefix + key_text
    assert redact_secrets(overlong_prefix + key_text) == overlong_prefix + "[REDACTED]"
    overlong_secret_suffix = "20261214-1200Z-" + "a" * 100 + "-key-" + "b" * 100
    assert redact_secrets(overlong_secret_suffix) == "20261214-1200Z-" + "a" * 100 + "-[REDACTED]"


def test_unicode_digits_do_not_count_as_a_job_id_timestamp():
    secret = "key-value-0123456789abcdef"
    prefix = "２０２６１２１４-１２００Z-x-"

    assert redact_secrets(prefix + secret) == prefix + "[REDACTED]"


def test_job_id_length_check_includes_dot_continuations():
    key_text = "key-valueabc"
    prefix = "20261214-1200Z-" + "a" * 100 + "-"
    valid_token = prefix + key_text + "." + "b" * 71
    overlong_token = prefix + key_text + "." + "b" * 72
    assert len(valid_token) == 200
    assert len(overlong_token) == 201

    assert redact_secrets(valid_token) == valid_token
    assert redact_secrets(overlong_token) == prefix + "[REDACTED]." + "b" * 72


def test_job_id_redaction_context_rejects_dotdot_path_segments():
    secret = "key-value-0123456789abcdef"
    prefix = "20261214-1200Z-a..b-"

    assert redact_secrets(prefix + secret) == prefix + "[REDACTED]"
