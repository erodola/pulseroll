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
SUPPORTED_EXTS = (".fur", ".ftm", ".0cc", ".dnm", ".ahx", ".hvl", ".dmf", ".vt2", ".sng", ".btm", ".rad", ".a2m", ".lsdsng", ".sav", ".uge", ".aks", ".sf2")


def _discover_corpus_files() -> list[Path]:
    if not CORPUS_ENV:
        return []
    root = Path(CORPUS_ENV).expanduser()
    if not root.is_dir():
        return []
    return [
        path
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTS
    ]


@pytest.mark.skipif(not CORPUS_ENV, reason="Set PULSEROLL_CORPUS_DIR to run local corpus verification.")
def test_local_corpus_roundtrip_and_byte_stability() -> None:
    files = _discover_corpus_files()
    assert files, f"No supported modules found under {CORPUS_ENV!r}."

    unsupported_probes: list[str] = []
    failures: list[str] = []
    for path in files:
        try:
            pr = probe_file(path)
            if not pr.supported:
                unsupported_probes.append(f"{path}: {pr.errors}")
                continue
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

    assert not unsupported_probes, (
        f"{len(unsupported_probes)}/{len(files)} known-extension files failed probe:\n"
        + "\n".join(unsupported_probes[:20])
    )
    assert not failures, f"{len(failures)}/{len(files)} corpus files failed:\n" + "\n".join(failures[:20])


def _last_row_has_backward_jump(song: object, rows: list[object]) -> bool:
    if not rows:
        return False
    last = rows[-1]
    order_idx = getattr(last, "order_idx", 0)
    row_idx = getattr(last, "row", 0)
    sub = getattr(song, "subsongs")[getattr(last, "subsong_idx", 0)]
    for ch in range(sub.n_channels):
        tr = sub.get_track_at(order_idx, ch)
        if tr is None or row_idx >= tr.n_rows:
            continue
        for fx in tr.peek_cell(row_idx).effects:
            if fx is not None and fx.code == "B" and fx.param is not None:
                bcd = (fx.param >> 4) * 10 + (fx.param & 0x0F)
                if bcd <= order_idx:
                    return True
    return False


@pytest.mark.skipif(
    not (CORPUS_ENV and HVL2WAV_BIN and Path(HVL2WAV_BIN).is_file()),
    reason="Set PULSEROLL_CORPUS_DIR and HVL2WAV_BIN to run AHX/HVL timing oracle checks.",
)
def test_local_corpus_ahx_hvl_timing_oracle() -> None:
    files = [p for p in _discover_corpus_files() if p.suffix.lower() in (".ahx", ".hvl")]
    assert files, "No AHX/HVL files found in corpus."

    checked = 0
    saved_checked = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for idx, path in enumerate(files):
            song = load_song(path)
            saved_path = tmp_dir / f"saved_{idx}{path.suffix.lower()}"
            saved_bytes = song.to_bytes()
            saved_path.write_bytes(saved_bytes)

            # Also verify an edited saved copy on a representative subset of modules
            edited_path: Path | None = None
            if idx % 10 == 0:
                edited = song.copy()
                edited.title = f"{edited.title[:20]} [ed]"
                edited_path = tmp_dir / f"edited_{idx}{path.suffix.lower()}"
                edited_path.write_bytes(edited.to_bytes())

            for sub_idx in range(song.n_subsongs):
                rows = list(song.iter_playback_rows(subsong=sub_idx))
                ours = rows[-1].end_sec if rows else 0.0
                last_row_sec = (rows[-1].end_sec - rows[-1].start_sec) if rows else 0.0
                has_back_bxx = _last_row_has_backward_jump(song, rows)

                out_wav = tmp_dir / "out.wav"
                if out_wav.exists():
                    out_wav.unlink()
                res = subprocess.run(
                    [HVL2WAV_BIN, "-f8000", f"-s{sub_idx}", f"-o{out_wav}", str(path)],
                    capture_output=True,
                )
                assert res.returncode == 0 and out_wav.is_file(), (
                    f"hvl2wav failed on original {path.name} subsong {sub_idx}: {res.stderr.decode(errors='replace')}"
                )
                with wave.open(str(out_wav), "rb") as wf:
                    oracle = wf.getnframes() / wf.getframerate()
                checked += 1

                if has_back_bxx:
                    # hvl2wav breaks after one 50 Hz frame (0.02s) on a terminating backward Bxx row
                    adj_delta = min(
                        abs(ours - oracle),
                        abs((ours - last_row_sec + 0.02) - oracle),
                        abs((ours - last_row_sec) - oracle),
                    )
                else:
                    adj_delta = abs(ours - oracle)
                assert adj_delta <= 0.025, (
                    f"{path.name} subsong {sub_idx}: ours={ours:.3f}s vs hvl2wav={oracle:.3f}s (back_bxx={has_back_bxx})"
                )

                # Saved-file external-player interoperability check
                saved_wav = tmp_dir / "saved.wav"
                if saved_wav.exists():
                    saved_wav.unlink()
                res_saved = subprocess.run(
                    [HVL2WAV_BIN, "-f8000", f"-s{sub_idx}", f"-o{saved_wav}", str(saved_path)],
                    capture_output=True,
                )
                assert res_saved.returncode == 0 and saved_wav.is_file(), (
                    f"hvl2wav rejected pulseroll-saved {path.name} subsong {sub_idx}: "
                    f"{res_saved.stderr.decode(errors='replace')}"
                )
                with wave.open(str(saved_wav), "rb") as wf:
                    saved_oracle = wf.getnframes() / wf.getframerate()
                assert abs(saved_oracle - oracle) <= 0.025, (
                    f"Saved {path.name} subsong {sub_idx} duration drift: orig={oracle:.3f}s vs saved={saved_oracle:.3f}s"
                )
                saved_checked += 1

                if edited_path is not None and sub_idx == 0:
                    ed_wav = tmp_dir / "edited.wav"
                    if ed_wav.exists():
                        ed_wav.unlink()
                    res_ed = subprocess.run(
                        [HVL2WAV_BIN, "-f8000", "-s0", f"-o{ed_wav}", str(edited_path)],
                        capture_output=True,
                    )
                    assert res_ed.returncode == 0 and ed_wav.is_file(), (
                        f"hvl2wav rejected edited {path.name}: {res_ed.stderr.decode(errors='replace')}"
                    )
                    with wave.open(str(ed_wav), "rb") as wf:
                        ed_oracle = wf.getnframes() / wf.getframerate()
                    assert abs(ed_oracle - oracle) <= 0.025

    assert checked >= len(files), f"Expected to verify at least {len(files)} subsongs, verified {checked}."
    assert saved_checked == checked
