"""Cycle-9 rank judge and opus4-e2e's claims review: "Zero code on your laptop." oversold the boundary. `elves pull`
and `elves demo --pull` put the agents' code on the laptop by design (without running it), and Elves itself runs
there. The tagline now says what holds, and three host-boundary lines say what the code does: receipts and pull read
the exported git bundle on the laptop; agent brains have no local shell or file-write tools, but Claude Code keeps its
own session files (only Santa passes --no-session-persistence; Codex runs --ephemeral); no sandbox mounts the host."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
OLD = "Zero code on your laptop."
NEW = "Their code runs only in Archil."
LINE = f"One command. A team of AI elves. {NEW}"


def test_the_banners_readme_and_page_titles_carry_the_tagline_that_holds() -> None:
    for name in ("banner.svg", "banner-dark.svg", "banner-light.svg"):
        banner = (DOCS / "img" / name).read_text(encoding="utf-8")
        assert OLD not in banner and banner.count(LINE) == 2, name  # the <title> and the visible line
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f'alt="Elves: {LINE}"' in readme and OLD not in readme
    head = (DOCS / "index.html").read_text(encoding="utf-8").split("</head>", 1)[0]
    assert f"<title>Elves — {LINE}</title>" in head
    assert f'<meta property="og:title" content="Elves — {LINE}">' in head
    assert f'<meta name="twitter:title" content="Elves — {LINE}">' in head
    assert OLD not in head


def test_the_host_boundary_lines_match_what_the_code_does() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "never on your laptop" not in readme and "laptop file writes" not in readme
    assert "On your laptop, Elves only reads the exported git bundle (`elves receipts`) or clones it without running " \
           "its code (`elves pull`)." in readme
    assert "- **No local shell or file-write tools for agent brains:**" in readme
    assert "Claude Code still keeps its own session files on the laptop, as for any `claude -p` run; only Santa passes " \
           "`--no-session-persistence` (Codex runs with `--ephemeral`)." in readme
    assert '"--no-session-persistence"' in (ROOT / "elves" / "santa.py").read_text(encoding="utf-8")
    assert "--no-session-persistence" not in (ROOT / "elves" / "brains" / "claude.py").read_text(encoding="utf-8")
    assert '"--ephemeral"' in (ROOT / "elves" / "brains" / "codex.py").read_text(encoding="utf-8")

    index = (DOCS / "index.html").read_text(encoding="utf-8")
    assert "Agents never touch your host filesystem" not in index
    assert "No sandbox mounts your host filesystem or another job's folder.</p>" in index
