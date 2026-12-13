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
        sample_map=SampleMapFeature(init_sample=0, flags=0x03, wave_len=32, sample_map=[(60, 0), (61, 0)]),
        opl_drums=OPLDrumsFeature(fixed_freq=1, kick_freq=0x0520, snare_hat_freq=0x0550, tom_top_freq=0x01C0),
        snes=SNESFeature(attack_decay=0xAF, sustain_release=0xE0, flags=0x10, gain=0x7F, decay2_sustain_mode=0x20),
        n163=N163Feature(wave=0, wave_pos=0, wave_len=32, wave_mode=1, has_extra=True, per_ch_pos_len=True, ch_wave_pos=(0,) * 8, ch_wave_len=(32,) * 8),
        fds=FDSFeature(mod_speed=200, mod_depth=12, init_mod_table=1, mod_table=[0, 1, 2, -1] * 8),
        wave_synth=WaveSynthFeature(wave1=0, wave2=0, rate_divider=2, effect=1, enabled=1, is_global=0, speed=4, param1=1, param2=2, param3=3, param4=4),
        nes_dpcm=NESFeature(use_sample_map=1, dpcm_map=[(15, 64), (12, 32)]),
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
    # Row 2: ticks 5 (0.0833s), Row 3: F078 (120 BPM = 48 Hz), ticks 3 (3/48s), FF00 halt!
    song.set_effect(0, 1, 0, "0900")
    song.set_effect(0, 3, 0, "F078")
    song.set_effect(0, 3, 1, "FF00")

    rows = list(song.iter_playback_rows())
    assert len(rows) == 4
    assert [r.ticks for r in rows] == [6, 3, 5, 3]
    expected = (6 + 3 + 5) / 60.0 + 3 / 48.0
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
