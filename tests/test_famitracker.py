"""Comprehensive unit tests for FamiTracker / 0CC / Dn-FamiTracker (.ftm/.0cc/.dnm)."""

from __future__ import annotations

import pytest

from pulseroll import (
    EXP_FDS,
    EXP_N163,
    EXP_VRC6,
    EXP_VRC7,
    INST_2A03,
    INST_FDS,
    INST_N163,
    INST_VRC6,
    INST_VRC7,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    detect_format_from_bytes,
    load_song_from_bytes,
    probe_bytes,
)


def _build_rich_ftm_song(*, variant: str = "ftm") -> FTMSong:
    song = FTMSong(
        expansion=EXP_VRC6 | EXP_VRC7 | EXP_FDS | EXP_N163,
        n163_channels=2,
        n_rows=16,
        title="NES Expansion Demo",
        author="Pulseroll",
        copyright="2026",
        speed=6,
        tempo=150,
    )
    song.variant = variant
    song.comment = "Multi-chip NES module"
    song.show_comment_on_open = True
    song.linear_pitch = True
    song.global_semitone = 1
    song.global_cent = -5
    song.subsong.effect_columns = [3] * song.n_channels
    song.grooves = {0: [5, 3], 1: [4, 4, 2]}
    song.bookmarks = [FTMBookmark(track=0, frame=0, row=4, highlight1=4, highlight2=16, persist=True, name="Verse")]

    song.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="481", column=0)
    song.set_effect(0, 0, 0, "V02", column=1)
    song.set_note(0, 2, 3, "A-#", instrument=0, volume=10)  # Noise note
    song.set_note(0, 4, 0, "cut")
    song.set_note(0, 6, 0, "release")
    song.set_note(0, 8, 0, "echo")

    sub1 = song.add_subsong("Victory")
    song.set_note(0, 0, 0, "G-5", instrument=1, subsong=sub1)
    song.set_effect(0, 3, 0, "C00", subsong=sub1)

    song.sequences = [
        FTMSequence(index=0, seq_type=0, chip="2a03", loop=0, release=-1, setting=0, data=[15, 12, 8, 4]),
        FTMSequence(index=0, seq_type=0, chip="vrc6", loop=-1, release=-1, setting=0, data=[15, 10]),
        FTMSequence(index=0, seq_type=0, chip="n163", loop=-1, release=-1, setting=0, data=[15, 14]),
    ]
    song.instruments = [
        FTMInstrument(
            index=0,
            name="2A03 Lead",
            inst_type=INST_2A03,
            sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)],
            dpcm_keymap={36: (1, 15, 64)},
        ),
        FTMInstrument(index=1, name="VRC6 Saw", inst_type=INST_VRC6, sequences=[(True, 0)] + [(False, 0)] * 4),
        FTMInstrument(index=2, name="VRC7 FM", inst_type=INST_VRC7, vrc7_patch=3, vrc7_regs=b"\x01\x02\x03\x04\x05\x06\x07\x08"),
        FTMInstrument(
            index=3,
            name="FDS Synth",
            inst_type=INST_FDS,
            fds_wave=[i % 64 for i in range(64)],
            fds_mod_table=[0] * 32,
            fds_mod_rate=100,
            fds_mod_depth=16,
            fds_mod_delay=2,
            fds_sequences=[
                FTMSequence(index=3, seq_type=0, chip="fds", data=[31, 24]),
                FTMSequence(index=3, seq_type=1, chip="fds", data=[]),
                FTMSequence(index=3, seq_type=2, chip="fds", data=[]),
            ],
        ),
        FTMInstrument(
            index=4,
            name="N163 Wave",
            inst_type=INST_N163,
            sequences=[(True, 0)] + [(False, 0)] * 4,
            n163_wave_size=16,
            n163_wave_pos=0,
            n163_waves=[[i for i in range(16)]],
        ),
    ]
    song.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xff\x00\xaa\x55")]
    return song


@pytest.mark.parametrize("variant", ["ftm", "dn"])
def test_ftm_roundtrip_probe_lazy_and_byte_stability(variant: str) -> None:
    song = _build_rich_ftm_song(variant=variant)
    b1 = song.to_bytes()

    assert detect_format_from_bytes(b1) == "ftm"
    pr = probe_bytes(b1)
    assert pr.supported and pr.detected_format == "ftm"
    assert pr.metadata["variant"] == variant

    loaded = load_song_from_bytes(b1)
    assert isinstance(loaded, FTMSong)
    assert loaded.n_channels == 5 + 3 + 6 + 1 + 2
    assert loaded.n_subsongs == 2
    assert loaded.get_cell(0, 2, 3).note == "A-#"
    assert loaded.get_cell(0, 4, 0).note == "cut"

    # Lazy invariants
    tr0 = loaded.get_track_at(0, 0)
    assert tr0 is not None and not tr0.is_materialized
    assert not loaded.samples[0].is_decoded

    assert song.diff(loaded) == []
    assert b1 == loaded.to_bytes()

    # Lazy DPCM sample decodes cleanly on access
    pcm = loaded.samples[0].data
    assert len(pcm) == 32


def test_ftm_timing_grooves_and_effect_decoder() -> None:
    song = FTMSong(n_rows=8, speed=6, tempo=150, machine=0)
    song.grooves = {0: [4, 2]}
    # Row 0: speed 6 @ 60 Hz (0.1s)
    # Row 1: O00 -> groove 0: ticks 4 @ 60 Hz (4/60s)
    # Row 2: ticks 2 @ 60 Hz, F78 -> tempo 120 (48 Hz): 2/48s
    # Row 3: ticks 4 @ 48 Hz, C00 halt -> 4/48s
    song.set_effect(0, 1, 0, "O00")
    song.set_effect(0, 2, 0, "F78")
    song.set_effect(0, 3, 0, "C00")

    rows = list(song.iter_playback_rows())
    assert len(rows) == 4
    assert [r.ticks for r in rows] == [6, 4, 2, 4]
    expected = (6 + 4) / 60.0 + (2 + 4) / 48.0
    assert song.get_duration() == pytest.approx(expected)

    assert song.decode_effect("F06").name == "speed"
    assert song.decode_effect("F96").name == "tempo"
    assert song.decode_effect("O00").name == "select_groove"


def test_ftm_damaged_header_and_edit_validation() -> None:
    damaged = b"FamiTracker Module\x40\x04\x00\x00"
    assert detect_format_from_bytes(damaged) == "ftm"
    assert not probe_bytes(damaged).supported

    song = FTMSong()
    with pytest.raises(ValueError):
        song.set_volume(0, 0, 0, 16)
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-8")
    with pytest.raises(TypeError):
        song.set_volume(0, 0, 0, False)  # type: ignore[arg-type]
