"""Report publication must not let the job's sandboxes replace the publicly shared HTML."""

from __future__ import annotations

from elves.report import publish_report
from elves.workshop import write_result, write_task

from fakes import MemDisk


def test_shared_report_object_is_outside_the_writable_job_prefix():
    disk = MemDisk()
    job = "20261214-0000Z-report-integrity"
    write_task(disk, job, "Build a demo")
    write_result(disk, job, {"status": "done", "tests_passed": True})

    url = publish_report(disk, job)

    shared_key = url.removeprefix("https://share.invalid/").split("?", 1)[0]
    job_key = f"jobs/{job}/result/report.html"
    assert shared_key != job_key
    assert not shared_key.startswith(f"jobs/{job}/")

    rendered = disk.store[shared_key]
    attacker_html = b"<!doctype html><script>alert('replacement report')</script>"
    disk.put_object(job_key, attacker_html, "text/html")

    assert disk.store[job_key] == attacker_html  # the dashboard copy is inside the shared job mount
    assert disk.store[shared_key] == rendered  # the seven-day share-link object is not
