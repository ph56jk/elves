"""The acceptance-check language of examples/*.md and its HTTP runner (local servers only, no network)."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from elves.acceptance import (
    BUILTIN_VARIABLES,
    CheckSyntaxError,
    HttpResponse,
    checks_from_markdown,
    http_fetch,
    json_equal,
    mock_checks,
    parse_check,
    parse_checks,
    resolve_json_path,
    run_checks,
    to_curl,
)
from elves.task_loader import resolve_task

from http_fakes import FakeWishApp

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = sorted((ROOT / "examples").glob("*.md"))


# ----------------------------------------------------------------------------- parsing


def test_a_check_line_has_a_request_a_status_and_assertions():
    check = parse_check('POST /api/todos {"title": " a -> b "} -> 201 json .todo.title == "a -> b" .todo.id as $id')
    assert (check.method, check.path, check.body, check.status) == ("POST", "/api/todos", '{"title": " a -> b "}', "201")
    assert [a.text() for a in check.assertions] == ["json", '.todo.title == "a -> b"', ".todo.id as $id"]


def test_the_body_is_kept_raw_so_malformed_json_can_be_sent_on_purpose():
    check = parse_check('POST /api/items {"text": -> 400 json .error')
    assert check.body == '{"text":'
    assert check.status == "400"


def test_aligned_columns_tabs_status_classes_and_lowercase_methods_are_accepted():
    check = parse_check("get\t/api/health\t->\t2XX\tjson")
    assert (check.method, check.status) == ("GET", "2xx")
    assert check.status_ok(204) and not check.status_ok(301)
    assert parse_check("DELETE /api/todos/1 -> 204").assertions == ()


@pytest.mark.parametrize(
    "line, message",
    [
        ("GET /api/health 200", "missing ` -> STATUS`"),
        ("FETCH /api/health -> 200", "unknown HTTP method"),
        ("GET api/health -> 200", "must start with `/`"),
        ("GET /api/health -> ok", "expected a status"),
        ("GET /api/health -> 2000 json", "expected a status"),
        ("GET /x -> 200 status == 1", "unknown assertion"),
        ("GET /x -> 200 .a == ok", "put strings in double quotes"),
        ("GET /x -> 200 .a as id", "variable name"),
        ("GET /x -> 200 .a as $RUN", "built in"),
        ("GET /x -> 200 .a >= \"1\"", "needs a number"),
        ("GET /x -> 200 .a matches \"(\"", "bad regular expression"),
        ("GET /x -> 200 .a | count", "only `| length`"),
        ("GET /x -> 200 header", "header name"),
        ("GET /x -> 200 .a ==", "needs a value"),
        ("GET /x -> 200 .a..b", "bad JSON path"),
        ('GET /x -> 200 .a == {"b": }', "bad JSON value"),
        ('GET /x -> 200 "stray"', "unexpected value"),
    ],
)
def test_syntax_errors_say_what_is_wrong(line, message):
    with pytest.raises(CheckSyntaxError, match=message):
        parse_check(line)


def test_variables_must_be_saved_before_they_are_used_and_errors_carry_the_line_number():
    text = "GET /a -> 200 .id as $id\n\n# a comment\nGET /b/$id -> 200 .x == $other\n"
    with pytest.raises(CheckSyntaxError) as caught:
        parse_checks(text, first_line_no=10)
    assert caught.value.line_no == 13 and "$other is used before" in str(caught.value)
    assert "line 13" in str(caught.value)
    assert [c.line_no for c in parse_checks("GET /a -> 200 .id as $id\nGET /b/$id -> 200")] == [1, 2]
    with pytest.raises(CheckSyntaxError, match=r"\$id is used before"):
        parse_checks('GET /a -> 200 .x == "$id"')  # quoted values are expanded too, so they are checked too
    assert "RUN" in BUILTIN_VARIABLES and parse_checks('POST /a {"t": "$RUN"} -> 201 .t == "$RUN"')


def test_only_acceptance_fences_count_and_values_flow_between_blocks():
    markdown = (
        "# Task\n\n```bash\nGET /not/a/check -> 200\n```\n\n"
        "```acceptance\nPOST /api/items {} -> 201 .item.id as $id\n```\n\ntext\n\n"
        "```acceptance\nGET /api/items/$id -> 200\nGET /x -> 2xx\n```\n"
    )
    checks = checks_from_markdown(markdown)
    assert [(c.method, c.path, c.line_no) for c in checks] == [
        ("POST", "/api/items", 8), ("GET", "/api/items/$id", 14), ("GET", "/x", 15)
    ]
    assert checks_from_markdown("# no checks here\n") == []
    with pytest.raises(CheckSyntaxError, match="not closed"):
        checks_from_markdown("```acceptance\nGET / -> 200\n")


# ----------------------------------------------------------------------------- JSON semantics


def test_json_paths_read_like_jq_and_report_missing_values():
    doc = {"items": [{"id": 1, "tags": ["a"]}, {"id": 2}], "n": None}
    assert resolve_json_path(doc, ".items[1].id") == 2
    assert resolve_json_path(doc, ".items[-1].id") == 2
    assert resolve_json_path(doc, ".items[0].tags[0]") == "a"
    assert resolve_json_path(doc, ".") is doc
    assert resolve_json_path([10, 20], ".[1]") == 20
    for missing in (".items[5]", ".nope", ".items.id", ".n.x"):
        assert resolve_json_path(doc, missing) is not None and resolve_json_path(doc, missing) != 0


def test_json_equality_keeps_booleans_apart_from_numbers():
    assert json_equal(1, 1.0) and json_equal({"a": [1, {"b": True}]}, {"a": [1.0, {"b": True}]})
    assert not json_equal(True, 1) and not json_equal(0, False) and not json_equal("1", 1)
    assert not json_equal([1, 2], [2, 1]) and not json_equal({"a": 1}, {"a": 1, "b": 2})
    assert json_equal(None, None) and not json_equal(None, 0)


# ----------------------------------------------------------------------------- running checks


def test_mock_app_checks_pass_against_a_correct_server_and_values_are_saved():
    with FakeWishApp() as app:
        results = run_checks(app.url, mock_checks(2), run_token="tok123")
    assert [r.ok for r in results] == [True] * len(results), [r.detail for r in results if not r.ok]
    created = [body for method, path, body in app.requests if method == "POST" and "wrap" in body]
    assert created == ['{"text": "  wrap presents tok123  "}']  # $RUN was substituted into the body
    assert results[2].check.path == "/api/items" and results[2].status == 200


def test_failures_name_the_assertion_the_status_and_a_curl_command_to_reproduce():
    with FakeWishApp(broken=True) as app:
        results = run_checks(app.url, mock_checks(2), run_token="tok")
    by_path = {(r.check.method, r.check.path): r for r in results}
    health = by_path[("GET", "/api/health")]
    assert not health.ok and "Content-Type is 'text/plain'" in health.detail
    created = results[1]
    assert not created.ok and created.status == 200 and created.detail.startswith("expected status 201, got 200")
    assert created.curl.startswith("curl -sS -i -X POST ") and f"POST {app.url}/api/items -H" in created.curl
    assert "-H 'Content-Type: application/json' --data-raw '{\"text\": \"  wrap presents tok  \"}'" in created.curl
    listing = results[2]  # it uses $id, which the failed check never saved
    assert not listing.ok and listing.detail.startswith("skipped: $id was not saved")
    assert by_path[("GET", "/")].ok  # unrelated checks still run


def test_redirects_are_reported_not_followed_and_headers_compare_case_insensitively_by_name():
    with FakeWishApp() as app:
        ok, wrong = run_checks(app.url, parse_checks(
            'GET /go -> 302 header Location == "https://example.com/target"\n'
            'GET /go -> 302 header location == "https://example.com/other"\n'
        ))
    assert ok.ok, ok.detail
    assert not wrong.ok and 'header location: expected == "https://example.com/other"' in wrong.detail
    assert not any(path == "/target" for _, path, _ in app.requests)


def test_unreachable_apps_and_non_json_responses_fail_cleanly():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (down,) = run_checks(f"http://127.0.0.1:{port}", parse_checks("GET /api/health -> 200"), timeout=2)
    assert not down.ok and down.detail.startswith("request failed:") and down.status is None
    with FakeWishApp() as app:
        (html,) = run_checks(app.url, parse_checks("GET / -> 200 .status"))
    assert not html.ok and "the response is not JSON" in html.detail


def fake_fetch(responses):
    """A fetch that answers from a list and records the requests."""
    seen = []

    def fetch(method, url, body, headers, timeout):
        seen.append((method, url, body, dict(headers)))
        status, payload = responses[len(seen) - 1]
        return HttpResponse(status, {"content-type": "application/json"}, payload)

    return fetch, seen


def test_operators_lengths_references_and_url_encoded_variables():
    checks = parse_checks(
        'POST /api/things {"name": "x"} -> 201 .thing.id as $id .thing.tags | length == 2 .thing.tags contains "b"\n'
        "GET /api/things/$id?q=$id -> 200 .count >= 2 .count < 3 .count != 0 .first == .same .code matches \"^[a-z]{3}$\"\n"
        "GET /api/things -> 200 .things | length > 0 .things[0].name contains \"x\" .meta.empty == null\n"
    )
    fetch, seen = fake_fetch([
        (201, '{"thing": {"id": "a b/c", "tags": ["a", "b"]}}'),
        (200, '{"count": 2, "first": [1], "same": [1], "code": "abc"}'),
        (200, '{"things": [{"name": "xmas"}], "meta": {}}'),
    ])
    results = run_checks("https://app.example/", checks, fetch=fetch)
    assert [r.detail for r in results] == ["", "", ""]
    assert seen[1][1] == "https://app.example/api/things/a%20b%2Fc?q=a%20b%2Fc"
    assert seen[0][3]["Content-Type"] == "application/json" and "Content-Type" not in seen[1][3]


@pytest.mark.parametrize(
    "assertion, payload, detail",
    [
        (".n >= 3", '{"n": 2}', ".n: expected >= 3, got 2"),
        (".n > 1", '{"n": "2"}', 'expected a number > 1, got "2"'),
        (".a | length == 1", '{"a": 5}', ".a | length: 5 has no length"),
        (".a", '{"a": null}', ".a: missing"),
        (".a.b", '{"a": {}}', ".a.b: missing"),
        (".flag == true", '{"flag": 1}', ".flag: expected == true, got 1"),
        ('.s contains "z"', '{"s": "abc"}', '.s: expected contains "z", got "abc"'),
        ('.s matches "^b"', '{"s": "abc"}', '.s: expected matches "^b", got "abc"'),
        ('body contains "nope"', '{"s": "abc"}', 'body: expected contains "nope"'),
        ("header x-missing", "{}", "header x-missing: missing"),
    ],
)
def test_each_failing_assertion_explains_itself(assertion, payload, detail):
    fetch, _ = fake_fetch([(200, payload)])
    (result,) = run_checks("https://app.example", parse_checks(f"GET /x -> 200 {assertion}"), fetch=fetch)
    assert not result.ok and detail in result.detail


def test_curl_commands_quote_urls_and_bodies_for_the_shell():
    assert to_curl("GET", "https://a.example/x?y=1&z=2", None) == "curl -sS -i 'https://a.example/x?y=1&z=2'"
    assert to_curl("DELETE", "https://a.example/x", None) == "curl -sS -i -X DELETE https://a.example/x"
    assert to_curl("HEAD", "https://a.example/", None) == "curl -sS -i -I https://a.example/"
    command = to_curl("POST", "https://a.example/x", "{\"it's\": 1}")
    assert command.endswith("--data-raw '{\"it'\"'\"'s\": 1}'")


# ----------------------------------------------------------------------------- the examples and the mock app


def test_mock_checks_skip_the_ui_when_the_mock_plan_has_one_elf():
    assert [c.path for c in mock_checks(1)] == [c.path for c in mock_checks(2)][:-2]
    assert {c.path for c in mock_checks(2)} >= {"/", "/app.js", "/api/items", "/api/health"}


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda p: p.name)
def test_every_example_has_a_valid_acceptance_block_for_the_qa_elf_and_the_bench(example):
    text = resolve_task(None, example)
    checks = checks_from_markdown(text)
    assert len(checks) >= 8, f"{example.name} needs a real acceptance block"
    assert (checks[0].method, checks[0].path, checks[0].status) == ("GET", "/api/health", "200")
    assert "## Acceptance checks" in text and "Copy this section into CONTRACT.md unchanged." in text
    assert any(c.status.startswith("4") for c in checks), "check at least one error path"
    assert text.rstrip().endswith("Must run with npm install && npm start on port 3000.")


def test_there_are_six_example_tasks_including_the_two_new_ones():
    assert {p.name for p in EXAMPLES} >= {
        "secret-santa.md", "todo-api.md", "url-shortener.md", "north-pole.md", "advent-calendar.md", "holiday-split.md"
    }


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js to run the fixed mock app")
def test_mock_checks_pass_against_the_real_mock_app_files(tmp_path):
    """The repository's own fixed mock app (not agent code), started with node on a free local port."""
    from elves.mock_elf import MOCK_FILES

    for files in MOCK_FILES.values():
        for rel, content in files.items():
            target = tmp_path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    port = _free_port()
    proc = subprocess.Popen(
        [shutil.which("node"), "server.js"],
        cwd=tmp_path,
        env={**os.environ, "PORT": str(port)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                urllib.request.urlopen(url + "/api/health", timeout=1).close()
                break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    pytest.fail("the mock app did not start")
                time.sleep(0.1)
        results = run_checks(url, mock_checks(2))
    finally:
        proc.kill()
        proc.wait(timeout=10)
    assert all(r.ok for r in results), [(r.check.line, r.detail) for r in results if not r.ok]
    assert sys.executable  # the checks ran from this process: plain HTTP, nothing executed besides the fixed app


@pytest.mark.parametrize("bad_url", ["file:///etc/passwd", "ftp://example.invalid/a", "/relative/path"])
def test_http_fetch_rejects_non_http_schemes_without_local_io(bad_url: str) -> None:
    with pytest.raises(ValueError, match="refusing non-HTTP"):
        http_fetch("GET", bad_url, None, {}, 1.0)
    (res,) = run_checks(bad_url.rsplit("/", 1)[0] or "file://", parse_checks("GET /passwd -> 200"))
    assert not res.ok and "refusing non-HTTP" in res.detail


def test_http_fetch_closes_http_error_response(monkeypatch: pytest.MonkeyPatch) -> None:
    import io
    import urllib.error

    closed: list[bool] = []

    class _TrackedHTTPError(urllib.error.HTTPError):
        def close(self) -> None:
            closed.append(True)
            super().close()

    class _ErrorOpener:
        def open(self, request, timeout=None):
            raise _TrackedHTTPError(request.full_url, 404, "Not Found", {"X-Err": "1"}, io.BytesIO(b"missing"))

    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: _ErrorOpener())
    resp = http_fetch("GET", "https://example.invalid/missing", None, {}, 1.0)
    assert resp.status == 404
    assert resp.headers == {"x-err": "1"}
    assert resp.body == "missing"
    assert closed == [True]
