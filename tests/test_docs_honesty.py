"""Pin the honesty wording of public benchmark, isolation, and requirement claims in docs/*.md."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def _doc(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


def test_brand_rules_require_exact_run_scope_and_speedup_context() -> None:
    brand = _doc("brand.md")
    assert "10/10 Phase 5 runs + 1 baseline done" in brand
    assert "2e45941" in brand
    assert "combined-effect comparisons" in brand
    assert "#7 → #8 = 1.21× (n=1)" in brand
    assert "0 host files written" not in brand


def test_brains_doc_separates_current_isolation_from_historical_host_evidence() -> None:
    brains = _doc("BRAINS.md")
    assert "each empty `-C` working directory stayed empty (`contained_dir_clean=true`)" in brains
    assert "0 host files written" not in brains


def test_isolation_claims_say_what_was_measured_and_no_more() -> None:
    """`elves doctor` counts the brain's tool calls and checks that its probe file landed in the sandbox and not at
    one laptop path; a contained run checks the empty working directory it ran in. Neither looks at the rest of the
    laptop, and the brain CLI itself runs there, so no page may say the laptop was untouched (PRIORITIES v9 #3)."""
    pages = {
        "README.md": (ROOT / "README.md").read_text(encoding="utf-8"),
        "SUBMISSION.md": (ROOT / "SUBMISSION.md").read_text(encoding="utf-8"),
        "docs/index.html": _doc("index.html"),
        "docs/BRAINS.md": _doc("BRAINS.md"),
    }
    for name, text in pages.items():
        for claim in ("laptop untouched", "0 host files written", "0` host files written", "host execution"):
            assert claim not in text, f"{name} still says {claim!r}"
    for name in ("README.md", "docs/index.html", "docs/BRAINS.md"):
        assert "the probe file was written in the sandbox, not on the laptop" in pages[name], name


def test_faq_states_exact_run_scope_host_evidence_and_brain_requirements() -> None:
    faq = _doc("FAQ.md")
    assert "10/10 Phase 5 runs + 1 baseline" in faq
    assert "`claude.ai` subscription (required, because Santa always plans with Claude)" in faq
    assert "ChatGPT/Codex CLI login is optional and only needed for teams that include `codex`" in faq
    assert "historical contained runs Codex's empty `-C` working directories stayed empty" in faq
    assert "0 host files written" not in faq


def test_demo_guide_uses_exact_run_scope() -> None:
    demo = _doc("DEMO.md")
    assert "10/10 Phase 5 runs + 1 baseline" in demo
    assert "10/10 verified live Archil runs" not in demo


def test_video_guide_uses_current_fork_and_north_pole_evidence() -> None:
    video = _doc("VIDEO.md")
    assert "the whole stop, fork and restart took `8.8 s`" in video
    assert "the `sandbox.fork()` call took `8.8 s`" not in video, "8.8 s times stop + fork + restart, not fork() alone"
    assert "Neither path has been timed on a live run yet" not in video
    assert "--team claude:3,codex:3" in video
    assert "This task ran live as Phase 5 `#10`" in video
    assert "921.7 s" in video
    assert "This task has not been run live yet" not in video
    assert "Codex CLI login is optional unless the team uses codex" in video


def test_readme_and_submission_lead_with_the_demo_and_state_exact_run_scope() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    submission = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    demo = "uvx --from git+https://github.com/ph56jk/elves elves demo"
    assert readme.index(demo) < readme.index("ARCHIL_API_KEY"), "a judge without a key sees the demo first"
    assert demo in submission
    assert "10/10 Phase 5 runs + 1 baseline done" in readme
    assert "10 end-to-end live Archil runs" not in readme, "Baseline + Phase 5 #1-#10 is 11 runs"
    assert "closest pair #7 → #8: 1.21×, n=1; in all three pairs the task file gained acceptance checks in between" in readme
    assert "like-for-like" not in readme
    assert "10/10 Phase 5 live Archil runs + 1 baseline" in submission
    assert "`devin`, `pi`, `agy`, `opencode`, and `hermes` remain disabled" not in readme



def test_fork_time_is_stop_fork_restart_and_run_8_codex_is_not_shown_isolated() -> None:
    """The 8.8 s chat line times stop Santa + fork every elf + restart Santa (orchestrator._spawn_elves_via_fork).

    Archil refused to fork a running or a paused Santa with the disk mounted (docs/ARCHIL_NOTES.md spike B and C), and
    the three fork() calls alone took 1.49 s. Run #8, the site's fork figure, ran Codex contained (before 558ff5c).
    """
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    index = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    faq = _doc("FAQ.md")
    for name, text in (("README.md", readme), ("index.html", index), ("FAQ.md", faq), ("brand.md", _doc("brand.md"))):
        lowered = text.lower()
        for wrong in ("pauses santa", "warm-clones", "warm clone", "fork call within", "sandbox.fork()</code> call took"):
            assert wrong not in lowered, f"{name} still says {wrong!r}"
        assert "0.73 s</code> empty create" not in text and "cold empty sandboxes" not in text, name
    assert "Elves stops Santa once (Archil refuses to fork a running or paused sandbox that has a disk mounted" in readme
    assert "the three `fork()` calls alone took `1.49 s`" in faq
    assert "stop · fork · start 8.8 s" in index
    svg = (DOCS / "img" / "architecture.svg").read_text(encoding="utf-8")
    assert ">8.8 s with stop+start</text>" in svg and "warm /work" not in svg
    assert "is stopped, forked into the elf sandboxes with sandbox.fork() and started again, in 8.8 seconds" in svg
    figure = index[index.index('<figure class="fork-card"') : index.index("</figure>", index.index('<figure class="fork-card"'))]
    assert "codex, contained in this run" in figure and ">contained in #8</text>" in figure
    assert figure.count(">0 local tools</text>") == 2, "only the two Claude elves of Run #8 had no local tools"
    meta = [line for line in index.splitlines() if 'name="twitter:description"' in line or 'property="og:description"' in line]
    assert len(meta) == 2 and not any("verified live runs" in line or "speedup" in line for line in meta), meta
    assert "× speedup" not in index, "3.04x and 2.07x are combined effects (2e45941 + Wave 1), see brand.md"
    assert index.count("cheaper (combined effect)</span>") == 2
    # The README's first image: the same fork wording, and a strip number that needs no caveat
    for name in ("banner.svg", "banner-dark.svg", "banner-light.svg"):
        banner = (DOCS / "img" / name).read_text(encoding="utf-8")
        assert "speedup" not in banner and ">sandbox.fork() · 8.8 s<" not in banner, name
        assert ">stop · fork · start 8.8 s</text>" in banner and ">0 repair rounds</text>" in banner, name
        assert "santa is stopped, forked with sandbox.fork() into elf-1" in banner, name
    assert "**Warm fork" not in readme and "**Fork from a stopped Santa (`stop()` → `fork()` → `start()`):**" in readme
    assert "| 109/109 elf-written app tests · 51/51 HTTP checks (runs #8–#10)" in readme  # not the Elves suite
    # The code shares a copy outside every mount (report.SHARED_REPORTS_PREFIX), not the in-job result/report.html
    from elves.report import SHARED_REPORTS_PREFIX

    assert f"<code>{SHARED_REPORTS_PREFIX}/&lt;id&gt;/report.html</code>, outside every sandbox's mount" in index
    assert "<code>result/report.html</code> receipt" not in index


def _refused_attach_commit_calls(snapshot_path: Path) -> tuple[int, int]:
    """(attach_commit calls, refused ones) in a recording's bridge audit lines (``kind`` absent; stream lines repeat them)."""
    import json

    from elves.snapshot import load_snapshot

    calls = refused = 0
    for rel, data in load_snapshot(snapshot_path).objects.items():
        if not (rel.startswith("logs/") and rel.endswith(".jsonl")):
            continue
        for line in data.decode("utf-8", "replace").splitlines():
            entry = json.loads(line)
            if entry.get("tool") == "chat_say" and entry.get("kind") is None and (entry.get("args") or {}).get("attach_commit"):
                calls += 1
                refused += not entry.get("ok")
    return calls, refused


def test_docs_say_the_recorded_runs_typed_commit_ids_because_attach_commit_was_refused() -> None:
    """Runs #8-#10 predate 2f2c0e4 (`git rev-parse --short A B` exits 128): the bridge refused every attach_commit."""
    from elves.snapshot import bundled_snapshots

    counts = {path.name[:15]: _refused_attach_commit_calls(path) for path in bundled_snapshots()}
    assert counts == {"20261210-1622Z-": (15, 15), "20261210-1611Z-": (6, 6)}, counts
    faq, readme = _doc("FAQ.md"), (ROOT / "README.md").read_text(encoding="utf-8")
    assert "every `attach_commit` call was refused (6/6 and 15/15)" in faq
    assert "every `chat_say(attach_commit=true)` call was refused (6/6 and 15/15" in readme
    assert "attach_commit=true)` verified on `origin`)" not in faq
    assert "a commit id the bridge verified" not in _doc("DEMO.md")
    assert "with a commit id the bridge verified on `origin`" not in _doc("VIDEO.md")
    for name, text in (("FAQ.md", faq), ("README.md", readme), ("DEMO.md", _doc("DEMO.md")), ("VIDEO.md", _doc("VIDEO.md"))):
        assert "2f2c0e4" in text and "git ls-remote" in text, name


def test_architecture_security_and_say_docs_match_the_code_and_the_capture() -> None:
    arch = _doc("ARCHITECTURE.md")
    tree = arch[arch.index("## Exact shared-disk layout") :]
    tree = tree[: tree.index("### Object contents")]
    served = tree[tree.index("└── result/") :]
    assert "repo.bundle" not in served, "pull.BUNDLE_DIR is export/: result/ is served on a public port"
    assert "├── export/\n│   └── repo.bundle" in tree and "shared-reports/<id>/report.html" in tree
    assert "signs that second copy" in arch  # report.publish_report shares SHARED_REPORTS_PREFIX, not result/
    security = _doc("SECURITY.md")
    assert "best effort, and ignores a failure" not in security  # orchestrator._bound_fork_lifetime raises
    assert "(`write_file`/`edit_file` do not)" not in security  # bridge.edit_file calls _reject_symlink_escape
    capture = (DOCS / "demo-run" / "say-watch-mock.txt").read_text(encoding="utf-8")
    assert "acknowledg" not in capture and "(3 still running)" in capture
    for name in ("FAQ.md", "CLI.md"):
        assert "acknowledged" not in _doc(name), f"{name}: say-watch-mock.txt shows no acknowledgement"
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "verify_quickstart" not in ci and "`verify_quickstart.sh`)" not in _doc("PLATFORMS.md")


def test_cost_rates_cite_archils_price_list() -> None:
    """$0.055/vCPU-hour and $0.020/GiB-hour are the Developer/Team prices on archil.com/pricing (read 2026-12-14)."""
    from elves import cost

    assert (cost.VCPU_HOUR_USD, cost.GIB_HOUR_USD) == (0.055, 0.020)
    assert "https://archil.com/pricing" in (cost.__doc__ or "")
    readme, faq = (ROOT / "README.md").read_text(encoding="utf-8"), _doc("FAQ.md")
    for name, text in (("README.md", readme), ("FAQ.md", faq)):
        assert "published Developer and Team rates" in text and "(https://archil.com/pricing), read 2026-12-14" in text, name
    assert "Archil's Free plan allows `5` concurrent sandboxes" in readme and "has not been run on a Free account" in readme
    # "fits" the Free plan was half true: 4 sandboxes fit its cap, but every lifetime Elves asks for exceeds 30 minutes
    from elves.orchestrator import elf_ttl_seconds, santa_ttl_seconds

    defaults = (santa_ttl_seconds(1200, 30), elf_ttl_seconds(1200))  # `elves run` defaults: --timeout 1200, --keep-alive 30
    assert defaults == (9300, 3000) and santa_ttl_seconds(0, 0) == 5100 and min(*defaults, 5100) > 30 * 60
    assert (
        "lifetimes beyond 30 minutes: `9300 s` for Santa and `3000 s` per elf by default, and never less than `5100 s` "
        "for Santa." in readme
    )
    assert "Santa plus the default 3 elves" not in readme, "the default is --elves auto (elves/cli.py)"
    # 5 sandboxes = Santa + up to 4 elves: the QA elf runs in Santa's sandbox (orchestrator: sandbox_id=run.santa.id)
    assert "Santa plus up to 4 elves fits that cap (`--elves 4` or fewer; the QA elf runs in Santa's sandbox)" in readme


def test_readme_archil_bullets_are_grounded_in_run_10_public_qa_and_ttl_records() -> None:
    """The two Archil bullets name only behavior and numbers visible in bundled Run #10."""
    import json

    import elves.snapshot as snapshot_mod

    snap = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    assert snap.job_id == "20261210-1622Z-north-pole-workshop-dashboard"
    objects = snap.objects
    meta = json.loads(objects["meta.json"])
    summary = json.loads(objects["result/summary.json"])
    qa_log = objects["logs/qa-elf.jsonl"].decode("utf-8", "replace")
    chats = [json.loads(objects[key]) for key in objects if key.startswith("chat/")]
    qa_chat = next(message for message in chats if message["agent"] == "qa-elf")

    app_url = summary["app_url"]
    assert app_url.startswith("https://3000-") and app_url.endswith(".archil.app")
    assert app_url in qa_log
    assert "npm i playwright@latest" in qa_log
    assert "npx playwright install --with-deps chromium" in qa_log
    assert "import {chromium} from 'playwright'" in qa_log
    assert "QA round 1 passed (138 checks)" in qa_chat["message"]
    assert "headless Chromium" in qa_chat["message"]
    assert all(sandbox["agent"] != "qa-elf" for sandbox in meta["sandboxes"])

    ttl_caps = {sandbox["agent"]: sandbox["max_ttl_seconds"] for sandbox in meta["sandboxes"]}
    assert ttl_caps["elf-5"] == 3189
    assert all(ttl_caps[f"elf-{index}"] == 3000 for index in (1, 2, 3, 4, 6))

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "the QA elf's MCP tool calls execute in Santa's sandbox (no separate QA sandbox)" in readme
    assert "test the app's own `expose_port` URL, never localhost" in readme
    assert "passed `138` checks with API requests and Playwright headless Chromium" in readme
    assert "before each dependency wave Elves extends Santa and elf TTLs" in readme
    assert "Run `#10` records `elf-5` at `3189 s`" in readme
    assert "the other elf caps stayed at the `3000 s` one-round size" in readme


def test_submission_counts_of_the_property_and_fault_suites_match_the_tests() -> None:
    import re
    import subprocess
    import sys

    submission = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    collected = {}
    for name, count in (("test_scheduler_properties.py", 252), ("test_e2e_faults.py", 39)):
        out = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider", f"tests/{name}"],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        ).stdout
        assert re.search(rf"\b{count} tests? collected", out), (name, out[-300:])
        collected[name] = out
    # 252 pytest cases, not 252 DAGs: seeded scheduler simulations, seeded random graphs for cycles, targeted cases
    cases = [line for line in collected["test_scheduler_properties.py"].splitlines() if "::" in line]
    seeded = [case for case in cases if "[seed-" in case]
    cycles = [case for case in seeded if "test_random_graphs_report_exactly_the_tasks_on_cycles[" in case]
    assert (len(cases), len(seeded) - len(cycles), len(cycles), len(cases) - len(seeded)) == (252, 160, 80, 12)
    assert "runs `252` scheduler property cases. `160` are seeded simulations of random DAGs and flat plans" in submission
    assert "`80` random graphs must report exactly the tasks on a dependency cycle; `12` are targeted cases." in submission
    assert "seeded random DAGs (`60` seeds)" not in submission and "`39` end-to-end failure injections" in submission
    points = re.findall(r"test_ctrl_c_cancels_and_cleans_up_everything\[([a-z-]+)\]", collected["test_e2e_faults.py"])
    # The QA points stop the showtime lap (test_e2e_faults.LAPS): the pipeline and the dashboard have 6 phases.
    phases = {{"qa": "showtime"}.get(point.split("-", 1)[0], point.split("-", 1)[0]) for point in points}
    assert (len(points), len(phases)) == (18, 6) and phases == {"init", "plan", "spawn", "work", "integrate", "showtime"}
    assert any(point.startswith("qa-") for point in points)
    assert "a Ctrl+C at `18` points across all `6` phases, from init to showtime and its QA)" in submission
    # The seeded simulations use TaskQueue's default, hard waves; live runs pass soft_cross_elf=True (depth judge, cycle 6).
    props = (ROOT / "tests" / "test_scheduler_properties.py").read_text(encoding="utf-8")
    assert "queue = TaskQueue(tasks)" in props and "soft_cross_elf" not in props
    assert "(these drive the hard-wave scheduler, `soft_cross_elf=False`; the same-wave soft handoffs that live runs use have example tests only)" in submission
    assert "all 10 live Archil runs" not in _doc("PLATFORMS.md")


def test_readme_receipts_counts_are_the_ones_receipts_prints_for_the_recordings() -> None:
    """README's overall verdict counts are recomputed from the bundled recordings.

    The user-facing summary line now leads with the agent/orchestrator provenance split; the README sentence cites
    the overall verdict counts, which remain part of the same receipts report.
    """
    import re

    from elves.report import collect_report_data
    from elves.snapshot import bundled_snapshots, load_snapshot

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    runs = {"20261210-1611Z-": "#8", "20261210-1622Z-": "#10"}
    found = {}
    for path in bundled_snapshots():
        snap = load_snapshot(path)
        run = next(label for prefix, label in runs.items() if snap.job_id.startswith(prefix))
        receipts = collect_report_data(snap.disk(), snap.job_id).receipts
        line = (
            f"{receipts.total} claims: {receipts.verified} verified, {receipts.consistent} consistent, "
            f"{receipts.contradicted} contradicted, {receipts.unverifiable} unverifiable"
        )
        found[run] = line
        ticked = re.sub(r"(\d+)", r"`\1`", line)  # README writes numbers as code
        assert f"Run `{run}` ({ticked})" in readme, (run, line)
    assert set(found) == {"#8", "#10"} and all(" 0 contradicted" in line for line in found.values())


def test_readme_run_table_ratios_and_costs_come_from_the_recorded_numbers() -> None:
    """Numbers judge, cycle 5: a work-phase ratio sat in a total-time table, the baseline showed an illustrative cost
    from a summary-box example (the estimator came after the run), and a fuzz run time had no record."""
    import re

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    rows = {line.split("|")[1].strip(): line for line in readme.splitlines() if line.startswith("| ") and "`2026" in line}
    timings = {
        run: [float(x) for x in re.search(r"`([\d.]+)s / ([\d.]+)s / ([\d.]+)s`", line).groups()]
        for run, line in rows.items()
        if re.search(r"`[\d.]+s / [\d.]+s / [\d.]+s`", line)
    }
    total = timings["Phase 5 #4"][0] / timings["Phase 5 #7"][0]
    work = timings["Phase 5 #4"][2] / timings["Phase 5 #7"][2]
    assert (round(total, 2), round(work, 2)) == (2.23, 2.75)
    assert f"{total:.2f}× faster in total than #4 ({work:.2f}× in the work phase; different team)" in rows["Phase 5 #7"]
    assert "~$0.072" not in rows["Baseline"] and "cost not recorded" in rows["Baseline"]
    index = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    assert "over 3× cheaper" not in index and "up to 3.5× cheaper in Archil sandbox compute" in index
    assert "29.9 min" not in _doc("FAQ.md")


def test_site_links_the_real_run_10_report_and_readme_defines_phase_5_and_wave_1() -> None:
    """First-ten-minutes judge, cycle 5: the nav, hero and Architecture buttons opened the fake-data sample report
    (1 merge conflict, 1 repair round), and "Phase 5", "Wave 1" and "combined effect" were never defined."""
    import re

    index = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    real = "demo-run/run10-north-pole-report.html"
    assert (DOCS / real).is_file()
    for link in (
        f'<a class="opt" href="{real}">Run #10 report</a>',
        f'<a href="{real}">Run #10 report</a>',
        f'<a class="btn primary" href="{real}">Open the Run #10 report</a>',
    ):
        assert link in index, link
    assert index.count('href="sample-report.html"') == 1
    assert '<a href="sample-report.html">sample-report.html (layout sample, fake data)</a>' in index
    assert "Generated offline from fake data" in (DOCS / "sample-report.html").read_text(encoding="utf-8")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    runs = re.findall(r"^\| \**Phase 5 #(\d+)\** \| `(\d{8})-(\d{4})Z-", readme, re.M)
    baseline = re.search(r"^\| Baseline \| `(\d{8})-(\d{4})Z-", readme, re.M)
    assert sorted(int(n) for n, _, _ in runs) == list(range(1, 11)) and {d for _, d, _ in runs} == {"20261210"}
    assert baseline and baseline.group(1) == "20261210" and baseline.group(2) < min(hm for _, _, hm in runs)
    assert "*Phase 5* is the series of 10 live Archil runs recorded on 2026-12-10 (`#1`–`#10`; the baseline ran earlier" in readme
    assert "*Wave 1 soft handoffs* (`cdb253d`)" in readme and "Wave 1 and `2e45941`" in readme
    assert "Phase 5 is the series of 10 live runs recorded on 2026-12-10; with Wave 1 soft handoffs" in index
    assert "[Replay of real Run #10's team chat](https://ph56jk.github.io/elves/#replay)" in readme and 'id="replay"' in index


def test_readme_archil_sdk_table_lists_the_calls_the_code_makes() -> None:
    """Archil judge, cycle 5: the SDK table left out disks.list, head_object, start and refresh, which the code calls."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    start = readme.index("| Archil SDK call | How Elves uses it |")
    table = readme[start : readme.index("\n\n", start)]
    code = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "elves").rglob("*.py"))
    calls = {
        "client.disks.list(name=...)": "client.disks.list(name=name)",
        "Sandbox.start(wait=True)": "run.santa.start(wait=True)",
        "Sandbox.refresh()": 'getattr(sandbox, "refresh", None)',
        "Disk.head_object(key)": 'getattr(disk, "head_object", None)',
    }
    for row, site in calls.items():
        assert f"| `{row}`" in table or f"/ `{row}` |" in table, row
        assert site in code, site


def test_archil_docs_say_what_the_code_and_the_recorded_runs_show() -> None:
    """Archil judge, cycle 5: four statements disagreed with the code or the recordings."""
    import elves.snapshot as snapshot_mod
    from elves.workshop import read_result

    orchestrator = (ROOT / "elves" / "orchestrator.py").read_text(encoding="utf-8")
    architecture = (DOCS / "ARCHITECTURE.md").read_text(encoding="utf-8")
    # SHOWTIME shortens Santa's TTL last: after the public URL check and the QA rounds.
    showtime = orchestrator[orchestrator.index("url = expose_port_url(run.santa, port)") :]
    assert showtime.index("http_check(url)") < showtime.index("_run_qa_loop(") < showtime.index(
        "run.santa.set_timeout(keep_alive_minutes * 60)"
    )
    assert "before the port is exposed" not in architecture
    assert "This happens last in SHOWTIME, after the public URL check (step 5) and the QA elf (step 7)." in architecture

    # A fork whose on_timeout is not "delete" is refused, and both bundled runs kept their forks.
    assert 'if isinstance(action, str) and action != "delete":' in orchestrator
    results = {}
    for path in snapshot_mod.bundled_snapshots():
        snap = snapshot_mod.load_snapshot(path)
        results[snap.job_id] = read_result(snap.disk(), snap.job_id) or {}
    assert {job: r.get("spawn_mode") for job, r in results.items()} == {
        "20261210-1611Z-secret-santa-web-app-build-a-s": "fork",
        "20261210-1622Z-north-pole-workshop-dashboard": "fork",
    }
    security = (DOCS / "SECURITY.md").read_text(encoding="utf-8")
    assert "has not been verified on a live run" not in security
    assert "Runs `#8` and `#10` confirm it indirectly: `_bound_fork_lifetime` refuses a fork" in security

    # Every sandbox mounts the job prefix in plain mode; Run #10's forks pushed 8 branches and all 8 merged.
    client = (ROOT / "elves" / "archil_client.py").read_text(encoding="utf-8")
    assert "mounts=[archil.SandboxMountSpec(disk=disk, path=mount_path, subdirectory=mount_sub)]" in client
    assert "conditional" not in client and "read_only" not in client
    merged = results["20261210-1622Z-north-pole-workshop-dashboard"].get("merged_branches") or []
    assert len(merged) == 8
    notes = (DOCS / "ARCHIL_NOTES.md").read_text(encoding="utf-8")
    assert "Elves has not tried `conditional` mounts. In Run `#10`, 6 forked elves pushed 8 branches" in notes
    assert "so a fork inherits everything else from its source" not in notes
    assert "Observed in the two recorded runs that ship with Elves (Runs `#8` and `#10`)" in notes
    def body(name: str) -> str:
        start = orchestrator.index(f"def {name}(")
        return orchestrator[start : orchestrator.index("\ndef ", start + 1)]

    assert "git clone" not in body("_fork_one_elf") and "git clone" in body("_make_elf")
    troubleshooting = (DOCS / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
    assert "small shared-disk propagation delay" not in troubleshooting
    assert "Elves has not measured the cause" in troubleshooting


def test_readme_watch_screenshot_is_the_run_10_replay_that_the_script_regenerates() -> None:
    """First-ten-minutes verifier, cycle 5: docs/img/watch.png showed the old dashboard of the baseline run."""
    import hashlib
    import struct

    import elves.snapshot as snapshot_mod

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "![elves demo: the terminal dashboard replaying real Run #10, 5 minutes in](docs/img/watch.png)" in readme
    assert "`uv run --python 3.13 python scripts/make_watch_png.py` regenerates it from the bundled recording" in readme
    script = (ROOT / "scripts" / "make_watch_png.py").read_text(encoding="utf-8")
    assert 'JOB = "20261210-1622Z-north-pole-workshop-dashboard"' in script
    assert "default=300" in script and "width: int = 120" in script
    # Cycle-7 judges: the PNG said "30x speed · +5m 00s / 15m 06s" after c757140 made it 15m 21s; the script now uses
    # the demo's own speed, and the stale image must not come back.
    assert "speed = auto_speed((end - start) / 1000)" in script
    bundled = {snapshot_mod.load_snapshot(path).job_id for path in snapshot_mod.bundled_snapshots()}
    assert "20261210-1622Z-north-pole-workshop-dashboard" in bundled
    png = (DOCS / "img" / "watch.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    width, _height = struct.unpack(">II", png[16:24])
    assert width == 1482  # Rich's SVG export of a 120-column terminal; the old screenshot was 1220 wide
    stale = "2262e4a3afed9ad9c213a8c262bbb119c3dafc0e5ff269ebe11b29020c2331bc"  # 30x · 15m 06s, orange contained line
    assert hashlib.sha256(png).hexdigest() != stale


def test_readme_first_screen_says_what_elves_does_and_puts_the_zero_key_demo_before_the_stats() -> None:
    """First-10-seconds judge, cycle 6: between the tagline and the demo command a reader met a stats table and a
    glossary of internal terms before one plain sentence on what Elves does."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    site = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    lede = "Santa writes a strict contract, forks its sandbox into parallel elves, coordinates merges and QA over a shared Archil disk, and ships a live HTTPS app without running a single tool locally."
    assert f"Give Santa one task. {lede}" in site
    order = [
        "**Brains on your laptop, hands in Archil sandboxes, one shared workbench.**",
        f"Give Santa (the planner) one task. {lede}",
        "**No Archil key yet? Start here.**",
        "uvx --from git+https://github.com/ph56jk/elves elves demo\n",
        "](docs/img/watch.png)",  # what the demo shows, before any table (cycle-7 first-ten-minutes judge)
        "| Reliability | Speed | Verification |",
        "*Phase 5*: the 10 live runs of 2026-12-10.",  # a short gloss; the full one is under Verified live runs
        "**To run Elves for real** (an Archil API key and `claude` logged in",
        "cp .env.example .env",
        "## How it works",
    ]
    positions = [readme.index(marker) for marker in order]
    assert positions == sorted(positions)
    assert "Todo API run #9: 238 s vs 724 s for run #6, 36 commits earlier (3.04×, n=1, combined effect" in readme


def test_readme_report_screenshot_is_todays_demo_report_of_run_10() -> None:
    """docs/img/report.png was Run #8's report as rendered on 2026-12-10: old title, present-tense contained notice,
    no receipts. It is now the report `elves demo` writes for Run #10, and a script regenerates it."""
    import hashlib
    import struct

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "![The HTML report elves demo writes for real Run #10](docs/img/report.png)" in readme
    assert "`uv run --python 3.13 python scripts/make_report_png.py` regenerates it from the bundled recording" in readme
    script = (ROOT / "scripts" / "make_report_png.py").read_text(encoding="utf-8")
    assert 'JOB = "20261210-1622Z-north-pole-workshop-dashboard"' in script and "WIDTH = 1400" in script
    assert "default=1885" in script and "run_demo(" in script  # the report the demo writes, not a hand-made page
    png = (DOCS / "img" / "report.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png[16:24]) == (1400, 1885)
    old = "0d68d939e74fdcf5ab0ab42b3a306b7d1ac3b3d0f6641cfaab1dce9ca955872c"  # 507391b, Run #8 of 2026-12-10
    assert hashlib.sha256(png).hexdigest() != old


def _run10_meta() -> dict:
    import json

    import elves.snapshot as snapshot_mod

    snapshot = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("north-pole"))
    return {"meta": json.loads(snapshot.objects["meta.json"]), "summary": json.loads(snapshot.objects["result/summary.json"])}


def test_the_7_to_8_comparison_says_the_task_file_gained_acceptance_checks_in_between() -> None:
    """Numbers judge, cycle 7: README, site and brand called #7 -> #8 "like-for-like (same task and team)", but
    41d6a97 (14:46 UTC, between Run #7 at 14:26 and Run #8 at 16:11) added 11 acceptance checks to the task file."""
    import elves.snapshot as snapshot_mod

    example = (ROOT / "examples" / "secret-santa.md").read_text(encoding="utf-8")
    block = example.split("```acceptance", 1)[1].split("```", 1)[0]
    assert len([line for line in block.splitlines() if line.strip()]) == 11
    run8 = snapshot_mod.load_snapshot(snapshot_mod.find_bundled_snapshot("secret-santa"))
    assert run8.job_id.startswith("20261210-1611Z") and "## Acceptance checks" in run8.objects["task.md"].decode("utf-8")
    site = _doc("index.html")
    assert "<code>41d6a97</code> added 11 acceptance checks to the task file between the two runs" in site
    assert "`41d6a97` added 11 acceptance checks to the task file between those runs" in _doc("brand.md")
    for text in (site, _doc("brand.md"), (ROOT / "README.md").read_text(encoding="utf-8")):
        assert "cleaner like-for-like" not in text and "like-for-like #7" not in text and "same task and team" not in text


def test_site_hero_offers_the_zero_key_demo_and_a_recorded_archil_cost() -> None:
    """First-ten-minutes judge, cycle 7: the site hero had no command a visitor without a key could run, and its
    3.04x card compared Elves with its own earlier runs. The cost card is read from Run #10's recording."""
    site = _doc("index.html")
    hero = site[site.index('<div class="hero-grid">'): site.index('<div class="stats"')]
    assert "<pre data-copy>uvx --from git+https://github.com/ph56jk/elves elves demo</pre>" in hero
    meta = _run10_meta()["meta"]
    boxes = meta["sandboxes"]
    minutes = sum(box["ended_ms"] - box["started_ms"] for box in boxes) / 60000
    assert len(boxes) == 7 and f"{minutes:.1f}" == "98.5"
    assert '<b class="mint">~$0.31</b><span>Archil compute estimate, Run #10: 7 sandboxes, 98.5 sandbox-min</span>' in site
    results = _doc("RESULTS.md").splitlines()
    north_pole = next(line for line in results if line.startswith("| [North Pole workshop dashboard]"))
    assert "~$0.312" in north_pole  # the card rounds RESULTS.md's estimate; durations there are formatted elsewhere


def test_qa_check_counts_say_the_qa_elf_counted_them() -> None:
    """Numbers judge, cycle 7: "QA checks 138/138" sat beside the HTTP acceptance checks the orchestrator runs, but
    the QA elf reports its own count (elves/qa.py parses the JSON report it writes)."""
    site = _doc("index.html")
    assert site.count("<span>QA checks (QA elf's own count)</span>") == 3 and "<span>QA checks</span>" not in site
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "| Tests & Acceptance | QA checks (QA elf's own count) | Ownership / Security |" in readme


def test_site_share_copy_note_and_replay_intro_match_the_recorded_runs() -> None:
    """Archil judge, cycle 7: the site said the share link points at shared-reports/<id>/report.html, which is
    76a54cf's path (2026-12-14); Runs #8-#10 signed jobs/<id>/result/report.html. The replay intro did not say that
    Run #10's Codex elves ran contained, before Codex isolation."""
    site = _doc("index.html")
    assert "(since <code>76a54cf</code> on 2026-12-14, tested offline; the recorded Runs #8–#10 signed" in site
    assert 'SHARED_REPORTS_PREFIX = "shared-reports"' in (ROOT / "elves" / "report.py").read_text(encoding="utf-8")
    intro = site[site.index('<section class="alt" id="replay"'):]
    intro = intro[: intro.index("</p>", intro.index('<p class="intro">'))]
    assert "this run predates Codex isolation: its Codex elves ran contained" in intro


def test_submission_archil_row_gives_recorded_evidence_not_a_list_of_calls() -> None:
    """Archil judge, cycle 7: SUBMISSION.md's "Uses Archil meaningfully" row was a bare list of SDK calls."""
    submission = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    row = next(line for line in submission.splitlines() if line.startswith("| **Uses Archil platform meaningfully**"))
    assert "(docs/ARCHIL_NOTES.md#measured-live-fork-spike-2026-12-10)" in row
    assert "### Measured live fork spike (2026-12-10)" in _doc("ARCHIL_NOTES.md")
    run10 = _run10_meta()
    meta, summary = run10["meta"], run10["summary"]
    assert len(meta["sandboxes"]) == 7 and "7 sandboxes (1 created, 6 forked; stop, fork and restart in 8.8 s)" in row
    assert len(summary["merged_branches"]) == 8 and "8 elf branches pushed to `/workshop/repo.git` and merged" in row
    assert meta["app_url"].startswith("https://3000-") and meta["dashboard_url"].startswith("https://8080-")
    assert "ports 3000 and 8080 exposed, 1 `disk.share` link" in row and meta["report_url"]


def test_every_speed_pair_says_its_task_file_gained_acceptance_checks_in_between() -> None:
    """Rank judge, cycle 8: only #7 -> #8 carried the 41d6a97 caveat, but that commit (14:46 UTC) also gave the Todo
    API and North Pole task files their first acceptance checks, between #6 (14:13) and #9 (16:17) and between #5
    (13:40) and #10 (16:22). The later runs' recorded results show those checks; the earlier rows show none."""
    import json

    counts = {}
    for name in ("todo-api", "north-pole", "secret-santa"):
        text = (ROOT / "examples" / f"{name}.md").read_text(encoding="utf-8")
        block = text.split("```acceptance", 1)[1].split("```", 1)[0]
        counts[name] = len([line for line in block.splitlines() if line.strip()])
    assert counts == {"todo-api": 16, "north-pole": 24, "secret-santa": 11}
    rows = json.loads((DOCS / "RESULTS.json").read_text(encoding="utf-8"))["rows"]
    recorded = {row["example_path"]: (row["job_id"][:14], row["acceptance"]["passed"], row["acceptance"]["total"]) for row in rows}
    assert recorded["examples/todo-api.md"] == ("20261210-1617Z", 16, 16)
    assert recorded["examples/north-pole.md"] == ("20261210-1622Z", 24, 24)
    assert recorded["examples/secret-santa.md"] == ("20261210-1611Z", 11, 11)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for job in ("20261210-1413Z-todo-rest-api", "20261210-1340Z-north-pole", "20261210-1426Z-secret-santa"):
        row = next(line for line in readme.splitlines() if job in line)
        assert "HTTP" not in row, f"{job} ran before 41d6a97: no acceptance checks"
    assert ("All three pairs (#6 → #9, #5 → #10, #7 → #8) also span `41d6a97`, which added 16, 24 and 11 acceptance "
            "checks to the Todo API, North Pole and Secret Santa task files") in readme
    for doc in ("index.html", "brand.md"):
        assert "The same commit added 16 and 24 checks to the Todo API and North Pole task files, so the 3.04× and " \
               "2.07× pairs span it" in _doc(doc), doc


def test_readme_shows_the_real_report_where_the_video_loop_was_and_says_what_running_it_needs() -> None:
    """Rank judge, cycle 8: below the quickstart the README showed docs/img/demo.gif, the video loop of a mock-elves
    app with a bare "3.04x speedup", while the real report sat in a collapsed block; there was no clone line, nothing
    said the zero-key command needs uv and git, and `elves hands` was missing from the offline-only disclosures."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/img/demo.gif" not in readme and "× speedup" not in readme
    report = readme.index("![The HTML report elves demo writes for real Run #10](docs/img/report.png)")
    assert readme.index("**To run Elves for real**") < report < readme.index("## How it works")
    assert "<summary>Screenshot: the HTML report</summary>" not in readme
    assert "Below this part come the board, the Archil sandboxes, the git merge graph, the team chat, Receipts" in readme
    sections = ("Board", "Archil sandboxes", "Git merge graph", "Chat", "Receipts", "QA findings", "Patch notes")
    source = (ROOT / "elves" / "report.py").read_text(encoding="utf-8")
    assert all(f">{name}" in source for name in sections)
    assert "with no key, no sandboxes and no LLM calls. It needs [uv](https://docs.astral.sh/uv/) and git." in readme
    real = readme[readme.index("**To run Elves for real**"): readme.index("**Run without cloning")]
    # One command per line: `&&` is a parse error in Windows PowerShell 5.1 (tests/test_powershell_copy_paste.py).
    assert real.index("git clone https://github.com/ph56jk/elves\ncd elves\n") < real.index("uv sync") < real.index(
        "cp .env.example .env")
    assert "(#prerequisites--configuration-env)" in real and "### Prerequisites & configuration (`.env`)" in readme
    hands = (DOCS / "SAFE_HANDS.md").read_text(encoding="utf-8")
    assert "There is no live Archil test for `elves hands` yet." in hands and "\n## Tests\n" in hands
    assert "`elves hands` (`elves/hands.py`) has no live Archil run yet either" in readme


def test_readme_and_site_show_the_app_run_10_built_and_say_where_the_screenshot_came_from() -> None:
    """Rank judge, cycle 8: nothing showed the app the elves built. docs/img/run10-app.png is that app (Run #10's
    pulled code, served in a throwaway container); the README and site show its top and say how it was made."""
    import struct

    full = (DOCS / "img" / "run10-app.png").read_bytes()
    top = (DOCS / "img" / "run10-app-top.png").read_bytes()
    assert struct.unpack(">II", full[16:24]) == (1280, 1500) and struct.unpack(">II", top[16:24]) == (1280, 590)
    note = (DOCS / "img" / "run10-app.md").read_text(encoding="utf-8")
    assert "uv run elves demo --pull" in note and "crop((0, 0, 1280, 590))" in note
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    shot = readme.index("![The North Pole workshop dashboard that Run #10's elves built](docs/img/run10-app-top.png)")
    assert readme.index("](docs/img/watch.png)") < shot < readme.index("| Reliability | Speed | Verification |")
    assert "the Archil sandbox that served it live is gone). [Full page](docs/img/run10-app.png) · [How it was made]" \
        "(docs/img/run10-app.md)" in readme
    site = _doc("index.html")
    replay = site[site.index('<section class="alt" id="replay"'): site.index('<section id="how-it-works"')]
    assert '<img src="img/run10-app-top.png" width="1280" height="590"' in replay
    assert '<a href="img/run10-app.md" data-gh>how it was made</a>' in replay
    assert "<code>elves hands</code> and Hypothesis fuzzing are verified offline only" in site
