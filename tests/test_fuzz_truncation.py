"""Systematic truncation, mutation, re-serialization, and DoS fuzz tests across all formats.

Verifies the non-negotiable guardrail: corrupt or truncated inputs must always
raise a clean PulserollError (FormatError / TruncatedDataError / UnsupportedFormatError),
never raw struct.error, IndexError, zlib.error, UnicodeDecodeError, TypeError, ValueError, or OOM.
"""

from __future__ import annotations

import random
import struct
import zlib
from pathlib import Path

import pytest

from pulseroll import (
    A2MInstrument,
    A2MSong,
    AHXInstrument,
    AHXSong,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosSong,
    BTMADPCMSample,
    BTMInstrument,
    BambooTrackerSong,
    C64Feature,
    Cell,
    DMFInstrument,
    DMFMacro,
    DMFSample,
    DMFSong,
    DMFWavetable,
    FMFeature,
    FMOperator,
    FormatError,
    FTMBookmark,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    HVLSong,
    LSDJSong,
    PListEntry,
    PulserollError,
    RADInstrument,
    RADRiff,
    RADSong,
    Track,
    UGESong,
    VT2Ornament,
    VT2Sample,
    VT2SampleLine,
    VT2Song,
    as_pcm,
    load_song_from_bytes,
    probe_bytes,
)
from pulseroll.formats.famitracker import EXP_FDS, EXP_N163, EXP_VRC6, INST_FDS, INST_N163
from pulseroll.formats.furnace import is_valid_fur

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _sample_payloads() -> list[tuple[str, bytes]]:
    fur = FurnaceSong(n_rows=8, title="Fuzz")
    fur.grooves = [[4, 2]]
    fur.comment = "Fuzz comment"
    fur.instruments = [
        FurnaceInstrument(
            name="FM",
            type=1,
            fm=FMFeature(operators=[FMOperator(mult=2), FMOperator(mult=1)]),
            macros=[FurnaceMacro(code=0, data=[15, 10, 5])],
            c64=C64Feature(attack=1, decay=2, sustain=8, release=4),
        )
    ]
    fur.wavetables = [FurnaceWavetable(name="Tri", width=4, max_val=15, data=[0, 7, 15, 7])]
    fur.samples = [FurnaceSample(name="PCM", depth=16, data=as_pcm([0, 1000, -1000, 0], 2))]
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="0481")
    fur_uncomp = fur.copy()
    fur_uncomp.compressed = False

    ftm = FTMSong(expansion=EXP_VRC6 | EXP_FDS | EXP_N163, n163_channels=2, n_rows=8, title="FuzzFTM")
    ftm.comment = "Fuzz FTM"
    ftm.linear_pitch = True
    ftm.grooves = {0: [4, 2]}
    ftm.bookmarks = [FTMBookmark(track=0, frame=0, row=2, name="Mark")]
    ftm.sequences = [FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10, 5])]
    ftm.instruments = [
        FTMInstrument(index=0, name="Pulse"),
        FTMInstrument(index=1, name="FDS", inst_type=INST_FDS, fds_wave=[0] * 64, fds_mod_table=[0] * 32),
        FTMInstrument(index=2, name="N163", inst_type=INST_N163, n163_wave_size=4, n163_waves=[[0, 5, 10, 15]]),
    ]
    ftm.samples = [FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xaa\x55")]
    ftm.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="F06")

    ahx = AHXSong(n_rows=8, title="FuzzAHX")
    ahx.instruments = [AHXInstrument(name="Saw", plist=[PListEntry(note=1, waveform=2, fx0=15, fx0_param=2)])]
    ahx.track_pool[1] = Track(8)
    ahx.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-3", instrument=0, effect="F06")

    hvl = HVLSong(n_channels=6, n_rows=8, title="FuzzHVL")
    hvl.instruments = [AHXInstrument(name="Lead", plist=[PListEntry(note=1, waveform=3, fx0=7, fx0_param=128)])]
    hvl.track_pool[1] = Track(8)
    hvl.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "C-3", instrument=0, effect="C40")

    dmf = DMFSong(n_rows=8, title="FuzzDMF")
    dmf.instruments = [
        DMFInstrument(name="FM", mode=1),
        DMFInstrument(name="PSG", mode=0, vol_macro=DMFMacro(values=[15, 8])),
    ]
    dmf.wavetables = [DMFWavetable(width=4, max_val=31, data=[0, 10, 20, 31])]
    dmf.samples = [DMFSample(name="Kick", depth=16, data=as_pcm([0, 1000, -1000, 0], 2))]
    dmf.set_note(0, 0, 0, "C-4", instrument=0, volume=127, effect="0424")
    dmf_uncomp = dmf.copy()
    dmf_uncomp.compressed = False

    vt2 = VT2Song(n_rows=4, title="FuzzVT2")
    vt2.ornaments = [VT2Ornament(index=1, values=[0, 4, 7], loop=0)]
    vt2.instruments = [VT2Sample(index=1, lines=[VT2SampleLine(tone=True, volume=15)], loop=0)]
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15, effect="B..4")
    vt2.set_row_envelope(0, 0, 0x0100)

    gt = GoatTrackerSong(n_rows=4)
    gt.title = "FuzzGT2"
    gt.instruments = [GoatInstrument(name="Lead", ad=0x09, sr=0xA4, wave_ptr=1)]
    gt.wave_table = [GoatTableEntry(0x41, 0x00), GoatTableEntry(0xFF, 0x00)]
    gt.set_note(0, 0, 0, "C-4", instrument=0, effect="F06")

    btm = BambooTrackerSong(n_rows=4, title="FuzzBTM")
    btm.instruments = [BTMInstrument(index=0, name="FM")]
    btm.samples = [BTMADPCMSample(index=0, raw_adpcm=b"\x12\x34\x56\x78")]
    btm.set_note(0, 0, 0, "C-4", instrument=0, volume=100, effect="0F06")

    rad = RADSong(speed=6, bpm=125, description="Fuzz\n  RAD")
    rad.instruments = [RADInstrument(index=1, name="FM")]
    rad.set_riff(0, 1, RADRiff(cells={(0, 0): Cell(note="C-4", instrument=0)}))
    rad.set_note(0, 0, 0, "C-4", instrument=0, effect="F06")

    a2m = A2MSong(n_channels=9, n_rows=8, tempo=50, speed=6, title="FuzzA2M")
    a2m.instruments = [A2MInstrument(name="Lead")]
    a2m.set_note(0, 0, 0, "C-4", instrument=0, effect="F06")

    lsdj_sng = LSDJSong(name="FUZZLSDJ", tempo=128)
    lsdj_sng.set_song_chain(0, 0, 0)
    lsdj_sng.set_chain_step(0, 0, 0)
    lsdj_sng.set_cell(0, 0, 0, note="C-4", instrument=0, effects=["T80"])

    uge_sng = UGESong(title="FuzzUGE")
    uge_sng.set_cell(0, 0, 0, note="C-4", instrument=0, effects=["F06"])

    aks_sng = ArkosSong(title="FuzzAKS")
    aks_sng.instruments.append(
        ArkosInstrument(name="Lead", cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")])
    )
    aks_sng.set_cell(0, 0, 0, note="C-4", instrument=1, effects=["V00F"])

    payloads: list[tuple[str, bytes]] = [
        ("fur_compressed", fur.to_bytes()),
        ("fur_uncompressed", fur_uncomp.to_bytes()),
        ("ftm", ftm.to_bytes()),
        ("ahx", ahx.to_bytes()),
        ("hvl", hvl.to_bytes()),
        ("dmf_compressed", dmf.to_bytes()),
        ("dmf_uncompressed", dmf_uncomp.to_bytes()),
        ("vt2", vt2.to_bytes()),
        ("goattracker", gt.to_bytes()),
        ("bambootracker", btm.to_bytes()),
        ("rad", rad.to_bytes()),
        ("a2m", a2m.to_bytes()),
        ("lsdj_lsdsng", lsdj_sng.to_bytes()),
        ("uge", uge_sng.to_bytes()),
        ("aks_xml", aks_sng.to_bytes(compressed=False)),
        ("aks_zip", aks_sng.to_bytes(compressed=True)),
    ]
    # Also seed fuzzing with legacy & modern golden binary fixtures!
    for fname in (
        "furnace_v55_legacy_patr.fur",
        "furnace_v119_info_inst.fur",
        "ftm_legacy_v1_v2.ftm",
        "ftm_050b_pat6.ftm",
        "dn_050_21byte_magic.dnm",
        "ahx_v0_thx0.ahx",
        "ahx_v1_nonempty_track0.ahx",
        "hvl_v0_basic.hvl",
        "hvl_v1_multisubsong.hvl",
        "dmf_v17_gb_legacy.dmf",
        "dmf_v18_c64_legacy.dmf",
        "dmf_v24_genesis.dmf",
        "dmf_v27_genesis_cuts.dmf",
        "vt2_standard_cyrillic.vt2",
        "vt2_turbosound_dual.vt2",
        "gt2_gts2_funktempo.sng",
        "gt2_gts5_mono.sng",
        "gt2_gts5_stereo.sng",
        "btm_v161_standard.btm",
        "btm_v161_fm3_multisubsong.btm",
        "btm_v102_legacy.btm",
        "rad_v10_slow_timer.rad",
        "rad_v21_opl3_riffs.rad",
        "rad_v21_custom_bpm.rad",
        "a2m_v3_lzss_legacy.a2m",
        "a2m_v7_lzss_18ch.a2m",
        "a2m_v14_opl3_macros.a2m",
        "lsdj_v22_demo.lsdsng",
        "lsdj_bank_multi.sav",
        "uge_v6_demo.uge",
        "aks_at3_dual_psg.aks",
        "aks_at2_legacy.aks",
    ):
        p = FIXTURES_DIR / fname
        if p.is_file():
            payloads.append((f"fixture:{fname}", p.read_bytes()))
    return payloads


@pytest.mark.parametrize(("label", "payload"), _sample_payloads())
def test_systematic_truncation_raises_clean_errors(label: str, payload: bytes) -> None:
    step = max(1, len(payload) // 60)
    cut_points = sorted(set(list(range(0, min(40, len(payload)))) + list(range(0, len(payload), step))))
    for cut in cut_points:
        chunk = payload[:cut]
        pr = probe_bytes(chunk)
        assert isinstance(pr.supported, bool)
        try:
            load_song_from_bytes(chunk)
        except PulserollError:
            pass
        except Exception as exc:  # pragma: no cover - assertion fails on any leak
            pytest.fail(f"{label} truncated at {cut}/{len(payload)} leaked {type(exc).__name__}: {exc}")


@pytest.mark.parametrize(("label", "payload"), _sample_payloads())
def test_seeded_mutation_fuzzing_raises_only_pulseroll_errors(label: str, payload: bytes) -> None:
    rng = random.Random(2026)
    for trial in range(50):
        mutated = bytearray(payload)
        for _ in range(rng.randint(1, 4)):
            pos = rng.randrange(len(mutated))
            mutated[pos] ^= rng.randint(1, 255)
        raw = bytes(mutated)
        probe_bytes(raw)
        try:
            song = load_song_from_bytes(raw)
            try:
                song.get_duration(max_steps=10_000)
            except RuntimeError as rt_exc:
                # Only the explicit max_steps timing guard is allowed to raise RuntimeError
                assert "maximum step limit" in str(rt_exc)
            # Re-serialize surviving fuzzed loads and reload to ensure no raw TypeError/ValueError/struct.error
            resaved = song.to_bytes()
            load_song_from_bytes(resaved)
        except PulserollError:
            pass
        except Exception as exc:  # pragma: no cover
            pytest.fail(f"{label} mutation trial {trial} leaked {type(exc).__name__}: {exc}")


def test_security_dos_flag_and_grov_pointer_aliasing_and_bounds() -> None:
    # 1. Furnace FLAG pointer-aliasing bomb (50,000 pointers to a single large FLAG block)
    flag_payload = b"a" * 4096 + b"\x00"
    flag_blk = b"FLAG" + struct.pack("<I", len(flag_payload)) + flag_payload
    sng2_body = (
        struct.pack("<fBBHHBBHHB", 60.0, 1, 1, 4, 1, 4, 16, 150, 150, 1)
        + struct.pack("<16H", 6, *([6] * 15))
        + b"\x00\x00"
        + bytes(5)
        + bytes([1] * 5)
        + bytes(10)
        + b"\x00" * 10
        + struct.pack("<5I", 0, 0, 0, 0, 0)
    )
    sng2_blk = b"SNG2" + struct.pack("<I", len(sng2_body)) + sng2_body

    def _make_inf2_bomb(el_type: int, count: int, target_ptr: int, sng_ptr: int) -> bytes:
        body = bytearray()
        body += b"\x00" * 8
        body += struct.pack("<fBfHH", 440.0, 1, 1.0, 5, 1)
        body += struct.pack("<HHfff", 0x06, 5, 1.0, 0.0, 0.0)
        body += struct.pack("<IB", 0, 1)
        body += struct.pack("<BII", 0x01, 1, sng_ptr)
        body += struct.pack("<BI", el_type, count) + struct.pack("<I", target_ptr) * count
        body += b"\x00"
        return b"INF2" + struct.pack("<I", len(body)) + bytes(body)

    # FLAG bomb (50,000 aliased pointers): bounded to len(chips)=1, loads cleanly in milliseconds!
    dummy = _make_inf2_bomb(0x02, 50_000, 0, 0)
    sng_ptr = 32 + len(dummy)
    flg_ptr = sng_ptr + len(sng2_blk)
    hdr = b"-Furnace module-" + struct.pack("<HHI", 245, 0, 32) + b"\x00" * 8
    bomb_flag = zlib.compress(hdr + _make_inf2_bomb(0x02, 50_000, flg_ptr, sng_ptr) + sng2_blk + flag_blk)
    loaded = load_song_from_bytes(bomb_flag)
    assert isinstance(loaded, FurnaceSong)

    # GROV bomb (500 aliased pointers > 256 cap -> rejected immediately with FormatError!)
    grov_body = bytes([1]) + struct.pack("<16H", 6, *([6] * 15))
    grov_blk = b"GROV" + struct.pack("<I", len(grov_body)) + grov_body
    dummy_g = _make_inf2_bomb(0x0A, 500, 0, 0)
    sng_ptr_g = 32 + len(dummy_g)
    grov_ptr = sng_ptr_g + len(sng2_blk)
    bomb_grov = zlib.compress(hdr + _make_inf2_bomb(0x0A, 500, grov_ptr, sng_ptr_g) + sng2_blk + grov_blk)
    with pytest.raises(FormatError):
        load_song_from_bytes(bomb_grov)

    # 2. Truncated compressed Furnace header with info_ptr > 60 rejected by is_valid_fur & probe_bytes
    for bad_ptr in (64, 1000, 0xFFFFFFFF):
        trunc_fur = zlib.compress(b"-Furnace module-" + struct.pack("<HHI", 245, 0, bad_ptr) + b"\x00" * 8)
        assert not is_valid_fur(trunc_fur)
        assert not probe_bytes(trunc_fur).supported

    # 3. Corrupt FTM DPCM SAMPLES with sidx >= 64 raises FormatError (never raw ValueError)
    base_ftm = bytearray((FIXTURES_DIR / "ftm_0440_classic.ftm").read_bytes())
    dpcm_pos = base_ftm.index(b"DPCM SAMPLES")
    # Replace DPCM SAMPLES block payload with count=1, sidx=99, nlen=0, dsize=1, byte=0
    bad_dpcm = struct.pack("<BBII", 1, 99, 0, 1) + b"\x00"
    patched = (
        bytes(base_ftm[:dpcm_pos])
        + b"DPCM SAMPLES".ljust(16, b"\x00")
        + struct.pack("<II", 1, len(bad_dpcm))
        + bad_dpcm
        + b"END"
    )
    with pytest.raises(FormatError):
        load_song_from_bytes(patched)
