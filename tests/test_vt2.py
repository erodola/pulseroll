"""Comprehensive unit tests for Vortex Tracker II (.vt2) reading, editing, timing, and writing."""

from __future__ import annotations

import io

import pytest

from pulseroll import (
    DEFAULT_VT2_CHIP_FREQ,
    DEFAULT_VT2_INT_FREQ,
    Effect,
    FormatError,
    Track,
    VT2Ornament,
    VT2Sample,
    VT2SampleLine,
    VT2Song,
    detect_format_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.formats.vt2 import (
    decode_vt2_effect,
    is_damaged_vt2,
    is_valid_vt2,
)


def test_vt2_probe_rejects_generic_ini_and_binary_garbage() -> None:
    # Generic .ini files must NEVER be misidentified as .vt2
    for generic_ini in (
        b"[Module]\r\nFoo=Bar\r\nBaz=123\r\n",
        b"[Settings]\nVersion=1.0\nTitle=NotVT2\n",
        b"[Module]\nTitle=NoVT2Flag\nPlayOrder=0\n",
        b"[Module]\x00VortexTrackerII=1\nPlayOrder=0\n",
    ):
        assert not is_valid_vt2(generic_ini)
        assert not is_damaged_vt2(generic_ini)
        assert detect_format_from_bytes(generic_ini) is None
        pr = probe_bytes(generic_ini)
        assert not pr.supported and pr.detected_format is None

    # Truncated .vt2 with VortexTrackerII= fails Stage 1, caught by Stage 2 as damaged vt2
    damaged = b"[Module]\r\nVortexTrackerII=1\r\nTitle=CutOff\r\n"
    assert not is_valid_vt2(damaged)
    assert is_damaged_vt2(damaged)
    pr_d = probe_bytes(damaged)
    assert pr_d.detected_format == "vt2" and not pr_d.supported

    # Valid .vt2 passes Stage 1 and reports rich probe metadata
    song = VT2Song(n_rows=8, title="Demo", author="Author", speed=4, int_freq=48828)
    raw = song.to_bytes()
    assert is_valid_vt2(raw)
    assert detect_format_from_bytes(raw) == "vt2"
    pr = probe_bytes(raw)
    assert pr.supported and pr.detected_format == "vt2" and pr.loader == "VT2Song"
    assert pr.metadata["title"] == "Demo"
    assert pr.metadata["author"] == "Author"
    assert pr.metadata["speed"] == 4
    assert pr.metadata["int_freq"] == 48828
    assert pr.metadata["is_turbosound"] is False
    assert pr.metadata["n_channels"] == 3


def test_vt2_roundtrip_samples_ornaments_patterns_and_helpers() -> None:
    song = VT2Song(n_rows=8, title="AY Test", author="Composer", speed=3, int_freq=50000, note_table=2)
    song.show_info = True
    song.info = "First line\nSecond line"
    song.order_colors = [1, 3]
    song.extra_metadata = {"CustomKey": "CustomVal"}

    song.ornaments = [
        VT2Ornament(index=1, values=[0, 3, 7, 12], loop=1),
        VT2Ornament(index=5, values=[-12, 0], loop=0),
    ]
    song.instruments = [
        VT2Sample(
            index=1,
            lines=[
                VT2SampleLine(tone=True, tone_shift=0x10, tone_accum=True, volume=15, volume_slide=0),
                VT2SampleLine(tone=True, noise=True, noise_or_env_shift=-8, noise_or_env_accum=True, volume=12, volume_slide=-1),
                VT2SampleLine(envelope=True, tone_shift=-0x20, noise_or_env_shift=7, volume=0, volume_slide=1),
            ],
            loop=1,
        ),
        VT2Sample(index=31, lines=[VT2SampleLine(tone=True, volume=15)], loop=0),
    ]

    # Add a second pattern with a DIFFERENT length (4 rows vs 8 rows!)
    song.subsong.orders.append_order([1, 1, 1])
    song.subsong.restart_order = 1
    for ch in range(3):
        song.subsong.tracks[ch][1] = Track(4)

    song.set_note(0, 0, 0, "C-1", instrument=0, volume=15, effect="1.04")
    song.set_note(0, 1, 1, "B-8", instrument=30, volume=12, effect="B..6")
    song.set_note(0, 2, 2, "off")
    song.set_note(1, 0, 0, "A-4", instrument=0, effect="6032")

    # Row-level envelope/noise & cell-level envelope/ornament helpers
    song.set_row_envelope(0, 0, 0x02A0)
    song.set_row_noise(0, 0, 19)
    song.set_cell_envelope(0, 0, 0, 0x0E)
    song.set_cell_ornament(0, 0, 0, 5)
    assert song.get_row_envelope(0, 0) == 0x02A0
    assert song.get_row_noise(0, 0) == 19
    assert song.get_cell_envelope(0, 0, 0) == 0x0E
    assert song.get_cell_ornament(0, 0, 0) == 5

    # Timing: order 0 (8 rows: row 0 = 3 ticks, rows 1..7 = 6 ticks due to B..6 on row 1) + order 1 (4 rows * 6 ticks)
    rows = list(song.iter_playback_rows())
    assert len(rows) == 12
    assert [r.ticks for r in rows] == [3] + [6] * 11
    assert song.get_duration() == pytest.approx((3 + 11 * 6) / 50.0)

    # Effect decoding & dot-notation coercion
    info = song.decode_effect("B..6")
    assert info.name == "set_speed" and info.value == 6
    assert decode_vt2_effect(Effect("92", 0x10)).name == "envelope_slide_down"
    song.set_effect(0, 3, 0, "1005")
    song.set_effect(0, 3, 0, "")  # clears effect slot (Song contract parity)
    assert song.get_cell(0, 3, 0).effects == ()

    raw1 = song.to_bytes()
    reloaded = load_song(io.BytesIO(raw1), filename="demo.vt2")
    assert isinstance(reloaded, VT2Song)
    assert reloaded.info == "First line\nSecond line"
    assert reloaded.order_colors == [1, 3]
    assert reloaded.extra_metadata == {"CustomKey": "CustomVal"}
    assert reloaded.get_cell(0, 1, 1).instrument == 30  # sample 'V' (31 -> 0-based 30)
    assert reloaded.get_cell(0, 2, 2).note == "off"
    assert reloaded.get_row_envelope(0, 0) == 0x02A0
    assert reloaded.get_row_noise(0, 0) == 19
    assert reloaded.get_cell_envelope(0, 0, 0) == 0x0E
    assert reloaded.get_cell_ornament(0, 0, 0) == 5
    assert song.diff(reloaded) == []
    assert raw1 == reloaded.to_bytes()


def test_vt2_turbosound_dual_chip_and_diff() -> None:
    chip1 = VT2Song(n_rows=4, title="Chip 1", speed=3, int_freq=50000)
    chip1.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    chip2 = VT2Song(n_rows=4, title="Chip 2", speed=3, int_freq=50000)
    chip2.set_note(0, 0, 0, "G-4", instrument=0, volume=14)
    chip1.second_chip = chip2

    assert chip1.is_turbosound
    raw = chip1.to_bytes()
    pr = probe_bytes(raw)
    assert pr.supported and pr.metadata["is_turbosound"] is True and pr.metadata["n_channels"] == 6

    loaded = load_song_from_bytes(raw)
    assert isinstance(loaded, VT2Song)
    assert loaded.is_turbosound and loaded.second_chip is not None
    assert loaded.second_chip.title == "Chip 2"
    assert loaded.second_chip.get_cell(0, 0, 0).note == "G-4"
    assert chip1.diff(loaded) == []
    assert raw == loaded.to_bytes()

    # Modifying second_chip is detected by song.diff()!
    edited = loaded.copy()
    assert edited.second_chip is not None
    edited.second_chip.set_note(0, 0, 0, "A-4")
    diffs = loaded.diff(edited)
    assert any(d.section.startswith("second_chip.") and d.field == "note" for d in diffs)


def test_vt2_validation_parity_and_error_handling() -> None:
    song = VT2Song(n_rows=4)
    assert song.chip_freq == DEFAULT_VT2_CHIP_FREQ
    assert song.int_freq == DEFAULT_VT2_INT_FREQ

    with pytest.raises(NotImplementedError):
        song.add_subsong("second")

    # Property setters sync subsong timing and reject bool / invalid ranges
    song.int_freq = 48828
    assert song.subsong.tick_hz == pytest.approx(48.828)
    song.speed = 6
    assert song.subsong.speeds == [6]
    with pytest.raises(TypeError):
        song.speed = True
    with pytest.raises(TypeError):
        song.int_freq = False
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-0")  # VT2 min note is C-1
    with pytest.raises(ValueError):
        song.set_effect(0, 0, 0, "ZZ12")

    # Save-time validation always raises FormatError
    bad_title = song.copy()
    bad_title.title = "Line1\nLine2"
    with pytest.raises(FormatError):
        bad_title.to_bytes()

    bad_ord = song.copy()
    bad_ord.subsong.orders.set(0, 1, 2)  # diverged channel pattern index
    with pytest.raises(FormatError, match="same pattern"):
        bad_ord.to_bytes()

    bad_info = song.copy()
    bad_info.info = "Sneaky [/Info] injection"
    with pytest.raises(FormatError):
        bad_info.to_bytes()

    bad_ts = song.copy()
    inner = VT2Song(n_rows=4)
    inner.second_chip = VT2Song(n_rows=4)
    with pytest.raises(ValueError, match="Nested"):
        bad_ts.second_chip = inner
    bad_ts._second_chip = inner
    with pytest.raises(FormatError, match="Nested TurboSound"):
        bad_ts.to_bytes()

    # Corrupt pattern lines / invalid sections raise FormatError cleanly
    with pytest.raises(FormatError):
        load_song_from_bytes(b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n[Pattern0]\nshort_line\n")
    with pytest.raises(FormatError):
        load_song_from_bytes(b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n[Info]\nunterminated\n")
