"""Regenerate docs/img/watch.png: one frame of `elves demo`, the replay of real Run #10, as a 120-column terminal.

Offline: reads the recording bundled in elves/demo_data, renders today's watch view with Rich, exports it as SVG
and rasterizes that with headless Chrome (or Edge).

    uv run --python 3.13 python scripts/make_watch_png.py [--at 300] [--chrome PATH]
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import timezone
from pathlib import Path

from rich.console import Console

import elves.snapshot as snapshot_mod
from elves import watch
from elves.demo import auto_speed

ROOT = Path(__file__).resolve().parents[1]
JOB = "20261210-1622Z-north-pole-workshop-dashboard"
BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "google-chrome",
    "chromium",
)


def frame_svg(at_s: int, width: int = 120) -> str:
    for path in snapshot_mod.bundled_snapshots():
        snap = snapshot_mod.load_snapshot(path)
        if snap.job_id == JOB:
            data = watch.load_replay_data(snap.disk(), snap.job_id)
            break
    else:
        raise SystemExit(f"{JOB} is not bundled")
    start, end = watch.replay_time_bounds(data)
    speed = auto_speed((end - start) / 1000)  # what `elves demo` plays it at (30.7x for Run #10)
    with open(os.devnull, "w", encoding="utf-8") as sink:
        console = Console(record=True, width=width, force_terminal=True, color_system="truecolor", file=sink)
        snapshot = watch.snapshot_at(data, start + at_s * 1000, speed=speed)
        console.print(watch.render_watch_view(snapshot, live=True, tz=timezone.utc))
    return console.export_svg(title="elves demo · replay of real Run #10")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--at", type=int, default=300, help="seconds into the recorded run (default 300)")
    parser.add_argument("--chrome", help="path to Chrome, Chromium or Edge")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "img" / "watch.png")
    args = parser.parse_args()
    browser = args.chrome or next((b for b in BROWSERS if Path(b).exists() or shutil.which(b)), None)
    if browser is None:
        raise SystemExit("no Chrome, Chromium or Edge found; pass --chrome PATH")
    svg = frame_svg(args.at)
    width, height = (round(float(n)) for n in re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "watch.html"
        (Path(tmp) / "watch.svg").write_text(svg, encoding="utf-8")
        page.write_text(
            '<!DOCTYPE html><html><head><meta charset="utf-8"><style>html,body{margin:0;background:#0b1220}'
            f'img{{display:block;width:{width}px;height:{height}px}}</style></head>'
            '<body><img src="watch.svg"></body></html>',
            encoding="utf-8",
        )
        subprocess.run(
            [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
             f"--window-size={width},{height}", f"--screenshot={args.out}", page.as_uri()],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    print(f"wrote {args.out} ({width}x{height}, +{args.at} s into {JOB})")


if __name__ == "__main__":
    sys.exit(main())
