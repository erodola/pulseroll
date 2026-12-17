"""Comprehensive regression tests for v1.6.2 ground-truth parity hotfixes (#208–#211)."""

from __future__ import annotations

from pulseroll import (
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosSampleData,
    ArkosSong,
    BTMADPCMSample,
    BTMDrumkitEntry,
    BTMInstrument,
    BTM_INST_ADPCM,
    BTM_INST_DRUMKIT,
    BTM_INST_FM,
    BambooTrackerSong,
    C64Feature,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES,
    DMFC64Params,
    DMFFMParams,
    DMFInstrument,
    DMFSample,
    DMFSong,
    Effect,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceSample,
    FurnaceSong,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    NESFeature,
    UGESong,
    VT2Sample,
    VT2SampleLine,
    VT2Song,
    arkos_effect,
    check_driver,
    lint_song,
    song_to_html,
)
from pulseroll.cli import build_parser


# ---------------------------------------------------------------------------
# #208: SID003 $E0..$FE, Furnace chip IDs, MD005 A-0, GEN004 .btm/.fur, VT2 GEN002
# ---------------------------------------------------------------------------


def test_208_sid003_wavesilent_and_wavecmd_not_false_flagged() -> None:
    gt = GoatTrackerSong(n_rows=16)
    gt.wave_table = [
        GoatTableEntry(left=0xE8, right=0x00),  # WAVESILENT testbit (NOT noise lockup!)
        GoatTableEntry(left=0xF1, right=0x01),  # WAVECMD (NOT noise lockup!)
        GoatTableEntry(left=0xFF, right=0x00),  # jump terminator
    ]
    rep = lint_song(gt, "sid_hardware")
    assert not any(d.code == "SID003" for d in rep.diagnostics)


def test_208_furnace_chip_ids_sid2_sid3_k053260_dualpcm_5e01() -> None:
    # K053260 (0xCC) is NOT SID2 — must return DRV000 on sid_hardware
    k05 = FurnaceSong(chips=[FurnaceChip(chip_id=0xCC, channels=4)], n_rows=16)
    rep_k = check_driver(k05, "sid_hardware")
    assert not rep_k.ok and rep_k.errors[0].code == "DRV000"

    # Real SID2 (0xF0), C64+PCM (0xE2), SID3 (0xF5) are accepted by sid_hardware
    for cid, ch in ((0xF0, 3), (0xE2, 4), (0xF5, 7)):
        s = FurnaceSong(chips=[FurnaceChip(chip_id=cid, channels=ch)], n_rows=16)
        assert not any(d.code == "DRV000" for d in check_driver(s, "sid_hardware").diagnostics)

    # YM2612 DualPCM Extended (0xBD) triggers MD002; DualPCM (0xBE) does not; 5E01 (0xF1) is NES
    dp_ext = FurnaceSong(chips=[FurnaceChip(chip_id=0xBD, channels=11)], n_rows=16)
    assert any(d.code == "MD002" for d in check_driver(dp_ext, "ym2612_psg").warnings)
    dp_std = FurnaceSong(chips=[FurnaceChip(chip_id=0xBE, channels=7)], n_rows=16)
    assert not any(d.code == "MD002" for d in check_driver(dp_std, "ym2612_psg").warnings)
    nes_5e01 = FurnaceSong(chips=[FurnaceChip(chip_id=0xF1, channels=5)], n_rows=16)
    assert check_driver(nes_5e01, "famitone2").ok is True


def test_208_md005_a0_floor_and_md001_continuation_and_scoping() -> None:
    dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16)
    dmf.instruments.append(DMFInstrument(name="FM", mode=1, fm=DMFFMParams()))
    # A-0 (semi=9) on PSG 1 is valid (~110 Hz); G#0 (semi=8) triggers MD005
    dmf.set_cell(0, 0, 6, note="A-0")
    assert not any(d.code == "MD005" for d in lint_song(dmf, "ym2612_psg").diagnostics)
    dmf.set_cell(0, 1, 6, note="G#0")
    assert any(d.code == "MD005" for d in lint_song(dmf, "ym2612_psg").warnings)

    # Furnace FM6 continuation note (instrument=None) while DAC 1701 active still triggers MD001
    fur_md = FurnaceSong(chips=[FurnaceChip(chip_id=0x83, channels=6)], n_rows=16)
    fur_md.instruments.append(FurnaceInstrument(name="FM", type=1))
    fur_md.set_cell(0, 0, 5, note="C-4", instrument=0)
    fur_md.set_cell(0, 2, 0, effects=[Effect("17", 1)])
    fur_md.set_cell(0, 4, 5, note="E-4", instrument=None)
    assert any(d.code == "MD001" for d in lint_song(fur_md, "ym2612_psg").warnings)


def test_208_gen004_btm_and_fur_and_vt2_gen002() -> None:
    # BTM: FM instrument with default adpcm_sample_idx=0 must NOT mark sample 0 as used;
    # real ADPCM + Drumkit instruments DO mark their sample_idx as used, leaving unused sample flagged!
    btm = BambooTrackerSong(n_rows=16)
    btm.samples = [
        BTMADPCMSample(index=0, raw_adpcm=b"\x00" * 16),
        BTMADPCMSample(index=1, raw_adpcm=b"\x00" * 16),
        BTMADPCMSample(index=2, raw_adpcm=b"\x00" * 16),
    ]
    btm.instruments = [
        BTMInstrument(index=0, name="FM", inst_type=BTM_INST_FM, adpcm_sample_idx=0),
        BTMInstrument(index=1, name="Kick", inst_type=BTM_INST_ADPCM, adpcm_sample_idx=1),
        BTMInstrument(index=2, name="Kit", inst_type=BTM_INST_DRUMKIT, drumkit=[BTMDrumkitEntry(key=36, sample_idx=2)]),
    ]
    rep_btm = lint_song(btm, "general")
    gen4 = [d for d in rep_btm.infos if d.code == "GEN004"]
    assert len(gen4) == 1 and gen4[0].location is not None and gen4[0].location.sample == 0

    # Furnace INS2 Amiga instrument (type=4) with omitted sample_map implies sample 0 is used
    fur = FurnaceSong(chips=[FurnaceChip(chip_id=0x81, channels=4)], n_rows=16)
    fur.instruments.append(FurnaceInstrument(name="Vox", type=4, sample_map=None))
    fur.samples.append(FurnaceSample(name="S0", raw_payload=b"\x00" * 32))
    assert not any(d.code == "GEN004" for d in lint_song(fur, "general").diagnostics)

    # Furnace NESFeature.dpcm_map (pitch, delta) must NOT mark sample[delta] as used
    fur_nes = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16)
    fur_nes.instruments.append(FurnaceInstrument(name="NES", type=0, nes_dpcm=NESFeature(use_sample_map=0, dpcm_map=[(0, 0)])))
    fur_nes.samples.append(FurnaceSample(name="Unused", depth=1, raw_payload=b"\x55" * 17))
    assert any(d.code == "GEN004" for d in lint_song(fur_nes, "general").infos)

    # VT2 GEN002 recognizes noise_or_env_shift and volume_slide on VT2SampleLine
    vt2 = VT2Song(n_rows=16)
    vt2.instruments = [
        VT2Sample(index=1, lines=[VT2SampleLine(tone=True, volume=15)]),
        VT2Sample(index=2, lines=[VT2SampleLine(volume_slide=1)]),
        VT2Sample(index=3, lines=[VT2SampleLine()]),
    ]
    vt2.set_cell(0, 0, 0, note="C-4", instrument=0)
    gen2 = [d for d in lint_song(vt2, "general").infos if d.code == "GEN002"]
    assert len(gen2) == 1 and "[1]" in gen2[0].message


# ---------------------------------------------------------------------------
# #209: NES compiler ground-truth parity (famitone2, ggsound, famistudio, nes_hardware)
# ---------------------------------------------------------------------------


def test_209_famitone2_text2data_rules() -> None:
    # Tempo != 150 and n_rows=128 are valid in text2data (no false FT2005/FT2007 warnings)
    ok_ftm = FTMSong(n_rows=128, speed=6, tempo=135)
    ok_ftm.sequences.append(FTMSequence(index=0, seq_type=0, data=[15]))
    ok_ftm.instruments.append(
        FTMInstrument(index=0, name="Pulse", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    ok_ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    rep_ok = check_driver(ok_ftm, "famitone2")
    assert rep_ok.ok is True and not rep_ok.warnings

    # 6 text2data rejections: missing vol env, forward Bxx, === release, DPCM note OOB, KEYDPCM OOB, >17 subsongs
    bad = FTMSong(n_rows=16)
    bad.instruments.append(FTMInstrument(index=0, name="NoVol"))
    bad.instruments.append(FTMInstrument(index=1, name="DPCM1", dpcm_keymap={10: (1, 15, -1)}))
    bad.sequences.append(FTMSequence(index=0, seq_type=4, data=[0, 1, 2]))  # multi-step duty warning
    bad.orders.insert_order(1, [0, 0, 0, 0, 0])
    bad.set_cell(0, 0, 0, note="release", effects=[Effect("B", 1)])  # forward B01 + release
    bad.set_cell(0, 1, 4, note="C-7")  # DPCM channel note OOB
    for i in range(17):
        bad.subsongs.append(bad.subsongs[0].copy())
    rep_bad = check_driver(bad, "famitone2")
    assert not rep_bad.ok
    err_msgs = "\n".join(d.message for d in rep_bad.errors)
    assert "no volume envelope" in err_msgs
    assert "Forward jump" in err_msgs
    assert "release" in err_msgs
    assert "KEYDPCM note index 10" in err_msgs
    assert "MAX_SUB_SONGS" in err_msgs
    assert any("only uses step 0" in d.message for d in rep_bad.warnings)
    assert any("only reads KEYDPCM from instrument 0" in d.message for d in rep_bad.warnings)


def test_209_ggsound_famistudio_and_nes_hardware_rules() -> None:
    # GGSound: C-0..B-7 valid, Fxx unsupported error, Hi-Pitch error, >256B env error, release error, missing vol env error
    gg = FTMSong(n_rows=16)
    gg.sequences.append(FTMSequence(index=0, seq_type=0, data=[15] * 260))
    gg.sequences.append(FTMSequence(index=0, seq_type=3, data=[1, 2]))
    gg.instruments.append(FTMInstrument(index=0, name="NoVol"))
    gg.set_cell(0, 0, 0, note="C-0", effects=[Effect("F", 6)])
    gg.set_cell(0, 1, 0, note="release")
    rep_gg = check_driver(gg, "ggsound")
    assert not rep_gg.ok
    assert not any(d.code == "GGS005" for d in rep_gg.diagnostics)  # C-0 is valid!
    err_txt = "\n".join(d.message for d in rep_gg.errors)
    assert "F06" in err_txt and "KeyError: 3" in err_txt and "256-byte" in err_txt and "release" in err_txt and "volume envelope" in err_txt

    # FamiStudio: Furnace 0Cxx (Note Retrigger) must NOT map to FTM Cxx; 7xy & Pulse H/I warn; FTM Cxx halt is OK
    fur_nes = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16)
    fur_nes.set_cell(0, 0, 0, note="C-4", effects=[Effect("0C", 2)])
    assert not any(d.code == "FST001" for d in check_driver(fur_nes, "famistudio").diagnostics)

    ftm_fs = FTMSong(n_rows=16)
    ftm_fs.set_cell(0, 0, 0, note="C-4", effects=[Effect("C", 0)])  # Halt supported
    assert not any(d.code == "FST001" for d in check_driver(ftm_fs, "famistudio").diagnostics)
    ftm_fs.set_cell(0, 1, 0, note="C-4", effects=[Effect("7", 0x34)])
    ftm_fs.set_cell(0, 2, 0, note="C-4", effects=[Effect("H", 0x12)])
    assert len([d for d in check_driver(ftm_fs, "famistudio").warnings if d.code == "FST001"]) == 2

    # NES hardware: 2A03 Pulse and Triangle both share A-0 floor in tracker notation (A-3 = 440 Hz);
    # depth=0/8 Furnace PCM & DMF PCM skipped in DPCM bank
    nes_hw = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16)
    nes_hw.set_cell(0, 0, 0, note="G#0")  # Pulse < A-0 -> warns NES004
    nes_hw.set_cell(0, 1, 0, note="A-0")  # Pulse A-0 -> valid!
    nes_hw.set_cell(0, 0, 2, note="A-0")  # Triangle A-0 -> valid!
    nes_hw.samples.extend(FurnaceSample(name=f"P{i}", depth=8, raw_payload=b"\x00" * 100) for i in range(70))
    rep_hw = check_driver(nes_hw, "nes_hardware")
    assert rep_hw.ok is True  # 70 depth=8 samples NOT counted as DPCM
    nes4 = [d for d in rep_hw.warnings if d.code == "NES004"]
    assert len(nes4) == 1 and nes4[0].location is not None and nes4[0].location.channel == 0

    dmf_nes = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=16)
    dmf_nes.samples.append(DMFSample(name="PCM", depth=8, raw_payload=b"\x00" * 10000))
    assert check_driver(dmf_nes, "nes_hardware").ok is True


# ---------------------------------------------------------------------------
# #210: Game Boy, GoatTracker gt2reloc/SID, and Arkos AkgExporter parity
# ---------------------------------------------------------------------------


def test_210_hugedriver_gb_rules_and_furnace_gb_normalization() -> None:
    uge = UGESong(title="HUGE210", ticks_per_row=6)
    uge.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("D", 0)])    # D00 no-op
    uge.set_cell(0, 1, 0, note="C-4", instrument=0, effects=[Effect("7", 6)])    # 7xx >= speed skips note
    uge.set_cell(0, 2, 2, note="C-4", instrument=0, effects=[Effect("A", 0x01)]) # Wave Axy corrupts Wave RAM
    uge.set_cell(0, 3, 2, note="C-4", instrument=0, effects=[Effect("9", 16)])   # Wave 910 OOB error
    uge.set_cell(0, 4, 3, note="C-3", instrument=0)                              # CH4 clock shift 14 silent LFSR
    uge.set_cell(0, 5, 3, note="E-8", instrument=0)                              # CH4 note_code >= 64 underflow
    rep = check_driver(uge, "hugedriver")
    assert not rep.ok
    assert any(d.code == "HUGE002" and "waves table" in d.message for d in rep.errors)
    warn_txt = "\n".join(d.message for d in rep.warnings)
    assert "D00 is a no-op" in warn_txt
    assert "silently skips" in warn_txt
    assert "corrupts DMG Wave RAM" in warn_txt
    assert "clock shift 14" in warn_txt
    assert "underflows hUGEDriver" in warn_txt

    # Furnace GB 2-char semantically aligned effects normalized (0F00 -> F00, 0A10 -> A10 on CH3 Wave)
    fur_gb = FurnaceSong(chips=[FurnaceChip(chip_id=0x04, channels=4)], n_rows=64)
    fur_gb.set_cell(0, 1, 0, effects=[Effect("0F", 0)])
    fur_gb.set_cell(0, 2, 2, note="C-4", effects=[Effect("0A", 0x10)])
    rep_fgb = check_driver(fur_gb, "hugedriver")
    assert {"HUGE003", "HUGE005"}.issubset({d.code for d in rep_fgb.warnings})


def test_210_gt2reloc_and_sid_hardware_rules() -> None:
    gt = GoatTrackerSong(n_rows=16, pal=True)
    gt.wave_table = [
        GoatTableEntry(left=0xF0, right=0x00),  # illegal $F0 wavecmd
        GoatTableEntry(left=0xFF, right=0x00),  # $FF jump target
        GoatTableEntry(left=0x41, right=0x00),  # missing $FF terminator
    ]
    gt.instruments = [
        GoatInstrument(name="JumpPtr", wave_ptr=2),
        GoatInstrument(name="NoTerm", wave_ptr=3),
        GoatInstrument(name="OOBPtr", wave_ptr=9),
    ]
    gt.set_cell(0, 0, 0, note="C-4", instrument=0)
    gt.set_cell(0, 1, 0, note="D-4", instrument=1)
    gt.set_cell(0, 2, 0, note="E-4", instrument=2)
    rep_gt = check_driver(gt, "gt2_standard")
    assert not rep_gt.ok
    err_txt = "\n".join(d.message for d in rep_gt.errors)
    assert "$F0" in err_txt and "$FF jump" in err_txt and "without a $FF terminator" in err_txt and "TABLE EXECUTION OVERFLOWS" in err_txt

    # PAL B-7 overflows 16-bit SID frequency register (> $FFFF)
    fur_pal = FurnaceSong(chips=[FurnaceChip(chip_id=0x07, channels=3)], n_rows=16)
    fur_pal.subsongs[0].tick_hz = 50.0
    fur_pal.set_cell(0, 0, 0, note="B-7")
    rep_sid = check_driver(fur_pal, "sid_hardware")
    assert any(d.code == "SID002" and "B-7" in d.message for d in rep_sid.warnings)

    # Multi-chip Furnace (Amiga 4ch + 1x C64 3ch) must NOT false-fire SID001 (only 3 SID voices!)
    fur_mc = FurnaceSong(
        chips=[FurnaceChip(chip_id=0x81, channels=4), FurnaceChip(chip_id=0x07, channels=3)],
        n_rows=16,
    )
    fur_mc.instruments.append(FurnaceInstrument(name="NoiseTri", c64=C64Feature(flags1=0x09)))  # tri + noise lockup
    rep_mc = check_driver(fur_mc, "sid_hardware")
    assert not any(d.code == "SID001" for d in rep_mc.diagnostics)
    assert any(d.code == "SID003" and "LFSR" in d.message for d in rep_mc.warnings)

    # DMF C64 combined waveform check
    dmf_c64 = DMFSong(system_id=DMF_SYSTEM_C64_8580, n_rows=16)
    dmf_c64.instruments.append(DMFInstrument(name="Comb", c64=DMFC64Params(tri_on=True, pulse_on=True)))
    assert any(d.code == "SID003" for d in check_driver(dmf_c64, "sid_hardware").warnings)


def test_210_arkos_psg_sample_cap_arpeggio_cap_and_shared_hw_conflicts() -> None:
    aks = ArkosSong(n_rows=16)
    # AT3 "sample" (not just "digi") > 65,535 bytes triggers hard error
    aks.instruments.append(
        ArkosInstrument(
            name="BigSample",
            instrument_type="sample",
            sample=ArkosSampleData(pcm_u8=b"\x80" * 65_536),
        )
    )
    # Shared R6 noise & R11-R13 hardware envelope conflict on same PSG row
    aks.instruments.append(
        ArkosInstrument(name="N1", cells=[ArkosInstrumentCell(volume=15, noise=5, link="hardwareOnly", hardware_envelope=8)])
    )
    aks.instruments.append(
        ArkosInstrument(name="N2", cells=[ArkosInstrumentCell(volume=15, noise=12, link="hardwareOnly", hardware_envelope=12)])
    )
    aks.set_cell(0, 0, 0, note="C-4", instrument=2)
    aks.set_cell(0, 0, 1, note="E-4", instrument=3)

    # > 255 unique inline arpeggios triggers PSG004 hard error
    for idx in range(256):
        r = idx % 16
        ch = (idx // 16) % 3
        if idx >= 48 and idx % 48 == 0:
            aks.insert_order(len(aks.orders), [len(aks.orders) * 3 + c for c in range(3)])
        o = idx // 48
        aks.set_effect(o, r, ch, arkos_effect("arpeggio4Notes", idx + 1))

    rep = check_driver(aks, "arkos_psg")
    assert not rep.ok
    assert {"PSG002", "PSG004"}.issubset({d.code for d in rep.errors})
    psg5 = [d for d in rep.warnings if d.code == "PSG005"]
    assert len(psg5) == 2  # both noise conflict and hw envelope conflict


# ---------------------------------------------------------------------------
# #211: HTML max_seconds=0.0 fallback & CLI html --help --lint wording
# ---------------------------------------------------------------------------


def test_211_html_max_seconds_zero_and_cli_lint_help() -> None:
    ftm = FTMSong(n_rows=32, title="ZeroSec")
    ftm.instruments.append(FTMInstrument(index=0, name="Pulse"))
    for r in range(32):
        ftm.set_cell(0, r, 0, note="C-4", instrument=0)

    doc = song_to_html(ftm, max_seconds=0.0)
    # Must NOT fall back to full-song scan emitting note rectangles
    assert 'class="pr-note"' not in doc

    # CLI html --help documents comma-separated --lint
    parser = build_parser()
    html_help = parser._subparsers._group_actions[0].choices["html"].format_help()  # type: ignore[union-attr]
    assert "repeatable or comma-separated" in html_help
