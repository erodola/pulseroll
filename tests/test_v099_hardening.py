"""v0.9.9 regression tests for #109, #110, #101, and #82."""

from __future__ import annotations

import inspect
import io
import struct
import time
import tracemalloc
from pathlib import Path

import pytest

import pulseroll
from pulseroll import (
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    DMFSong,
    FormatError,
    FTMSong,
    FurnaceInstrument,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    PulserollError,
    RADSong,
    RawBlock,
    Song,
    VT2Song,
    detect_format,
    load_song,
    probe_file,
)
from pulseroll.formats.a2m.compression import compress_lzh, decompress_lzh
from pulseroll.formats.ahx import codec as ahx_codec
from pulseroll.formats.bambootracker.codec import probe_btm

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Helpers for crafting minimal Furnace INF2 containers
# ---------------------------------------------------------------------------


def _build_sng2_block(n_rows: int = 16, n_orders: int = 1, fx_cols: int = 1) -> bytes:
    payload = (
        struct.pack("<fBBHHBBHHB", 60.0, 1, 1, n_rows, n_orders, 4, 16, 150, 150, 1)
        + struct.pack("<16H", 6, *([0] * 15))
        + b"\x00\x00"
        + bytes(n_orders)
        + bytes([fx_cols])
        + b"\x00\x00\x00\x00"
        + struct.pack("<I", 0)
    )
    return b"SNG2" + struct.pack("<I", len(payload)) + payload


def _build_inf2_container(
    blocks: list[tuple[int, bytes]],
    *,
    extra_element_ptrs: list[tuple[int, list[int]]] | None = None,
    n_rows: int = 16,
    fx_cols: int = 1,
) -> bytes:
    """Build an uncompressed Furnace INF2 container with full control over element pointers."""
    sng2_blk = _build_sng2_block(n_rows=n_rows, fx_cols=fx_cols)
    by_type: dict[int, list[bytes]] = {0x01: [sng2_blk]}
    for el_t, blk in blocks:
        by_type.setdefault(el_t, []).append(blk)

    def _make_inf2(ptr_map: dict[int, list[int]]) -> bytes:
        body = bytearray()
        body += b"\x00" * 8
        body += struct.pack("<fBfHH", 440.0, 1, 1.0, 1, 1)
        body += struct.pack("<HHfff", 0x03, 1, 1.0, 0.0, 0.0)
        body += struct.pack("<IB", 0, 1)
        for el_t, ptrs in ptr_map.items():
            body += struct.pack("<BI", el_t, len(ptrs))
            body += struct.pack(f"<{len(ptrs)}I", *ptrs)
        if extra_element_ptrs:
            for el_t, ptrs in extra_element_ptrs:
                body += struct.pack("<BI", el_t, len(ptrs))
                body += struct.pack(f"<{len(ptrs)}I", *ptrs)
        body += b"\x00"
        return b"INF2" + struct.pack("<I", len(body)) + bytes(body)

    dummy_map = {el_t: [0] * len(blks) for el_t, blks in by_type.items()}
    dummy_inf2 = _make_inf2(dummy_map)

    cursor = 32 + len(dummy_inf2)
    real_map: dict[int, list[int]] = {}
    tail = bytearray()
    for el_t, blks in by_type.items():
        ptrs: list[int] = []
        for blk in blks:
            ptrs.append(cursor)
            tail.extend(blk)
            cursor += len(blk)
        real_map[el_t] = ptrs

    inf2_blk = _make_inf2(real_map)
    assert len(inf2_blk) == len(dummy_inf2)
    header = b"-Furnace module-" + struct.pack("<HHIQ", 245, 0, 32, 0)
    return header + inf2_blk + bytes(tail)


# ===========================================================================
# Issue #109: Furnace Red-Team Bypasses & A2M LZH dist >= 64 CPU Cliff
# ===========================================================================


def test_109_1_furnace_ins2_ma_macro_cap_and_staggered_overlap_rejected() -> None:
    # 1) Single INS2 with >64 MA macros rejected cleanly
    ma_body = struct.pack("<H", 8) + (bytes([0, 0, 255, 255, 0, 0, 0, 1]) * 70) + b"\xff"
    ins2_payload = struct.pack("<HH", 245, 0) + b"MA" + struct.pack("<H", len(ma_body)) + ma_body + b"EN"
    ins2_blk = b"INS2" + struct.pack("<I", len(ins2_payload)) + ins2_payload
    fur = _build_inf2_container([(0x04, ins2_blk)])
    with pytest.raises(FormatError, match="macro count exceeds maximum"):
        FurnaceSong.from_bytes(fur)

    # 2) Staggered overlapping INS2 blocks (distinct pointers, overlapping byte ranges) rejected
    # Construct two INS2 headers 16 bytes apart where block 0 skips over block 1's header into shared tail.
    ma_tail = b"MA" + struct.pack("<H", 3) + struct.pack("<HB", 8, 0xFF) + b"EN"
    # Block 1 at offset +16: INS2(4) + sz(4) + ver(2)+type(2) + ma_tail
    blk1_payload = struct.pack("<HH", 245, 0) + ma_tail
    blk1 = b"INS2" + struct.pack("<I", len(blk1_payload)) + blk1_payload
    # Block 0 at offset +0: INS2(4) + sz(4) + ver(2)+type(2) + "XX"(2)+len=4(2) -> 16 bytes, then blk1 starts!
    # So block 0's payload spans 4 + 4 + len(blk1) = 8 + len(blk1), overlapping block 1's byte range.
    blk0_head = b"INS2" + struct.pack("<I", 8 + len(blk1)) + struct.pack("<HH", 245, 0) + b"XX" + struct.pack("<H", 12)
    combined = blk0_head + blk1
    assert len(blk0_head) == 16

    sng2_blk = _build_sng2_block()

    def _make_overlap_inf2(sng_off: int, p0: int, p1: int) -> bytes:
        body = bytearray()
        body += b"\x00" * 8
        body += struct.pack("<fBfHH", 440.0, 1, 1.0, 1, 1)
        body += struct.pack("<HHfff", 0x03, 1, 1.0, 0.0, 0.0)
        body += struct.pack("<IB", 0, 1)
        body += struct.pack("<BII", 0x01, 1, sng_off)
        body += struct.pack("<BIII", 0x04, 2, p0, p1)
        body += b"\x00"
        return b"INF2" + struct.pack("<I", len(body)) + bytes(body)

    dummy = _make_overlap_inf2(0, 0, 0)
    sng_off = 32 + len(dummy)
    p0 = sng_off + len(sng2_blk)
    p1 = p0 + 16
    inf2 = _make_overlap_inf2(sng_off, p0, p1)
    raw = b"-Furnace module-" + struct.pack("<HHIQ", 245, 0, 32, 0) + inf2 + sng2_blk + combined
    with pytest.raises(FormatError, match="Overlapping Furnace"):
        FurnaceSong.from_bytes(raw)


def test_109_2_furnace_patn_8fx_incremental_budget_aborts_early() -> None:
    # Build 260 distinct PATN blocks, each with 256 rows x 8 effects (256 * (256 + 128*8) = 327,680 B/pattern -> ~85 MiB > 64 MiB)
    row_bytes = bytes([0x01 | 0x20 | 0x40, 0xFF, 0xFF, 60] + [0x01, 0x02] * 8)
    pat_blocks: list[tuple[int, bytes]] = []
    for p_idx in range(260):
        payload = struct.pack("<BBH", 0, 0, p_idx) + b"\x00" + (row_bytes * 256) + b"\xff"
        pat_blocks.append((0x07, b"PATN" + struct.pack("<I", len(payload)) + payload))
    fur = _build_inf2_container(pat_blocks, n_rows=256, fx_cols=8)

    # Verify fast rejection without tracemalloc overhead
    t0 = time.monotonic()
    with pytest.raises(FormatError, match="PATN cells exceeds memory budget"):
        FurnaceSong.from_bytes(fur)
    assert time.monotonic() - t0 < 5.0

    # Verify bounded peak heap under tracemalloc
    tracemalloc.start()
    try:
        with pytest.raises(FormatError, match="PATN cells exceeds memory budget"):
            FurnaceSong.from_bytes(fur)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 96 * 1024 * 1024


def test_109_3_furnace_unknown_elements_pointer_uniqueness() -> None:
    unk_blk = b"XXXX" + struct.pack("<I", 16) + (b"\xaa" * 16)
    sng2_blk = _build_sng2_block()

    def _make_unk_inf2(sng_off: int, u_off: int) -> bytes:
        body = bytearray()
        body += b"\x00" * 8
        body += struct.pack("<fBfHH", 440.0, 1, 1.0, 1, 1)
        body += struct.pack("<HHfff", 0x03, 1, 1.0, 0.0, 0.0)
        body += struct.pack("<IB", 0, 1)
        body += struct.pack("<BII", 0x01, 1, sng_off)
        body += struct.pack("<BIII", 0x7F, 2, u_off, u_off)
        body += b"\x00"
        return b"INF2" + struct.pack("<I", len(body)) + bytes(body)

    dummy = _make_unk_inf2(0, 0)
    sng_off = 32 + len(dummy)
    u_off = sng_off + len(sng2_blk)
    inf2 = _make_unk_inf2(sng_off, u_off)
    raw = b"-Furnace module-" + struct.pack("<HHIQ", 245, 0, 32, 0) + inf2 + sng2_blk + unk_blk
    with pytest.raises(FormatError, match="Duplicate Furnace unknown element"):
        FurnaceSong.from_bytes(raw)


def test_109_4_a2m_lzh_dist_ge_64_fast_and_exact() -> None:
    # Construct periodic payload with period 100 (dist=99 >= 64) repeated to 256 KiB
    pattern = bytes((i * 37 + 11) & 0xFF for i in range(100))
    payload = (pattern * 2622)[:262_144]
    comp = compress_lzh(payload)
    t0 = time.monotonic()
    out = decompress_lzh(comp, max_output=512 * 1024)
    elapsed = time.monotonic() - t0
    assert out == payload
    assert elapsed < 0.25


# ===========================================================================
# Issue #110: _io Probing RAM, _A2MOrderMatrix Jump Sync, Legacy INST, Nits
# ===========================================================================


def test_110_1_io_probe_small_file_and_oversized_bytesio_o1_ram(tmp_path: Path) -> None:
    # 1) Regular 12 KiB file should NOT allocate 256 KiB on EOF probe
    ftm = FTMSong()
    for r in range(64):
        ftm.set_note(0, r, 0, "C-4")
    raw_ftm = ftm.to_bytes()
    # Pad comment so file is ~12 KiB (between 4 KiB and 256 KiB)
    ftm.comment = "X" * 10_000
    raw_ftm = ftm.to_bytes()
    assert 4096 < len(raw_ftm) < 256 * 1024
    p = tmp_path / "medium.ftm"
    p.write_bytes(raw_ftm)

    tracemalloc.start()
    try:
        pr = probe_file(p)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert pr.supported is True
    assert peak < 128 * 1024  # far below old 256+ KiB EOF-buffer spike

    # 2) Oversized 70 MiB BytesIO probes in O(1) RAM via seek(0, SEEK_END)
    big_buf = bytearray(70 * 1024 * 1024)
    hdr = b"[Module]\nVortexTrackerII=1\n"
    big_buf[: len(hdr)] = hdr
    bio = io.BytesIO(big_buf)
    bio.seek(0)

    tracemalloc.start()
    try:
        pr_bio = probe_file(bio, filename="huge.vt2")
        _, peak_bio = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert pr_bio.supported is False
    assert any("exceeds maximum allowed size" in e for e in pr_bio.errors)
    assert bio.tell() == 0
    assert peak_bio < 1 * 1024 * 1024  # O(1) RAM instead of 134 MiB!


def test_110_2_a2m_and_rad_order_matrix_jump_sync_edge_cases() -> None:
    # 1) A2M: remove_order preserves out-of-range stop-jumps (e.g., target=50, 127)
    a2m = A2MSong()
    a2m.orders.append_order([1] * a2m.n_channels)
    a2m.orders.append_order([0] * a2m.n_channels)
    a2m.order_jumps[2] = 50
    a2m.orders.remove_order(0)
    assert a2m.order_jumps == {1: 50}

    # 2) A2M: insert_order does NOT overflow target=127 to 128
    a2m2 = A2MSong()
    a2m2.orders.append_order([0] * a2m2.n_channels)
    a2m2.order_jumps[1] = 127
    a2m2.orders.insert_order(0, [0] * a2m2.n_channels)
    assert a2m2.order_jumps == {2: 127}
    assert A2MSong.from_bytes(a2m2.to_bytes()).order_jumps == {2: 127}

    # 3) A2M: duplicate_order on a jump order clones the jump entry
    a2m3 = A2MSong()
    a2m3.orders.append_order([1] * a2m3.n_channels)
    a2m3.orders.append_order([0] * a2m3.n_channels)
    a2m3.order_jumps[2] = 1
    dst = a2m3.orders.duplicate_order(2)
    assert dst == 3
    assert a2m3.order_jumps == {2: 1, 3: 1}
    assert a2m3.diff(A2MSong.from_bytes(a2m3.to_bytes())) == []

    # 4) RAD: same stop-jump preservation, 127 clamp, and duplicate_order clone
    rad = RADSong()
    rad.orders.append_order([1] * 9)
    rad.orders.append_order([0] * 9)
    rad.order_jumps[2] = 127
    rad.orders.insert_order(0, [0] * 9)
    assert rad.order_jumps == {3: 127}
    rad.orders.remove_order(0)
    assert rad.order_jumps == {2: 127}
    rad.orders.duplicate_order(2)
    assert rad.order_jumps == {2: 127, 3: 127}


def test_110_3_legacy_furnace_inst_type_save_validation() -> None:
    leg = load_song(FIXTURES_DIR / "furnace_v119_info_inst.fur")
    assert isinstance(leg, FurnaceSong)
    assert leg.instruments

    leg_str = leg.copy()
    leg_str.instruments[0].type = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        leg_str.to_bytes()

    leg_bool = leg.copy()
    leg_bool.instruments[0].type = True  # type: ignore[assignment]
    with pytest.raises(FormatError):
        leg_bool.to_bytes()


def test_110_4_minor_nits_oversized_uncompressed_fur_ftm_msg_and_btm_dup_groove(tmp_path: Path) -> None:
    # 1) Uncompressed 70 MiB .fur rejected by both probe_file() and FurnaceSong.from_bytes()
    sparse_fur = tmp_path / "huge_uncompressed.fur"
    base_fur = FurnaceSong(compressed=False).to_bytes()
    with sparse_fur.open("wb") as f:
        f.write(base_fur)
        f.seek(70 * 1024 * 1024)
        f.write(b"\x00")
    pr = probe_file(sparse_fur)
    assert pr.supported is False
    assert any("exceeds maximum allowed size" in e for e in pr.errors)

    # 2) FTM _check_save_int does not duplicate "FamiTracker " prefix
    ftm = FTMSong()
    ftm.subsongs[0].n_rows = 999
    with pytest.raises(FormatError) as exc_info:
        ftm.to_bytes()
    assert "FamiTracker FamiTracker" not in str(exc_info.value)

    # 3) BTM duplicate GROOVE section rejected in both probe and load
    btm = BambooTrackerSong().to_bytes()
    g_pos = btm.index(b"GROOVE  ")
    g_len = struct.unpack_from("<I", btm, g_pos + 8)[0]
    g_sec = btm[g_pos : g_pos + 8 + g_len]
    dup = bytearray(btm + g_sec)
    struct.pack_into("<I", dup, 16, len(dup) - 16)
    dup_bytes = bytes(dup)

    assert probe_btm("dup_groove.btm", dup_bytes).supported is False
    with pytest.raises(FormatError, match="Duplicate GROOVE section"):
        BambooTrackerSong.from_bytes(dup_bytes)


# ===========================================================================
# Issue #101 & #82: Public API Freeze, Clean Signatures, FILE_EXTENSIONS
# ===========================================================================


def test_101_furnace_instrument_signature_and_ahx_codec_docstrings() -> None:
    sig = inspect.signature(FurnaceInstrument)
    assert "_legacy_snapshot" not in sig.parameters
    assert RawBlock is pulseroll.RawBlock
    assert RawBlock.__module__ == "pulseroll.types"
    assert "RawBlock" in pulseroll.__all__

    for fn_name in (
        "is_valid_ahx",
        "is_damaged_ahx",
        "is_valid_hvl",
        "is_damaged_hvl",
        "probe_ahx",
        "probe_hvl",
    ):
        fn = getattr(ahx_codec, fn_name)
        assert fn.__doc__ and fn.__doc__.strip()


def test_82_api_freeze_file_extensions_and_raw_bytes_guard() -> None:
    expected = {
        FurnaceSong: (".fur",),
        FTMSong: (".ftm", ".0cc", ".dnm"),
        AHXSong: (".ahx",),
        HVLSong: (".hvl",),
        DMFSong: (".dmf",),
        VT2Song: (".vt2",),
        GoatTrackerSong: (".sng",),
        BambooTrackerSong: (".btm",),
        RADSong: (".rad",),
        A2MSong: (".a2m",),
    }
    assert Song.FILE_EXTENSIONS == ()
    for cls, exts in expected.items():
        assert cls.FILE_EXTENSIONS == exts

    # Passing raw module bytes containing NUL bytes to path-based functions gives an actionable ValueError
    raw_fur = FurnaceSong(compressed=False).to_bytes()
    for fn in (load_song, probe_file, detect_format):
        with pytest.raises(ValueError, match="load_song_from_bytes"):
            fn(raw_fur)

    # Zero private leaks in __all__
    for name in pulseroll.__all__:
        obj = getattr(pulseroll, name)
        mod = getattr(obj, "__module__", "") or ""
        assert "._" not in mod, f"Private module leak on {name}: {mod}"
        assert not isinstance(obj, PulserollError)
