"""Comprehensive regression tests for v1.5.1 hotfix issues (#190–#197)."""

from __future__ import annotations

import base64
import gzip
import io
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pulseroll import (
    ArkosAutoSpread,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSampleData,
    ArkosSong,
    Effect,
    FormatError,
    PulserollError,
    UGE_PATTERN_ROWS,
    UGEInstrument,
    UGESong,
    UGESubpatternRow,
    arkos_effect,
    detect_format,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.formats.uge import decode_uge_effect, extract_uge_timing_events
from pulseroll.timing import EventKind

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# #190: Official AT3 XML serialization (<trackIndexes>, <transpositions>, <type>sample</type>, dates)
# ---------------------------------------------------------------------------


def test_190_at3_xml_official_track_indexes_transpositions_sample_type_and_dates() -> None:
    song = ArkosSong(
        title="AT3 Official",
        psgs=[ArkosPSGConfig.atari_st(), ArkosPSGConfig.cpc()],
        n_rows=16,
    )
    song.creation_date = "2024-01-15"
    song.modification_date = "2024-02-20"
    song.instruments.append(
        ArkosInstrument(
            name="Lead",
            cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")],
            auto_spreads=[ArkosAutoSpread(psg_section="secondaryPitch", loop_start_index=0, end_index=2, is_looping=True)],
        )
    )
    song.instruments.append(
        ArkosInstrument(
            name="Kick",
            instrument_type="sample",
            sample=ArkosSampleData(pcm_u8=b"\x80\xff\x00\x80"),
        )
    )
    song.subsongs[0].orders.set_transpose(0, 0, -12)
    song.subsongs[0].orders.set_transpose(0, 4, 7)

    xml_bytes = song.to_bytes(compressed=False)
    root = ET.fromstring(xml_bytes)

    # 1. ONE <trackIndexes> element per channel (6 channels -> 6 <trackIndexes> blocks)
    pat_el = root.find("./subsongs/subsong/patterns/pattern")
    assert pat_el is not None
    ti_blocks = pat_el.findall("trackIndexes")
    assert len(ti_blocks) == 6
    assert [int(b.findtext("trackIndex") or "-1") for b in ti_blocks] == [0, 1, 2, 3, 4, 5]

    # 2. Official AT3 <transpositions><transposition><channel>..</channel><value>..</value></transposition>
    pos_el = root.find("./subsongs/subsong/positions/position")
    assert pos_el is not None
    tr_items = pos_el.findall("./transpositions/transposition")
    assert [(int(t.findtext("channel") or "-1"), int(t.findtext("value") or "0")) for t in tr_items] == [
        (0, -12),
        (4, 7),
    ]

    # 3. Official AT3 sample <type>sample</type> (never "digi")
    inst_types = [el.findtext("type") for el in root.findall("./instruments/instrument")]
    assert inst_types == ["psg", "psg", "sample"]

    # 4. Unsigned epoch ms dates (never raw YYYY-MM-DD)
    c_ms = root.findtext("creationDateMs")
    m_ms = root.findtext("modificationDateMs")
    assert c_ms is not None and c_ms.isdigit() and int(c_ms) == 1705276800000
    assert m_ms is not None and m_ms.isdigit() and int(m_ms) == 1708387200000

    # Round-trip preserves transpositions, autoSpread, sample PCM, and dates cleanly
    rt = ArkosSong.from_bytes(xml_bytes)
    assert rt.subsongs[0].orders.get_transpose(0, 0) == -12
    assert rt.subsongs[0].orders.get_transpose(0, 4) == 7
    assert rt.instruments[1].auto_spreads[0].psg_section == "secondaryPitch"
    assert rt.instruments[2].sample is not None and rt.instruments[2].sample.pcm_u8 == b"\x80\xff\x00\x80"
    rt2 = ArkosSong.from_bytes(rt.to_bytes(compressed=False))
    assert rt.diff(rt2) == []


# ---------------------------------------------------------------------------
# #191: AT2 sampleInstrument PCM, unified 1-based slot ordering + event_tracks remap,
#       hardOnly/hardToSoft primary/secondary swap, pitchGlide instrument stripping
# ---------------------------------------------------------------------------


def test_191_at2_sample_instruments_unified_slots_hard_swap_and_glide() -> None:
    pcm = bytes([128, 220, 40, 128, 190, 70])
    b64 = base64.b64encode(pcm).decode("ascii")
    at2_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<aks:song xmlns:aks="http://www.julien-nevo.com/ArkosTrackerSong">
  <aks:formatVersion>1.0</aks:formatVersion>
  <aks:title>AT2 Samples &amp; Hard</aks:title>
  <aks:creationDate>2019-06-01</aks:creationDate>
  <aks:fmInstruments>
    <aks:fmInstrument version="1.0">
      <aks:number>1</aks:number>
      <aks:title>HardBass</aks:title>
      <aks:speed>0</aks:speed>
      <aks:isLooping>false</aks:isLooping>
      <aks:loopStartIndex>0</aks:loopStartIndex>
      <aks:endIndex>0</aks:endIndex>
      <aks:isRetrig>false</aks:isRetrig>
      <aks:fmInstrumentCell>
        <aks:softwarePeriod>10</aks:softwarePeriod>
        <aks:softwareArpeggio>12</aks:softwareArpeggio>
        <aks:softwarePitch>5</aks:softwarePitch>
        <aks:hardwarePeriod>200</aks:hardwarePeriod>
        <aks:hardwareArpeggio>-24</aks:hardwareArpeggio>
        <aks:hardwarePitch>-7</aks:hardwarePitch>
        <aks:link>hardToSoft</aks:link>
        <aks:volume>15</aks:volume>
      </aks:fmInstrumentCell>
    </aks:fmInstrument>
    <aks:fmInstrument version="1.0">
      <aks:number>3</aks:number>
      <aks:title>Lead</aks:title>
      <aks:fmInstrumentCell><aks:link>softOnly</aks:link><aks:volume>14</aks:volume></aks:fmInstrumentCell>
    </aks:fmInstrument>
  </aks:fmInstruments>
  <aks:sampleInstruments>
    <aks:sampleInstrument>
      <aks:number>2</aks:number>
      <aks:title>LowKick</aks:title>
      <aks:frequencyHz>11025</aks:frequencyHz>
      <aks:volumeRatio>1.5</aks:volumeRatio>
      <aks:digidrumNote>48</aks:digidrumNote>
      <aks:sampleData8bitsUnsignedBase64>{b64}</aks:sampleData8bitsUnsignedBase64>
    </aks:sampleInstrument>
  </aks:sampleInstruments>
  <aks:subsongs>
    <aks:subsong>
      <aks:title>Main</aks:title>
      <aks:initialSpeed>6</aks:initialSpeed>
      <aks:endIndex>0</aks:endIndex>
      <aks:loopStartIndex>0</aks:loopStartIndex>
      <aks:replayFrequency>50</aks:replayFrequency>
      <aks:psgMetadata><aks:psgFrequency>2000000</aks:psgFrequency></aks:psgMetadata>
      <aks:patterns>
        <aks:pattern>
          <aks:height>8</aks:height>
          <aks:speedTrackNumber>0</aks:speedTrackNumber>
          <aks:eventTrackNumber>0</aks:eventTrackNumber>
          <aks:patternCell><aks:transposition>0</aks:transposition><aks:trackNumber>0</aks:trackNumber></aks:patternCell>
          <aks:patternCell><aks:transposition>0</aks:transposition><aks:trackNumber>1</aks:trackNumber></aks:patternCell>
          <aks:patternCell><aks:transposition>0</aks:transposition><aks:trackNumber>2</aks:trackNumber></aks:patternCell>
        </aks:pattern>
      </aks:patterns>
      <aks:tracks>
        <aks:track>
          <aks:number>0</aks:number>
          <aks:cell>
            <aks:index>0</aks:index>
            <aks:note>48</aks:note>
            <aks:instrument>3</aks:instrument>
          </aks:cell>
          <aks:cell>
            <aks:index>2</aks:index>
            <aks:note>55</aks:note>
            <aks:instrument>3</aks:instrument>
            <aks:effectAndValue><aks:index>0</aks:index><aks:effect>pitchGlide</aks:effect><aks:hexValue>#200</aks:hexValue></aks:effectAndValue>
          </aks:cell>
        </aks:track>
        <aks:track><aks:number>1</aks:number></aks:track>
        <aks:track><aks:number>2</aks:number></aks:track>
      </aks:tracks>
      <aks:eventTracks>
        <aks:eventTrack>
          <aks:number>0</aks:number>
          <aks:eventCell><aks:index>0</aks:index><aks:value>2</aks:value></aks:eventCell>
        </aks:eventTrack>
      </aks:eventTracks>
    </aks:subsong>
  </aks:subsongs>
</aks:song>
""".encode("utf-8")

    song = ArkosSong.from_bytes(at2_xml)
    # Unified 1-based slot placement: [0]=Empty, [1]=HardBass, [2]=LowKick (sample!), [3]=Lead
    assert [i.name for i in song.instruments] == ["Empty", "HardBass", "LowKick", "Lead"]
    kick = song.instruments[2]
    assert kick.instrument_type == "digi"
    assert kick.sample is not None
    assert kick.sample.pcm_u8 == pcm
    assert kick.sample.amplification_ratio == pytest.approx(1.5)
    assert song.event_tracks[0].cells[0] == 2  # still points to LowKick!

    # AT2 hardToSoft swaps hardware -> primary, software -> secondary
    c0 = song.instruments[1].cells[0]
    assert c0.link == "hardwareToSoftware"
    assert c0.primary_period == 200
    assert c0.primary_arpeggio_octave == -2 and c0.primary_arpeggio_note_in_octave == 0
    assert c0.primary_pitch == -7
    assert c0.secondary_period == 10
    assert c0.secondary_arpeggio_octave == 1 and c0.secondary_arpeggio_note_in_octave == 0
    assert c0.secondary_pitch == 5

    # AT2 pitchGlide + note + instrument strips instrument
    assert song.get_cell(0, 0, 0).instrument == 3
    assert song.get_cell(0, 2, 0).note == "G-4"
    assert song.get_cell(0, 2, 0).instrument is None


# ---------------------------------------------------------------------------
# #192: lowercase "off", direct AT3 MIDI pitch & high notes 116..127,
#       bare-note legato, R0 inverted volume, <linkedTrackIndex>
# ---------------------------------------------------------------------------


def test_192_arkos_off_direct_midi_high_notes_legato_r0_and_linked_tracks() -> None:
    song = ArkosSong(title="Playback", n_rows=16)
    song.instruments.append(
        ArkosInstrument(name="Tone", cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")])
    )
    # Row 0: A-5 (note 69 = MIDI 69 = 440 Hz) with R005 -> inverted volume 15 - 5 = 10
    song.set_note(0, 0, 0, "A-5", instrument=1)
    song.set_effect(0, 0, 0, arkos_effect("reset", 5))
    # Row 4: bare melodic note without instrument -> AT3 legato!
    song.set_note(0, 4, 0, "C-6", instrument=None)
    # Row 8: RST ("off") terminates cleanly with end_reason="key_off"
    song.set_note(0, 8, 0, "off")
    # Row 0 ch 1: high note G-10 (semitone 127 = MIDI 127, previously dropped!)
    song.set_note(0, 0, 1, "G-10", instrument=1)

    evs_split = list(song.iter_note_events(legato_mode="split"))
    ch0 = [e for e in evs_split if e.channel == 0]
    assert len(ch0) == 2
    assert ch0[0].midi_note == 69
    assert ch0[0].end_reason == "legato"
    assert ch0[1].midi_note == 72
    assert ch0[1].is_legato is True
    assert ch0[1].end_reason == "key_off"
    assert song._extract_midi_velocity(ch0[0], 0, 0) == round(10 * 127 / 15)

    evs_merge = [e for e in song.iter_note_events(legato_mode="merge") if e.channel == 0]
    assert len(evs_merge) == 1
    assert evs_merge[0].end_reason == "key_off"

    ch1 = [e for e in evs_split if e.channel == 1]
    assert len(ch1) == 1 and ch1[0].midi_note == 127

    # Test AT3 <linkedTrackIndex> on channel, speed, and event tracks
    linked_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<song xmlns:aks="https://www.julien-nevo.com/arkostracker/ArkosTrackerSong">
  <formatVersion>3.0</formatVersion>
  <title>Linked</title>
  <instruments>
    <instrument><name>Empty</name><type>psg</type></instrument>
    <instrument><name>Lead</name><type>psg</type><cells><cell><volume>15</volume><link>softwareOnly</link></cell></cells></instrument>
  </instruments>
  <subsongs>
    <subsong>
      <title>Main</title>
      <initialSpeed>6</initialSpeed>
      <loopStartPosition>0</loopStartPosition>
      <endPosition>0</endPosition>
      <replayFrequencyHz>50</replayFrequencyHz>
      <psgs><psg><type>ym</type><frequencyHz>2000000</frequencyHz><mixingOutput>left</mixingOutput></psg></psgs>
      <positions><position><patternIndex>0</patternIndex><height>8</height><transpositions/></position></positions>
      <patterns>
        <pattern>
          <trackIndexes><trackIndex>0</trackIndex><linkedTrackIndex>10</linkedTrackIndex></trackIndexes>
          <trackIndexes><trackIndex>1</trackIndex></trackIndexes>
          <trackIndexes><trackIndex>2</trackIndex></trackIndexes>
          <speedTrackIndex><trackIndex>0</trackIndex><linkedTrackIndex>5</linkedTrackIndex></speedTrackIndex>
          <eventTrackIndex><trackIndex>0</trackIndex><linkedTrackIndex>6</linkedTrackIndex></eventTrackIndex>
          <colorArgb>4286611584</colorArgb>
        </pattern>
      </patterns>
      <tracks>
        <track><index>0</index></track>
        <track><index>10</index><cell><index>0</index><note>60</note><instrument>1</instrument></cell></track>
        <track><index>1</index></track>
        <track><index>2</index></track>
      </tracks>
      <speedTracks>
        <speedTrack><index>5</index><cell><index>0</index><value>3</value></cell></speedTrack>
      </speedTracks>
      <eventTracks>
        <eventTrack><index>6</index><cell><index>0</index><value>1</value></cell></eventTrack>
      </eventTracks>
    </subsong>
  </subsongs>
</song>"""
    lsong = ArkosSong.from_bytes(linked_xml)
    assert lsong.get_cell(0, 0, 0).note == "C-5"
    assert lsong.psgs[0].mixing_output == "left"
    assert lsong.get_duration() == pytest.approx(8 * 3 / 50.0)


# ---------------------------------------------------------------------------
# #193: remove_unused_instruments preserves slot 0, Song class attrs, insert_order height,
#       remove_unused_tracks pattern sync, TypeError checks, to_dict cleanup
# ---------------------------------------------------------------------------


def test_193_arkos_mutators_attrs_and_export_cleanup() -> None:
    song = ArkosSong.from_file(FIXTURES_DIR / "aks_at3_dual_psg.aks")
    # Add an unused instrument at slot 3
    song.instruments.append(ArkosInstrument(name="Unused"))
    remap = song.remove_unused_instruments()
    assert remap[0] == 0
    assert song.instruments[0].name == "Empty"
    # Reloading must preserve note C-4 (NOT turn it into "off"!)
    rt = load_song_from_bytes(song.to_bytes(), filename="rt.aks")
    assert rt.get_cell(0, 0, 0).note == "C-4"
    assert rt.get_cell(0, 0, 0).instrument == 1

    # Class attributes & decode_effect & set_volume rejection
    assert ArkosSong.FILE_EXTENSIONS == (".aks",)
    assert ArkosSong.MIN_VOLUME is None and ArkosSong.MAX_VOLUME is None
    assert ArkosSong.MAX_SEMITONE == 127
    assert ArkosSong.ALLOWED_SPECIAL_NOTES == frozenset({"off"})
    with pytest.raises(NotImplementedError):
        song.set_volume(0, 0, 0, 10)
    with pytest.raises(ValueError, match="RST"):
        song.set_cell(0, 1, 0, note="off", instrument=1)
    fx_info = song.decode_effect("V00F")
    assert fx_info.name == "volume" and fx_info.value == 15

    # Transpose B-9 -> C-10 works (MAX_SEMITONE == 127)
    s_hi = ArkosSong(n_rows=8)
    s_hi.instruments.append(ArkosInstrument(name="Hi"))
    s_hi.set_note(0, 0, 0, "B-9", instrument=1)
    s_hi.transpose(+1)
    assert s_hi.get_cell(0, 0, 0).note == "C-10"

    # insert_order with larger height grows sub.n_rows and track heights
    s_hi.insert_order(1, [6, 7, 8], height=32)
    s_hi.set_note(1, 31, 0, "C-4", instrument=1)
    assert s_hi.get_cell(1, 31, 0).note == "C-4"

    # remove_unused_tracks keeps patterns synced so diff(rt) == []
    s_hi.remove_unused_tracks()
    assert s_hi.diff(ArkosSong.from_bytes(s_hi.to_bytes())) == []

    # TypeError checks
    with pytest.raises(TypeError):
        ArkosSong(psgs=[123])  # type: ignore[list-item]
    with pytest.raises(TypeError):
        arkos_effect(None, 0)  # type: ignore[arg-type]

    # to_dict() no longer duplicates ArkosSubsong fields top-level & hides pcm_u8 when include_buffers=False
    d = song.to_dict(include_buffers=False)
    sub0 = d["subsongs"][0]
    assert "psgs" in sub0["format_metadata"]
    assert "psgs" not in sub0
    digi_dict = d["instruments"][2]["sample"]
    assert digi_dict["pcm_u8"] == {"encoding": "omitted", "byte_length": 8}


# ---------------------------------------------------------------------------
# #194 & #195: UGE Wave CH3 Cxx velocity, is_damaged_uge v6 size (1385),
#              get_used_instruments 45-slot bank offsets, v1-v3 CH4 conversion,
#              v1-v5 diff stability, remove_unused_tracks, hUGEDriver edge cases
# ---------------------------------------------------------------------------


def test_194_uge_wave_cxx_velocity_and_extensionless_v6_detection() -> None:
    song = UGESong(title="WaveVel", author="Tester")
    song.duty_instruments[1].name = "SquareLead"  # >= 5 chars triggered off-by-9 bug in v1.5.0!
    song.set_note(0, 0, 2, "C-4", instrument=0)
    song.set_effect(0, 0, 2, "C0F")  # nibble swap -> 0xF0 >= 0xA0 -> 100% (127)
    song.set_note(0, 4, 2, "D-4", instrument=0)
    song.set_effect(0, 4, 2, "C08")  # nibble swap -> 0x80 >= 0x50 -> 50% (64)
    song.set_note(0, 8, 2, "E-4", instrument=0)
    song.set_effect(0, 8, 2, "C04")  # nibble swap -> 0x40 > 0 -> 25% (32)
    song.set_note(0, 12, 2, "F-4", instrument=0)
    song.set_effect(0, 12, 2, "C00")  # nibble swap -> 0x00 -> mute (1)

    evs = [e for e in song.iter_note_events() if e.channel == 2]
    vels = [song._extract_midi_velocity(e, 0, 2) for e in evs]
    assert vels == [127, 64, 32, 1]

    # Extensionless stream/bytes detection & probing MUST succeed on v6 with long duty_instruments[1].name
    raw = song.to_bytes()
    assert detect_format(io.BytesIO(raw)) == "uge"
    pr = probe_bytes(raw)
    assert pr.detected_format == "uge" and pr.supported is True


def test_195_uge_bank_used_instruments_diff_mutators_and_effects() -> None:
    song = UGESong(title="Banks", ticks_per_row=6)
    song.set_note(0, 0, 0, "C-4", instrument=1)  # Duty 1 -> slot 1
    song.set_note(0, 0, 2, "C-3", instrument=2)  # Wave 2 -> slot 17 (15 + 2)
    song.set_note(0, 0, 3, "C-5", instrument=3)  # Noise 3 -> slot 33 (30 + 3)

    assert song.get_used_instruments() == [1, 17, 33]
    assert song.get_used_instruments(scope="reachable") == [1, 17, 33]
    kept = song.remove_unused_instruments()
    assert kept == {1: 1, 17: 17, 33: 33}

    # Bank type validation & Duty/Noise 6-bit length cap & subpattern effect validation
    with pytest.raises(ValueError, match="instrument_type"):
        song.duty_instruments = [UGEInstrument(instrument_type="wave")] * 15
    with pytest.raises(ValueError, match="length"):
        UGEInstrument(instrument_type="duty", length=64)
    assert UGEInstrument(instrument_type="wave", length=200).length == 200
    with pytest.raises(ValueError, match="effect code"):
        UGESubpatternRow(effect=Effect("ZZ", 0))

    # remove_unused_tracks prunes/remaps _raw_cell_volumes cleanly
    song._raw_cell_volumes = {(0, 0): 7, (99, 0): 9}
    song.remove_unused_tracks()
    assert (99, 0) not in song._raw_cell_volumes
    assert (0, 0) in song._raw_cell_volumes

    # hUGEDriver effect parity: B00/D00 decode to value=None, F00 -> 256, Dxx+B00 keeps Dxx row, 700 suppresses, 300 legato
    assert decode_uge_effect(Effect("B", 0)).value is None
    assert decode_uge_effect(Effect("B", 1)).value == 0
    assert decode_uge_effect(Effect("D", 0)).value is None
    assert decode_uge_effect(Effect("D", 1)).value == 0
    assert decode_uge_effect(Effect("F", 0)).value == 256

    tev_f00 = extract_uge_timing_events([Effect("F", 0)])
    assert tev_f00[0].kind is EventKind.SET_SPEED and tev_f00[0].arg == 256
    tev_db = extract_uge_timing_events([Effect("D", 5), Effect("B", 0)])
    assert len(tev_db) == 1 and tev_db[0].kind is EventKind.BREAK_ROW and tev_db[0].arg == 4

    s_fx = UGESong(ticks_per_row=6)
    s_fx.set_note(0, 0, 0, "C-4", instrument=0)
    s_fx.set_note(0, 2, 0, "E-4", instrument=0)
    s_fx.set_effect(0, 2, 0, "700")  # delay 0 -> suppressed, C-4 continues!
    s_fx.set_note(0, 4, 0, "G-4", instrument=0)
    s_fx.set_effect(0, 4, 0, "300")  # tone porta 0 -> legato!
    evs = [e for e in s_fx.iter_note_events(legato_mode="split") if e.channel == 0]
    assert [e.note for e in evs] == ["C-4", "G-4"]
    assert evs[1].is_legato is True

    # v3 CH4 noise note conversion & zero-diff v4->v6 roundtrip
    def _short(s: str) -> bytes:
        b = s.encode("utf-8")
        return bytes((len(b),)) + b + bytes(255 - len(b))

    buf = bytearray()
    buf += struct.pack("<I", 3) + _short("V3Noise") + _short("A") + _short("C")
    for bank in range(3):
        for slot in range(15):
            buf += struct.pack("<I", bank) + _short(f"I{bank}_{slot}")
            buf += struct.pack("<IBBI", 0, 0, 15, 0) + bytes((0,))
            buf += struct.pack("<IIIBII", 0, 0, 0, 2, 1, 0)
            buf += struct.pack("<III", 0, 0, 0)
    buf += bytes([0] * (16 * 32))
    buf += struct.pack("<II", 6, 1)  # ticks_per_row=6, 1 pattern (id 0)
    for r in range(UGE_PATTERN_ROWS):
        if r == 0:
            buf += struct.pack("<iiiB", 71, 1, 0, 0)  # B-8 (code 71 > 63!) on CH4
        else:
            buf += struct.pack("<iiiB", 90, 0, 0, 0)
    for _ in range(4):
        buf += struct.pack("<III", 2, 0, 0)
    for _ in range(16):
        buf += struct.pack("<I", 0)

    s_v3 = UGESong.from_bytes(bytes(buf))
    # Code 71 (freq 2015 -> shift = 0 -> ch4_freq 524288) maps to code 63 (D#8 <= 63!)
    assert s_v3.get_cell(0, 0, 3).note == "D#8"
    rt_v6 = UGESong.from_bytes(s_v3.to_bytes())
    assert s_v3.diff(rt_v6) == []


# ---------------------------------------------------------------------------
# #196: UTF-16 XML DOCTYPE/ENTITY block, double-wrapped max_decompressed_bytes,
#       4 fuzzing parse crashes (LookupError, OverflowError, highlightSpacing=256, trackIndex=65536)
# ---------------------------------------------------------------------------


def test_196_security_utf16_dtd_double_wrap_and_fuzz_crashes() -> None:
    # 1. UTF-16 XML DOCTYPE/ENTITY MUST be blocked by Expat handler
    for enc in ("utf-16", "utf-16-le", "utf-16-be"):
        utf16_xxe = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE song [<!ENTITY a "AAAAAAAAAA"><!ENTITY b "&a;&a;&a;&a;&a;">]>'
            '<song xmlns:aks="https://www.julien-nevo.com/arkostracker/ArkosTrackerSong">'
            "<formatVersion>3.0</formatVersion><title>&b;</title><subsongs><subsong/></subsongs></song>"
        ).encode(enc)
        with pytest.raises(FormatError, match="DOCTYPE|ENTITY"):
            ArkosSong.from_bytes(utf16_xxe)
        pr = probe_bytes(utf16_xxe, filename="evil.aks")
        assert pr.supported is False

    # 2. Double-wrapped .aks.gz (gzip -> ZIP -> large XML) MUST obey caller's max_decompressed_bytes
    big_song = ArkosSong(title="A" * 200_000)
    zip_aks = big_song.to_bytes(compressed=True)
    gz_zip_aks = gzip.compress(zip_aks)
    assert len(gz_zip_aks) < 10_000
    with pytest.raises(FormatError, match="exceeds maximum"):
        load_song_from_bytes(gz_zip_aks, filename="bomb.aks.gz", max_decompressed_bytes=50_000)
    pr_cap = probe_bytes(gz_zip_aks, filename="bomb.aks.gz", max_decompressed_bytes=50_000)
    assert pr_cap.supported is False

    # 3. Invalid XML encoding declaration (LookupError -> FormatError)
    bad_enc = b'<?xml version="1.0" encoding="yTF-8"?><song><formatVersion>3.0</formatVersion></song>'
    with pytest.raises(FormatError):
        ArkosSong.from_bytes(bad_enc)

    # 4. OverflowError / huge digits / inf in _parse_int -> FormatError
    for bad_num in (b"inf", b"-inf", b"1e999", b"9" * 5000):
        xml_num = (
            b'<?xml version="1.0"?><song xmlns:aks="https://www.julien-nevo.com/arkostracker/ArkosTrackerSong">'
            b"<formatVersion>3.0</formatVersion><subsongs><subsong><initialSpeed>"
            + bad_num
            + b"</initialSpeed></subsong></subsongs></song>"
        )
        with pytest.raises(FormatError):
            ArkosSong.from_bytes(xml_num)

    # 5. <highlightSpacing>256</highlightSpacing> must clamp cleanly (no ValueError)
    xml_hl = (
        b'<?xml version="1.0"?><song xmlns:aks="https://www.julien-nevo.com/arkostracker/ArkosTrackerSong">'
        b"<formatVersion>3.0</formatVersion><subsongs><subsong>"
        b"<highlightSpacing>256</highlightSpacing><secondaryHighlight>256</secondaryHighlight>"
        b"</subsong></subsongs></song>"
    )
    s_hl = ArkosSong.from_bytes(xml_hl)
    assert s_hl.subsongs[0].highlight_a == 255

    # 6. <trackIndex>65536</trackIndex> raises clean FormatError (never raw ValueError)
    xml_tidx = (
        b'<?xml version="1.0"?><song xmlns:aks="https://www.julien-nevo.com/arkostracker/ArkosTrackerSong">'
        b"<formatVersion>3.0</formatVersion><subsongs><subsong>"
        b"<patterns><pattern><trackIndexes><trackIndex>65536</trackIndex></trackIndexes></pattern></patterns>"
        b"</subsong></subsongs></song>"
    )
    with pytest.raises(PulserollError):
        ArkosSong.from_bytes(xml_tidx)
