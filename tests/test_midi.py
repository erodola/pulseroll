"""Tests for Standard MIDI File (SMF Type 1) export (Song.to_midi / Song.save_midi, #86)."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from pathlib import Path

import pytest

from pulseroll import (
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
    RADSong,
    Song,
    VT2Song,
    load_song,
    probe_file,
    save_song_midi,
    song_to_midi,
)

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


def _assert_valid_note_pairing(smf: _ParsedSmf) -> tuple[int, float]:
    """Verify strict Note-On/Note-Off pairing, no channel-9 hijack, and return (n_notes, max_seconds)."""
    assert smf.format_type == 1
    assert smf.n_tracks == len(smf.tracks) >= 1
    tempo_events = [e for e in smf.tracks[0].events if e.kind == "tempo"]
    assert len(tempo_events) == 1
    tempo_data = tempo_events[0].data
    assert isinstance(tempo_data, tuple)
    us_per_beat = tempo_data[0]
    ticks_per_sec = (smf.ticks_per_beat * 1_000_000.0) / us_per_beat

    total_notes = 0
    max_tick = 0
    for trk in smf.tracks[1:]:
        assert trk.name is not None and len(trk.name) > 0
        active: dict[tuple[int, int], int] = {}
        for ev in trk.events:
            if ev.channel is not None:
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
    return total_notes, max_tick / ticks_per_sec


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
    ftm = FTMSong(n_rows=6)
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("P", 0xC0)])  # +64 -> +0.5 semitone
    ftm.set_note(0, 2, 0, "D-4", instrument=0)  # resets to center 8192
    ftm.set_note(0, 4, 0, "cut")

    smf = _parse_smf(ftm.to_midi(include_pitch_bend=True))
    _assert_valid_note_pairing(smf)
    bends = [
        (e.data[1] << 7) | e.data[0]
        for e in smf.tracks[1].events
        if e.kind == "pitch_bend" and isinstance(e.data, tuple)
    ]
    assert len(bends) == 2
    assert bends[0] == 8192 + 2048
    assert bends[1] == 8192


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
