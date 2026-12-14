"""Offline checks for the judge-facing report polish: swimlane geometry and phases, agent order and hues, long
messages, chat clock, app availability, the Archil sandbox table, the merge graph, and color contrast."""

from __future__ import annotations

import colorsys
import re
from html.parser import HTMLParser

from elves.models import ChatMessage, JobMetadata, LogEvent, SandboxUsage
from elves.report import ReportData, app_availability, render_report_html
from elves.report_styles import ENHANCED_CSS
from elves.report_visuals import (
    agent_hue,
    clock_offset,
    count_bar_html,
    merge_graph_stats,
    render_merge_graph_html,
    render_timeline_svg,
    report_origin_ms,
    sort_agents,
)

T0 = 1_765_357_200_000  # 2025-12-10T09:00:00Z


def counts(passed, failed, skipped):
    return {"passed": passed, "failed": failed, "skipped": skipped, "total": passed + failed + skipped}


def test_count_bar_keeps_a_single_failure_visible():
    assert count_bar_html(counts(0, 0, 0)) == ""
    bar = count_bar_html(counts(499, 1, 0))
    widths = [float(w) for w in re.findall(r"width:([\d.]+)%", bar)]
    assert len(widths) == 2 and abs(sum(widths) - 100) < 0.05
    assert widths[1] >= 3.5  # a single failure among 500 is still visible
    assert 'aria-label="Tests: 499 passed, 1 failed, 0 skipped"' in bar


# ----------------------------------------------------------------------------- swimlane


def test_swimlane_bars_end_when_the_bridge_logged_the_call():
    data = ReportData(
        job_id="geo",
        tool_logs={
            "elf-1": [
                LogEvent(ts_ms=T0 + 1_000, agent="elf-1", tool="read_file", duration_ms=1_000),
                LogEvent(ts_ms=T0 + 10_000, agent="elf-1", tool="bash", duration_ms=4_000, ok=False),
            ]
        },
    )
    svg = render_timeline_svg(data, ["elf-1"])
    # plot: x from 136 to 844 (708 px) for 10 s; the bash call ran from 6 s to 10 s
    assert 'x="560.8" y="30" width="283.2"' in svg and 'x="136.0" y="30" width="70.8"' in svg
    assert 'class="tl-bar tl-bash tl-fail"' in svg and "tl-fail-mark" in svg and "failed call" in svg
    assert "elf-1 · bash · 4000 ms · FAILED · at 10s" in svg


def test_swimlane_orders_elves_numerically_and_draws_phases_from_step_timings():
    agents = ["santa"] + [f"elf-{i}" for i in (10, 2, 1)]
    logs = {a: [LogEvent(ts_ms=T0 + 100_000 + i, agent=a, tool="write_file", duration_ms=500)] for i, a in enumerate(agents)}
    data = ReportData(
        job_id="phases",
        meta=JobMetadata(job_id="phases", task="t", created_at="2025-12-10T09:00:00+00:00"),
        summary={"step_timings": {"init_s": 5.0, "plan_s": 60.0, "spawn_s": 10.0, "work_s": 90.0, "total_s": 170.0}},
        tool_logs=logs,
    )
    svg = render_timeline_svg(data, agents, {"elf-1": "claude", "elf-2": "codex"})
    positions = [svg.index(f">{name}<") for name in ("santa", "elf-1", "elf-2", "elf-10")]
    assert positions == sorted(positions)
    assert svg.count('class="tl-phase ') == 4 and ">plan<" in svg and ">work<" in svg
    assert ">claude<" in svg and ">codex<" in svg
    assert "<desc" in svg and "santa: 1 tool call" in svg
    assert re.search(r">2m 30s<|>2m<", svg)  # "nice" minute ticks rather than arbitrary fractions


def test_swimlane_without_a_trustworthy_creation_time_starts_at_the_first_call():
    data = ReportData(
        job_id="t0",
        meta=JobMetadata(job_id="t0", task="t", created_at="now"),
        summary={"step_timings": {"plan_s": 60.0}},
        tool_logs={"elf-1": [LogEvent(ts_ms=T0 + 2_000, agent="elf-1", tool="bash", duration_ms=2_000)]},
    )
    assert report_origin_ms(data) == T0
    svg = render_timeline_svg(data, ["elf-1"])
    assert "tl-phase" not in svg and 'x="136.0"' in svg


def test_swimlane_clips_long_agent_names_and_keeps_markup_inert():
    name = "elf-with-a-really-long-name-<b>"
    data = ReportData(job_id="long", tool_logs={name: [LogEvent(ts_ms=T0, agent=name, tool="mystery", duration_ms=5)]})
    svg = render_timeline_svg(data, [name])
    assert "elf-with-a-reall…" in svg and "<b>" not in svg
    assert "&lt;b&gt;: 1 tool call" in svg  # the full name stays in the lane tooltip
    assert "tl-other" in svg and ">other<" in svg and "bash" not in svg  # legend lists only what occurs


def test_agent_order_and_hues_scale_to_nineteen_elves():
    agents = sort_agents(["qa-elf", "santa"] + [f"elf-{i}" for i in range(19, 0, -1)])
    assert agents[:3] == ["santa", "elf-1", "elf-2"] and agents[-2:] == ["elf-19", "qa-elf"]
    hues = [agent_hue(a, agents) for a in agents]
    assert len(set(hues)) == len(agents)
    assert agent_hue("ghost", agents) == 220


# ----------------------------------------------------------------------------- whole page


class _Balance(HTMLParser):
    VOID = {"meta", "br", "hr", "img", "input", "link", "col", "source", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}> with open {self.stack[-3:]}")
            return
        self.stack.pop()


def assert_balanced(page: str) -> None:
    checker = _Balance()
    checker.feed(page)
    checker.close()
    assert not checker.errors, checker.errors[:3]
    assert checker.stack == [], checker.stack


def test_very_long_chat_messages_fold_without_leaking_a_secret_cut_in_half():
    secret = "sk-ant-api03-" + "A" * 40
    message = "@elf-2 " + "x" * 343 + secret + " " + "word " * 4000
    data = ReportData(job_id="long-chat", chat=[ChatMessage(ts_ms=T0, agent="elf-1", message=message)])
    page = render_report_html(data)
    assert_balanced(page)
    assert '<details class="msg-more"><summary>Show the full message (' in page
    assert "AAAAAAAA" not in page and "sk-ant" not in page and "[REDACTED]" in page
    assert page.count('class="chip"') == 2  # the mention is highlighted in the preview and in the full text
    short = render_report_html(ReportData(job_id="short", chat=[ChatMessage(ts_ms=T0, agent="elf-1", message="hi\nthere")]))
    assert "msg-more" not in short.split("</style>", 1)[1] and "hi\nthere" in short


def test_chat_times_are_offsets_from_the_job_start_in_every_time_zone():
    data = ReportData(
        job_id="clock",
        meta=JobMetadata(job_id="clock", task="t", created_at="2025-12-10T09:00:00Z"),
        chat=[ChatMessage(ts_ms=T0 + 95_000, agent="santa", message="plan ready"),
              ChatMessage(ts_ms=T0 + 3_725_000, agent="santa", message="done")],
    )
    page = render_report_html(data)
    assert '<time class="t" datetime="2025-12-10T09:01:35Z" title="2025-12-10T09:01:35Z (UTC)">+1:35</time>' in page
    assert ">+1:02:05</time>" in page
    assert clock_offset(T0 - 5_000, T0) == "+0:00"


def test_app_card_says_how_long_the_demo_stays_up_and_drops_dead_links():
    def report(sandboxes):
        meta = JobMetadata(job_id="app", task="t", created_at="now", app_url="https://3000-x.example.com",
                           sandboxes=sandboxes)
        return ReportData(job_id="app", meta=meta, summary={"status": "done"})

    unknown = report([])
    assert app_availability(unknown)[0] is True
    assert 'class="app-qr"' in render_report_html(unknown)

    kept = report([SandboxUsage(agent="santa", started_ms=T0, ended_ms=T0 + 300_000, keep_alive_seconds=600)])
    live, note = app_availability(kept, now_ms=T0 + 400_000)
    assert live and "about 10 min after the run (until about 09:15 UTC)" in note
    assert "until about 09:15 UTC" in render_report_html(kept, now_ms=T0 + 400_000)

    deleted = report([SandboxUsage(agent="santa", started_ms=T0, ended_ms=T0 + 300_000)])
    page = render_report_html(deleted, now_ms=T0 + 400_000)
    assert "Offline now: Santa&#x27;s sandbox was deleted when the run ended." in page
    assert "href=" not in page and 'class="app-qr"' not in page
    assert '<span class="app-url">https://3000-x.example.com</span>' in page


def test_archil_sandbox_table_lists_size_time_cost_and_state():
    usage = [
        SandboxUsage(agent="elf-10", sandbox_id="sbx-ten-0000000", started_ms=T0, ended_ms=T0 + 120_000),
        SandboxUsage(agent="elf-2", sandbox_id="sbx-two-0000000", started_ms=T0, ended_ms=None, vcpu=4, mem_mib=8192),
        SandboxUsage(agent="santa", sandbox_id="sbx-santa-00000", started_ms=T0, ended_ms=T0 + 60_000,
                     keep_alive_seconds=600),
    ]
    page = render_report_html(ReportData(job_id="cost", meta=JobMetadata(job_id="cost", task="t", created_at="now",
                                                                       sandboxes=usage)), now_ms=T0 + 180_000)
    table = page.split("<h2>Archil sandboxes</h2>", 1)[1].split("</table>", 1)[0]
    assert table.index("santa") < table.index("elf-2") < table.index("elf-10")
    assert "4 vCPU &middot; 8 GiB" in table and "3.0 min" in table and "running" in table
    assert "serving the demo" in table and "up to 8 more min" in table and "deleted" in table
    assert '<tr class="total">' in table and "3 sandboxes" in table and "estimate, not a bill" in table


# ----------------------------------------------------------------------------- merge graph


def test_merge_graph_colors_lanes_refs_and_agents_and_escapes_subjects():
    graph = (
        "* 1a2b3c4 (HEAD -> main, origin/main, tag: v1) fix <script>x</script>\n"
        "*   5d6e7f8 Merge branch 'elf-2/ui'\n"
        "|\\  \n"
        "| * 9a8b7c6 (elf-2) feat: festive ui by elf-2\n"
        "|/  \n"
        "warning: graph truncated <here>\n"
    )
    out = render_merge_graph_html(graph, ["santa", "elf-1", "elf-2", "elf-10"])
    assert out.startswith('<pre class="merge-graph">') and out.endswith("</pre>")
    assert '<span class="gref head">HEAD -&gt; main</span>' in out and '<span class="gref tag">tag: v1</span>' in out
    assert '<span class="gh">5d6e7f8</span>' in out and '<span class="gn gl0">*</span>' in out
    assert '<span class="gl1">*</span>' not in out and '<span class="gn gl1">*</span>' in out
    assert "<script>" not in out and "&lt;script&gt;" in out and "warning: graph truncated &lt;here&gt;" in out
    assert out.count(f'style="--h:{agent_hue("elf-2", ["santa", "elf-1", "elf-2", "elf-10"])}">elf-2</span>') == 2
    assert '(<span class="gref">elf-2</span>)' in out  # branch refs stay refs, subjects get agent chips
    assert merge_graph_stats(graph) == (3, 1)


# ----------------------------------------------------------------------------- styles and accessibility


def _css_vars(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z-]+):\s*(#[0-9a-fA-F]{6})", block))


def _luminance(color: tuple[float, float, float]) -> float:
    def channel(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = map(channel, color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def _hex(value: str) -> tuple[float, float, float]:
    return tuple(int(value[i : i + 2], 16) / 255 for i in (1, 3, 5))  # type: ignore[return-value]


def _hsl(h: float, s: float, lightness: float) -> tuple[float, float, float]:
    return colorsys.hls_to_rgb(h / 360, lightness / 100, s / 100)


def test_text_colors_meet_wcag_aa_in_light_and_dark_themes():
    light = _css_vars(ENHANCED_CSS.split("@media (prefers-color-scheme: dark)", 1)[0])
    dark = _css_vars(ENHANCED_CSS.split("@media (prefers-color-scheme: dark)", 1)[1].split("}", 1)[0])
    pairs = [("ink", "card"), ("ink", "bg"), ("muted", "card"), ("muted", "bg"), ("accent", "card"),
             ("ok", "ok-bg"), ("bad", "bad-bg"), ("warn", "warn-bg"), ("info", "info-bg"), ("code-ink", "code-bg"),
             ("ok", "card"), ("bad", "card")]
    for theme, colors in (("light", light), ("dark", dark)):
        for fg, bg in pairs:
            ratio = _contrast(_hex(colors[f"--{fg}"]), _hex(colors[f"--{bg}"]))
            assert ratio >= 4.5, f"{theme}: --{fg} on --{bg} is {ratio:.2f}"

    # Badges, mention chips and lane labels use per-agent hues: check every hue a 24-agent team can get.
    agents = sort_agents(["santa", "qa-elf"] + [f"elf-{i}" for i in range(1, 23)])
    formulas = {
        "hsl(var(--h, 205) 67% 27%)": ("badge light", (67, 27), (76, 92)),
        "hsl(var(--h, 205) 84% 83%)": ("badge dark", (84, 83), (42, 20)),
        "hsl(var(--h, 205) 70% 27%)": ("chip light", (70, 27), (88, 88)),
        "hsl(var(--h, 205) 86% 85%)": ("chip dark", (86, 85), (45, 24)),
    }
    for css, (label, (fs, fl), (bs, bl)) in formulas.items():
        assert css in ENHANCED_CSS, css
        for agent in [*agents, "ghost"]:
            hue = agent_hue(agent, agents)
            ratio = _contrast(_hsl(hue, fs, fl), _hsl(hue, bs, bl))
            assert ratio >= 4.5, f"{label} for {agent} (hue {hue}) is {ratio:.2f}"
    assert ".tl-label { fill: hsl(var(--h, 205) 62% 30%); }" in ENHANCED_CSS
    for agent in agents:
        hue = agent_hue(agent, agents)
        assert _contrast(_hsl(hue, 62, 30), _hex(light["--card"])) >= 4.5
        assert _contrast(_hsl(hue, 80, 78), _hex(dark["--card"])) >= 4.5


def test_every_visual_class_has_a_rule_in_both_themes_where_it_is_colored():
    for name in ("swimlane-svg", "tl-label", "tl-bash", "tl-write", "tl-read", "tl-chat", "tl-board", "tl-other",
                 "tl-fail", "tl-fail-mark", "testbar", "tb-passed", "tb-failed", "tb-skipped", "merge-graph", "gh",
                 "gn", "gref", "gl0", "gl5", "app-card", "app-main", "app-note", "app-qr", "notice-check",
                 "notice-sample", "msg-more", "msg-text", "wide"):
        assert re.search(rf"(?<![\d])\.{re.escape(name)}(?![\w-])", ENHANCED_CSS), name
    dark = ENHANCED_CSS.rsplit("@media (prefers-color-scheme: dark)", 1)[1]
    for name in ("tl-label", "tl-bash", "tl-write", "tl-read", "tl-chat", "tl-board", "tl-other", "gl0", "gl5"):
        assert f".{name} " in dark, name
