"""v0.9.8 regression tests for #107 (probe/load parity & edge cases) and #106 (red-team DoS hardening)."""

from __future__ import annotations

import copy
import io
import struct
import time
import tracemalloc
import warnings
import zlib
from pathlib import Path

import pytest

import pulseroll
from pulseroll import (
    A2MSong,
    BambooTrackerSong,
    BTMADPCMSample,
    DMFSong,
    FormatError,
    FTMSong,
    FurnaceSong,
    OrderMatrix,
    PulserollError,
    RADSong,
    SampleBuffer,
    VT2Song,
    Wavetable,
    detect_format,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll import _io
from pulseroll.formats.a2m.compression import decompress_lzh
from pulseroll.formats.bambootracker.codec import probe_btm
from pulseroll.formats.rad.codec import decode_rad_description
from pulseroll.formats.vt2.codec import is_valid_vt2

# ---------------------------------------------------------------------------
# Helpers for crafting minimal synthetic payloads
# ---------------------------------------------------------------------------


def _build_minimal_fur_raw(*, extra_ins2_ptrs: list[int] | None = None, extra_pat_ptrs: list[int] | None = None, extra_sng2_ptrs: list[int] | None = None, ins2_body: bytes | None = None) -> bytes:
    """Build a valid uncompressed Furnace INF2 binary with optional aliased pointers."""
    sng2_payload = (
        struct.pack("<fBBHHBBHHB", 60.0, 1, 1, 16, 1, 4, 16, 150, 150, 1)
        + struct.pack("<16H", 6, *([0] * 15))
        + b"\x00\x00"  # name, comment
        + b"\x00"  # 1 channel x 1 order
        + b"\x01"  # fx_cols
        + b"\x00"  # hide
        + b"\x00"  # collapse
        + b"\x00"  # ch_names
        + b"\x00"  # ch_short
        + struct.pack("<I", 0)  # ch_colors
    )
    if ins2_body is None:
        ins2_body = struct.pack("<HB", 245, 0) + b"EN"
    patn_payload = struct.pack("<BBH", 0, 0, 0) + b"\x00" + b"\xff"

    # Compute block layout:
    # 0..32: header ("-Furnace module-", ver=245, res=0, info_ptr=32, res=0)
    # 32..?: INF2 block (patch pointers after computing offsets)
    sng2_block = b"SNG2" + struct.pack("<I", len(sng2_payload)) + sng2_payload
    ins2_block = b"INS2" + struct.pack("<I", len(ins2_body)) + ins2_body
    patn_block = b"PATN" + struct.pack("<I", len(patn_payload)) + patn_payload

    def _build_inf2(sng_off: int, ins_off: int, pat_off: int) -> bytes:
        body = bytearray()
        body += b"\x00" * 8  # 8 cstrs
        body += struct.pack("<fBfHH", 440.0, 1, 1.0, 1, 1)  # tuning, auto, vol, total_ch=1, num_chips=1
        body += struct.pack("<HHfff", 0x03, 1, 1.0, 0.0, 0.0)  # 1 chip
        body += struct.pack("<IB", 0, 1)  # patchbay=0, auto_patchbay=1
        # SNG2 element list (0x01)
        s_ptrs = [sng_off if p == -1 else p for p in (extra_sng2_ptrs or [-1])]
        body += struct.pack("<BI", 0x01, len(s_ptrs)) + struct.pack(f"<{len(s_ptrs)}I", *s_ptrs)
        # INS2 element list (0x04)
        i_ptrs = [ins_off if p == -1 else p for p in (extra_ins2_ptrs or [-1])]
        body += struct.pack("<BI", 0x04, len(i_ptrs)) + struct.pack(f"<{len(i_ptrs)}I", *i_ptrs)
        # PATN element list (0x07)
        p_ptrs = [pat_off if p == -1 else p for p in (extra_pat_ptrs or [-1])]
        body += struct.pack("<BI", 0x07, len(p_ptrs)) + struct.pack(f"<{len(p_ptrs)}I", *p_ptrs)
        body += b"\x00"  # end of elements
        return b"INF2" + struct.pack("<I", len(body)) + bytes(body)

    dummy_inf2 = _build_inf2(0, 0, 0)
    sng_off = 32 + len(dummy_inf2)
    ins_off = sng_off + len(sng2_block)
    pat_off = ins_off + len(ins2_block)
    inf2_block = _build_inf2(sng_off, ins_off, pat_off)
    assert len(inf2_block) == len(dummy_inf2)
    header = b"-Furnace module-" + struct.pack("<HHIQ", 245, 0, 32, 0)
    return header + inf2_block + sng2_block + ins2_block + patn_block


def _build_ftm_with_block(tag16: bytes, bver: int, payload: bytes) -> bytes:
    """Build a minimal valid FTM file with an additional custom block before END."""
    base = FTMSong().to_bytes()
    end_idx = base.rfind(b"END")
    assert end_idx > 0
    block = tag16 + struct.pack("<II", bver, len(payload)) + payload
    return base[:end_idx] + block + base[end_idx:]


# ===========================================================================
# Issue #107: Probe / Load Parity & Edge-Case Fixes
# ===========================================================================


def test_107_ftm_empty_block_tag_rejected_in_both_probe_and_load() -> None:
    bad = _build_ftm_with_block(b"\x00" * 16, 1, b"")
    pr = probe_bytes(bad, filename="bad.ftm")
    assert pr.supported is False
    with pytest.raises(FormatError, match="Empty FamiTracker block tag"):
        load_song_from_bytes(bad, filename="bad.ftm")


def test_107_btm_omitted_groove_section_probe_load_parity() -> None:
    """When GROOVE section is omitted, groove_idx=0 uses the default [[6, 6]] groove in both probe and load."""
    song = BambooTrackerSong()
    song.subsongs[0].groove_idx = 0
    song.subsongs[0].use_tempo = False
    full = song.to_bytes()
    pos = 24
    kept = bytearray(full[:24])
    while pos + 12 <= len(full):
        tag = full[pos : pos + 8]
        slen = struct.unpack_from("<I", full, pos + 8)[0]
        end = pos + 8 + slen
        if tag != b"GROOVE  ":
            kept.extend(full[pos:end])
        pos = end
    eof_off = len(kept) - 16
    struct.pack_into("<I", kept, 16, eof_off)
    data = bytes(kept)

    pr = probe_btm("nogroove.btm", data)
    assert pr.supported is True, pr.errors
    loaded = BambooTrackerSong.from_bytes(data)
    assert len(loaded.grooves) == 1
    assert loaded.subsongs[0].use_tempo is False
    assert loaded.subsongs[0].groove_idx == 0


def test_107_btm_invalid_fx_width_rejected_in_probe_and_load() -> None:
    """In BTM v>=0x010201, track effect column count > 3 (0-based, i.e., >4 cols) must fail in both probe and load."""
    song = BambooTrackerSong()
    data = bytearray(song.to_bytes())
    song_pos = data.index(b"SONG    ")
    fx_w_offset = song_pos + 38
    data[fx_w_offset] = 5
    corrupted = bytes(data)

    pr = probe_btm("bad_fxw.btm", corrupted)
    assert pr.supported is False
    with pytest.raises(FormatError):
        BambooTrackerSong.from_bytes(corrupted)


def test_107_vt2_third_module_past_64kib_rejected_by_is_valid_vt2() -> None:
    vt = VT2Song()
    base = vt.to_bytes()
    # Pad first module with >65 KiB of blank/comment-free pattern padding or a 2nd + 3rd [Module] after 65 KiB.
    pad_line = (b"....|..|--- .... ....|--- .... ....|--- .... ....\n" * 1500)  # ~75 KiB
    # Insert a 2nd [Module] and a 3rd [Module] past 64 KiB
    payload = base + b"\n" + pad_line + b"\n[Module]\nTitle=Two\n\n[Module]\nTitle=Three\n"
    assert len(payload) > 65536
    assert is_valid_vt2(payload) is False
    pr = probe_bytes(payload, filename="three.vt2")
    assert pr.supported is False
    with pytest.raises(FormatError):
        VT2Song.from_bytes(payload)


def test_107_io_peek_no_runtime_warning_with_1_byte_buffer(tmp_path: Path) -> None:
    p = tmp_path / "tiny.bin"
    p.write_bytes(b"ABCD1234")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert _io.peek(p, max_bytes=1) == b"A"
        data, is_complete, exceeded = _io.peek_progressive(p, initial_bytes=1, extended_bytes=4)
        assert data == b"ABCD1234"
        assert is_complete is True
        assert exceeded is False
    runtime_warns = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert runtime_warns == []


def test_107_slot_copy_subclass_with_weakref_and_dict() -> None:
    class WeakADPCM(BTMADPCMSample):
        __slots__ = ("__weakref__", "__dict__")

    s = WeakADPCM(name="kick", raw_adpcm=b"\x11\x22")
    s.extra_tag = "ok"
    c = copy.copy(s)
    dc = copy.deepcopy(s)
    assert isinstance(c, WeakADPCM) and isinstance(dc, WeakADPCM)
    assert c.name == "kick" and dc.name == "kick"
    assert c._raw_adpcm == b"\x11\x22"
    assert c.__dict__ is not s.__dict__
    assert dc.__dict__ is not s.__dict__

    class WeakSample(SampleBuffer):
        __slots__ = ("__weakref__", "__dict__")

    sb = WeakSample(name="snare")
    sb.note_tag = 123
    sb_copy = copy.copy(sb)
    sb_deep = copy.deepcopy(sb)
    assert sb_copy.name == "snare" and sb_deep.name == "snare"
    assert sb_copy.__dict__ is not sb.__dict__

    class WeakWave(Wavetable):
        __slots__ = ("__weakref__", "__dict__")

    wt = WeakWave(data=[1, 2, 3])
    wt_copy = copy.copy(wt)
    wt_deep = copy.deepcopy(wt)
    assert list(wt_copy.data) == [1, 2, 3] and list(wt_deep.data) == [1, 2, 3]
    assert wt_copy.__dict__ is not wt.__dict__

    class WeakOM(OrderMatrix):
        __slots__ = ("__weakref__", "__dict__")

    om = WeakOM(2, [[0, 1]])
    om_copy = copy.copy(om)
    om_deep = copy.deepcopy(om)
    assert om_copy.n_orders == 1 and om_deep.n_orders == 1
    assert om_copy.__dict__ is not om.__dict__


def test_107_save_time_validation_for_mutated_invalid_fields() -> None:
    # Furnace: invalid inst.type / sub.n_rows
    fur = FurnaceSong()
    fur.subsongs[0].n_rows = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        fur.to_bytes()

    fur2 = FurnaceSong()
    fur2.instruments.append(pulseroll.FurnaceInstrument(name="i0"))
    fur2.instruments[0].type = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        fur2.to_bytes()

    # FTM: invalid effect_columns and dpcm_keymap
    ftm = FTMSong()
    ftm.subsongs[0].effect_columns = ["x"] * ftm.n_channels  # type: ignore[assignment]
    with pytest.raises(FormatError):
        ftm.to_bytes()

    ftm2 = FTMSong()
    ftm2.instruments.append(pulseroll.FTMInstrument(name="dpcm", dpcm_keymap={12: (0,)}))  # type: ignore[dict-item]
    with pytest.raises(FormatError):
        ftm2.to_bytes()


# ===========================================================================
# Issue #106: Red-Team Resource-Amplification Hardening
# ===========================================================================


def test_106_1_furnace_pointer_aliasing_rejected_instantly() -> None:
    # Reproducer: 512 aliased INS2 pointers -> instant FormatError
    aliased_ins = _build_minimal_fur_raw(extra_ins2_ptrs=[-1] * 512)
    t0 = time.monotonic()
    with pytest.raises(FormatError, match="Duplicate Furnace INS2/INST"):
        FurnaceSong.from_bytes(aliased_ins)
    assert time.monotonic() - t0 < 0.5

    # Aliased SNG2 pointers
    aliased_sng = _build_minimal_fur_raw(extra_sng2_ptrs=[-1, -1])
    with pytest.raises(FormatError, match="Duplicate Furnace SNG2"):
        FurnaceSong.from_bytes(aliased_sng)

    # Aliased PATN pointers
    aliased_pat = _build_minimal_fur_raw(extra_pat_ptrs=[-1, -1])
    with pytest.raises(FormatError, match="Duplicate Furnace PATN/PATR"):
        FurnaceSong.from_bytes(aliased_pat)

    # Non-aliased INS2 with >256 features rejected cleanly
    many_feats = struct.pack("<HB", 245, 0) + (b"NA\x01\x00\x00" * 300) + b"EN"
    many_feat_fur = _build_minimal_fur_raw(ins2_body=many_feats)
    with pytest.raises(FormatError, match="feature count exceeds maximum"):
        FurnaceSong.from_bytes(many_feat_fur)


def test_106_2_probe_and_detect_bounded_read_on_huge_files(tmp_path: Path) -> None:
    # 1) Unrecognized 16 MiB file -> reads only <= 4 KiB and allocates tiny heap
    big_bin = tmp_path / "random_junk.bin"
    big_bin.write_bytes(b"\xde\xad\xbe\xef" * (4 * 1024 * 1024))  # 16 MiB

    tracemalloc.start()
    try:
        pr = probe_file(big_bin)
        fmt = detect_format(big_bin)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert pr.supported is False
    assert fmt is None
    assert peak < 2 * 1024 * 1024  # well under 2 MiB (no 16 MiB full read!)

    # 2) Oversized >64 MiB stream with recognized VT2 magic -> stops at limit without OOM
    class _CountingVT2Stream(io.RawIOBase):
        def __init__(self, total_size: int) -> None:
            self._total = total_size
            self._pos = 0
            self.bytes_read = 0

        def readable(self) -> bool:
            return True

        def read(self, size: int = -1) -> bytes:
            if self._pos >= self._total:
                return b""
            if size is None or size < 0:
                size = self._total - self._pos
            take = min(size, self._total - self._pos)
            prefix = b"[Module]\nVortexTrackerII=1\n" if self._pos == 0 else b""
            chunk = prefix + b" " * max(0, take - len(prefix))
            chunk = chunk[:take]
            self._pos += len(chunk)
            self.bytes_read += len(chunk)
            return chunk

    # Sparse file > 64 MiB on disk with valid 4 KiB ASCII VT2 prefix -> rejected via st_size without reading 70 MiB
    sparse_vt2 = tmp_path / "huge.vt2"
    with sparse_vt2.open("wb") as f:
        header_txt = b"[Module]\nVortexTrackerII=1\n"
        f.write(header_txt + b" " * (4096 - len(header_txt)))
        f.seek(70 * 1024 * 1024)
        f.write(b"\n")

    tracemalloc.start()
    try:
        pr2 = probe_file(sparse_vt2)
        fmt2 = detect_format(sparse_vt2)
        _, peak2 = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert pr2.supported is False
    assert any("exceeds maximum allowed size" in e for e in pr2.errors)
    assert fmt2 == "vt2"
    assert peak2 < 2 * 1024 * 1024

    # Non-seekable stream > 64 MiB stops cleanly at max_total_bytes without OOM
    stream = _CountingVT2Stream(70 * 1024 * 1024)
    pr3 = probe_file(stream, filename="huge.vt2")
    assert pr3.supported is False
    assert any("exceeds maximum allowed size" in e for e in pr3.errors)
    assert stream.bytes_read <= 65 * 1024 * 1024


def test_106_3_furnace_and_dmf_zlib_bomb_probe_rejects_with_bounded_ram(tmp_path: Path) -> None:
    # 100 MiB Furnace zlib bomb (compresses to ~100 KiB)
    fur_header = b"-Furnace module-" + struct.pack("<HHII", 245, 0, 32, 0) + b"INF2" + struct.pack("<I", 0)
    co = zlib.compressobj(level=9)
    chunks = [co.compress(fur_header)]
    zeros = b"\x00" * (1024 * 1024)
    for _ in range(100):
        chunks.append(co.compress(zeros))
    chunks.append(co.flush())
    fur_bomb = b"".join(chunks)

    tracemalloc.start()
    try:
        pr_bytes = probe_bytes(fur_bomb, filename="bomb.fur")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert pr_bytes.supported is False
    assert peak < 4 * 1024 * 1024

    bomb_path = tmp_path / "bomb.fur"
    bomb_path.write_bytes(fur_bomb)
    pr_file = probe_file(bomb_path)
    assert pr_file.supported is False

    # 100 MiB DMF zlib bomb
    dmf_header = b".DelekDefleMask." + bytes([0x18, 0x02])
    co2 = zlib.compressobj(level=9)
    chunks2 = [co2.compress(dmf_header)]
    for _ in range(100):
        chunks2.append(co2.compress(zeros))
    chunks2.append(co2.flush())
    dmf_bomb = b"".join(chunks2)

    pr_dmf = probe_bytes(dmf_bomb, filename="bomb.dmf")
    assert pr_dmf.supported is False


def test_106_4_a2m_lzh_dist1_fast_and_dense_cell_caps() -> None:
    # Exact 19-byte LZH dist=1 bomb that previously took ~3.23s: must finish in <0.1s now!
    bomb = bytes.fromhex("ff00001c02ff70000000000000000000000000")
    t0 = time.monotonic()
    with pytest.raises(PulserollError):
        decompress_lzh(bomb, max_output=64 * 1024 * 1024)
    elapsed = time.monotonic() - t0
    assert elapsed < 0.25

    # Verify max_output bound is still strictly enforced
    with pytest.raises(FormatError, match="exceeds limit"):
        decompress_lzh(bomb, max_output=65_536)


def test_106_5_ftm_sequences_v1_v2_cap_rejected() -> None:
    # Craft FTM v2 SEQUENCES_VRC6 block declaring 5000 sequences (> _MAX_FTM_SEQUENCES_PER_BLOCK=1024)
    payload = struct.pack("<I", 5000) + (struct.pack("<IIBbB", 0, 0, 1, 15, 255) * 5000)
    bad = _build_ftm_with_block(b"SEQUENCES_VRC6".ljust(16, b"\x00"), 2, payload)
    t0 = time.monotonic()
    with pytest.raises(FormatError, match="sequence count"):
        FTMSong.from_bytes(bad)
    assert time.monotonic() - t0 < 0.5


def test_106_6_vt2_rad_btm_amplification_caps() -> None:
    # 1) VT2 Colors= with 500,000 commas rejected cleanly and fast
    vt2_bomb = b"[Module]\nVortexTrackerII=1\nColors=" + (b"," * 500_000) + b"\nPlayOrder=L0\n\n[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
    t0 = time.monotonic()
    with pytest.raises(FormatError, match="Colors"):
        VT2Song.from_bytes(vt2_bomb)
    assert time.monotonic() - t0 < 0.5

    # 2) RAD description RLE expanding > 1 MiB rejected cleanly
    # 0x1F = 31 spaces per byte; 40,000 * 31 = 1,240,000 bytes > 1 MiB
    rad_desc_bomb = b"\x1f" * 40_000 + b"\x00"
    with pytest.raises(FormatError, match="exceeds 1048576-byte limit"):
        decode_rad_description(rad_desc_bomb)

    # 3) BambooTracker duplicate SONG section rejected in both probe and load
    btm = BambooTrackerSong().to_bytes()
    song_pos = btm.index(b"SONG    ")
    song_len = struct.unpack_from("<I", btm, song_pos + 8)[0]
    song_sec = btm[song_pos : song_pos + 8 + song_len]
    dup = bytearray(btm + song_sec)
    struct.pack_into("<I", dup, 16, len(dup) - 16)
    dup_bytes = bytes(dup)

    pr = probe_btm("dup_song.btm", dup_bytes)
    assert pr.supported is False
    with pytest.raises(FormatError, match="Duplicate SONG section"):
        BambooTrackerSong.from_bytes(dup_bytes)


def test_106_smoke_all_formats_still_roundtrip() -> None:
    """Sanity check that none of the new caps interfere with normal songs."""
    for cls in (FurnaceSong, FTMSong, BambooTrackerSong, VT2Song, DMFSong, RADSong, A2MSong):
        song = cls()
        raw = song.to_bytes()
        assert probe_bytes(raw).supported is True
        loaded = cls.from_bytes(raw)
        assert isinstance(loaded, cls)
        assert not isinstance(loaded, PulserollError)


# ===========================================================================
# Issue #80: Multi-Persona QA Bug Regression Tests
# ===========================================================================


def test_80_current_subsong_bounds_and_type_validation() -> None:
    song = FurnaceSong()
    with pytest.raises(ValueError):
        song.current_subsong = -1
    with pytest.raises(ValueError):
        song.current_subsong = 1
    with pytest.raises(TypeError):
        song.current_subsong = True  # type: ignore[assignment]
    with pytest.raises(TypeError):
        song.current_subsong = "0"  # type: ignore[assignment]

    idx = song.add_subsong(name="Second")
    assert idx == 1
    song.current_subsong = 1
    assert song.current_subsong == 1
    song.remove_subsong(1)
    assert song.current_subsong == 0


def test_80_a2m_order_jumps_sync_on_order_mutations() -> None:
    a2m = A2MSong()
    a2m.orders.append_order([1] * a2m.n_channels)
    a2m.orders.append_order([0] * a2m.n_channels)
    a2m.order_jumps[2] = 1  # order 2 jumps back to order 1

    # Duplicate order 0 -> order 0..3; jump should shift from 2->1 to 3->2
    a2m.orders.duplicate_order(0)
    assert a2m.n_orders == 4
    assert a2m.order_jumps == {3: 2}
    reloaded = A2MSong.from_bytes(a2m.to_bytes())
    assert a2m.diff(reloaded) == []

    # Copy must decouple _order_jumps dict from original
    copied = a2m.copy()
    copied.orders.remove_order(0)
    assert copied.order_jumps == {2: 1}
    assert a2m.order_jumps == {3: 2}


def test_80_ahx_and_hvl_save_rejects_excess_effect_columns() -> None:
    ahx = pulseroll.AHXSong()
    ahx.orders.set(0, 0, 1)
    ahx.subsong.effect_columns[0] = 2
    ahx.set_effect(0, 0, 0, "F06", column=1)
    with pytest.raises(FormatError, match="AHX supports only 1 effect column"):
        ahx.to_bytes()

    hvl = pulseroll.HVLSong()
    hvl.orders.set(0, 0, 1)
    hvl.subsong.effect_columns[0] = 3
    hvl.set_effect(0, 0, 0, "F06", column=2)
    with pytest.raises(FormatError, match="HVL supports at most 2 effect columns"):
        hvl.to_bytes()


def test_80_effect_length_error_mentions_expected_width() -> None:
    ftm = FTMSong()
    with pytest.raises(ValueError, match="expected 1-character effect code"):
        ftm.set_effect(0, 0, 0, "0481")


def test_80_probe_file_does_not_preallocate_64mib_on_small_files(tmp_path: Path) -> None:
    # A ~6 KiB AHX file (>4 KiB initial peek) must allocate well under 512 KiB in probe_file()
    ahx = pulseroll.AHXSong()
    ahx.orders.set(0, 0, 1)
    for r in range(64):
        ahx.set_note(0, r, 0, "C-3")
    for tid in range(2, 35):
        ahx.orders.append_order([tid, 0, 0, 0])
        ahx.set_note(ahx.n_orders - 1, 0, 0, "D-3")
    raw = ahx.to_bytes()
    assert len(raw) > 4096
    p = tmp_path / "small.ahx"
    p.write_bytes(raw)

    tracemalloc.start()
    try:
        pr = probe_file(p)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert pr.supported is True
    assert peak < 512 * 1024


