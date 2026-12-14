"""Comprehensive unit tests for DefleMask (.dmf) reading, editing, timing, and writing."""

from __future__ import annotations

import array
import io
import struct
import zlib

import pytest

from pulseroll import (
    DMFC64Params,
    DMFFMOperator,
    DMFFMParams,
    DMFGBParams,
    DMFInstrument,
    DMFMacro,
    DMFSample,
    DMFSong,
    DMFWavetable,
    DMF_SYSTEM_ARCADE,
    DMF_SYSTEM_C64_6581,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMF_SYSTEM_MSX2,
    DMF_SYSTEM_NEOGEO,
    DMF_SYSTEM_NEOGEO_EXT,
    DMF_SYSTEM_NES,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_NES_VRC7,
    DMF_SYSTEM_PCE,
    DMF_SYSTEM_SMS,
    DMF_SYSTEM_SMS_OPLL,
    DMF_SYSTEM_YMU759,
    Effect,
    FormatError,
    TruncatedDataError,
    UnsupportedFormatError,
    as_pcm,
    detect_format_from_bytes,
    load_song,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.formats.dmf import (
    DMF_MAGIC,
    DMF_SYSTEMS,
    decode_dmf_effect,
    dmf_rate_to_hz,
    hz_to_dmf_rate,
    is_damaged_dmf,
    is_valid_dmf,
)


def _s8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return bytes([len(raw)]) + raw


def test_dmf_probe_compressed_uncompressed_and_damaged() -> None:
    song = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8, title="Probe Song", author="Tester")
    comp = song.to_bytes()
    assert detect_format_from_bytes(comp) == "dmf"
    assert is_valid_dmf(comp)
    pr = probe_bytes(comp)
    assert pr.supported and pr.detected_format == "dmf" and pr.loader == "DMFSong"
    assert pr.metadata["compressed"] is True
    assert pr.metadata["format_version"] == 24
    assert pr.metadata["system_id"] == DMF_SYSTEM_GENESIS
    assert pr.metadata["n_channels"] == 10
    assert pr.metadata["title"] == "Probe Song"
    assert pr.metadata["author"] == "Tester"

    song.compressed = False
    uncomp = song.to_bytes()
    assert uncomp.startswith(DMF_MAGIC)
    pr_u = probe_bytes(uncomp)
    assert pr_u.supported and pr_u.metadata["compressed"] is False

    # Truncated after magic -> Stage 1 rejects, Stage 2 detects damaged DMF
    trunc = DMF_MAGIC + bytes([24, DMF_SYSTEM_GENESIS])
    assert not is_valid_dmf(trunc)
    assert is_damaged_dmf(trunc)
    pr_t = probe_bytes(trunc)
    assert pr_t.detected_format == "dmf" and not pr_t.supported

    # Unsupported version (< 9 or > 27) and unknown system ID
    bad_ver = DMF_MAGIC + bytes([28, DMF_SYSTEM_GENESIS]) + b"\x00" * 20
    assert not is_valid_dmf(bad_ver)
    assert is_damaged_dmf(bad_ver)
    assert not probe_bytes(bad_ver).supported
    with pytest.raises(UnsupportedFormatError):
        load_song_from_bytes(bad_ver)

    bad_sys = DMF_MAGIC + bytes([24, 0xEE]) + b"\x00" * 20
    assert not is_valid_dmf(bad_sys)
    assert not probe_bytes(bad_sys).supported
    with pytest.raises(UnsupportedFormatError):
        load_song_from_bytes(bad_sys)


@pytest.mark.parametrize(
    ("system_id", "expected_channels", "expected_min_ver"),
    [
        (DMF_SYSTEM_GENESIS, 10, 24),
        (DMF_SYSTEM_GENESIS_EXT, 13, 24),
        (DMF_SYSTEM_SMS, 4, 24),
        (DMF_SYSTEM_SMS_OPLL, 13, 25),
        (DMF_SYSTEM_GB, 4, 24),
        (DMF_SYSTEM_PCE, 6, 24),
        (DMF_SYSTEM_NES, 5, 24),
        (DMF_SYSTEM_NES_VRC7, 11, 25),
        (DMF_SYSTEM_NES_FDS, 6, 26),
        (DMF_SYSTEM_C64_8580, 3, 24),
        (DMF_SYSTEM_C64_6581, 3, 24),
        (DMF_SYSTEM_ARCADE, 13, 24),
        (DMF_SYSTEM_NEOGEO, 13, 24),
        (DMF_SYSTEM_NEOGEO_EXT, 16, 24),
        (DMF_SYSTEM_MSX2, 8, 25),
    ],
)
def test_dmf_all_saveable_systems_roundtrip(
    system_id: int,
    expected_channels: int,
    expected_min_ver: int,
) -> None:
    song = DMFSong(system_id=system_id, n_rows=8, title=f"Sys {system_id:#x}")
    assert song.n_channels == expected_channels
    assert len(song.subsong.channel_names) == expected_channels
    song.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    raw1 = song.to_bytes()
    loaded = load_song_from_bytes(raw1)
    assert isinstance(loaded, DMFSong)
    assert loaded.system_id == system_id
    assert loaded.format_version == expected_min_ver
    assert loaded.n_channels == expected_channels
    assert song.diff(loaded) == []
    assert raw1 == loaded.to_bytes()


def test_dmf_instruments_fm_opll_c64_gb_and_fds_auto_upgrade() -> None:
    # 1. FM + STD on Genesis
    gen = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8)
    ops = [
        DMFFMOperator(am=1, ar=28, dr=6, mult=i + 1, rr=12, sl=3, tl=i * 8, dt2=1, rs=2, dt=4, d2r=5, ssg_eg=9)
        for i in range(4)
    ]
    gen.instruments = [
        DMFInstrument(name="YM2612", mode=1, fm=DMFFMParams(alg=4, fb=6, fms=2, ams=1, operators=ops)),
        DMFInstrument(
            name="PSG",
            mode=0,
            vol_macro=DMFMacro(values=[15, 12, 8, 4, 0], loop=2),
            arp_macro=DMFMacro(values=[12, 16, 19], loop=0, mode=1),
            duty_macro=DMFMacro(values=[1, 0], loop=255),
            wave_macro=DMFMacro(values=[0, 1], loop=0),
        ),
    ]
    b1 = gen.to_bytes()
    r1 = load_song_from_bytes(b1)
    assert isinstance(r1, DMFSong)
    assert gen.diff(r1) == []
    assert r1.instruments[0].fm == gen.instruments[0].fm
    assert r1.instruments[1].arp_macro.mode == 1

    # 2. SMS+OPLL preserves opll_preset + ksr/vib/ksl/ssg_eg
    opll = DMFSong(system_id=DMF_SYSTEM_SMS_OPLL, n_rows=8)
    opll_ops = [DMFFMOperator(ar=15, dr=4, mult=2, rr=8, sl=1, tl=10, ksr=1, vib=1, ksl=2, ssg_eg=1) for _ in range(4)]
    opll.instruments = [
        DMFInstrument(name="OPLL", mode=1, fm=DMFFMParams(alg=0, fb=3, opll_preset=7, operators=opll_ops)),
    ]
    r_opll = load_song_from_bytes(opll.to_bytes())
    assert isinstance(r_opll, DMFSong)
    assert r_opll.format_version == 25
    assert r_opll.instruments[0].fm is not None
    assert r_opll.instruments[0].fm.opll_preset == 7
    assert r_opll.instruments[0].fm.operators[0].ksl == 2
    assert opll.diff(r_opll) == []

    # 3. C64 SID preserves exact 0..100 duty & cutoff and vol_is_cutoff
    c64 = DMFSong(system_id=DMF_SYSTEM_C64_6581, n_rows=8)
    c64.instruments = [
        DMFInstrument(
            name="SID",
            mode=0,
            vol_macro=DMFMacro(values=[18, 12, 6]),
            c64=DMFC64Params(
                tri_on=True,
                saw_on=False,
                pulse_on=True,
                noise_on=False,
                attack=2,
                decay=5,
                sustain=10,
                release=3,
                duty=37,
                ring_mod=True,
                osc_sync=True,
                to_filter=True,
                vol_is_cutoff=True,
                init_filter=True,
                resonance=11,
                cutoff=73,
                hp=True,
                bp=False,
                lp=True,
                ch3_off=True,
            ),
        )
    ]
    r_c64 = load_song_from_bytes(c64.to_bytes())
    assert isinstance(r_c64, DMFSong)
    assert r_c64.instruments[0].c64 == c64.instruments[0].c64
    assert c64.diff(r_c64) == []

    # 4. Game Boy hardware envelope
    gb = DMFSong(system_id=DMF_SYSTEM_GB, n_rows=8)
    gb.instruments = [DMFInstrument(name="GB", mode=0, gb=DMFGBParams(env_vol=12, env_dir=1, env_len=3, sound_len=40))]
    r_gb = load_song_from_bytes(gb.to_bytes())
    assert isinstance(r_gb, DMFSong)
    assert r_gb.instruments[0].gb == gb.instruments[0].gb
    assert gb.diff(r_gb) == []

    # 5. NES+FDS: saves canonical v26 with 6-bit wavetables, and v25 4-bit waves canonicalize (*4) on load
    fds = DMFSong(system_id=DMF_SYSTEM_NES_FDS, n_rows=8)
    fds.wavetables = [DMFWavetable(width=4, max_val=63, data=[0, 21, 42, 63])]
    r_fds = load_song_from_bytes(fds.to_bytes())
    assert isinstance(r_fds, DMFSong)
    assert r_fds.format_version == 26
    assert r_fds.wavetables[0].data == [0, 21, 42, 63]
    # Simulate a legacy v25 4-bit FDS file (values 0, 5, 10, 15 -> canonicalized to 0, 20, 40, 60)
    fds_v25 = bytearray()
    fds_v25 += DMF_MAGIC + bytes([25, DMF_SYSTEM_NES_FDS, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
    fds_v25 += struct.pack("<I", 2) + bytes([1])
    for _ in range(6):
        fds_v25 += bytes([0, 0])  # pat_idx=0, empty pattern name
    fds_v25 += bytes([0])  # 0 inst
    fds_v25 += bytes([1]) + struct.pack("<I4i", 4, 0, 5, 10, 15)  # 4-bit FDS wave
    for _ in range(6):
        fds_v25 += bytes([1]) + struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 2
    fds_v25 += bytes([0])  # 0 samples
    loaded_v25 = load_song_from_bytes(bytes(fds_v25))
    assert isinstance(loaded_v25, DMFSong)
    assert not loaded_v25.wavetables[0].is_decoded
    assert loaded_v25.wavetables[0].data == [0, 20, 40, 60]
    assert loaded_v25.diff(load_song_from_bytes(loaded_v25.to_bytes())) == []


def test_dmf_lazy_samples_and_inplace_mutation() -> None:
    song = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8)
    s8 = DMFSample(name="Hat8", rate_idx=2, pitch=5, amp=50, depth=8, data=array.array("b", [0, 64, -64, 127, -128]))
    s16 = DMFSample(name="Kick16", rate_idx=4, pitch=5, amp=80, depth=16, data=as_pcm([0, 10000, -10000, 32767], 2))
    assert s8.sample_rate == 11025
    s8.rate_idx = 5
    assert s8.sample_rate == 32000
    assert dmf_rate_to_hz(hz_to_dmf_rate(22050)) == 22050
    song.samples = [s8, s16]

    raw1 = song.to_bytes()
    loaded = load_song_from_bytes(raw1)
    assert isinstance(loaded, DMFSong)
    assert not loaded.samples[0].is_decoded
    assert not loaded.samples[1].is_decoded
    # Re-saving without touching .data stays lazy
    raw2 = loaded.to_bytes()
    assert raw1 == raw2
    assert not loaded.samples[0].is_decoded
    assert not loaded.samples[1].is_decoded

    # In-place mutation of 8-bit and 16-bit sample data must invalidate cached raw wire bytes
    loaded.samples[0].data[0] = 42
    loaded.samples[1].data[1] = -12345
    assert loaded.samples[0].raw_pending_bytes() is None
    assert loaded.samples[1].raw_pending_bytes() is None
    reloaded = load_song_from_bytes(loaded.to_bytes())
    assert isinstance(reloaded, DMFSong)
    assert list(reloaded.samples[0].data) == [42, 64, -64, 127, -128]
    assert list(reloaded.samples[1].data) == [0, -12345, -10000, 32767]

    # Setting cut points upgrades to v27 and preserves cut_start/cut_end
    reloaded.samples[1].cut_start = 1
    reloaded.samples[1].cut_end = 3
    v27 = load_song_from_bytes(reloaded.to_bytes())
    assert isinstance(v27, DMFSong)
    assert v27.format_version == 27
    assert v27.samples[1].cut_start == 1 and v27.samples[1].cut_end == 3
    # Reassigning .data resets cut points to match new length
    v27.samples[1].data = as_pcm([1, 2], 2)
    assert v27.samples[1].cut_start == 0 and v27.samples[1].cut_end == 2


def test_dmf_notes_effects_and_timing() -> None:
    song = DMFSong(
        system_id=DMF_SYSTEM_GENESIS,
        n_rows=8,
        time_base=1,
        tick_time_1=3,
        tick_time_2=5,
        frames_mode=0,  # PAL 50 Hz
    )
    assert song.subsong.tick_hz == 50.0
    assert song.subsong.speeds == [6, 10]

    # Property setters stay synced with subsong timing
    song.custom_hz_enabled = True
    song.custom_hz = 100
    assert song.subsong.tick_hz == 100.0
    song.frames_mode = 1
    song.custom_hz_enabled = False
    assert song.subsong.tick_hz == 60.0
    song.time_base = 0
    song.tick_time_1 = 4
    song.tick_time_2 = 6
    assert song.subsong.speeds == [4, 6]

    # Notes across full octave range + special notes + missing-param effect
    song.subsong.effect_columns[0] = 2
    song.set_note(0, 0, 0, "C-0", instrument=0, volume=127, effect="0902")
    song.set_effect(0, 0, 0, "0F03", column=1)
    song.set_note(0, 1, 0, "C--5")
    song.set_note(0, 2, 0, "B-9")
    song.set_note(0, 3, 0, "off")
    song.set_note(0, 4, 0, "release")
    song.set_note(0, 5, 0, "macro_release")
    song.set_effect(0, 5, 0, Effect("04", None), column=0)
    song.set_effect(0, 6, 0, "0D00", column=0)  # pattern break after row 6 -> 7 rows played

    rows = list(song.iter_playback_rows())
    assert len(rows) == 7
    assert [r.ticks for r in rows] == [2, 3, 2, 3, 2, 3, 2]
    assert song.get_duration() == pytest.approx(sum(r.ticks for r in rows) / 60.0)

    info = song.decode_effect("0904")
    assert info.name == "set_speed1" and info.value == 4
    assert decode_dmf_effect(Effect("EC", 0x03)).name == "note_cut"

    reloaded = load_song_from_bytes(song.to_bytes())
    assert song.diff(reloaded) == []
    assert reloaded.get_cell(0, 1, 0).note == "C--5"
    assert reloaded.get_cell(0, 2, 0).note == "B-9"
    assert reloaded.get_cell(0, 5, 0).effects == (Effect("04", None),)


def test_dmf_legacy_ymu759_load_and_save_rejection() -> None:
    # Build a minimal v15 YMU759 module with 13 metadata strings and 2-op FM instrument
    b = bytearray()
    b += DMF_MAGIC + bytes([15, DMF_SYSTEM_YMU759])
    for idx in range(13):
        b += _s8(f"meta{idx}")
    b += bytes([4, 16, 2, 6, 6, 1, 0]) + b"60\x00"  # time_base=2 -> 100 Hz on YMU759
    b += bytes([2, 1, 1])  # pat_len=2, orders_len=1, arp_len=1
    b += bytes([0] * 17)   # 17 YMU759 channels
    b += bytes([1])        # 1 FM instrument with 2 operators (ops_flag=0)
    b += _s8("YMU2Op") + bytes([1])
    # alg, pad, fb, pad, fms, pad, ops_flag=0 (2 ops), ams
    b += bytes([1, 0, 3, 0, 0, 0, 0, 0])
    for _ in range(2):
        # am, ar, dam, dr, dvb, egt, ksl, ksr(<v17), mult, rr, sl, sus, tl, vib, ws, rs, dt, d2r, ssg_eg
        b += bytes([0, 15, 0, 4, 0, 1, 0, 0, 1, 7, 2, 0, 10, 0, 0, 0, 0, 0, 0])
    b += bytes([0])  # 0 waves
    for _ in range(17):
        b += bytes([1])  # fx_cols=1
        b += struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 2
    b += bytes([0])  # 0 samples

    song = load_song_from_bytes(zlib.compress(bytes(b)))
    assert isinstance(song, DMFSong)
    assert song.system_id == DMF_SYSTEM_YMU759
    assert song.title == "meta3" and song.author == "meta4"
    assert song.ymu_metadata["vendor"] == "meta0"
    assert song.subsong.tick_hz == 100.0
    assert song.instruments[0].fm is not None and len(song.instruments[0].fm.operators) == 2

    with pytest.raises(FormatError, match="YMU759"):
        song.to_bytes()


def test_dmf_validation_parity_and_single_subsong_contract() -> None:
    song = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    with pytest.raises(NotImplementedError):
        song.add_subsong("second")

    # Bool rejected by property setters and constructors
    with pytest.raises(TypeError):
        DMFSong(system_id=True)
    with pytest.raises(TypeError):
        song.time_base = True
    with pytest.raises(TypeError):
        song.custom_hz = True
    with pytest.raises(ValueError):
        song.frames_mode = 2
    with pytest.raises(TypeError):
        DMFSample(depth=16, rate_idx=True)

    # Save-time validation raises FormatError cleanly
    bad = song.copy()
    bad.title = "x" * 256
    with pytest.raises(FormatError, match="255"):
        bad.to_bytes()

    bad_macro = song.copy()
    bad_macro.instruments = [DMFInstrument(name="Long", mode=0, vol_macro=DMFMacro(values=[1] * 128))]
    with pytest.raises(FormatError, match="127"):
        bad_macro.to_bytes()

    bad_wave = song.copy()
    bad_wave.wavetables = [DMFWavetable(width=66, data=[0] * 66)]
    with pytest.raises(FormatError, match="65"):
        bad_wave.to_bytes()

    bad_c64 = DMFSong(system_id=DMF_SYSTEM_C64_8580, n_rows=4)
    bad_c64.instruments = [DMFInstrument(name="Bad", mode=0, c64=DMFC64Params(duty=101))]
    with pytest.raises(FormatError, match="c64.duty"):
        bad_c64.to_bytes()

    # Stream loading with filename hint works cleanly
    buf = io.BytesIO(song.to_bytes())
    loaded = load_song(buf, filename="demo.dmf")
    assert isinstance(loaded, DMFSong)
    assert loaded.FORMAT_NAME == "dmf"
    assert len(DMF_SYSTEMS) == 16


def test_dmf_dos_and_corrupt_header_bounds() -> None:
    # Oversized wavetable length (> 65) rejected cleanly
    base = DMFSong(system_id=DMF_SYSTEM_SMS, n_rows=2, compressed=False)
    raw = bytearray(base.to_bytes())
    # Construct raw v24 SMS payload with corrupt wavetable length 999
    b = bytearray()
    b += DMF_MAGIC + bytes([24, DMF_SYSTEM_SMS, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
    b += struct.pack("<I", 2) + bytes([1]) + bytes([0, 0, 0, 0])
    b += bytes([0])  # 0 inst
    b += bytes([1]) + struct.pack("<I", 999)  # invalid wave length
    with pytest.raises(FormatError, match="wavetable length"):
        load_song_from_bytes(bytes(b))

    # Corrupt huge sample length triggers FormatError / TruncatedDataError (never OOM!)
    b2 = bytearray()
    b2 += DMF_MAGIC + bytes([24, DMF_SYSTEM_SMS, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
    b2 += struct.pack("<I", 2) + bytes([1]) + bytes([0, 0, 0, 0])
    b2 += bytes([0, 0])  # 0 inst, 0 waves
    for _ in range(4):
        b2 += bytes([1]) + struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 2
    b2 += bytes([1]) + struct.pack("<I", 50_000_000) + bytes([0, 4, 5, 50, 16])
    with pytest.raises((FormatError, TruncatedDataError)):
        load_song_from_bytes(bytes(b2))

    # Truncated pattern stream triggers TruncatedDataError immediately
    assert len(raw) > 40
    with pytest.raises(TruncatedDataError):
        load_song_from_bytes(bytes(raw[:-20]))


def test_dmf_audit_regressions() -> None:
    # 1. Edit-time & save-time strict effect validation (rejects garbage, '....', signed hex '-1FF'/' +1FF')
    song = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    for bad_fx in ("ZZ12", "....", "-1FF", "+1FF"):
        with pytest.raises(ValueError):
            song.set_effect(0, 0, 0, bad_fx)
    song.get_cell_raw(0, 0, 0).effects = (Effect("-1", 0xFF),)
    with pytest.raises(FormatError):
        song.to_bytes()
    song.get_cell_raw(0, 0, 0).effects = (Effect("..", None),)
    with pytest.raises(FormatError):
        song.to_bytes()

    # 2. Out-of-range note / corrupt container fields raise FormatError (never struct.error/TypeError/AttributeError)
    bad_note = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    bad_note.get_cell_raw(0, 0, 0).note = "C-10"
    with pytest.raises(FormatError):
        bad_note.to_bytes()
    bad_sys = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    bad_sys.system_id = True
    with pytest.raises(FormatError):
        bad_sys.to_bytes()
    bad_sys.system_id = []  # type: ignore[assignment]
    with pytest.raises(FormatError):
        bad_sys.to_bytes()

    # 3. Changing DMFSample.depth invalidates cached 8-bit wire payload and re-encodes cleanly
    s_depth = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    s_depth.samples = [DMFSample(name="S8", depth=8, data=array.array("b", [0, 64, -64]))]
    loaded = load_song_from_bytes(s_depth.to_bytes())
    assert isinstance(loaded, DMFSong)
    assert not loaded.samples[0].is_decoded
    loaded.samples[0].depth = 16
    reloaded = load_song_from_bytes(loaded.to_bytes())
    assert isinstance(reloaded, DMFSong)
    assert reloaded.samples[0].depth == 16
    assert list(reloaded.samples[0].data) == [0, 16384, -16384]

    # 4. v27 sample cut_end respects pitch-scaled sample length and catches in-place truncation
    s_cut = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    s_cut.samples = [
        DMFSample(name="FastPitch", depth=16, pitch=6, data=as_pcm([1, 2, 3, 4], 2)),  # scaled_len = ceil(4/2) = 2
        DMFSample(name="Cut", depth=16, pitch=5, cut_start=1, cut_end=3, data=as_pcm([1, 2, 3, 4], 2)),
    ]
    r_cut = load_song_from_bytes(s_cut.to_bytes())
    assert isinstance(r_cut, DMFSong)
    assert r_cut.format_version == 27
    assert r_cut.samples[0].cut_start == 0 and r_cut.samples[0].cut_end == 2
    del r_cut.samples[1].data[2:]  # now length 2, but cut_end is still 3 -> must fail save with FormatError!
    with pytest.raises(FormatError, match="cut_end"):
        r_cut.to_bytes()

    # 5. Lazy wavetable width resize serializes cleanly
    s_wave = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=4)
    s_wave.wavetables = [DMFWavetable(width=4, max_val=31, data=[1, 2, 3, 4])]
    lw = load_song_from_bytes(s_wave.to_bytes())
    assert isinstance(lw, DMFSong)
    assert not lw.wavetables[0].is_decoded
    lw.wavetables[0].width = 2
    rw = load_song_from_bytes(lw.to_bytes())
    assert isinstance(rw, DMFSong)
    assert rw.wavetables[0].data == [1, 2]

    # 6. System supports_fm / supports_std & required C64/GB structs enforced on save
    gb_bad = DMFSong(system_id=DMF_SYSTEM_GB, n_rows=4)
    gb_bad.instruments = [DMFInstrument(name="BadFM", mode=1)]
    with pytest.raises(FormatError, match="mode=1"):
        gb_bad.to_bytes()
    gb_bad.instruments = [DMFInstrument(name="NoGB", mode=0)]
    with pytest.raises(FormatError, match="DMFGBParams"):
        gb_bad.to_bytes()

    # 7. Probe rejects truncated or invalid pat_len=0 headers in Stage 1
    bad_hdr = DMF_MAGIC + bytes([24, DMF_SYSTEM_GENESIS, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00" + struct.pack("<IB", 0, 1)
    assert not is_valid_dmf(bad_hdr)
    assert is_damaged_dmf(bad_hdr)
    pr_bad = probe_bytes(bad_hdr)
    assert pr_bad.detected_format == "dmf" and not pr_bad.supported


def test_dmf_v041_post_release_audit_regressions() -> None:
    from pathlib import Path

    from pulseroll import (
        FTMDPCMSample,
        FurnaceSample,
        FurnaceWavetable,
        SampleBuffer,
        Wavetable,
        probe_file,
    )

    # 1. Empty string clears effect slot on DMFSong (Song contract parity)
    song = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    song.set_effect(0, 0, 0, "0481")
    song.set_effect(0, 0, 0, "")
    assert song.get_cell(0, 0, 0).effects == ()
    song.set_note(0, 1, 0, "C-4", effect="")
    assert song.get_cell(0, 1, 0).note == "C-4" and song.get_cell(0, 1, 0).effects == ()

    # 2. v27 0-length sample cut points normalize to (0, 0) on load (sentinel -1/-1 or nonzero)
    for c_start, c_end in ((-1, -1), (0, 10), (5, 10)):
        b = bytearray()
        b += DMF_MAGIC + bytes([27, DMF_SYSTEM_SMS, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
        b += struct.pack("<I", 2) + bytes([1])
        for _ in range(4):
            b += bytes([0, 0])
        b += bytes([0, 0])  # 0 inst, 0 waves
        for _ in range(4):
            b += bytes([1]) + struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 2
        b += bytes([1]) + struct.pack("<I", 0) + _s8("Empty") + bytes([4, 5, 50, 16]) + struct.pack("<2i", c_start, c_end)
        s0 = load_song_from_bytes(bytes(b))
        assert isinstance(s0, DMFSong)
        assert s0.samples[0].cut_start == 0 and s0.samples[0].cut_end == 0
        assert s0.diff(load_song_from_bytes(s0.to_bytes())) == []

    # 3. DMFWavetable wire decode masks values by max_val (both v12 u8 and v24 i32)
    bw = bytearray()
    bw += DMF_MAGIC + bytes([24, DMF_SYSTEM_GB, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
    bw += struct.pack("<I", 2) + bytes([1]) + bytes([0] * 4)
    bw += bytes([0])  # 0 inst
    bw += bytes([1]) + struct.pack("<I4i", 4, -1, 0x15, 32, 255)
    for _ in range(4):
        bw += bytes([1]) + struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 2
    bw += bytes([0])
    sw = load_song_from_bytes(bytes(bw))
    assert isinstance(sw, DMFSong)
    assert not sw.wavetables[0].is_decoded
    saved_w = sw.to_bytes()
    assert sw.wavetables[0].data == [15, 5, 0, 15]
    reloaded_w = load_song_from_bytes(saved_w)
    assert isinstance(reloaded_w, DMFSong)
    assert reloaded_w.wavetables[0].data == [15, 5, 0, 15]
    assert sw.diff(reloaded_w) == []

    # 4. Lazy Wavetable.width resize materializes cleanly and persists across .data & diff()
    sp = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=4)
    sp.wavetables = [DMFWavetable(width=4, max_val=31, data=[1, 2, 3, 4])]
    lw = load_song_from_bytes(sp.to_bytes())
    assert isinstance(lw, DMFSong)
    lw.wavetables[0].width = 2
    rw = load_song_from_bytes(lw.to_bytes())
    assert lw.diff(rw) == []
    assert lw.wavetables[0].width == 2 and lw.wavetables[0].data == [1, 2]

    # 5. Corrupted subsongs / sub.n_rows=True / cell.effects=123 raise FormatError
    bad_sub = DMFSong()
    bad_sub.subsongs = None  # type: ignore[assignment]
    with pytest.raises(FormatError):
        bad_sub.to_bytes()
    bad_rows = DMFSong()
    bad_rows.subsongs[0].n_rows = True
    with pytest.raises(FormatError):
        bad_rows.to_bytes()
    bad_fx = DMFSong()
    bad_fx.get_cell_raw(0, 0, 0).effects = 123  # type: ignore[assignment]
    with pytest.raises(FormatError):
        bad_fx.to_bytes()

    # 6. DMFSample.sample_rate syncs bidirectionally with rate_idx & declared_length honors explicit value
    s_rate = DMFSong(n_rows=4)
    smp = DMFSample(name="Kick", rate_idx=4, depth=16, data=array.array("h", [0, 100]), declared_length=10)
    assert smp.declared_length == 10
    smp.declared_length = 2
    assert smp.declared_length == 2
    smp.sample_rate = 11025
    assert smp.rate_idx == 2 and smp.sample_rate == 11025
    s_rate.samples = [smp]
    r_rate = load_song_from_bytes(s_rate.to_bytes())
    assert isinstance(r_rate, DMFSong)
    assert r_rate.samples[0].sample_rate == 11025
    assert s_rate.diff(r_rate) == []

    # 7. Exact class equality transitivity on SampleBuffer / Wavetable subclasses
    ds = DMFSample(name="K", pitch=10, amp=99, data=array.array("h", [1, 2]))
    sb = SampleBuffer(name="K", sample_rate=22050, depth=16, data=array.array("h", [1, 2]))
    assert ds != sb and sb != ds
    fw = FurnaceWavetable(name="Saw", reserved=99, width=4, data=[0, 1, 2, 3])
    wt = Wavetable(width=4, data=[0, 1, 2, 3])
    assert fw != wt and wt != fw

    # 8. probe_file(path, filename=...) applies filename hint to FTM variant while keeping path
    ftm_path = Path(__file__).parent / "fixtures" / "ftm_0440_classic.ftm"
    pr_hint = probe_file(ftm_path, filename="override.0cc")
    assert pr_hint.metadata["variant"] == "0cc"
    assert pr_hint.path == str(ftm_path)

    # 9. Optional NumPy from_numpy on FurnaceSample, FTMDPCMSample, and DMFSample
    try:
        import numpy as np
    except ImportError:
        return
    arr = np.array([0.0, 0.5, -0.5], dtype=np.float32)
    fs = FurnaceSample.from_numpy(arr, name="FurSmp", sample_rate=16000)
    assert isinstance(fs, FurnaceSample) and fs.c4_rate == 16000
    ds_np = DMFSample.from_numpy(arr, name="DmfSmp", sample_rate=16000)
    assert isinstance(ds_np, DMFSample) and ds_np.sample_rate == 16000
    ftm_s = FTMDPCMSample.from_numpy(arr, name="FtmSmp", index=2)
    assert isinstance(ftm_s, FTMDPCMSample) and ftm_s.index == 2


def test_dmf_v092_wave1_audit_regressions() -> None:
    # 1. Legacy <v14 SMS/Genesis PSG & <v18 GB noise octave shift normalizes (0, oct) first
    #    without erasing C-1 (0, 1) / C-2 (0, 2) or inverting C-1 (12, 0) vs C#1 (1, 1).
    sms_v13 = bytearray()
    sms_v13 += DMF_MAGIC + bytes([13, DMF_SYSTEM_SMS, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
    sms_v13 += bytes([4, 1, 1])  # pat_len=4, orders_len=1, arp_len=1
    sms_v13 += bytes([0, 0, 0, 0])
    sms_v13 += bytes([0, 0])  # 0 inst, 0 waves
    # Channel 0: row 0 = (0, 1) [C-1 -> C-0], row 1 = (12, 0) [C-1 -> C-0], row 2 = (1, 1) [C#1 -> C#0], row 3 = empty
    sms_v13 += bytes([1]) + struct.pack("<6h", 0, 1, -1, -1, -1, -1)
    sms_v13 += struct.pack("<6h", 12, 0, -1, -1, -1, -1)
    sms_v13 += struct.pack("<6h", 1, 1, -1, -1, -1, -1)
    sms_v13 += struct.pack("<6h", 0, 0, -1, -1, -1, -1)
    for _ in range(3):
        sms_v13 += bytes([1]) + struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 4
    sms_v13 += bytes([0])
    s_v13 = load_song_from_bytes(bytes(sms_v13))
    assert isinstance(s_v13, DMFSong)
    assert [s_v13.get_cell(0, r, 0).note for r in range(4)] == ["C-0", "C-0", "C#0", ""]

    gb_v17 = bytearray()
    gb_v17 += DMF_MAGIC + bytes([17, DMF_SYSTEM_GB, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
    gb_v17 += bytes([4, 1, 1])
    gb_v17 += bytes([0, 0, 0, 0])
    gb_v17 += bytes([0, 0])
    for _ in range(3):
        gb_v17 += bytes([1]) + struct.pack("<6h", 0, 0, -1, -1, -1, -1) * 4
    # Channel 3 (GB noise): (0, 2) -> C-0, (12, 1) -> C-0, (1, 2) -> C#0, (100, 0) -> off
    gb_v17 += bytes([1]) + struct.pack("<6h", 0, 2, -1, -1, -1, -1)
    gb_v17 += struct.pack("<6h", 12, 1, -1, -1, -1, -1)
    gb_v17 += struct.pack("<6h", 1, 2, -1, -1, -1, -1)
    gb_v17 += struct.pack("<6h", 100, 0, -1, -1, -1, -1)
    gb_v17 += bytes([0])
    s_v17 = load_song_from_bytes(bytes(gb_v17))
    assert isinstance(s_v17, DMFSong)
    assert [s_v17.get_cell(0, r, 3).note for r in range(4)] == ["C-0", "C-0", "C#0", "off"]

    # 2. Load/save bounds symmetry: n_inst > 128, n_waves > 64, mlen > 127, bad mode, bad C64 params
    def _v24_prefix(sys_id: int, n_ch: int) -> bytearray:
        buf = bytearray()
        buf += DMF_MAGIC + bytes([24, sys_id, 0, 0, 4, 16, 0, 6, 6, 1, 0]) + b"60\x00"
        buf += struct.pack("<I", 2) + bytes([1]) + bytes([0] * n_ch)
        return buf

    bad_ninst = _v24_prefix(DMF_SYSTEM_SMS, 4) + bytes([129])
    with pytest.raises(FormatError, match="128"):
        load_song_from_bytes(bytes(bad_ninst))

    bad_nwaves = _v24_prefix(DMF_SYSTEM_SMS, 4) + bytes([0, 65])
    with pytest.raises(FormatError, match="64"):
        load_song_from_bytes(bytes(bad_nwaves))

    bad_mlen = _v24_prefix(DMF_SYSTEM_SMS, 4) + bytes([1, 0, 0, 128])
    with pytest.raises(FormatError, match="127"):
        load_song_from_bytes(bytes(bad_mlen))

    bad_fm_on_sms = _v24_prefix(DMF_SYSTEM_SMS, 4) + bytes([1, 0, 1])
    with pytest.raises(FormatError, match="mode=1"):
        load_song_from_bytes(bytes(bad_fm_on_sms))

    bad_std_on_arcade = _v24_prefix(DMF_SYSTEM_ARCADE, 13) + bytes([1, 0, 0])
    with pytest.raises(FormatError, match="mode=0"):
        load_song_from_bytes(bytes(bad_std_on_arcade))

    bad_c64_load = _v24_prefix(DMF_SYSTEM_C64_8580, 3) + bytes([1, 0, 0])
    bad_c64_load += bytes([0, 0, 0, 0, 0])  # vol, arp(+mode), duty, wave macros empty
    bad_c64_load += bytes([1, 0, 0, 0, 16, 0, 0, 0, 50, 0, 0, 0, 0, 0, 0, 50, 0, 0, 0, 0])  # attack=16 (>15)
    with pytest.raises(FormatError, match="C64"):
        load_song_from_bytes(bytes(bad_c64_load))

    # 3. Mutated containers in serialize_dmf() raise FormatError (never AttributeError/TypeError/AssertionError)
    mutators = [
        lambda s: setattr(s.subsongs[0], "orders", None),
        lambda s: setattr(s.subsongs[0], "tracks", None),
        lambda s: s.subsongs[0].tracks.__setitem__(0, None),
        lambda s: s.subsongs[0].tracks[0].__setitem__(0, 123),
        lambda s: setattr(s.subsongs[0], "effect_columns", None),
        lambda s: s.subsongs[0].orders._rows[0].__setitem__(0, True),
        lambda s: s.subsongs[0].tracks[0][0]._sparse.__setitem__(0, 123),
        lambda s: setattr(s.wavetables[0], "_data", 123),
        lambda s: (setattr(s.samples[0], "_data", None), setattr(s.samples[0], "_pending", None)),
    ]
    for mutate in mutators:
        sm = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
        sm.wavetables = [DMFWavetable(width=4, max_val=31, data=[0, 1, 2, 3])]
        sm.samples = [DMFSample(name="S", depth=16, data=as_pcm([1, 2], 2))]
        mutate(sm)
        with pytest.raises(FormatError):
            sm.to_bytes()

    # 4. 0B.. (missing param) must NOT jump to order 0 during timing simulation
    s_0b = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4, tick_time_1=6, tick_time_2=6)
    s_0b.set_effect(0, 0, 0, Effect("0B", None))
    assert len(list(s_0b.iter_playback_rows())) == 4

    # 5. Mixed v24/v27 sample cut-point round-trip passes song.diff(reloaded) == []
    s_mix = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    s_mix.samples = [
        DMFSample(name="Uncut", depth=16, pitch=5, data=as_pcm([1, 2, 3, 4], 2)),
        DMFSample(name="Cut", depth=16, pitch=5, cut_start=1, cut_end=3, data=as_pcm([1, 2, 3, 4], 2)),
    ]
    r_mix = load_song_from_bytes(s_mix.to_bytes())
    assert isinstance(r_mix, DMFSong)
    assert r_mix.format_version == 27
    assert s_mix.diff(r_mix) == []

    # 6. Out-of-range pattern_names order key rejected against orders_len - 1
    s_pn = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=4)
    s_pn.pattern_names = {(1, 0): "OutOfRange"}  # only 1 order (index 0)
    with pytest.raises(FormatError, match="pattern_names"):
        s_pn.to_bytes()

    # 7. DMFSample.__init__ rejects cut_start / cut_end > pitch-scaled length at edit time
    with pytest.raises(ValueError, match="cut_end"):
        DMFSample(name="TooFar", depth=16, pitch=5, cut_start=0, cut_end=5, data=as_pcm([1, 2, 3, 4], 2))
    with pytest.raises(ValueError, match="cut_start"):
        DMFSample(name="StartTooFar", depth=16, pitch=6, cut_start=3, data=as_pcm([1, 2, 3, 4], 2))



