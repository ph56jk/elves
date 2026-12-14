"""Offline checks for the enhanced report stylesheet and heading assets."""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import elves.report as report_module
from elves.report_styles import ENHANCED_CSS, WORKSHOP_SVG, header_html

REPORT_PY = Path(__file__).resolve().parents[1] / "elves" / "report.py"

# report.py uses both plain HTML attributes in string literals and escaped quotes inside double-quoted f-strings.
_CLASS_ATTR = re.compile(r"(?<![\w-])class\s*=\s*([\"'])(.*?)\1", re.DOTALL)
_FSTRING_EXPR = re.compile(r"\{(?:[^{}]|\{[^{}]*\})*\}")
_CLASS_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")


def report_html_class_names() -> set[str]:
    """Extract statically knowable class tokens from HTML emitted by report.py.

    F-string expressions are removed before tokenisation: they are runtime values rather than static class names.
    Normalising escaped quotes first keeps strings such as ``class=\\"pill {_esc(status)}\\`` in scope.
    """
    source = REPORT_PY.read_text(encoding="utf-8")
    normalized = source.replace('\\"', '"').replace("\\'", "'")
    names: set[str] = set()
    for match in _CLASS_ATTR.finditer(normalized):
        static_value = _FSTRING_EXPR.sub(" ", match.group(2))
        names.update(token for token in static_value.split() if _CLASS_TOKEN.fullmatch(token))
    return names


def media_block(css: str, query: str) -> str:
    """Return one top-level media block using simple brace matching."""
    start = css.index(query)
    opening = css.index("{", start)
    depth = 0
    for pos in range(opening, len(css)):
        if css[pos] == "{":
            depth += 1
        elif css[pos] == "}":
            depth -= 1
            if depth == 0:
                return css[start : pos + 1]
    raise AssertionError(f"unclosed media block: {query}")


def test_enhanced_css_has_dark_theme_print_and_narrow_screen_blocks():
    assert "@media (prefers-color-scheme: dark)" in ENHANCED_CSS
    assert "@media print" in ENHANCED_CSS
    assert re.search(r"@media\s*\(\s*max-width\s*:\s*640px\s*\)", ENHANCED_CSS)


def test_narrow_screen_rules_stack_chat_messages_and_shrink_cards():
    narrow = media_block(ENHANCED_CSS, "@media (max-width: 640px)")
    assert ".msg" in narrow and "flex-direction: column" in narrow
    assert ".card" in narrow and "padding: 0.68rem 0.7rem" in narrow
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in narrow


def test_print_rules_remove_shadows_handle_details_and_protect_cards():
    printed = media_block(ENHANCED_CSS, "@media print")
    assert "box-shadow: none !important" in printed
    assert "details:not([open])" in printed
    assert re.search(r"\.card\s*\{[^}]*break-inside:\s*avoid", printed, re.DOTALL)
    assert re.search(r"\.card\s*\{[^}]*page-break-inside:\s*avoid", printed, re.DOTALL)


def test_print_rules_reveal_the_content_of_closed_details_elements():
    """Printed reports must not lose the full task, CONTRACT.md, or long chat bodies hidden behind closed details."""
    printed = media_block(ENHANCED_CSS, "@media print")
    assert re.search(
        r"details::details-content\s*\{[^}]*content-visibility:\s*visible",
        printed,
        re.DOTALL,
    )
    assert re.search(r"details::details-content\s*\{[^}]*height:\s*auto\s*!important", printed, re.DOTALL)


def test_css_and_svg_have_no_external_assets():
    for text in (ENHANCED_CSS, WORKSHOP_SVG):
        lowered = text.lower()
        assert "http://" not in lowered
        assert "https://" not in lowered
        assert "@import" not in lowered
        for match in re.finditer(r"url\(\s*([^)]*)\)", text, flags=re.IGNORECASE):
            target = match.group(1).strip().strip("'\"")
            assert target.startswith("#"), f"non-fragment CSS reference: {target}"


def test_workshop_svg_is_well_formed_inline_and_scriptless():
    assert WORKSHOP_SVG.startswith("<svg")
    assert len(WORKSHOP_SVG) < 4_000
    assert "<script" not in WORKSHOP_SVG.lower()
    assert not re.search(r"\son[a-z0-9_-]*\s*=", WORKSHOP_SVG, flags=re.IGNORECASE)
    root = ET.fromstring(WORKSHOP_SVG)
    assert root.tag == "svg"
    assert all(element.tag.lower() != "script" for element in root.iter())


def test_header_html_embeds_the_mark_brand_tagline_and_preescaped_title_verbatim():
    title = "Build &amp; wrap the sleigh"
    header = header_html(title)
    assert header.startswith('<header class="report-header">')
    assert WORKSHOP_SVG in header
    assert header.count("<svg") == 1
    assert '<p class="eyebrow">🧝 Elves</p>' in header
    assert (
        "Santa's workshop for coding agents: brains on your laptop, hands in Archil sandboxes, one shared workbench."
        in header
    )
    assert f"<h1>{title}</h1>" in header
    assert "&amp;amp;" not in header


def test_enhanced_css_mentions_every_static_report_class():
    names = report_html_class_names()
    expected = {"wrap", "cards", "card", "badge", "chip", "pill", "chat", "msg"}
    assert expected <= names
    for name in sorted(names):
        # Compound selectors count (".pill.done", "td.num"); a digit before the dot would be a number ("0.5rem").
        assert re.search(rf"(?<![\d])\.{re.escape(name)}(?![\w-])", ENHANCED_CSS), f"missing .{name}"


def test_dynamic_board_status_classes_are_covered():
    for status in ("done", "failed", "blocked", "working", "queued", "planning"):
        assert f".pill.{status}" in ENHANCED_CSS



def test_app_button_and_task_styles_are_theme_responsive_and_print_safe():
    for selector in (".app-btn", ".app-url", ".full-task", ".tagline", ".brain-tag", ".notice-contained", ".qa-section"):
        assert re.search(rf"(?<![\w-])\{selector}(?![\w-])", ENHANCED_CSS), selector

    narrow = media_block(ENHANCED_CSS, "@media (max-width: 640px)")
    assert ".app-btn" in narrow and "width: 100%" in narrow
    printed = media_block(ENHANCED_CSS, "@media print")
    assert ".app-btn" in printed and "background: #ffffff" in printed
    assert ".brain-tag" in printed and ".notice-contained" in printed and ".qa-section" in printed


def test_enhanced_css_is_a_drop_in_replacement(monkeypatch):
    monkeypatch.setattr(report_module, "CSS", ENHANCED_CSS)
    rendered = report_module.render_report_html(report_module.ReportData(job_id="style-test"))
    assert "@media (prefers-color-scheme: dark)" in rendered
    assert "@media print" in rendered
    assert '<div class="wrap">' in rendered


def test_the_task_box_scrolls_on_screen_and_prints_whole_and_table_chips_do_not_split():
    """Replay and first-10 judges, cycle 6: the 12 KB task file pushed the timeline ~4,500 px down, and Receipts
    chips broke mid-word ('commi|t', 'chat#1' + '0')."""
    block = ENHANCED_CSS[ENHANCED_CSS.index(".full-task {"):]
    block = block[: block.index("}")]
    assert "max-height: 22rem;" in block and "overflow: auto;" in block
    printed, pos = "", 0
    while (pos := ENHANCED_CSS.find("@media print", pos)) != -1:  # every print block, not only the first
        printed += media_block(ENHANCED_CSS[pos:], "@media print")
        pos += 1
    assert ".full-task { max-height: none; overflow: visible; }" in printed
    assert "td.nowrap code { white-space: nowrap; overflow-wrap: normal; }" in ENHANCED_CSS
