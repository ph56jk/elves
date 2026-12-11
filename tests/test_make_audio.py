"""Offline unit tests for ``scripts/make_audio.py`` (synthesis, energy envelope, ffmpeg mastering, CLI)."""

from __future__ import annotations

import array
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
from typing import Any
import wave

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_make_audio() -> Any:
    spec = importlib.util.spec_from_file_location("elves_make_audio", ROOT / "scripts" / "make_audio.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["elves_make_audio"] = module
    spec.loader.exec_module(module)
    return module


ma = _load_make_audio()


def _unpack_stereo_i16(pcm: bytes) -> tuple[list[int], list[int]]:
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return list(samples[0::2]), list(samples[1::2])


def _rms(values: list[int] | list[float]) -> float:
    return math.sqrt(sum(v * v for v in values) / len(values))


def test_synthesize_ambient_pcm_length_rms_no_clip_fades_and_stereo() -> None:
    duration = 2.4
    pcm = ma.synthesize_ambient_pcm(duration=duration, profile="full")

    expected_bytes = int(round(2 * 2 * 44100 * duration))
    assert len(pcm) == expected_bytes

    left, right = _unpack_stereo_i16(pcm)
    assert len(left) == len(right) == int(round(44100 * duration))

    # Non-zero RMS and headroom below clipping
    rms_l = _rms(left)
    rms_r = _rms(right)
    assert rms_l > 500.0 and rms_r > 500.0
    max_abs = max(max(abs(x) for x in left), max(abs(x) for x in right))
    assert 1000 <= max_abs < 32767

    # Smooth onset and fade-out (no click at boundaries)
    assert abs(left[0]) <= 2 and abs(right[0]) <= 2
    edge_frames = int(0.02 * 44100)
    mid_start = int(0.8 * 44100)
    mid_end = int(1.6 * 44100)
    mid_rms = _rms(left[mid_start:mid_end])
    assert _rms(left[:edge_frames]) < 0.15 * mid_rms
    assert _rms(left[-edge_frames:]) < 0.15 * mid_rms
    assert max(abs(left[i] - left[i - 1]) for i in range(1, len(left))) < 2000

    # Stereo separation via +-0.35 Hz detune and voice panning
    diff = [a - b for a, b in zip(left, right)]
    assert _rms(diff) > 100.0


def test_section_energy_envelope_full_and_teaser() -> None:
    assert ma.section_energy(0.0, 30.0, "full") == 0.0
    assert ma.section_energy(30.0, 30.0, "full") == 0.0
    assert ma.section_energy(-1.0, 30.0, "full") == 0.0

    for step in range(0, 31):
        val = ma.section_energy(float(step), 30.0, "full")
        assert 0.0 <= val <= 1.0

    # Active build scenes exceed Hook opening and End Card resolve
    hook_energy = ma.section_energy(2.0, 30.0, "full")
    parallel_energy = ma.section_energy(11.0, 30.0, "full")
    live_energy = ma.section_energy(20.0, 30.0, "full")
    bench_energy = ma.section_energy(24.0, 30.0, "full")
    end_card_energy = ma.section_energy(28.0, 30.0, "full")

    assert parallel_energy > hook_energy
    assert parallel_energy > end_card_energy
    assert live_energy > end_card_energy
    assert bench_energy > hook_energy
    assert bench_energy > end_card_energy

    # Teaser 30s envelope mirrors the commercial energy arc
    assert ma.section_energy(0.0, 30.0, "teaser") == 0.0
    assert ma.section_energy(30.0, 30.0, "teaser") == 0.0
    assert ma.section_energy(11.0, 30.0, "teaser") > ma.section_energy(2.0, 30.0, "teaser")
    assert ma.section_energy(24.0, 30.0, "teaser") > ma.section_energy(28.0, 30.0, "teaser")

    with pytest.raises(ValueError, match="Unsupported audio profile"):
        ma.section_energy(1.0, 10.0, "invalid")


def test_write_wav_round_trip(tmp_path: Path) -> None:
    pcm = ma.synthesize_ambient_pcm(duration=2.4, profile="full")
    wav_path = ma.write_wav(tmp_path / "nested" / "clip.wav", pcm)
    assert wav_path.is_file()

    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getnchannels() == 2
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 44100
        assert wf.getnframes() == 105840
        assert wf.readframes(105840) == pcm


def test_build_measure_and_master_cmds(tmp_path: Path) -> None:
    in_wav = tmp_path / "raw.wav"
    out_m4a = tmp_path / "out.m4a"
    out_wav = tmp_path / "out.wav"

    measure_cmd = ma.build_measure_cmd(in_wav)
    assert measure_cmd[0] == "ffmpeg"
    assert "-f" in measure_cmd and "null" in measure_cmd
    af_measure = measure_cmd[measure_cmd.index("-af") + 1]
    assert ma.POLISH_FILTER in af_measure
    assert "loudnorm=I=-19.0:TP=-1.5:LRA=7.0:print_format=json" in af_measure

    stats = {
        "input_i": "-22.64",
        "input_tp": "-10.35",
        "input_lra": "4.60",
        "input_thresh": "-32.73",
        "target_offset": "-0.69",
    }
    m4a_cmd = ma.build_master_cmd(in_wav, out_m4a, stats=stats)
    assert "-c:a" in m4a_cmd and "aac" in m4a_cmd and "192k" in m4a_cmd
    assert m4a_cmd[-1] == str(out_m4a)
    af_m4a = m4a_cmd[m4a_cmd.index("-af") + 1]
    assert "measured_I=-22.64" in af_m4a
    assert "measured_TP=-10.35" in af_m4a
    assert "measured_LRA=4.60" in af_m4a
    assert "measured_thresh=-32.73" in af_m4a
    assert "offset=-0.69" in af_m4a
    assert "linear=true" in af_m4a

    wav_cmd = ma.build_master_cmd(in_wav, out_wav)
    assert "pcm_s16le" in wav_cmd
    assert wav_cmd[-1] == str(out_wav)


def test_cli_help_and_render_soundtrack_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        ma.main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for flag in ("--duration", "--profile", "--out", "--measure-only", "--json-stats"):
        assert flag in help_text

    # Missing ffmpeg fails explicitly
    monkeypatch.setattr(ma.shutil, "which", lambda tool: None)
    with pytest.raises(RuntimeError, match="Required tool not found on PATH: ffmpeg"):
        ma.render_soundtrack(tmp_path / "fail.m4a", duration=2.4)

    calls: list[list[str]] = []
    pass1_json = {
        "input_i": "-22.64",
        "input_tp": "-10.35",
        "input_lra": "4.60",
        "input_thresh": "-32.73",
        "target_offset": "-0.69",
    }
    pass2_json = {
        **pass1_json,
        "output_i": "-18.95",
        "output_tp": "-6.72",
        "output_lra": "4.30",
        "normalization_type": "linear",
    }

    def fake_subprocess_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "-f" in cmd and "null" in cmd:
            stderr = "[Parsed_loudnorm_3 @ 0x1] \n" + json.dumps(pass1_json, indent=2)
        else:
            Path(cmd[-1]).write_bytes(b"FAKE-M4A")
            stderr = "[Parsed_loudnorm_3 @ 0x1] \n" + json.dumps(pass2_json, indent=2)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=stderr)

    monkeypatch.setattr(ma.shutil, "which", lambda tool: f"/usr/bin/{tool}")
    monkeypatch.setattr(ma.subprocess, "run", fake_subprocess_run)

    # 1. --measure-only runs pass 1 only and saves stats
    stats_path = tmp_path / "stats.json"
    exit_code = ma.main(["--duration", "1.2", "--measure-only", "--json-stats", str(stats_path)])
    assert exit_code == 0
    assert len(calls) == 1
    assert stats_path.is_file()
    measure_stdout = json.loads(capsys.readouterr().out)
    assert measure_stdout["input_i"] == "-22.64"
    saved = json.loads(stats_path.read_text(encoding="utf-8"))
    assert saved["input_i"] == "-22.64"
    assert "output_i" not in saved

    # 2. Full two-pass render via CLI with teaser profile
    calls.clear()
    out_m4a = tmp_path / "teaser.m4a"
    exit_code = ma.main(["--profile", "teaser", "--duration", "2.4", "--out", str(out_m4a)])
    assert exit_code == 0
    assert out_m4a.read_bytes() == b"FAKE-M4A"
    assert len(calls) == 2
    assert "null" in calls[0]
    assert "linear=true" in " ".join(calls[1])
    out_payload = json.loads(capsys.readouterr().out)
    assert out_payload["output_i"] == "-18.95"
    assert out_payload["normalization_type"] == "linear"
