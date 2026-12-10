"""Regression test: probing the agent-built app never follows a redirect from the laptop.

``http_check`` runs on the laptop against the app's public URL. With ``urlopen`` it followed redirects, so the app
(agent-written code) could answer ``302 Location: http://127.0.0.1:<port>/...`` and make the laptop send GET
requests to its own localhost services or the LAN (blind SSRF). A 3xx now counts as "the app answered".
Runs offline against a throwaway HTTP server on 127.0.0.1.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from elves.orchestrator import http_check


@pytest.fixture
def server(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("no_proxy", "*")
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/internal")
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"internal service")

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}", hits
    httpd.shutdown()
    httpd.server_close()


def test_http_check_does_not_follow_a_redirect_from_the_app(server):
    base, hits = server
    status, body = http_check(f"{base}/redirect", tries=1, delay=0)
    assert status == 302 and body == ""
    assert hits == ["/redirect"]  # the laptop never requested the redirect target


def test_http_check_still_reads_a_normal_answer(server):
    base, _hits = server
    assert http_check(f"{base}/", tries=1, delay=0) == (200, "internal service")
