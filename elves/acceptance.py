"""Acceptance checks: curl-style HTTP checks that the QA elf and ``elves bench`` run against a live app URL.

Checks live in a fenced code block whose info string is ``acceptance`` (see ``examples/*.md``). One check per line::

    METHOD /path [raw request body] -> STATUS [assertion ...]

The checks of one document run in order against the same server. A body is sent as ``Content-Type:
application/json`` (it may be malformed on purpose). ``STATUS`` is a code such as ``201`` or a class such as
``2xx``. Assertions are separated by spaces:

- ``json`` / ``html``: the ``Content-Type`` is JSON / HTML;
- ``.a.b[0]``: a jq-style path into the JSON response, which must exist (``null`` counts as missing);
- ``body`` and ``header <name>``: the raw response text and a response header;
- ``<subject> == != >= <= > < contains matches <value>``: compare with a JSON value, an earlier ``$var`` or another
  ``.path`` of the same response (a missing value compares as ``null``); ``matches`` takes a regular expression;
- ``<subject> | length``: the number of items (or characters) instead of the value;
- ``<subject> as $name``: save the value for later lines, where ``$name`` is replaced in paths, bodies and quoted
  values;
- ``$RUN`` is a fresh random token for every run, so data created by an earlier run never collides.

Checks are plain HTTP requests from the laptop to the public app URL (redirects are reported, not followed), so
running them never executes agent-written code locally.
"""

from __future__ import annotations

import json
import re
import secrets
import shlex
import time
import urllib.parse
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Optional

HTTP_TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 1_000_000

# The fixed app that every --mock job builds (see elves/mock_elf.py), whatever the task says. The UI checks only
# apply when the mock plan has a UI elf (2 or more elves).
MOCK_API_CHECKS = """\
GET  /api/health -> 200 json .status == "ok"
POST /api/items {"text": "  wrap presents $RUN  "} -> 201 json .item.text == "wrap presents $RUN" .item.id as $id
GET  /api/items -> 200 json .items | length >= 1 .items[-1].id == $id
POST /api/items {"text": "   "} -> 400 json .error
POST /api/items {"text": -> 400 json .error
GET  /api/nope -> 404 json .error
"""
MOCK_UI_CHECKS = """\
GET  / -> 200 html body contains "item-form"
GET  /app.js -> 200 body contains "/api/items"
"""


# ----------------------------------------------------------------------------- acceptance-check syntax


class CheckSyntaxError(ValueError):
    """An acceptance-check line that cannot be parsed; ``line_no`` counts lines of the whole file."""

    def __init__(self, message: str, *, line_no: int = 0, line: str = "") -> None:
        self.message = message
        self.line_no = line_no
        self.line = line
        super().__init__(f"line {line_no}: {message}" if line_no else message)


_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_OPS = ("==", "!=", ">=", "<=", ">", "<", "contains", "matches")
_ARROW = re.compile(r"\s->\s+(?=[1-5](?:\d\d|xx)(?:\s|$))", re.I)
_STATUS = re.compile(r"[1-5](?:\d\d|xx)")
_VAR = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")
_VAR_TOKEN = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
_JSON_PATH = re.compile(r"\.|(?:\.[A-Za-z_][\w-]*|\.?\[-?\d+\])+")
_PATH_PART = re.compile(r"\.([A-Za-z_][\w-]*)|\[(-?\d+)\]")
_HEADER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
_FENCE = re.compile(r"^```acceptance[ \t]*\r?\n(.*?)^```[ \t]*$", re.M | re.S)
BUILTIN_VARIABLES = frozenset({"RUN"})


@dataclass(frozen=True)
class Assertion:
    """One assertion of a check: a content type, or a subject compared, tested for presence, or saved."""

    subject: str  # "json" | "html" (content type) | "path" | "body" | "header"
    target: str = ""  # the JSON path, or the lower-case header name
    length: bool = False
    op: str | None = None  # None: the subject must exist (or is saved with ``save_as``)
    expected: Any = None
    expected_ref: str | None = None  # "$name" or ".path" instead of a literal value
    save_as: str | None = None

    def label(self) -> str:
        if self.subject in ("json", "html"):
            return f"{self.subject} content type"
        base = {"path": self.target, "body": "body", "header": f"header {self.target}"}[self.subject]
        return f"{base} | length" if self.length else base

    def text(self) -> str:
        if self.subject in ("json", "html"):
            return self.subject
        if self.save_as:
            return f"{self.label()} as ${self.save_as}"
        if self.op is None:
            return self.label()
        value = self.expected_ref or json.dumps(self.expected, ensure_ascii=False)
        return f"{self.label()} {self.op} {value}"


@dataclass(frozen=True)
class Check:
    """One acceptance-check line: a request and what its response must look like."""

    line: str
    method: str
    path: str
    body: str | None
    status: str
    assertions: tuple[Assertion, ...] = ()
    line_no: int = 0

    def status_ok(self, status: int) -> bool:
        if self.status.endswith("xx"):
            return str(status)[:1] == self.status[0]
        return status == int(self.status)


def _tokens(text: str) -> list[tuple[str, Any]]:
    """Split assertion text into ``("lit", json_value)`` for quoted/bracketed JSON and ``("word", text)``."""
    decoder = json.JSONDecoder()
    tokens: list[tuple[str, Any]] = []
    index, size = 0, len(text)
    while index < size:
        char = text[index]
        if char.isspace():
            index += 1
            continue
        if char in '"[{':
            try:
                value, end = decoder.raw_decode(text, index)
            except ValueError as exc:
                raise CheckSyntaxError(f"bad JSON value near {text[index:index + 24]!r}: {exc}") from None
            tokens.append(("lit", value))
            index = end
            continue
        end = index
        while end < size and not text[end].isspace():
            end += 1
        tokens.append(("word", text[index:end]))
        index = end
    return tokens


def _check_json_path(path: str) -> str:
    if not path.startswith(".") or not _JSON_PATH.fullmatch(path):
        raise CheckSyntaxError(f"bad JSON path {path!r}; write it like .todo.id or .items[0].title")
    return path


def _literal(kind: str, value: Any) -> tuple[Any, str | None]:
    """A comparison value: a JSON literal, or a ``$var`` / ``.path`` reference."""
    if kind == "lit":
        return value, None
    if _VAR_TOKEN.fullmatch(value):
        return None, value
    if value.startswith("."):
        return None, _check_json_path(value)
    try:
        return json.loads(value), None
    except ValueError:
        raise CheckSyntaxError(f"expected a JSON value, got {value!r} (put strings in double quotes)") from None


def parse_assertions(text: str) -> tuple[Assertion, ...]:
    """Parse the part of a check line after the status code."""
    tokens = _tokens(text)
    found: list[Assertion] = []

    def word(index: int) -> str | None:
        if index < len(tokens) and tokens[index][0] == "word":
            return tokens[index][1]
        return None

    i = 0
    while i < len(tokens):
        kind, value = tokens[i]
        if kind != "word":
            raise CheckSyntaxError(
                f"unexpected value {json.dumps(value)}: an assertion starts with .path, body, header, json or html"
            )
        if value in ("json", "html"):
            found.append(Assertion(subject=value))
            i += 1
            continue
        if value.startswith("."):
            subject, target = "path", _check_json_path(value)
            i += 1
        elif value == "body":
            subject, target = "body", ""
            i += 1
        elif value == "header":
            name = word(i + 1)
            if not name or not _HEADER_NAME.fullmatch(name):
                raise CheckSyntaxError("`header` needs a header name, for example `header location`")
            subject, target = "header", name.lower()
            i += 2
        else:
            raise CheckSyntaxError(f"unknown assertion {value!r}; use .path, body, header <name>, json or html")
        length = False
        if word(i) == "|":
            if word(i + 1) != "length":
                raise CheckSyntaxError("only `| length` may follow a subject")
            length = True
            i += 2
        op = word(i)
        if op in _OPS:
            if i + 1 >= len(tokens):
                raise CheckSyntaxError(f"`{op}` needs a value after it")
            expected, ref = _literal(*tokens[i + 1])
            if op == "matches" and ref is None:
                if not isinstance(expected, str):
                    raise CheckSyntaxError("`matches` needs a quoted regular expression")
                try:
                    re.compile(expected)
                except re.error as exc:
                    raise CheckSyntaxError(f"bad regular expression {expected!r}: {exc}") from None
            if op in (">=", "<=", ">", "<") and ref is None and (
                isinstance(expected, bool) or not isinstance(expected, (int, float))
            ):
                raise CheckSyntaxError(f"`{op}` needs a number, got {json.dumps(expected)}")
            found.append(
                Assertion(subject=subject, target=target, length=length, op=op, expected=expected, expected_ref=ref)
            )
            i += 2
        elif op == "as":
            name = word(i + 1)
            if not name or not _VAR_TOKEN.fullmatch(name):
                raise CheckSyntaxError("`as` needs a variable name such as $id")
            if name[1:] in BUILTIN_VARIABLES:
                raise CheckSyntaxError(f"${name[1:]} is built in and cannot be saved")
            found.append(Assertion(subject=subject, target=target, length=length, save_as=name[1:]))
            i += 2
        else:
            found.append(Assertion(subject=subject, target=target, length=length))
    return tuple(found)


def parse_check(line: str, line_no: int = 0) -> Check:
    """Parse one ``METHOD /path [body] -> STATUS [assertions]`` line."""
    text = line.strip()
    try:
        # The first arrow followed by a status code ends the request, so a body may itself contain " -> ".
        arrow = _ARROW.search(text)
        if arrow is None:
            if re.search(r"\s->\s", text):
                tail = re.split(r"\s->\s", text, maxsplit=1)[1].split(None, 1)
                found = tail[0] if tail else ""
                raise CheckSyntaxError(f"expected a status such as 200 or 2xx after `->`, got {found!r}")
            raise CheckSyntaxError("missing ` -> STATUS`; write checks like `GET /api/health -> 200 json`")
        head, tail = text[: arrow.start()].strip(), text[arrow.end():].strip()
        request = head.split(None, 2)
        if len(request) < 2:
            raise CheckSyntaxError("expected `METHOD /path` before `->`")
        method = request[0].upper()
        if method not in _METHODS:
            raise CheckSyntaxError(f"unknown HTTP method {request[0]!r}")
        path = request[1]
        if not path.startswith("/"):
            raise CheckSyntaxError(f"the path must start with `/`, got {path!r}")
        body = request[2].strip() if len(request) == 3 else None
        status_and_rest = tail.split(None, 1)
        status = status_and_rest[0].lower() if status_and_rest else ""
        rest = status_and_rest[1] if len(status_and_rest) > 1 else ""
        if not _STATUS.fullmatch(status):
            raise CheckSyntaxError(f"expected a status such as 200 or 2xx after `->`, got {status!r}")
        assertions = parse_assertions(rest)
    except CheckSyntaxError as exc:
        raise CheckSyntaxError(exc.message, line_no=line_no, line=text) from None
    return Check(line=text, method=method, path=path, body=body, status=status, assertions=assertions, line_no=line_no)


def _used_variables(check: Check) -> list[str]:
    """Variables a check reads: in its path, its body, ``$var`` values and quoted string values."""
    names = _VAR.findall(check.path) + _VAR.findall(check.body or "")
    for assertion in check.assertions:
        if assertion.expected_ref and assertion.expected_ref.startswith("$"):
            names.append(assertion.expected_ref[1:])
        elif assertion.expected_ref is None and isinstance(assertion.expected, str):
            names += _VAR.findall(assertion.expected)
    return names


def _parse_lines(numbered_lines: Iterable[tuple[int, str]]) -> list[Check]:
    checks: list[Check] = []
    saved = set(BUILTIN_VARIABLES)
    for line_no, raw in numbered_lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        check = parse_check(line, line_no)
        for name in _used_variables(check):
            if name not in saved:
                raise CheckSyntaxError(
                    f"${name} is used before a check saves it (`.path as ${name}`)", line_no=line_no, line=line
                )
        saved.update(a.save_as for a in check.assertions if a.save_as)
        checks.append(check)
    return checks


def parse_checks(text: str, *, first_line_no: int = 1) -> list[Check]:
    """Parse an acceptance block; blank lines and ``#`` comments are skipped. Variables must be saved before use."""
    return _parse_lines(enumerate(text.splitlines(), start=first_line_no))


_FENCE_OPEN = re.compile(r"^```acceptance[ \t]*$", re.M)


def checks_from_markdown(markdown: str) -> list[Check]:
    """Every check of every fenced ``acceptance`` block of a Markdown document, in document order.

    Several blocks act as one long block: a value saved in an earlier block can be used in a later one.
    """
    numbered: list[tuple[int, str]] = []
    blocks = 0
    for match in _FENCE.finditer(markdown):
        blocks += 1
        first_line_no = markdown.count("\n", 0, match.start(1)) + 1
        numbered.extend(enumerate(match.group(1).splitlines(), start=first_line_no))
    if len(_FENCE_OPEN.findall(markdown)) != blocks:
        raise CheckSyntaxError("an ```acceptance block is not closed with ```")
    return _parse_lines(numbered)


def mock_checks(elves: int | None) -> list[Check]:
    """Acceptance checks of the fixed mock app; the UI exists only when the mock plan has 2 or more elves."""
    text = MOCK_API_CHECKS + (MOCK_UI_CHECKS if (elves or 2) >= 2 else "")
    return parse_checks(text)


# ----------------------------------------------------------------------------- running checks


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: str


Fetch = Callable[[str, str, Optional[bytes], dict[str, str], float], HttpResponse]


def http_fetch(method: str, url: str, body: bytes | None, headers: dict[str, str], timeout: float) -> HttpResponse:
    """One HTTP request without following redirects; HTTP error statuses are returned, not raised."""
    import urllib.error
    import urllib.parse
    import urllib.request  # imported here: it is slow to import and most CLI commands never fetch anything

    if urllib.parse.urlsplit(url).scheme.lower() not in {"http", "https"}:
        raise ValueError(f"refusing non-HTTP(S) URL: {url!r}")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        """Report 3xx responses as they are, so checks can assert a redirect's status and ``Location``."""

        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001 (urllib signature)
            return None

    opener = urllib.request.build_opener(NoRedirect)
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES)
            found = {k.lower(): v for k, v in response.headers.items()}
            return HttpResponse(response.status, found, raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(MAX_RESPONSE_BYTES) if exc.fp is not None else b""
            found = {k.lower(): v for k, v in exc.headers.items()} if exc.headers is not None else {}
            return HttpResponse(exc.code, found, (raw or b"").decode("utf-8", "replace"))
        finally:
            exc.close()


@dataclass
class CheckResult:
    check: Check
    ok: bool
    status: int | None = None
    detail: str = ""
    curl: str = ""
    seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.check.line,
            "ok": self.ok,
            "status": self.status,
            "detail": self.detail,
            "curl": self.curl,
            "seconds": round(self.seconds, 3),
        }


_MISSING = object()
_UNPARSED = object()


def resolve_json_path(document: Any, path: str) -> Any:
    """The value at a jq-style path such as ``.items[0].id``; ``_MISSING`` when there is none."""
    value = document
    for key, index in _PATH_PART.findall(path):
        if key:
            if not isinstance(value, dict) or key not in value:
                return _MISSING
            value = value[key]
        else:
            if not isinstance(value, list):
                return _MISSING
            position = int(index)
            if not -len(value) <= position < len(value):
                return _MISSING
            value = value[position]
    return value


def json_equal(left: Any, right: Any) -> bool:
    """JSON equality: ``true`` never equals ``1``, and ``1`` equals ``1.0``."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    return type(left) is type(right) and left == right


def _show(value: Any) -> str:
    if value is _MISSING:
        return "nothing"
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else text[:77] + "..."


def is_number(value: Any) -> bool:
    """A JSON number: ``int`` or ``float`` but never ``bool``."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _substitute(text: str, variables: dict[str, Any], mode: str) -> str:
    """Replace ``$name`` in a URL path (``url``), a JSON body (``json``), a quoted value (``text``) or a regex."""

    def replace(match: re.Match[str]) -> str:
        if match.group(1) not in variables:
            return match.group(0)
        value = variables[match.group(1)]
        plain = value if isinstance(value, str) else json.dumps(value)
        if mode == "url":
            return urllib.parse.quote(plain, safe="-._~")
        if mode == "json":
            return json.dumps(value)[1:-1] if isinstance(value, str) else plain
        return re.escape(plain) if mode == "regex" else plain

    return _VAR.sub(replace, text)


def to_curl(method: str, url: str, body: str | None) -> str:
    """The same request as a copy-paste ``curl`` command (``-i`` shows the status and headers)."""
    parts = ["curl", "-sS", "-i"]
    if method == "HEAD":
        parts.append("-I")
    elif method != "GET" or body is not None:
        parts += ["-X", method]
    parts.append(shlex.quote(url))
    if body is not None:
        parts += ["-H", shlex.quote("Content-Type: application/json"), "--data-raw", shlex.quote(body)]
    return " ".join(parts)


def _evaluate(assertion: Assertion, response: HttpResponse, document: Any, variables: dict[str, Any]) -> str | None:
    """``None`` when the assertion holds, else why it does not."""
    if assertion.subject in ("json", "html"):
        content_type = response.headers.get("content-type", "")
        wanted = "application/json" if assertion.subject == "json" else "text/html"
        return None if wanted in content_type.lower() else f"Content-Type is {content_type or 'missing'!r}, not {wanted}"
    if assertion.subject == "path":
        actual = resolve_json_path(document, assertion.target)
    elif assertion.subject == "header":
        actual = response.headers.get(assertion.target, _MISSING)
    else:
        actual = response.body
    label = assertion.label()
    if assertion.length:
        if actual is _MISSING or not isinstance(actual, (list, dict, str)):
            return f"{label}: {_show(actual)} has no length"
        actual = len(actual)
    if assertion.save_as:
        if actual is _MISSING or actual is None:
            return f"{label}: nothing to save as ${assertion.save_as}"
        variables[assertion.save_as] = actual
        return None
    if assertion.op is None:
        return f"{label}: missing" if actual is _MISSING or actual is None else None
    expected = assertion.expected
    if assertion.expected_ref:
        if assertion.expected_ref.startswith("$"):
            name = assertion.expected_ref[1:]
            if name not in variables:
                return f"{label}: ${name} was not saved (an earlier check failed)"
            expected = variables[name]
        else:
            expected = resolve_json_path(document, assertion.expected_ref)
            expected = None if expected is _MISSING else expected
    elif isinstance(expected, str):
        expected = _substitute(expected, variables, "regex" if assertion.op == "matches" else "text")
    value = None if actual is _MISSING else actual
    op = assertion.op
    if op in ("==", "!="):
        holds = json_equal(value, expected) == (op == "==")
    elif op in (">=", "<=", ">", "<"):
        if not (is_number(value) and is_number(expected)):
            return f"{label}: expected a number {op} {_show(expected)}, got {_show(actual)}"
        holds = {">=": value >= expected, "<=": value <= expected, ">": value > expected, "<": value < expected}[op]
    elif op == "contains":
        if isinstance(value, str) and isinstance(expected, str):
            holds = expected in value
        elif isinstance(value, list):
            holds = any(json_equal(item, expected) for item in value)
        elif isinstance(value, dict) and isinstance(expected, str):
            holds = expected in value
        else:
            holds = False
    else:  # matches
        subject_text = value if isinstance(value, str) else json.dumps(value)
        holds = isinstance(expected, str) and re.search(expected, subject_text) is not None
    return None if holds else f"{label}: expected {op} {_show(expected)}, got {_show(actual)}"


def run_check(
    base_url: str,
    check: Check,
    variables: dict[str, Any],
    *,
    fetch: Fetch = http_fetch,
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> CheckResult:
    """Run one check against ``base_url``; saved values are added to ``variables``."""
    missing = [name for name in _used_variables(check) if name not in variables]
    if missing:
        return CheckResult(check, ok=False, detail=f"skipped: ${missing[0]} was not saved (an earlier check failed)")
    url = base_url.rstrip("/") + _substitute(check.path, variables, "url")
    body = _substitute(check.body, variables, "json") if check.body is not None else None
    curl = to_curl(check.method, url, body)
    headers = {"Accept": "application/json, text/html;q=0.9, */*;q=0.8", "User-Agent": "elves-bench"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    started = time.monotonic()
    try:
        response = fetch(check.method, url, body.encode("utf-8") if body is not None else None, headers, timeout)
    except Exception as exc:
        return CheckResult(check, ok=False, detail=f"request failed: {type(exc).__name__}: {exc}", curl=curl,
                           seconds=time.monotonic() - started)
    seconds = time.monotonic() - started
    if not check.status_ok(response.status):
        snippet = " ".join(response.body.split())[:120]
        detail = f"expected status {check.status}, got {response.status}" + (f": {snippet}" if snippet else "")
        return CheckResult(check, ok=False, status=response.status, detail=detail, curl=curl, seconds=seconds)
    document: Any = _UNPARSED
    for assertion in check.assertions:
        if document is _UNPARSED and (assertion.subject == "path" or (assertion.expected_ref or "").startswith(".")):
            try:  # parsed when the first assertion needs it, so a wrong Content-Type is reported first
                document = json.loads(response.body)
            except ValueError:
                snippet = " ".join(response.body.split())[:80]
                return CheckResult(check, ok=False, status=response.status, curl=curl, seconds=seconds,
                                   detail=f"the response is not JSON: {snippet!r}")
        problem = _evaluate(assertion, response, document, variables)
        if problem:
            return CheckResult(check, ok=False, status=response.status, detail=problem, curl=curl, seconds=seconds)
    return CheckResult(check, ok=True, status=response.status, curl=curl, seconds=seconds)


def run_checks(
    base_url: str,
    checks: Sequence[Check],
    *,
    fetch: Fetch = http_fetch,
    timeout: float = HTTP_TIMEOUT_SECONDS,
    run_token: str | None = None,
) -> list[CheckResult]:
    """Run checks in order against one server; ``$RUN`` is a fresh token unless ``run_token`` is given."""
    variables: dict[str, Any] = {"RUN": run_token or secrets.token_hex(4)}
    return [run_check(base_url, check, variables, fetch=fetch, timeout=timeout) for check in checks]
