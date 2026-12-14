"""Comprehensive unit tests for GoatTracker 2 (.sng) C64 SID reading, editing, timing, and writing."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from pulseroll import (
    DEFAULT_GT_NTSC_HZ,
    DEFAULT_GT_PAL_HZ,
    Effect,
    FormatError,
    GoatInstrument,
    GoatOrderList,
    GoatOrderStep,
    GoatTableEntry,
    GoatTrackerSong,
    Track,
    UnsupportedFormatError,
    detect_format_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.formats.goattracker import (
    decode_goattracker_effect,
    is_damaged_goattracker,
    is_valid_goattracker,
)


def test_goattracker_probe_and_unsupported_dialects() -> None:
    # Random / unrelated data rejected
    for raw in (b"", b"GTS", b"NOTGT2", b"GTS5" + b"\x00" * 50):
        assert not is_valid_goattracker(raw)
        if not raw.startswith(b"GTS5"):
            assert not is_damaged_goattracker(raw)
            assert detect_format_from_bytes(raw) is None
        assert not probe_bytes(raw).supported

    # Truncated GTS5 triggers Stage 2 damaged detection
    trunc = b"GTS5" + b"\x00" * 20
    assert not is_valid_goattracker(trunc)
    assert is_damaged_goattracker(trunc)
    pr_trunc = probe_bytes(trunc)
    assert pr_trunc.detected_format == "goattracker" and not pr_trunc.supported

    # GoatTracker 1.x (GTS!) cleanly identified and rejected with UnsupportedFormatError
    gts1 = b"GTS!" + b"\x00" * 120
    assert not is_valid_goattracker(gts1)
    assert is_damaged_goattracker(gts1)
    pr1 = probe_bytes(gts1)
    assert pr1.detected_format == "goattracker" and not pr1.supported
    assert any("GTS!" in e for e in pr1.errors)
    with pytest.raises(UnsupportedFormatError, match="GTS!"):
        load_song_from_bytes(gts1)

    # GTUltra extended chunk (0x1F) after valid GTS5 rejected with UnsupportedFormatError
    song = GoatTrackerSong(n_rows=4)
    gtu = song.to_bytes() + bytes([0x1F]) + b"\x00" * 20
    assert not is_valid_goattracker(gtu)
    assert is_damaged_goattracker(gtu)
    pr_gtu = probe_bytes(gtu)
    assert pr_gtu.detected_format == "goattracker" and not pr_gtu.supported
    assert any("Ultra" in e for e in pr_gtu.errors)
    with pytest.raises(UnsupportedFormatError, match="Ultra"):
        load_song_from_bytes(gtu)


def test_goattracker_create_edit_roundtrip_and_stream_io(tmp_path: Path) -> None:
    song = GoatTrackerSong(n_rows=8)
    song.title = "SID Anthem"
    song.author = "Composer"
    song.copyright = "2026 Pulseroll"
    song.instruments = [
        GoatInstrument(
            name="PulseLead",
            ad=0x09,
            sr=0xA4,
            wave_ptr=1,
            pulse_ptr=1,
            filter_ptr=1,
            speed_ptr=1,
            vib_delay=3,
            gate_timer=0x82,
            first_wave=0x41,
        )
    ]
    ins = song.instruments[0]
    assert (ins.attack, ins.decay, ins.sustain, ins.release) == (0, 9, 10, 4)
    assert ins.gate_ticks == 2 and ins.no_hardrestart is True and ins.legato is False

    song.wave_table = [GoatTableEntry(0x41, 0x00), GoatTableEntry(0xFF, 0x01)]
    assert song.wave_table[1].is_jump and song.wave_table[1].jump_target == 1
    assert not song.wave_table[0].is_jump and song.wave_table[0].jump_target is None
    song.pulse_table = [GoatTableEntry(0x88, 0x00), GoatTableEntry(0x04, 0x10), GoatTableEntry(0xFF, 0x02)]
    song.filter_table = [GoatTableEntry(0x90, 0xF1), GoatTableEntry(0xFF, 0x00)]
    song.speed_table = [GoatTableEntry(0x02, 0x40), GoatTableEntry(0x07, 0x05)]

    song.set_note(0, 0, 0, "C-4", instrument=0, effect="E02")
    song.set_note(0, 2, 0, "off")
    song.set_note(0, 4, 0, "keyon")
    song.set_note(0, 6, 0, "G#7", instrument=0, effect="F06")
    song.set_note(0, 0, 1, "C-0", instrument=0, effect="101")

    # Add pattern 3 with variable row count and order repeat/transpose
    song.subsong.set_track(0, 3, Track(4))
    song.set_order_list(
        0,
        GoatOrderList(
            steps=[
                GoatOrderStep(pattern=0, repeat=2, transpose=0),
                GoatOrderStep(pattern=3, repeat=1, transpose=-12),
            ],
            loop_step=1,
        ),
    )

    raw = song.to_bytes()
    assert raw[:4] == b"GTS5"
    assert is_valid_goattracker(raw)
    assert detect_format_from_bytes(raw) == "goattracker"

    # Stream & file I/O
    from_stream = load_song(io.BytesIO(raw))
    assert isinstance(from_stream, GoatTrackerSong)
    assert song.diff(from_stream) == []
    assert from_stream.to_bytes() == raw

    out_path = tmp_path / "anthem.sng"
    song.save(out_path)
    from_disk = load_song(out_path)
    assert isinstance(from_disk, GoatTrackerSong)
    assert song.diff(from_disk) == []
    assert from_disk.to_bytes() == raw


def test_goattracker_gts3_and_gts4_upgrades() -> None:
    # Build a GTS3 and GTS4 binary from a GTS5 template and verify upgrade semantics
    base = GoatTrackerSong(n_rows=4)
    base.instruments = [
        GoatInstrument(name="NoHR", ad=0x08, sr=0x80, gate_timer=0x02, first_wave=0x91),  # bit7 -> no-HR
        GoatInstrument(name="Legato", ad=0x00, sr=0xF0, gate_timer=0x02, first_wave=0x00),  # 0 -> legato
    ]
    base.pulse_table = [
        GoatTableEntry(0x88, 0x00),  # set pulse (left >= 0x80 -> unchanged)
        GoatTableEntry(0x04, 0x10),  # positive mod +16 -> doubled to +32 in GTS3, unchanged in GTS4
        GoatTableEntry(0x04, 0xF0),  # negative mod -16 -> doubled to -32 (0xE0) in GTS3
        GoatTableEntry(0x04, 0x60),  # +96 -> clamped to +127 (0x7F) in GTS3
        GoatTableEntry(0x04, 0xA0),  # -96 -> clamped to -128 (0x80) in GTS3
    ]
    raw_gts5 = base.to_bytes()

    gts3 = load_song_from_bytes(b"GTS3" + raw_gts5[4:])
    assert isinstance(gts3, GoatTrackerSong)
    assert gts3.source_version == "GTS3"
    assert gts3.instruments[0].no_hardrestart is True and gts3.instruments[0].first_wave == 0x11
    assert gts3.instruments[1].legato is True and gts3.instruments[1].first_wave == 0x00
    assert [e.right for e in gts3.pulse_table] == [0x00, 0x20, 0xE0, 0x7F, 0x80]
    # Re-saving upgrades canonically to GTS5 and diff is empty
    gts3_rt = load_song_from_bytes(gts3.to_bytes())
    assert gts3.diff(gts3_rt) == []

    gts4 = load_song_from_bytes(b"GTS4" + raw_gts5[4:])
    assert isinstance(gts4, GoatTrackerSong)
    assert gts4.source_version == "GTS4"
    # GTS4 does NOT double pulse speeds, but DOES upgrade firstwave->gatetimer
    assert [e.right for e in gts4.pulse_table] == [0x00, 0x10, 0xF0, 0x60, 0xA0]
    assert gts4.instruments[0].no_hardrestart is True and gts4.instruments[0].first_wave == 0x11
    assert gts4.instruments[1].legato is True


def test_goattracker_stereo_multisubsong_and_bulk_editing() -> None:
    song = GoatTrackerSong(n_channels=6, n_rows=8)
    assert song.is_stereo and song.n_channels == 6
    assert song.subsong.channel_names == ["SID1 Ch1", "SID1 Ch2", "SID1 Ch3", "SID2 Ch1", "SID2 Ch2", "SID2 Ch3"]

    sub1 = song.add_subsong()
    assert sub1 == 1 and song.n_subsongs == 2
    # Shared pool across subsongs
    song.subsongs[0].set_track(0, 7, Track(4))
    song.subsongs[0].set_track(0, 9, Track(6))  # unused pattern 9
    song.instruments = [GoatInstrument(name="Unused"), GoatInstrument(name="Used")]
    song.set_order_list(0, GoatOrderList([GoatOrderStep(7, repeat=2)], loop_step=0), subsong=1)
    song.set_note(0, 0, 0, "D-4", instrument=1, subsong=1)

    # Compact unused tracks across BOTH subsongs
    t_map = song.remove_unused_tracks()
    assert (None, 0) in t_map and (None, 7) in t_map and (None, 9) not in t_map
    assert song.get_order_list(0, subsong=1).steps[0].pattern == t_map[(None, 7)]
    assert song.get_cell(0, 0, 0, subsong=1).note == "D-4"

    # Compact unused instruments across BOTH subsongs
    i_map = song.remove_unused_instruments()
    assert i_map == {1: 0}
    assert len(song.instruments) == 1 and song.instruments[0].name == "Used"
    assert song.get_cell(0, 0, 0, subsong=1).instrument == 0

    # copy_track_from supports variable lengths (1..128)
    src = GoatTrackerSong(n_rows=12)
    src.set_note(0, 11, 0, "A-5", instrument=0, effect="509")
    next_pat = max(song.subsong.track_indices(0)) + 1
    song.copy_track_from(src, 0, 0, 0, next_pat)
    tr_next = song.get_track(0, next_pat)
    assert tr_next is not None and tr_next.n_rows == 12
    assert tr_next.peek_cell(11).note == "A-5"

    # Round-trip stereo multi-subsong
    raw = song.to_bytes()
    reloaded = load_song_from_bytes(raw)
    assert isinstance(reloaded, GoatTrackerSong)
    assert reloaded.is_stereo and reloaded.n_subsongs == 2
    assert reloaded.to_bytes() == raw
    assert reloaded.get_cell(0, 0, 0, subsong=1).note == "D-4"

    song.remove_subsong(1)
    assert song.n_subsongs == 1 and len(song.order_lists) == 1


def test_goattracker_timing_pal_ntsc_multispeed_funktempo_and_per_channel() -> None:
    # 1. Default PAL 50 Hz, 4 rows * 6 ticks = 24 ticks = 0.48 s
    song = GoatTrackerSong(n_rows=4, pal=True)
    assert song.subsong.tick_hz == DEFAULT_GT_PAL_HZ
    assert song.get_duration() == pytest.approx(24 / 50.0)

    # 2. Switch to NTSC 60 Hz
    song.pal = False
    assert song.subsong.tick_hz == DEFAULT_GT_NTSC_HZ
    assert song.get_duration() == pytest.approx(24 / 60.0)

    # 3. 2x multi-speed (120 Hz NTSC, default tempo 12 ticks/row -> same 0.40s wall-clock!)
    song.speed_multiplier = 2
    assert song.subsong.tick_hz == 120.0
    assert song.get_duration() == pytest.approx(48 / 120.0)

    # 4. Funktempo Exx referencing speed_table
    s_funk = GoatTrackerSong(n_rows=4, pal=True)
    s_funk.speed_table = [GoatTableEntry(7, 5)]
    s_funk.set_effect(0, 0, 0, "E01")
    rows = list(s_funk.iter_playback_rows())
    assert [r.ticks for r in rows] == [7, 5, 7, 5]
    assert s_funk.get_duration() == pytest.approx(24 / 50.0)

    # 5. Per-channel tempo F84 on ch0 (6 rows * 4 = 24 ticks) synced with ch1/ch2 (4 rows * 6 = 24 ticks)
    s_tup = GoatTrackerSong(n_rows=4, pal=True)
    s_tup.subsong.set_track(0, 3, Track(6))
    s_tup.set_order_list(0, GoatOrderList([GoatOrderStep(3)], loop_step=0))
    s_tup.set_effect(0, 0, 0, "F84")
    assert s_tup.get_duration() == pytest.approx(24 / 50.0)

    # 6. Instrument 63 initial tempo override (ad >= 2 and wave_ptr == 0)
    s_i63 = GoatTrackerSong(n_rows=4, pal=True)
    s_i63.instruments = [GoatInstrument() for _ in range(63)]
    s_i63.instruments[62].ad = 4
    s_i63.instruments[62].wave_ptr = 0
    assert [r.ticks for r in s_i63.iter_playback_rows()] == [4, 4, 4, 4]
    assert s_i63.get_duration() == pytest.approx(16 / 50.0)

    # 7. Two-phase global tempo: ch2 sets F04 on row 0 -> takes effect on row 0 for ALL channels!
    s_g = GoatTrackerSong(n_rows=2, pal=True)
    s_g.set_effect(0, 0, 2, "F04")
    assert [r.ticks for r in s_g.iter_playback_rows()] == [4, 4]

    # 8. Halting order list (loop_step == len(steps))
    s_halt = GoatTrackerSong(n_rows=2, pal=True)
    for ch in range(3):
        s_halt.set_order_list(ch, GoatOrderList([GoatOrderStep(0)], loop_step=1))
    assert s_halt.get_order_list(0).halts is True
    assert s_halt.get_duration() == pytest.approx(12 / 50.0)


def test_goattracker_effects_and_validation_parity() -> None:
    song = GoatTrackerSong(n_rows=4)
    assert song.decode_effect("F06").name == "Set Global Tempo"
    assert song.decode_effect("F84").name == "Set Channel Tempo"
    assert song.decode_effect("F84").value == 4
    assert song.decode_effect("D0F").name == "Set Master Volume"
    assert song.decode_effect("D20").name == "Timing Mark"
    assert decode_goattracker_effect(Effect("E", 0x01)).name == "Funktempo"

    # Empty string clears effect slot
    song.set_effect(0, 0, 0, "F04")
    song.set_effect(0, 0, 0, "")
    assert song.get_cell(0, 0, 0).get_effect(0) is None
    song.set_effect(0, 0, 0, "000")
    assert song.get_cell(0, 0, 0).get_effect(0) is None

    # Edit-time validation (reject bools, out-of-range notes/volumes/effects/dataclasses)
    with pytest.raises(NotImplementedError):
        song.set_volume(0, 0, 0, 10)
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "A-7")  # max is G#7
    with pytest.raises(ValueError):
        song.set_effect(0, 0, 0, "G01")
    with pytest.raises(TypeError):
        song.pal = 1  # type: ignore[assignment]
    with pytest.raises(TypeError):
        song.speed_multiplier = True
    with pytest.raises(TypeError):
        GoatTableEntry(left=True, right=0)
    with pytest.raises(ValueError):
        GoatOrderStep(pattern=208)
    with pytest.raises(ValueError):
        GoatOrderStep(pattern=0, repeat=17)
    with pytest.raises(ValueError):
        GoatOrderStep(pattern=0, transpose=15)
    with pytest.raises(ValueError):
        GoatOrderList(steps=[GoatOrderStep(0)], loop_step=2)

    # Save-time validation raises FormatError on corrupted structures
    bad1 = song.copy()
    bad1.wave_table = [GoatTableEntry(0, 0)] * 256
    with pytest.raises(FormatError):
        bad1.to_bytes()

    bad2 = song.copy()
    bad2.instruments = [GoatInstrument()] * 64
    with pytest.raises(FormatError):
        bad2.to_bytes()

    bad3 = song.copy()
    bad3.order_lists[0][0] = GoatOrderList([GoatOrderStep(0, repeat=2, transpose=1)] * 90, loop_step=0)
    with pytest.raises(FormatError, match="254"):
        bad3.to_bytes()

    bad4 = song.copy()
    bad4.subsong.tracks[0][0] = Track(129)
    with pytest.raises(FormatError):
        bad4.to_bytes()

    bad5 = song.copy()
    bad5.title = 123  # type: ignore[assignment]
    with pytest.raises(FormatError):
        bad5.to_bytes()

    bad6 = song.copy()
    bad6.order_lists.append(bad6.order_lists[0])
    with pytest.raises(FormatError):
        bad6.to_bytes()
