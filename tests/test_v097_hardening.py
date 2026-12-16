"""Hardening, probe-parity, exception-contract, and adversarial tests for v0.9.7 (#104, #100, #79)."""

from __future__ import annotations

import array
import copy
import io
import os
import struct
import sys
import threading
import time
import zlib
from pathlib import Path

import pytest

from pulseroll import (
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    BTMADPCMSample,
    DMFSong,
    FormatError,
    FTMBookmark,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceChip,
    FurnaceSample,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    PulserollError,
    RADSong,
    VT2Song,
    detect_format,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll._binary import decompress_if_zlib, peek_magic_prefix
from pulseroll._validation import validate_float, validate_format_float
from pulseroll.formats.a2m.codec import compute_a2m_crc32
from pulseroll.formats.a2m.compression import (
    decompress_aplib,
    decompress_lzh,
    decompress_lzss,
    decompress_lzw,
    decompress_sixpack,
)
from pulseroll.formats.famitracker.instruments import INST_FDS

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Issue #104: _io.py FIFO / non-regular paths, short RawIOBase reads & polish
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32" or not hasattr(os, "mkfifo"), reason="POSIX FIFOs only")
def test_v097_fifo_probe_and_detect(tmp_path: Path) -> None:
    song = FurnaceSong(title="FifoTest")
    song.compressed = False
    data = song.to_bytes()
    fifo = tmp_path / "test.fur"
    os.mkfifo(fifo)

    def _feed() -> None:
        try:
            with open(fifo, "wb") as wf:
                wf.write(data)
        except BrokenPipeError:
            pass

    t1 = threading.Thread(target=_feed, daemon=True)
    t1.start()
    pr = probe_file(fifo)
    t1.join(timeout=2.0)
    assert pr.detected_format == "fur"
    assert pr.supported is True

    t2 = threading.Thread(target=_feed, daemon=True)
    t2.start()
    fmt = detect_format(fifo)
    t2.join(timeout=2.0)
    assert fmt == "fur"


class _ShortReadRawStream(io.RawIOBase):
    def __init__(self, data: bytes, chunk: int) -> None:
        self._buf = io.BytesIO(data)
        self._chunk = chunk

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._buf.tell()

    def seek(self, pos: int, whence: int = 0) -> int:
        return self._buf.seek(pos, whence)

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            return self._buf.read()
        return self._buf.read(min(n, self._chunk))


def test_v097_short_read_seekable_rawiobase_probe_and_detect() -> None:
    a2m_raw = A2MSong(n_channels=9, n_rows=16).to_bytes()
    btm_raw = BambooTrackerSong().to_bytes()
    fur_song = FurnaceSong()
    fur_song.compressed = False
    fur_raw = fur_song.to_bytes()

    for expected, raw, fname in (
        ("a2m", a2m_raw, "short.a2m"),
        ("btm", btm_raw, "short.btm"),
        ("fur", fur_raw, "short.fur"),
    ):
        s1 = _ShortReadRawStream(raw, chunk=257)
        pr = probe_file(s1, filename=fname)
        assert pr.detected_format == expected
        assert pr.supported is True
        assert s1.tell() == 0

        s2 = _ShortReadRawStream(raw, chunk=257)
        assert detect_format(s2, filename=fname) == expected
        assert s2.tell() == 0


def test_v097_goattracker_global_effect_family_guard() -> None:
    song = GoatTrackerSong()
    song.set_effect(0, 0, 0, "F06")
    with pytest.raises(ValueError, match="global effect"):
        song.set_effect(0, 0, 0, "F86")
    with pytest.raises(ValueError, match="global effect"):
        song.set_cell(0, 0, 0, effects=["F86"])
    # Global Fxx may replace global Fxx
    song.set_effect(0, 0, 0, "F08")
    assert song.get_cell(0, 0, 0).effects[0] is not None
    assert song.get_cell(0, 0, 0).effects[0].raw() == "F08"


def test_v097_btm_adpcm_sample_subclass_copy_deepcopy() -> None:
    class _SubBTMADPCM(BTMADPCMSample):
        __slots__ = ("extra_tag",)

        def __init__(self, extra_tag: list[str]) -> None:
            super().__init__(index=1, root_delta_n=16384)
            self.extra_tag = extra_tag

    s = _SubBTMADPCM(["a"])
    shallow = copy.copy(s)
    deep = copy.deepcopy(s)
    assert isinstance(shallow, _SubBTMADPCM)
    assert isinstance(deep, _SubBTMADPCM)
    assert deep.root_delta_n == 16384
    assert deep.extra_tag == ["a"]
    deep.extra_tag.append("b")
    assert s.extra_tag == ["a"]


# ---------------------------------------------------------------------------
# Issue #100: Probe-parity & exception-contract leaks
# ---------------------------------------------------------------------------


def test_v097_vt2_info_immediately_after_module_no_playorder() -> None:
    data = b"[Module]\r\nVortexTrackerII=1\r\nVersion=3.7\r\n[Info]\r\n[Pattern0]\r\n[/Info]\r\n"
    pr = probe_bytes(data, filename="bad.vt2")
    assert pr.detected_format == "vt2"
    assert pr.supported is False
    with pytest.raises(FormatError):
        VT2Song.from_bytes(data)


def test_v097_ftm_malformed_engine_speed_and_expansion_raise_format_error() -> None:
    base = FTMSong().to_bytes()
    # Patch PARAMS engine_speed (offset after 18+4 header + 24 PARAMS hdr + 1 exp + 4 nch + 4 machine)
    params_pos = base.index(b"PARAMS")
    pay_start = params_pos + 24
    # Bad engine_speed = 999 (> 800)
    bad_speed = bytearray(base)
    struct.pack_into("<I", bad_speed, pay_start + 1 + 4 + 4, 999)
    with pytest.raises(FormatError, match="engine_speed"):
        FTMSong.from_bytes(bytes(bad_speed))

    # Bad expansion = 0x80 (> 0x3F)
    bad_exp = bytearray(base)
    bad_exp[pay_start] = 0x80
    with pytest.raises(FormatError, match="expansion"):
        FTMSong.from_bytes(bytes(bad_exp))


def test_v097_validate_float_overflow_and_furnace_f32_format_error() -> None:
    with pytest.raises(ValueError, match="overflows"):
        validate_float(10**400, name="huge")
    with pytest.raises(FormatError, match="overflows"):
        validate_format_float(10**400, name="huge")

    fur = FurnaceSong()
    fur.tuning = 1e300
    with pytest.raises(FormatError, match="32-bit"):
        fur.to_bytes()

    fur2 = FurnaceSong()
    fur2.tuning = 10**400  # type: ignore[assignment]
    with pytest.raises(FormatError):
        fur2.to_bytes()


def test_v097_furnace_cstr_and_mutated_int_fields_raise_format_error() -> None:
    # Embedded NUL in previously missed write_cstr() fields
    for attr in ("title", "author", "system", "category", "title_jp", "author_jp", "system_jp", "category_jp", "comment"):
        s = FurnaceSong()
        setattr(s, attr, "bad\x00text")
        with pytest.raises(FormatError):
            s.to_bytes()

    s_flag = FurnaceSong()
    s_flag.chips = [FurnaceChip(chip_id=0x06, channels=s_flag.n_channels, flags="bad\x00flag")]
    with pytest.raises(FormatError):
        s_flag.to_bytes()

    s_tr = FurnaceSong()
    tr = s_tr.subsong.ensure_track(0, 0)
    tr.name = "bad\x00track"
    with pytest.raises(FormatError):
        s_tr.to_bytes()

    # Mutated non-int fields in Furnace
    s_smp = FurnaceSong()
    smp = FurnaceSample(name="s", depth=16, data=array.array("h", [0]))
    smp.depth = "bad"  # type: ignore[assignment]
    s_smp.samples.append(smp)
    with pytest.raises(FormatError):
        s_smp.to_bytes()

    s_sub = FurnaceSong()
    s_sub.subsong.arp_len = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        s_sub.to_bytes()

    s_chip = FurnaceSong()
    s_chip.chips[0].chip_id = "bad"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        s_chip.to_bytes()

    s_pb = FurnaceSong()
    s_pb.patchbay = ["bad"]  # type: ignore[list-item]
    with pytest.raises(FormatError):
        s_pb.to_bytes()


def test_v097_ftm_mutated_int_fields_raise_format_error() -> None:
    s1 = FTMSong()
    s1.instruments.append(FTMInstrument(index=0, name="fds", inst_type=INST_FDS, fds_wave=["bad"]))  # type: ignore[list-item]
    with pytest.raises(FormatError):
        s1.to_bytes()

    s2 = FTMSong()
    s2.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=["bad"]))  # type: ignore[list-item]
    with pytest.raises(FormatError):
        s2.to_bytes()

    s3 = FTMSong()
    s3.bookmarks.append(FTMBookmark(track="bad"))  # type: ignore[arg-type]
    with pytest.raises(FormatError):
        s3.to_bytes()

    s4 = FTMSong()
    s4.channel_ids[0] = "bad"  # type: ignore[call-overload]
    with pytest.raises(FormatError):
        s4.to_bytes()


def test_v097_binary_helpers_edge_cases() -> None:
    magic = b"-Furnace module-"
    raw = magic + b"\x00" * 32
    with pytest.raises(ValueError):
        peek_magic_prefix(raw, magic, max_bytes=0)
    with pytest.raises(TypeError):
        peek_magic_prefix(raw, magic, max_bytes=True)
    # max_bytes < len(magic) returns None consistently for raw and zlib
    assert peek_magic_prefix(raw, magic, max_bytes=4) is None
    assert peek_magic_prefix(zlib.compress(raw), magic, max_bytes=4) is None
    # Non-"B" memoryview works cleanly
    mv_h = memoryview(array.array("h", [0x4241, 0x4443]))
    assert peek_magic_prefix(mv_h, mv_h.tobytes()[:4], max_bytes=4) == (mv_h.tobytes()[:4], False)

    with pytest.raises(TypeError):
        decompress_if_zlib(123, magic=magic)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Issue #79: Bombs, pointer amplification, aliasing, truncation & parity
# ---------------------------------------------------------------------------


def test_v097_zlib_decompression_bombs_rejected_fast() -> None:
    # 70 MiB zero payload compresses to ~70 KiB (exceeds 64 MiB safety cap)
    fur_bomb = zlib.compress(b"-Furnace module-" + b"\x00" * (70 * 1024 * 1024), level=1)
    with pytest.raises(FormatError, match="exceeds"):
        FurnaceSong.from_bytes(fur_bomb)

    dmf_bomb = zlib.compress(b".DelekDefleMask." + b"\x00" * (70 * 1024 * 1024), level=1)
    with pytest.raises(FormatError, match="exceeds"):
        DMFSong.from_bytes(dmf_bomb)


def test_v097_furnace_pointer_amplification_capped() -> None:
    # Craft an INF2 module with 5000 duplicate INS2 pointers pointing to one valid INS2 block
    base_song = FurnaceSong()
    base_song.compressed = False
    raw = bytearray(base_song.to_bytes(format_version=245))
    # Locate end of INF2 element list (byte 0 just before first SNG2 block)
    sng2_off = raw.index(b"SNG2")
    # Build an INF2 with element 0x04 having 5000 repeated pointers to a minimal INS2 block
    ins2_ptr = len(raw)
    raw.extend(b"INS2" + struct.pack("<I", 4) + b"\x00\x00\x00\x00")
    # Replace terminating 0x00 at sng2_off - 1 with el_type=0x04, count=5000, 5000*ins2_ptr, 0x00
    # Easier: construct INF2 cleanly from raw[:sng2_off - 1]
    prefix = bytes(raw[: sng2_off - 1])
    extra_el = bytes([0x04]) + struct.pack("<I", 5000) + struct.pack("<I", ins2_ptr) * 5000 + b"\x00"
    new_inf2_body_len = (len(prefix) - 40) + len(extra_el)
    out = bytearray(prefix)
    out.extend(extra_el)
    # Shift SNG2 pointer? Instead keep original tail at old offset by checking count cap before deref:
    # _load_song_assets_and_patterns checks len(inst_ptrs) > 4096 immediately!
    struct.pack_into("<I", out, 36, new_inf2_body_len)
    # Append original tail (shifted) and fix SNG2 ptr? Wait: SNG2 is read BEFORE inst_ptrs!
    # So shift SNG2 ptr by len(extra_el) - 1
    delta = len(extra_el) - 1
    # Find the SNG2 pointer inside INF2 (value == sng2_off)
    sng2_packed = struct.pack("<I", sng2_off)
    p_idx = out.index(sng2_packed, 40)
    struct.pack_into("<I", out, p_idx, sng2_off + delta)
    # Also shift FLAG pointer if present
    flag_off = raw.find(b"FLAG")
    if flag_off != -1:
        fp_idx = out.find(struct.pack("<I", flag_off), 40)
        if fp_idx != -1:
            struct.pack_into("<I", out, fp_idx, flag_off + delta)
    out.extend(raw[sng2_off:])
    with pytest.raises(FormatError, match="instrument count"):
        FurnaceSong.from_bytes(bytes(out))


def test_v097_furnace_compressed_large_info_ptr_probe_load_parity() -> None:
    song = FurnaceSong(title="FarInfo")
    song.compressed = False
    for ch in range(song.n_channels):
        song.subsong.tracks[ch].clear()
    raw = song.to_bytes(format_version=245)
    # Insert 70 KiB padding between 32-byte header and INF2, shifting SNG2/FLAG pointers by 70 KiB
    pad = 70_000
    sng2_off = raw.index(b"SNG2")
    flag_off = raw.index(b"FLAG")
    inf2_and_tail = bytearray(raw[32:])
    for old_off in (sng2_off, flag_off):
        pos = inf2_and_tail.index(struct.pack("<I", old_off))
        struct.pack_into("<I", inf2_and_tail, pos, old_off + pad)
    hdr = bytearray(raw[:32])
    struct.pack_into("<I", hdr, 20, 32 + pad)
    relocated = bytes(hdr) + b"\x00" * pad + bytes(inf2_and_tail)
    comp = zlib.compress(relocated)

    pr = probe_bytes(comp, filename="far.fur")
    assert pr.detected_format == "fur"
    assert pr.supported is True
    loaded = FurnaceSong.from_bytes(comp)
    assert loaded.title == "FarInfo"


def test_v097_ftm_probe_parity_leading_block_truncation_and_64plus_blocks() -> None:
    base = FTMSong().to_bytes()
    hdr = base[:22]
    body = base[22:]
    # 1. Valid leading COMMENTS block before PARAMS
    comments_blk = b"COMMENTS".ljust(16, b"\x00") + struct.pack("<II", 1, 5) + struct.pack("<I", 0) + b"\x00"
    reordered = hdr + comments_blk + body
    pr_reord = probe_bytes(reordered, filename="reord.ftm")
    assert pr_reord.supported is True
    assert FTMSong.from_bytes(reordered).n_channels == 5

    # 2. Truncated FTM with only INFO header (no PARAMS, no END) fails probe AND load
    trunc = hdr + b"INFO".ljust(16, b"\x00") + struct.pack("<II", 1, 96)
    assert probe_bytes(trunc, filename="trunc.ftm").supported is False
    with pytest.raises(PulserollError):
        FTMSong.from_bytes(trunc)

    # 3. >64 unknown blocks before a GROOVES block still reports variant == "0cc" in probe AND load
    dummy_blk = b"DUMMYBLK".ljust(16, b"\x00") + struct.pack("<II", 1, 0)
    grooves_blk = b"GROOVES".ljust(16, b"\x00") + struct.pack("<II", 1, 5) + bytes([1, 0, 1, 6, 1, 0])[:5]
    # Use a real 0cc song with grooves and prepend 70 dummy blocks
    s_0cc = FTMSong()
    s_0cc.grooves = {0: [5, 3]}
    raw_0cc = s_0cc.to_bytes()
    many_blocks = raw_0cc[:22] + (dummy_blk * 70) + raw_0cc[22:]
    del grooves_blk
    assert probe_bytes(many_blocks, filename="many.ftm").metadata["variant"] == "0cc"
    assert FTMSong.from_bytes(many_blocks).variant == "0cc"


def test_v097_vt2_quadratic_pattern_repeat_fast_and_probe_parity() -> None:
    # Populate cell_env_orn across 64 patterns, then repeat [Pattern255] 2000 times
    parts = [
        "[Module]\r\nVortexTrackerII=1\r\nVersion=3.7\r\nPlayOrder=L0\r\n",
    ]
    row_line = "....|..|C-4 1F2F ....|C-4 1F2F ....|C-4 1F2F ....\r\n"
    for p in range(64):
        parts.append(f"[Pattern{p}]\r\n" + row_line * 16)
    dup_pat = "[Pattern255]\r\n....|..|--- .... ....|--- .... ....|--- .... ....\r\n"
    parts.append(dup_pat * 2000)
    payload = "".join(parts).encode("latin-1")

    t0 = time.perf_counter()
    song = VT2Song.from_bytes(payload)
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0, f"VT2 repeated pattern load took {elapsed:.2f}s (expected O(N))"
    assert len(song.cell_env_orn) == 64 * 16 * 3

    # [Module] header > 64 KiB passes both probe and load
    big_hdr = (
        "[Module]\r\nVortexTrackerII=1\r\nVersion=3.7\r\n"
        + ("ExtraKey=" + "A" * 1000 + "\r\n") * 70
        + "PlayOrder=L0\r\n[Pattern0]\r\n"
        + row_line
    ).encode("latin-1")
    assert len(big_hdr) > 65536
    assert probe_bytes(big_hdr, filename="bighdr.vt2").supported is True
    assert VT2Song.from_bytes(big_hdr).n_orders == 1

    # Unclosed [Info] fails BOTH probe and load
    unclosed = b"[Module]\r\nVortexTrackerII=1\r\nVersion=3.7\r\nPlayOrder=L0\r\n[Info]\r\nhello\r\n"
    assert probe_bytes(unclosed, filename="unclosed.vt2").supported is False
    with pytest.raises(FormatError):
        VT2Song.from_bytes(unclosed)


def test_v097_btm_legacy_tone_noise_and_probe_parity() -> None:
    # 1. Legacy v1.3.0 PROP_SSG_TONE_NOISE value 65505 -> FormatError (not raw ValueError)
    base_btm = BambooTrackerSong().to_bytes()
    from pulseroll._binary import BinaryReader
    from pulseroll.formats.bambootracker.codec import _read_sequence_entry
    from pulseroll.formats.bambootracker.instruments import PROP_SSG_TONE_NOISE

    seq_bytes = struct.pack("<HH", 1, 65505)
    with pytest.raises(FormatError, match="tone-noise"):
        _read_sequence_entry(
            BinaryReader(seq_bytes),
            prop_id=PROP_SSG_TONE_NOISE,
            version=0x010300,
            entry_end=len(seq_bytes),
        )

    # 2. BTM with subsong referencing non-existent groove fails BOTH probe and load
    # Patch groove byte of subsong 0 (clear bit 7 -> use_tempo=False, groove_idx=5)
    song_sec = base_btm.index(b"SONG    ")
    # Layout: tag(8) + sec_ofs(4) + n_songs(1) + s_idx(1) + s_ofs(4) + title_len(4) + title + tempo(4) + grv_byte(1)
    title_len = struct.unpack_from("<I", base_btm, song_sec + 18)[0]
    grv_pos = song_sec + 22 + title_len + 4
    bad_grv = bytearray(base_btm)
    bad_grv[grv_pos] = 0x05  # use_tempo=False, groove_idx=5 (no GROOVE section)
    assert probe_bytes(bytes(bad_grv), filename="badgrv.btm").supported is False
    with pytest.raises(FormatError, match="groove"):
        BambooTrackerSong.from_bytes(bytes(bad_grv))


def test_v097_a2m_corrupt_pattern_block_probe_load_parity_and_decompressor_guards() -> None:
    raw = A2MSong(n_channels=9, n_rows=16).to_bytes()
    # Replace active_blocks[1] (pattern block) with truncated 1-byte LZH payload and recompute CRC32
    lens = list(struct.unpack_from("<17I", raw, 16))
    sd_blk = raw[84 : 84 + lens[0]]
    corrupt_pat = b"\x00"
    new_lens = list(lens)
    new_lens[1] = len(corrupt_pat)
    new_crc = compute_a2m_crc32([sd_blk, corrupt_pat], new_lens)
    forged = (
        raw[:10]
        + struct.pack("<I", new_crc)
        + raw[14:16]
        + struct.pack("<17I", *new_lens)
        + sd_blk
        + corrupt_pat
    )
    assert probe_bytes(forged, filename="corrupt_pat.a2m").supported is False
    with pytest.raises(PulserollError):
        A2MSong.from_bytes(forged)

    # Decompressor malformed/bomb guards never hang or leak raw errors
    with pytest.raises(PulserollError):
        decompress_lzh(b"\x00" + struct.pack("<I", 10_000_000), max_output=1024)
    with pytest.raises(PulserollError):
        decompress_sixpack(b"\x00\x00", max_output=64)
    with pytest.raises(PulserollError):
        decompress_lzw(b"\x00\x00", max_output=64)
    with pytest.raises(PulserollError):
        decompress_aplib(b"\xff\xff", max_output=64)
    assert decompress_lzss(b"", max_output=64) == b""


def test_v097_truncation_and_copy_isolation_across_all_10_formats() -> None:
    songs = [
        ("fur", FurnaceSong()),
        ("ftm", FTMSong()),
        ("ahx", AHXSong()),
        ("hvl", HVLSong()),
        ("dmf", DMFSong()),
        ("vt2", VT2Song()),
        ("sng", GoatTrackerSong()),
        ("btm", BambooTrackerSong()),
        ("rad", RADSong()),
        ("a2m", A2MSong(n_channels=9, n_rows=16)),
    ]
    for fmt, song in songs:
        if fmt in ("ahx", "hvl"):
            song.subsong.orders.set(0, 0, 1)
        song.set_note(0, 0, 0, "C-4")
        raw = song.to_bytes()
        # Copy isolation
        dup = song.copy()
        dup.set_note(0, 0, 0, "D-4")
        assert song.get_cell(0, 0, 0).note == "C-4", f"copy mutation leaked in {fmt}"
        assert song.diff(dup) != []

        # Boundary truncations never leak raw struct.error / IndexError / ValueError / zlib.error
        n = len(raw)
        cuts = sorted({0, 1, 4, 8, 16, min(32, n), n // 2, max(0, n - 8), max(0, n - 1)})
        for cut in cuts:
            if cut >= n:
                continue
            prefix = raw[:cut]
            try:
                loaded = load_song_from_bytes(prefix, filename=f"trunc.{fmt}")
                # Plain-text VT2 can remain valid if truncated after a complete pattern row
                assert fmt == "vt2" and loaded.n_channels >= 3
            except PulserollError:
                pass
            # probe_bytes must never crash on any truncated prefix
            _ = probe_bytes(prefix, filename=f"trunc.{fmt}")


def test_v097_all_golden_fixtures_probe_load_parity() -> None:
    fixtures = sorted(p for p in FIXTURES_DIR.iterdir() if p.is_file())
    assert len(fixtures) >= 33
    for path in fixtures:
        pr = probe_file(path)
        assert pr.supported is True, f"probe_file failed for golden fixture {path.name}: {pr.errors}"
        song = load_song(path)
        assert song.FORMAT_NAME == pr.detected_format
