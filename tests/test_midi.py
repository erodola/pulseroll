"""Tests for Standard MIDI File (SMF Type 1) export (Song.to_midi / Song.save_midi, #86)."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from pathlib import Path

import pytest

from pulseroll import (
    BTM_SONG_FM3_EXPANDED,
    DMF_SYSTEM_GENESIS,
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    DMFSong,
    Effect,
    FTMSong,
    FurnaceChip,
    FurnaceSong,
    GoatTrackerSong,
    HVLSong,
    NoteEvent,
    RADSong,
    Song,
    VT2Song,
    load_song,
    probe_file,
    save_song_midi,
    song_to_midi,
)
from pulseroll.midi import _encode_events_to_smf, _encode_vlq

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Independent pure-Python SMF Type 1 parser for strict format verification
# ---------------------------------------------------------------------------


@dataclass
class _ParsedMidiEvent:
    tick: int
    kind: str
    channel: int | None
    data: tuple[int, ...] | bytes


@dataclass
class _ParsedMidiTrack:
    name: str | None
    events: list[_ParsedMidiEvent]
    end_tick: int


@dataclass
class _ParsedSmf:
    format_type: int
    n_tracks: int
    ticks_per_beat: int
    tracks: list[_ParsedMidiTrack]


def _read_vlq(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    for _ in range(4):
        assert pos < len(buf), "Truncated VLQ"
        b = buf[pos]
        pos += 1
        val = (val << 7) | (b & 0x7F)
        if not (b & 0x80):
            return val, pos
    raise AssertionError("VLQ exceeded 4 bytes")


def _parse_smf(data: bytes) -> _ParsedSmf:
    assert len(data) >= 14, "SMF too short"
    assert data[:4] == b"MThd"
    hdr_len, fmt, n_tracks, division = struct.unpack(">IHHH", data[4:14])
    assert hdr_len == 6
    assert (division & 0x8000) == 0, "Expected positive PPQ division"
    pos = 14
    tracks: list[_ParsedMidiTrack] = []
    for _ in range(n_tracks):
        assert data[pos : pos + 4] == b"MTrk", f"Expected MTrk at {pos}"
        trk_len = struct.unpack(">I", data[pos + 4 : pos + 8])[0]
        pos += 8
        end = pos + trk_len
        assert end <= len(data), "Truncated MTrk chunk"
        tick = 0
        events: list[_ParsedMidiEvent] = []
        name: str | None = None
        saw_eot = False
        while pos < end:
            delta, pos = _read_vlq(data, pos)
            assert delta >= 0
            tick += delta
            assert pos < end
            status = data[pos]
            pos += 1
            if status == 0xFF:
                meta_type = data[pos]
                pos += 1
                meta_len, pos = _read_vlq(data, pos)
                payload = data[pos : pos + meta_len]
                pos += meta_len
                if meta_type == 0x03:
                    name = payload.decode("utf-8")
                    events.append(_ParsedMidiEvent(tick, "track_name", None, payload))
                elif meta_type == 0x51:
                    assert meta_len == 3
                    us = (payload[0] << 16) | (payload[1] << 8) | payload[2]
                    events.append(_ParsedMidiEvent(tick, "tempo", None, (us,)))
                elif meta_type == 0x58:
                    events.append(_ParsedMidiEvent(tick, "time_sig", None, payload))
                elif meta_type == 0x2F:
                    assert meta_len == 0
                    saw_eot = True
                    events.append(_ParsedMidiEvent(tick, "eot", None, b""))
                else:
                    events.append(_ParsedMidiEvent(tick, f"meta_{meta_type:02x}", None, payload))
            else:
                high = status & 0xF0
                ch = status & 0x0F
                if high in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
                    d1, d2 = data[pos], data[pos + 1]
                    pos += 2
                    kind = {
                        0x80: "note_off",
                        0x90: "note_on",
                        0xA0: "poly_at",
                        0xB0: "cc",
                        0xE0: "pitch_bend",
                    }[high]
                    events.append(_ParsedMidiEvent(tick, kind, ch, (d1, d2)))
                elif high in (0xC0, 0xD0):
                    d1 = data[pos]
                    pos += 1
                    kind = "program" if high == 0xC0 else "chan_at"
                    events.append(_ParsedMidiEvent(tick, kind, ch, (d1,)))
                else:
                    raise AssertionError(f"Unexpected status byte 0x{status:02X}")
        assert pos == end, "Did not consume full MTrk chunk"
        assert saw_eot, "Track missing End-of-Track meta-event"
        tracks.append(_ParsedMidiTrack(name=name, events=events, end_tick=tick))
    assert pos == len(data), "Trailing bytes after final MTrk"
    return _ParsedSmf(format_type=fmt, n_tracks=n_tracks, ticks_per_beat=division, tracks=tracks)


def _assert_valid_note_pairing(smf: _ParsedSmf, *, allow_ch9: bool = False) -> tuple[int, float]:
    """Verify strict Note-On/Note-Off pairing, no channel-9 hijack, and return (n_notes, max_seconds)."""
    assert smf.format_type == 1
    assert smf.n_tracks == len(smf.tracks) >= 1
    tempo_events = [e for e in smf.tracks[0].events if e.kind == "tempo"]
    assert len(tempo_events) >= 1
    tempo_segs: list[tuple[int, float]] = []
    for te in tempo_events:
        assert isinstance(te.data, tuple)
        tempo_segs.append((te.tick, (smf.ticks_per_beat * 1_000_000.0) / te.data[0]))

    def _tick_to_sec(target_tick: int) -> float:
        sec = 0.0
        for idx_t, (t_start, tps) in enumerate(tempo_segs):
            t_next = tempo_segs[idx_t + 1][0] if idx_t + 1 < len(tempo_segs) else target_tick
            if target_tick <= t_start:
                break
            seg_end = min(target_tick, t_next)
            if seg_end > t_start:
                sec += (seg_end - t_start) / tps
        return sec

    total_notes = 0
    max_tick = 0
    for trk in smf.tracks[1:]:
        assert trk.name is not None and len(trk.name) > 0
        active: dict[tuple[int, int], int] = {}
        for ev in trk.events:
            if ev.channel is not None and not allow_ch9:
                assert ev.channel != 9, "Melodic chip channel should skip GM percussion channel 9"
            if ev.kind == "note_on":
                assert isinstance(ev.data, tuple) and ev.channel is not None
                pitch, vel = ev.data
                assert 0 <= pitch <= 127
                assert 1 <= vel <= 127
                key = (ev.channel, pitch)
                assert key not in active, f"Overlapping Note-On for {key} at tick {ev.tick}"
                active[key] = ev.tick
                total_notes += 1
            elif ev.kind == "note_off":
                assert isinstance(ev.data, tuple) and ev.channel is not None
                pitch, _vel = ev.data
                key = (ev.channel, pitch)
                assert key in active, f"Unmatched Note-Off for {key} at tick {ev.tick}"
                on_tick = active.pop(key)
                assert ev.tick > on_tick, f"Non-positive note duration ({on_tick} -> {ev.tick})"
                if ev.tick > max_tick:
                    max_tick = ev.tick
        assert not active, f"Unclosed Note-On left at end of track: {active}"
    return total_notes, _tick_to_sec(max_tick)


def _make_all_10_songs() -> list[tuple[str, Song]]:
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=8, title="Fur MIDI")
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    fur.set_note(0, 4, 0, "off")

    ftm = FTMSong(n_rows=8, title="FTM MIDI")
    ftm.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    ftm.set_note(0, 4, 0, "cut")

    ahx = AHXSong(n_rows=8, title="AHX MIDI")
    ahx.subsong.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-4", instrument=0)

    hvl = HVLSong(n_channels=4, n_rows=8, title="HVL MIDI")
    hvl.subsong.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "C-4", instrument=0)

    dmf = DMFSong(n_rows=8, title="DMF MIDI")
    dmf.set_note(0, 0, 0, "C-4", instrument=0, volume=127)
    dmf.set_note(0, 4, 0, "off")

    vt2 = VT2Song(n_rows=8, title="VT2 MIDI")
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    vt2.set_note(0, 4, 0, "off")

    gt = GoatTrackerSong(n_rows=8)
    gt.title = "GT MIDI"
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt.set_note(0, 4, 0, "off")

    btm = BambooTrackerSong(n_rows=8, title="BTM MIDI")
    btm.set_note(0, 0, 0, "C-4", instrument=0, volume=0)
    btm.set_note(0, 4, 0, "off")

    rad = RADSong()
    rad.title = "RAD MIDI"
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    rad.set_note(0, 4, 0, "off")

    a2m = A2MSong()
    a2m.title = "A2M MIDI"
    a2m.set_note(0, 0, 0, "C-4", instrument=0)
    a2m.set_note(0, 4, 0, "off")

    return [
        ("fur", fur),
        ("ftm", ftm),
        ("ahx", ahx),
        ("hvl", hvl),
        ("dmf", dmf),
        ("vt2", vt2),
        ("gt2", gt),
        ("btm", btm),
        ("rad", rad),
        ("a2m", a2m),
    ]


def _all_real_fixtures() -> list[Path]:
    paths: list[Path] = []
    for p in sorted(FIXTURES_DIR.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        res = probe_file(p)
        if res.supported and not res.errors:
            paths.append(p)
    return paths


def test_all_10_formats_to_midi() -> None:
    for label, song in _make_all_10_songs():
        raw = song.to_midi()
        smf = _parse_smf(raw)
        n_notes, end_sec = _assert_valid_note_pairing(smf)
        assert n_notes >= 1, label
        expected_events = [e for e in song.iter_note_events() if e.midi_note is not None and e.duration_seconds > 0]
        assert n_notes == len(expected_events), label
        expected_end = max(e.end_seconds for e in expected_events)
        assert abs(end_sec - expected_end) < 0.01, label


def test_midi_program_change_volume_cc_and_velocity_fallback() -> None:
    song = FTMSong(n_rows=8, title="CC Test")
    song.set_note(0, 0, 0, "C-4", instrument=3, volume=15)
    song.set_note(0, 2, 0, "E-4", instrument=5, volume=8)
    song.set_note(0, 4, 0, "G-4", instrument=5, volume=0)
    song.set_note(0, 6, 0, "cut")

    smf_cc = _parse_smf(song.to_midi(include_volume_cc=True, include_program_changes=True, velocity=96))
    _assert_valid_note_pairing(smf_cc)
    trk = smf_cc.tracks[1]
    progs = [e.data[0] for e in trk.events if e.kind == "program" and isinstance(e.data, tuple)]
    assert progs == [3, 5]
    cc7 = [e.data[1] for e in trk.events if e.kind == "cc" and isinstance(e.data, tuple) and e.data[0] == 7]
    assert cc7 == [127, 68, 0]
    vels = [e.data[1] for e in trk.events if e.kind == "note_on" and isinstance(e.data, tuple)]
    assert vels == [96, 96, 96]

    smf_vel = _parse_smf(song.to_midi(include_volume_cc=False, include_program_changes=False))
    _assert_valid_note_pairing(smf_vel)
    trk_v = smf_vel.tracks[1]
    assert not any(e.kind == "program" for e in trk_v.events)
    assert not any(e.kind == "cc" for e in trk_v.events)
    vels_v = [e.data[1] for e in trk_v.events if e.kind == "note_on" and isinstance(e.data, tuple)]
    # Volume 0 clamps to Note-On velocity 1 (since vel=0 means Note-Off in MIDI)
    assert vels_v == [127, 68, 1]


def test_btm_fm_attenuation_volume_normalization() -> None:
    btm = BambooTrackerSong(n_rows=4)
    # Channel 0 is FM (0x00 = loudest -> MIDI 127, 0x40 = half -> MIDI 63)
    btm.set_note(0, 0, 0, "C-4", instrument=0, volume=0)
    btm.set_note(0, 2, 0, "D-4", instrument=0, volume=64)
    # Channel 6 is SSG (15 = loudest -> MIDI 127)
    btm.set_note(0, 0, 6, "G-4", instrument=1, volume=15)

    smf = _parse_smf(btm.to_midi())
    _assert_valid_note_pairing(smf)
    fm_cc = [e.data[1] for e in smf.tracks[1].events if e.kind == "cc" and isinstance(e.data, tuple)]
    ssg_cc = [e.data[1] for e in smf.tracks[2].events if e.kind == "cc" and isinstance(e.data, tuple)]
    assert fm_cc == [127, 63]
    assert ssg_cc == [127]


def test_midi_pitch_bend_fine_pitch() -> None:
    # FTM Pxx is persistent across subsequent notes until explicitly changed/reset with P80
    ftm = FTMSong(n_rows=8)
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("P", 0xC0)])  # +64 -> +0.5 semitone
    ftm.set_note(0, 2, 0, "D-4", instrument=0)  # detune persists (no reset emitted)
    ftm.set_cell(0, 4, 0, note="E-4", instrument=0, effects=[Effect("P", 0x80)])  # explicit center reset
    ftm.set_note(0, 6, 0, "cut")

    smf = _parse_smf(ftm.to_midi(include_pitch_bend=True))
    _assert_valid_note_pairing(smf)
    bends = [
        (e.tick, (e.data[1] << 7) | e.data[0])
        for e in smf.tracks[1].events
        if e.kind == "pitch_bend" and isinstance(e.data, tuple)
    ]
    assert len(bends) == 2
    assert bends[0][1] == 8192 + 2048
    assert bends[1][1] == 8192
    # Reset happens at row 4, NOT at row 2!
    note_ticks = [e.tick for e in smf.tracks[1].events if e.kind == "note_on"]
    assert bends[1][0] == note_ticks[2]

    # Format-aware pitch bend: A2M Pxx, RAD Pxx, VT2 E5xx must NOT emit pitch bend;
    # BTM 0Pxx DOES emit pitch bend while unknown BTM E5xx does NOT; Furnace/DMF E5xx DO emit.
    a2m = A2MSong()
    a2m.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("P", 0x12)])
    assert not any(e.kind == "pitch_bend" for e in _parse_smf(a2m.to_midi(include_pitch_bend=True)).tracks[1].events)

    rad = RADSong()
    rad.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("P", 0x50)])
    assert not any(e.kind == "pitch_bend" for e in _parse_smf(rad.to_midi(include_pitch_bend=True)).tracks[1].events)

    vt2 = VT2Song(n_rows=4)
    vt2.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("E5", 0x00)])
    assert not any(e.kind == "pitch_bend" for e in _parse_smf(vt2.to_midi(include_pitch_bend=True)).tracks[1].events)

    btm = BambooTrackerSong(n_rows=6)
    btm.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("0P", 0x40)])
    btm.set_cell(0, 2, 0, note="D-4", instrument=0, effects=[Effect("E5", 0xC0)])
    btm_bends = [
        (e.data[1] << 7) | e.data[0]
        for e in _parse_smf(btm.to_midi(include_pitch_bend=True)).tracks[1].events
        if e.kind == "pitch_bend" and isinstance(e.data, tuple)
    ]
    assert btm_bends == [8192 - 2048]

    fur = FurnaceSong(chips=[FurnaceChip(0x83, 6)], n_rows=4)
    fur.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("E5", 0xC0)])
    fur_bends = [
        (e.data[1] << 7) | e.data[0]
        for e in _parse_smf(fur.to_midi(include_pitch_bend=True)).tracks[1].events
        if e.kind == "pitch_bend" and isinstance(e.data, tuple)
    ]
    assert fur_bends == [8192 + 2048]


def test_v131_midi_fm_volume_ceilings_vlq_multiport_overlap_and_vt2_save(tmp_path: Path) -> None:
    # 1. Furnace & DMF FM volume ceilings preserve relative FM dynamics
    dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    dmf.set_note(0, 0, 0, "C-4", instrument=0, volume=15)   # FM ch0: 15/127 -> CC7=15
    dmf.set_note(0, 0, 1, "C-4", instrument=0, volume=127)  # FM ch1: 127/127 -> CC7=127
    dmf.set_note(0, 0, 6, "C-4", instrument=0, volume=15)   # PSG ch6: 15/15 -> CC7=127
    dmf_smf = _parse_smf(dmf.to_midi())
    _assert_valid_note_pairing(dmf_smf)
    dmf_cc0 = [e.data[1] for e in dmf_smf.tracks[1].events if e.kind == "cc" and isinstance(e.data, tuple)]
    dmf_cc1 = [e.data[1] for e in dmf_smf.tracks[2].events if e.kind == "cc" and isinstance(e.data, tuple)]
    dmf_cc6 = [e.data[1] for e in dmf_smf.tracks[3].events if e.kind == "cc" and isinstance(e.data, tuple)]
    assert dmf_cc0 == [15]
    assert dmf_cc1 == [127]
    assert dmf_cc6 == [127]

    fur = FurnaceSong(chips=[FurnaceChip(0x83, 6)], n_rows=4)
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=12)
    fur_smf = _parse_smf(fur.to_midi())
    fur_cc0 = [e.data[1] for e in fur_smf.tracks[1].events if e.kind == "cc" and isinstance(e.data, tuple)]
    assert fur_cc0 == [12]

    # 2. BambooTracker Rhythm (0..31), ADPCM (0..255), and FM3-expanded (n_fm=9)
    btm_exp = BambooTrackerSong(n_rows=4, song_type=BTM_SONG_FM3_EXPANDED)
    btm_exp.set_note(0, 0, 8, "C-4", instrument=0, volume=0)     # 9th FM op -> attenuation 0 -> 127
    btm_exp.set_note(0, 0, 12, "C-4", instrument=0, volume=31)   # Rhythm ch -> 31/31 -> 127
    btm_exp.set_note(0, 0, 18, "C-4", instrument=0, volume=128)  # ADPCM ch -> 128/255 -> 64
    btm_smf = _parse_smf(btm_exp.to_midi())
    assert [e.data[1] for e in btm_smf.tracks[1].events if e.kind == "cc" and isinstance(e.data, tuple)] == [127]
    assert [e.data[1] for e in btm_smf.tracks[2].events if e.kind == "cc" and isinstance(e.data, tuple)] == [127]
    assert [e.data[1] for e in btm_smf.tracks[3].events if e.kind == "cc" and isinstance(e.data, tuple)] == [64]

    # 3. SMF 1.0 4-byte VLQ limit enforcement
    assert _encode_vlq(0x0FFFFFFF) == b"\xFF\xFF\xFF\x7F"
    with pytest.raises(ValueError, match="VLQ"):
        _encode_vlq(0x10000000)
    with pytest.raises(ValueError, match="VLQ"):
        _encode_vlq(-1)
    ftm_vlq = FTMSong(n_rows=8)
    ftm_vlq.set_note(0, 0, 0, "C-4", instrument=0)
    with pytest.raises(ValueError, match="VLQ"):
        ftm_vlq.to_midi(ticks_per_beat=480, bpm=60_000_000.0)

    # 4. Multi-port MIDI Port meta-events (FF 21 01 <port>) on >15 channels
    a2m_18 = A2MSong()
    for ch in range(18):
        a2m_18.set_note(0, 0, ch, "C-4", instrument=0)
    smf_18 = _parse_smf(a2m_18.to_midi())
    _assert_valid_note_pairing(smf_18)
    assert smf_18.n_tracks == 19
    port_events_t1 = [e for e in smf_18.tracks[1].events if e.kind == "meta_21"]
    port_events_t16 = [e for e in smf_18.tracks[16].events if e.kind == "meta_21"]
    assert port_events_t1 and port_events_t1[0].data == b"\x00"
    assert port_events_t16 and port_events_t16[0].data == b"\x01"

    # 5. Same-pitch overlap trimming, zero-tick predecessor suppression, and out-of-range midi_note skip
    song = FTMSong(n_rows=4)
    synthetic = [
        # Superseded zero-tick predecessor at exact same tick as next note
        NoteEvent(0.0, 0.0001, 0, 0, 0, "C-4", 60, 0, 15),
        NoteEvent(0.0, 0.5, 0, 0, 0, "C-4", 60, 0, 15),
        # Overlapping note trimmed cleanly when next starts earlier than previous end
        NoteEvent(0.25, 0.5, 0, 1, 0, "C-4", 60, 0, 15),
        # Out-of-range MIDI pitch skipped cleanly
        NoteEvent(0.1, 0.2, 0, 2, 0, "C-9", 128, 0, 15),
    ]
    raw_syn = _encode_events_to_smf(
        song,
        0,
        synthetic,
        ticks_per_beat=480,
        bpm=120.0,
        velocity=100,
        include_volume_cc=True,
        include_program_changes=True,
        include_pitch_bend=False,
        include_empty_channels=False,
        total_channels=1,
        channel_chips={0: "2A03"},
    )
    smf_syn = _parse_smf(raw_syn)
    n_syn, _ = _assert_valid_note_pairing(smf_syn)
    assert n_syn == 2

    # 6. VT2Song.save_midi() (file & stream, both include_second_chip modes)
    c1 = VT2Song(n_rows=4, title="SaveTS")
    c1.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    c2 = VT2Song(n_rows=4, title="SaveTS2")
    c2.set_note(0, 0, 0, "E-4", instrument=0, volume=15)
    c1.second_chip = c2
    out_mid = tmp_path / "ts.mid"
    c1.save_midi(out_mid, include_second_chip=True)
    assert out_mid.read_bytes() == c1.to_midi(include_second_chip=True)
    buf = io.BytesIO()
    c1.save_midi(buf, include_second_chip=False)
    assert buf.getvalue() == c1.to_midi(include_second_chip=False)


def test_midi_empty_song_and_include_empty_channels() -> None:
    song = FTMSong(n_rows=4)
    smf_compact = _parse_smf(song.to_midi(include_empty_channels=False))
    assert smf_compact.n_tracks == 1
    _assert_valid_note_pairing(smf_compact)

    smf_full = _parse_smf(song.to_midi(include_empty_channels=True))
    assert smf_full.n_tracks == 1 + song.n_channels
    _assert_valid_note_pairing(smf_full)


def test_midi_max_loops_max_seconds_and_vt2_turbosound() -> None:
    chip1 = VT2Song(n_rows=4, title="TS1")
    chip1.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    chip2 = VT2Song(n_rows=4, title="TS2")
    chip2.set_note(0, 0, 0, "G-4", instrument=0, volume=15)
    chip1.second_chip = chip2

    smf_both = _parse_smf(chip1.to_midi(include_second_chip=True, max_loops=2))
    n_both, _ = _assert_valid_note_pairing(smf_both)
    assert smf_both.n_tracks == 3  # conductor + ch0 + ch3
    assert "AY-3-8910 #1" in (smf_both.tracks[1].name or "")
    assert "AY-3-8910 #2" in (smf_both.tracks[2].name or "")
    assert n_both == 4

    smf_one = _parse_smf(chip1.to_midi(include_second_chip=False, max_loops=1))
    n_one, _ = _assert_valid_note_pairing(smf_one)
    assert smf_one.n_tracks == 2
    assert n_one == 1

    smf_cap = _parse_smf(chip1.to_midi(max_seconds=0.1))
    _, end_sec = _assert_valid_note_pairing(smf_cap)
    assert end_sec <= 0.11


def test_save_midi_file_and_stream(tmp_path: Path) -> None:
    song = FTMSong(n_rows=4, title="Save Test")
    song.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    expected = song.to_midi()

    out_path = tmp_path / "song.mid"
    song.save_midi(out_path)
    assert out_path.read_bytes() == expected

    buf = io.BytesIO()
    save_song_midi(song, buf)
    assert buf.getvalue() == expected


def test_midi_validation_errors() -> None:
    song = FTMSong(n_rows=4)
    with pytest.raises(TypeError):
        song_to_midi("bad")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        song.to_midi(ticks_per_beat=0)
    with pytest.raises(ValueError):
        song.to_midi(ticks_per_beat=40000)
    with pytest.raises(ValueError):
        song.to_midi(bpm=0.0)
    with pytest.raises(ValueError):
        song.to_midi(velocity=0)
    with pytest.raises(ValueError):
        song.to_midi(velocity=128)
    with pytest.raises(TypeError):
        song.to_midi(include_volume_cc=1)  # type: ignore[arg-type]


@pytest.mark.parametrize("fixture_path", _all_real_fixtures(), ids=lambda p: p.name)
def test_all_real_fixtures_to_midi(fixture_path: Path) -> None:
    song = load_song(fixture_path)
    raw = song.to_midi(max_seconds=15.0)
    smf = _parse_smf(raw)
    n_notes, end_sec = _assert_valid_note_pairing(smf)
    expected_events = [
        e for e in song.iter_note_events(max_seconds=15.0) if e.midi_note is not None and e.duration_seconds > 0.0
    ]
    if expected_events:
        assert n_notes >= 1
        assert n_notes <= len(expected_events)
        expected_end = max(e.end_seconds for e in expected_events)
        assert abs(end_sec - expected_end) < 0.02


# ---------------------------------------------------------------------------
# Regressions folded from v1.6.4 (#220) + #224 GM percussion & Ch 10 overlap
# ---------------------------------------------------------------------------


from pulseroll import (  # noqa: E402
    ArkosInstrument,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
)


# regression #220
def test_220_midi_trailing_silence_noise_digidrums_and_gm_percussion() -> None:
    # 1. Trailing silence preserved in Track 0 EOT (even on silent/short-note songs)
    rad = RADSong()
    rad.set_effect(0, 3, 0, Effect("D", 0))  # 4 rows @ 6 ticks / 50 Hz = 0.48s, NO notes!
    dur_rad = rad.get_duration()
    smf_rad = _parse_smf(rad.to_midi(bpm=120.0, ticks_per_beat=480))
    # Track 0 EOT tick corresponds to dur_rad (0.48s @ 120 BPM * 480 PPQ = 461 ticks)
    assert smf_rad.tracks[0].end_tick == pytest.approx(round(dur_rad * 960.0), abs=1)

    ftm_tail = FTMSong(n_rows=16, speed=6, tempo=150)
    ftm_tail.set_note(0, 0, 0, "C-4")
    ftm_tail.set_note(0, 2, 0, "cut")  # ends at row 2, trailing silence rows 2..15!
    dur_ftm = ftm_tail.get_duration()
    smf_tail = _parse_smf(ftm_tail.to_midi(bpm=120.0, ticks_per_beat=480))
    assert smf_tail.tracks[0].end_tick == pytest.approx(round(dur_ftm * 960.0), abs=1)
    assert smf_tail.tracks[0].end_tick > smf_tail.tracks[1].end_tick

    # 2. FTM 2A03 Noise notes ('0-#'..'F-#') are preserved in iter_note_events() & to_midi()
    ftm_n = FTMSong(n_rows=8)
    ftm_n.set_note(0, 0, 0, "C-4")
    ftm_n.set_note(0, 0, 3, "0-#")
    ftm_n.set_note(0, 2, 3, "F-#")
    noise_evs = [e for e in ftm_n.iter_note_events() if e.channel == 3]
    assert [(e.note, e.midi_note) for e in noise_evs] == [("0-#", 36), ("F-#", 51)]

    # gm_percussion=True routes Noise track to GM Channel 10 (0-based 9); default False skips ch 9
    smf_def = _parse_smf(ftm_n.to_midi(gm_percussion=False))
    _assert_valid_note_pairing(smf_def)
    assert all(e.channel != 9 for t in smf_def.tracks[1:] for e in t.events if e.channel is not None)

    smf_gm = _parse_smf(ftm_n.to_midi(gm_percussion=True))
    noise_trk = smf_gm.tracks[2]
    assert any(e.kind == "note_on" and e.channel == 9 for e in noise_trk.events)
    assert not any(e.kind == "program" for e in noise_trk.events)

    # BTM Rhythm channels route to GM ch 9 when gm_percussion=True
    btm = BambooTrackerSong(n_rows=4)
    btm.set_note(0, 0, 0, "C-4")
    btm.set_note(0, 0, 9, "C-4")  # Rhythm BD channel
    smf_btm = _parse_smf(btm.to_midi(gm_percussion=True))
    assert any(e.kind == "note_on" and e.channel == 9 for e in smf_btm.tracks[2].events)

    # 3. Arkos event_tracks digidrums emitted in iter_note_events() & to_midi()
    aks = ArkosSong(n_rows=8)
    aks.instruments.append(
        ArkosInstrument(name="Kick", instrument_type="sample", sample=ArkosSampleData(pcm_u8=b"\x80" * 32))
    )
    aks.subsongs[0].event_tracks[0] = ArkosSpecialTrack(index=0, cells={0: 1, 4: 1})
    aks.set_note(0, 0, 0, "C-5", instrument=1)
    digi_evs = [e for e in aks.iter_note_events() if e.chip == "Digidrum"]
    assert len(digi_evs) == 2
    assert all(e.midi_note == 72 and e.instrument == 1 and e.channel == 3 for e in digi_evs)
    smf_aks = _parse_smf(aks.to_midi(gm_percussion=True))
    assert smf_aks.tracks[-1].name == "Digidrum"
    assert any(e.kind == "note_on" and e.channel == 9 for e in smf_aks.tracks[-1].events)


# regression #224
def test_224_gm_percussion_voice_keys_and_ch10_overlap_resolution() -> None:
    # 1. BambooTracker YM2608 Rhythm channels 9..14 map to BD/SD/TOP/HH/TOM/RIM (36, 38, 49, 42, 45, 37)
    btm = BambooTrackerSong(n_rows=8)
    for offset in range(6):
        btm.set_note(0, 0, 9 + offset, "C-4")
    smf_btm = _parse_smf(btm.to_midi(gm_percussion=True))
    _assert_valid_note_pairing(smf_btm, allow_ch9=True)
    btm_keys = [
        e.data[0]
        for trk in smf_btm.tracks[1:]
        for e in trk.events
        if e.kind == "note_on" and e.channel == 9 and isinstance(e.data, tuple)
    ]
    assert btm_keys == [36, 38, 49, 42, 45, 37]

    # 2. Furnace YM2608 (0x8E) rhythm & OPL3 Drums (0xA4) map to distinct GM keys
    fur_opna = FurnaceSong(chips=[FurnaceChip(0x8E, 16)], n_rows=8)
    for offset in range(6):
        fur_opna.set_note(0, 0, 9 + offset, "C-4")
    smf_opna = _parse_smf(fur_opna.to_midi(gm_percussion=True))
    _assert_valid_note_pairing(smf_opna, allow_ch9=True)
    opna_keys = [
        e.data[0]
        for trk in smf_opna.tracks[1:]
        for e in trk.events
        if e.kind == "note_on" and e.channel == 9 and isinstance(e.data, tuple)
    ]
    assert opna_keys == [36, 38, 49, 42, 45, 37]

    fur_opl = FurnaceSong(chips=[FurnaceChip(0xA4, 20)], n_rows=8)
    for offset in range(5):
        fur_opl.set_note(0, 0, 15 + offset, "C-4")
    smf_opl = _parse_smf(fur_opl.to_midi(gm_percussion=True))
    _assert_valid_note_pairing(smf_opl, allow_ch9=True)
    opl_keys = [
        e.data[0]
        for trk in smf_opl.tracks[1:]
        for e in trk.events
        if e.kind == "note_on" and e.channel == 9 and isinstance(e.data, tuple)
    ]
    assert opl_keys == [36, 38, 45, 49, 42]

    # 3. A2M percussion mode channels 15..19 map to BD/SD/TOM/TOP/HH (36, 38, 45, 49, 42)
    a2m = A2MSong(n_rows=8, n_channels=20)
    a2m.percussion_mode = True
    for offset in range(5):
        a2m.set_note(0, 0, 15 + offset, "C-4")
    smf_a2m = _parse_smf(a2m.to_midi(gm_percussion=True))
    _assert_valid_note_pairing(smf_a2m, allow_ch9=True)
    a2m_keys = [
        e.data[0]
        for trk in smf_a2m.tracks[1:]
        for e in trk.events
        if e.kind == "note_on" and e.channel == 9 and isinstance(e.data, tuple)
    ]
    assert a2m_keys == [36, 38, 45, 49, 42]

    # 4. Cross-track same-pitch overlaps on shared GM Channel 10 are resolved cleanly
    ftm = FTMSong(n_rows=8)
    ftm.set_note(0, 0, 3, "0-#")  # Noise ch 3 -> MIDI 36, rows 0..8
    ftm.set_note(0, 2, 4, "C-2")  # DPCM ch 4 -> MIDI 36, rows 2..8 (overlaps ch 3!)
    smf_ov = _parse_smf(ftm.to_midi(gm_percussion=True))
    _assert_valid_note_pairing(smf_ov, allow_ch9=True)
    # Check global channel 9 pitch 36 intervals across ALL tracks never overlap
    ch9_spans: list[tuple[int, int]] = []
    for trk in smf_ov.tracks[1:]:
        active_start: int | None = None
        for e in trk.events:
            if e.channel == 9 and isinstance(e.data, tuple) and e.data[0] == 36:
                if e.kind == "note_on":
                    active_start = e.tick
                elif e.kind == "note_off" and active_start is not None:
                    ch9_spans.append((active_start, e.tick))
                    active_start = None
    ch9_spans.sort()
    assert len(ch9_spans) == 2
    assert ch9_spans[0][1] <= ch9_spans[1][0]
