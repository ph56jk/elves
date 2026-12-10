"""A local in-process HTTP app for the acceptance-check and bench tests (127.0.0.1 only, no network)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

JSON_TYPE = "application/json; charset=utf-8"


class FakeWishApp:
    """Behaves like the mock wish-list app of ``elves/mock_elf.py``; ``broken=True`` gets several things wrong.

    Use it as a context manager; ``url`` is its base URL and ``requests`` records ``(method, path, body)``.
    """

    def __init__(self, *, broken: bool = False) -> None:
        self.broken = broken
        self.items: list[dict] = []
        self.requests: list[tuple[str, str, str]] = []
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # keep test output quiet
                pass

            def _send(self, status: int, body: str | dict | None, content_type: str = JSON_TYPE, headers=None):
                data = (json.dumps(body) if isinstance(body, dict) else (body or "")).encode("utf-8")
                self.send_response(status)
                if body is not None:
                    self.send_header("Content-Type", content_type)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _route(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8") if length else ""
                app.requests.append((method, self.path, raw))
                path = self.path.split("?", 1)[0]
                if path == "/api/health" and method == "GET":
                    if app.broken:
                        return self._send(200, "ok", "text/plain")
                    return self._send(200, {"status": "ok"})
                if path == "/api/items" and method == "GET":
                    return self._send(200, {"items": app.items})
                if path == "/api/items" and method == "POST":
                    try:
                        data = json.loads(raw or "{}")
                    except ValueError:
                        return self._send(400, {"error": "invalid JSON"})
                    text = data.get("text") if isinstance(data, dict) else None
                    if not isinstance(text, str) or not text.strip():
                        return self._send(400, {"error": "text is required"})
                    item = {"id": len(app.items) + 1, "text": text if app.broken else text.strip()}
                    app.items.append(item)
                    return self._send(200 if app.broken else 201, {"item": item})
                if path == "/go" and method == "GET":
                    return self._send(302, None, headers={"Location": "https://example.com/target"})
                if path.startswith("/api/"):
                    return self._send(404, {"error": "unknown endpoint"})
                if path == "/" and method == "GET":
                    return self._send(200, '<form id="item-form"></form><ul id="item-list"></ul>', "text/html; charset=utf-8")
                if path == "/app.js" and method == "GET":
                    return self._send(200, "fetch('/api/items')", "text/javascript; charset=utf-8")
                return self._send(404, "not found", "text/plain")

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

            def do_DELETE(self):
                self._route("DELETE")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> FakeWishApp:
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
