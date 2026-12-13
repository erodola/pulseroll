"""Comprehensive unit tests for AHX (.ahx) and HivelyTracker (.hvl) (Issues #14-#17)."""

from __future__ import annotations

import pytest

from pulseroll import (
    AHXInstrument,
    AHXSong,
    Effect,
    HVLSong,
    PListEntry,
    Track,
    detect_format_from_bytes,
    load_song_from_bytes,
    probe_bytes,
)


def _make_inst(name: str, *, is_hvl: bool) -> AHXInstrument:
    return AHXInstrument(
        name=name,
        volume=64,
        wave_length=3,
        envelope_a_frames=2,
        envelope_a_volume=64,
        envelope_d_frames=4,
        envelope_d_volume=48,
        envelope_s_frames=8,
        envelope_r_frames=6,
        envelope_r_volume=0,
        filter_lower=4,
        filter_upper=48,
        filter_speed=35,  # exercises bit 5 split across header bytes 1 & 12!
        square_lower=16,
        square_upper=48,
        square_speed=2,
        vibrato_delay=4,
        vibrato_depth=3,
        vibrato_speed=5,
        hardcut_release=True,
        hardcut_release_frames=2,
        plist_speed=2,
        plist=[
            PListEntry(note=12, fixed=True, waveform=2, fx0=0, fx0_param=0x12, fx1=12, fx1_param=0x40),
            PListEntry(note=0, fixed=False, waveform=3, fx0=7 if is_hvl else 15, fx0_param=0x03, fx1=0, fx1_param=0),
        ],
    )


def test_ahx_roundtrip_transposes_shared_pool_and_byte_stability() -> None:
    song = AHXSong(n_rows=16, title="Amiga Chip", speed_multiplier=2)
    song.instruments = [_make_inst("Lead", is_hvl=False)]
    song.track_pool[1] = Track(16)
    song.orders.set(0, 0, 1)
    song.orders.set(0, 1, 1)
    song.orders.set_transpose(0, 1, 7)
    song.orders.append_order([1, 0, 0, 0], transposes=[-12, 0, 0, 0])
    song.add_subsong(start_order=1)

    song.set_note(0, 0, 0, "C-3", instrument=0, effect="C30")
    song.set_effect(0, 4, 0, "F04")

    b1 = song.to_bytes()
    assert b1[:4] == b"THX\x01"
    assert detect_format_from_bytes(b1) == "ahx"
    pr = probe_bytes(b1)
    assert pr.supported and pr.detected_format == "ahx"
    assert pr.metadata["speed_multiplier"] == 2
    assert pr.metadata["n_subsongs"] == 2

    loaded = load_song_from_bytes(b1)
    assert isinstance(loaded, AHXSong)
    assert loaded.title == "Amiga Chip"
    assert loaded.orders.get_transpose(0, 1) == 7
    assert loaded.orders.get_transpose(1, 0) == -12
    assert loaded.get_cell(0, 0, 0).instrument == 0  # 0-based in Python, 1-based on wire
    assert loaded.instruments[0].filter_speed == 35
    assert loaded.n_subsongs == 2
    assert loaded.subsongs[1].start_order == 1

    assert song.diff(loaded) == []
    assert b1 == loaded.to_bytes()


def test_hvl_multichannel_two_fx_columns_and_byte_stability() -> None:
    song = HVLSong(n_channels=8, n_rows=16, title="Stereo HVL", speed_multiplier=3, mixgain=120, stereo_mode=3)
    song.instruments = [_make_inst("Stereo Saw", is_hvl=True)]
    song.track_pool[1] = Track(16)
    song.orders.set(0, 0, 1)
    song.orders.set(0, 7, 1)
    song.orders.set_transpose(0, 7, -5)

    song.set_note(0, 0, 0, "E-4", instrument=0, effect="780", column=0)
    song.set_effect(0, 0, 0, "C40", column=1)

    b1 = song.to_bytes()
    assert b1[:4] == b"HVL\x01"
    assert detect_format_from_bytes(b1) == "hvl"
    pr = probe_bytes(b1)
    assert pr.supported and pr.detected_format == "hvl"
    assert pr.metadata["n_channels"] == 8
    assert pr.metadata["mixgain"] == 120
    assert pr.metadata["stereo_mode"] == 3

    loaded = load_song_from_bytes(b1)
    assert isinstance(loaded, HVLSong)
    assert loaded.n_channels == 8
    assert loaded.get_cell(0, 0, 0).effects == (Effect("7", 0x80), Effect("C", 0x40))
    assert song.diff(loaded) == []
    assert b1 == loaded.to_bytes()


def test_ahx_hvl_timing_bcd_and_validation() -> None:
    song = AHXSong(n_rows=16, speed_multiplier=2)  # 100 Hz
    song.track_pool[1] = Track(16)
    song.track_pool[2] = Track(16)
    song.orders.set(0, 0, 1)
    song.orders.append_order([2, 0, 0, 0])

    # Order 0 row 1: D10 (BCD 10 -> jump to order 1 row 10!)
    song.set_effect(0, 1, 0, "D10")
    # Order 1 row 11: F00 halt!
    song.set_effect(1, 11, 0, "F00")

    rows = list(song.iter_playback_rows())
    assert [(r.order_idx, r.row) for r in rows] == [(0, 0), (0, 1), (1, 10), (1, 11)]
    # F00 on row (1, 11) sets speed to 0 and halts immediately (3 full rows * 6 ticks @ 100 Hz)
    assert song.get_duration() == pytest.approx(3 * 6 / 100.0)

    assert song.decode_effect("D10").value == 10
    assert song.decode_effect("B12").value == 12
    assert song.decode_effect("F00").name == "halt"

    # Edit-time validation parity
    with pytest.raises(NotImplementedError):
        song.set_volume(0, 0, 0, 32)
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-0")  # below C-1
    with pytest.raises(ValueError):
        song.set_note(0, 0, 1, "C-4")  # track 0 is immutable empty track
    with pytest.raises(ValueError):
        HVLSong(n_channels=3)
    with pytest.raises(ValueError):
        HVLSong(n_channels=17)

    # Damaged headers detected in Stage 2
    assert detect_format_from_bytes(b"THX\x01\x00") == "ahx"
    assert not probe_bytes(b"THX\x01\x00").supported
    assert detect_format_from_bytes(b"HVL\x01\x00") == "hvl"
    assert not probe_bytes(b"HVL\x01\x00").supported


def test_audit_regressions_ahx_hvl_multisubsong_timing_and_validation() -> None:
    from pulseroll import FormatError

    # 1. CRITICAL: remove_unused_tracks() on multi-subsong AHXSong/HVLSong must NOT raise KeyError!
    s = AHXSong(n_rows=16)
    s.track_pool[3] = Track(16)
    s.orders.set(0, 0, 3)
    s.orders.append_order([3, 0, 0, 0])
    s.add_subsong(start_order=1)
    s.set_note(0, 0, 0, "C-3")
    remap = s.remove_unused_tracks()
    assert remap == {(None, 0): 0, (None, 3): 1}
    assert s.orders.get(0, 0) == 1
    assert s.orders.get(1, 0) == 1
    assert s.get_cell(0, 0, 0).note == "C-3"

    # 2. HIGH: Multi-subsong timing stops at n_orders instead of wrapping into subsong 0
    ms = AHXSong(n_rows=4, speed_multiplier=1)  # 50 Hz, 4 rows * 6 ticks = 0.48s per order
    ms.track_pool[1] = Track(4)
    ms.orders.set(0, 0, 1)
    for _ in range(3):
        ms.orders.append_order([1, 0, 0, 0])
    sub1 = ms.add_subsong(start_order=2)
    assert ms.get_duration(subsong=0) == pytest.approx(4 * 4 * 6 / 50.0)
    assert ms.get_duration(subsong=sub1) == pytest.approx(2 * 4 * 6 / 50.0)

    # 3. Cross-row 0xx + Bxx (>99 order jump) and Bxx + Dxx same-row precedence
    big = AHXSong(n_rows=4, speed_multiplier=1)
    big.track_pool[1] = Track(4)
    big.track_pool[2] = Track(4)
    big.orders.set(0, 0, 1)
    for _ in range(104):
        big.orders.append_order([2, 0, 0, 0])
    big.set_effect(0, 0, 0, "001")  # hundreds digit = 1 on row 0
    big.set_effect(0, 1, 0, "B03")  # jumps to order 103 (only 2 orders left: 103, 104)!
    rows_big = list(big.iter_playback_rows())
    assert [r.order_idx for r in rows_big] == [0, 0, 103, 103, 103, 103, 104, 104, 104, 104]

    # Same-row B05 then D02 -> D02 overwrites B05 to (order + 1, row 2)
    prec = AHXSong(n_rows=4, speed_multiplier=1)
    prec.track_pool[1] = Track(4)
    prec.track_pool[2] = Track(4)
    prec.track_pool[3] = Track(4)
    prec.orders.set(0, 0, 1)
    prec.orders.set(0, 1, 2)
    for _ in range(6):
        prec.orders.append_order([3, 0, 0, 0])
    prec.set_effect(0, 0, 0, "B05")
    prec.set_effect(0, 0, 1, "D02")
    prec_rows = list(prec.iter_playback_rows())
    assert (prec_rows[0].order_idx, prec_rows[0].row) == (0, 0)
    assert (prec_rows[1].order_idx, prec_rows[1].row) == (1, 2)

    # 4. Edit-time and save-time validation parity
    with pytest.raises(ValueError):
        ms.set_effect(0, 0, 0, "G01")  # non-hex code
    with pytest.raises(ValueError):
        ms.set_effect(0, 0, 0, "000")  # wire empty code
    with pytest.raises(ValueError):
        ms.orders.set(0, 0, 300)  # max_track_idx=255 on fresh AHXSong
    with pytest.raises(ValueError):
        ms.remove_subsong(0)
    with pytest.raises(ValueError):
        PListEntry(note=64)
    with pytest.raises(ValueError):
        AHXInstrument(filter_speed=64)

    # HVL-only PList FX (7 = pan) rejected on AHX save (not silently zeroed)
    bad_ahx = AHXSong(n_rows=4)
    bad_ahx.instruments = [AHXInstrument(name="HvlOnly", plist=[PListEntry(fx0=7, fx0_param=128)])]
    with pytest.raises(FormatError):
        bad_ahx.to_bytes()

    # Invalid HVL stereo_mode rejected on load
    hvl_raw = bytearray(HVLSong(n_channels=4, n_rows=4).to_bytes())
    hvl_raw[15] = 99
    with pytest.raises(FormatError):
        HVLSong.from_bytes(bytes(hvl_raw))

    # speed_multiplier property keeps sub.tick_hz synchronized
    ms.speed_multiplier = 3
    assert all(sub.tick_hz == pytest.approx(150.0) for sub in ms.subsongs)
