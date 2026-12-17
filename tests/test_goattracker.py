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
    song.subsongs[0].set_track(0, 15, Track(4))
    song.subsongs[0].set_track(0, 19, Track(6))  # unused pattern 19
    song.instruments = [GoatInstrument(name="Unused"), GoatInstrument(name="Used")]
    song.set_order_list(0, GoatOrderList([GoatOrderStep(15, repeat=2)], loop_step=0), subsong=1)
    song.set_note(0, 0, 0, "D-4", instrument=1, subsong=1)

    # Compact unused tracks across BOTH subsongs
    t_map = song.remove_unused_tracks()
    assert (None, 0) in t_map and (None, 15) in t_map and (None, 19) not in t_map
    assert song.get_order_list(0, subsong=1).steps[0].pattern == t_map[(None, 15)]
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
        GoatOrderStep(pattern=0, repeat=18)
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

    # Corrupted subsongs[0] / sub.orders must raise FormatError (never raw AttributeError)
    bad7 = song.copy()
    bad7.subsongs[0] = None  # type: ignore[assignment]
    with pytest.raises(FormatError):
        bad7.to_bytes()

    bad8 = song.copy()
    bad8.subsongs[0].orders = None  # type: ignore[assignment]
    with pytest.raises(FormatError):
        bad8.to_bytes()


def test_goattracker_v061_audit_regressions() -> None:
    # 1. RST FF (loop_offset > len(body) + 1) accepted as valid halt marker
    base = GoatTrackerSong(n_rows=4)
    raw = bytearray(base.to_bytes())
    raw[104] = 0xFF  # loop_offset of subsong 0 ch 0 = 0xFF (RST FF)
    loaded_ff = load_song_from_bytes(bytes(raw))
    assert isinstance(loaded_ff, GoatTrackerSong)
    assert loaded_ff.get_order_list(0).halts is True
    assert loaded_ff.get_duration() == pytest.approx(24 / 50.0)

    # 2. Reusing GoatTrackerSong instance via .load() resets wavetables/samples
    loaded_ff.wavetables = ["stale"]  # type: ignore[list-item]
    loaded_ff.samples = ["stale"]  # type: ignore[list-item]
    loaded_ff.load(io.BytesIO(base.to_bytes()))
    assert loaded_ff.wavetables == [] and loaded_ff.samples == []

    # 3. Asymmetric all-halting channels span full target_end - tick (do not drop trailing ticks)
    s_asym = GoatTrackerSong(n_rows=2, pal=True)
    s_asym.subsong.set_track(0, 1, Track(1))
    s_asym.set_order_list(0, GoatOrderList([GoatOrderStep(0)], loop_step=1))  # 2 rows @ F84 = 8 ticks
    s_asym.set_order_list(1, GoatOrderList([GoatOrderStep(1)], loop_step=1))  # 1 row @ F8A = 10 ticks
    s_asym.set_order_list(2, GoatOrderList([GoatOrderStep(2)], loop_step=1))  # 2 rows @ F84 = 8 ticks
    s_asym.set_effect(0, 0, 0, "F84")
    s_asym.set_effect(0, 0, 1, "F8A")
    s_asym.set_effect(0, 0, 2, "F84")
    assert s_asym.get_duration() == pytest.approx(10 / 50.0)

    # 4. Partial empty order list plays active channels cleanly and never touches phantom pattern 0
    s_emp = GoatTrackerSong(n_rows=4, pal=True)
    s_emp.instruments = [GoatInstrument(name="P0"), GoatInstrument(name="P1")]
    s_emp.set_note(0, 0, 0, "C-4", instrument=0)
    s_emp.set_note(0, 0, 1, "E-4", instrument=1)
    s_emp.set_order_list(0, GoatOrderList(steps=[], loop_step=0))  # ch0 empty -> pattern 0 unreferenced!
    assert s_emp.get_duration() == pytest.approx(24 / 50.0)
    s_all_emp = GoatTrackerSong(n_rows=4, pal=True)
    for ch in range(3):
        s_all_emp.set_order_list(ch, GoatOrderList(steps=[], loop_step=0))
    assert s_all_emp.get_duration() == 0.0
    assert s_emp.get_used_instruments(scope="order") == [1]
    s_emp.clear_channel_notes(0)  # must NOT wipe pattern 0!
    assert s_emp.get_track(0, 0) is not None and s_emp.get_track(0, 0).peek_cell(0).note == "C-4"  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="no order entry"):
        s_emp.set_note(0, 0, 0, "D-4")
    # free_channel must skip empty channel 0
    s_emp.set_effect(0, 0, 1, "101")
    written_ch, _ = s_emp.set_effect(0, 0, 1, "202", if_occupied="free_channel")
    assert written_ch == 2

    # 5. Unequal channel lengths do not duplicate effects/cells or allow editing padded steps
    s_uneq = GoatTrackerSong(n_rows=4, pal=True)
    s_uneq.set_order_list(0, GoatOrderList([GoatOrderStep(0), GoatOrderStep(0), GoatOrderStep(0)], loop_step=0))
    s_uneq.set_order_list(1, GoatOrderList([GoatOrderStep(1)], loop_step=0))
    s_uneq.set_order_list(2, GoatOrderList([GoatOrderStep(2)], loop_step=0))
    s_uneq.set_note(0, 0, 1, "C-4", effect="101")
    ch1_fx = [e for e in s_uneq.iter_effects(order_only=True) if e.channel == 1]
    assert len(ch1_fx) == 1
    s_uneq.transpose(+2, channels=[1], orders=[2])  # ch1 has no step 2 -> no-op
    assert s_uneq.get_cell(0, 0, 1).note == "C-4"
    with pytest.raises(ValueError, match="no order entry"):
        s_uneq.set_note(2, 0, 1, "D-4")

    # 6. remove_unused_instruments() preserves instrument 63 (index 62) initial-tempo override AND reads order_lists
    s_i63 = GoatTrackerSong(n_rows=4, pal=True)
    s_i63.instruments = [GoatInstrument(name=f"I{i}") for i in range(63)]
    s_i63.instruments[62].ad = 4
    s_i63.instruments[62].wave_ptr = 0
    s_i63.set_note(0, 0, 0, "C-4", instrument=5)
    assert s_i63.get_duration() == pytest.approx(16 / 50.0)
    remap_ins = s_i63.remove_unused_instruments()
    assert remap_ins == {5: 0}
    assert len(s_i63.instruments) == 63
    assert s_i63.instruments[0].name == "I5"
    assert s_i63.instruments[62].ad == 4 and s_i63.instruments[62].wave_ptr == 0
    assert s_i63.get_duration() == pytest.approx(16 / 50.0)
    # Reloaded song reflects instrument 63 speed in sub.speeds
    reloaded_i63 = load_song_from_bytes(s_i63.to_bytes())
    assert reloaded_i63.subsong.speeds == [4]

    # 7. Shared GoatOrderList / GoatOrderStep never crashes remove_unused_tracks()
    s_sh = GoatTrackerSong(n_rows=4)
    s_sh.subsong.set_track(0, 5, Track(4))
    shared_ol = GoatOrderList([GoatOrderStep(5)], loop_step=0)
    s_sh.set_order_list(0, shared_ol)
    s_sh.set_order_list(1, shared_ol)
    s_sh.order_lists[0][2] = s_sh.order_lists[0][0]  # even direct manual aliasing!
    t_map = s_sh.remove_unused_tracks()
    assert t_map == {(None, 5): 0}
    assert all(s_sh.get_order_list(ch).steps[0].pattern == 0 for ch in range(3))

    # 8. remove_subsong(idx=...) signature & current_subsong shifting + add_subsong rejects name
    s_sub = GoatTrackerSong(n_rows=4)
    with pytest.raises(ValueError, match="does not support per-subsong names"):
        s_sub.add_subsong("Invalid")
    s_sub.add_subsong()
    s_sub.add_subsong()
    s_sub.select_subsong(1)
    s_sub.remove_subsong(idx=0)
    assert s_sub.current_subsong == 0 and s_sub.n_subsongs == 2

    # 9. Sparse pool gap & resized step-0 pattern round-trip with empty diff()
    s_gap = GoatTrackerSong(n_rows=8)
    s_gap.subsong.set_track(0, 5, Track(4))
    s_gap.set_order_list(0, GoatOrderList([GoatOrderStep(5)], loop_step=0))
    assert s_gap.subsong.n_rows == 4
    s_gap_rt = load_song_from_bytes(s_gap.to_bytes())
    assert s_gap.diff(s_gap_rt) == []


def test_goattracker_v093_wave2_audit_regressions() -> None:
    from pulseroll import Cell, TruncatedDataError

    # 1. Order-list 0xD0 (R0 = 16 extra repeats / 17 plays) decodes, times, and round-trips as 0xD0
    base = GoatTrackerSong(n_rows=4, pal=True)
    raw = bytearray(base.to_bytes())
    # Offset 101 is ch0 order list: replace [2, 0x00, 0xFF, 0x00] with [3, 0xD0, 0x00, 0xFF, 0x00]
    raw[101:105] = bytes([3, 0xD0, 0x00, 0xFF, 0x00])
    s_r0 = load_song_from_bytes(bytes(raw))
    assert isinstance(s_r0, GoatTrackerSong)
    assert s_r0.get_order_list(0).steps[0].repeat == 17
    # 17 plays * 4 rows * 6 ticks / 50 Hz = 8.16s
    assert s_r0.get_duration() == pytest.approx(17 * 4 * 6 / 50.0)
    saved_r0 = s_r0.to_bytes()
    assert saved_r0[101:106] == bytes([3, 0xD0, 0x00, 0xFF, 0x00])
    assert s_r0.diff(load_song_from_bytes(saved_r0)) == []

    # 2. Flexible GT2 order-list streams: trailing transpose, REPEAT-before-TRANSPOSE,
    #    consecutive transposes, and mid-group loop_offset (RST 01)
    def _with_ch0_order(order_bytes: bytes) -> GoatTrackerSong:
        buf = bytearray(GoatTrackerSong(n_rows=4, pal=True).to_bytes())
        buf[101:105] = bytes([len(order_bytes) - 1]) + order_bytes
        loaded = load_song_from_bytes(bytes(buf))
        assert isinstance(loaded, GoatTrackerSong)
        return loaded

    # 2a. Trailing transpose before 0xFF
    s_trail = _with_ch0_order(bytes([0x00, 0xF0, 0xFF, 0x00]))
    assert s_trail.get_order_list(0).trailing_transpose == 0
    assert s_trail.to_bytes()[101:106] == bytes([3, 0x00, 0xF0, 0xFF, 0x00])
    assert s_trail.diff(load_song_from_bytes(s_trail.to_bytes())) == []

    # 2b. REPEAT before TRANSPOSE + mid-group loop_offset landing on transpose (offset 1)
    s_rbt = _with_ch0_order(bytes([0xD1, 0xF5, 0x00, 0xFF, 0x01]))
    ol_rbt = s_rbt.get_order_list(0)
    assert ol_rbt.steps[0] == GoatOrderStep(pattern=0, repeat=2, transpose=5, repeat_before_transpose=True)
    assert ol_rbt.loop_step == 0 and ol_rbt.loop_prefix_skip == 1
    assert s_rbt.to_bytes()[101:107] == bytes([4, 0xD1, 0xF5, 0x00, 0xFF, 0x01])
    assert s_rbt.diff(load_song_from_bytes(s_rbt.to_bytes())) == []

    # 2c. Consecutive transposes (last wins)
    s_consec = _with_ch0_order(bytes([0xF2, 0xF5, 0x00, 0xFF, 0x00]))
    assert s_consec.get_order_list(0).steps[0].transpose == 5
    assert s_consec.diff(load_song_from_bytes(s_consec.to_bytes())) == []

    # 2d. Mid-group loop_offset skipping initial transpose: [0xF5, 0x00, 0xFF, 0x01]
    s_mid = _with_ch0_order(bytes([0xF5, 0x00, 0xFF, 0x01]))
    assert s_mid.get_order_list(0).loop_prefix_skip == 1
    assert s_mid.to_bytes()[101:106] == bytes([3, 0xF5, 0x00, 0xFF, 0x01])
    assert s_mid.diff(load_song_from_bytes(s_mid.to_bytes())) == []

    # 3. song.orders mutations synchronize bidirectionally into order_lists, get_cell, playback, and to_bytes()
    s_ord = GoatTrackerSong(n_rows=4, pal=True)
    s_ord.subsong.set_track(0, 3, Track._from_cells(4, {0: Cell(note="E-4")}))
    s_ord.orders[0, 0] = 3
    s_ord.orders.append_order([3, 1, 2])
    s_ord.orders.set_transpose(0, 0, 5)
    assert s_ord.get_cell(0, 0, 0).note == "E-4"
    assert s_ord.get_order_list(0).steps[0].pattern == 3
    assert s_ord.get_order_list(0).steps[0].transpose == 5
    assert s_ord.get_order_list(0).steps[1].pattern == 3
    assert s_ord.orders.get_transpose(1, 0) == 5  # sticky transpose projected to step 1
    rt_ord = load_song_from_bytes(s_ord.to_bytes())
    assert s_ord.diff(rt_ord) == []

    # 4. Instrument 63 ad == 2 initial-tempo override sets tempo = ad - 1 = 1 (funktempo 6/9 ticks per gplay.c:220-221)
    s_ad2 = GoatTrackerSong(n_rows=4, pal=True)
    s_ad2.instruments = [GoatInstrument() for _ in range(63)]
    s_ad2.instruments[62].ad = 2
    s_ad2.instruments[62].wave_ptr = 0
    rt_ad2 = load_song_from_bytes(s_ad2.to_bytes())
    assert isinstance(rt_ad2, GoatTrackerSong)
    assert rt_ad2.subsong.speeds == [6]
    assert [r.ticks for r in rt_ad2.iter_playback_rows()] == [6, 9, 6, 9]
    assert rt_ad2.get_duration() == pytest.approx(30 / 50.0)

    # 5. Truncated headers raise TruncatedDataError; corrupt 6-ch file surfaces 6-ch error
    with pytest.raises(TruncatedDataError):
        GoatTrackerSong.from_bytes(b"GTS")
    with pytest.raises(TruncatedDataError):
        load_song_from_bytes(b"GTS5" + b"\x00" * 20)
    stereo_raw = bytearray(GoatTrackerSong(n_channels=6, n_rows=4).to_bytes())
    # Corrupt last pattern's 0xFF end sentinel -> 6ch parses all the way to patterns, 3ch fails early
    stereo_raw[-4] = 0xAA
    with pytest.raises(FormatError, match="end sentinel"):
        load_song_from_bytes(bytes(stereo_raw))


