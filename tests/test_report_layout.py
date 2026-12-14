"""Judge-facing report layout: long source material collapses, and Archil provenance stays visible."""

from __future__ import annotations

from elves.models import JobMetadata, SandboxUsage, WorkshopPlan
from elves.report import ReportData, render_report_html

T0 = 1_765_357_200_000  # 2025-12-10T09:00:00Z


def _usage() -> list[SandboxUsage]:
    return [
        SandboxUsage(agent="santa", sandbox_id="sbx-santa", started_ms=T0, ended_ms=T0 + 600_000, max_ttl_seconds=7620),
        SandboxUsage(agent="elf-1", sandbox_id="sbx-elf", started_ms=T0 + 1000, ended_ms=T0 + 600_000, max_ttl_seconds=3000),
    ]


def _report(spawn_mode: str) -> ReportData:
    return ReportData(
        job_id="layout",
        task="Build a report",
        meta=JobMetadata(job_id="layout", task="Build a report", created_at="now", sandboxes=_usage()),
        summary={"status": "done", "spawn_mode": spawn_mode},
    )


def _sandbox_table(page: str) -> str:
    return page.split("<h2>Archil sandboxes</h2>", 1)[1].split("</table>", 1)[0]


def test_the_full_task_is_collapsed_under_its_heading():
    task = "Build the app\n" + "x" * 14_000
    page = render_report_html(ReportData(job_id="layout", task=task))

    assert '<h2>Task</h2><details><summary>Full task</summary>' in page
    assert '<h2>Task</h2><details open' not in page
    task_section = page.split('<h2>Task</h2><details><summary>Full task</summary>', 1)[1].split("</details>", 1)[0]
    assert '<p class="full-task">' in task_section
    assert "Build the app" in task_section and "x" * 200 in task_section


def test_contract_details_are_closed_by_default():
    plan = WorkshopPlan(summary="plan", contract="# Contract\nlong text", tasks=[])
    page = render_report_html(ReportData(job_id="layout", plan=plan))

    assert '<details><summary>CONTRACT.md</summary>' in page
    assert '<details open><summary>CONTRACT.md</summary>' not in page


def test_archil_sandboxes_show_origin_and_ttl_for_a_fork_run():
    table = _sandbox_table(render_report_html(_report("fork")))

    assert "<th>Origin</th>" in table and "<th>TTL</th>" in table
    assert table.count("fork of santa") == 1
    assert table.count("created") == 1
    assert "2h 7m" in table  # Santa's 7,620-second TTL
    assert "50m" in table  # each elf's 3,000-second TTL


def test_archil_sandboxes_show_created_origin_for_a_create_run():
    table = _sandbox_table(render_report_html(_report("create")))

    assert table.count("created") == 2
    assert "fork of santa" not in table


def test_the_footer_names_sandbox_fork_only_for_a_fork_run():
    fork_page = render_report_html(_report("fork"))
    create_page = render_report_html(_report("create"))

    assert "Built on Archil: sandboxes + sandbox.fork() + shared disk" in fork_page
    assert "sandbox.fork()" not in create_page
    assert "Built on Archil: sandboxes + shared disk" in create_page


def test_the_recorded_north_pole_run_shows_six_elf_forks_and_their_ttls():
    import elves.snapshot as snapshot_mod
    from elves.report import collect_report_data

    snap = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    page = render_report_html(collect_report_data(snap.disk(), snap.job_id), now_ms=1_796_920_652_978)
    table = _sandbox_table(page)

    assert table.count("fork of santa") == 6
    assert table.count(">created<") == 1
    assert "2h 7m" in table and "50m" in table and "53m 9s" in table
    assert "Built on Archil: sandboxes + sandbox.fork() + shared disk" in page


def test_the_committed_sample_report_populates_the_ttl_column():
    from elves.report_sample import render_sample_report

    table = _sandbox_table(render_sample_report())

    assert "2h 35m" in table  # Santa's default 9,300-second TTL
    assert table.count("50m") >= 2  # the elf sandboxes' default 3,000-second TTL
