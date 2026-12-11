#!/usr/bin/env python3
"""Synthesize and master a 30-second Minimal Electronic commercial score for Elves.

Pure Python standard library synthesis (``math``, ``array``, ``wave``, ``random``)
paired with two-pass ``ffmpeg`` ``loudnorm`` mastering targeting ``-19.0 LUFS``.
Includes deterministic beat-synced kick/clap/hat grooves, sidechain-breathing
stereo harmonic pads, sparkling stereo arpeggios, and commercial UI/whoosh SFX.
Zero external audio files, zero third-party samples, CC0 1.0 Public Domain.
"""

from __future__ import annotations

import argparse
import array
from dataclasses import dataclass
import json
import math
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any
import wave

SAMPLE_RATE = 44100
CHANNELS = 2
SAMPLE_WIDTH = 2
BPM = 120.0
BEAT_S = 60.0 / BPM  # 0.50 s per quarter-note beat
BAR_S = 4.0 * BEAT_S  # 2.00 s per 4/4 bar
FULL_DURATION = 30.0  # 15 bars = 0:30 commercial spot
TEASER_DURATION = 30.0  # 15 bars = 0:30 social/vertical cut

POLISH_FILTER = "highpass=f=35,lowpass=f=11500,aecho=0.8:0.86:45|95:0.16|0.09"
LOUDNORM_TARGET = "I=-19.0:TP=-1.5:LRA=7.0"
PAD_XFADE_S = 0.28
PAD_DETUNE_HZ = 0.40


@dataclass(frozen=True)
class ChordSpec:
    name: str
    sub_hz: float
    pad_hz: tuple[float, ...]
    arp_hz: tuple[float, ...]


# 4-bar harmonic cycle (8.0 s at 120 BPM): F#m9 -> Dmaj9 -> Aadd9 -> E6/9
CHORDS: tuple[ChordSpec, ...] = (
    ChordSpec(
        name="F#m9",
        sub_hz=92.50,  # F#2
        pad_hz=(185.00, 220.00, 277.18, 329.63, 415.30),  # F#3, A3, C#4, E4, G#4
        arp_hz=(369.99, 440.00, 554.37, 659.25, 830.61, 659.25, 554.37, 440.00),
    ),
    ChordSpec(
        name="Dmaj9",
        sub_hz=73.42,  # D2
        pad_hz=(146.83, 220.00, 277.18, 329.63, 369.99),  # D3, A3, C#4, E4, F#4
        arp_hz=(369.99, 440.00, 554.37, 659.25, 739.99, 659.25, 554.37, 440.00),
    ),
    ChordSpec(
        name="Aadd9",
        sub_hz=55.00,  # A1
        pad_hz=(164.81, 220.00, 277.18, 329.63, 493.88),  # E3, A3, C#4, E4, B4
        arp_hz=(329.63, 440.00, 493.88, 554.37, 659.25, 554.37, 493.88, 440.00),
    ),
    ChordSpec(
        name="E6/9",
        sub_hz=82.41,  # E2
        pad_hz=(164.81, 207.65, 246.94, 277.18, 369.99),  # E3, G#3, B3, C#4, F#4
        arp_hz=(329.63, 415.30, 493.88, 554.37, 739.99, 554.37, 493.88, 415.30),
    ),
)

# 7-scene aligned 30.0 s commercial timeline: (name, start_s, end_s, pad, sub, arp, perc, arp_density)
FULL_SCENES: tuple[tuple[str, float, float, float, float, float, float, float], ...] = (
    ("hook_fork", 0.0, 4.0, 0.60, 0.58, 0.35, 0.25, 0.50),
    ("mcp_matrix", 4.0, 8.0, 0.82, 0.84, 0.78, 0.76, 0.85),
    ("parallel_elves", 8.0, 14.0, 0.95, 0.94, 0.96, 0.95, 1.00),
    ("merge_scale", 14.0, 18.0, 0.86, 0.84, 0.84, 0.82, 0.90),
    ("live_phone", 18.0, 22.0, 0.90, 0.88, 0.92, 0.88, 1.00),
    ("results_race", 22.0, 26.0, 0.96, 0.95, 0.95, 0.92, 1.00),
    ("end_card", 26.0, 30.0, 0.68, 0.45, 0.20, 0.00, 0.30),
)

# Mirror 30.0 s commercial curve for teaser profile
TEASER_SCENES: tuple[tuple[str, float, float, float, float, float, float, float], ...] = FULL_SCENES


def _fade_durations(duration: float, profile: str) -> tuple[float, float]:
    _ = profile
    if duration >= 10.0:
        return 0.45, min(1.80, duration * 0.45)
    return min(0.60, duration * 0.25), min(1.80, duration * 0.35)


def _fade_envelope(t: float, duration: float, profile: str) -> float:
    if duration <= 0.0 or t <= 0.0 or t >= duration:
        return 0.0
    fade_in, fade_out = _fade_durations(duration, profile)
    gain = 1.0
    if fade_in > 0.0 and t < fade_in:
        u = t / fade_in
        gain *= math.sin(0.5 * math.pi * u) ** 2
    if fade_out > 0.0 and t > duration - fade_out:
        u = max(0.0, (duration - t) / fade_out)
        gain *= math.sin(0.5 * math.pi * u) ** 2
    return gain


def _scene_table(duration: float, profile: str) -> tuple[tuple[str, float, float, float, float, float, float, float], ...]:
    if profile not in ("full", "teaser"):
        raise ValueError(f"Unsupported audio profile: {profile!r}")
    base = TEASER_SCENES if profile == "teaser" else FULL_SCENES
    base_dur = TEASER_DURATION if profile == "teaser" else FULL_DURATION
    if duration >= 10.0:
        scale = duration / base_dur
        return tuple(
            (name, s * scale, e * scale, pad, sub, arp, perc, dens)
            for name, s, e, pad, sub, arp, perc, dens in base
        )
    return base


def _stem_levels(t: float, duration: float, profile: str) -> tuple[float, float, float, float, float]:
    """Return smoothed ``(pad, sub, arp, perc, arp_density)`` levels at time ``t``."""
    scenes = _scene_table(duration, profile)
    if t <= scenes[0][1]:
        _, _, _, pad, sub, arp, perc, dens = scenes[0]
        return pad, sub, arp, perc, dens
    if t >= scenes[-1][2]:
        _, _, _, pad, sub, arp, perc, dens = scenes[-1]
        return pad, sub, arp, perc, dens

    idx = 0
    for i, scene in enumerate(scenes):
        if scene[1] <= t <= scene[2]:
            idx = i
            break

    cur = scenes[idx]
    pad, sub, arp, perc, dens = cur[3], cur[4], cur[5], cur[6], cur[7]
    xfade = 0.20

    # Crossfade smoothly across scene cut boundaries (0.20 s margin on each side)
    if idx > 0 and t < cur[1] + xfade:
        prev = scenes[idx - 1]
        u = 0.5 + (t - cur[1]) / (2.0 * xfade)
        w = math.sin(0.5 * math.pi * max(0.0, min(1.0, u))) ** 2
        return (
            prev[3] * (1.0 - w) + pad * w,
            prev[4] * (1.0 - w) + sub * w,
            prev[5] * (1.0 - w) + arp * w,
            prev[6] * (1.0 - w) + perc * w,
            prev[7] * (1.0 - w) + dens * w,
        )
    if idx + 1 < len(scenes) and t > cur[2] - xfade:
        nxt = scenes[idx + 1]
        u = (t - (cur[2] - xfade)) / (2.0 * xfade)
        w = math.sin(0.5 * math.pi * max(0.0, min(1.0, u))) ** 2
        return (
            pad * (1.0 - w) + nxt[3] * w,
            sub * (1.0 - w) + nxt[4] * w,
            arp * (1.0 - w) + nxt[5] * w,
            perc * (1.0 - w) + nxt[6] * w,
            dens * (1.0 - w) + nxt[7] * w,
        )
    return pad, sub, arp, perc, dens


def section_energy(t: float, duration: float = FULL_DURATION, profile: str = "full") -> float:
    """Return normalized musical energy in ``[0.0, 1.0]`` for time ``t``."""
    if duration <= 0.0 or t <= 0.0 or t >= duration:
        return 0.0
    pad, sub, arp, perc, _ = _stem_levels(t, duration, profile)
    raw = 0.30 * pad + 0.20 * sub + 0.25 * arp + 0.25 * perc
    energy = raw * _fade_envelope(t, duration, profile)
    return max(0.0, min(1.0, energy))


def _render_chord_pad(chord: ChordSpec, n_frames: int, sample_rate: int) -> tuple[list[float], list[float], list[float], list[float]]:
    """Pre-render stereo warm and lush harmonic layers for one chord."""
    warm_l = [0.0] * n_frames
    warm_r = [0.0] * n_frames
    lush_l = [0.0] * n_frames
    lush_r = [0.0] * n_frames

    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / sample_rate
    voices = len(chord.pad_hz)
    norm = 1.0 / (voices * 1.15)

    for v_idx, freq in enumerate(chord.pad_hz):
        pan = 0.5 + 0.16 * (-1.0 if v_idx % 2 == 0 else 1.0)
        voice_wt = 1.0 if v_idx < 3 else 0.85
        gain_l = math.cos(0.5 * math.pi * pan) * norm * voice_wt
        gain_r = math.sin(0.5 * math.pi * pan) * norm * voice_wt

        w_l = two_pi * (freq - PAD_DETUNE_HZ) * inv_sr
        w_r = two_pi * (freq + PAD_DETUNE_HZ) * inv_sr
        cos_l, sin_l = math.cos(w_l), math.sin(w_l)
        cos_r, sin_r = math.cos(w_r), math.sin(w_r)

        phase0 = v_idx * 0.91
        sl, cl = math.sin(phase0), math.cos(phase0)
        sr, cr = math.sin(phase0 + 0.35), math.cos(phase0 + 0.35)

        for i in range(n_frames):
            s2l = 2.0 * sl * cl
            s3l = sl * (3.0 - 4.0 * sl * sl)
            warm_l[i] += (sl + 0.22 * s2l + 0.05 * s3l) * gain_l
            lush_l[i] += (sl + 0.45 * s2l + 0.14 * s3l) * gain_l

            s2r = 2.0 * sr * cr
            s3r = sr * (3.0 - 4.0 * sr * sr)
            warm_r[i] += (sr + 0.22 * s2r + 0.05 * s3r) * gain_r
            lush_r[i] += (sr + 0.45 * s2r + 0.14 * s3r) * gain_r

            sl_next = sl * cos_l + cl * sin_l
            cl = cl * cos_l - sl * sin_l
            sl = sl_next

            sr_next = sr * cos_r + cr * sin_r
            cr = cr * cos_r - sr * sin_r
            sr = sr_next

            if (i & 2047) == 2047:
                mag_l = math.hypot(sl, cl)
                if mag_l > 0.0:
                    sl /= mag_l
                    cl /= mag_l
                mag_r = math.hypot(sr, cr)
                if mag_r > 0.0:
                    sr /= mag_r
                    cr /= mag_r

    return warm_l, warm_r, lush_l, lush_r


def _render_sub_bar(sub_hz: float, bar_frames: int, sample_rate: int) -> list[float]:
    """Render one 4/4 bar of syncopated electronic sub-bass groove at 120 BPM."""
    buf = [0.0] * bar_frames
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / sample_rate

    def make_pulse(dur_s: float, level: float) -> list[float]:
        n = min(bar_frames, int(round(dur_s * sample_rate)))
        p = [0.0] * n
        att_s = 0.015
        tail_n = max(1, int(0.03 * sample_rate))
        for i in range(n):
            t = i * inv_sr
            att = math.sin(0.5 * math.pi * (t / att_s)) ** 2 if t < att_s else 1.0
            rel = math.exp(-max(0.0, t - att_s) / 0.22)
            tail = (n - i) / tail_n if i > n - tail_n else 1.0
            sig = math.sin(two_pi * sub_hz * t) + 0.20 * math.sin(two_pi * 2.0 * sub_hz * t)
            p[i] = sig * att * rel * max(0.0, tail) * level
        return p

    # Beats 1.0, 2.5 (syncopated push), 3.0, 4.0 (0.0s, 0.75s, 1.00s, 1.50s in a 2.0s bar)
    hits = ((0.0, 0.55, 0.90), (0.75, 0.28, 0.62), (1.00, 0.48, 0.78), (1.50, 0.45, 0.70))
    for off_s, dur_s, lvl in hits:
        pulse = make_pulse(dur_s, lvl)
        start = int(round(off_s * sample_rate))
        for k, v in enumerate(pulse):
            if start + k < bar_frames:
                buf[start + k] += v
    return buf


def _render_pluck_note(freq_hz: float, sample_rate: int) -> list[float]:
    """Render a crisp stereo glass-bell pluck note with zero-click onset."""
    dur_s = 0.42
    n_frames = int(round(dur_s * sample_rate))
    buf = [0.0] * n_frames
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / sample_rate
    attack_s = 0.005

    for i in range(n_frames):
        t = i * inv_sr
        att = math.sin(0.5 * math.pi * (t / attack_s)) ** 2 if t < attack_s else 1.0
        tail = min(1.0, (n_frames - i) / (0.025 * sample_rate))
        fund = math.sin(two_pi * freq_hz * t) * math.exp(-t / 0.13)
        harm2 = 0.30 * math.sin(two_pi * 2.0 * freq_hz * t) * math.exp(-t / 0.065)
        shimmer = 0.16 * math.sin(two_pi * (2.0 * freq_hz + 0.55) * t) * math.exp(-t / 0.18)
        buf[i] = (fund + harm2 + shimmer) * att * tail * 0.68
    return buf


def _render_commercial_perc(sample_rate: int) -> tuple[list[float], list[float], list[float], list[float]]:
    """Render punchy sub-kick, commercial clap/snare, closed hat, and open hat."""
    inv_sr = 1.0 / sample_rate
    two_pi = 2.0 * math.pi

    # 1. Punchy 135 Hz -> 46 Hz sub kick (0.19s)
    kick_n = int(round(0.19 * sample_rate))
    kick = [0.0] * kick_n
    phase = 0.0
    for i in range(kick_n):
        t = i * inv_sr
        freq = 46.0 + 89.0 * math.exp(-t / 0.022)
        phase += two_pi * freq * inv_sr
        att = math.sin(0.5 * math.pi * (t / 0.004)) ** 2 if t < 0.004 else 1.0
        tail = min(1.0, (kick_n - i) / (0.02 * sample_rate))
        env = att * tail * math.exp(-t / 0.065)
        kick[i] = math.sin(phase) * env * 0.82

    rng = random.Random(20261211)

    # 2. Silky smoothed commercial clap (2 & 4)
    clap_n = int(round(0.14 * sample_rate))
    clap = [0.0] * clap_n
    lp = 0.0
    x1 = x2 = 0.0
    for i in range(clap_n):
        t = i * inv_sr
        x0 = rng.uniform(-1.0, 1.0)
        hp = 0.30 * (x0 - 2.0 * x1 + x2)
        x2, x1 = x1, x0
        lp = 0.62 * lp + 0.38 * hp  # smooth transient slew safely
        att = math.sin(0.5 * math.pi * (t / 0.005)) ** 2 if t < 0.005 else 1.0
        tail = min(1.0, (clap_n - i) / (0.02 * sample_rate))
        burst = math.exp(-t / 0.036)
        body = 0.25 * math.sin(two_pi * 190.0 * t) * math.exp(-t / 0.024)
        clap[i] = (0.72 * lp * burst + body) * att * tail * 0.56

    # 3. Closed and open silky hats (heavily smoothed so max sample jump stays well below limit)
    def make_hat(dur_s: float, decay_s: float, chime_hz: float, lvl: float) -> list[float]:
        n = int(round(dur_s * sample_rate))
        out = [0.0] * n
        s_lp = 0.0
        px1 = px2 = 0.0
        for i in range(n):
            t = i * inv_sr
            x0 = rng.uniform(-1.0, 1.0)
            hp = 0.25 * (x0 - 2.0 * px1 + px2)
            px2, px1 = px1, x0
            s_lp = 0.72 * s_lp + 0.28 * hp
            att = math.sin(0.5 * math.pi * (t / 0.004)) ** 2 if t < 0.004 else 1.0
            tail = min(1.0, (n - i) / (0.015 * sample_rate))
            chime = 0.22 * math.sin(two_pi * chime_hz * t)
            out[i] = (0.78 * s_lp + chime) * att * tail * math.exp(-t / decay_s) * lvl
        return out

    hat_closed = make_hat(0.055, 0.016, 4800.0, 0.30)
    hat_open = make_hat(0.140, 0.052, 5400.0, 0.34)
    return kick, clap, hat_closed, hat_open


def _render_sfx_palette(sample_rate: int) -> dict[str, list[float]]:
    """Pre-render commercial micro-SFX (keystrokes, whooshes, impact, riser, UI chimes)."""
    inv_sr = 1.0 / sample_rate
    two_pi = 2.0 * math.pi
    rng = random.Random(20261212)

    # 1. Tactile keystroke click (24ms, crisp glassy tap)
    key_n = int(round(0.024 * sample_rate))
    key_tick = [0.0] * key_n
    for i in range(key_n):
        t = i * inv_sr
        att = math.sin(0.5 * math.pi * (t / 0.002)) ** 2 if t < 0.002 else 1.0
        sig = 0.65 * math.sin(two_pi * 1450.0 * t) + 0.35 * math.sin(two_pi * 2900.0 * t)
        key_tick[i] = sig * att * math.exp(-t / 0.006) * 0.22

    # 2. Aerodynamic whoosh transition sweep (0.28s, lowpass smoothed)
    whoosh_n = int(round(0.28 * sample_rate))
    whoosh = [0.0] * whoosh_n
    lp1 = lp2 = 0.0
    for i in range(whoosh_n):
        t = i * inv_sr
        u = i / max(1, whoosh_n - 1)
        x0 = rng.uniform(-1.0, 1.0)
        lp1 = 0.86 * lp1 + 0.14 * x0
        lp2 = 0.86 * lp2 + 0.14 * lp1
        env = math.sin(math.pi * u) ** 2
        air = math.sin(two_pi * (160.0 + 340.0 * u) * t) * 0.18
        whoosh[i] = (lp2 * 1.35 + air) * env * 0.34

    # 3. Sub drop impact (0.36s, pitch 98 Hz -> 38 Hz)
    imp_n = int(round(0.36 * sample_rate))
    impact = [0.0] * imp_n
    phase = 0.0
    for i in range(imp_n):
        t = i * inv_sr
        freq = 38.0 + 60.0 * math.exp(-t / 0.045)
        phase += two_pi * freq * inv_sr
        att = math.sin(0.5 * math.pi * (t / 0.006)) ** 2 if t < 0.006 else 1.0
        tail = min(1.0, (imp_n - i) / (0.04 * sample_rate))
        impact[i] = math.sin(phase) * att * tail * math.exp(-t / 0.12) * 0.56

    # 4. Short shimmer riser (0.75s)
    riser_n = int(round(0.75 * sample_rate))
    riser = [0.0] * riser_n
    lp_r = 0.0
    phase_r = 0.0
    for i in range(riser_n):
        t = i * inv_sr
        u = i / max(1, riser_n - 1)
        x0 = rng.uniform(-1.0, 1.0)
        lp_r = 0.84 * lp_r + 0.16 * x0
        phase_r += two_pi * (220.0 + 440.0 * u * u) * inv_sr
        env = math.sin(0.5 * math.pi * u) ** 2 * (1.0 - max(0.0, (u - 0.92) / 0.08))
        riser[i] = (lp_r * 0.65 + 0.35 * math.sin(phase_r)) * max(0.0, env) * 0.24

    # 5. Harmonic UI confirmation chime (0.36s, two clean bell tones F#5 -> C#6)
    chime_n = int(round(0.36 * sample_rate))
    chime = [0.0] * chime_n
    delay_i = int(round(0.075 * sample_rate))
    for i in range(chime_n):
        t = i * inv_sr
        a1 = math.sin(0.5 * math.pi * (t / 0.005)) ** 2 if t < 0.005 else 1.0
        tail = min(1.0, (chime_n - i) / (0.03 * sample_rate))
        n1 = math.sin(two_pi * 739.99 * t) * math.exp(-t / 0.11) * a1
        n2 = 0.0
        if i >= delay_i:
            t2 = (i - delay_i) * inv_sr
            a2 = math.sin(0.5 * math.pi * (t2 / 0.005)) ** 2 if t2 < 0.005 else 1.0
            n2 = math.sin(two_pi * 1108.73 * t2) * math.exp(-t2 / 0.14) * a2
        chime[i] = (n1 * 0.72 + n2 * 0.85) * tail * 0.26

    return {
        "key": key_tick,
        "whoosh": whoosh,
        "impact": impact,
        "riser": riser,
        "chime": chime,
    }


def _add_mono_to_stereo(
    left: list[float],
    right: list[float],
    start: int,
    grain: list[float],
    gain_l: float,
    gain_r: float,
) -> None:
    total = len(left)
    end = min(total, start + len(grain))
    if start >= total or end <= 0:
        return
    g_start = 0 if start >= 0 else -start
    idx0 = max(0, start)
    for k in range(idx0, end):
        val = grain[g_start + (k - idx0)]
        left[k] += val * gain_l
        right[k] += val * gain_r


def synthesize_ambient_pcm(
    duration: float = FULL_DURATION,
    profile: str = "full",
    *,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """Synthesize stereo 16-bit signed PCM for the 30s Elves commercial score."""
    if duration <= 0.0:
        return b""
    total_frames = int(round(duration * sample_rate))
    if total_frames <= 0:
        return b""

    bar_frames = int(round(BAR_S * sample_rate))
    xfade_frames = min(bar_frames // 3, int(round(PAD_XFADE_S * sample_rate)))
    pad_render_frames = bar_frames + xfade_frames

    left = [0.0] * total_frames
    right = [0.0] * total_frames

    n_bars = max(1, math.ceil(total_frames / bar_frames))
    needed_chords = {bar_idx % len(CHORDS) for bar_idx in range(n_bars)}
    pad_cache = {
        idx: _render_chord_pad(CHORDS[idx], pad_render_frames, sample_rate)
        for idx in sorted(needed_chords)
    }
    sub_cache = {
        idx: _render_sub_bar(CHORDS[idx].sub_hz, bar_frames, sample_rate)
        for idx in sorted(needed_chords)
    }
    kick, clap, hat_closed, hat_open = _render_commercial_perc(sample_rate)
    pluck_cache: dict[float, list[float]] = {}

    inv_sr = 1.0 / sample_rate
    two_pi = 2.0 * math.pi
    sixteenth_s = BEAT_S * 0.25  # 0.125 s at 120 BPM

    for bar_idx in range(n_bars):
        chord_idx = bar_idx % len(CHORDS)
        chord = CHORDS[chord_idx]
        bar_start = bar_idx * bar_frames
        bar_end = min(total_frames, bar_start + bar_frames)
        if bar_start >= total_frames:
            break

        warm_l, warm_r, lush_l, lush_r = pad_cache[chord_idx]
        sub_buf = sub_cache[chord_idx]

        # Pad (with beat-synced sidechain breathing) + sub-bass groove
        pad_tail_end = min(total_frames, bar_start + pad_render_frames)
        pad_lv = sub_lv = perc_lv = lfo = 0.0
        for i in range(bar_start, pad_tail_end):
            local = i - bar_start
            t = i * inv_sr
            if (local & 127) == 0 or i == bar_start:
                pad_lv, sub_lv, _, perc_lv, _ = _stem_levels(t, duration, profile)
                lfo = 0.5 - 0.5 * math.cos(two_pi * 0.12 * t)
                beat_pos = (t % BEAT_S) / BEAT_S
                duck = 1.0 - (0.34 * perc_lv * math.exp(-beat_pos / 0.28))

            win = 1.0
            if local < xfade_frames:
                win = math.sin(0.5 * math.pi * (local / xfade_frames))
            elif local >= bar_frames and xfade_frames > 0:
                u = min(1.0, (local - bar_frames) / xfade_frames)
                win = math.cos(0.5 * math.pi * u)

            pl = warm_l[local] * (1.0 - lfo) + lush_l[local] * lfo
            pr = warm_r[local] * (1.0 - lfo) + lush_r[local] * lfo
            p_gain = 0.50 * pad_lv * win * duck
            left[i] += pl * p_gain
            right[i] += pr * p_gain

            if i < bar_end:
                s_val = sub_buf[local] * 0.30 * sub_lv
                left[i] += s_val
                right[i] += s_val

        # 16th-note arpeggiator + 4-on-the-floor kick / clap / hi-hat groove
        for step16 in range(16):
            step_t = (bar_idx * BAR_S) + step16 * sixteenth_s
            if step_t >= duration:
                break
            _, _, arp_lv, perc_lv, arp_dens = _stem_levels(step_t, duration, profile)

            # Ping-pong stereo glass-bell arpeggiator
            if arp_lv > 0.01:
                play_arp = (
                    (step16 % 2 == 0 and (arp_dens >= 0.65 or step16 in (0, 4, 8, 12)))
                    or (arp_dens >= 0.90 and step16 in (3, 7, 11, 15))
                )
                if play_arp:
                    note_hz = chord.arp_hz[(step16 // 2) % len(chord.arp_hz)]
                    if step16 % 2 == 1:
                        note_hz *= 2.0 if step16 in (7, 15) else 1.0
                    if note_hz not in pluck_cache:
                        pluck_cache[note_hz] = _render_pluck_note(note_hz, sample_rate)
                    pan = 0.26 if (step16 % 4 < 2) else 0.74
                    accent = 1.0 if step16 % 4 == 0 else (0.72 if step16 % 2 == 0 else 0.48)
                    g = 0.22 * arp_lv * accent
                    _add_mono_to_stereo(
                        left,
                        right,
                        int(round(step_t * sample_rate)),
                        pluck_cache[note_hz],
                        g * math.cos(0.5 * math.pi * pan),
                        g * math.sin(0.5 * math.pi * pan),
                    )

            # Modern commercial drums (at 120 BPM)
            if perc_lv > 0.02:
                frame = int(round(step_t * sample_rate))
                # Sub-kick on all 4 quarter beats when perc >= 0.65, else 1 & 3
                if step16 in (0, 8) or (perc_lv >= 0.65 and step16 in (4, 12)):
                    kg = 0.28 * perc_lv * (1.0 if step16 in (0, 8) else 0.85)
                    _add_mono_to_stereo(left, right, frame, kick, kg, kg)
                # Commercial clap on beats 2 and 4
                if perc_lv >= 0.40 and step16 in (4, 12):
                    cg = 0.24 * perc_lv
                    _add_mono_to_stereo(left, right, frame, clap, cg * 0.75, cg * 0.66)
                # Hi-hat offbeats & crisp 16th ghost groove
                if step16 % 4 == 2:
                    hg = 0.20 * perc_lv
                    pan_h = 0.38 if step16 < 8 else 0.62
                    _add_mono_to_stereo(
                        left,
                        right,
                        frame,
                        hat_open,
                        hg * math.cos(0.5 * math.pi * pan_h),
                        hg * math.sin(0.5 * math.pi * pan_h),
                    )
                elif step16 % 2 == 1 and perc_lv >= 0.60:
                    hg = 0.11 * perc_lv
                    pan_h = 0.62 if (step16 % 4 == 1) else 0.38
                    _add_mono_to_stereo(
                        left,
                        right,
                        frame,
                        hat_closed,
                        hg * math.cos(0.5 * math.pi * pan_h),
                        hg * math.sin(0.5 * math.pi * pan_h),
                    )

    # Baked commercial SFX accents (typing clicks, risers, whooshes, chimes) for full spot renders
    if duration >= 20.0:
        sfx = _render_sfx_palette(sample_rate)
        t_scale = duration / FULL_DURATION
        # CLI keystrokes during opening command typing
        for k_idx in range(12):
            kt = (0.22 + k_idx * 0.115) * t_scale
            pan_k = 0.42 + (k_idx % 3) * 0.08
            _add_mono_to_stereo(left, right, int(round(kt * sample_rate)), sfx["key"], 0.35 * (1.0 - pan_k), 0.35 * pan_k)
        # Risers + Fork/Beat impacts
        _add_mono_to_stereo(left, right, int(round(1.15 * t_scale * sample_rate)), sfx["riser"], 0.28, 0.28)
        _add_mono_to_stereo(left, right, int(round(1.85 * t_scale * sample_rate)), sfx["impact"], 0.26, 0.26)
        _add_mono_to_stereo(left, right, int(round(3.25 * t_scale * sample_rate)), sfx["riser"], 0.34, 0.34)
        _add_mono_to_stereo(left, right, int(round(4.00 * t_scale * sample_rate)), sfx["impact"], 0.36, 0.36)
        # Soft aerodynamic whooshes centered on scene transitions
        for cut_s in (4.0, 8.0, 14.0, 18.0, 22.0, 26.0):
            ws = max(0.0, cut_s * t_scale - 0.14)
            _add_mono_to_stereo(left, right, int(round(ws * sample_rate)), sfx["whoosh"], 0.30, 0.34)
        # UI confirmation chimes at milestone reveals
        for chime_s in (2.05, 12.6, 16.4, 20.3, 24.2):
            _add_mono_to_stereo(left, right, int(round(chime_s * t_scale * sample_rate)), sfx["chime"], 0.34, 0.44)

    # Smooth fade-in / fade-out and headroom-safe soft saturation
    pcm_samples = array.array("h", [0]) * (total_frames * CHANNELS)
    scale_16 = 29500.0
    fade_in, fade_out = _fade_durations(duration, profile)
    fade_in_n = int(round(fade_in * sample_rate))
    fade_out_n = int(round(fade_out * sample_rate))
    fade_out_start = max(0, total_frames - fade_out_n)

    for i in range(total_frames):
        env = 1.0
        if i < fade_in_n and fade_in_n > 0:
            env *= math.sin(0.5 * math.pi * (i / fade_in_n)) ** 2
        if i >= fade_out_start and fade_out_n > 0:
            u = max(0.0, (total_frames - 1 - i) / fade_out_n)
            env *= math.sin(0.5 * math.pi * u) ** 2

        l_val = math.tanh(left[i] * 0.92) * env * scale_16
        r_val = math.tanh(right[i] * 0.92) * env * scale_16
        li = max(-32767, min(32767, int(round(l_val))))
        ri = max(-32767, min(32767, int(round(r_val))))
        base = i * 2
        pcm_samples[base] = li
        pcm_samples[base + 1] = ri

    if sys.byteorder != "little":
        pcm_samples.byteswap()
    return pcm_samples.tobytes()


def write_wav(
    path: Path,
    pcm: bytes,
    *,
    sample_rate: int = SAMPLE_RATE,
    channels: int = CHANNELS,
) -> Path:
    """Write interleaved 16-bit signed PCM bytes to a standard RIFF WAVE file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return path


def build_measure_cmd(input_wav: Path | str) -> list[str]:
    """Build pass-1 ``ffmpeg`` command to measure ``loudnorm`` stats without writing audio."""
    return [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-i",
        str(Path(input_wav)),
        "-af",
        f"{POLISH_FILTER},loudnorm={LOUDNORM_TARGET}:print_format=json",
        "-f",
        "null",
        "-",
    ]


def build_master_cmd(
    input_wav: Path | str,
    out_path: Path | str,
    *,
    stats: dict[str, Any] | None = None,
    bitrate: str = "192k",
) -> list[str]:
    """Build ``ffmpeg`` mastering command (two-pass linear ``loudnorm`` when ``stats`` is given)."""
    input_wav = Path(input_wav)
    out_path = Path(out_path)
    if stats:
        loudnorm = (
            f"loudnorm={LOUDNORM_TARGET}"
            f":measured_I={stats['input_i']}"
            f":measured_TP={stats['input_tp']}"
            f":measured_LRA={stats['input_lra']}"
            f":measured_thresh={stats['input_thresh']}"
            f":offset={stats['target_offset']}"
            ":linear=true:print_format=json"
        )
    else:
        loudnorm = f"loudnorm={LOUDNORM_TARGET}:print_format=json"

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-i",
        str(input_wav),
        "-af",
        f"{POLISH_FILTER},{loudnorm}",
        "-ar",
        str(SAMPLE_RATE),
        "-ac",
        str(CHANNELS),
    ]
    if out_path.suffix.lower() == ".wav":
        cmd.extend(["-c:a", "pcm_s16le", str(out_path)])
    else:
        cmd.extend(["-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart", str(out_path)])
    return cmd


def _parse_loudnorm_json(stderr_text: str) -> dict[str, Any]:
    matches = re.findall(r"\{\s*\"input_i\"\s*:.*?\}", stderr_text, flags=re.S)
    if not matches:
        tail = stderr_text[-800:]
        raise RuntimeError(f"Could not find loudnorm JSON block in ffmpeg stderr:\n{tail}")
    return json.loads(matches[-1])


def _run_ffmpeg(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-1200:]
        raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {' '.join(cmd)}\n{tail}")
    return proc.stderr or ""


def render_soundtrack(
    out_path: Path | None,
    *,
    duration: float | None = None,
    profile: str = "full",
    measure_only: bool = False,
    json_stats_path: Path | None = None,
    bitrate: str = "192k",
) -> dict[str, Any]:
    """Synthesize PCM and run two-pass ``ffmpeg`` ``loudnorm`` mastering."""
    if shutil.which("ffmpeg") is None:
        raise RuntimeError("Required tool not found on PATH: ffmpeg")
    resolved_duration = duration if duration is not None else (
        TEASER_DURATION if profile == "teaser" else FULL_DURATION
    )
    pcm = synthesize_ambient_pcm(duration=resolved_duration, profile=profile)

    with tempfile.TemporaryDirectory(prefix="elves-audio-") as tmp:
        raw_wav = write_wav(Path(tmp) / "raw.wav", pcm)
        pass1_stderr = _run_ffmpeg(build_measure_cmd(raw_wav))
        stats = _parse_loudnorm_json(pass1_stderr)

        result: dict[str, Any] = {
            "profile": profile,
            "duration": resolved_duration,
            "sample_rate": SAMPLE_RATE,
            "channels": CHANNELS,
            "bpm": BPM,
            "input_i": stats["input_i"],
            "input_tp": stats["input_tp"],
            "input_lra": stats["input_lra"],
            "input_thresh": stats["input_thresh"],
            "target_offset": stats["target_offset"],
        }

        if not measure_only:
            if out_path is None:
                raise ValueError("out_path is required unless measure_only=True")
            out_path = Path(out_path)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pass2_stderr = _run_ffmpeg(
                build_master_cmd(raw_wav, out_path, stats=stats, bitrate=bitrate)
            )
            pass2_stats = _parse_loudnorm_json(pass2_stderr)
            result["out_path"] = str(out_path)
            result["output_i"] = pass2_stats.get("output_i")
            result["output_tp"] = pass2_stats.get("output_tp")
            result["output_lra"] = pass2_stats.get("output_lra")
            result["normalization_type"] = pass2_stats.get("normalization_type")

    if json_stats_path is not None:
        json_stats_path = Path(json_stats_path)
        json_stats_path.parent.mkdir(parents=True, exist_ok=True)
        json_stats_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Synthesize & master an original 120 BPM commercial electronic score for Elves."
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Target duration in seconds (default: 30.0).",
    )
    parser.add_argument(
        "--profile",
        choices=("full", "teaser"),
        default="full",
        help="Arrangement energy profile: full (7-scene 0:30) or teaser (0:30 social cut).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("out/video/soundtrack.m4a"),
        help="Output audio path (.m4a AAC 192k or .wav).",
    )
    parser.add_argument(
        "--measure-only",
        action="store_true",
        help="Run synthesis and pass-1 loudnorm measurement without encoding the final output file.",
    )
    parser.add_argument(
        "--json-stats",
        type=Path,
        default=None,
        help="Optional path to save measured loudnorm JSON stats.",
    )
    args = parser.parse_args(argv)

    result = render_soundtrack(
        None if args.measure_only else args.out,
        duration=args.duration,
        profile=args.profile,
        measure_only=args.measure_only,
        json_stats_path=args.json_stats,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
