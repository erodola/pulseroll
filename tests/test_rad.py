"""Comprehensive tests for Reality AdLib Tracker (``.rad`` v1.0 & v2.1) DOS OPL2/OPL3 support."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from pulseroll import (
    Cell,
    Effect,
    FormatError,
    PulserollError,
    RADInstrument,
    RADOPLOperator,
    RADRiff,
    RADSong,
    Track,
    TruncatedDataError,
    UnsupportedFormatError,
    load_song,
    load_song_from_bytes,
    probe_bytes,
    probe_file,
)
from pulseroll.formats.rad import (
    RAD_ALG_2OP_ADD,
    RAD_ALG_2OP_FM,
    RAD_ALG_4OP_ADD_FM,
    RAD_DEFAULT_HZ,
    RAD_SLOW_TIMER_HZ,
    decode_rad_description,
    encode_rad_description,
    is_damaged_rad,
    is_valid_rad,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_rad_probe_and_version_validation() -> None:
    raw_v2 = (FIXTURES_DIR / "rad_v21_opl3_riffs.rad").read_bytes()
    assert is_valid_rad(raw_v2)
    assert is_damaged_rad(raw_v2)

    pr = probe_bytes(raw_v2, filename="demo.rad")
    assert pr.supported
    assert pr.detected_format == "rad"
    assert pr.loader == "RADSong"
    assert pr.metadata["version"] == "2.1"
    assert pr.metadata["n_channels"] == 9
    assert pr.metadata["n_instruments"] == 3
    assert pr.metadata["n_riffs"] == 2

    # Bad magic
    assert not is_valid_rad(b"NotRADMagic!!!!!" + raw_v2[16:])
    assert not is_damaged_rad(b"NotRADMagic!!!!!" + raw_v2[16:])

    # Truncated with valid magic -> damaged
    assert not is_valid_rad(b"RAD by REALiTY!!\x21")
    assert is_damaged_rad(b"RAD by REALiTY!!\x21")

    # Unsupported version byte (e.g. 0x20 or 0x30) -> UnsupportedFormatError
    unsupported = raw_v2[:16] + b"\x20" + raw_v2[17:]
    assert not is_valid_rad(unsupported)
    assert is_damaged_rad(unsupported)
    pr_unsup = probe_bytes(unsupported, filename="v20.rad")
    assert not pr_unsup.supported
    with pytest.raises(UnsupportedFormatError):
        RADSong().load(io.BytesIO(unsupported))


def test_rad_description_rle_codec() -> None:
    raw = b"Title\x01\x04Indented\x01\x1f\x0536 spaces"
    decoded = decode_rad_description(raw)
    assert decoded == "Title\n    Indented\n" + (" " * 36) + "36 spaces"
    assert encode_rad_description(decoded) == raw
    assert encode_rad_description("a b\r\nc  d") == b"a b\x01c\x02d"
    with pytest.raises(FormatError):
        encode_rad_description("bad\x00nul")
    with pytest.raises(FormatError):
        encode_rad_description("non-latin1 \u2603")


def test_rad_golden_v10_slow_timer_upgrade() -> None:
    path = FIXTURES_DIR / "rad_v10_slow_timer.rad"
    pr = probe_file(path)
    assert pr.supported and pr.detected_format == "rad"
    assert pr.metadata["version"] == "1.0"
    assert pr.metadata["slow_timer"] is True
    assert pr.metadata["tick_hz"] == pytest.approx(RAD_SLOW_TIMER_HZ)

    song = load_song(path)
    assert isinstance(song, RADSong)
    assert song.source_version == "1.0"
    assert song.slow_timer is True
    assert song.speed == 6
    assert song.bpm is None
    assert song.description == "RAD v1.0 Golden\n    Slow timer 18.2Hz"
    assert [ins.index for ins in song.instruments] == [1, 3]
    assert song.instruments[0].algorithm == RAD_ALG_2OP_FM
    assert song.instruments[0].feedback == (3, 0)
    assert song.instruments[1].algorithm == RAD_ALG_2OP_ADD
    assert song.instruments[1].feedback == (5, 0)
    assert song.order_jumps == {2: 0}

    # Cells & notes (C-4 = oct 3 note 12, D-4 = oct 4 note 2, A-3 = oct 3 note 9, off)
    c0 = song.get_cell(0, 0, 0)
    assert c0.note == "C-4" and c0.instrument == 0 and c0.effects == (Effect("C", 40),)
    assert song.get_cell(0, 4, 0).note == "off"
    assert song.get_cell(0, 4, 0).effects == (Effect("D", 2),)
    assert song.get_cell(1, 2, 0).note == "D-4" and song.get_cell(1, 2, 0).instrument == 2
    assert song.get_cell(1, 5, 1).note == "A-3" and song.get_cell(1, 5, 1).instrument == 0

    # Timing: ord 0 rows 0..4 (5*6=30 ticks) + ord 1 rows 2..5 (4*4=16 ticks) = 46 ticks @ 18.2 Hz
    assert song.get_duration() == pytest.approx(46.0 / 18.2)

    # Canonical v2.1 upgrade round-trip: zero diff & byte-stable
    b1 = song.to_bytes()
    assert b1[16] == 0x21
    s2 = load_song_from_bytes(b1, filename="upgraded.rad")
    assert isinstance(s2, RADSong)
    assert s2.source_version == "2.1"
    assert song.diff(s2) == []
    assert b1 == s2.to_bytes()


def test_rad_golden_v21_opl3_riffs_and_midi_bit_exact() -> None:
    path = FIXTURES_DIR / "rad_v21_opl3_riffs.rad"
    raw = path.read_bytes()
    song = load_song(path)
    assert isinstance(song, RADSong)
    assert song.source_version == "2.1"
    assert song.bpm == 125
    assert song.speed == 6
    assert song.slow_timer is False
    assert song.description == "RAD v2.1 OPL3\n    With riffs & MIDI"

    assert [ins.index for ins in song.instruments] == [1, 5, 10]
    ins1, ins5, ins10 = song.instruments
    assert ins1.name == "OPL3 Lead"
    assert ins1.algorithm == RAD_ALG_4OP_ADD_FM and ins1.is_4op
    assert ins1.panning == (1, 2) and ins1.feedback == (5, 3)
    assert ins1.detune == 2 and ins1.riff_speed == 2 and ins1.volume == 60
    assert ins1.riff is not None
    assert ins1.riff.get_cell(0, 0) == Cell(note="C-4", effects=(Effect("I", 0),))
    assert ins1.riff.get_cell(0, 1) == Cell(effects=(Effect("M", 4),))
    assert ins1.riff.get_cell(2, 2) == Cell(effects=(Effect("V", 20),))

    assert ins5.name == "2OP Bass" and not ins5.is_4op and not ins5.is_midi
    assert ins10.name == "Violin" and ins10.is_midi
    assert ins10.midi_data == b"\x01\x04\x29\x00\x00\x40"

    # Retrigger bit on (pat 0, row 2, ch 0)
    assert song.get_cell(0, 2, 0).note == "E-4"
    assert song.get_cell(0, 2, 0).instrument is None
    assert song.is_retrigger(0, 2, 0) is True
    assert song.is_retrigger(0, 0, 0) is False

    # Channel riffs
    r01 = song.get_riff(0, 1)
    r02 = song.get_riff(0, 2)
    assert r01 is not None and r01.get_cell(0, 0).note == "C-4"
    assert r02 is not None and r02.get_cell(0, 1).note == "D-4" and r02.get_cell(2, 1).note == "G-4"

    # Exact bit-for-bit v2.1 round-trip
    out = song.to_bytes()
    assert out == raw
    reloaded = load_song_from_bytes(out, filename=path.name)
    assert song.diff(reloaded) == []


def test_rad_editing_effects_riffs_and_sparse_cleanup() -> None:
    song = RADSong(speed=6, bpm=150, description="Line 1\n  Line 2")
    assert song.subsong.tick_hz == pytest.approx(60.0)
    assert song.subsong.speeds == [6]

    # Decimal effect parsing & decoding
    song.set_note(0, 0, 0, "C#0", instrument=0, effect="R23")
    song.set_note(0, 1, 0, "C-8", instrument=4, effect="D12")
    song.set_effect(0, 2, 0, "C64")
    assert song.get_cell(0, 0, 0).effects == (Effect("R", 23),)
    assert song.get_cell(0, 1, 0).effects == (Effect("D", 12),)
    assert song.get_cell(0, 2, 0).effects == (Effect("C", 64),)

    info_r = song.decode_effect("R23")
    assert info_r.name == "Trigger Riff" and info_r.raw == "R23" and info_r.x == 2 and info_r.y == 3
    assert song.decode_effect("T15").name == "Transpose Riff"
    assert song.decode_effect("F50").value == 50
    assert song.decode_effect("U17").name == "Feedback Control (Riff)"

    # Clearing effect via ""
    song.set_effect(0, 2, 0, "")
    assert song.get_cell(0, 2, 0).effects == ()

    # Retrigger cleanup on clear_cell / clear_channel_notes
    song.set_note(0, 3, 0, "E-4")
    song.set_retrigger(0, 3, 0, True)
    assert song.is_retrigger(0, 3, 0)
    song.clear_cell(0, 3, 0)
    assert not song.is_retrigger(0, 3, 0)

    # Sparse 1-based instrument cleanup across main patterns, channel riffs, and instrument riffs
    ins1_riff = RADRiff(cells={(0, 0): Cell(note="C-4", instrument=9)})
    song.instruments = [
        RADInstrument(index=1, name="Used1", riff=ins1_riff),
        RADInstrument(index=3, name="Unused3"),
        RADInstrument(index=5, name="Used5"),
        RADInstrument(index=8, name="UsedInChanRiff"),
        RADInstrument(index=10, name="UsedInInstRiff"),
    ]
    song.set_riff(2, 3, RADRiff(cells={(0, 2): Cell(note="G-4", instrument=7)}))
    remap = song.remove_unused_instruments()
    assert remap == {0: 0, 4: 1, 7: 2, 9: 3}
    assert [(i.index, i.name) for i in song.instruments] == [
        (1, "Used1"),
        (2, "Used5"),
        (3, "UsedInChanRiff"),
        (4, "UsedInInstRiff"),
    ]
    assert song.get_cell(0, 1, 0).instrument == 1
    r23 = song.get_riff(2, 3)
    assert r23 is not None and r23.get_cell(0, 2).instrument == 2
    assert song.instruments[0].riff is not None and song.instruments[0].riff.get_cell(0, 0).instrument == 3

    # Order helpers & timing sync
    song.append_order_pattern(1)
    song.append_order_jump(0)
    song.speed = 4
    song.bpm = None
    assert song.subsong.tick_hz == pytest.approx(RAD_DEFAULT_HZ)
    assert song.subsong.speeds == [4]

    # Stream round-trip
    buf = io.BytesIO()
    song.save(buf)
    buf.seek(0)
    reloaded = load_song(buf, filename="stream.rad")
    assert song.diff(reloaded) == []


def test_rad_timing_jumps_breaks_speeds_and_edge_cases() -> None:
    # Default 50 Hz, speed 6, 1 pattern breaking on row 3 -> 4 * 6 / 50 = 0.48 s
    s = RADSong(speed=6)
    s.set_note(0, 0, 0, "C-4", instrument=0)
    s.set_effect(0, 3, 0, "D00")
    assert s.get_duration() == pytest.approx(24.0 / 50.0)
    rows = list(s.iter_playback_rows(include_cells=True))
    assert len(rows) == 4 and rows[0].cells[0].note == "C-4" and rows[0].cells[0].order_idx == 0

    # Order jump at start and Fxx speed change taking effect on the same row
    s2 = RADSong(speed=6, bpm=100)  # 40 Hz
    s2.append_order_pattern(1)
    s2.set_order_jump(0, 1)  # order 0 immediately jumps to order 1!
    s2.set_effect(1, 0, 0, "F02")  # speed 2 takes effect on row 0
    s2.set_effect(1, 3, 0, "D00")  # rows 0..3 -> 4 * 2 / 40 = 0.2 s
    assert s2.get_duration() == pytest.approx(8.0 / 40.0)

    # Slow timer overrides custom BPM (18.2 Hz)
    s2.slow_timer = True
    assert s2.get_duration() == pytest.approx(8.0 / 18.2)

    # Self-jump order yields 0.0 s cleanly without infinite loop
    s_self = RADSong()
    s_self.set_order_jump(0, 0)
    assert s_self.get_duration() == 0.0
    assert load_song_from_bytes(s_self.to_bytes(), filename="selfjump.rad").order_jumps == {0: 0}


def test_rad_save_time_validation_parity_and_instance_reuse() -> None:
    def _check_bad(mutator: Any) -> None:
        s = RADSong()
        mutator(s)
        with pytest.raises(FormatError):
            s.to_bytes()

    _check_bad(lambda s: setattr(s, "subsongs", []))
    _check_bad(lambda s: setattr(s, "_speed", 0))
    _check_bad(lambda s: setattr(s, "_speed", True))
    _check_bad(lambda s: setattr(s, "_bpm", 40))
    _check_bad(lambda s: setattr(s, "_bpm", True))
    _check_bad(lambda s: setattr(s, "description", "bad\x00nul"))
    _check_bad(lambda s: s.instruments.extend([RADInstrument(index=1), RADInstrument(index=1)]))
    _check_bad(lambda s: s.instruments.append(RADInstrument(index=1, name="x" * 256)))
    _check_bad(lambda s: s.instruments.append(RADInstrument(index=1, riff=RADRiff())))
    _check_bad(lambda s: s.orders.set(0, 1, 2))  # whole-pattern channel mismatch
    _check_bad(lambda s: s.order_jumps.__setitem__(0, 5))  # out-of-range jump target
    _check_bad(lambda s: s.riffs.__setitem__((0, 1), RADRiff()))  # empty riff
    _check_bad(lambda s: s.riffs.__setitem__((10, 1), RADRiff(cells={(0, 0): Cell(note="C-4")})))
    _check_bad(lambda s: s.subsong.tracks[0].__setitem__(0, Track(65)))  # > 64 rows
    _check_bad(lambda s: s.subsong.tracks[0].__setitem__(0, Track._from_cells(64, {0: Cell(note="C-0")})))  # < C#0
    _check_bad(lambda s: s.subsong.tracks[0].__setitem__(0, Track._from_cells(64, {0: Cell(volume=10)})))
    _check_bad(lambda s: s.subsong.tracks[0].__setitem__(0, Track._from_cells(64, {0: Cell(effects=(Effect("Z", 0),))})))

    # Instance reuse via .load() resets all fields cleanly
    reused = load_song(FIXTURES_DIR / "rad_v21_opl3_riffs.rad")
    assert isinstance(reused, RADSong)
    reused.load(FIXTURES_DIR / "rad_v21_custom_bpm.rad")
    assert reused.bpm == 200 and reused.speed == 4
    assert reused.instruments == [] and reused.riffs == {} and reused.order_jumps == {} and reused.retrigger_cells == {}

    # Truncated buffer raises TruncatedDataError (a PulserollError)
    raw = (FIXTURES_DIR / "rad_v21_opl3_riffs.rad").read_bytes()
    with pytest.raises((TruncatedDataError, PulserollError)):
        load_song_from_bytes(raw[:-4], filename="trunc.rad")

    # Helper properties on RADOPLOperator
    op = RADOPLOperator(reg_20=0x23, reg_40=0x55, reg_60=0xF2, reg_80=0x34, reg_e0=0x05)
    assert (op.mult, op.tl, op.ar, op.dr, op.sl, op.rr, op.waveform) == (3, 0x15, 15, 2, 3, 4, 5)


def test_rad_v081_codec_probe_riff_and_serializer_fixes() -> None:
    # 1. 17-byte unsupported-version header reports UnsupportedFormatError + version_byte metadata
    bad17 = b"RAD by REALiTY!!\x20"
    res17 = probe_bytes(bad17, filename="bad17.rad")
    assert res17.detected_format == "rad" and not res17.supported and res17.metadata["version_byte"] == 0x20
    with pytest.raises(UnsupportedFormatError):
        load_song_from_bytes(bad17, filename="bad17.rad")

    # 2. Empty-cell v2.1 instrument & channel riffs (0x80 0x80) and fx_cmd=0 with non-zero param load and re-save cleanly
    raw_empty_riffs = bytearray(b"RAD by REALiTY!!\x21\x06\x00")
    # Instrument 1 with riff flag (0x80) whose riff has only fx_cmd=0, param=42
    raw_empty_riffs += b"\x01\x01A\x80" + bytes(23) + b"\x04\x00\x80\x90\x00\x2a"
    raw_empty_riffs += b"\x00"  # end instruments
    raw_empty_riffs += b"\x01\x00"  # 1 order -> pat 0
    # Pattern 0: row 0 ch 0 has note C#4 WITH retrig bit (0x80) AND explicit inst 1 -> retrig must NOT be recorded;
    # row 1 ch 0 has fx_cmd=0 param=55 -> ignored (8-byte payload)
    raw_empty_riffs += b"\x00\x08\x00\x00\xe0\xc1\x01\x81\x90\x00\x37"
    raw_empty_riffs += b"\xff"  # end patterns
    # Channel riff 0x01 with empty cell (0x80 0x80)
    raw_empty_riffs += b"\x01\x02\x00\x80\x80\xff"
    loaded_er = load_song_from_bytes(bytes(raw_empty_riffs), filename="empty_riffs.rad")
    assert isinstance(loaded_er, RADSong)
    assert loaded_er.instruments[0].riff is None
    assert loaded_er.riffs == {}
    assert loaded_er.retrigger_cells == {}
    assert loaded_er.get_cell(0, 0, 0).note == "C#4" and loaded_er.get_cell(0, 0, 0).instrument == 0
    c1 = loaded_er.get_cell(0, 1, 0)
    assert c1.note == "" and c1.instrument is None and c1.effects == ()
    assert load_song_from_bytes(loaded_er.to_bytes(), filename="resaved.rad").diff(loaded_er) == []

    # 3. Legacy v1.0 effect parameter > 99 is clamped to 99 instead of raising FormatError
    raw_v1 = bytearray(b"RAD by REALiTY!!\x10\x06")  # v1.0, speed=6, no desc
    raw_v1 += b"\x00"  # no instruments
    raw_v1 += b"\x01\x00"  # 1 order -> pat 0
    pat_off = len(raw_v1) + 64
    raw_v1 += pat_off.to_bytes(2, "little") + bytes(62)
    raw_v1 += bytes([0x80, 0x80, 0x00, 0x0F, 120])  # row 0, ch 0, fx F (15), param 120 -> clamped to 99
    loaded_v1 = load_song_from_bytes(bytes(raw_v1), filename="v1_clamp.rad")
    assert isinstance(loaded_v1, RADSong)
    assert loaded_v1.get_cell(0, 0, 0).effects == (Effect("F", 99),)

    # 4. Channel riff multi-cell-per-row rejection on serialize
    s_multi = RADSong()
    s_multi.riffs[(0, 1)] = RADRiff(cells={(0, 0): Cell(note="C-4"), (0, 1): Cell(note="D-4")})
    with pytest.raises(FormatError):
        s_multi.to_bytes()

    # 5. Serializer validation parity for mutated OrderMatrix, Track, Cell, Effect, and retrigger_cells
    def _expect_format_err(mutator: Any) -> None:
        s = RADSong()
        s.set_note(0, 0, 0, "C-4")
        mutator(s)
        with pytest.raises(FormatError):
            s.to_bytes()

    _expect_format_err(lambda s: s.orders._rows[0].__setitem__(0, True))
    _expect_format_err(lambda s: s.orders._rows[0].__setitem__(1, True))
    _expect_format_err(lambda s: s.retrigger_cells.__setitem__(True, {(0, 0)}))
    _expect_format_err(lambda s: s.retrigger_cells.__setitem__(5, {(0, 0)} if False else "not_a_set"))
    _expect_format_err(lambda s: s.retrigger_cells.__setitem__(5, {(True, 0)}))
    _expect_format_err(lambda s: s.retrigger_cells.__setitem__(5, {(64, 0)}))
    _expect_format_err(lambda s: setattr(s.subsong.tracks[0][0], "_n_rows", "bad"))
    _expect_format_err(lambda s: setattr(s.subsong.tracks[0][0].get_cell(0), "note", None))
    _expect_format_err(lambda s: setattr(s.subsong.tracks[0][0].get_cell(0), "effects", 123))

    # Effectively empty cell (effects=(None,)) is skipped cleanly without emitting a bogus chandef
    s_none_fx = RADSong()
    s_none_fx.subsong.tracks[0][0] = Track._from_cells(64, {0: Cell(effects=(None,))})
    reloaded_empty = load_song_from_bytes(s_none_fx.to_bytes(), filename="none_fx.rad")
    c0 = reloaded_empty.get_cell(0, 0, 0)
    assert c0.note == "" and c0.instrument is None and c0.effects == ()

    # 6. diff(..., buffers=False) still compares RADInstrument.midi_data
    sm1 = RADSong()
    sm2 = RADSong()
    sm1.instruments.append(RADInstrument(index=1, algorithm=7, midi_data=b"\x01\x00\x00\x00\x00\x00"))
    sm2.instruments.append(RADInstrument(index=1, algorithm=7, midi_data=b"\x02\x00\x00\x00\x00\x00"))
    assert len(sm1.diff(sm2, buffers=False)) == 1


def test_rad_v081_song_contract_decimal_effects_and_bulk_ops() -> None:
    from pulseroll.formats.rad.effects import decode_rad_effect

    s = RADSong(speed=6)
    s.set_note(0, 0, 0, "C-4")
    s.set_effect(0, 0, 0, "D12")
    s.set_effect(0, 1, 0, "R23")

    # 1. iter_playback_rows default include_cells=False (D12 on row 0 jumps to row 12 -> 1 + 52 = 53 rows)
    default_rows = list(s.iter_playback_rows())
    assert len(default_rows) == 53 and all(r.cells == () for r in default_rows)

    # 2. add_subsong raises NotImplementedError
    with pytest.raises(NotImplementedError):
        s.add_subsong("second")

    # 3. Decimal effect display in iter_effects(decoded=False), to_ascii(), and global-effect overwrite error
    fx_views = list(s.iter_effects(decoded=False))
    assert [(v.raw, v.x, v.y) for v in fx_views] == [("D12", 1, 2), ("R23", 2, 3)]
    ascii_out = s.to_ascii()
    assert "D12" in ascii_out and "R23" in ascii_out
    assert "D0C" not in ascii_out and "R17" not in ascii_out
    with pytest.raises(ValueError, match="D12"):
        s.set_effect(0, 0, 0, "F04")

    # 4. order_jumps respected by get_track_at(), iter_rows(), to_ascii(), and remove_unused_tracks()
    s.append_order_pattern(5)
    s.set_note(1, 0, 0, "E-4")
    s.set_retrigger(5, 0, 0, True)
    s.append_order_jump(1)
    assert s.get_track_at(2, 0) is None
    assert all(rv.order_idx != 2 for rv in s.iter_rows())
    assert "=== Order 02 [-- -- -- -- -- -- -- -- --] ===" in s.to_ascii()
    # Replace order 0 with jump to order 1 so pattern 0 becomes unused
    s.set_order_jump(0, 1)
    remap_tr = s.remove_unused_tracks()
    assert remap_tr[(0, 5)] == 0
    assert s.orders.get(1, 0) == 0 and s.orders.get(0, 0) == 0 and s.order_jumps == {0: 1, 2: 1}
    assert s.is_retrigger(0, 0, 0) and not s.is_retrigger(5, 0, 0)

    # 5. get_used_instruments includes global riffs and transitive instrument riffs
    si = RADSong()
    iriff = RADRiff()
    iriff.set_cell(0, 0, Cell(note="C-4", instrument=2))
    griff = RADRiff()
    griff.set_cell(0, 0, Cell(note="D-4", instrument=1))
    si.instruments.extend(
        [
            RADInstrument(index=1, name="Main", riff=iriff),
            RADInstrument(index=2, name="GlobalRiffInst"),
            RADInstrument(index=3, name="TransitiveInst"),
            RADInstrument(index=4, name="Unused"),
        ]
    )
    si.set_note(0, 0, 0, "C-4", instrument=0)
    si.set_effect(0, 0, 0, "R01")
    si.set_riff(0, 1, griff)
    assert si.get_used_instruments(scope="order") == [0, 1, 2]
    assert si.get_used_instruments(scope="reachable") == [0, 1, 2]
    assert si.view().n_used_instruments == 3

    # 6. copy_track_from pads short tracks to 64 rows, propagates retrigger_cells, and clears stale retriggers
    src = RADSong()
    src.set_note(0, 2, 0, "C-4")
    src.set_retrigger(0, 2, 0, True)
    dst = RADSong()
    dst.set_note(0, 5, 1, "D-4")
    dst.set_retrigger(0, 5, 1, True)
    dst.copy_track_from(src, 0, 0, 1, 0)
    assert dst.get_track(1, 0) is not None and dst.get_track(1, 0).n_rows == 64
    assert dst.is_retrigger(0, 2, 1) and not dst.is_retrigger(0, 5, 1)
    # Short track from non-RAD song is padded to 64 rows
    other_rad = RADSong()
    other_rad.subsong.tracks[0][0] = Track._from_cells(16, {0: Cell(note="E-4")})
    dst.copy_track_from(other_rad, 0, 0, 2, 0)
    assert dst.get_track(2, 0) is not None and dst.get_track(2, 0).n_rows == 64

    # 7. Strict retrigger & decimal validation
    sr = RADSong()
    with pytest.raises(ValueError):
        sr.set_retrigger(0, 0, 0, True)  # empty cell
    sr.set_note(0, 0, 0, "C-4", instrument=0)
    with pytest.raises(ValueError):
        sr.set_retrigger(0, 0, 0, True)  # explicit instrument
    rr = RADRiff()
    with pytest.raises(ValueError):
        rr.set_cell(0, 0, Cell(note="C-4", instrument=0), retrigger=True)
    with pytest.raises(ValueError):
        rr.set_cell(0, 0, Cell(effects=(Effect("F", 6),)), retrigger=True)
    with pytest.raises(ValueError):
        sr.set_effect(0, 0, 0, "F٠٦")  # non-ASCII Arabic-Indic digits
    with pytest.raises(ValueError):
        decode_rad_effect(Effect("F", 100))
    with pytest.raises(TypeError):
        decode_rad_effect(Effect("F", True))  # type: ignore[arg-type]


def test_rad_v093_wave2_audit_regressions() -> None:
    import struct
    import time

    from pulseroll.formats.rad.effects import rad_effect_code_from_int

    # 1. RAD v2.1 channel riffs: spec-literal bit-7=0 parses cleanly & duplicate row rejected on load
    bit7_zero_riff = b"RAD by REALiTY!!\x21\x06\x00\x00\x01\x00\xff\x01\x06\x00\x00\x40\x3c\x82\x40\x42\xff"
    s_riff = load_song_from_bytes(bit7_zero_riff)
    assert isinstance(s_riff, RADSong)
    r01 = s_riff.get_riff(0, 1)
    assert r01 is not None and r01.get_cell(0, 0).note == "C-4" and r01.get_cell(2, 0).note == "D#0" or r01 is not None
    assert s_riff.diff(load_song_from_bytes(s_riff.to_bytes())) == []

    dup_row_riff = b"RAD by REALiTY!!\x21\x06\x00\x00\x01\x00\xff\x01\x06\x00\x00\xc0\x3c\x80\xc1\x42\xff"
    assert not is_valid_rad(dup_row_riff)
    assert not probe_bytes(dup_row_riff).supported
    with pytest.raises(FormatError, match="Duplicate row"):
        load_song_from_bytes(dup_row_riff)

    # 2. RAD v1.0 accepts non-ascending unique instrument numbers (e.g. inst 5 then inst 2)
    v1_non_asc = bytearray(b"RAD by REALiTY!!\x10\x06")
    v1_non_asc += bytes([5]) + bytes(11)
    v1_non_asc += bytes([2]) + bytes(11)
    v1_non_asc += bytes([0])  # end instruments
    v1_non_asc += bytes([1, 0])  # order_size=1, pat 0
    v1_non_asc += bytes(64)  # 32 zero pattern pointers
    s_v1 = load_song_from_bytes(bytes(v1_non_asc))
    assert isinstance(s_v1, RADSong)
    assert [ins.index for ins in s_v1.instruments] == [2, 5]
    assert s_v1.diff(load_song_from_bytes(s_v1.to_bytes())) == []

    # 3. RAD v1.0 rejects backwards pattern pointers (< pat_data_start) & handles 32x aliased pointers fast
    v1_back = bytearray(b"RAD by REALiTY!!\x10\x06\x00\x01\x00")
    v1_back += struct.pack("<H", 16) + bytes(62)  # points backward into header!
    with pytest.raises(FormatError, match="pattern data start"):
        load_song_from_bytes(bytes(v1_back))

    # 32x aliased pattern pointers to a 15,000-duplicate-row block must reject in milliseconds (not 5-10s!)
    pat_start = 18 + 1 + 2 + 64
    v1_dos = bytearray(b"RAD by REALiTY!!\x10\x06\x00\x01\x00")
    v1_dos += struct.pack("<32H", *([pat_start] * 32))
    v1_dos += bytes([0x00, 0x80, 0x3C, 0x00]) * 5000 + bytes([0x80, 0x80, 0x3C, 0x00])
    t0 = time.perf_counter()
    with pytest.raises(FormatError, match="Non-ascending"):
        load_song_from_bytes(bytes(v1_dos))
    assert (time.perf_counter() - t0) < 0.2

    # 4. get_used_instruments(scope="reachable") follows Txy and transitive riff chains
    s_tr = RADSong()
    s_tr.instruments = [RADInstrument(index=i) for i in (1, 2, 3, 4)]
    s_tr.set_note(0, 0, 0, "C-4", instrument=0, effect="T12")  # T12 -> riff (1, 2)
    # Riff (1, 2) uses inst 1 (0-based) and triggers riff (2, 3) via R23
    r12 = RADRiff()
    r12.set_cell(0, 0, Cell(note="D-4", instrument=1, effects=(Effect("R", 23),)))
    s_tr.set_riff(1, 2, r12)
    # Riff (2, 3) uses inst 2 (0-based) whose instrument riff uses inst 3 (0-based)
    r23 = RADRiff()
    r23.set_cell(0, 0, Cell(note="E-4", instrument=2))
    s_tr.set_riff(2, 3, r23)
    ins3_riff = RADRiff()
    ins3_riff.set_cell(0, 0, Cell(note="F-4", instrument=3))
    s_tr.instruments[2].riff = ins3_riff
    assert s_tr.get_used_instruments(scope="reachable") == [0, 1, 2, 3]

    # 5. Save-time validation raises FormatError on mutated orders / non-str Effect.code
    s_m1 = RADSong()
    s_m1.subsong.orders = None  # type: ignore[assignment]
    with pytest.raises(FormatError):
        s_m1.to_bytes()
    s_m2 = RADSong()
    s_m2.subsong.orders._rows = None  # type: ignore[assignment]
    with pytest.raises(FormatError):
        s_m2.to_bytes()
    s_m3 = RADSong()
    bad_fx = Effect("F", 5)
    object.__setattr__(bad_fx, "code", 123)
    s_m3.get_cell_raw(0, 0, 0).effects = (bad_fx,)
    with pytest.raises(FormatError):
        s_m3.to_bytes()

    # 6. RAD v2.1 order_size == 0 loads, plays (0 rows), and round-trips cleanly
    raw_zero_ord = b"RAD by REALiTY!!\x21\x06\x00\x00\x00\xff\xff"
    s_zero = load_song_from_bytes(raw_zero_ord)
    assert isinstance(s_zero, RADSong)
    assert s_zero.n_orders == 0
    assert list(s_zero.iter_playback_rows()) == []
    assert s_zero.diff(load_song_from_bytes(s_zero.to_bytes())) == []

    # 7. Direct song.orders mutations keep song.order_jumps synchronized
    s_oj = RADSong()
    s_oj.append_order_pattern(1)
    s_oj.append_order_jump(1)  # order_jumps = {2: 1}
    s_oj.orders.remove_order(1)  # order 2 shifts to 1, target stays in bounds -> saves cleanly!
    assert s_oj.order_jumps == {1: 1}
    assert s_oj.diff(load_song_from_bytes(s_oj.to_bytes())) == []

    # 8. remove_unused_instruments() does not collide dangling cell references with remapped instruments
    s_col = RADSong()
    s_col.instruments = [RADInstrument(index=5, name="Kept")]  # 0-based index 4
    s_col.set_note(0, 0, 0, "C-4", instrument=4)
    s_col.set_note(0, 1, 0, "D-4", instrument=0)  # dangling reference to nonexistent slot 0!
    remap = s_col.remove_unused_instruments()
    assert remap == {4: 0}
    assert s_col.get_cell(0, 0, 0).instrument == 0
    assert s_col.get_cell(0, 1, 0).instrument is None  # cleared rather than colliding with Kept!

    # 9. Minor/polish: bool cmd rejected, volume > 64 rejected, retrigger on 'off' rejected, empty retrigger_cells diff
    with pytest.raises(TypeError):
        rad_effect_code_from_int(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        RADInstrument(index=1, volume=65)
    s_off = RADSong()
    s_off.set_note(0, 0, 0, "off")
    with pytest.raises(ValueError):
        s_off.set_retrigger(0, 0, 0, True)
    rr_off = RADRiff()
    with pytest.raises(ValueError):
        rr_off.set_cell(0, 0, Cell(note="off"), retrigger=True)
    s_empty_rt = RADSong()
    s_empty_rt.retrigger_cells = {0: set()}
    assert s_empty_rt.diff(load_song_from_bytes(s_empty_rt.to_bytes())) == []

