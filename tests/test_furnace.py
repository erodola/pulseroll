"""Comprehensive unit tests for Furnace (.fur) support (Issues #6-#9)."""

from __future__ import annotations

import io
import zlib

import pytest

from pulseroll import (
    C64Feature,
    Effect,
    FDSFeature,
    FMFeature,
    FMOperator,
    FormatError,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    GBFeature,
    GBHwSeqEntry,
    N163Feature,
    NESFeature,
    OPLDrumsFeature,
    RawFeatureBlock,
    SampleMapFeature,
    SNESFeature,
    WaveSynthFeature,
    as_pcm,
    detect_format_from_bytes,
    load_song,
    probe_bytes,
)
from pulseroll._binary import RawBlock


def _build_rich_furnace_song(*, compressed: bool = True) -> FurnaceSong:
    song = FurnaceSong(
        chips=[
            FurnaceChip(chip_id=0x83, channels=6, flags="clock=7670454\n"),
            FurnaceChip(chip_id=0x06, channels=5),
        ],
        n_rows=16,
        title="Synth Demo",
        author="Pulseroll",
        system="YM2612 + NES",
        tick_hz=60.0,
        speeds=(6, 4),
        compressed=compressed,
    )
    song.comment = "Multi-chip test song"
    song.grooves = [[5, 3], [4, 4, 2]]
    song.subsong.effect_columns = [4] * song.n_channels
    song.set_note(0, 0, 0, "C-4", instrument=0, volume=127, effect="0481", column=0)
    song.set_effect(0, 0, 0, "01..", column=1)  # command with omitted parameter
    song.set_effect(0, 0, 0, Effect("..", 0x55), column=2)  # param with omitted command
    song.set_note(0, 4, 1, "off")
    song.set_note(0, 8, 2, "release")
    song.set_note(0, 12, 3, "macro_release")
    song.set_note(0, 14, 4, "C--5", instrument=1)

    # Second subsong with custom timing
    sub1 = song.add_subsong("Ending")
    song.set_note(0, 0, 0, "E-5", instrument=0, subsong=sub1)
    song.set_effect(0, 3, 0, "FF00", subsong=sub1)  # halt at row 3

    # Instruments exercising all typed feature blocks + raw unknown feature preservation
    fm_inst = FurnaceInstrument(
        name="FM Brass",
        type=1,
        fm=FMFeature(
            alg=4,
            fb=5,
            fms=3,
            ams=1,
            operators=[
                FMOperator(enabled=True, mult=1, tl=20, ar=31, dr=10, sl=4, rr=7),
                FMOperator(enabled=True, mult=2, tl=0, ar=31, dr=8, sl=2, rr=6),
            ],
        ),
        macros=[FurnaceMacro(code=0, loop=1, release=255, flags=0x40, data=[-2, 0, 2])],
        op_macros={0: [FurnaceMacro(code=6, flags=0x00, data=[10, 15, 20])]},
        raw_features=[RawFeatureBlock(code=b"ZZ", raw=RawBlock.capture(b"ZZ", b"\xde\xad\xbe\xef"))],
    )
    chip_inst = FurnaceInstrument(
        name="Multi Feature",
        type=3,
        c64=C64Feature(flags1=0x04, flags2=0x01, attack=1, decay=4, sustain=10, release=3, duty=1024, cutoff_res=0x5100, extra_byte=0x10),
        gb=GBFeature(env_vol=12, env_dir=0, env_len=2, sound_len=64, flags=0x02, hw_seq=[GBHwSeqEntry(2, 4, 0)]),
        sample_map=SampleMapFeature(
            init_sample=0,
            flags=0x03,
            wave_len=32,
            sample_map=[(60, 0), (61, 0)] + [(0, 0xFFFF)] * 118,
        ),
        opl_drums=OPLDrumsFeature(fixed_freq=1, kick_freq=0x0520, snare_hat_freq=0x0550, tom_top_freq=0x01C0),
        snes=SNESFeature(attack_decay=0xAF, sustain_release=0xE0, flags=0x10, gain=0x7F, decay2_sustain_mode=0x20),
        n163=N163Feature(wave=0, wave_pos=0, wave_len=32, wave_mode=1, has_extra=True, per_ch_pos_len=True, ch_wave_pos=(0,) * 8, ch_wave_len=(32,) * 8),
        fds=FDSFeature(mod_speed=200, mod_depth=12, init_mod_table=1, mod_table=[0, 1, 2, -1] * 8),
        wave_synth=WaveSynthFeature(wave1=0, wave2=0, rate_divider=2, effect=1, enabled=1, is_global=0, speed=4, param1=1, param2=2, param3=3, param4=4),
        nes_dpcm=NESFeature(use_sample_map=1, dpcm_map=[(15, 64), (12, 32)] + [(0, 0)] * 118),
    )
    song.instruments = [fm_inst, chip_inst]
    song.wavetables = [FurnaceWavetable(name="Tri", width=4, max_val=15, data=[0, 7, 15, 7])]
    song.samples = [
        FurnaceSample(
            name="Kick",
            declared_length=4,
            compat_rate=16000,
            c4_rate=16000,
            depth=16,
            loop_start=0,
            loop_end=4,
            data=as_pcm([0, 12000, -12000, 0], sample_width=2),
        )
    ]
    return song


@pytest.mark.parametrize("compressed", [True, False])
def test_furnace_roundtrip_probe_lazy_and_byte_stability(compressed: bool) -> None:
    song = _build_rich_furnace_song(compressed=compressed)
    b1 = song.to_bytes()

    assert detect_format_from_bytes(b1) == "fur"
    pr = probe_bytes(b1)
    assert pr.supported and pr.detected_format == "fur"
    assert pr.metadata["compressed"] is compressed

    loaded = load_song(io.BytesIO(b1))
    assert isinstance(loaded, FurnaceSong)
    assert loaded.title == "Synth Demo"
    assert loaded.n_subsongs == 2
    assert loaded.n_channels == 11

    # Lazy invariants: tracks unmaterialized, wavetables & samples undecoded!
    tr0 = loaded.get_track_at(0, 0)
    assert tr0 is not None and not tr0.is_materialized
    assert not loaded.wavetables[0].is_decoded
    assert not loaded.samples[0].is_decoded

    # Diff-clean roundtrip & 100% byte stability
    assert song.diff(loaded) == []
    b2 = loaded.to_bytes()
    assert b1 == b2

    # Verify unknown RawFeatureBlock survived verbatim
    assert loaded.instruments[0].raw_features[0].code == b"ZZ"
    assert loaded.instruments[0].raw_features[0].data == b"\xde\xad\xbe\xef"

    # Explicit buffer decode works
    assert loaded.wavetables[0].data == [0, 7, 15, 7]
    assert list(loaded.samples[0].data) == [0, 12000, -12000, 0]


def test_furnace_timing_and_effect_decoder() -> None:
    song = FurnaceSong(n_rows=8, tick_hz=60.0, speeds=(6,))
    song.grooves = [[3, 5]]
    # Row 0: speed 6 (0.1s), Row 1: switch to groove 0 -> ticks 3 (0.05s),
    # Row 2: ticks 5 (0.0833s), Row 3: F078 (120 BPM = 48 Hz), ticks 3 (3/48s),
    # Row 4: FF00 halt plays full row (5 ticks @ 48 Hz) before stopping at end of row!
    song.set_effect(0, 1, 0, "0900")
    song.set_effect(0, 3, 0, "F078")
    song.set_effect(0, 4, 1, "FF00")

    rows = list(song.iter_playback_rows())
    assert len(rows) == 5
    assert [r.ticks for r in rows] == [6, 3, 5, 3, 5]
    expected = (6 + 3 + 5) / 60.0 + (3 + 5) / 48.0
    assert song.get_duration() == pytest.approx(expected)

    info = song.decode_effect("C120")
    assert info.name == "set_tick_rate_hz"
    assert info.value == 0x120
    assert song.decode_effect("0481").name == "vibrato"


def test_furnace_damaged_header_and_zlib_bomb_rejected() -> None:
    damaged = b"-Furnace module-\x00\x00\x00\x00\x00\x00"
    assert detect_format_from_bytes(damaged) == "fur"
    pr = probe_bytes(damaged)
    assert not pr.supported and pr.detected_format == "fur"

    bomb = zlib.compress(b"-Furnace module-" + b"\x00" * (2 * 1024 * 1024))
    with pytest.raises(FormatError):
        FurnaceSong.from_bytes(bomb)

    # Edit-time validation parity
    song = FurnaceSong()
    with pytest.raises(ValueError):
        song.set_volume(0, 0, 0, 256)
    with pytest.raises(TypeError):
        song.set_volume(0, 0, 0, True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        song.set_note(0, 0, 0, "C-10")


def test_audit_regressions_furnace_roundtrip_timing_and_validation() -> None:
    import struct
    from pulseroll import FurnaceSubsong, as_pcm
    from pulseroll._binary import RawBlock
    from pulseroll.formats.furnace.blocks import is_valid_fur
    from pulseroll.formats.furnace.instruments import FMFeature, FMOperator, FurnaceMacro

    # FREQ: notes emit v248 and round-trip cleanly; FREQ:+42 rejected
    s = FurnaceSong(n_rows=8, compressed=False)
    s.set_note(0, 0, 0, "FREQ:12345")
    s.set_note(0, 1, 0, "C-4")
    raw = s.to_bytes()
    assert struct.unpack_from("<H", raw, 16)[0] == 248
    s2 = FurnaceSong.from_bytes(raw)
    assert s2.get_cell(0, 0, 0).note == "FREQ:12345"
    assert s2.get_cell(0, 1, 0).note == "C-4"
    assert s.diff(s2) == []

    with pytest.raises(ValueError):
        s.set_note(0, 0, 0, "FREQ:+42")
    with pytest.raises(ValueError):
        s.set_note(0, 0, 0, "cut")
    with pytest.raises(ValueError):
        s.set_effect(0, 0, 0, "GG10")
    with pytest.raises(ValueError):
        s.set_effect(0, 0, 0, "....")

    # F7 is per-channel, NOT global (can be overwritten without raising)
    s.set_effect(0, 2, 0, "F700")
    s.set_effect(0, 2, 0, "0481", if_occupied="replace")
    assert s.get_cell(0, 2, 0).effects[0] == Effect("04", 0x81)

    # 09xx + 0Fxx alternating speed on 2-slot song (and single-slot v139+ stays 1-slot)
    s_swing = FurnaceSong(n_rows=4, speeds=(6, 6))
    s_swing.subsong.effect_columns[0] = 2
    s_swing.set_effect(0, 0, 0, "0905", column=0)
    s_swing.set_effect(0, 0, 0, "0F07", column=1)
    assert [r.ticks for r in s_swing.iter_playback_rows()] == [5, 7, 5, 7]

    s_one = FurnaceSong(n_rows=4, speeds=(6,))
    s_one.subsong.effect_columns[0] = 2
    s_one.set_effect(0, 0, 0, "0905", column=0)
    s_one.set_effect(0, 0, 0, "0F07", column=1)
    assert [r.ticks for r in s_one.iter_playback_rows()] == [7, 7, 7, 7]

    # 16-bit speeds (>255) preserved
    s_slow = FurnaceSong(n_rows=4, speeds=(300,), compressed=False)
    s_slow_rt = FurnaceSong.from_bytes(s_slow.to_bytes())
    assert s_slow_rt.subsong.speeds == [300]

    # FurnaceSubsong.copy() and add_subsong() preserve subclass & Furnace fields
    sub = s.subsong
    assert isinstance(sub, FurnaceSubsong)
    sub.virtual_tempo_num = 120
    sub.virtual_tempo_den = 150
    sub_copy = sub.copy()
    assert isinstance(sub_copy, FurnaceSubsong)
    assert sub_copy.virtual_tempo_num == 120
    new_idx = s.add_subsong("Sub2")
    assert isinstance(s.subsongs[new_idx], FurnaceSubsong)
    assert s.subsongs[new_idx].virtual_tempo_num == 120

    # Legacy INST edit invalidates legacy_raw pass-through instead of silently dropping edits
    legacy_inst = FurnaceInstrument(
        name="Old",
        type=0,
        legacy_raw=RawBlock.capture(b"INST", b"\x63\x00\x00\x00Old\x00"),
    )
    legacy_inst._legacy_snapshot = ("Old", 0)
    legacy_inst.name = "Renamed"
    s_leg = FurnaceSong(n_rows=4, compressed=False)
    s_leg.instruments = [legacy_inst]
    assert FurnaceSong.from_bytes(s_leg.to_bytes()).instruments[0].name == "Renamed"

    # FurnaceSample data mutation & c4_rate/sample_rate sync & declared_length parity
    smp = FurnaceSample(name="PCM", depth=16, c4_rate=16000, data=as_pcm([0, 1000, -1000], 2))
    assert smp.declared_length == 3
    smp.sample_rate = 22050
    assert smp.c4_rate == 22050
    s_smp = FurnaceSong(n_rows=4, compressed=False)
    s_smp.samples = [smp]
    s_smp_rt = FurnaceSong.from_bytes(s_smp.to_bytes())
    assert s_smp_rt.samples[0].c4_rate == 22050
    assert s_smp.diff(s_smp_rt) == []

    # Truncated compressed 32-byte header rejected by is_valid_fur & probe_bytes
    trunc_comp = zlib.compress(b"-Furnace module-" + struct.pack("<HHI8s", 245, 0, 32, b"\x00" * 8))
    assert not is_valid_fur(trunc_comp)
    assert not probe_bytes(trunc_comp).supported

    # Malformed SNG2 tick_hz (inf / subnormal) raises FormatError, never raw ValueError
    base_bytes = bytearray(FurnaceSong(n_rows=4, compressed=False).to_bytes(format_version=245))
    sng2_pos = base_bytes.index(b"SNG2")
    for bad_hz in (float("inf"), 1e-10):
        patched = bytearray(base_bytes)
        struct.pack_into("<f", patched, sng2_pos + 8, bad_hz)
        with pytest.raises(FormatError):
            FurnaceSong.from_bytes(bytes(patched))

    # Save-time bounds validation
    bad_fm = FurnaceSong(n_rows=4, compressed=False)
    bad_fm.instruments = [FurnaceInstrument(name="BadFM", fm=FMFeature(operators=[FMOperator()] * 5))]
    with pytest.raises(FormatError):
        bad_fm.to_bytes()

    bad_macro = FurnaceSong(n_rows=4, compressed=False)
    bad_macro.instruments = [FurnaceInstrument(name="BadMA", macros=[FurnaceMacro(code=0, data=[0] * 256)])]
    with pytest.raises(FormatError):
        bad_macro.to_bytes()


# regression #225
def test_furnace_preserves_time_base_and_raw_tick_rate_across_roundtrip() -> None:
    fur = FurnaceSong(n_rows=16, tick_hz=800.0 / 6.0, compressed=False)
    fur.subsongs[0].time_base = 5
    fur.subsongs[0]._raw_tick_hz = 800.0
    fur.subsongs[0]._folded_tick_hz = fur.subsongs[0].tick_hz
    raw = fur.to_bytes()
    rt = FurnaceSong.from_bytes(raw)
    assert rt.subsongs[0].time_base == 5
    assert rt.subsongs[0].raw_tick_hz == pytest.approx(800.0, rel=1e-6)
    assert rt.subsongs[0].tick_hz == pytest.approx(800.0 / 6.0, rel=1e-5)
    raw2 = rt.to_bytes()
    assert raw2 == raw
    assert rt.diff(FurnaceSong.from_bytes(raw2)) == []

    # Editing sub.tick_hz updates serialized raw rate accordingly (still preserving time_base)
    rt.subsongs[0].tick_hz = 50.0
    rt2 = FurnaceSong.from_bytes(rt.to_bytes())
    assert rt2.subsongs[0].time_base == 5
    assert rt2.subsongs[0].raw_tick_hz == pytest.approx(300.0, rel=1e-6)
    assert rt2.subsongs[0].tick_hz == pytest.approx(50.0, rel=1e-5)
