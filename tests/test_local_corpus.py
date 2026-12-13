"""Opt-in local corpus verification suite.

Run against a local directory of real-world tracker modules::

    PULSEROLL_CORPUS_DIR=~/Workspace/pulseroll-corpus pytest -q tests/test_local_corpus.py

Optional timing oracle for AHX/HVL (set ``HVL2WAV_BIN=/path/to/hvl2wav`` or
place ``hvl2wav`` on ``PATH``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import pytest

from pulseroll import load_song, load_song_from_bytes, probe_file

CORPUS_ENV = os.environ.get("PULSEROLL_CORPUS_DIR", "")
HVL2WAV_BIN = os.environ.get("HVL2WAV_BIN") or shutil.which("hvl2wav") or ""
SUPPORTED_EXTS = (".fur", ".ftm", ".0cc", ".dnm", ".ahx", ".hvl")


def _discover_corpus_files() -> list[Path]:
    if not CORPUS_ENV:
        return []
    root = Path(CORPUS_ENV).expanduser()
    if not root.is_dir():
        return []
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTS:
            if probe_file(path).supported:
                found.append(path)
    return found


@pytest.mark.skipif(not CORPUS_ENV, reason="Set PULSEROLL_CORPUS_DIR to run local corpus verification.")
def test_local_corpus_roundtrip_and_byte_stability() -> None:
    files = _discover_corpus_files()
    assert files, f"No supported modules found under {CORPUS_ENV!r}."

    failures: list[str] = []
    for path in files:
        try:
            pr = probe_file(path)
            assert pr.supported, f"probe not supported: {pr.errors}"
            s1 = load_song(path)
            dur = s1.get_duration()
            assert dur >= 0.0
            for smp in s1.samples:
                if hasattr(smp, "is_decoded"):
                    assert not smp.is_decoded
            for wt in s1.wavetables:
                if hasattr(wt, "is_decoded"):
                    assert not wt.is_decoded
            b1 = s1.to_bytes()
            s2 = load_song_from_bytes(b1, filename=path.name)
            diffs = s1.diff(s2)
            assert diffs == [], f"diffs ({len(diffs)}): {diffs[:3]}"
            b2 = s2.to_bytes()
            assert b1 == b2, f"byte stability mismatch ({len(b1)} vs {len(b2)})"
        except Exception as exc:
            failures.append(f"{path}: {type(exc).__name__}: {exc}")

    assert not failures, f"{len(failures)}/{len(files)} corpus files failed:\n" + "\n".join(failures[:20])


@pytest.mark.skipif(
    not (CORPUS_ENV and HVL2WAV_BIN and Path(HVL2WAV_BIN).is_file()),
    reason="Set PULSEROLL_CORPUS_DIR and HVL2WAV_BIN to run AHX/HVL timing oracle checks.",
)
def test_local_corpus_ahx_hvl_timing_oracle() -> None:
    files = [p for p in _discover_corpus_files() if p.suffix.lower() in (".ahx", ".hvl")]
    assert files, "No AHX/HVL files found in corpus."

    checked = 0
    with tempfile.TemporaryDirectory() as tmp:
        for path in files:
            song = load_song(path)
            for sub_idx in range(song.n_subsongs):
                rows = list(song.iter_playback_rows(subsong=sub_idx))
                ours = rows[-1].end_sec if rows else 0.0
                last_row_sec = (rows[-1].end_sec - rows[-1].start_sec) if rows else 0.0
                out_wav = Path(tmp) / "out.wav"
                cmd = [HVL2WAV_BIN, "-f8000", f"-s{sub_idx}", f"-o{out_wav}", str(path)]
                res = subprocess.run(cmd, capture_output=True)
                if res.returncode != 0 or not out_wav.is_file():
                    continue
                with wave.open(str(out_wav), "rb") as wf:
                    oracle = wf.getnframes() / wf.getframerate()
                checked += 1
                # hvl2wav breaks after one 50 Hz frame (0.02s) on a terminating backward Bxx row
                # whereas full-row playback counts the entire last row before looping.
                adj_delta = min(
                    abs(ours - oracle),
                    abs((ours - last_row_sec + 0.02) - oracle),
                    abs((ours - last_row_sec) - oracle),
                )
                assert adj_delta <= 0.025, (
                    f"{path.name} subsong {sub_idx}: ours={ours:.3f}s vs hvl2wav={oracle:.3f}s"
                )
    assert checked >= len(files), f"Expected to verify at least {len(files)} subsongs, verified {checked}."
