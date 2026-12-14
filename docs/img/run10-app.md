# How `run10-app.png` was made

A screenshot of the real North Pole workshop dashboard — the exact code the elves wrote in
live Run #10 (`20261210-1622Z-north-pole-workshop-dashboard`, claude ×3 + codex ×3 on Archil,
2026-12-10) — serving locally, captured 2026-12-14. No live run, no Archil key: the code comes
from the git bundle recorded inside the bundled demo snapshot, so the bytes are provably the
ones the elves pushed.

Steps (Linux, bash; podman or docker for the throwaway container):

```bash
# 1. Import the code the elves wrote from the recorded bundle (nothing executes).
uv run elves demo --pull /tmp/run10-app

# 2. Serve it in a throwaway Node container (the app has no dependencies;
#    `npm start` runs `node server.js`, which listens on port 3000).
podman run --rm -d --name run10-app -v /tmp/run10-app:/app:ro -w /app -p 3000:3000 \
    docker.io/library/node:22-alpine npm start

# 3. Screenshot the live page at 1280 px wide with headless Chrome.
google-chrome-stable --headless=new --no-sandbox --disable-gpu --hide-scrollbars \
    --window-size=1280,1500 --virtual-time-budget=6000 \
    --screenshot=docs/img/run10-app.png http://127.0.0.1:3000/

# 4. Stop the container (it is throwaway; the pulled copy in /tmp can go too).
podman stop run10-app
```

Notes:

- The window is 1280 × 1500 px: wide enough for the three-column layout, tall enough to show
  the hero, the four stat cards and real data in every queue state (queued, building, wrapped,
  loaded). The page continues below the fold (sleigh plan, forms); the crop is the natural
  viewport, not a full-page capture (the full page is taller than 2400 px).
- The data is the app's seed data (`src/seed.js` in the pulled code), rendered by the elves'
  own server and UI unmodified.
- Chrome flags: `--virtual-time-budget` lets the UI's initial `fetch` calls complete before
  the capture; `--hide-scrollbars` keeps the shot clean.
- Verification before capture: `curl http://127.0.0.1:3000/api/health` answered
  `{"status":"ok"}` from inside the container.
- `run10-app-top.png`, shown in the README and on the site, is the top 590 px of this screenshot (the nav bar,
  the hero and the four stat cards), cropped with Pillow: `Image.open("run10-app.png").crop((0, 0, 1280, 590))`.
