# Elves Video 2.0 Audio & Visual Credits

All audio and visual assets for the Elves **30-second (`30.0 s`) commercial launch film** (landscape 4K/1080p + 9:16 vertical mobile cut + `README` GIF) are **100% original and deterministically generated** inside this repository. Zero external audio downloads, zero Pixabay or stock audio tracks, zero third-party copyrighted samples, and zero YouTube Content ID claims.

---

## Original Soundtrack & Commercial SFX

- **Title:** *Elves Minimal Tech Commercial Score & SFX (F#m9 – Dmaj9 – Aadd9 – E6/9)*
- **Generator:** [`scripts/make_audio.py`](../../scripts/make_audio.py) (pure Python standard library synthesis via `math`, `array`, `wave`, and `random`, followed by `ffmpeg` mastering)
- **License:** **CC0 1.0 Universal (Public Domain Dedication)**
- **Origin & Sample Purity:** Synthesized ab initio from additive sine harmonics, stereo glass-bell 16th-note arpeggios, syncopated sub-bass pulses, pitch-swept 4-on-the-floor sub-kick + filtered clap/hi-hat drums, sidechain-breathing pads, aerodynamic cut whooshes, tactile keystrokes, and UI confirmation chimes — **no** external audio files, **no** third-party samples, and **no** non-CC0 assets.

### Technical Audio Specification

| Parameter | Value |
|---|---|
| Style | Minimal Electronic / Product Launch Commercial |
| Tempo & Grid | `120 BPM` (`0.50 s` / beat · `2.00 s` per 4/4 bar) |
| Harmonic Progression | `F#m9` → `Dmaj9` → `Aadd9` → `E6/9` (`4` bars / `8.0 s` per cycle) |
| Sample Format | Stereo (`2` ch), `44.1 kHz` (`44100 Hz`), 16-bit PCM synthesis |
| Delivery Codec | AAC `192 kbps` (`.m4a`) / 16-bit PCM (`.wav`) |
| Mastering Polish | `highpass=f=35,lowpass=f=11500,aecho=0.8:0.86:45|95:0.16|0.09` |
| Loudness Normalization | Two-pass `ffmpeg` `loudnorm` targeting `-19.0 LUFS` (`TP=-1.5 dBTP`, `LRA=7.0 LU`, linear mode) |
| Full Score Duration | `30.0 s` (`15` bars · `0.45 s` fade-in, `1.80 s` fade-out, synced to 7 commercial cuts) |
| Vertical / Social Cut | `30.0 s` (`15` bars · beat-matched to 7 vertical cuts) |

### Reproduce Soundtrack

```bash
uv run python scripts/make_audio.py --profile full --out out/video/elves-demo-v2-audio.m4a
uv run python scripts/make_audio.py --profile teaser --out out/video/teaser-v2-audio.m4a
```

---

## Visual Design & Trademark Honesty

- **Design System:** Follows [`docs/brand.md`](../brand.md) (*Minimal Tech* obsidian/carbon surfaces `--bg: #090b0d`, `--card: #13181e`, single electric Mint accent `--accent: #34d399`, Codex Sky `--info: #7dd3fc`, tabular numerals, and snappy commercial easing).
- **Typography & Icons:** Rendered exclusively with locally installed open fonts (`Inter` / `Noto Sans` / `JetBrains Mono`) and self-contained inline SVG / HTML5 Canvas geometry.
- **No Third-Party Brand Logos:** Zero Archil, Anthropic, Claude, OpenAI, or Codex brand logos, icons, or trademarked marks appear in any video frame, SVG card, CSS mockup, or thumbnail — all external products and agent brains are identified strictly by plain text labels and consistent typographic badges (`claude` Mint / `codex` Sky / `santa` Slate).
