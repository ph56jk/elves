"""Keep the landing-page quickstart copy-pasteable and honest about the zero-key demo."""

from __future__ import annotations

import html
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = ROOT / "docs" / "index.html"


def _index() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def _copy_blocks() -> list[str]:
    return [html.unescape(block) for block in re.findall(r"<pre data-copy>(.*?)</pre>", _index(), re.S)]


def _quickstart_card(step: str) -> str:
    match = re.search(rf'<span class="step-idx">{step}</span>.*?</article>', _index(), re.S)
    assert match, f"quickstart step {step} missing"
    return html.unescape(match.group(0))


def test_zero_clone_step_replays_the_bundled_real_run_demo() -> None:
    card = _quickstart_card("00")
    visible = re.sub(r"<[^>]+>", "", card)
    assert "Zero-clone demo replay (no keys required)" in visible
    assert "no clone, .env, Archil key, sandbox, or LLM call needed" in visible
    assert "uvx --from git+https://github.com/ph56jk/elves elves demo" in visible
    assert "elves --help" not in visible


def test_offline_pytest_precedes_doctor_in_quickstart() -> None:
    card = _quickstart_card("02")
    pre = re.search(r"<pre data-copy>(.*?)</pre>", card, re.S)
    assert pre, "quickstart step 02 has no copy block"
    lines = [line.strip() for line in pre.group(1).splitlines() if line.strip()]
    assert lines == ["uv run pytest -q", "uv run elves doctor --offline"]


def test_copy_blocks_do_not_use_powershell_incompatible_and_chaining() -> None:
    blocks = _copy_blocks()
    assert blocks, "no quickstart copy blocks found"
    for block in blocks:
        assert "&&" not in block
