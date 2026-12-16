"""Regression tests for v1.2.4 (#148, #149)."""

from __future__ import annotations

import io

import pytest

import pulseroll as pr
from pulseroll import (
    Cell,
    FormatError,
    FurnaceSong,
    Track,
    VT2Song,
    detect_format,
    discover_subsongs,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
    probe_instrument,
)


class _NonSeekableStream(io.RawIOBase):
    """Minimal non-seekable binary stream wrapper for pipe/FIFO simulation."""

    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        chunk = self._buf.read(len(b))
        n = len(chunk)
        b[:n] = chunk
        return n


# ---------------------------------------------------------------------------
# #148(1): GoatTracker _scan_gt2_variant embedded NUL truncation
# ---------------------------------------------------------------------------


def test_v124_gt2_probe_truncates_at_first_embedded_nul() -> None:
    data = (
        b"GTS5"
        + b"Short\x00OldTitleGarbage".ljust(32, b"\x00")
        + b"Auth\x00Stale".ljust(32, b"\x00")
        + b"2026\x00Extra".ljust(32, b"\x00")
        + bytes(
            [
                1,
                2,
                0,
                0xFF,
                0,
                2,
                0,
                0xFF,
                0,
                2,
                0,
                0xFF,
                0,
                0,
                0,
                0,
                0,
                0,
                1,
                2,
                0xBD,
                0,
                0,
                0,
                0xFF,
                0,
                0,
                0,
            ]
        )
    )
    loaded = load_song_from_bytes(data)
    probed = probe_bytes(data)
    assert probed.supported is True
    assert loaded.title == "Short"
    assert probed.metadata["title"] == "Short"
    assert probed.metadata["author"] == "Auth"
    assert probed.metadata["copyright"] == "2026"


# ---------------------------------------------------------------------------
# #148(2): RAD RLE-expanded description limit & duplicate empty riff IDs
# ---------------------------------------------------------------------------


def test_v124_rad_rle_description_cap_and_duplicate_empty_riff_parity() -> None:
    # 40,000 * 0x1F (31 spaces each) = 1,240,000 decoded bytes > 1 MiB cap
    rle_bomb = b"RAD by REALiTY!!\x21\x06" + (b"\x1f" * 40_000) + b"\x00\x00\x00\xff\xff"
    assert probe_bytes(rle_bomb).supported is False
    with pytest.raises(FormatError, match="RAD decoded description"):
        load_song_from_bytes(rle_bomb)

    # Duplicate empty riff IDs (riff_id=0x01 appearing twice with empty single-cell payload)
    # Minimal RAD v2.1: magic(16), ver=0x21, flags=0x06, desc=b"\x00", insts=b"\x00",
    # order_len=0, pats=0xFF, riff 0x01 (size=2, linedef=0x80, chandef=0x80), riff 0x01 again, 0xFF
    empty_riff_payload = b"\x02\x00\x80\x80"
    dup_empty_riff = (
        b"RAD by REALiTY!!\x21\x06\x00\x00\x00\xff"
        + b"\x01"
        + empty_riff_payload
        + b"\x01"
        + empty_riff_payload
        + b"\xff"
    )
    assert probe_bytes(dup_empty_riff).supported is False
    with pytest.raises(FormatError, match="Duplicate RAD v2 riff ID"):
        load_song_from_bytes(dup_empty_riff)


# ---------------------------------------------------------------------------
# #148(3): Furnace 2-slot swing no-op 09xx & same-row 0F before 09
# ---------------------------------------------------------------------------


def test_v124_furnace_two_slot_state_key_no_phantom_intro() -> None:
    # 3.1: 2-slot initial speeds=(6, 4) + no-op 0906 on row 2 -> no phantom intro
    fur_swing = FurnaceSong(n_rows=4, speeds=(6, 4))
    fur_swing.set_cell(0, 0, 0, note="C-4", instrument=0)
    fur_swing.set_cell(0, 2, 0, note="E-4", instrument=0, effects=["0906"])
    li_swing = get_loop_info(fur_swing)
    assert li_swing.loops is True
    assert li_swing.intro_seconds == pytest.approx(0.0)
    assert li_swing.loop_target == (0, 0)
    assert li_swing.visited_rows == 4

    # 3.2: Same-row 0F03 (ch 0) + 0906 (ch 1) on row 0 of 2-slot song -> single pass (0.3s, not 0.6s)
    fur_same = FurnaceSong(n_rows=4, speeds=(6, 6))
    fur_same.set_cell(0, 0, 0, note="C-4", instrument=0, effects=["0F03"])
    fur_same.set_cell(0, 0, 1, effects=["0906"])
    li_same = get_loop_info(fur_same)
    assert li_same.loops is True
    assert li_same.intro_seconds == pytest.approx(0.0)
    assert li_same.loop_target == (0, 0)
    assert li_same.visited_rows == 4
    assert li_same.total_seconds == pytest.approx(18 / 60.0)


# ---------------------------------------------------------------------------
# #148(4): VT2 TurboSound dual-chip edge cases
# ---------------------------------------------------------------------------


def test_v124_vt2_turbosound_start_order_max_seconds_hidden_notes_and_48828mhz() -> None:
    # 4.1: Differing subsong.start_order must bypass identical-timing fast path
    c1 = VT2Song(n_rows=4, speed=3, int_freq=50_000)  # 0.24s per order
    c1.orders.append_order([1, 1, 1])
    c1.orders.append_order([2, 2, 2])
    for o in range(3):
        c1.set_note(o, 0, 0, "C-4")
    c2 = VT2Song(n_rows=4, speed=3, int_freq=50_000)
    c2.orders.append_order([1, 1, 1])
    c2.orders.append_order([2, 2, 2])
    c2.subsong.start_order = 2
    c2.subsong.restart_order = 2
    c1.subsong.restart_order = 2
    for o in range(3):
        c2.set_note(o, 0, 0, "E-4")
    c1.second_chip = c2
    assert c1._chips_share_identical_timing(c2, start_order=None) is False
    evs_so = list(c1.iter_note_events(max_loops=1))
    assert max(e.end_seconds for e in evs_so if e.channel < 3) == pytest.approx(0.72)
    assert max(e.end_seconds for e in evs_so if e.channel >= 3) == pytest.approx(0.72)

    # 4.2: Large non-binding max_seconds=10.0 on coprime 0.20s dual-chip song must NOT emit end_reason="max_seconds"
    ca = VT2Song(n_rows=2, speed=3, int_freq=50_000)  # 6 ticks = 0.12s
    ca.set_note(0, 0, 0, "C-4")
    cb = VT2Song(n_rows=2, speed=5, int_freq=50_000)  # 10 ticks = 0.20s
    cb.set_note(0, 0, 0, "G-4")
    ca.second_chip = cb
    evs_big_cap = list(ca.iter_note_events(max_loops=1, max_seconds=10.0))
    assert evs_big_cap
    assert all(e.end_reason != "max_seconds" for e in evs_big_cap)
    assert max(e.end_seconds for e in evs_big_cap if e.channel == 0) == pytest.approx(0.20)
    assert max(e.end_seconds for e in evs_big_cap if e.channel == 3) == pytest.approx(0.20)

    # 4.3: Hidden subsong has_notes checks second_chip too (and respects max_steps)
    h1 = VT2Song(n_rows=4, speed=3)
    h1.orders.append_order([1, 1, 1])  # order 1: hidden because start_order=0, restart_order=0? Wait:
    # Make order 0 unreachable by setting start_order=1, restart_order=1!
    h1.subsong.start_order = 1
    h1.subsong.restart_order = 1
    h1.set_note(1, 0, 0, "C-4")
    # Order 0 on Chip 1 has only an effect (non-empty cell, no pitch note), while Chip 2 order 0 has a pitch note!
    h1.set_effect(0, 0, 0, "1001")
    h2 = VT2Song(n_rows=4, speed=3)
    h2.orders.append_order([1, 1, 1])
    h2.subsong.start_order = 1
    h2.subsong.restart_order = 1
    h2.set_note(0, 0, 0, "A-4")
    h1.second_chip = h2
    subs = discover_subsongs(h1)
    hidden = [s for s in subs if not s.is_declared]
    assert len(hidden) == 1
    assert hidden[0].start_order == 0
    assert hidden[0].has_notes is True

    # 4.4: 48828 mHz cumulative float addition must never put ch 3 ahead of ch 0 at identical ticks
    m1 = VT2Song(n_rows=64, speed=3, int_freq=48828)
    m2 = VT2Song(n_rows=64, speed=6, int_freq=48828)
    for r in range(64):
        m1.set_note(0, r, 0, "C-4")
        if r % 2 == 0:
            m2.set_note(0, r, 0, "E-4")
    m1.second_chip = m2
    evs_48 = list(m1.iter_note_events(max_loops=2))
    tick_ch_keys = [(e.start_tick, e.channel) for e in evs_48]
    assert tick_ch_keys == sorted(tick_ch_keys)


# ---------------------------------------------------------------------------
# #149: Stream sniffing across 4096-byte boundary, oversized non-seekable streams,
#       dense Track._peek_fast()
# ---------------------------------------------------------------------------


def test_v124_vt2_split_module_header_across_4096_boundary() -> None:
    vt = VT2Song(n_rows=4, title="BoundaryVT2")
    vt.set_note(0, 0, 0, "C-4")
    padded = (b" " * 4092) + vt.to_bytes()
    assert detect_format(io.BytesIO(padded), filename="boundary.vt2") == "vt2"
    pr_stream = probe_file(io.BytesIO(padded), filename="boundary.vt2")
    assert pr_stream.detected_format == "vt2"
    assert pr_stream.supported is True
    assert pr_stream.metadata["title"] == "BoundaryVT2"
    loaded = load_song(io.BytesIO(padded), filename="boundary.vt2")
    assert loaded.title == "BoundaryVT2"


def test_v124_oversized_non_seekable_streams_preserve_label_and_format() -> None:
    # Oversized non-seekable instrument stream reports "Instrument file..."
    big_fui = b"FINS" + (b"\x00" * 4096)
    pr_ins = probe_instrument(
        _NonSeekableStream(big_fui),
        filename="big.fui",
        max_decompressed_bytes=1024,
    )
    assert pr_ins.supported is False
    # Note: read_cap = max(DEFAULT_MAX_DECOMPRESSED_BYTES, limit); test via monkeypatch or tiny cap
    # Direct _containers.inspect_stream test with small read_cap verifies both label and retained head!
    from pulseroll import _containers, probe as _probe

    insp_ins = _containers.inspect_stream(
        _NonSeekableStream(big_fui),
        name="big.fui",
        limit=1024,
        read_cap=1024,
        restore_position=False,
        classifier=lambda _n, _d: True,
        known_extensions=(".fui",),
        item_label="instrument",
    )
    assert insp_ins.exceeded is True
    assert insp_ins.data.startswith(b"FINS")

    with pytest.raises(FormatError, match="Instrument file exceeds maximum allowed size"):
        _containers.read_unwrapped_source(
            _NonSeekableStream(big_fui),
            filename="big.fui",
            max_decompressed_bytes=1024,
            max_raw_bytes=1024,
            item_label="instrument",
        )

    # Oversized non-seekable module stream retains prefix so probe_file preserves detected_format & loader
    old_cap = _probe._MAX_PROBE_READ_BYTES
    try:
        _probe._MAX_PROBE_READ_BYTES = 2048
        big_ftm = b"FamiTracker Module" + (b"\x00" * 5000)
        res_mod = probe_file(_NonSeekableStream(big_ftm), filename="huge.ftm", max_decompressed_bytes=2048)
        assert res_mod.supported is False
        assert res_mod.detected_format == "ftm"
        assert res_mod.loader == "FTMSong"
        assert any("Module file exceeds maximum allowed size" in e for e in res_mod.errors)
    finally:
        _probe._MAX_PROBE_READ_BYTES = old_cap


def test_v124_dense_track_peek_fast() -> None:
    tr = Track(8)
    tr.set_cell(2, Cell("C-4", 1))
    # Force dense materialization (tr._cells is not None)
    cells = tr.cells
    assert tr.is_materialized is True
    assert len(cells) == 8

    assert tr._peek_fast(-1) is None
    assert tr._peek_fast(8) is None
    assert tr._peek_fast(0) is None  # empty dense cell returns None
    c2 = tr._peek_fast(2)
    assert c2 is not None and c2.note == "C-4" and c2.instrument == 1

    # Clearing cell in-place on materialized Track makes _peek_fast return None
    cells[2].note = ""
    cells[2].instrument = None
    assert tr._peek_fast(2) is None
    assert tuple(int(p) for p in pr.__version__.split(".")[:3]) >= (1, 2, 4)
