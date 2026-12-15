"""The site's "real run, replayed" section shows only what the recorded Run #10 chat says (docs/index.html#replay).

Every row must match a chat message of the archived real report docs/demo-run/run10-north-pole-report.html
(the byte-for-byte copy of the run's share link): same order, time, agent and brain. Its text is the full message,
or a prefix cut at a word that ends in "…". The package chips only change state on messages that name them.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "docs" / "index.html"
REPORT = ROOT / "docs" / "demo-run" / "run10-north-pole-report.html"
JOB = "20261210-1622Z-north-pole-workshop-dashboard"
PACKAGES = ("store", "children-api", "gifts-api", "sleigh", "stats", "server", "ui", "qa")
VOID = frozenset({"br", "img", "hr", "wbr", "input", "meta", "link", "source"})


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _Rows(HTMLParser):
    """Collect chat rows: (attrs, {field: text}) from either the report's .chat or the site's .replay-log."""

    def __init__(self, container: str, row: str, fields: dict[str, str]) -> None:
        super().__init__(convert_charrefs=True)
        self.container, self.row_class, self.fields = container, row, fields
        self.rows: list[tuple[dict[str, str], dict[str, str]]] = []
        self.chips: list[dict[str, str]] = []
        self._depth = 0  # depth inside the container element
        self._field: list[str | None] = []  # field stack, one entry per open element inside the container

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        a = {k: v or "" for k, v in attrs}
        classes = a.get("class", "").split()
        if self._depth == 0:
            if self.container in classes:
                self._depth = 1
                self._field = [None]
            if "data-pkg" in a:
                self.chips.append(a)
            return
        self._depth += 1
        if self.row_class in classes and tag in ("div", "li"):
            self.rows.append((a, {name: "" for name in set(self.fields.values())}))
        field = self._field[-1]
        for cls, name in self.fields.items():
            if (cls == tag and tag == "time") or cls in classes:
                field = name
                if tag == "time":
                    self.rows[-1][0]["datetime"] = a.get("datetime", "")
        self._field.append(field)

    def handle_endtag(self, tag):
        if self._depth == 0 or tag in VOID:
            return
        self._depth -= 1
        self._field.pop()

    def handle_data(self, data):
        if self._depth and self.rows and self._field and self._field[-1]:
            self.rows[-1][1][self._field[-1]] += data


def _report_rows():
    parser = _Rows("chat", "msg", {"time": "label", "badge": "who", "brain-tag": "brain", "msg-text": "text"})
    parser.feed(REPORT.read_text(encoding="utf-8"))
    return [(attrs, {k: _norm(v) for k, v in fields.items()}) for attrs, fields in parser.rows]


def _site():
    html = INDEX.read_text(encoding="utf-8")
    start = html.index('<section class="alt" id="replay"')
    section = html[start : html.index("</section>", start)]
    parser = _Rows("replay-log", "rmsg", {"time": "label", "rwho": "who", "rb": "brain", "rtxt": "text"})
    parser.feed(section)
    rows = []
    for attrs, fields in parser.rows:
        fields = {k: _norm(v) for k, v in fields.items()}
        if fields["brain"]:  # the brain badge sits inside the agent cell: "elf-1 claude"
            fields["who"] = _norm(fields["who"].removesuffix(fields["brain"]))
        rows.append((attrs, fields))
    return section, rows, parser.chips


def _seconds(label: str) -> int:
    match = re.fullmatch(r"\+(\d+):(\d\d)", label)
    assert match, f"bad time label {label!r}"
    return int(match.group(1)) * 60 + int(match.group(2))


def test_every_replayed_line_is_verbatim_from_the_recorded_chat_in_order():
    real = _report_rows()
    _, site, _ = _site()
    assert len(real) == 23 and len(site) == len(real), "the replay shows every recorded chat message once"
    last = -1
    for (site_attrs, shown), (real_attrs, recorded) in zip(site, real):
        assert site_attrs["datetime"] == real_attrs["datetime"]
        assert shown["label"] == recorded["label"]
        assert int(site_attrs["data-t"]) == _seconds(shown["label"]) >= last
        last = int(site_attrs["data-t"])
        assert (shown["who"], shown["brain"]) == (recorded["who"], recorded["brain"])
        assert "hidden" not in site_attrs, "rows stay readable without JavaScript"
        if shown["text"].endswith("…"):
            prefix = shown["text"][:-1]
            assert recorded["text"].startswith(prefix), f"not a prefix of the recorded message: {shown['text']!r}"
            assert len(prefix) >= 60, "keep enough of a trimmed message to say something"
            assert not recorded["text"][len(prefix)].isalnum(), f"cut inside a word: {shown['text']!r}"
        else:
            assert shown["text"] == recorded["text"]


def test_package_chips_only_move_on_messages_that_name_the_package_and_its_commit():
    section, site, chips = _site()
    assert [chip["data-pkg"] for chip in chips] == list(PACKAGES)
    announced = {}
    for attrs, shown in site:
        if "data-ready" in attrs:
            pkg, commit = attrs["data-ready"], attrs["data-commit"]
            assert re.fullmatch(r"[0-9a-f]{7}", commit)
            assert pkg in shown["text"] and commit in shown["text"], shown["text"]
            assert pkg not in announced, f"{pkg} announced twice"
            announced[pkg] = (commit, shown["who"])
    assert set(announced) == set(PACKAGES)
    for chip in chips:
        commit, who = announced[chip["data-pkg"]]
        assert chip["data-owner"] == who
        assert f'data-pkg="{chip["data-pkg"]}" data-owner="{who}">{chip["data-pkg"]}<span>{commit}</span>' in section
    merged = [shown for attrs, shown in site if attrs.get("data-event") == "merged"]
    assert len(merged) == 1 and merged[0]["who"] == "santa"
    for pkg in PACKAGES:
        assert f"/{pkg}" in merged[0]["text"], f"Santa's merge message does not name {pkg}"


def test_the_section_states_only_measured_outcomes_and_links_the_real_report():
    section, site, _ = _site()
    report_text = _norm(re.sub(r"<[^>]+>", " ", REPORT.read_text(encoding="utf-8")))
    assert JOB in section and JOB in REPORT.read_text(encoding="utf-8")
    foot = _norm(re.sub(r"<[^>]+>", " ", section[section.index('<p class="replay-foot">') :]))
    foot = foot.replace("&middot;", "·").replace("&hellip;", "…")
    claim = re.search(
        r"Outcome in the same report: (\d+) passed · (\d+) failed · (\d+) merge conflicts · "
        r"QA round 1 passed \((\d+) checks\)\.",
        foot,
    )
    assert claim, f"footer outcome line changed: {foot!r}"
    passed, failed, conflicts, checks = claim.groups()
    assert f"{passed} passed · {failed} failed" in report_text
    assert f"Merge conflicts {conflicts}" in report_text
    recorded = [fields["text"] for _, fields in _report_rows()]
    assert any(text.startswith(f"QA round 1 passed ({checks} checks)") for text in recorded)
    assert 'href="demo-run/run10-north-pole-report.html"' in section
    assert "claude &times;3" in section and "codex &times;3" in section
    brains = [shown["brain"] for _, shown in site if shown["who"].startswith("elf-")]
    assert {shown["who"] for _, shown in site if shown["brain"] == "claude"} == {"elf-1", "elf-2", "elf-3"}
    assert {shown["who"] for _, shown in site if shown["brain"] == "codex"} == {"elf-4", "elf-5", "elf-6"}
    assert set(brains) == {"claude", "codex"}


def test_the_hero_video_button_opens_the_replay_until_a_video_url_exists():
    html = INDEX.read_text(encoding="utf-8")
    # The published demo video is linked; the script still swaps a placeholder for the replay card.
    assert re.search(r'<a class="btn" href="https://youtu\.be/[A-Za-z0-9_-]{11}" data-video>', html)
    script = html[html.index("<script>") :]
    assert 'a.setAttribute("href", "#replay-card")' in script  # the card itself, so it is in view and plays
    assert "Demo video coming soon" not in html, "no disabled 'coming soon' button in the hero"
    assert html.count('id="replay"') == 1


def test_the_stated_playback_speeds_are_the_ones_the_player_uses():
    html = INDEX.read_text(encoding="utf-8")
    speed, fast, quiet = (int(re.search(rf"var {name} = (\d+);", html).group(1)) for name in ("SPEED", "FAST", "QUIET"))
    section = html[html.index('id="replay"') : html.index('id="how-it-works"')]
    intro = _norm(unescape(re.sub(r"<[^>]+>", " ", section.split('<p class="intro">', 1)[1].split("</p>", 1)[0])))
    assert f"played back at {speed}\u00d7, and at {fast}\u00d7 through quiet stretches (\u00bb on the clock)" in intro, intro
    assert "The clock always shows the run\u2019s own time." in intro
    assert 0 < speed < fast and quiet > 0


def test_the_footer_explains_the_report_time_card_with_recorded_numbers():
    html = INDEX.read_text(encoding="utf-8")
    section = html[html.index('id="replay"') : html.index('id="how-it-works"')]
    foot = _norm(unescape(re.sub(r"<[^>]+>", " ", section.split('<p class="replay-foot">', 1)[1].split("</p>", 1)[0])))
    m = re.search(r"Time card reads (\d+)s because it is stamped before the ([\d.]+) s step .+ the ([\d.]+) s run total", foot)
    assert m, foot
    card, report_s, total_s = int(m.group(1)), float(m.group(2)), float(m.group(3))
    assert f'Time</div><div class="v">{card}s<' in REPORT.read_text(encoding="utf-8")
    rows = json.loads((ROOT / "docs" / "RESULTS.json").read_text(encoding="utf-8"))["rows"]
    timings = next(row for row in rows if row["job_id"] == JOB)["step_timings"]
    assert (report_s, total_s) == (timings["report_s"], timings["total_s"])
    assert card == int(total_s - report_s), "the card is the total minus the report step"


# ----------------------------------------------------------------------------- the player itself, run in Node.js
# The page's replay script runs verbatim against a tiny stand-in DOM: fake timers and clock, and an
# IntersectionObserver the test fires by hand (the card scrolling into view).

_PLAYER_START = 'document.querySelectorAll("[data-replay]").forEach(function (card) {'
_PLAYER_END = "  // Copy buttons for quickstart code blocks."
_PLAYER_HARNESS = r"""
const data = JSON.parse(require("fs").readFileSync(process.argv[2], "utf8"));
let now = 0;
let nextId = 1;
const timers = new Map();
globalThis.setTimeout = (fn, ms) => { const id = nextId++; timers.set(id, { fn, at: now + (ms || 0) }); return id; };
globalThis.clearTimeout = (id) => { timers.delete(id); };
Date.now = () => now;
function advance(ms) {
  const end = now + ms;
  for (;;) {
    let pick = null;
    for (const [id, timer] of timers) if (timer.at <= end && (!pick || timer.at < pick[1].at)) pick = [id, timer];
    if (!pick) break;
    timers.delete(pick[0]);
    now = pick[1].at;
    pick[1].fn();
  }
  now = end;
}
class El {
  constructor(attrs = {}) {
    this.attrs = attrs; this.hidden = false; this.textContent = ""; this.className = ""; this.style = {};
    this.scrollTop = 0; this.scrollHeight = 0; this.listeners = {};
    const names = new Set();
    this.classList = { add: (c) => names.add(c), remove: (c) => names.delete(c), toggle: (c, on) => (on ? names.add(c) : names.delete(c)) };
  }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  click() { (this.listeners.click || []).forEach((fn) => fn({})); }
}
const rows = data.rows.map((attrs) => new El(attrs));
const pkgs = data.pkgs.map((attrs) => { const li = new El(attrs); const span = new El(); li.querySelector = () => span; return li; });
const log = new El();
log.querySelectorAll = () => rows;
const ui = {};
for (const sel of ["[data-replay-clock]", "[data-replay-bar]", "[data-replay-toggle]", "[data-replay-ctl]",
  "[data-replay-restart]", "[data-replay-all]"]) ui[sel] = new El();
ui["[data-replay-log]"] = log;
const card = new El();
card.querySelector = (sel) => ui[sel] || null;
card.querySelectorAll = (sel) => (sel === "[data-pkg]" ? pkgs : []);
globalThis.document = { querySelectorAll: (sel) => (sel === "[data-replay]" ? [card] : []) };
const observers = [];
class FakeObserver {
  constructor(cb, opts) { this.cb = cb; this.opts = opts; this.live = true; observers.push(this); }
  observe() {}
  disconnect() { this.live = false; }
}
globalThis.window = { matchMedia: () => ({ matches: false }), IntersectionObserver: FakeObserver };
globalThis.IntersectionObserver = FakeObserver;
const scrollIn = () => observers.filter((o) => o.live).forEach((o) => o.cb([{ isIntersecting: true }]));
const click = (sel) => ui[sel].click();
const state = () => ({ shown: rows.filter((r) => !r.hidden).length, clock: ui["[data-replay-clock]"].textContent,
  toggle: ui["[data-replay-toggle]"].textContent, timers: timers.size });
"""

_SCENARIOS = {
    # Nobody touches the controls: the replay starts when the card scrolls into view.
    "autoplay": "out.before = state(); scrollIn(); advance(5000); out.after = state();",
    # Play pressed while the card was still mostly below the fold, then the card scrolls in, then Pause.
    "pause": (
        'click("[data-replay-toggle]"); advance(500); scrollIn(); advance(1500);'
        ' click("[data-replay-toggle]"); out.paused = state(); advance(3000); out.later = state();'
    ),
    # Show all pressed before the card scrolled in.
    "show_all": 'click("[data-replay-all]"); scrollIn(); advance(3000); out.after = state();',
}


def _run_player(tmp_path: Path, scenario: str) -> dict:
    html = INDEX.read_text(encoding="utf-8")
    script = html[html.index("<script>") :]
    player = script[script.index(_PLAYER_START) : script.index(_PLAYER_END)]
    section, rows, chips = _site()
    data = {"rows": [attrs for attrs, _ in rows], "pkgs": chips}
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    body = _PLAYER_HARNESS + player + "\nconst out = {};\n" + _SCENARIOS[scenario]
    body += "\nout.threshold = observers.length ? observers[0].opts.threshold : null;\nconsole.log(JSON.stringify(out));\n"
    (tmp_path / "player.cjs").write_text(body, encoding="utf-8")
    res = subprocess.run(
        [shutil.which("node"), str(tmp_path / "player.cjs"), str(tmp_path / "data.json")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
    )
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run the page's player script")


@needs_node
def test_the_replay_autoplays_when_the_card_scrolls_into_view(tmp_path):
    out = _run_player(tmp_path, "autoplay")
    assert out["before"]["shown"] == 0 and out["before"]["toggle"] == "Play"
    assert out["after"]["shown"] > 0 and out["after"]["toggle"] == "Pause", out
    # A visitor who lands on the card sees most of it; 0.35 left the hero button's landing short of it.
    assert out["threshold"] == 0.2


@needs_node
def test_pause_stops_a_replay_started_before_the_card_scrolled_in(tmp_path):
    # The autoplay used to start a second timer chain beside the visitor's own: Pause cleared one, the other ran on.
    out = _run_player(tmp_path, "pause")
    assert out["paused"]["toggle"] == "Play" and out["paused"]["timers"] == 0, out
    assert out["later"] == out["paused"], out


@needs_node
def test_show_all_survives_the_card_scrolling_into_view(tmp_path):
    # The autoplay used to restart the replay, hiding every line the visitor had asked to see.
    out = _run_player(tmp_path, "show_all")
    rows = len(_site()[1])
    assert out["after"] == {"shown": rows, "clock": out["after"]["clock"], "toggle": "Replay", "timers": 0}, out


def test_the_hero_button_lands_on_the_card_clear_of_the_sticky_header():
    # Landing on the section put the intro first: at 1366x657 and 390x844 only 13-31% of the card was on screen.
    html = INDEX.read_text(encoding="utf-8")
    assert html.count('id="replay-card"') == 1
    assert re.search(r'<div class="replay-card" id="replay-card" data-replay>', html)
    card_css = re.search(r"\n  \.replay-card \{([^}]*)\}", html).group(1)
    margin = int(re.search(r"\n    scroll-margin-top: (\d+)px;", card_css).group(1))
    header = int(re.search(r"\n  \.top \.wrap \{[^}]*\n    min-height: (\d+)px;", html).group(1))
    assert margin > header, "the sticky header must not cover the top of the card"
