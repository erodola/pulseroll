"""Comprehensive tests for SID Factory II (.sf2) format support (#121)."""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

import pulseroll as pr
from pulseroll import (
    FormatError,
    SF2Instrument,
    SF2OrderList,
    SF2OrderStep,
    SF2Song,
    SF2_MAGIC,
    SF2_SID_6581,
    SF2_SID_8580,
    concatenate_songs,
    detect_format,
    detect_format_from_bytes,
    get_loop_info,
    lint_song,
    load_song,
    load_song_from_bytes,
    optimize_song,
    probe_bytes,
    probe_file,
    split_stems,
)
from pulseroll.formats.sf2.codec import (
    decode_screencode,
    encode_screencode,
    pack_orderlist,
    pack_sequence,
    unpack_orderlist,
    unpack_sequence,
)

FIXTURES = Path(__file__).parent / "fixtures"
SF2_FIXTURES = sorted(FIXTURES.glob("sf2_*.sf2"))


@pytest.mark.parametrize("path", SF2_FIXTURES, ids=lambda p: p.name)
def test_sf2_real_fixtures_byte_exact_roundtrip(path: Path) -> None:
    raw = path.read_bytes()
    p_info = probe_file(path)
    assert p_info.detected_format == "sf2"
    assert p_info.supported is True
    assert p_info.loader == "SF2Song"
    assert detect_format(path) == "sf2"

    song = load_song(path)
    assert isinstance(song, SF2Song)
    out = song.to_bytes()
    assert out == raw, f"Byte-exact roundtrip failed for {path.name}"

    reloaded = SF2Song.from_bytes(out)
    assert song.diff(reloaded) == []
    assert song.get_duration() > 0.0
    assert get_loop_info(song).loops is True


def test_sf2_real_fixture_metadata_and_timing() -> None:
    arp = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")
    assert arp.driver_version == (11, 0, 0)
    assert "Driver 11.00" in arp.driver_name
    assert arp.n_channels == 3
    assert arp.pal is True
    assert arp.sid_model == SF2_SID_8580
    # Tempo table [0x07, 0x7F] -> (7 + 1) = 8 frames/row at 50 Hz; Ch2 seq 2 has 32 rows -> 32*8/50 = 5.12s
    assert arp.get_tempo_groove() == (8,)
    assert arp.get_duration() == pytest.approx(5.12, rel=1e-4)
    # Channel 2 has transpose 0xAC (+12 semitones)
    assert arp.order_lists[0][2].steps[0].transpose == 12
    assert arp.get_table("Wave") is not None
    assert arp.get_table("Pulse") is not None
    assert arp.get_table("Filter") is not None
    assert arp.get_table("Arp") is not None

    barber = SF2Song.from_file(FIXTURES / "sf2_driver12_barber.sf2")
    assert barber.driver_version == (12, 0, 0)
    # Tempo table [0x07, 0x05, 0x7F] -> swing groove (8, 6) frames/row
    assert barber.get_tempo_groove() == (8, 6)
    assert barber.get_duration() == pytest.approx(8.96, rel=1e-4)

    busy = SF2Song.from_file(FIXTURES / "sf2_driver16_busy.sf2")
    assert busy.driver_version == (16, 0, 0)
    assert busy.get_table("Init") is None
    assert busy.get_tempo_groove() == (7,)
    assert len(list(busy.iter_note_events())) == 496

    dual = SF2Song.from_file(FIXTURES / "sf2_driver11_2sid.sf2")
    assert dual.n_channels == 6
    assert dual.driver_version == (11, 5, 0)
    assert dual.auxiliary.has_aux is False


def test_sf2_disambiguates_soundfont2_and_rejects_malformed() -> None:
    # SoundFont 2 file (.sf2 extension, RIFF/sfbk payload) must NOT be misdetected as SID Factory II
    sfbk = b"RIFF\x24\x00\x00\x00sfbkLIST\x10\x00\x00\x00INFOifil\x04\x00\x00\x00\x02\x00\x01\x00"
    res = probe_bytes(sfbk, filename="gm_piano.sf2")
    assert res.detected_format is None
    assert res.supported is False
    with pytest.raises(FormatError, match="SoundFont"):
        SF2Song.from_bytes(sfbk)

    # Truncated SF2 with 0x1337 magic -> detected as damaged sf2, supported=False
    damaged = bytes([0x00, 0x0E, SF2_MAGIC & 0xFF, SF2_MAGIC >> 8, 0x01, 0x20])
    p_dmg = probe_bytes(damaged, filename="broken.sf2")
    assert p_dmg.detected_format == "sf2"
    assert p_dmg.supported is False
    assert p_dmg.errors
    with pytest.raises(FormatError):
        SF2Song.from_bytes(damaged)

    # PRG overflowing 64 KiB address space
    overflow = bytes([0xF0, 0xFF, SF2_MAGIC & 0xFF, SF2_MAGIC >> 8]) + b"\x00" * 32
    with pytest.raises(FormatError, match="64 KiB"):
        SF2Song.from_bytes(overflow)

    # Missing orderlist / sequence terminators
    with pytest.raises(FormatError):
        unpack_orderlist(b"\xa0\x00\x01")
    with pytest.raises(FormatError):
        unpack_sequence(b"\x80\x30\x32")
    with pytest.raises(FormatError):
        unpack_sequence(b"\x80\x75\x7f")


def test_sf2_screencode_and_pack_unpack_roundtrip() -> None:
    text = "Driver 11.05 - The Standard"
    assert decode_screencode(encode_screencode(text)) == text

    # Orderlist with transpose changes and loop target
    ol = SF2OrderList(
        steps=[SF2OrderStep(0, 0), SF2OrderStep(1, 12), SF2OrderStep(2, -5), SF2OrderStep(1, -5)],
        loop_step=1,
    )
    packed_ol = pack_orderlist(ol)
    assert unpack_orderlist(packed_ol) == ol

    # Halting orderlist (0xFE)
    ol_halt = SF2OrderList(steps=[SF2OrderStep(0, 0), SF2OrderStep(1, 0)], loop_step=None)
    assert unpack_orderlist(pack_orderlist(ol_halt)) == ol_halt

    # Sequence with notes, gate-off, keyon, instrument, command, and tie note (L00)
    tr = pr.Track(12)
    tr.set_note(0, "C-4", instrument=1, effect="C03")
    tr.set_note(2, "E-4", effect="L00")
    tr.set_note(4, "off")
    tr.set_note(6, "keyon", effect="C01")
    tr.set_note(8, "G-4", effects=["C02", "L00"])
    unpacked = unpack_sequence(pack_sequence(tr))
    assert unpacked == tr


def test_sf2_from_scratch_editing_multisubsong_and_driver11_tempo_cmd() -> None:
    song = SF2Song(n_channels=3, n_rows=16, pal=True, sid_model=SF2_SID_6581, tempo_ticks=6)
    song.instruments[0].name = "Lead PWM"
    song.instruments[0].ad = 0x19
    song.instruments[0].sr = 0xB4
    song.set_note(0, 0, 0, "C-4", instrument=0)
    song.set_note(0, 4, 0, "E-4", effect="L00")
    song.set_note(0, 8, 0, "off")

    # Add Driver 11.02+ mid-song tempo switch (Td -- XX) switching to 10 ticks/row at row 8
    tempo_tbl = song.get_table("Tempo")
    cmd_tbl = song.get_table("Commands")
    assert tempo_tbl is not None and cmd_tbl is not None
    tempo_tbl.set_row(2, [9])     # 9 + 1 = 10 ticks/row
    tempo_tbl.set_row(3, [0x7F])  # loop back to 2
    cmd_tbl.set_row(0, [0x0D, 0x00, 2])
    cmd_tbl.set_text(0, "Slow tempo")
    song.set_effect(0, 8, 1, "C00")

    # Rows 0..7 at 6 ticks (48) + rows 8..15 at 10 ticks (80) = 128 ticks / 50 Hz = 2.56s
    assert song.get_duration() == pytest.approx(128 / 50.0, rel=1e-4)

    # Halting song (0xFE)
    for ol in song.order_lists[0]:
        ol.loop_step = None
    assert get_loop_info(song).loops is False

    # Add a second subsong and verify multi-subsong round-trip
    s1_idx = song.add_subsong(name="Boss Theme")
    assert s1_idx == 1
    song.set_note(0, 0, 0, "A-3", instrument=0, subsong=1)

    # NTSC & 2x multispeed
    song.pal = False
    song.speed_multiplier = 2
    assert song.subsongs[0].tick_hz == pytest.approx(120.0)

    raw = song.to_bytes()
    reloaded = SF2Song.from_bytes(raw)
    assert reloaded.n_subsongs == 2
    assert reloaded.subsongs[1].name == "Boss Theme"
    assert reloaded.pal is False
    assert reloaded.sid_model == SF2_SID_6581
    assert reloaded.instruments[0].name == "Lead PWM"
    assert reloaded.instruments[0].ad == 0x19
    assert reloaded.get_table("Commands") is not None
    assert reloaded.get_table("Commands").get_text(0) == "Slow tempo"

    # Transparent gzip container loading
    gz_bytes = gzip.compress(raw)
    assert detect_format_from_bytes(gz_bytes, filename="tune.sf2.gz") == "sf2"
    gz_song = load_song_from_bytes(gz_bytes, filename="tune.sf2.gz")
    assert isinstance(gz_song, SF2Song)


def test_sf2_lint_midi_html_json_optimize_stems_concat() -> None:
    arp = SF2Song.from_file(FIXTURES / "sf2_driver11_arpeggio.sf2")

    # MIDI, JSON, HTML
    midi = arp.to_midi()
    assert midi.startswith(b"MThd") and len(midi) > 200
    js = arp.to_json()
    assert '"sf2"' in js
    html_doc = arp.to_html()
    assert "SID Factory II" in html_doc

    # Lint: sid_hardware detects multi-SID (SID001), PAL B-7 overflow (SID002), noise lockup (SID003)
    dual = SF2Song.from_file(FIXTURES / "sf2_driver11_2sid.sf2")
    rep_dual = lint_song(dual, target="sid_hardware")
    assert any(d.code == "SID001" for d in rep_dual.diagnostics)

    bad = SF2Song(n_rows=8, pal=True)
    bad.set_note(0, 0, 0, "B-7", instrument=0)
    wave_tbl = bad.get_table("Wave")
    assert wave_tbl is not None
    wave_tbl.set_row(0, [0x91, 0x00])  # Noise + Triangle lockup
    rep_bad = lint_song(bad, target=["general", "sid_hardware"])
    codes = {d.code for d in rep_bad.diagnostics}
    assert "SID002" in codes
    assert "SID003" in codes

    # Optimize: deduplicates identical sequences & prunes unused sequences/instruments
    dup = SF2Song(n_rows=8)
    dup.instruments[1] = SF2Instrument(raw_bytes=[0x12, 0x34, 0x80, 0, 0, 0], name="Unused")
    dup.set_note(0, 0, 0, "C-4", instrument=0)
    # Channel 1 and 2 point to identical empty sequences 1 and 2
    opt, compact_rep = optimize_song(dup)
    assert compact_rep.tracks_deduplicated >= 1
    assert compact_rep.instruments_removed >= 1
    assert compact_rep.bytes_after <= compact_rep.bytes_before
    assert opt.diff(SF2Song.from_bytes(opt.to_bytes())) == []

    # Stems: per-channel on 1SID and per-chip on 2SID
    stems = split_stems(arp, prune_unused=True)
    assert list(stems.keys()) == ["SID 1", "SID 2", "SID 3"]
    for st in stems.values():
        assert st.get_duration() == pytest.approx(arp.get_duration(), rel=1e-4)
        assert st.diff(SF2Song.from_bytes(st.to_bytes())) == []

    stems_chip = split_stems(dual, by="chip")
    assert list(stems_chip.keys()) == ["MOS 8580 #1", "MOS 8580 #2"]

    # Concat: same tempo + different tempo (Driver 11.05 Td switch) + driver mismatch guard
    a = SF2Song(n_rows=16, tempo_ticks=6)
    a.set_note(0, 0, 0, "C-4", instrument=0)
    b = SF2Song(n_rows=16, tempo_ticks=10)
    b.set_note(0, 0, 0, "E-4", instrument=0)
    ab = concatenate_songs([a, b], preserve_tempo=True, gap_orders=1)
    expected_gap = 16 * 6 / 50.0
    assert ab.get_duration() == pytest.approx(a.get_duration() + expected_gap + b.get_duration(), rel=1e-4)
    assert ab.diff(SF2Song.from_bytes(ab.to_bytes())) == []

    barber = SF2Song.from_file(FIXTURES / "sf2_driver12_barber.sf2")
    with pytest.raises(ValueError, match="driver family"):
        concatenate_songs([arp, barber])
