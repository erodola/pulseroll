"""Reproducible micro-benchmark suite across all 14 pulseroll formats.

Measures median and p95 wall-clock latency (``time.perf_counter``), peak Python
heap allocation (``tracemalloc``), and a deterministic output digest for every
core operation across all 14 supported tracker formats using bundled fixtures
and deterministic synthetic stress modules (zero external dependencies).

Usage::

    python benchmarks/micro.py
    python benchmarks/micro.py --format fur,a2m --op load,save_edited,copy
    python benchmarks/micro.py --json baseline.json
    python benchmarks/micro.py --compare baseline.json
"""

from __future__ import annotations

import argparse
import array
import hashlib
import io
import json
import math
import statistics
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Allow running directly from a source checkout without editable install.
_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pulseroll  # noqa: E402
from pulseroll import (  # noqa: E402
    A2MFMOPLData,
    A2MInstrument,
    A2MSong,
    AHXInstrument,
    AHXSong,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosSong,
    BambooTrackerSong,
    BTMADPCMSample,
    BTMInstrument,
    DMFSample,
    DMFSong,
    FTMSong,
    FurnaceSample,
    FurnaceSong,
    GoatInstrument,
    GoatTrackerSong,
    HVLSong,
    SF2Song,
    LSDJInstrument,
    LSDJSong,
    PListEntry,
    RADInstrument,
    RADSong,
    Song,
    Track,
    UGESong,
    VT2Song,
    arkos_effect,
    detect_format,
    get_loop_info,
    lint_song,
    load_song_from_bytes,
    probe_file,
    song_to_html,
)

FIXTURES_DIR = _ROOT / "tests" / "fixtures"

ALL_FORMATS: tuple[str, ...] = (
    "fur",
    "ftm",
    "ahx",
    "hvl",
    "dmf",
    "vt2",
    "sng",
    "btm",
    "rad",
    "a2m",
    "lsdj",
    "uge",
    "arkos",
    "sf2",
)

ALL_OPS: tuple[str, ...] = (
    "probe_path",
    "probe_stream",
    "load",
    "save_untouched",
    "save_edited",
    "copy",
    "diff_same",
    "diff_edit",
    "iter_cells",
    "iter_effects",
    "decode_effect",
    "to_ascii",
    "duration",
    "get_loop_info",
    "iter_note_events",
    "bulk_edit",
    "to_dict",
    "to_midi",
    "lint",
    "to_html",
)


def _sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _sha12_text(text: str) -> str:
    return _sha12(text.encode("utf-8"))


@dataclass(slots=True)
class FormatFixture:
    key: str
    filename: str
    raw_bytes: bytes
    probe_bytes_large: bytes
    sample_effects: tuple[str, ...]
    edit_note: str
    edit_effect: str


def _build_stress_fur() -> bytes:
    """Deterministic multi-order Furnace stress module with 64 rows, 8 orders, and a 256 KiB PCM sample."""
    song = FurnaceSong(n_rows=64, title="BenchFur", author="Bench")
    n_ch = song.n_channels
    for o in range(1, 8):
        song.orders.append_order([o % 4] * n_ch)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4", "D-4", "E-4")
    for o in range(4):
        for ch in range(n_ch):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=0, volume=(r // 2) % 16)
                song.set_effect(o, r, ch, f"04{((r + ch) % 15 + 1):02X}")
    # Add a 256 KiB 8-bit PCM sample to stress copy(), diff(), probe, and untouched save
    pcm = bytes(((i * 37) & 0xFF) for i in range(256 * 1024))
    song.samples.append(FurnaceSample(name="StressPCM", depth=8, compat_rate=8363, c4_rate=8363, raw_payload=pcm))
    return song.to_bytes()


def _build_stress_ftm() -> bytes:
    song = FTMSong(n_rows=64, title="BenchFTM", author="Bench")
    n_ch = song.n_channels
    for o in range(1, 8):
        song.orders.append_order([o % 4] * n_ch)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(n_ch):
            for r in range(0, 64, 2):
                note = f"{r % 16:X}-#" if ch == 3 else notes[(o + ch + r) % len(notes)]
                song.set_note(o, r, ch, note, instrument=0, volume=(r % 15) + 1)
                song.set_effect(o, r, ch, f"4{((r + ch) % 7 + 1):X}3")
    return song.to_bytes()


def _build_stress_ahx() -> bytes:
    song = AHXSong(n_rows=64, title="BenchAHX", speed_multiplier=2)
    song.instruments = [AHXInstrument(name=f"Inst{i}", plist=[PListEntry(waveform=1, fx0=0, fx0_param=0)]) for i in range(4)]
    for tid in range(1, 9):
        song.track_pool[tid] = Track(64)
    song.orders.set(0, 0, 1)
    song.orders.set(0, 1, 2)
    song.orders.set(0, 2, 3)
    song.orders.set(0, 3, 4)
    for o in range(1, 8):
        song.orders.append_order([((o + ch) % 8) + 1 for ch in range(4)])
    notes = ("C-2", "D-2", "E-2", "G-2", "A-2", "C-3", "E-3")
    for o in range(2):
        for ch in range(4):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=r % 4)
                song.set_effect(o, r, ch, f"C{(16 + (r % 32)):02X}")
    return song.to_bytes()


def _build_stress_hvl() -> bytes:
    song = HVLSong(n_channels=8, n_rows=64, title="BenchHVL", speed_multiplier=2)
    song.instruments = [AHXInstrument(name=f"HVL{i}", plist=[PListEntry(waveform=2, fx0=0, fx0_param=0)]) for i in range(4)]
    for tid in range(1, 9):
        song.track_pool[tid] = Track(64)
    for ch in range(8):
        song.orders.set(0, ch, ch + 1)
    for o in range(1, 6):
        song.orders.append_order([((o + ch) % 8) + 1 for ch in range(8)])
    notes = ("C-2", "E-2", "G-2", "A-2", "C-3", "D-3")
    for ch in range(8):
        for r in range(0, 64, 2):
            song.set_note(0, r, ch, notes[(ch + r) % len(notes)], instrument=ch % 4)
            song.set_effect(0, r, ch, f"C{(20 + (r % 32)):02X}", column=0)
            song.set_effect(0, r, ch, f"7{(64 + (r % 64)):02X}", column=1)
    return song.to_bytes()


def _build_stress_dmf() -> bytes:
    song = DMFSong(n_rows=64, title="BenchDMF", author="Bench")
    n_ch = song.n_channels
    for o in range(1, 8):
        song.orders.append_order([o % 4] * n_ch)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(n_ch):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=0, volume=r % 16)
                song.set_effect(o, r, ch, f"04{((r + ch) % 15 + 1):02X}")
    # Add a 64 KiB 16-bit PCM sample to stress zlib/copy/diff
    song.samples.append(
        DMFSample(name="Kick", depth=16, data=array.array("h", (((i * 113) % 32000) - 16000 for i in range(32 * 1024))))
    )
    return song.to_bytes()


def _build_stress_vt2() -> bytes:
    song = VT2Song(n_rows=64, title="BenchVT2", author="Bench")
    for o in range(1, 8):
        song.orders.append_order([o % 4] * 3)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(3):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=0, volume=(r % 15) + 1)
                song.set_effect(o, r, ch, f"10{(r % 15 + 1):02X}")
    return song.to_bytes()


def _build_stress_sng() -> bytes:
    song = GoatTrackerSong(n_channels=3, n_rows=64)
    song.title = "BenchGT2"
    song.author = "Bench"
    song.instruments = [GoatInstrument(name=f"SID{i}", ad=0x09, sr=0x88, first_wave=0x41) for i in range(4)]
    for o in range(1, 6):
        song.orders.append_order([(o * 3 + ch) % 9 for ch in range(3)])
    notes = ("C-2", "D-2", "E-2", "G-2", "A-2", "C-3", "E-3")
    for o in range(3):
        for ch in range(3):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=ch % 4)
                song.set_effect(o, r, ch, f"4{((r % 7) + 1):X}2")
    return song.to_bytes()


def _build_stress_btm() -> bytes:
    song = BambooTrackerSong(n_rows=64, title="BenchBTM", author="Bench")
    song.instruments = [BTMInstrument(index=i, name=f"FM{i}") for i in range(4)]
    # Add a 64 KiB raw ADPCM sample to stress copy/diff/save
    song.samples.append(BTMADPCMSample(index=0, root_delta_n=16384, raw_adpcm=bytes((i * 29) & 0xFF for i in range(64 * 1024))))
    n_ch = song.n_channels
    for o in range(1, 6):
        song.orders.append_order([o % 4] * n_ch)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(min(9, n_ch)):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=ch % 4)
                song.set_effect(o, r, ch, f"04{((r + ch) % 15 + 1):02X}")
    return song.to_bytes()


def _build_stress_rad() -> bytes:
    song = RADSong()
    song.title = "BenchRAD"
    song.instruments = [RADInstrument(index=i + 1, name=f"OPL{i}") for i in range(4)]
    for o in range(1, 8):
        song.append_order_pattern(o % 4)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(9):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=ch % 4)
                song.set_effect(o, r, ch, f"C{(20 + (r % 40)):02d}")
    return song.to_bytes()


def _build_stress_a2m() -> bytes:
    song = A2MSong(n_channels=18, n_rows=64, title="BenchA2M", author="Bench")
    song.instruments = [
        A2MInstrument(name=f"A2M{i}", fm_data=A2MFMOPLData(ksl_vol_car=10 + i, attck_dec_car=0xF2))
        for i in range(8)
    ]
    for o in range(1, 4):
        song.append_order_pattern(o)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(12):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=ch % 8)
                song.set_effect(o, r, ch, f"C{(10 + (r % 40)):02X}", column=0)
                song.set_effect(o, r, ch, f"4{((r % 7) + 1):X}4", column=1)
    return song.to_bytes()


def _build_stress_lsdj() -> bytes:
    song = LSDJSong(name="BENCHLSD")
    song.instruments[0] = LSDJInstrument(name="PU1", instrument_type="pulse")
    song.instruments[1] = LSDJInstrument(name="PU2", instrument_type="pulse")
    song.instruments[2] = LSDJInstrument(name="WAV", instrument_type="wave")
    song.instruments[3] = LSDJInstrument(name="NOI", instrument_type="noise")
    notes = ("C-4", "D-4", "E-4", "G-4", "A-4", "C-5")
    for ch in range(4):
        for step in range(4):
            cid = ch * 4 + step
            song.set_song_chain(step, ch, cid)
            for p_idx in range(2):
                pid = cid * 2 + p_idx
                song.set_chain_step(cid, p_idx, pid)
    for o in range(4):
        for ch in range(4):
            for r in range(0, 16, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=ch)
                song.set_effect(o, r, ch, f"V{(1 + ((r + ch) % 7)):X}2")
    return song.to_bytes()


def _build_stress_uge() -> bytes:
    song = UGESong(title="BenchUGE", author="Bench")
    for o in range(1, 8):
        song.orders.append_order([o % 4] * 4)
    notes = ("C-4", "D-4", "E-4", "G-4", "A-4", "C-5")
    for o in range(4):
        for ch in range(4):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=0)
                song.set_effect(o, r, ch, f"C{(1 + (r % 15)):02X}")
    return song.to_bytes()


def _build_stress_arkos() -> bytes:
    song = ArkosSong(n_rows=64, title="BenchAKS", author="Bench")
    for i in range(4):
        song.instruments.append(
            ArkosInstrument(
                name=f"PSG{i}",
                cells=[ArkosInstrumentCell(volume=max(1, 15 - j * 2)) for j in range(4)],
            )
        )
    for o in range(1, 8):
        song.insert_order(o, [(o % 4) * 3 + ch for ch in range(3)])
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for o in range(4):
        for ch in range(3):
            for r in range(0, 64, 2):
                song.set_note(o, r, ch, notes[(o + ch + r) % len(notes)], instrument=(ch % 4) + 1)
                song.set_effect(o, r, ch, arkos_effect("volume", (r % 15) + 1))
    return song.to_bytes()


def _build_stress_sf2() -> bytes:
    song = SF2Song(n_rows=32, pal=True, tempo_ticks=6)
    song.title = "BenchSF2"
    cmds = song.get_table("Commands")
    if cmds is not None:
        cmds.set_row(0, [0x01, 0x03, 0x04])
        cmds.set_row(1, [0x03, 0x01, 0x00])
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4")
    for ch in range(3):
        for r in range(0, 32, 2):
            song.set_note(0, r, ch, notes[(ch + r) % len(notes)], instrument=0, effect="C00")
    return song.to_bytes()


def _build_large_uncompressed_fur() -> bytes:
    """2 MiB uncompressed Furnace module for bounded-header probe benchmarking."""
    song = FurnaceSong(n_rows=16, title="LargeProbeFur", compressed=False)
    song.set_note(0, 0, 0, "C-4", instrument=0)
    song.samples.append(FurnaceSample(name="Big2MiB", depth=8, compat_rate=8363, c4_rate=8363, raw_payload=b"\x11" * (2 * 1024 * 1024)))
    return song.to_bytes()


def _build_fixtures() -> dict[str, FormatFixture]:
    # Pair deterministic stress payloads (and large probe payloads) across all 14 formats.
    builders: list[tuple[str, str, Callable[[], bytes], tuple[str, ...], str, str]] = [
        ("fur", "bench.fur", _build_stress_fur, ("0481", "0906", "0B01", "0D00", "F096"), "F-4", "0442"),
        ("ftm", "bench.ftm", _build_stress_ftm, ("442", "F06", "B01", "D00", "A12"), "F-4", "432"),
        ("ahx", "bench.ahx", _build_stress_ahx, ("C30", "F06", "B01", "D00", "104"), "F-3", "C20"),
        ("hvl", "bench.hvl", _build_stress_hvl, ("C30", "780", "F06", "B01", "D00"), "F-3", "C20"),
        ("dmf", "bench.dmf", _build_stress_dmf, ("0481", "0906", "0B01", "0D00", "0A12"), "F-4", "0442"),
        ("vt2", "bench.vt2", _build_stress_vt2, ("1004", "2008", "B006", "3002", "9010"), "F-4", "1002"),
        ("sng", "bench.sng", _build_stress_sng, ("421", "F06", "E01", "110", "308"), "F-3", "421"),
        ("btm", "bench.btm", _build_stress_btm, ("0442", "0F06", "0B01", "0D00", "0A12"), "F-4", "0432"),
        ("rad", "bench.rad", _build_stress_rad, ("C32", "F06", "D00", "105", "A12"), "F-4", "C24"),
        ("a2m", "bench.a2m", _build_stress_a2m, ("C20", "442", "F06", "E32", "B01", "D00", "ZC2", "&04"), "F-4", "C18"),
        ("lsdj", "bench.lsdsng", _build_stress_lsdj, ("C37", "E08", "G00", "H00", "T80", "V42"), "F-4", "V32"),
        ("uge", "bench.uge", _build_stress_uge, ("037", "308", "C0C", "F06", "B01", "D01"), "F-4", "C0A"),
        ("arkos", "bench.aks", _build_stress_arkos, ("V00C", "A037", "P010", "G008", "L000"), "F-4", "V00A"),
        ("sf2", "bench.sf2", _build_stress_sf2, ("C00", "C01", "L00"), "F-4", "C01"),
    ]
    out: dict[str, FormatFixture] = {}
    for key, fname, fn, sample_fx, edit_note, edit_fx in builders:
        raw = fn()
        large = _build_large_uncompressed_fur() if key == "fur" else raw
        out[key] = FormatFixture(
            key=key,
            filename=fname,
            raw_bytes=raw,
            probe_bytes_large=large,
            sample_effects=sample_fx,
            edit_note=edit_note,
            edit_effect=edit_fx,
        )
    return out


def _measure(fn: Callable[[], str], *, repeats: int) -> tuple[float, float, float, str]:
    """Run ``fn`` with 1 warmup + ``repeats`` timed runs and 1 tracemalloc run.

    Returns ``(median_ms, p95_ms, peak_kib, digest)``.
    """
    digest = fn()
    times_ms: list[float] = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        d = fn()
        t1 = time.perf_counter()
        if d != digest:
            raise RuntimeError(f"Non-deterministic digest detected: {d} != {digest}")
        times_ms.append((t1 - t0) * 1000.0)

    tracemalloc.start()
    try:
        fn()
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    times_ms.sort()
    median_ms = statistics.median(times_ms)
    p95_idx = min(len(times_ms) - 1, max(0, math.ceil(0.95 * len(times_ms)) - 1))
    p95_ms = times_ms[p95_idx]
    return median_ms, p95_ms, peak_bytes / 1024.0, digest


def _run_format_ops(
    fx: FormatFixture,
    ops: list[str],
    *,
    repeats: int,
    tmp_dir: Path,
) -> dict[str, dict[str, Any]]:
    file_path = tmp_dir / fx.filename
    file_path.write_bytes(fx.probe_bytes_large)

    base_song = load_song_from_bytes(fx.raw_bytes, filename=fx.filename)
    same_song = base_song.copy()
    edited_song = base_song.copy()
    edited_song.set_note(0, 1, 0, fx.edit_note, effect=fx.edit_effect)
    # Build a valid editable copy for bulk_edit
    results: dict[str, dict[str, Any]] = {}

    def _op_probe_path() -> str:
        pr = probe_file(file_path)
        det = detect_format(file_path)
        return _sha12_text(f"{pr.detected_format}:{pr.supported}:{pr.loader}:{det}")

    def _op_probe_stream() -> str:
        bio = io.BytesIO(fx.probe_bytes_large)
        pr = probe_file(bio, filename=fx.filename)
        bio.seek(0)
        det = detect_format(bio, filename=fx.filename)
        return _sha12_text(f"{pr.detected_format}:{pr.supported}:{pr.loader}:{det}")

    def _op_load() -> str:
        s = load_song_from_bytes(fx.raw_bytes, filename=fx.filename)
        return _sha12_text(f"{s.FORMAT_NAME}:{s.title}:{s.n_channels}:{s.n_orders}:{len(s.instruments)}")

    def _op_save_untouched() -> str:
        return _sha12(base_song.to_bytes())

    def _op_save_edited() -> str:
        return _sha12(edited_song.to_bytes())

    def _op_copy() -> str:
        dup = base_song.copy()
        return _sha12_text(f"{dup.FORMAT_NAME}:{dup.title}:{dup.n_orders}:{len(dup.instruments)}")

    def _op_diff_same() -> str:
        diffs = base_song.diff(same_song)
        return _sha12_text(f"len={len(diffs)}")

    def _op_diff_edit() -> str:
        diffs = base_song.diff(edited_song)
        return _sha12_text("|".join(repr(d) for d in diffs))

    def _op_iter_cells() -> str:
        count = 0
        notes_acc = 0
        for cv in base_song.iter_cells():
            count += 1
            if cv.note:
                notes_acc += ord(cv.note[0])
        return _sha12_text(f"{count}:{notes_acc}")

    def _op_iter_effects() -> str:
        count = 0
        names_acc = 0
        for ev in base_song.iter_effects(decoded=True):
            count += 1
            if ev.name is not None:
                names_acc += len(ev.name)
        return _sha12_text(f"{count}:{names_acc}")

    def _op_decode_effect() -> str:
        acc = 0
        for _ in range(200):
            for code in fx.sample_effects:
                info = base_song.decode_effect(code)
                acc += len(info.name) + (0 if info.param is None else info.param)
        return _sha12_text(f"{acc}")

    def _op_to_ascii() -> str:
        return _sha12_text(base_song.to_ascii())

    def _op_duration() -> str:
        return _sha12_text(f"{base_song.get_duration():.6f}")

    def _op_get_loop_info() -> str:
        li = get_loop_info(base_song)
        return _sha12_text(
            f"{li.loops}:{li.intro_seconds:.6f}:{li.loop_seconds:.6f}:{li.total_seconds:.6f}:{li.termination_reason}"
        )

    def _op_iter_note_events() -> str:
        count = 0
        dur_acc = 0.0
        midi_acc = 0
        for ev in base_song.iter_note_events(max_loops=1):
            count += 1
            dur_acc += ev.duration_seconds
            if ev.midi_note is not None:
                midi_acc += ev.midi_note
        return _sha12_text(f"{count}:{dur_acc:.6f}:{midi_acc}")

    def _op_bulk_edit() -> str:
        s: Song = base_song.copy()
        n_rows = min(32, s.subsong.n_rows)
        for r in range(0, n_rows, 2):
            s.set_note(0, r, 0, fx.edit_note, effect=fx.edit_effect)
        if isinstance(s, (RADSong, A2MSong)):
            s.append_order_pattern(0)
            s.orders.remove_order(s.n_orders - 1)
        elif isinstance(s, LSDJSong):
            s.set_song_chain(4, 0, 0)
            s.set_song_chain(4, 0, None)
        elif isinstance(s, ArkosSong):
            s.insert_order(s.n_orders, [s.orders.get(0, ch) for ch in range(s.n_channels)])
            s.delete_order(s.n_orders - 1)
        else:
            row = [s.orders.get(0, ch) for ch in range(s.n_channels)]
            s.orders.append_order(row)
            s.orders.remove_order(s.n_orders - 1)
        s.title = "EditedTitle"
        return _sha12_text(f"{s.title}:{s.n_orders}:{sum(1 for _ in s.iter_cells())}")

    def _op_to_dict() -> str:
        return _sha12_text(base_song.to_json(sort_keys=True, include_timing=True))

    def _op_to_midi() -> str:
        return _sha12(base_song.to_midi(max_loops=1))

    def _op_lint() -> str:
        rep = lint_song(base_song, "general")
        return _sha12_text(rep.to_json())

    def _op_to_html() -> str:
        return _sha12_text(song_to_html(base_song, include_lint="general"))

    op_funcs: dict[str, Callable[[], str]] = {
        "probe_path": _op_probe_path,
        "probe_stream": _op_probe_stream,
        "load": _op_load,
        "save_untouched": _op_save_untouched,
        "save_edited": _op_save_edited,
        "copy": _op_copy,
        "diff_same": _op_diff_same,
        "diff_edit": _op_diff_edit,
        "iter_cells": _op_iter_cells,
        "iter_effects": _op_iter_effects,
        "decode_effect": _op_decode_effect,
        "to_ascii": _op_to_ascii,
        "duration": _op_duration,
        "get_loop_info": _op_get_loop_info,
        "iter_note_events": _op_iter_note_events,
        "bulk_edit": _op_bulk_edit,
        "to_dict": _op_to_dict,
        "to_midi": _op_to_midi,
        "lint": _op_lint,
        "to_html": _op_to_html,
    }

    for op in ops:
        # Use fewer repeats for heavy codecs if needed while keeping p95 meaningful
        eff_repeats = max(2, repeats // 2) if (fx.key == "a2m" and op in ("save_untouched", "save_edited")) else repeats
        med_ms, p95_ms, peak_kib, digest = _measure(op_funcs[op], repeats=eff_repeats)
        results[op] = {
            "median_ms": round(med_ms, 4),
            "p95_ms": round(p95_ms, 4),
            "peak_kib": round(peak_kib, 2),
            "digest": digest,
        }
    return results


def _parse_csv_arg(values: list[str] | None, allowed: tuple[str, ...], label: str) -> list[str]:
    if not values:
        return list(allowed)
    selected: list[str] = []
    for raw in values:
        for item in raw.split(","):
            tok = item.strip().lower()
            if not tok:
                continue
            if tok not in allowed:
                raise SystemExit(f"Unknown {label} {tok!r}; expected one of: {', '.join(allowed)}")
            if tok not in selected:
                selected.append(tok)
    return selected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproducible micro-benchmark suite across all 14 pulseroll formats.")
    parser.add_argument("--format", action="append", help=f"Filter formats (comma-separated: {', '.join(ALL_FORMATS)})")
    parser.add_argument("--op", action="append", help=f"Filter operations (comma-separated: {', '.join(ALL_OPS)})")
    parser.add_argument("--repeats", type=int, default=5, help="Timed iterations per case (default: 5)")
    parser.add_argument("--json", type=Path, default=None, help="Write JSON benchmark report to PATH")
    parser.add_argument("--compare", type=Path, default=None, help="Compare against a baseline JSON report")
    parser.add_argument(
        "--allow-digest-diff",
        action="store_true",
        help="Do not exit non-zero when digests differ during --compare",
    )
    parser.add_argument("--version", action="version", version=f"pulseroll {pulseroll.__version__}")
    args = parser.parse_args(argv)

    if args.repeats < 1:
        raise SystemExit("--repeats must be >= 1")

    formats = _parse_csv_arg(args.format, ALL_FORMATS, "format")
    ops = _parse_csv_arg(args.op, ALL_OPS, "operation")

    fixtures = _build_fixtures()
    baseline: dict[str, Any] | None = None
    if args.compare is not None:
        baseline = json.loads(args.compare.read_text(encoding="utf-8"))

    report: dict[str, Any] = {
        "pulseroll_version": pulseroll.__version__,
        "python_version": sys.version.split()[0],
        "repeats": args.repeats,
        "results": {},
    }

    digest_mismatches: list[str] = []
    with tempfile.TemporaryDirectory(prefix="pulseroll_bench_") as td:
        tmp_dir = Path(td)
        if baseline is None:
            print(f"{'format':<6} {'op':<15} {'median ms':>10} {'p95 ms':>10} {'peak KiB':>10} {'digest':>14}")
            print("-" * 70)
        else:
            print(
                f"{'format':<6} {'op':<15} {'base ms':>9} {'now ms':>9} {'speedup':>8} "
                f"{'base KiB':>9} {'now KiB':>9} {'digest':>8}"
            )
            print("-" * 82)

        for fmt in formats:
            res = _run_format_ops(fixtures[fmt], ops, repeats=args.repeats, tmp_dir=tmp_dir)
            report["results"][fmt] = res
            for op in ops:
                m = res[op]
                if baseline is None:
                    print(
                        f"{fmt:<6} {op:<15} {m['median_ms']:>10.3f} {m['p95_ms']:>10.3f} "
                        f"{m['peak_kib']:>10.1f} {m['digest']:>14}"
                    )
                else:
                    b_fmt = baseline.get("results", {}).get(fmt, {})
                    b = b_fmt.get(op)
                    if b is None:
                        print(
                            f"{fmt:<6} {op:<15} {'n/a':>9} {m['median_ms']:>9.3f} {'n/a':>8} "
                            f"{'n/a':>9} {m['peak_kib']:>9.1f} {'NEW':>8}"
                        )
                    else:
                        speedup = (b["median_ms"] / m["median_ms"]) if m["median_ms"] > 0 else float("inf")
                        same_d = b["digest"] == m["digest"]
                        status = "OK" if same_d else "DIFF!"
                        if not same_d:
                            digest_mismatches.append(f"{fmt}.{op}: {b['digest']} -> {m['digest']}")
                        print(
                            f"{fmt:<6} {op:<15} {b['median_ms']:>9.3f} {m['median_ms']:>9.3f} {speedup:>7.2f}x "
                            f"{b['peak_kib']:>9.1f} {m['peak_kib']:>9.1f} {status:>8}"
                        )

    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if digest_mismatches:
        print(f"\nDigest mismatches ({len(digest_mismatches)}):", file=sys.stderr)
        for item in digest_mismatches:
            print(f"  - {item}", file=sys.stderr)
        if not args.allow_digest_diff:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
