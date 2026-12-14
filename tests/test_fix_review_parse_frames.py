"""The reviewer's verdict survives the characters and nesting real stream frames can hold.

Claude Code writes stream-json with Node's JSON.stringify and Codex with serde_json: neither escapes U+2028, U+2029 or
U+0085 (only control characters below U+0020). The brain runner keeps such a frame on one line (it splits on "\\n"),
but parse_review_output split the captured output with ``str.splitlines()``, which also breaks lines at those
characters: the frame no longer parsed, so a final ``request_changes`` quoting such a string was lost (the review
was "skipped", or an earlier approve draft won). A frame nested deeper than the JSON scanner allows raised
RecursionError (not ReviewParseError) out of parse_review_output, though the final verdict was fine.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest
from fakes_review import ReviewHarness, ReviewScenario

from elves.review import parse_review_output

LS = "\u2028"
FINAL = {"verdict": "request_changes", "findings": [
    {"file": "src/api.js", "line": 8, "severity": "high", "summary": "POST /api/wishes accepts an empty wish"}]}


def finding(char: str = LS) -> dict:
    return {"file": "public/app.js", "line": 8, "severity": "high",
            "summary": f'render() inlines JSON.stringify(wish) in <script>: "a{char}b" stays raw and breaks the page'}


def node_line(event: dict) -> str:
    """One stream-json line as Claude Code (JSON.stringify) writes it: U+2028 is not escaped."""
    return json.dumps(event, ensure_ascii=False, separators=(",", ":"))


def said(text: str) -> str:
    return node_line({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})


def stream(*texts: str) -> str:
    """Assistant frames for ``texts``, then the result frame (whose result is the last text)."""
    lines = [said(t) for t in texts]
    lines.append(node_line({"type": "result", "subtype": "success", "is_error": False, "result": texts[-1]}))
    return "\n".join(lines)


@pytest.mark.parametrize("char", ["\u2028", "\u2029", "\u0085"], ids=["U+2028", "U+2029", "U+0085"])
def test_a_final_verdict_holding_a_line_separator_is_read(char):
    text = json.dumps({"verdict": "request_changes", "findings": [finding(char)]}, ensure_ascii=False)
    raw = stream("Reading the branch.", text)
    assert len(raw.split("\n")) == 3  # three whole lines, as the runner captured them
    review = parse_review_output(raw)
    assert review.verdict == "request_changes" and review.findings[0].file == "public/app.js"


def test_an_earlier_approve_draft_does_not_win_over_a_final_verdict_holding_a_line_separator():
    draft = json.dumps({"verdict": "approve", "findings": []})
    final = json.dumps({"verdict": "request_changes", "findings": [finding()]}, ensure_ascii=False)
    raw = stream("First impression before reading the UI code: " + draft, final)
    assert parse_review_output(raw).verdict == "request_changes"


def test_a_deeply_nested_older_frame_does_not_hide_the_final_verdict():
    deep = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__elves__grep", "input": {"pattern": "x"}}]}})
    deep = deep.replace('"x"', "[" * 5000 + "]" * 5000)
    raw = "\n".join([deep, said(json.dumps(FINAL)),
                     json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(FINAL)})])
    assert parse_review_output(raw).verdict == "request_changes"


@dataclass
class NodeEncodedReviewers(ReviewScenario):
    """Reviewers whose answer holds the raw character and whose stdout is encoded like the real CLI's."""

    def reviewer(self, s):
        def emit(event: dict) -> None:
            event = json.loads(json.dumps(event).replace("\\\\u2028", "\\u2028"))  # the model wrote the raw char
            line = node_line(event)
            s.lines.append(line)
            if s.proc is not None:
                s.proc.stdout.write(line + "\n")

        s.emit = emit
        return super().reviewer(s)


def test_e2e_a_request_changes_verdict_quoting_a_line_separator_gets_its_revision(monkeypatch):
    scenario = NodeEncodedReviewers(reviews={"elf-3": "request_changes"}, findings={"elf-3": [finding()]})
    h = ReviewHarness(monkeypatch, scenario=scenario)
    h.run(enable_review=True)
    h.assert_clean_exit("done")
    (proc,) = h.reviewer_procs("elf-3")
    last = proc.session.lines[-1]
    assert LS in last and json.loads(json.loads(last)["result"])["verdict"] == "request_changes"
    entry = h.reviews()["elf-3"]
    assert entry["verdict"] == "request_changes", (entry["verdict"], entry.get("skipped_reason"))
