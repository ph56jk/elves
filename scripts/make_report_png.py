"""Regenerate docs/img/report.png: the top of the HTML report that `elves demo` writes for real Run #10.

Offline: plays the recording bundled in elves/demo_data through `elves demo` (no replay, no browser), then
screenshots the first --height pixels of the report it wrote at 1400 px wide with headless Chrome (or Edge).

    uv run --python 3.13 python scripts/make_report_png.py [--height 2200] [--chrome PATH]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from rich.console import Console

import elves.snapshot as snapshot_mod
from elves.demo import run_demo

ROOT = Path(__file__).resolve().parents[1]
JOB = "20261210-1622Z-north-pole-workshop-dashboard"
WIDTH = 1400
BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "google-chrome",
    "chromium",
)


def write_demo_report(folder: Path) -> Path:
    """The report `elves demo` writes for the bundled Run #10, byte for byte."""
    path = next((p for p in snapshot_mod.bundled_snapshots() if p.name.startswith(JOB)), None)
    if path is None:
        raise SystemExit(f"{JOB} is not bundled")
    report = folder / "elves-demo-report.html"
    with open(os.devnull, "w", encoding="utf-8") as sink:
        run_demo(
            snapshot_mod.load_snapshot(path),
            console=Console(file=sink, width=120),
            replay=False,
            report_path=report,
            open_browser=False,
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--height", type=int, default=1885,
                        help="pixels of the report to keep (default 1885: down to the end of the Timeline)")
    parser.add_argument("--chrome", help="path to Chrome, Chromium or Edge")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "img" / "report.png")
    args = parser.parse_args()
    browser = args.chrome or next((b for b in BROWSERS if Path(b).exists() or shutil.which(b)), None)
    if browser is None:
        raise SystemExit("no Chrome, Chromium or Edge found; pass --chrome PATH")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:  # Chrome may still hold its profile
        report = write_demo_report(Path(tmp))
        subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
             f"--user-data-dir={Path(tmp) / 'profile'}", f"--window-size={WIDTH},{args.height}",
             f"--screenshot={args.out.resolve()}", report.as_uri()],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    print(f"wrote {args.out} ({WIDTH}x{args.height}, the `elves demo` report of {JOB})")


if __name__ == "__main__":
    sys.exit(main())
