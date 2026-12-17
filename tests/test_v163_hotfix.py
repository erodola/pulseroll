"""Regression tests for v1.6.3 linter regression fixes and compiler/corpus parity (#213–#215)."""

from __future__ import annotations

from pulseroll import (
    C64Feature,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES,
    DMFFMParams,
    DMFInstrument,
    DMFSong,
    Effect,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceChip,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    check_driver,
    lint_song,
)
from pulseroll.lint import _gt2_packed_pattern_bytes


# ---------------------------------------------------------------------------
# #213: NES004 Pulse A-0 floor & Furnace SID003 macro code==3 + C64 guard
# ---------------------------------------------------------------------------


def test_213_nes004_pulse_a0_floor_across_ftm_fur_dmf() -> None:
    # A-0 (semi=9, period 2033 <= 2047) and G#1 (semi=20, period 1076) are valid on 2A03 Pulse;
    # G#0 (semi=8, period 2154 > 2047) triggers NES004.
    ftm = FTMSong(n_rows=16)
    ftm.set_cell(0, 0, 0, note="A-0")
    ftm.set_cell(0, 1, 0, note="G#1")
    ftm.set_cell(0, 2, 2, note="A-0")
    assert not any(d.code == "NES004" for d in check_driver(ftm, "nes_hardware").diagnostics)

    ftm.set_cell(0, 3, 0, note="G#0")
    nes4 = [d for d in check_driver(ftm, "nes_hardware").warnings if d.code == "NES004"]
    assert len(nes4) == 1 and nes4[0].location is not None and nes4[0].location.row == 3

    fur = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16)
    fur.set_cell(0, 0, 0, note="A-0")
    fur.set_cell(0, 1, 0, note="G#1")
    assert not any(d.code == "NES004" for d in check_driver(fur, "nes_hardware").diagnostics)
    fur.set_cell(0, 2, 0, note="G#0")
    assert any(d.code == "NES004" for d in check_driver(fur, "nes_hardware").warnings)

    dmf = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=16)
    dmf.set_cell(0, 0, 0, note="A-0")
    assert not any(d.code == "NES004" for d in check_driver(dmf, "nes_hardware").diagnostics)
    dmf.set_cell(0, 1, 0, note="G#0")
    assert any(d.code == "NES004" for d in check_driver(dmf, "nes_hardware").warnings)


def test_213_furnace_sid003_macro_code_3_and_c64_guard() -> None:
    # Pitch macro (code == 4) with negative offsets (-150 & 0xF == 10) must NOT fire SID003
    fur_pitch = FurnaceSong(chips=[FurnaceChip(chip_id=0x07, channels=3)], n_rows=16)
    fur_pitch.instruments.append(
        FurnaceInstrument(
            name="PitchOnly",
            type=3,
            c64=C64Feature(flags1=0x04),  # pulse only
            macros=[FurnaceMacro(code=4, data=[-487, -150, -71, 55])],
        )
    )
    assert not any(d.code == "SID003" for d in check_driver(fur_pitch, "sid_hardware").diagnostics)

    # Non-C64 instrument (e.g. PCE wavetable type=5) with wave macro (code == 3) in multi-chip song must NOT fire SID003
    fur_mc = FurnaceSong(
        chips=[FurnaceChip(chip_id=0x07, channels=3), FurnaceChip(chip_id=0x05, channels=6)],
        n_rows=16,
    )
    fur_mc.instruments.append(
        FurnaceInstrument(
            name="PCEWave",
            type=5,
            macros=[FurnaceMacro(code=3, data=[8, 12, 15, 11])],
        )
    )
    assert not any(d.code == "SID003" for d in check_driver(fur_mc, "sid_hardware").diagnostics)

    # Real C64 instrument (type == 3) with WAVE macro (code == 3) combining noise+other DOES fire SID003
    fur_real = FurnaceSong(chips=[FurnaceChip(chip_id=0x07, channels=3)], n_rows=16)
    fur_real.instruments.append(
        FurnaceInstrument(
            name="Hellcharger",
            type=3,
            macros=[FurnaceMacro(code=3, data=[8, 12, 15, 11])],
        )
    )
    rep = check_driver(fur_real, "sid_hardware")
    assert any(d.code == "SID003" and "LFSR" in d.message for d in rep.warnings)


# ---------------------------------------------------------------------------
# #214: gt2reloc parity (unused insts, indirect $FF jump, fx dedup) & ggsound 256B block
# ---------------------------------------------------------------------------


def test_214_gt2_unused_instrument_pointers_do_not_error() -> None:
    # Matches official sixpack.sng: unused instrument pointing to $FF jump row does not fail gt2reloc
    gt = GoatTrackerSong(n_rows=16)
    gt.wave_table = [
        GoatTableEntry(left=0x41, right=0x00),
        GoatTableEntry(left=0xFF, right=0x00),
    ]
    gt.instruments = [
        GoatInstrument(name="UsedOK", wave_ptr=1),
        GoatInstrument(name="UnusedFF", wave_ptr=2),
        GoatInstrument(name="UnusedOOB", wave_ptr=99),
    ]
    gt.set_cell(0, 0, 0, note="C-4", instrument=0)
    rep = check_driver(gt, "gt2_standard")
    assert rep.ok is True
    assert any(d.code == "GT2005" for d in rep.warnings)

    # Using that broken instrument turns GT2005 into a hard error
    gt.set_cell(0, 1, 0, note="D-4", instrument=1)
    rep2 = check_driver(gt, "gt2_standard")
    assert rep2.ok is False
    assert any(d.code == "GT2005" for d in rep2.errors)


def test_214_gt2_indirect_ff_jump_overflow_and_cycle() -> None:
    # Row 1 -> Row 2 ($FF 03) -> Row 3 (no terminator) -> overflows!
    gt_ovf = GoatTrackerSong(n_rows=16)
    gt_ovf.wave_table = [
        GoatTableEntry(left=0x41, right=0x00),
        GoatTableEntry(left=0xFF, right=0x03),
        GoatTableEntry(left=0x21, right=0x00),
    ]
    gt_ovf.instruments = [GoatInstrument(name="IndirectOvf", wave_ptr=1)]
    gt_ovf.set_cell(0, 0, 0, note="C-4", instrument=0)
    rep_ovf = check_driver(gt_ovf, "gt2_standard")
    assert rep_ovf.ok is False
    assert any(d.code == "GT2001" and "overflows" in d.message for d in rep_ovf.errors)

    # Row 1 -> Row 2 ($FF 01) loops back cleanly -> valid!
    gt_loop = GoatTrackerSong(n_rows=16)
    gt_loop.wave_table = [
        GoatTableEntry(left=0x41, right=0x00),
        GoatTableEntry(left=0xFF, right=0x01),
    ]
    gt_loop.instruments = [GoatInstrument(name="CleanLoop", wave_ptr=1)]
    gt_loop.set_cell(0, 0, 0, note="C-4", instrument=0)
    assert check_driver(gt_loop, "gt2_standard").ok is True


def test_214_gt2_packed_pattern_deduplicates_repeated_effects() -> None:
    # 100-row pattern with alternating instruments + repeated 510 packs to exact 203 bytes (<= 256)
    gt = GoatTrackerSong(n_rows=100)
    gt.instruments = [GoatInstrument(name="I0"), GoatInstrument(name="I1")]
    for r in range(100):
        gt.set_cell(0, r, 0, note="C-4", instrument=r % 2, effects=[Effect("5", 0x10)])
    tr = gt.subsongs[0].tracks[0][0]
    assert _gt2_packed_pattern_bytes(tr, no_effects=False) == 203
    assert check_driver(gt, "gt2_standard").ok is True

    # Varying effect parameter every row cannot deduplicate -> ~401 bytes (> 256) -> GT2004 error
    gt_big = GoatTrackerSong(n_rows=100)
    gt_big.instruments = [GoatInstrument(name="I0"), GoatInstrument(name="I1")]
    for r in range(100):
        gt_big.set_cell(0, r, 0, note="C-4", instrument=r % 2, effects=[Effect("5", (r % 255) + 1)])
    rep_big = check_driver(gt_big, "gt2_standard")
    assert rep_big.ok is False
    assert any(d.code == "GT2004" and "256-byte" in d.message for d in rep_big.errors)


def test_214_ggsound_compact_256b_instrument_block() -> None:
    # Unattached arpeggio default is 1 byte (ENV_STOP); default vol/pitch/duty are 2 bytes ([0, ENV_STOP]).
    # vol(250, loop=-1): 5 header + 251 vol + 2 pitch + 2 duty + 1 arp = 261B (> 256) -> error
    s1 = FTMSong(n_rows=16)
    s1.sequences.append(FTMSequence(index=0, seq_type=0, data=[15] * 250))
    s1.instruments.append(
        FTMInstrument(index=0, name="Vol250", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    rep1 = check_driver(s1, "ggsound")
    assert rep1.ok is False
    assert any(d.code == "GGS006" and "261 bytes" in d.message for d in rep1.errors)

    # vol(130) + pitch(130): 5 header + 131 + 131 + 2 duty + 1 arp = 270B (> 256) -> error
    s2 = FTMSong(n_rows=16)
    s2.sequences.append(FTMSequence(index=0, seq_type=0, data=[15] * 130))
    s2.sequences.append(FTMSequence(index=0, seq_type=2, data=[1] * 130))
    s2.instruments.append(
        FTMInstrument(index=0, name="Split271", sequences=[(True, 0), (False, 0), (True, 0), (False, 0), (False, 0)])
    )
    rep2 = check_driver(s2, "ggsound")
    assert rep2.ok is False
    assert any(d.code == "GGS006" and "270 bytes" in d.message for d in rep2.errors)

    # vol(245, loop=-1): 5 + 246 + 2 + 2 + 1 = 256B -> fits! Adding loop=0 makes 257B -> error!
    s3 = FTMSong(n_rows=16)
    s3.sequences.append(FTMSequence(index=0, seq_type=0, data=[15] * 245, loop=-1))
    s3.instruments.append(
        FTMInstrument(index=0, name="Exact256", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    assert check_driver(s3, "ggsound").ok is True
    s3.sequences[0].loop = 0
    rep3 = check_driver(s3, "ggsound")
    assert rep3.ok is False
    assert any(d.code == "GGS006" and "257 bytes" in d.message for d in rep3.errors)


# ---------------------------------------------------------------------------
# #215: Furnace/DMF GB hugedriver mapping, DMF MD001 & DualPCM FM6, Furnace GEN004 IDs
# ---------------------------------------------------------------------------


def test_215_hugedriver_furnace_dmf_effect_mapping_and_multichip_channel_scoping() -> None:
    # Furnace GB: 0D00 (0-based row 0 break), 0A00 (stop vol slide on CH3), 0B00 (0-based order 0) are clean!
    fur_clean = FurnaceSong(chips=[FurnaceChip(chip_id=0x04, channels=4)], n_rows=64)
    fur_clean.set_cell(0, 0, 0, note="C-4", effects=[Effect("0D", 0)])
    fur_clean.set_cell(0, 1, 2, note="C-4", effects=[Effect("0A", 0)])
    fur_clean.set_cell(0, 2, 0, note="E-4", effects=[Effect("0B", 0)])
    rep_clean = check_driver(fur_clean, "hugedriver")
    assert rep_clean.ok is True and not rep_clean.warnings

    # DMF GB: 0D00 does NOT trigger false D00 no-op warning
    dmf_gb = DMFSong(system_id=DMF_SYSTEM_GB, n_rows=64)
    dmf_gb.set_cell(0, 0, 0, note="C-4", effects=[Effect("0D", 0)])
    assert check_driver(dmf_gb, "hugedriver").ok is True and not check_driver(dmf_gb, "hugedriver").warnings

    # Furnace 07xx (Tremolo), 09xx (Groove), 0Cxx (Retrigger) must NOT map to UGE 7/9/C quirks;
    # they are unsupported effects (HUGE002), not false HUGE003/HUGE005 warnings.
    fur_fx = FurnaceSong(chips=[FurnaceChip(chip_id=0x04, channels=4)], n_rows=64)
    fur_fx.set_cell(0, 0, 0, note="C-4", effects=[Effect("07", 0)])
    fur_fx.set_cell(0, 1, 2, note="C-4", effects=[Effect("09", 16)])
    fur_fx.set_cell(0, 2, 2, note="C-4", effects=[Effect("0C", 0x80)])
    rep_fx = check_driver(fur_fx, "hugedriver")
    assert not any(d.code in ("HUGE003", "HUGE005") for d in rep_fx.warnings)
    assert len([d for d in rep_fx.errors if d.code == "HUGE002"]) == 3

    # Multi-chip Furnace (5x 0xC0 PCM DAC + 1x 0x04 GB at ch 5..8):
    # ch 2 is PCM DAC (NOT GB CH3 Wave) -> must NOT fire HUGE003; ch 7 IS GB CH3 Wave -> DOES fire HUGE003!
    fur_mc = FurnaceSong(
        chips=[FurnaceChip(chip_id=0xC0, channels=1) for _ in range(5)] + [FurnaceChip(chip_id=0x04, channels=4)],
        n_rows=64,
    )
    fur_mc.set_cell(0, 0, 2, note="C-4", effects=[Effect("0A", 0x10)])  # PCM ch 2
    fur_mc.set_cell(0, 0, 7, note="C-4", effects=[Effect("0A", 0x10)])  # GB local ch 2
    huge3 = [d for d in check_driver(fur_mc, "hugedriver").warnings if d.code == "HUGE003"]
    assert len(huge3) == 1 and huge3[0].location is not None and huge3[0].location.channel == 7


def test_215_dmf_md001_bare_dac_notes_and_furnace_dualpcm_fm6() -> None:
    # DMF Genesis: after 1701, bare notes (instrument=None) on FM6 are DAC drum hits, NOT FM6 conflicts
    dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16)
    dmf.instruments.append(DMFInstrument(name="FM", mode=1, fm=DMFFMParams()))
    dmf.set_cell(0, 0, 5, note="C-4", instrument=0)
    dmf.set_cell(0, 2, 0, effects=[Effect("17", 1)])
    dmf.set_cell(0, 4, 5, note="C-3", instrument=None)
    assert not any(d.code == "MD001" for d in lint_song(dmf, "ym2612_psg").warnings)

    # Explicit FM instrument while 1701 active on DMF still fires MD001
    dmf.set_cell(0, 6, 5, note="E-4", instrument=0)
    assert any(d.code == "MD001" for d in lint_song(dmf, "ym2612_psg").warnings)

    # Furnace DualPCM (0xBE, FM6=ch 5) and DualPCM Extended (0xBD, FM6=ch 8) resolve FM6 for MD001
    for cid, ch_count, fm6_ch in ((0xBE, 7, 5), (0xBD, 11, 8)):
        fur_dp = FurnaceSong(chips=[FurnaceChip(chip_id=cid, channels=ch_count)], n_rows=16)
        fur_dp.instruments.append(FurnaceInstrument(name="FM", type=1))
        fur_dp.set_cell(0, 0, 0, effects=[Effect("17", 1)])
        fur_dp.set_cell(0, 1, fm6_ch, note="C-4", instrument=0)
        assert any(d.code == "MD001" for d in check_driver(fur_dp, "ym2612_psg").warnings)


def test_215_furnace_gen004_div_instrument_type_ids() -> None:
    # ES5506 (27) and RF5C68 (42) with omitted SM imply sample 0 is used
    for inst_type in (27, 42):
        s = FurnaceSong(chips=[FurnaceChip(chip_id=0x81, channels=4)], n_rows=16)
        s.instruments.append(FurnaceInstrument(name="SampleChip", type=inst_type, sample_map=None))
        s.samples.append(FurnaceSample(name="S0", raw_payload=b"\x00" * 32))
        assert not any(d.code == "GEN004" for d in lint_song(s, "general").infos)

    # ESFM (55) is an FM synth (NOT sample-based!) — unused sample 0 MUST be flagged by GEN004
    esfm = FurnaceSong(chips=[FurnaceChip(chip_id=0x81, channels=4)], n_rows=16)
    esfm.instruments.append(FurnaceInstrument(name="ESFMPatch", type=55, sample_map=None))
    esfm.samples.append(FurnaceSample(name="Unused", raw_payload=b"\x00" * 32))
    assert any(d.code == "GEN004" for d in lint_song(esfm, "general").infos)
