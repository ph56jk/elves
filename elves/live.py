"""Live web dashboard for a running job.

While a job runs, a background thread re-renders the job report into ``jobs/<job>/result/live.html`` on the shared
workshop disk every few seconds. Santa's sandbox mounts that job prefix and serves ``/workshop/result`` with
``python3 -m http.server`` on :data:`DASHBOARD_PORT`, exposed through ``expose_port``, so anyone with the URL can
follow the run in a browser. The page looks like ``report.html`` and reloads itself every few seconds; when the job
ends it is replaced by the final report, which no longer reloads.

Everything here is best effort: a dashboard problem is logged and never fails the job.
"""

from __future__ import annotations

import dataclasses
import html
import logging
import threading
import time
from datetime import datetime
from typing import Any

from .cost import describe_cost, estimate_cost
from .pull import bundle_key, legacy_bundle_key
from .receipts import BundleFacts, inspect_bundle_facts
from .report import ReportData, collect_report_data, render_report_html
from .watch_format import format_elapsed
from .workshop import job_prefix

log = logging.getLogger(__name__)

DASHBOARD_PORT = 8080
REFRESH_SECONDS = 3
WRITE_INTERVAL_SECONDS = 3.0
BUNDLE_RECHECK_SECONDS = 60.0  # how stale the bundle facts may get when no listing tells whether the bundle changed
LIVE_FILE = "live.html"
INDEX_FILE = "index.html"
TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})

LIVE_CSS = """
.live-banner {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem 0.65rem;
  margin: 0 0 1.1rem;
  padding: 0.65rem 0.95rem;
  color: var(--info);
  background: var(--info-bg);
  border: 1px solid var(--line);
  border-radius: var(--radius-small);
  font-size: 0.93rem;
}
.live-banner.final { color: var(--ok); background: var(--ok-bg); }
.live-banner.final.failed { color: var(--bad); background: var(--bad-bg); }
.live-dot {
  width: 0.62rem;
  height: 0.62rem;
  border-radius: 50%;
  background: var(--festive-red);
  animation: live-pulse 1.4s ease-in-out infinite;
}
@keyframes live-pulse { 50% { opacity: 0.25; } }
@media (prefers-reduced-motion: reduce) { .live-dot { animation: none; } }
"""


def result_prefix(job_id: str) -> str:
    return f"{job_prefix(job_id)}/result"


def live_key(job_id: str) -> str:
    return f"{result_prefix(job_id)}/{LIVE_FILE}"


def index_key(job_id: str) -> str:
    return f"{result_prefix(job_id)}/{INDEX_FILE}"


def result_dir_in_sandbox(job_id: str, mount: str = "/workshop") -> str:
    """Where the job's result folder appears inside a sandbox mounting ``jobs/<job_id>`` at ``mount``."""
    return f"{mount.rstrip('/')}/result"


def serve_command(job_id: str, *, port: int = DASHBOARD_PORT, mount: str = "/workshop") -> str:
    """Static file server for the result folder (no shell syntax, so it works with or without a shell)."""
    return f"python3 -m http.server {int(port)} --bind 0.0.0.0 --directory {result_dir_in_sandbox(job_id, mount)}"


def dashboard_url(base_url: str) -> str:
    """The page to open, given the ``https://`` URL of the exposed port."""
    return f"{base_url.rstrip('/')}/{LIVE_FILE}"


def _elapsed_seconds(data: ReportData, now_ms: int) -> float | None:
    meta = data.meta
    if meta is None:
        return None
    if meta.status in TERMINAL_STATUSES or not meta.created_at:
        return meta.duration_seconds
    try:
        started = datetime.fromisoformat(meta.created_at)
    except ValueError:
        return meta.duration_seconds
    return max(0.0, now_ms / 1000 - started.timestamp())


def _banner(data: ReportData, *, final: bool, refresh_seconds: int, now_ms: int) -> str:
    meta = data.meta
    status = (data.summary.get("status") if final else None) or (meta.status if meta else "starting")
    elapsed = _elapsed_seconds(data, now_ms)
    if final and data.summary.get("duration_seconds") is not None:
        elapsed = data.summary["duration_seconds"]
    cost = estimate_cost(meta.sandboxes, now_ms=now_ms) if meta else None
    updated = datetime.fromtimestamp(now_ms / 1000).strftime("%H:%M:%S")
    parts = [f"status <b>{html.escape(status)}</b>"]
    if elapsed is not None:
        parts.append(("finished in " if final else "elapsed ") + html.escape(format_elapsed(elapsed)))
    if cost is not None:
        parts.append("Archil cost " + html.escape(describe_cost(cost)))
    if final:
        classes = "live-banner final" + ("" if status == "done" else " failed")
        lead = "<b>Final report</b>"
        parts.append("this page no longer refreshes")
    else:
        classes = "live-banner"
        lead = '<span class="live-dot" aria-hidden="true"></span><b>LIVE</b>'
        parts.append(f"refreshes every {int(refresh_seconds)} s")
    parts.append(f"updated {updated}")
    return f'<div class="{classes}" role="status">{lead} &middot; ' + " &middot; ".join(parts) + "</div>"


def render_live_html(data: ReportData, *, now_ms: int | None = None, refresh_seconds: int = REFRESH_SECONDS) -> str:
    """The in-progress page: the report as it stands now, reloading itself every ``refresh_seconds``."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    elapsed = _elapsed_seconds(data, now_ms)
    if data.meta is not None and elapsed is not None and data.meta.status not in TERMINAL_STATUSES:
        data = dataclasses.replace(data, meta=data.meta.model_copy(update={"duration_seconds": round(elapsed, 1)}))
    head = f'<meta http-equiv="refresh" content="{int(refresh_seconds)}"><style>{LIVE_CSS}</style>'
    return render_report_html(
        data,
        now_ms=now_ms,
        extra_head=head,
        banner_html=_banner(data, final=False, refresh_seconds=refresh_seconds, now_ms=now_ms),
        title_prefix="Elves live",
    )


def render_final_html(data: ReportData, *, now_ms: int | None = None) -> str:
    """The page shown once the job has ended: the final report, without the reload tag."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    return render_report_html(
        data,
        now_ms=now_ms,
        extra_head=f"<style>{LIVE_CSS}</style>",
        banner_html=_banner(data, final=True, refresh_seconds=0, now_ms=now_ms),
        title_prefix="Elves report",
    )


def render_index_html() -> str:
    """``index.html`` for the bare dashboard URL: sends the browser to ``live.html``."""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0; url={LIVE_FILE}"><title>Elves live dashboard</title></head>'
        f'<body><p><a href="{LIVE_FILE}">Open the live dashboard</a></p></body></html>'
    )


def _bundle_signature(disk: Any, job_id: str) -> tuple[Any, ...] | None:
    """What a listing says about the job's git bundle (key, size, etag, modification time); nothing is downloaded.

    ``()`` when there is no bundle (yet), None when the disk could not be listed.
    """
    try:
        for key in (bundle_key(job_id), legacy_bundle_key(job_id)):  # the keys the inspection reads, in its order
            for obj in disk.list_objects(key).objects:
                if obj.key == key:
                    return tuple(getattr(obj, name, None) for name in ("key", "size", "etag", "last_modified"))
    except Exception:
        return None
    return ()


class LiveDashboard:
    """Keeps ``live.html`` up to date on the shared disk from a daemon thread."""

    def __init__(
        self,
        disk: Any,
        job_id: str,
        *,
        interval: float = WRITE_INTERVAL_SECONDS,
        refresh_seconds: int = REFRESH_SECONDS,
    ) -> None:
        self.disk = disk
        self.job_id = job_id
        self.interval = max(0.01, float(interval))
        self.refresh_seconds = refresh_seconds
        self.writes = 0
        self.errors = 0
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._write_lock = threading.Lock()
        self._final_written = False
        self._thread: threading.Thread | None = None
        self._bundle: tuple[Any, float, BundleFacts] | None = None  # (signature, monotonic time, facts) last inspected

    def bundle_facts(self, *, final: bool = False) -> BundleFacts:
        """Facts from the job's git bundle, which is downloaded and cloned again only when it changed.

        Inspecting the bundle (up to 1 GiB) costs far more than a refresh, so its facts are kept while a listing shows
        the same bundle. When the disk cannot list it, or the last inspection could not read it, the bundle is looked
        at again at most every ``BUNDLE_RECHECK_SECONDS`` and once more for the final page.
        """
        signature = _bundle_signature(self.disk, self.job_id)
        cached = self._bundle
        if cached is not None and (signature is None or signature == cached[0]):
            _, inspected_at, facts = cached
            if signature is not None and (facts.available or signature == ()):
                return facts  # the same bundle as last time, or still none
            if not final and time.monotonic() - inspected_at < BUNDLE_RECHECK_SECONDS:
                return facts
        try:
            facts = BundleFacts(available=False) if signature == () else inspect_bundle_facts(self.disk, self.job_id)
        except Exception:
            facts = BundleFacts(available=False)
        self._bundle = (signature, time.monotonic(), facts)
        return facts

    def write_now(self, *, final: bool = False) -> bool:
        """Render and upload the page once; returns ``False`` (and remembers why) if that failed."""
        try:
            data = collect_report_data(self.disk, self.job_id, bundle_facts=self.bundle_facts(final=final))
            page = render_final_html(data) if final else render_live_html(data, refresh_seconds=self.refresh_seconds)
            # A live write must never land after the final page (the writer thread may still be mid-render).
            acquired = self._write_lock.acquire(timeout=30)
            if not acquired:
                self.errors += 1
                self.last_error = "TimeoutError: live dashboard write lock timed out"
                return False
            try:
                if self._final_written or (not final and self._stop.is_set()):
                    return False
                self.disk.put_object(live_key(self.job_id), page, "text/html; charset=utf-8")
                if final:
                    self._final_written = True
            finally:
                self._write_lock.release()
        except Exception as exc:  # the dashboard is a bonus: never break the run
            self.errors += 1
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.debug("live dashboard write failed: %s", self.last_error)
            return False
        self.writes += 1
        return True

    def start(self) -> None:
        """Write ``index.html`` and the first page, then keep refreshing in the background."""
        self.disk.put_object(index_key(self.job_id), render_index_html(), "text/html; charset=utf-8")
        self.write_now()
        self._thread = threading.Thread(target=self._loop, name=f"elves-live-{self.job_id}", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.write_now()

    def stop(self) -> None:
        """Stop refreshing (the page stays as it was last written)."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            deadline = time.monotonic() + 30.0
            while self._thread.is_alive() and time.monotonic() < deadline:
                try:
                    self._thread.join(timeout=max(0.01, min(0.1, deadline - time.monotonic())))
                except KeyboardInterrupt:
                    pass

    def finish(self) -> bool:
        """Stop refreshing and replace the page with the final report."""
        self.stop()
        return self.write_now(final=True)
