"""Tests for v1.5.1 follow-up polish (#199): Arkos AT2 negative arpeggio split and UGE save guard."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from pulseroll import ArkosSong, FormatError, UGEInstrument, UGESong, load_song_from_bytes
from pulseroll.formats.arkos.codec import _split_signed_arpeggio


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (0, (0, 0)),
        (5, (5, 0)),
        (12, (0, 1)),
        (14, (2, 1)),
        (-1, (11, -1)),
        (-4, (8, -1)),
        (-12, (0, -1)),
        (-29, (7, -3)),
    ],
)
def test_199_arkos_split_signed_arpeggio_euclidean(value: int, expected: tuple[int, int]) -> None:
    note_in_oct, oct_val = _split_signed_arpeggio(value)
    assert (note_in_oct, oct_val) == expected
    assert 0 <= note_in_oct <= 11
    assert note_in_oct + 12 * oct_val == value


def test_199_arkos_at2_negative_arpeggio_at3_xml_roundtrip() -> None:
    at2_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<aks:song xmlns:aks="http://www.julien-nevo.com/ArkosTrackerSong">
  <aks:formatVersion>1.0</aks:formatVersion>
  <aks:title>NegArp</aks:title>
  <aks:instruments>
    <aks:instrument>
      <aks:number>1</aks:number>
      <aks:name>Lead</aks:name>
      <aks:speed>0</aks:speed>
      <aks:isLooping>false</aks:isLooping>
      <aks:loopStartIndex>0</aks:loopStartIndex>
      <aks:endIndex>0</aks:endIndex>
      <aks:cells>
        <aks:cell>
          <aks:link>softOnly</aks:link>
          <aks:volume>15</aks:volume>
          <aks:softwareArpeggio>-4</aks:softwareArpeggio>
          <aks:hardwareArpeggio>-29</aks:hardwareArpeggio>
        </aks:cell>
      </aks:cells>
    </aks:instrument>
  </aks:instruments>
  <aks:subsongs>
    <aks:subsong>
      <aks:title>Main</aks:title>
      <aks:initialSpeed>6</aks:initialSpeed>
      <aks:endIndex>0</aks:endIndex>
      <aks:loopStartIndex>0</aks:loopStartIndex>
      <aks:replayFrequency>50</aks:replayFrequency>
      <aks:psgs><aks:psg><aks:type>ym</aks:type><aks:frequency>2000000</aks:frequency></aks:psg></aks:psgs>
      <aks:patterns>
        <aks:pattern>
          <aks:height>8</aks:height>
          <aks:trackIndex>0</aks:trackIndex>
          <aks:trackIndex>1</aks:trackIndex>
          <aks:trackIndex>2</aks:trackIndex>
        </aks:pattern>
      </aks:patterns>
      <aks:tracks>
        <aks:track><aks:number>0</aks:number><aks:cell><aks:index>0</aks:index><aks:note>48</aks:note><aks:instrument>1</aks:instrument></aks:cell></aks:track>
        <aks:track><aks:number>1</aks:number></aks:track>
        <aks:track><aks:number>2</aks:number></aks:track>
      </aks:tracks>
    </aks:subsong>
  </aks:subsongs>
</aks:song>
"""
    song = load_song_from_bytes(at2_xml, filename="neg_arp.aks")
    assert isinstance(song, ArkosSong)
    cell = song.instruments[1].cells[0]
    assert cell.primary_arpeggio_note_in_octave == 8
    assert cell.primary_arpeggio_octave == -1
    assert cell.secondary_arpeggio_note_in_octave == 7
    assert cell.secondary_arpeggio_octave == -3

    out_xml = song.to_bytes()
    root = ET.fromstring(out_xml)
    c_el = root.find("./instruments/instrument[2]/cells/cell")
    assert c_el is not None
    assert c_el.findtext("primaryArpeggioNoteInOctave") == "8"
    assert c_el.findtext("primaryArpeggioOctave") == "-1"
    assert c_el.findtext("secondaryArpeggioNoteInOctave") == "7"
    assert c_el.findtext("secondaryArpeggioOctave") == "-3"


def test_199_uge_serialize_bank_type_defense_in_depth() -> None:
    song = UGESong(title="Guard")
    # Bypass property setter via in-place list element mutation
    song.duty_instruments[0] = UGEInstrument(instrument_type="wave")
    with pytest.raises(FormatError, match="duty_instruments\\[0\\]"):
        song.to_bytes()

    song2 = UGESong(title="Guard2")
    song2.wave_instruments[2] = UGEInstrument(instrument_type="noise")
    with pytest.raises(FormatError, match="wave_instruments\\[2\\]"):
        song2.to_bytes()

    song3 = UGESong(title="Guard3")
    song3.noise_instruments[1] = UGEInstrument(instrument_type="duty")
    with pytest.raises(FormatError, match="noise_instruments\\[1\\]"):
        song3.to_bytes()
