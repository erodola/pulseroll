"""Comprehensive tests for Arkos Tracker 2/3 (``.aks``) multi-PSG support (#120)."""

from __future__ import annotations

import json
import pickle
from pathlib import Path

import pytest

from pulseroll import (
    ARKOS_EFFECT_LETTERS,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSong,
    ArkosSpecialTrack,
    Effect,
    FormatError,
    PulserollError,
    arkos_effect,
    decode_arkos_effect,
    detect_format,
    detect_format_from_bytes,
    get_loop_info,
    load_song,
    probe_bytes,
    probe_file,
)
from pulseroll.cli import main as cli_main
from pulseroll.formats.arkos import decode_legacy_hex_value, effect_digit_count, is_valid_aks

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_arkos_at3_dual_psg_fixture_zip_and_xml_roundtrip() -> None:
    path = FIXTURES_DIR / "aks_at3_dual_psg.aks"
    raw = path.read_bytes()
    assert raw.startswith(b"PK\x03\x04")

    assert detect_format(path) == "arkos"
    assert detect_format_from_bytes(raw) == "arkos"

    pr = probe_file(path)
    assert pr.supported is True
    assert pr.detected_format == "arkos"
    assert pr.loader == "ArkosSong"
    assert pr.metadata["format_version"] == "3.0"
    assert pr.metadata["subsong_count"] == 2
    assert pr.metadata["psg_count"] == 2
    assert pr.metadata["channel_count"] == 6
    assert pr.metadata["container"] == "zip"

    song = load_song(path)
    assert isinstance(song, ArkosSong)
    assert song.title == "Dual PSG Demo"
    assert song.author == "Test"
    assert song.composer == "Orig"
    assert song.comment == "AT3 dual-PSG fixture"
    assert len(song.subsongs) == 2
    assert song.n_channels == 6
    assert len(song.psgs) == 2
    assert song.psgs[0].psg_type == "ym"
    assert song.psgs[0].frequency_hz == 2_000_000
    assert song.psgs[1].psg_type == "ay"
    assert song.psgs[1].frequency_hz == 1_000_000

    # Digi instrument PCM buffer
    digi = song.instruments[2]
    assert digi.instrument_type == "digi"
    assert digi.sample is not None
    sb = digi.sample.to_sample_buffer()
    assert sb.depth == 8
    assert sb.sample_rate == 11025
    assert bytes(sb.data) == bytes([128, 200, 240, 180, 90, 60, 110, 128])

    # Plain XML & deterministic ZIP round-trips
    xml1 = song.to_bytes(compressed=False)
    assert b"<formatVersion>3.0</formatVersion>" in xml1
    assert detect_format_from_bytes(xml1) == "arkos"
    assert is_valid_aks(xml1)
    s_xml = ArkosSong.from_bytes(xml1)
    assert s_xml.to_bytes(compressed=False) == xml1
    assert song.diff(s_xml) == []

    zip1 = song.to_bytes(compressed=True)
    assert zip1.startswith(b"PK\x03\x04")
    s_zip = ArkosSong.from_bytes(zip1)
    assert s_zip.to_bytes(compressed=True) == zip1
    assert song.diff(s_zip) == []


def test_arkos_at2_legacy_fixture_parsing_and_migration() -> None:
    path = FIXTURES_DIR / "aks_at2_legacy.aks"
    raw = path.read_bytes()
    assert not raw.startswith(b"PK")

    assert detect_format(path) == "arkos"
    pr = probe_file(path)
    assert pr.supported is True
    assert pr.detected_format == "arkos"
    assert pr.metadata["schema"] == "at2_legacy"
    assert pr.metadata["format_version"] == "1.0"

    song = load_song(path)
    assert isinstance(song, ArkosSong)
    assert song.source_format_version == "1.0"
    assert song.title == "AT2 Legacy Demo"
    assert song.author == "Legacy Author"
    assert song.composer == "Legacy Composer"
    # Slot 0 is inserted empty sentinel; legacy #1 is slot 1
    assert len(song.instruments) == 2
    assert song.instruments[0].name == "Empty"
    assert song.instruments[1].name == "Square"
    assert song.arpeggios[1].values == [0, 12]
    assert song.pitch_tables[1].values == [2]
    assert song.psgs[0].psg_type == "ay"
    assert song.psgs[0].frequency_hz == 1_000_000

    # Legacy shifted hex effects decoded cleanly: #d00 -> volume 13, #010 -> arp 1, #120 -> pitchUp 0x120
    c0 = song.get_cell(0, 0, 0)
    assert c0.note == "C-4"
    assert c0.instrument == 1
    assert decode_arkos_effect(c0.effects[0]) == ("volume", 13)  # type: ignore[arg-type]
    assert decode_arkos_effect(c0.effects[1]) == ("arpeggioTable", 1)  # type: ignore[arg-type]
    # RST cell (instrument=0 in XML -> canonical lowercase note="off")
    c_off = song.get_cell(0, 8, 0)
    assert c_off.note == "off"
    assert c_off.instrument is None
    # Channel 1 transpose = +3 -> C-3 (MIDI 36) played as D#3 (MIDI 39)
    assert song.subsongs[0].orders.get_transpose(0, 1) == 3
    c1 = song.get_cell(0, 0, 1)
    assert decode_arkos_effect(c1.effects[0]) == ("pitchUp", 0x120)  # type: ignore[arg-type]

    # Speed track set speed 5 at row 0 -> 16 rows * 5 ticks / 50 Hz = 1.6s
    assert song.get_duration() == pytest.approx(16 * 5 / 50.0, rel=1e-6)

    # Timeline applies channel-1 +3 transpose and direct AT3 MIDI pitch (C-4=48, A-5=69)
    evs_ch1 = [e for e in song.iter_note_events() if e.channel == 1]
    assert len(evs_ch1) == 1
    assert evs_ch1[0].note == "D#3"
    assert evs_ch1[0].midi_note == 39

    # Channel 0 C-4 (row 0) is cleanly terminated at row 8 by RST ("off") with end_reason="key_off"
    evs_ch0 = [e for e in song.iter_note_events() if e.channel == 0]
    assert len(evs_ch0) == 1
    assert evs_ch0[0].note == "C-4"
    assert evs_ch0[0].midi_note == 48
    assert evs_ch0[0].end_reason == "key_off"

    # Round-trip canonical AT3 3.0 XML stability
    b1 = song.to_bytes()
    s2 = ArkosSong.from_bytes(b1)
    assert s2.to_bytes() == b1
    assert song.diff(s2) == []


def test_arkos_all_17_effects_lossless_12bit_roundtrip() -> None:
    for ename in ARKOS_EFFECT_LETTERS:
        digits = effect_digit_count(ename)
        max_val = (1 << (digits * 4)) - 1
        for sample_val in (0, 1, max_val // 2, max_val):
            fx = arkos_effect(ename, sample_val)
            assert decode_arkos_effect(fx) == (ename, sample_val)
    # Legacy hex decoding parity
    assert decode_legacy_hex_value("volume", 0xF00) == 0xF
    assert decode_legacy_hex_value("arpeggioTable", 0x020) == 0x02
    assert decode_legacy_hex_value("pitchGlide", 0xABC) == 0xABC

    with pytest.raises(ValueError):
        arkos_effect("unknownEffect", 0)
    with pytest.raises(ValueError):
        arkos_effect("volume", 16)  # 1-digit max is 15
    with pytest.raises(ValueError):
        decode_arkos_effect(Effect("V1", 0x00))  # 0x100 > 0xF


def test_arkos_multi_psg_timing_variable_heights_transposes_and_subsongs() -> None:
    song = ArkosSong(
        title="Multi-PSG",
        psgs=[ArkosPSGConfig.atari_st(), ArkosPSGConfig.cpc(), ArkosPSGConfig.spectrum()],
        initial_speed=6,
        replay_frequency_hz=50.0,
        n_rows=8,
    )
    assert song.n_channels == 9
    assert song._channel_chip(0, 0) == "YM2149F #1"
    assert song._channel_chip(0, 3) == "AY-3-8912 #2"
    assert song._channel_chip(0, 6) == "AY-3-8912 #3"

    song.instruments.append(
        ArkosInstrument(name="Tone", cells=[ArkosInstrumentCell(volume=12, link="softwareOnly")])
    )
    song.set_note(0, 0, 0, "C-4", instrument=1)
    # Swing speed track: rows 0..7 alternate 7 and 5 (avg 6 -> total 48 ticks for order 0)
    song.speed_tracks[0] = ArkosSpecialTrack(index=0, cells={r: (7 if r % 2 == 0 else 5) for r in range(8)})
    # Insert order 1 with shorter height 4 and +12 semitone transpose on channel 0
    song.insert_order(1, [0, 1, 2, 3, 4, 5, 6, 7, 8], height=4, transposes=[12, 0, 0, 0, 0, 0, 0, 0, 0])
    # Order 1 shares default speed_track_index=0 -> rows 0..3 play 7+5+7+5 = 24 ticks
    # Total ticks = 48 + 24 = 72 ticks at 50 Hz = 1.44s
    assert song.get_duration() == pytest.approx(72.0 / 50.0, rel=1e-6)

    loop_info = get_loop_info(song)
    assert loop_info.loops is True
    assert loop_info.loop_target == (0, 0)

    evs = list(song.iter_note_events())
    assert [e.midi_note for e in evs] == [48, 60]

    # Delete order 1 and verify sync
    song.delete_order(1)
    assert len(song.orders) == 1
    assert len(song.positions) == 1
    assert song.subsongs[0].end_position == 0

    # Multi-subsong add & remove
    idx2 = song.add_subsong("Bonus", psgs=[ArkosPSGConfig.cpc()], initial_speed=4, n_rows=4)
    assert idx2 == 1
    assert len(song.subsongs) == 2
    song.remove_subsong(1)
    assert len(song.subsongs) == 1
    with pytest.raises(ValueError):
        song.remove_subsong(0)


def test_arkos_edit_validation_and_xml_security_hardening() -> None:
    song = ArkosSong()
    # Instrument 0 is reserved for RST / note-off
    with pytest.raises(ValueError, match="RST"):
        song.set_note(0, 0, 0, "C-4", instrument=0)
    with pytest.raises(ValueError):
        song.set_effect(0, 0, 0, "Z000")

    # XXE / Billion-Laughs DOCTYPE & ENTITY rejection
    xxe = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE song [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
        b'<song xmlns:aks="https://www.julien-nevo.com/arkostracker/ArkosTrackerSong">'
        b"<formatVersion>3.0</formatVersion><title>&lol2;</title><subsongs><subsong/></subsongs></song>"
    )
    assert not is_valid_aks(xxe)
    with pytest.raises(FormatError, match="DOCTYPE|ENTITY"):
        ArkosSong.from_bytes(xxe)

    # Non-Arkos XML/HTML/SVG MUST NOT falsely detect as Arkos
    for non_aks in (
        b"<!DOCTYPE html><html><body>Hello</body></html>",
        b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>',
        b'<?xml version="1.0"?><project><modelVersion>4.0.0</modelVersion></project>',
    ):
        assert detect_format_from_bytes(non_aks) is None

    # Truncated / malformed XML raises clean PulserollError
    xml_raw = (FIXTURES_DIR / "aks_at2_legacy.aks").read_bytes()
    for cut in (0, 20, 120, len(xml_raw) // 2):
        with pytest.raises(PulserollError):
            ArkosSong.from_bytes(xml_raw[:cut])

    pr_bad = probe_bytes(xml_raw[:120], filename="broken.aks")
    assert pr_bad.detected_format == "arkos"
    assert pr_bad.supported is False


def test_arkos_copy_pickle_export_midi_ascii_and_cli(capsys: pytest.CaptureFixture[str]) -> None:
    path = FIXTURES_DIR / "aks_at3_dual_psg.aks"
    song = ArkosSong.from_file(path)

    cloned = song.copy()
    assert song.diff(cloned) == []
    cloned.composer = "Changed"
    assert len(song.diff(cloned)) > 0

    unpickled = pickle.loads(pickle.dumps(song))
    assert song.diff(unpickled) == []

    d = song.to_dict(include_timing=True, include_note_events=True)
    assert d["format"] == "arkos"
    assert len(d["subsongs"]) == 2
    j = json.loads(song.to_json(include_timing=True))
    assert j["title"] == "Dual PSG Demo"

    mid = song.to_midi()
    assert mid.startswith(b"MThd")

    ascii_text = song.to_ascii()
    assert "P1A" in ascii_text and "P2A" in ascii_text

    for args in (
        ["probe", str(path)],
        ["info", str(path), "--json"],
        ["timing", str(path)],
        ["instruments", str(path)],
        ["tracks", str(path), "--order", "0"],
    ):
        rc = cli_main(args)
        assert rc == 0
        assert capsys.readouterr().out.strip() != ""


# regression #217
from pulseroll import ARKOS_DEFAULT_DIGIDRUM_NOTE, ArkosSampleData, load_song_from_bytes  # noqa: E402


def test_217_arkos_default_digidrum_note_72() -> None:
    assert ARKOS_DEFAULT_DIGIDRUM_NOTE == 72

    # Missing <digiNote> loads as 72 and omits <digiNote> on canonical AT3 save
    aks = ArkosSong(n_rows=16)
    aks.instruments.append(
        ArkosInstrument(
            name="Kick",
            instrument_type="sample",
            sample=ArkosSampleData(pcm_u8=b"\x80" * 64),
        )
    )
    assert aks.instruments[1].sample is not None
    assert aks.instruments[1].sample.digidrum_note == 72
    xml_bytes = aks.to_bytes(compressed=False)
    assert b"<digiNote>" not in xml_bytes
    rt = load_song_from_bytes(xml_bytes, filename="digi.aks")
    assert isinstance(rt, ArkosSong)
    assert rt.instruments[1].sample is not None
    assert rt.instruments[1].sample.digidrum_note == 72

    # Explicit non-default digidrum_note is preserved in XML
    aks.instruments[1].sample.digidrum_note = 60
    xml_custom = aks.to_bytes(compressed=False)
    assert b"<digiNote>60</digiNote>" in xml_custom
    rt_custom = load_song_from_bytes(xml_custom, filename="digi60.aks")
    assert isinstance(rt_custom, ArkosSong)
    assert rt_custom.instruments[1].sample is not None
    assert rt_custom.instruments[1].sample.digidrum_note == 60


