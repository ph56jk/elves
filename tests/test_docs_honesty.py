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
    assert "like-for-like #7 → #8: 1.21×, n=1" in readme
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
    figure = index[index.index('<figure class="fork-card"') : index.index("</figure>", index.index('<figure class="fork-card"'))]
    assert "codex, contained in this run" in figure and ">contained in #8</text>" in figure
    assert figure.count(">0 local tools</text>") == 2, "only the two Claude elves of Run #8 had no local tools"
    meta = [line for line in index.splitlines() if 'name="twitter:description"' in line or 'property="og:description"' in line]
    assert len(meta) == 2 and not any("verified live runs" in line or "speedup" in line for line in meta), meta
    assert "× speedup" not in index, "3.04x and 2.07x are combined effects (2e45941 + Wave 1), see brand.md"
    assert index.count("cheaper (combined effect)</span>") == 2
