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
    assert len(reloaded.ornaments) == 15
    assert reloaded.ornaments[0] == song.ornaments[0]
    assert reloaded.ornaments[4] == song.ornaments[1]
    assert len(reloaded.instruments) == 31
    assert reloaded.instruments[0] == song.instruments[0]
    assert reloaded.instruments[30] == song.instruments[1]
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
    bad_info.info = "Line 1\n[/Info]\nLine 2"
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


def test_vt2_ascii_digit_and_huge_int_bounds() -> None:
    base_pat = "[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
    huge = "9" * 5000

    # Non-ASCII Unicode superscripts and huge digit strings must raise FormatError (never raw ValueError)
    bad_payloads = [
        f"[Module]\nVortexTrackerII=1\nSpeed=\u00b2\nPlayOrder=0\n{base_pat}".encode("utf-8"),
        f"[Module]\nVortexTrackerII=1\nIntFreq=\u00b2\nPlayOrder=0\n{base_pat}".encode("utf-8"),
        f"[Module]\nVortexTrackerII=1\nChipFreq=\u00b2\nPlayOrder=0\n{base_pat}".encode("utf-8"),
        f"[Module]\nVortexTrackerII=1\nNoteTable=\u00b2\nPlayOrder=0\n{base_pat}".encode("utf-8"),
        f"[Module]\nVortexTrackerII=1\nPlayOrder=\u00b2\n{base_pat}".encode("utf-8"),
        f"[Module]\nVortexTrackerII=1\nColors=\u00b2\nPlayOrder=0\n{base_pat}".encode("utf-8"),
        "[Module]\nVortexTrackerII=1\nPlayOrder=0\n[Pattern\u00b2]\n....|..|--- .... ....|--- .... ....|--- .... ....\n".encode("utf-8"),
        f"[Module]\nVortexTrackerII=1\nSpeed={huge}\nPlayOrder=0\n{base_pat}".encode("ascii"),
        f"[Module]\nVortexTrackerII=1\nIntFreq={huge}\nPlayOrder=0\n{base_pat}".encode("ascii"),
        f"[Module]\nVortexTrackerII=1\nChipFreq={huge}\nPlayOrder=0\n{base_pat}".encode("ascii"),
        f"[Module]\nVortexTrackerII=1\nPlayOrder={huge}\n{base_pat}".encode("ascii"),
        f"[Module]\nVortexTrackerII=1\nColors={huge}\nPlayOrder=0\n{base_pat}".encode("ascii"),
        f"[Module]\nVortexTrackerII=1\nPlayOrder=0\n[Pattern{huge}]\n....|..|--- .... ....|--- .... ....|--- .... ....\n".encode("ascii"),
    ]
    for payload in bad_payloads:
        with pytest.raises(FormatError):
            load_song_from_bytes(payload)


def test_vt2_envelope_as_note_tables_and_whitespace() -> None:
    # 1. Leading/trailing spaces (49-char " C-2|..." rows) and "---"/"..." empty env tokens
    text = (
        "[Module]\r\n"
        "VortexTrackerII=1\r\n"
        "NoteTable=2\r\n"
        "PlayOrder=0\r\n"
        "\r\n"
        "[Pattern0]\r\n"
        " C-2|..|C-4 1... ....|--- .... ....|--- .... ....  \r\n"
        "---|..|--- .... ....|--- .... ....|--- .... ....\r\n"
        "...|..|--- .... ....|--- .... ....|--- .... ....\r\n"
    )
    song = load_song_from_bytes(text.encode("ascii"))
    assert isinstance(song, VT2Song)
    assert song.get_row_envelope(0, 0) == round(0x0688 / 16.0)  # NoteTable=2 (ASM/PSC) C-2 (idx 12) = 0x0688
    assert song.get_row_envelope(0, 1) == 0
    assert song.get_row_envelope(0, 2) == 0

    # 2. Verify all 5 exact note tables produce distinct period values for C-1 (idx 0) / D-1 (idx 2)
    expected_c1 = {
        0: round(0x0C22 / 16.0),
        1: round(0x0EF8 / 16.0),
        2: round(0x0D10 / 16.0),
        3: round(0x0CDA / 16.0),
        4: round(2880 / 16.0),
    }
    expected_d1 = {
        0: round(0x0ACF / 16.0),
        1: round(0x0D60 / 16.0),
        2: round(0x0BA4 / 16.0),
        3: round(0x0B73 / 16.0),
        4: round(2560 / 16.0),
    }
    for tbl in range(5):
        raw = (
            f"[Module]\nVortexTrackerII=1\nNoteTable={tbl}\nPlayOrder=0\n"
            "[Pattern0]\n"
            "C-1|..|--- .... ....|--- .... ....|--- .... ....\n"
            "D-1|..|--- .... ....|--- .... ....|--- .... ....\n"
        ).encode("ascii")
        s = load_song_from_bytes(raw)
        assert isinstance(s, VT2Song)
        assert s.get_row_envelope(0, 0) == expected_c1[tbl]
        assert s.get_row_envelope(0, 1) == expected_d1[tbl]


def test_vt2_omitted_playorder_pattern_allocated_64_rows() -> None:
    raw = (
        "[Module]\n"
        "VortexTrackerII=1\n"
        "Speed=3\n"
        "PlayOrder=0,2\n"
        "\n"
        "[Pattern0]\n"
        "....|..|C-4 1... ....|--- .... ....|--- .... ....\n"
        "....|..|--- .... ....|--- .... ....|--- .... ....\n"
        "....|..|--- .... ....|--- .... ....|--- .... ....\n"
        "....|..|--- .... ....|--- .... ....|--- .... ....\n"
    ).encode("ascii")
    song = load_song_from_bytes(raw)
    assert isinstance(song, VT2Song)
    for ch in range(3):
        tr2 = song.get_track(ch, 2)
        assert tr2 is not None and tr2.n_rows == 64
    # Omitted IntFreq= defaults to Pentagon 128K 48.828 Hz (48_828 mHz): (4 + 64) rows * 3 ticks / 48.828 Hz
    assert song.int_freq == 48_828
    assert song.get_duration() == pytest.approx((4 + 64) * 3 / 48.828)
    reloaded = load_song_from_bytes(song.to_bytes())
    assert isinstance(reloaded, VT2Song)
    assert reloaded.get_duration() == pytest.approx(song.get_duration())


def test_vt2_probe_bom_straddling_utf8_long_header_nul_and_info_module() -> None:
    # 1. UTF-8 BOM + multi-byte Cyrillic character straddling byte 8192 inside [Module]
    prefix = b"\xef\xbb\xbf[Module]\nVortexTrackerII=1\nTitle="
    pad_len = 8191 - len(prefix)
    straddle = prefix + (b"A" * pad_len) + "Я".encode("utf-8") + (
        b"\nPlayOrder=0\n[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
    )
    assert is_valid_vt2(straddle)
    pr = probe_bytes(straddle)
    assert pr.supported and pr.detected_format == "vt2"
    loaded = load_song_from_bytes(straddle)
    assert isinstance(loaded, VT2Song)
    assert loaded.title.endswith("Я")

    # 2. >8192-byte [Module] header (VortexTrackerII= after 8192 bytes)
    long_hdr = (
        "[Module]\nTitle=" + ("X" * 9000) + "\nVortexTrackerII=1\nPlayOrder=0\n"
        "[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
    ).encode("ascii")
    assert is_valid_vt2(long_hdr)
    assert probe_bytes(long_hdr).detected_format == "vt2"

    # 3. Late NUL byte anywhere in payload rejected by probe
    late_nul = (
        "[Module]\nVortexTrackerII=1\nPlayOrder=0\n"
        "[Pattern0]\n" + ("....|..|--- .... ....|--- .... ....|--- .... ....\n" * 200)
    ).encode("ascii") + b"\x00"
    assert not is_valid_vt2(late_nul)
    assert not probe_bytes(late_nul).supported

    # 4. [Module] inside [Info]...[/Info] must NOT trigger TurboSound detection
    info_mod = (
        "[Module]\n"
        "VortexTrackerII=1\n"
        "PlayOrder=0\n"
        "[Pattern0]\n"
        "....|..|--- .... ....|--- .... ....|--- .... ....\n"
        "[Info]\n"
        "Note: not a second chip!\n"
        "[Module]\n"
        "[/Info]\n"
    ).encode("ascii")
    pr_info = probe_bytes(info_mod)
    assert pr_info.supported and pr_info.detected_format == "vt2"
    assert pr_info.metadata["is_turbosound"] is False
    assert pr_info.metadata["n_channels"] == 3
    s_info = load_song_from_bytes(info_mod)
    assert isinstance(s_info, VT2Song)
    assert s_info.second_chip is None
    assert "[Module]" in s_info.info


def test_vt2_spec_bounds_metadata_and_second_chip_info() -> None:
    # 1. 32-bit signed Colors=, 255-step ornaments (-128..127), duplicate [Pattern0] cleanup
    orn_vals = ",".join(["-128", "L0", "127"] + ["1"] * 252)
    raw = (
        "[Module]\n"
        "VortexTrackerII=1\n"
        "IntFreq=100\n"
        "ChipFreq=100000000\n"
        "Colors=-2147483648,-1,0,16777215,2147483647\n"
        "PlayOrder=0\n"
        "\n"
        "[Ornament1]\n"
        f"{orn_vals}\n"
        "\n"
        "[Pattern0]\n"
        "1234|1F|C-4 1234 ....|--- .... ....|--- .... ....\n"
        "\n"
        "[Pattern0]\n"
        "....|..|D-4 1... ....|--- .... ....|--- .... ....\n"
    ).encode("ascii")
    song = load_song_from_bytes(raw)
    assert isinstance(song, VT2Song)
    assert song.order_colors == [-2147483648, -1, 0, 16777215, 2147483647]
    assert len(song.ornaments) == 15 and len(song.ornaments[0].values) == 255
    assert song.ornaments[0].loop == 1
    assert len(song.instruments) == 31
    # Duplicate [Pattern0] must have purged stale env/noise and cell_env_orn
    assert song.pattern_env_noise == {}
    assert song.cell_env_orn == {}
    assert song.get_cell(0, 0, 0).note == "D-4"
    # Round-trip preserves 32-bit signed colors and 255-step ornament
    rt = load_song_from_bytes(song.to_bytes())
    assert isinstance(rt, VT2Song)
    assert rt.order_colors == song.order_colors
    assert len(rt.ornaments) == 15
    assert rt.ornaments[0] == song.ornaments[0]

    # 2. Edit-time bounds on VT2SampleLine / VT2Sample / VT2Ornament
    with pytest.raises(TypeError):
        VT2SampleLine(tone_shift=True)
    with pytest.raises(ValueError):
        VT2SampleLine(volume=16)
    with pytest.raises(ValueError):
        VT2Ornament(index=1, values=[0] * 256)
    with pytest.raises(ValueError):
        VT2Ornament(index=1, values=[128])
    with pytest.raises(ValueError):
        VT2Ornament(index=1, values=[-129])
    with pytest.raises(TypeError):
        VT2Sample(index=1, lines=["bad"])  # type: ignore[list-item]

    # 3. Empty header key & extra_metadata injection guards
    with pytest.raises(FormatError):
        load_song_from_bytes(b"[Module]\nVortexTrackerII=1\n=bad\nPlayOrder=0\n[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n")
    for bad_meta in ({"": "v"}, {"Bad=Key": "v"}, {"Bad\nKey": "v"}, {"Title": "dup"}, {"Custom": "a\nb"}):
        s_bad = VT2Song(n_rows=2)
        s_bad.extra_metadata = bad_meta
        with pytest.raises(FormatError):
            s_bad.to_bytes()

    # 4. Strict Noise=DEC sample shift parsing rejects hex digits
    dec_bad = (
        "[Module]\nVortexTrackerII=1\nNoise=DEC\nPlayOrder=0\n"
        "[Sample1]\nTne +000_ +0A_ F_\n"
        "[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
    ).encode("ascii")
    with pytest.raises(FormatError):
        load_song_from_bytes(dec_bad)

    # 5. second_chip.show_info and second_chip.info preserved on save/load
    ts = VT2Song(n_rows=2)
    chip2 = VT2Song(n_rows=2)
    chip2.show_info = True
    chip2.info = "Second chip credits"
    ts.second_chip = chip2
    ts_rt = load_song_from_bytes(ts.to_bytes())
    assert isinstance(ts_rt, VT2Song)
    assert ts_rt.second_chip is not None
    assert ts_rt.second_chip.show_info is True
    assert ts_rt.second_chip.info == "Second chip credits"


def test_vt2_save_time_format_error_parity() -> None:
    # Corrupted fields must raise FormatError (never ValueError/TypeError/AttributeError)
    s1 = VT2Song(n_rows=2)
    s1.pattern_env_noise = {0: {0: (True, 0)}}  # type: ignore[dict-item]
    with pytest.raises(FormatError):
        s1.to_bytes()

    s2 = VT2Song(n_rows=2)
    s2.pattern_env_noise = {0: {5: (10, 0)}}  # row >= pat_len
    with pytest.raises(FormatError):
        s2.to_bytes()

    s3 = VT2Song(n_rows=2)
    s3.cell_env_orn = {(0, 0, 0): (16, 0)}  # env > 15
    with pytest.raises(FormatError):
        s3.to_bytes()

    s4 = VT2Song(n_rows=2)
    s4.cell_env_orn = {(0, 5, 0): (1, 1)}  # row >= pat_len
    with pytest.raises(FormatError):
        s4.to_bytes()

    s5 = VT2Song(n_rows=2)
    s5.subsong.tracks[0][0] = "not-a-track"  # type: ignore[assignment]
    with pytest.raises(FormatError):
        s5.to_bytes()

    s6 = VT2Song(n_rows=2)
    s6.subsong.tracks[1][0] = Track(4)  # mismatched channel track length
    with pytest.raises(FormatError, match="mismatched"):
        s6.to_bytes()

    s7 = VT2Song(n_rows=2)
    s7._int_freq = 50  # below 100 mHz minimum
    with pytest.raises(FormatError):
        s7.to_bytes()


def test_vt2_bulk_editing_and_variable_pattern_lengths() -> None:
    # 1. Sparse 1-based VT2Sample compaction in remove_unused_instruments()
    song = VT2Song(n_rows=4)
    song.instruments = [
        VT2Sample(index=2, lines=[VT2SampleLine(volume=15)]),
        VT2Sample(index=5, lines=[VT2SampleLine(volume=10)]),
        VT2Sample(index=10, lines=[VT2SampleLine(volume=8)]),
    ]
    # 0-based cell instruments: 1 -> Sample2, 9 -> Sample10; Sample5 (idx 4) is unused
    song.set_note(0, 0, 0, "C-4", instrument=1)
    song.set_note(0, 1, 1, "E-4", instrument=9)
    remap = song.remove_unused_instruments()
    assert remap == {1: 0, 9: 1}
    assert len(song.instruments) == 31
    assert [s.index for s in song.instruments] == list(range(1, 32))
    assert song.instruments[0].lines[0].volume == 15
    assert song.instruments[1].lines[0].volume == 8
    assert all(s == VT2Sample(index=i + 1) for i, s in enumerate(song.instruments[2:], start=2))
    assert song.get_cell(0, 0, 0).instrument == 0
    assert song.get_cell(0, 1, 1).instrument == 1
    rt_comp = load_song_from_bytes(song.to_bytes())
    assert isinstance(rt_comp, VT2Song)
    assert len(rt_comp.instruments) == 31
    assert song.diff(rt_comp) == []
    assert rt_comp.to_bytes() == song.to_bytes()

    # 2. remove_unused_tracks() remaps/prunes pattern_env_noise and cell_env_orn
    s_trk = VT2Song(n_rows=4)
    for ch in range(3):
        s_trk.subsong.orders.set(0, ch, 3)
        s_trk.subsong.set_track(ch, 3, Track(4))
        s_trk.subsong.set_track(ch, 7, Track(4))
    s_trk.set_note(0, 1, 0, "A-4")
    s_trk.set_row_envelope(0, 1, 0x0200)
    s_trk.set_cell_envelope(0, 1, 0, 0xC)
    s_trk.set_cell_ornament(0, 1, 0, 2)
    s_trk.pattern_env_noise[7] = {0: (0x0100, 5)}
    s_trk.cell_env_orn[(7, 0, 0)] = (0x8, 1)

    t_map = s_trk.remove_unused_tracks()
    assert t_map[(0, 3)] == 0
    assert 7 not in s_trk.pattern_env_noise
    assert s_trk.pattern_env_noise == {0: {1: (0x0200, 0)}}
    assert s_trk.cell_env_orn == {(0, 1, 0): (0xC, 2)}

    # 3. Variable-length unallocated channel track allocation & read-only get_cell
    s_var = VT2Song(n_rows=4)
    s_var.subsong.orders.append_order([1, 1, 1])
    s_var.subsong.set_track(0, 1, Track(12))  # ch 1 & ch 2 unallocated for pattern 1
    assert s_var.get_cell(1, 10, 1).note == ""
    assert s_var.get_track(1, 1) is None  # read-only must not allocate
    s_var.set_note(1, 10, 1, "G-4")
    tr1 = s_var.get_track(1, 1)
    assert tr1 is not None and tr1.n_rows == 12
    assert load_song_from_bytes(s_var.to_bytes()).get_cell(1, 10, 1).note == "G-4"

    # 4. copy_track_from() supports variable length (1..256) on fresh patterns & enforces equal lengths
    src = VT2Song(n_rows=10)
    src.set_note(0, 8, 0, "F-4", instrument=0)
    src.set_cell_envelope(0, 8, 0, 0xA)
    src.set_cell_ornament(0, 8, 0, 3)

    dst = VT2Song(n_rows=4)
    with pytest.raises(ValueError, match="rows"):
        dst.copy_track_from(src, 0, 0, 2, 0)
    dst.copy_track_from(src, 0, 0, 2, 1)
    assert dst.get_track(2, 1) is not None and dst.get_track(2, 1).n_rows == 10  # type: ignore[union-attr]
    assert dst.cell_env_orn.get((1, 8, 2)) == (0xA, 3)

    # 5. clear_cell() and clear_channel_notes() clear cell_env_orn
    s_clr = VT2Song(n_rows=4)
    s_clr.set_note(0, 0, 0, "C-4", effect="B004")
    s_clr.set_cell_envelope(0, 0, 0, 0x8)
    s_clr.set_cell_ornament(0, 0, 0, 1)
    s_clr.clear_cell(0, 0, 0, preserve_global_effects=True)
    assert s_clr.get_cell(0, 0, 0).note == ""
    assert s_clr.get_cell(0, 0, 0).get_effect(0) == Effect("B0", 0x04)
    assert s_clr.get_cell_envelope(0, 0, 0) == 0
    assert s_clr.get_cell_ornament(0, 0, 0) is None

    s_clr.set_note(0, 2, 1, "E-4")
    s_clr.set_cell_envelope(0, 2, 1, 0xC)
    s_clr.clear_channel_notes(1)
    assert s_clr.get_cell(0, 2, 1).note == ""
    assert s_clr.get_cell_envelope(0, 2, 1) == 0


def test_vt2_nested_diff_coordinates_and_max_differences() -> None:
    a = VT2Song(n_rows=4)
    a.title = "Song A"
    a.second_chip = VT2Song(n_rows=4)
    a.second_chip.set_note(0, 0, 0, "C-4")
    a.second_chip.set_note(0, 1, 1, "E-4")
    a.second_chip.set_note(0, 2, 2, "G-4")

    b = a.copy()
    b.title = "Song B"
    assert b.second_chip is not None
    b.second_chip.set_note(0, 0, 0, "D-4")
    b.second_chip.set_note(0, 1, 1, "F-4")
    b.second_chip.set_note(0, 2, 2, "A-4")

    diffs = a.diff(b)
    cell_diffs = [d for d in diffs if d.section == "second_chip.cell"]
    assert len(cell_diffs) == 3
    rendered = str(cell_diffs[0])
    assert "second_chip.cell" in rendered
    assert "subsong 0" in rendered and "channel 0" in rendered and "track 0" in rendered and "row 0" in rendered

    # max_differences must be enforced strictly across nested second_chip diffing
    capped = a.diff(b, max_differences=2)
    assert len(capped) == 2


def test_vt2_v092_wave1_audit_regressions() -> None:
    # 1. Inline [/Info] inside [Info] block round-trips cleanly; standalone [/Info] line rejected
    raw_inline = (
        b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n"
        b"[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
        b"[Info]\nSee tag [/Info] in text\n[/Info]\n"
    )
    s_inline = load_song_from_bytes(raw_inline)
    assert isinstance(s_inline, VT2Song)
    assert s_inline.info == "See tag [/Info] in text"
    rt_inline = load_song_from_bytes(s_inline.to_bytes())
    assert isinstance(rt_inline, VT2Song)
    assert rt_inline.info == s_inline.info
    assert rt_inline.to_bytes() == s_inline.to_bytes()

    # 2. Pattern Ornament=0 ('..0.' / '1F0F') preserved distinctly from unset '.' ('....')
    raw_orn0 = (
        b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n"
        b"[Pattern0]\n"
        b"....|..|C-4 1F0F ....|--- ..0. ....|--- .... ....\n"
    )
    s_orn0 = load_song_from_bytes(raw_orn0)
    assert isinstance(s_orn0, VT2Song)
    assert s_orn0.get_cell_ornament(0, 0, 0) == 0
    assert s_orn0.get_cell_ornament(0, 0, 1) == 0
    assert s_orn0.get_cell_ornament(0, 0, 2) is None
    saved_orn0 = s_orn0.to_bytes().decode("utf-8")
    assert "C-4 1F0F ....|--- ..0. ....|--- .... ...." in saved_orn0
    rt_orn0 = load_song_from_bytes(saved_orn0.encode("utf-8"))
    assert isinstance(rt_orn0, VT2Song)
    assert rt_orn0.get_cell_ornament(0, 0, 0) == 0
    assert rt_orn0.get_cell_ornament(0, 0, 1) == 0
    assert rt_orn0.get_cell_ornament(0, 0, 2) is None
    assert rt_orn0.to_bytes() == saved_orn0.encode("utf-8")

    # 3. Canonical Tne/tne sample flags emitted on save
    s_flags = VT2Song(n_rows=2)
    s_flags.instruments = [
        VT2Sample(
            index=1,
            lines=[
                VT2SampleLine(tone=True, noise=False, envelope=False, volume=15),
                VT2SampleLine(tone=False, noise=True, envelope=True, volume=8),
                VT2SampleLine(tone=False, noise=False, envelope=False, volume=0),
            ],
            loop=0,
        )
    ]
    text_flags = s_flags.to_bytes().decode("utf-8")
    assert "Tne +000_ +00_ F_ L" in text_flags
    assert "tNE +000_ +00_ 8_" in text_flags
    assert "tne +000_ +00_ 0_" in text_flags

    # 4. Strict pattern delimiters and strict sample lines reject corruption
    bad_pat_delim = (
        b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n"
        b"[Pattern0]\n....X..XC-4X1..FX....X---X....X....X---X....X....\n"
    )
    with pytest.raises(FormatError):
        load_song_from_bytes(bad_pat_delim)

    bad_pat_space = (
        b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n"
        b"[Pattern0]\n....|..|C-4X1..FX....|--- .... ....|--- .... ....\n"
    )
    with pytest.raises(FormatError):
        load_song_from_bytes(bad_pat_space)

    for bad_smp_line in (
        b"Tne +000_ +00_ -123_\n",
        b"Tne garbage +000_ +00_ F_\n",
        b"Tne +000_ +00_ F_ EXTRA\n",
    ):
        raw_bad_smp = (
            b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n[Sample1]\n"
            + bad_smp_line
            + b"[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
        )
        with pytest.raises(FormatError):
            load_song_from_bytes(raw_bad_smp)

    # 5. Leading/trailing whitespace preserved in Title, Author, extra_metadata
    s_ws = VT2Song(n_rows=2, title="  Spaced Title  ", author="  Spaced Author  ")
    s_ws.extra_metadata = {"Custom": "  keep spaces  "}
    rt_ws = load_song_from_bytes(s_ws.to_bytes())
    assert isinstance(rt_ws, VT2Song)
    assert rt_ws.title == "  Spaced Title  "
    assert rt_ws.author == "  Spaced Author  "
    assert rt_ws.extra_metadata == {"Custom": "  keep spaces  "}
    assert s_ws.diff(rt_ws) == []

    # 6. probe_vt2 rejects >2 [Module] blocks, corrupt 2nd chip, and missing PlayOrder+patterns
    pat_blk = b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n[Pattern0]\n....|..|--- .... ....|--- .... ....|--- .... ....\n"
    three_chips = pat_blk + b"\n" + pat_blk + b"\n" + pat_blk
    assert not probe_bytes(three_chips).supported

    corrupt_chip2 = pat_blk + b"\n[Module]\nTitle=MissingFlag\nPlayOrder=0\n"
    assert not probe_bytes(corrupt_chip2).supported

    no_po_no_pat = b"[Module]\nVortexTrackerII=1\n[Sample1]\nTne +000_ +00_ F_ L\n"
    assert not probe_bytes(no_po_no_pat).supported

    # 7. Direct Cell mutation Effect("00", 0) rejected cleanly on save & E#4/B#4 rejected on load
    s_fx00 = VT2Song(n_rows=2)
    s_fx00.get_cell_raw(0, 0, 0).effects = (Effect("00", 0),)
    with pytest.raises(FormatError, match="Effect"):
        s_fx00.to_bytes()

    for bad_note in (b"E#4", b"B#4"):
        raw_bad_note = (
            b"[Module]\nVortexTrackerII=1\nPlayOrder=0\n"
            b"[Pattern0]\n....|..|" + bad_note + b" .... ....|--- .... ....|--- .... ....\n"
        )
        with pytest.raises(FormatError):
            load_song_from_bytes(raw_bad_note)




# regression #221
def test_221_vt2_canonical_sections_and_info_crlf() -> None:
    vt2 = VT2Song(n_rows=4, title="FreshVT2")
    vt2.show_info = True
    vt2.info = "Line A\nLine B\nLine C"
    raw = vt2.to_bytes()
    text = raw.decode("utf-8")

    # All [Ornament1..15] and [Sample1..31] sections emitted for VT2 & Arkos Tracker 3 compatibility
    for i in range(1, 16):
        assert f"[Ornament{i}]\r\n" in text
    for i in range(1, 32):
        assert f"[Sample{i}]\r\n" in text

    # Zero bare LF anywhere in the serialized file, including inside [Info]...[/Info]
    assert "\n" not in text.replace("\r\n", "")
    assert "[Info]\r\nLine A\r\nLine B\r\nLine C\r\n[/Info]\r\n" in text

    rt = load_song_from_bytes(raw, filename="fresh.vt2")
    assert isinstance(rt, VT2Song)
    assert rt.info == "Line A\nLine B\nLine C"
    assert rt.to_bytes() == raw


