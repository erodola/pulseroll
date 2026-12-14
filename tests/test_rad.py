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
