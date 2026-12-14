"""Unit tests for AdLib Tracker II (.a2m v1-v14) support."""

from __future__ import annotations

import io
import struct
from pathlib import Path
from typing import Any

import pytest

from pulseroll import (
    A2MArpeggioTable,
    A2MFMOPLData,
    A2MFMRegEntry,
    A2MFMRegTable,
    A2MInstrument,
    A2MSong,
    A2MVibratoTable,
    Cell,
    Effect,
    FormatError,
    PulserollError,
    Track,
    TruncatedDataError,
    UnsupportedFormatError,
    detect_format_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll.formats.a2m import (
    A2M_FX_DIGITS,
    a2m_effect_code_from_int,
    a2m_effect_int_from_code,
    compute_a2m_crc32,
    decode_a2m_effect,
)
from pulseroll.formats.a2m.compression import (
    compress_lzh,
    decompress_aplib,
    decompress_lzh,
    decompress_lzss,
    decompress_lzw,
    decompress_sixpack,
    decompress_unpacked,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_a2m_probe_detection_crc_and_unsupported_versions() -> None:
    for fname, ver in (
        ("a2m_v3_lzss_legacy.a2m", 3),
        ("a2m_v7_lzss_18ch.a2m", 7),
        ("a2m_v14_opl3_macros.a2m", 14),
    ):
        p = FIXTURES_DIR / fname
        raw = p.read_bytes()
        assert detect_format_from_bytes(raw) == "a2m"
        pr = probe_file(p)
        assert pr.supported is True
        assert pr.detected_format == "a2m"
        assert pr.loader == "A2MSong"
        assert pr.metadata["version"] == ver

    # Bad CRC32 is caught in both probe and load with FormatError
    bad_crc = bytearray((FIXTURES_DIR / "a2m_v14_opl3_macros.a2m").read_bytes())
    bad_crc[10] ^= 0xFF
    pr_bad = probe_bytes(bytes(bad_crc), filename="badcrc.a2m")
    assert pr_bad.detected_format == "a2m" and not pr_bad.supported and "CRC32" in pr_bad.errors[0]
    with pytest.raises(FormatError, match="CRC32"):
        load_song_from_bytes(bytes(bad_crc), filename="badcrc.a2m")

    # Unsupported versions (0 and 15) on 15-byte header report UnsupportedFormatError + metadata["version"]
    for bad_ver in (0, 15, 99):
        raw_bad = b"_A2module_" + struct.pack("<IB", 0, bad_ver)
        pr_u = probe_bytes(raw_bad, filename="future.a2m")
        assert pr_u.detected_format == "a2m" and not pr_u.supported and pr_u.metadata["version"] == bad_ver
        with pytest.raises(UnsupportedFormatError):
            load_song_from_bytes(raw_bad, filename="future.a2m")


def test_a2m_golden_v3_v7_and_v14_loading_and_roundtrip() -> None:
    # 1. v3 legacy 9ch + v1-v4 effect migration
    s3 = load_song(FIXTURES_DIR / "a2m_v3_lzss_legacy.a2m")
    assert isinstance(s3, A2MSong)
    assert s3.source_version == 3 and s3.n_channels == 9 and s3.n_rows == 64
    assert s3.title == "Legacy V3 Test" and s3.author == "Pulseroll Fixture"
    assert len(s3.instruments) == 1 and s3.instruments[0].name == "Lead FM" and s3.instruments[0].fine_tune == 2
    assert s3.get_cell(0, 0, 0).note == "C-4" and s3.get_cell(0, 0, 0).effects == (Effect("F", 4),)
    assert s3.get_cell(0, 0, 1).effects == (Effect("E", 60),)
    assert s3.get_cell(0, 1, 0).effects == (Effect("I", 0x27),)
    assert s3.get_cell(0, 2, 0).effects == (Effect("A", 0x20),)
    assert s3.get_cell(0, 3, 0).note == "off" and s3.get_cell(0, 3, 0).effects == (Effect("D", 0x00),)
    # 4 rows * 4 ticks @ 60 Hz = 16/60 s
    assert s3.get_duration() == pytest.approx(16.0 / 60.0)
    b3 = s3.to_bytes()
    r3 = load_song_from_bytes(b3, filename="v3.a2m")
    assert isinstance(r3, A2MSong) and r3.source_version == 14
    assert s3.diff(r3) == []
    assert b3 == r3.to_bytes()

    # 2. v7 18ch + ManualFSlide -> &4x / &5x migration
    s7 = load_song(FIXTURES_DIR / "a2m_v7_lzss_18ch.a2m")
    assert isinstance(s7, A2MSong)
    assert s7.source_version == 7 and s7.n_channels == 18 and s7.speed_update is True
    assert s7.instruments[0].panning == 1 and s7.instruments[0].fine_tune == -2
    assert s7.get_cell(0, 0, 0).effects == (Effect("&", 0x43),)
    assert s7.get_cell(1, 0, 17).effects == (Effect("&", 0x54),)
    # 2 orders * 4 rows * 5 ticks @ 60 Hz = 40/60 s
    assert s7.get_duration() == pytest.approx(40.0 / 60.0)
    assert s7.diff(load_song_from_bytes(s7.to_bytes())) == []

    # 3. v14 20ch percussion + 4-op + FM/arp/vib macros + dual effects + fixed note + order jump + ZCx + &0x
    s14 = load_song(FIXTURES_DIR / "a2m_v14_opl3_macros.a2m")
    assert isinstance(s14, A2MSong)
    assert s14.source_version == 14 and s14.n_channels == 20 and s14.n_rows == 16
    assert s14.percussion_mode is True and s14.subsong.channel_names[15:] == ["BD", "SD", "TT", "TC", "HH"]
    assert s14.flag_4op == 0x03 and s14.macro_speedup == 2 and s14.lock_flags[0] == 0x10
    assert s14.pattern_names == {0: "Intro", 1: "Main Loop"}
    assert s14.order_jumps == {2: 1}
    assert s14.bpm_rows_per_beat == 4 and s14.bpm_tempo_finetune == -12
    assert len(s14.instruments) == 2
    assert s14.instruments[0].fmreg_table is not None and len(s14.instruments[0].fmreg_table.entries) == 2
    assert s14.instruments[0].disabled_fmreg_cols[3] is True
    assert s14.arpeggio_tables[1].data == [0, 4, 7]
    assert s14.vibrato_tables[1].data == [0, 6, 0, -6]
    assert s14.get_cell(0, 0, 0).effects == (Effect("0", 0x37), Effect("&", 0x02))
    assert s14.is_fixed_note(0, 1, 15) is True and s14.get_cell(0, 1, 15).note == "C-3"
    # Pat 0: row 0 = 4+2=6 ticks, rows 1..3 = 12 ticks (18 ticks);
    # Pat 1: rows 0..1 twice (ZC1) + rows 2..3 = 6 rows * 4 = 24 ticks -> total 42 ticks @ 100 Hz = 0.42 s
    assert s14.get_duration() == pytest.approx(0.42)
    b14 = s14.to_bytes()
    assert b14 == (FIXTURES_DIR / "a2m_v14_opl3_macros.a2m").read_bytes()
    assert s14.diff(load_song_from_bytes(b14)) == []


def test_a2m_all_six_codecs_and_bomb_protection() -> None:
    # 1. Unpacked v4/v8
    assert decompress_unpacked(b"hello", 10) == b"hello"
    with pytest.raises(FormatError):
        decompress_unpacked(b"too long", 4)

    # 2. LZW (v2/v6): encode CLEAR(0x100), 'A'(0x41), 'B'(0x42), 'A'(0x41), EOI(0x101) in 9-bit LSB-first
    codes = [0x100, ord("A"), ord("B"), ord("A"), 0x101]
    bits = 0
    bitlen = 0
    lzw_bytes = bytearray()
    for c in codes:
        bits |= c << bitlen
        bitlen += 9
        while bitlen >= 8:
            lzw_bytes.append(bits & 0xFF)
            bits >>= 8
            bitlen -= 8
    if bitlen:
        lzw_bytes.append(bits & 0xFF)
    assert decompress_lzw(bytes(lzw_bytes), 16) == b"ABA"
    with pytest.raises(FormatError):
        decompress_lzw(bytes(lzw_bytes), 2)
    with pytest.raises(TruncatedDataError):
        decompress_lzw(b"", 16)

    # 3. LZSS (v3/v7): 4 literals "ABCD" (flag=0x0F)
    assert decompress_lzss(bytes([0x0F, 65, 66, 67, 68]), 16) == b"ABCD"
    with pytest.raises(FormatError):
        decompress_lzss(bytes([0x0F, 65, 66, 67, 68]), 2)

    # 4. aPLib (v9-v11): literal 'A', literal 'B', 4-bit zero (111 0000), short match offs=0 (110 0x00) -> b"AB\x00"
    # First byte 'A'; tag bits: 0 ('B'), 111 0000 (0x00), 1 -> tag0 = 0b0_1110000 = 0x70? Wait:
    # Bitstream: 0 (lit 'B'), 1,1,1,0,0,0,0 (zero byte), 1,1,0 (short match byte=0x00 -> end)
    # Bits (MSB first): 01110000 (0x70), 11000000 (0xC0)
    aplib_stream = bytes([ord("A"), 0x70, ord("B"), 0xC0, 0x00])
    assert decompress_aplib(aplib_stream, 16) == b"AB\x00"
    with pytest.raises(FormatError):
        decompress_aplib(aplib_stream, 2)
    with pytest.raises(TruncatedDataError):
        decompress_aplib(b"", 16)

    # 5. LZH (v12-v14): round-trip varied data + OOM bomb cap
    sample = b"\x00" * 5000 + b"AdLib Tracker II OPL3!" * 50 + bytes(range(256)) * 4
    comp = compress_lzh(sample)
    assert decompress_lzh(comp, len(sample)) == sample
    # Declared size bomb (1 GiB) rejected immediately without allocating
    bomb = b"\x00" + struct.pack("<I", 1024 * 1024 * 1024) + b"\x00" * 16
    with pytest.raises(FormatError):
        decompress_lzh(bomb, 100_000)
    with pytest.raises(TruncatedDataError):
        decompress_lzh(b"\x00\x01", 100)

    # 6. Sixpack (v1/v5): truncated stream
    with pytest.raises(TruncatedDataError):
        decompress_sixpack(b"\x00", 100)


def test_a2m_effects_editing_bulk_ops_and_song_contract() -> None:
    # All 48 effect codes round-trip through int <-> char
    assert len(A2M_FX_DIGITS) == 48
    for idx, ch in enumerate(A2M_FX_DIGITS):
        assert a2m_effect_code_from_int(idx) == ch
        assert a2m_effect_int_from_code(ch) == idx

    info_z = decode_a2m_effect(Effect("Z", 0xC2))
    assert info_z.raw == "ZC2" and info_z.name == "Pattern Loop" and (info_z.x, info_z.y) == (0xC, 2)
    info_amp = decode_a2m_effect(Effect("&", 0x14))
    assert info_amp.raw == "&14" and info_amp.name == "Pattern Delay (Rows)"
    info_hash = decode_a2m_effect(Effect("#", 0x01))
    assert info_hash.raw == "#01" and info_hash.name == "Set Connection (FM/AM)"

    s = A2MSong(n_channels=18, n_rows=32, tempo=50, speed=6, title="Edit Test", author="Me")
    s.instruments.append(A2MInstrument(name="Lead", fm_data=A2MFMOPLData(ksl_vol_car=0x08, feedback_fm=0x07)))
    assert s.instruments[0].fm_data.car_tl == 0x08 and s.instruments[0].fm_data.feedback == 3 and s.instruments[0].fm_data.connection == 1

    # iter_playback_rows default include_cells=False
    rows = list(s.iter_playback_rows())
    assert len(rows) == 32 and all(r.cells == () for r in rows)

    # add_subsong raises NotImplementedError
    with pytest.raises(NotImplementedError):
        s.add_subsong("second")

    # Dual effects, special symbol effect codes, ASCII-hex enforcement, and '000' rejection
    s.set_cell(0, 0, 0, note="C-4", instrument=0, effects=["037", "&02"])
    assert s.get_cell(0, 0, 0).effects == (Effect("0", 0x37), Effect("&", 0x02))
    with pytest.raises(ValueError):
        s.set_effect(0, 0, 0, "000")
    with pytest.raises(ValueError):
        s.set_effect(0, 0, 0, "F٠٦")

    # Fixed-note lifecycle
    s.set_fixed_note(0, 0, 0, True)
    assert s.is_fixed_note(0, 0, 0) is True
    with pytest.raises(ValueError):
        s.set_fixed_note(0, 1, 0, True)  # empty cell
    s.set_note(0, 1, 0, "off")
    with pytest.raises(ValueError):
        s.set_fixed_note(0, 1, 0, True)  # key-off cannot be fixed
    s.set_note(0, 0, 0, "off")
    assert s.is_fixed_note(0, 0, 0) is False  # auto-cleared

    # order_jumps, get_track_at, iter_rows, remove_unused_tracks, copy_track_from
    s.append_order_pattern(5)
    s.pattern_names[5] = "Verse"
    s.set_note(1, 2, 0, "D-4", instrument=0)
    s.set_fixed_note(5, 2, 0, True)
    s.append_order_jump(1)
    assert s.get_track_at(2, 0) is None
    assert all(rv.order_idx != 2 for rv in s.iter_rows())
    assert "=== Order 02 [" in s.to_ascii()
    s.set_order_jump(0, 1)
    remap = s.remove_unused_tracks()
    assert remap[(0, 5)] == 0
    assert s.orders.get(1, 0) == 0 and s.order_jumps == {0: 1, 2: 1}
    assert s.is_fixed_note(0, 2, 0) is True and s.pattern_names == {0: "Verse"}

    # copy_track_from (short track padding + fixed-note propagation + self-copy)
    dst = A2MSong(n_channels=18, n_rows=32)
    dst.set_note(0, 5, 1, "E-4")
    dst.set_fixed_note(0, 5, 1, True)
    dst.copy_track_from(s, 0, 0, 1, 0)
    assert dst.get_track(1, 0) is not None and dst.get_track(1, 0).n_rows == 32
    assert dst.is_fixed_note(0, 2, 1) is True and dst.is_fixed_note(0, 5, 1) is False
    dst.copy_track_from(dst, 1, 0, 1, 0)  # self-copy preserves fixed note
    assert dst.is_fixed_note(0, 2, 1) is True

    # Non-seekable stream I/O
    buf = io.BytesIO(s.to_bytes())
    reloaded = load_song(buf, filename="stream.a2m")
    assert isinstance(reloaded, A2MSong) and s.diff(reloaded) == []


def test_a2m_timing_tempo18_bxx_delays_and_circular_jumps() -> None:
    # tempo=18 maps to 18.2 Hz; &12 adds 2*speed ticks
    s = A2MSong(n_channels=4, n_rows=8, tempo=18, speed=4)
    s.set_effect(0, 0, 0, "&12")  # row 0 = 4 + 8 = 12 ticks
    s.set_effect(0, 1, 0, "D00")  # row 1 = 4 ticks -> total 16 ticks @ 18.2 Hz
    assert s.get_duration() == pytest.approx(16.0 / 18.2)

    # Bxx forward jump + circular order jump guard
    s2 = A2MSong(n_channels=4, n_rows=4, tempo=50, speed=5)
    s2.append_order_pattern(1)
    s2.append_order_pattern(2)
    s2.set_effect(0, 0, 0, "B02")  # skip order 1, play order 2 (4 rows)
    assert s2.get_duration() == pytest.approx((5 + 4 * 5) / 50.0)

    s_cyc = A2MSong()
    s_cyc.set_order_jump(0, 0)
    assert s_cyc.get_duration() == 0.0
    assert load_song_from_bytes(s_cyc.to_bytes(), filename="cyc.a2m").order_jumps == {0: 0}


def test_a2m_save_time_validation_parity_and_instance_reuse() -> None:
    def _expect_format_err(mutator: Any) -> None:
        s = A2MSong(n_channels=4, n_rows=8)
        s.set_note(0, 0, 0, "C-4")
        mutator(s)
        with pytest.raises(FormatError):
            s.to_bytes()

    _expect_format_err(lambda s: setattr(s, "subsongs", []))
    _expect_format_err(lambda s: setattr(s, "_tempo", 0))
    _expect_format_err(lambda s: setattr(s, "_tempo", True))
    _expect_format_err(lambda s: setattr(s, "_speed", 0))
    _expect_format_err(lambda s: setattr(s, "title", "x" * 43))
    _expect_format_err(lambda s: s.orders._rows[0].__setitem__(0, True))
    _expect_format_err(lambda s: s.orders.set(0, 1, 2))
    _expect_format_err(lambda s: s.order_jumps.__setitem__(0, 128))
    _expect_format_err(lambda s: s.fixed_note_cells.__setitem__(True, {(0, 0)}))
    _expect_format_err(lambda s: s.fixed_note_cells.__setitem__(0, {(True, 0)}))
    _expect_format_err(lambda s: setattr(s, "lock_flags", [0] * 19))
    _expect_format_err(lambda s: setattr(s, "ins_4op_flags", b"\x00"))
    _expect_format_err(lambda s: setattr(s, "reserved_data", b"\x00"))
    _expect_format_err(lambda s: s.arpeggio_tables.__setitem__(0, A2MArpeggioTable()))
    _expect_format_err(lambda s: s.vibrato_tables.__setitem__(256, A2MVibratoTable()))
    _expect_format_err(lambda s: s.instruments.append(A2MInstrument(name="a" * 43)))
    _expect_format_err(lambda s: s.subsong.tracks[0].__setitem__(0, Track(9)))
    _expect_format_err(lambda s: s.subsong.tracks[0].__setitem__(0, Track._from_cells(8, {0: Cell(volume=10)})))
    _expect_format_err(lambda s: s.subsong.tracks[0].__setitem__(0, Track._from_cells(8, {0: Cell(effects=(Effect("0", 0),))})))

    # Instance reuse via .load() resets all fields cleanly
    reused = load_song(FIXTURES_DIR / "a2m_v14_opl3_macros.a2m")
    assert isinstance(reused, A2MSong)
    reused.load(FIXTURES_DIR / "a2m_v3_lzss_legacy.a2m")
    assert reused.source_version == 3 and reused.n_channels == 9
    assert reused.arpeggio_tables == {} and reused.vibrato_tables == {} and reused.pattern_names == {}
    assert reused.order_jumps == {} and reused.fixed_note_cells == {}

    # Truncated buffer raises TruncatedDataError (a PulserollError)
    raw = (FIXTURES_DIR / "a2m_v14_opl3_macros.a2m").read_bytes()
    with pytest.raises((TruncatedDataError, PulserollError)):
        load_song_from_bytes(raw[:-4], filename="trunc.a2m")

    # Verify compute_a2m_crc32 matches header CRC on golden fixture
    assert struct.unpack_from("<I", raw, 10)[0] == compute_a2m_crc32(
        [raw[84 : 84 + struct.unpack_from("<I", raw, 16)[0]], raw[84 + struct.unpack_from("<I", raw, 16)[0] :]],
        list(struct.unpack_from("<17I", raw, 16)),
    )

    # Macro table helpers
    entry = A2MFMRegEntry(fm_data=A2MFMOPLData(waveform_car=3), freq_slide=-5, panning=1, duration=2)
    tab = A2MFMRegTable(length=1, entries=[entry])
    assert not tab.is_empty()


def test_a2m_v091_codec_compression_serializer_and_timing_fixes() -> None:
    from pulseroll.formats.a2m.codec import _parse_a2m_songdata
    from pulseroll.formats.a2m.compression import _lzh_make_decode_table

    # 1. LZH Huffman table rejects all-zero and 2^16-wrapping over-subscribed tables
    left = [0] * 1021
    right = [0] * 1021
    with pytest.raises(FormatError):
        _lzh_make_decode_table(19, [0] * 19, 8, left, right)
    oversub = [1, 1, 2, 2, 2, 2] + [0] * 13  # Kraft sum = 2 * 2^15 + 4 * 2^14 = 0x20000
    with pytest.raises(FormatError):
        _lzh_make_decode_table(19, oversub, 8, left, right)

    # 2. v10-v14 truncated songdata raises TruncatedDataError instead of silent zero-padding
    with pytest.raises(TruncatedDataError):
        _parse_a2m_songdata(14, bytes(1_124_517))
    with pytest.raises(TruncatedDataError):
        _parse_a2m_songdata(11, bytes(1_124_538))

    # 3. v1-v4 legacy ADSR operator migration follows pattern_order and ignores F5 after D00
    sd4 = bytearray(11717)
    sd4[11586:11586 + 128] = bytes([0x80] * 128)
    sd4[11586] = 1  # order 0 -> pattern 1
    sd4[11587] = 0  # order 1 -> pattern 0
    sd4[11714] = 50
    sd4[11715] = 6
    pat4 = bytearray(16 * 64 * 9 * 4)
    # Pattern 1 row 0 ch 0: F5 (select carrier ADSR); row 1 ch 0: D00; row 2 ch 0: F6 (dead code after break!)
    p1_off = 1 * 64 * 9 * 4
    pat4[p1_off : p1_off + 4] = bytes([0, 0, 0x0F, 0xF5])
    pat4[p1_off + 36 : p1_off + 40] = bytes([0, 0, 0x0B, 0x00])
    pat4[p1_off + 72 : p1_off + 76] = bytes([0, 0, 0x0F, 0xF6])
    # Pattern 0 row 0 ch 0: 0x0F/0xA7 (Attack Rate 7 -> must become Z67 Carrier!)
    pat4[0:4] = bytes([37, 1, 0x0F, 0xA7])
    lens4 = [len(sd4), len(pat4), 0, 0, 0]
    crc4 = compute_a2m_crc32([bytes(sd4), bytes(pat4)], lens4)
    raw_v4 = b"_A2module_" + struct.pack("<IBB5H", crc4, 4, 2, *lens4) + bytes(sd4) + bytes(pat4)
    loaded_v4 = load_song_from_bytes(raw_v4, filename="adsr_order.a2m")
    assert isinstance(loaded_v4, A2MSong)
    assert loaded_v4.get_cell(1, 0, 0).effects == (Effect("Z", 0x67),)

    # 4. Serializer validation parity for corrupted OrderMatrix, Track._sparse, and stale fixed_note_cells
    def _expect_fe(mutator: Any) -> None:
        s = A2MSong(n_channels=4, n_rows=8)
        s.set_note(0, 0, 0, "C-4")
        mutator(s)
        with pytest.raises(FormatError):
            s.to_bytes()

    _expect_fe(lambda s: setattr(s.subsongs[0], "orders", None))
    _expect_fe(lambda s: setattr(s.subsongs[0].orders, "_rows", None))
    _expect_fe(lambda s: setattr(s.subsong.tracks[0][0], "_sparse", {True: Cell(note="C-4")}))
    _expect_fe(lambda s: setattr(s.subsong.tracks[0][0], "_sparse", {999999: Cell(note="C-4")}))
    _expect_fe(lambda s: setattr(s.subsong.tracks[0][0], "_sparse", {-1: Cell(note="C-4")}))
    _expect_fe(lambda s: setattr(s.subsong.tracks[0][0], "_sparse", {8: Cell(note="C-4")}))
    _expect_fe(lambda s: setattr(s.subsong.tracks[0][0], "_sparse", {"bad": Cell(note="C-4")}))
    _expect_fe(lambda s: (setattr(s.subsong.tracks[0][0], "_sparse", None), setattr(s.subsong.tracks[0][0], "_cells", None)))
    _expect_fe(lambda s: s.fixed_note_cells.__setitem__(0, {(1, 0)}))  # empty cell
    _expect_fe(lambda s: (s.set_cell(0, 1, 0, instrument=0), s.fixed_note_cells.__setitem__(0, {(1, 0)})))

    # 5. Timing: col-0-before-col-1 & final speed for &1x, &00/&10 1-tick delay, cross-channel ZCx+Dxx, simultaneous ZD1, 128-order wrap, speed_update
    s_del = A2MSong(n_channels=2, n_rows=2, tempo=50, speed=6)
    s_del.set_effect(0, 0, 0, "&12", column=1)
    s_del.set_effect(0, 0, 1, "F08", column=0)
    assert next(s_del.iter_playback_rows()).ticks == 24  # 8 + 8*2

    s_d0 = A2MSong(n_channels=1, n_rows=2, tempo=50, speed=6)
    s_d0.set_effect(0, 0, 0, "&00")
    s_d0.set_effect(0, 1, 0, "&10")
    assert [r.ticks for r in s_d0.iter_playback_rows()] == [7, 7]

    # Cross-channel ZC2 on ch 0 + D00 on ch 1 plays all 3 passes (9 rows) before breaking
    s_lp = A2MSong(n_channels=2, n_rows=4, tempo=50, speed=4)
    s_lp.set_effect(0, 0, 0, "ZC0")
    s_lp.set_effect(0, 2, 0, "ZC2")
    s_lp.set_effect(0, 2, 1, "D00")
    assert len(list(s_lp.iter_playback_rows())) == 9

    # Simultaneous ZD1 on two channels completes loop and continues to rows 2..3
    s_zd = A2MSong(n_channels=2, n_rows=4, tempo=50, speed=4)
    s_zd.set_effect(0, 0, 0, "ZD0")
    s_zd.set_effect(0, 1, 0, "ZD1")
    s_zd.set_effect(0, 0, 1, "ZD0")
    s_zd.set_effect(0, 1, 1, "ZD1")
    assert [(r.order_idx, r.row) for r in s_zd.iter_playback_rows()] == [
        (0, 0), (0, 1), (0, 0), (0, 1), (0, 2), (0, 3)
    ]

    # 128-order song wraparound stops cleanly instead of replaying order 0 at D04
    s128 = A2MSong(n_channels=1, n_rows=8, tempo=50, speed=4)
    for o in range(1, 128):
        s128.append_order_pattern(1 if o < 127 else 2)
    s128.set_effect(0, 0, 0, "D00")
    s128.set_effect(1, 0, 0, "D00")
    s128.set_effect(127, 0, 0, "D04")
    assert len(list(s128.iter_playback_rows())) == 128

    # speed_update resets tempo/speed when looping back to (first_order, row=0)
    s_su = A2MSong(n_channels=1, n_rows=4, tempo=50, speed=6, common_flag=0x01)
    s_su.set_effect(0, 0, 0, "ZC0")
    s_su.set_effect(0, 1, 0, "F0A")
    s_su.set_effect(0, 2, 0, "ZC1")
    assert [r.ticks for r in s_su.iter_playback_rows()] == [6, 10, 10, 6, 10, 10, 10]


def test_a2m_v091_4op_instruments_global_effects_and_fmdata_eq() -> None:
    # 1. 4-op instrument pairs in get_used_instruments() and remove_unused_instruments()
    s = A2MSong(n_channels=6, n_rows=8)
    s.instruments = [
        A2MInstrument(name="Unused"),
        A2MInstrument(name="4Op-A", fm_data=A2MFMOPLData(ksl_vol_car=10)),
        A2MInstrument(name="4Op-B", fm_data=A2MFMOPLData(ksl_vol_car=20)),
        A2MInstrument(name="TrailingUnused"),
    ]
    s.ins_4op_flags = bytes([1, 2]) + bytes(127)  # 1-based pair (2, 3) -> 0-based (1, 2)
    s.set_note(0, 0, 0, "C-4", instrument=1)
    assert s.get_used_instruments() == [1, 2]
    assert s.view().n_used_instruments == 2
    remap = s.remove_unused_instruments()
    assert remap == {1: 0, 2: 1}
    assert [ins.name for ins in s.instruments] == ["4Op-A", "4Op-B"]
    assert s.get_cell(0, 0, 0).instrument == 0
    assert s.ins_4op_flags[0] == 1 and s.ins_4op_flags[1] == 1  # remapped to 1-based pair (1, 2)

    # 2. _is_global_effect protects ZCx/ZDx and &0x/&1x
    s_gl = load_song(FIXTURES_DIR / "a2m_v14_opl3_macros.a2m")
    assert isinstance(s_gl, A2MSong)
    dur_before = s_gl.get_duration()
    s_gl.clear_channel_notes(0, preserve_global_effects=True)
    assert s_gl.get_duration() == pytest.approx(dur_before)
    with pytest.raises(ValueError, match="global effect"):
        s_gl.set_effect(0, 0, 0, "A10", column=1, if_occupied="replace")

    # 3. A2MFMOPLData.__eq__ never crashes on mutated out-of-range attributes; to_bytes rejects bool
    f1 = A2MFMOPLData(ksl_vol_car=10)
    f2 = A2MFMOPLData(ksl_vol_car=10)
    f2.ksl_vol_car = 300
    assert (f1 == f2) is False
    f2.ksl_vol_car = True
    with pytest.raises(TypeError):
        f2.to_bytes()

    # 4. set_cell / clear_cell do not raise post-mutation ValueError when track.n_rows > subsong.n_rows
    s_sh = A2MSong(n_channels=2, n_rows=16)
    s_sh.set_note(0, 10, 0, "C-4")
    s_sh.set_fixed_note(0, 10, 0, True)
    s_sh.subsong.n_rows = 8  # shrink subsong without resizing track
    s_sh.clear_cell(0, 10, 0)
    assert s_sh.fixed_note_cells == {}
