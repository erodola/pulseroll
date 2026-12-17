"""Comprehensive tests for hardware and sound-driver constraint linting (#123)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pulseroll import (
    ArkosInstrument,
    ArkosPSGConfig,
    ArkosSong,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMFFMOperator,
    DMFFMParams,
    DMFInstrument,
    DMFSong,
    EXP_VRC6,
    EXP_N163,
    Effect,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceChip,
    FurnaceSong,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    LSDJSong,
    LintDiagnostic,
    LintLocation,
    LintReport,
    UGESong,
    check_driver,
    lint_song,
    list_lint_targets,
    register_lint_target,
)
from pulseroll.cli import main as cli_main


def test_list_lint_targets_contains_all_builtin_profiles() -> None:
    targets = list_lint_targets()
    names = {t.name for t in targets}
    expected = {
        "general",
        "nes_hardware",
        "famitone2",
        "ggsound",
        "famistudio",
        "hugedriver",
        "lsdj_sram",
        "dmg_hardware",
        "ym2612_psg",
        "gt2_standard",
        "sid_hardware",
        "arkos_psg",
    }
    assert expected.issubset(names)
    for t in targets:
        assert t.description


def test_general_lint_unreachable_unused_oob_and_serialization() -> None:
    song = FTMSong(n_rows=16, title="GeneralTest")
    song.instruments.append(FTMInstrument(index=0, name="Used"))
    song.instruments.append(FTMInstrument(index=1, name="Unused"))
    song.set_cell(0, 0, 0, note="C-4", instrument=0)
    # Jump back to order 0 at row 4, making order 1 unreachable
    song.orders.insert_order(1, [1, 1, 1, 1, 1])
    song.set_effect(0, 4, 0, Effect("B", 0))
    song.set_cell(1, 0, 0, note="E-4", instrument=0)
    # OOB instrument reference
    song.set_cell(0, 2, 1, note="G-4", instrument=9)
    # Unused track in bank
    song.subsongs[0].tracks[0][99] = song.subsongs[0].tracks[0][0].copy()
    # Unused DPCM sample
    song.samples.append(FTMDPCMSample(index=0, name="Kick", raw_payload=b"\x55" * 17))
    song.load_warnings.append("Synthetic load warning")

    rep = song.lint("general")
    assert isinstance(rep, LintReport)
    assert rep.ok is True
    codes = {d.code for d in rep.diagnostics}
    assert {"GEN001", "GEN002", "GEN003", "GEN004", "GEN005", "GEN008"}.issubset(codes)

    d_dict = rep.to_dict()
    assert d_dict["target"] == "general"
    assert d_dict["ok"] is True
    assert d_dict["summary"]["total"] == len(rep.diagnostics)
    parsed = json.loads(rep.to_json())
    assert parsed["summary"]["warnings"] == len(rep.warnings)
    assert "GEN001" in rep.format_text()

    # Cap diagnostics
    capped = lint_song(song, "general", max_diagnostics=2)
    assert len(capped.diagnostics) == 2
    assert capped.truncated is True


def test_famitone2_clean_and_violation_checks() -> None:
    clean = FTMSong(n_rows=32, speed=6, tempo=150)
    clean.sequences.append(FTMSequence(index=0, seq_type=0, data=[15]))
    clean.instruments.append(
        FTMInstrument(index=0, name="Pulse", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    clean.set_cell(0, 0, 0, note="C-4", instrument=0)
    clean.set_effect(0, 16, 0, Effect("D", 0))
    clean_rep = check_driver(clean, "famitone2")
    assert clean_rep.ok is True
    assert len(clean_rep.errors) == 0

    bad = FTMSong(expansion=EXP_VRC6, n_rows=128, speed=6, tempo=140)
    bad.instruments.append(FTMInstrument(index=0, name="Pulse"))
    bad.sequences.append(FTMSequence(index=0, seq_type=0, release=2, data=[15, 12, 8]))
    bad.sequences.append(FTMSequence(index=0, seq_type=3, data=[1, 2]))
    bad.subsongs[0].effect_columns[0] = 2
    bad.set_cell(0, 0, 0, note="C-0", instrument=0, volume=10, effects=[Effect("0", 0x37), Effect("B", 0)])
    bad.set_cell(0, 1, 0, note="C-7", instrument=0, effects=[Effect("D", 4)])
    bad.set_cell(0, 2, 0, note="C-4", instrument=0, effects=[Effect("F", 0x90)])
    # Oversized DPCM (> 16 KiB)
    bad.samples.append(FTMDPCMSample(index=0, name="Huge", raw_payload=b"\xAA" * 17000))

    rep = lint_song(bad, "famitone2")
    assert rep.ok is False
    codes = {d.code for d in rep.diagnostics}
    assert {"FT2001", "FT2002", "FT2003", "FT2004", "FT2005", "FT2006"}.issubset(codes)


def test_ggsound_famistudio_and_nes_hardware() -> None:
    ftm = FTMSong(expansion=EXP_VRC6 | EXP_N163, n_rows=32)
    ftm.instruments.append(FTMInstrument(index=0, name="Lead"))
    ftm.set_cell(0, 0, 0, note="C-0", instrument=0, volume=8, effects=[Effect("W", 4)])
    ftm.samples.append(FTMDPCMSample(index=0, name="OddLen", raw_payload=b"\x55" * 20))

    gg = lint_song(ftm, "ggsound")
    assert gg.ok is False
    assert {"GGS001", "GGS002", "GGS003"}.issubset({d.code for d in gg.diagnostics})

    fs = lint_song(ftm, "famistudio")
    assert fs.ok is False
    assert {"FST001", "FST003"}.issubset({d.code for d in fs.diagnostics})

    hw = lint_song(ftm, "nes_hardware")
    assert {"NES001", "NES002", "NES004"}.issubset({d.code for d in hw.diagnostics})


def test_game_boy_hugedriver_dmg_and_lsdj_sram() -> None:
    uge = UGESong(title="GB")
    uge.set_cell(0, 0, 0, note="C-3", instrument=0)
    assert lint_song(uge, "hugedriver").ok is True

    uge.set_cell(0, 0, 0, note="C-3", instrument=0, effects=[Effect("7", 0)])
    uge.set_cell(0, 1, 2, note="C-4", instrument=0, effects=[Effect("C", 0x30)])
    uge.set_cell(0, 2, 0, effects=[Effect("F", 0)])
    uge.duty_instruments[0].length_enabled = True
    uge.duty_instruments[0].length = 0
    uge.duty_instruments[1].subpattern_enabled = True

    rep_huge = lint_song(uge, "hugedriver")
    assert {"HUGE003", "HUGE004", "HUGE005"}.issubset({d.code for d in rep_huge.diagnostics})

    # Furnace GB with B-1 (< DMG C-2 floor in Furnace octave convention) triggers DMG001,
    # while C-2 is the valid 65.41 Hz hardware floor; 32 rows triggers HUGE001
    fur_gb = FurnaceSong(chips=[FurnaceChip(chip_id=0x04, channels=4)], n_rows=32)
    fur_gb.set_cell(0, 0, 0, note="B-1")
    rep_dmg = lint_song(fur_gb, "dmg_hardware")
    assert "DMG001" in {d.code for d in rep_dmg.diagnostics}
    assert not lint_song(fur_gb, "hugedriver").ok
    assert "HUGE001" in {d.code for d in lint_song(fur_gb, "hugedriver").errors}

    # LSDJ SRAM profile
    lsdj = LSDJSong(name="SRAMCHK")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("#19", 1)])
    rep_lsdj = lint_song(lsdj, "lsdj_sram")
    assert rep_lsdj.ok is True
    assert "LSDJ005" in {d.code for d in rep_lsdj.warnings}


def test_megadrive_sid_and_arkos_psg_targets() -> None:
    dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS_EXT, n_rows=16)
    ops = [DMFFMOperator(ssg_eg=0x08) for _ in range(4)]
    dmf.instruments.append(DMFInstrument(name="FM", mode=1, fm=DMFFMParams(operators=ops)))
    dmf.set_cell(0, 0, 8, note="C-4", instrument=0, effects=[Effect("17", 1)])
    dmf.set_cell(0, 1, 8, note="E-4", instrument=0)
    dmf.set_cell(0, 0, 9, note="C-0")  # PSG 1 below A-0 floor
    rep_md = lint_song(dmf, "ym2612_psg")
    assert {"MD001", "MD002", "MD003", "MD005"}.issubset({d.code for d in rep_md.diagnostics})

    # Standard Genesis clean check
    dmf_clean = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16)
    assert lint_song(dmf_clean, "ym2612_psg").ok is True

    # GoatTracker 2 + SID hardware
    gt = GoatTrackerSong(n_channels=6, speed_multiplier=2)
    gt.wave_table.append(GoatTableEntry(left=0x31, right=0x00))  # tri + saw combined
    gt.instruments.append(GoatInstrument(name="NoHR", ad=0x09, sr=0x00, gate_timer=0, first_wave=0, wave_ptr=9))
    rep_gt2 = lint_song(gt, "gt2_standard")
    assert {"GT2002", "GT2003", "GT2005"}.issubset({d.code for d in rep_gt2.diagnostics})
    rep_sid = lint_song(gt, "sid_hardware")
    assert {"SID001", "SID003"}.issubset({d.code for d in rep_sid.diagnostics})

    # Arkos multi-PSG
    aks = ArkosSong(psgs=[ArkosPSGConfig.atari_st(), ArkosPSGConfig.cpc()], replay_frequency_hz=100.0)
    aks.instruments.append(ArkosInstrument(name="Lead"))
    rep_psg = lint_song(aks, "arkos_psg")
    assert {"PSG001", "PSG003"}.issubset({d.code for d in rep_psg.diagnostics})


def test_incompatible_target_and_custom_registry() -> None:
    uge = UGESong(title="Wrong")
    rep = lint_song(uge, "famitone2")
    assert rep.ok is False
    assert rep.errors[0].code == "DRV000"

    with pytest.raises(ValueError, match="Unknown lint target"):
        lint_song(uge, "nonexistent_driver")

    def _custom_check(song: object, subsongs: object) -> list[LintDiagnostic]:
        del song, subsongs
        return [
            LintDiagnostic(
                severity="warning",
                code="CUST01",
                target="custom_demo",
                message="Custom demo check fired.",
                location=LintLocation(section="custom"),
            )
        ]

    register_lint_target("custom_demo", _custom_check, description="Custom test target")
    rep_c = lint_song(uge, "custom_demo", include_general=True)
    assert rep_c.targets == ("general", "custom_demo")
    assert "CUST01" in {d.code for d in rep_c.warnings}


def test_cli_lint_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # --list-targets
    rc = cli_main(["lint", "--list-targets"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "famitone2" in out and "hugedriver" in out

    # Clean FTM file passes famitone2
    clean = FTMSong(n_rows=16, speed=6, tempo=150)
    clean.sequences.append(FTMSequence(index=0, seq_type=0, data=[15]))
    clean.instruments.append(
        FTMInstrument(index=0, name="Pulse", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    clean.set_cell(0, 0, 0, note="C-4", instrument=0)
    p_clean = tmp_path / "clean.ftm"
    clean.save(p_clean)

    rc = cli_main(["lint", str(p_clean), "--target", "famitone2"])
    assert rc == 0
    assert "OK" in capsys.readouterr().out

    # Violating FTM fails with exit code 1 and emits valid JSON
    bad = FTMSong(expansion=EXP_VRC6, n_rows=16)
    bad.set_cell(0, 0, 0, note="C-4", volume=8)
    p_bad = tmp_path / "bad.ftm"
    bad.save(p_bad)

    rc = cli_main(["lint", str(p_bad), "--target", "famitone2", "--json"])
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["summary"]["errors"] >= 2

    # --strict turns warnings into exit code 1
    uge = UGESong(title="WarnOnly")
    uge.set_cell(0, 0, 0, note="C-3", instrument=0, effects=[Effect("7", 0)])
    p_uge = tmp_path / "warn.uge"
    uge.save(p_uge)
    assert cli_main(["lint", str(p_uge), "--target", "hugedriver"]) == 0
    capsys.readouterr()
    assert cli_main(["lint", str(p_uge), "--target", "hugedriver", "--strict"]) == 1
    capsys.readouterr()

    # Missing path -> exit 2
    assert cli_main(["lint"]) == 2


# ---------------------------------------------------------------------------
# Regressions folded from v1.6.1-v1.6.4 (#201-#204, #208-#210, #213-#215, #222) + #226
# ---------------------------------------------------------------------------


from pulseroll import (  # noqa: E402
    A2MInstrument,
    A2MSong,
    ArkosInstrumentCell,
    ArkosSampleData,
    BTM_INST_ADPCM,
    BTM_INST_DRUMKIT,
    BTM_INST_FM,
    BTMADPCMSample,
    BTMDrumkitEntry,
    BTMInstrument,
    BambooTrackerSong,
    C64Feature,
    Cell,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_NES,
    DMFC64Params,
    DMFSample,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    NESFeature,
    SampleMapFeature,
    Track,
    VT2Sample,
    VT2SampleLine,
    VT2Song,
    arkos_effect,
)
from pulseroll.lint import _gt2_packed_pattern_bytes  # noqa: E402


# regression #201-#204
def test_201_lsdj003_chains_phrases_and_sav_isolation() -> None:
    # Fresh 1-chain LSDJ song must NOT false-positive 128/128 chains
    lsdj = LSDJSong(name="TINY")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_cell(0, 0, 0, note="C-5", instrument=0)
    rep = lint_song(lsdj, "lsdj_sram")
    assert not any(d.code == "LSDJ003" for d in rep.diagnostics)

    # Multi-subsong .sav: populate 240 phrases in subsong 1 ONLY (not subsong 0)
    proj1 = LSDJSong(name="HEAVY")
    proj1.set_song_chain(0, 0, 0)
    proj1.set_chain_step(0, 0, 0)
    proj1.set_cell(0, 0, 0, note="C-5", instrument=0)
    for pid in range(235):
        if pid not in proj1._projects[0].phrases:
            from pulseroll import Cell, Track

            proj1._projects[0].phrases[pid] = Track(16)
        from pulseroll import Cell

        proj1._projects[0].phrases[pid].set_cell(0, Cell(note="C-5", instrument=0))

    sav = LSDJSong(name="MAIN", container_format="sav")
    sav.set_song_chain(0, 0, 0)
    sav.set_chain_step(0, 0, 0)
    sav.set_cell(0, 0, 0, note="C-5", instrument=0)
    sav.import_project(0, proj1, name="HEAVY")

    # Linting subsong 0 must NOT see subsong 1's 235 phrases; linting subsong 1 MUST!
    rep0 = lint_song(sav, "lsdj_sram", subsong=0)
    assert not any(d.code == "LSDJ003" for d in rep0.diagnostics)
    rep1 = lint_song(sav, "lsdj_sram", subsong=1)
    assert any(d.code == "LSDJ003" and "phrase" in d.message for d in rep1.warnings)


def test_201_gen004_ftm_dpcm_keymap_and_furnace_sample_map() -> None:
    ftm = FTMSong(n_rows=16)
    inst = FTMInstrument(index=0, name="Drums", dpcm_keymap={36: (1, 15, -1)})
    ftm.instruments.append(inst)
    ftm.samples.append(FTMDPCMSample(index=0, name="Kick", raw_payload=b"\x55" * 17))
    ftm.set_cell(0, 0, 4, note="C-3", instrument=0)
    rep_ftm = lint_song(ftm, "general")
    assert not any(d.code == "GEN004" for d in rep_ftm.diagnostics)

    fur = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16)
    fur.instruments.append(FurnaceInstrument(name="Sampler", sample_map=SampleMapFeature(init_sample=0)))
    fur.samples.append(FurnaceSample(name="Snare", depth=1, raw_payload=b"\xAA" * 17))
    fur.set_cell(0, 0, 4, note="C-4", instrument=0)
    rep_fur = lint_song(fur, "general")
    assert not any(d.code == "GEN004" for d in rep_fur.diagnostics)


def test_201_gen003_arkos_and_gen002_vt2_a2m_multisubsong() -> None:
    # Fresh ArkosSong round-trip must have 0 GEN003 phantom track warnings
    aks = ArkosSong(n_rows=16)
    aks.instruments.append(ArkosInstrument(name="Lead"))
    aks.set_cell(0, 0, 0, note="C-4", instrument=1)
    rt = ArkosSong.from_bytes(aks.to_bytes())
    rep_aks = lint_song(rt, "general")
    assert not any(d.code == "GEN003" for d in rep_aks.diagnostics)

    # Multi-subsong Arkos: instrument 2 used only in subsong 1 must NOT trigger GEN002 when linting subsong=0
    aks.instruments.append(ArkosInstrument(name="BossLead"))
    aks.add_subsong(name="Boss", n_rows=16)
    aks.set_cell(0, 0, 0, note="G-4", instrument=2, subsong=1)
    rep_sub0 = lint_song(aks, "general", subsong=0)
    assert not any(d.code == "GEN002" for d in rep_sub0.diagnostics)

    # Fixed-slot blank VT2 / A2M instruments must NOT trigger GEN002
    vt2 = VT2Song(n_rows=16)
    vt2.instruments = [VT2Sample(index=i) for i in range(1, 32)]
    vt2.set_cell(0, 0, 0, note="C-4", instrument=1)
    assert not any(d.code == "GEN002" for d in lint_song(vt2, "general").diagnostics)

    a2m = A2MSong(n_rows=16)
    a2m.instruments = [A2MInstrument() for _ in range(255)]
    a2m.instruments[0].name = "Used"
    a2m.set_cell(0, 0, 0, note="C-4", instrument=0)
    assert not any(d.code == "GEN002" for d in lint_song(a2m, "general").diagnostics)


def test_202_nes_rejects_genesis_and_snes_and_handles_furnace_nes() -> None:
    # Genesis & SNES must be rejected by famitone2 with DRV000 (not matched by "nes" substring!)
    genesis_dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16)
    rep_gen = check_driver(genesis_dmf, "famitone2")
    assert not rep_gen.ok and rep_gen.errors[0].code == "DRV000"

    snes_fur = FurnaceSong(chips=[FurnaceChip(chip_id=0x87, channels=8)], n_rows=16)
    rep_snes = check_driver(snes_fur, "famitone2")
    assert not rep_snes.ok and rep_snes.errors[0].code == "DRV000"

    # Furnace NES with clean 0B00/0D00/0F06 and Noise ch=3 low note C-0 must pass famitone2 cleanly
    nes_fur = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=32)
    nes_fur.system = "Famicom"  # custom system string must NOT trigger false expansion error!
    nes_fur.set_cell(0, 0, 0, note="C-4", effects=[Effect("0F", 6)])
    nes_fur.set_cell(0, 4, 0, effects=[Effect("0D", 0)])
    nes_fur.set_cell(0, 0, 3, note="C-0")  # Noise channel exempt from melodic period check
    rep_clean = check_driver(nes_fur, "famitone2")
    assert rep_clean.ok is True

    # Furnace NES + VRC6 + FDS triggers FST003 multi-expansion error, and 5000B DPCM triggers $4013 error
    nes_multi = FurnaceSong(
        chips=[
            FurnaceChip(chip_id=0x06, channels=5),
            FurnaceChip(chip_id=0x88, channels=3),
            FurnaceChip(chip_id=0x8A, channels=1),
        ],
        n_rows=16,
    )
    nes_multi.samples.append(FurnaceSample(name="TooLong", depth=1, raw_payload=b"\x55" * 4200))
    rep_fs = check_driver(nes_multi, "famistudio")
    assert not rep_fs.ok
    assert {"FST002", "FST003"}.issubset({d.code for d in rep_fs.errors})

    # DMF NES works with famitone2
    nes_dmf = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=16)
    nes_dmf.set_cell(0, 0, 0, note="C-4", effects=[Effect("0F", 6)])
    assert check_driver(nes_dmf, "famitone2").ok is True


def test_202_ym2612_md001_row_order_and_md005_channels() -> None:
    # Row-order MD001 test: 1701 on ch=0 row=0, FM6 note on ch=5 row=5, 1700 on ch=0 row=10
    dmf = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=16)
    dmf.instruments.append(DMFInstrument(name="FM", mode=1, fm=DMFFMParams()))
    dmf.set_cell(0, 0, 0, effects=[Effect("17", 1)])
    dmf.set_cell(0, 5, 5, note="C-4", instrument=0)
    dmf.set_cell(0, 10, 0, effects=[Effect("17", 0)])
    # Noise channel ch=9 with C-1 must NOT trigger MD005 (only tone ch 6,7,8!)
    dmf.set_cell(0, 0, 9, note="C-1")
    rep = lint_song(dmf, "ym2612_psg")
    assert any(d.code == "MD001" for d in rep.warnings)
    assert not any(d.code == "MD005" for d in rep.diagnostics)

    # YM2612-only Extended Ch3 (no SN76489) with low FM notes on ch=6,7,8 must NOT trigger MD005!
    fur_ext = FurnaceSong(chips=[FurnaceChip(chip_id=0xA0, channels=9)], n_rows=16)
    fur_ext.set_cell(0, 0, 6, note="C-1")
    fur_ext.set_cell(0, 0, 7, note="C-1")
    fur_ext.set_cell(0, 0, 8, note="C-1")
    rep_ext = lint_song(fur_ext, "ym2612_psg")
    assert not any(d.code == "MD005" for d in rep_ext.diagnostics)


def test_203_hugedriver_and_dmg_hardware_accuracy() -> None:
    uge = UGESong(title="GBExact")
    # Valid low-nibble wave volume commands C00..C0F must NOT trigger HUGE003
    for r, param in enumerate((0x00, 0x01, 0x04, 0x05, 0x08, 0x0A, 0x0F)):
        uge.set_cell(0, r, 2, note="C-4", instrument=0, effects=[Effect("C", param)])
    # length_enabled=True, length=0 is valid 0.25s longest DMG duration (NOT instant silence!)
    uge.duty_instruments[0].length_enabled = True
    uge.duty_instruments[0].length = 0
    # Subpattern with only a jump/effect is NOT empty
    uge.duty_instruments[1].subpattern_enabled = True
    uge.duty_instruments[1].subpattern[0].jump = 1
    rep_clean = lint_song(uge, "hugedriver")
    assert rep_clean.ok is True
    assert not any(d.code in ("HUGE003", "HUGE004") for d in rep_clean.diagnostics)

    # High-nibble C80 IS wrong on hUGEDriver (nibble-swapped to 0x08 -> 25%) -> triggers HUGE003
    uge.set_cell(0, 10, 2, note="C-4", instrument=0, effects=[Effect("C", 0x80)])
    assert any(d.code == "HUGE003" for d in lint_song(uge, "hugedriver").warnings)

    # 128 orders overflows 8-bit order_cnt = 2*n_orders -> HUGE006 ERROR
    for _ in range(127):
        uge.orders.insert_order(len(uge.orders), [0, 0, 0, 0])
    assert len(uge.orders) == 128
    rep_ovf = lint_song(uge, "hugedriver")
    assert not rep_ovf.ok
    assert any(d.code == "HUGE006" for d in rep_ovf.errors)

    # Multi-chip Furnace (OPZ 8ch + GB 4ch):
    # - OPZ low note C-0 must NOT trigger DMG001
    # - GB Pulse C-2 (ch 8) is valid (65.41 Hz)
    # - GB Wave C-1 (ch 10) is valid (32.70 Hz)
    # - GB Wave B-0 (ch 10) triggers DMG001
    fur_mc = FurnaceSong(
        chips=[FurnaceChip(chip_id=0x98, channels=8), FurnaceChip(chip_id=0x04, channels=4)],
        n_rows=16,
    )
    fur_mc.set_cell(0, 0, 0, note="C-0")   # OPZ
    fur_mc.set_cell(0, 0, 8, note="C-2")   # GB Pulse1 valid floor
    fur_mc.set_cell(0, 0, 10, note="C-1")  # GB Wave valid floor
    assert not any(d.code == "DMG001" for d in lint_song(fur_mc, "dmg_hardware").diagnostics)
    fur_mc.set_cell(0, 1, 10, note="B-0")  # GB Wave below floor
    assert any(d.code == "DMG001" for d in lint_song(fur_mc, "dmg_hardware").warnings)


def test_204_cli_comma_targets_sid_gt2_fst004_psg001_and_validation(tmp_path: Path) -> None:
    # Comma-separated --target and --lint in CLI
    ftm = FTMSong(n_rows=16)
    ftm.sequences.append(FTMSequence(index=0, seq_type=0, data=[15]))
    ftm.instruments.append(
        FTMInstrument(index=0, name="Pulse", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    p = tmp_path / "ok.ftm"
    ftm.save(p)
    assert cli_main(["lint", str(p), "--target", "famitone2,general"]) == 0
    out_html = tmp_path / "ok.html"
    assert cli_main(["html", str(p), "-o", str(out_html), "--lint", "general,famitone2"]) == 0

    # GT2003 $80/$40 no-HR flags & SID003 $90..$FE noise lockup
    gt = GoatTrackerSong(n_rows=16)
    gt.instruments.append(GoatInstrument(name="NoHR80", ad=0x09, sr=0xA0, gate_timer=0x82, first_wave=0x09))
    gt.wave_table.append(GoatTableEntry(left=0x91, right=0x00))  # Noise + Tri lockup!
    assert any(d.code == "GT2003" for d in lint_song(gt, "gt2_standard").warnings)
    assert any(d.code == "SID003" and "LFSR" in d.message for d in lint_song(gt, "sid_hardware").warnings)

    # FST004 constant [6, 6] speeds on Furnace NES must NOT warn
    fur_nes = FurnaceSong(chips=[FurnaceChip(chip_id=0x06, channels=5)], n_rows=16)
    fur_nes.subsongs[0].speeds = [6, 6]
    assert not any(d.code == "FST004" for d in lint_song(fur_nes, "famistudio").diagnostics)

    # PSG001 multi-PSG on Furnace (2x AY-3-8910)
    fur_2ay = FurnaceSong(
        chips=[FurnaceChip(chip_id=0x80, channels=3), FurnaceChip(chip_id=0x80, channels=3)],
        n_rows=16,
    )
    assert any(d.code == "PSG001" for d in lint_song(fur_2ay, "arkos_psg").infos)

    # LintReport.__str__ & strict API validation
    rep = lint_song(ftm, "general")
    assert str(rep) == rep.format_text()
    with pytest.raises(TypeError):
        lint_song(None, "general")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        lint_song(ftm, b"general")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="commas"):
        register_lint_target("a,b", lambda s, subs: [])
    with pytest.raises(TypeError):
        register_lint_target("bad_fmt", lambda s, subs: [], applicable_formats="ftm")


# regression #208-#210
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


# regression #213-#215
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


# regression #222
def test_222_linter_compiler_boundary_polish() -> None:
    # 1. ggsound GGS006: unattached arpeggio is 1B (vol(245) = 256B OK; vol(244, loop=0) = 256B OK)
    s_arp = FTMSong(n_rows=16)
    s_arp.sequences.append(FTMSequence(index=0, seq_type=0, data=[15] * 245, loop=-1))
    s_arp.instruments.append(
        FTMInstrument(index=0, name="Fit245", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    assert check_driver(s_arp, "ggsound").ok is True

    # 2. ggsound seq_by_key respects seq.chip (N163 seq 0 must NOT overwrite 2A03 seq 0) & skips non-2A03 insts
    s_chip = FTMSong(n_rows=16)
    s_chip.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10]))
    s_chip.sequences.append(FTMSequence(index=0, seq_type=0, chip="n163", data=[15] * 250))
    s_chip.instruments.append(
        FTMInstrument(index=0, name="Pulse", inst_type=1, sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    s_chip.instruments.append(FTMInstrument(index=1, name="N163Inst", inst_type=5))
    assert not any(d.code == "GGS006" for d in check_driver(s_chip, "ggsound").errors)

    # 3. gt2_standard: exact 256-byte packed pattern fits (endmark omitted at 256 per greloc.c:1875-1879)
    gt256 = GoatTrackerSong(n_rows=128)
    gt256.instruments = [GoatInstrument(name="I0"), GoatInstrument(name="I1")]
    for r in range(128):
        gt256.set_cell(0, r, 0, note="C-4", instrument=r % 2)
    # 128 rows * (1 inst + 1 note) = 256 bytes (no_effects=True -> no FX bytes)
    assert _gt2_packed_pattern_bytes(gt256.subsongs[0].tracks[0][0], no_effects=True) == 256
    assert check_driver(gt256, "gt2_standard").ok is True

    # 4. gt2_standard: instrument 0 is ALWAYS traced by gt2reloc (instrused[1] = 1)
    gt_i0 = GoatTrackerSong(n_rows=8)
    gt_i0.instruments = [GoatInstrument(name="UnusedInst0", wave_ptr=250)]
    rep_i0 = check_driver(gt_i0, "gt2_standard")
    assert rep_i0.ok is False and any(d.code == "GT2005" for d in rep_i0.errors)

    # 5. gt2_standard: unused pattern > 256B does NOT error (warning only)
    gt_up = GoatTrackerSong(n_rows=100)
    gt_up.instruments = [GoatInstrument(name="I0"), GoatInstrument(name="I1")]
    unused_tr = Track(100)
    for r in range(100):
        unused_tr.set_cell(r, Cell(note="C-4", instrument=r % 2, effects=(Effect("5", (r % 255) + 1),)))
    gt_up.subsongs[0].tracks[0][5] = unused_tr
    rep_up = check_driver(gt_up, "gt2_standard")
    assert rep_up.ok is True
    assert any(d.code == "GT2004" for d in rep_up.warnings)

    # 6. gt2_standard: active pattern 8xx/9xx/Axx table-pointer overflow aborts gt2reloc -> error
    gt_fx = GoatTrackerSong(n_rows=8)
    gt_fx.set_cell(0, 0, 0, note="C-4", effects=[Effect("8", 250)])
    rep_fx = check_driver(gt_fx, "gt2_standard")
    assert rep_fx.ok is False and any(d.code == "GT2005" for d in rep_fx.errors)

    # 7. nes_hardware description reflects Pulse/Triangle A-0 floor
    nes_info = next(t for t in list_lint_targets() if t.name == "nes_hardware")
    assert "Pulse/Triangle A-0 floor" in nes_info.description

    # 8. Furnace ZX Beeper (0x9F) pattern 17xx marks referenced sample as used (no false GEN004)
    fur_zx = FurnaceSong(chips=[FurnaceChip(chip_id=0x9F, channels=6)], n_rows=8)
    fur_zx.samples.append(FurnaceSample(name="Beep0", raw_payload=b"\x00" * 16))
    fur_zx.set_cell(0, 0, 0, note="C-4", effects=[Effect("17", 0)])
    assert not any(d.code == "GEN004" for d in lint_song(fur_zx, "general").infos)


# regression #226
def test_ggsound_release_point_warning_scoped_to_2a03() -> None:
    ftm = FTMSong(n_rows=16)
    ftm.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10], release=1))
    ftm.sequences.append(FTMSequence(index=0, seq_type=0, chip="vrc6", data=[15, 10], release=1))
    ftm.sequences.append(FTMSequence(index=0, seq_type=0, chip="n163", data=[15, 10], release=1))
    ftm.instruments.append(
        FTMInstrument(index=0, name="Pulse", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    )
    rep = check_driver(ftm, "ggsound")
    rel_warns = [d for d in rep.warnings if d.code == "GGS006" and "release point" in d.message]
    assert len(rel_warns) == 1


# regression #230
def test_famitone2_ft2002_no_silent_16_item_cap_and_mutated_sequences_safe() -> None:
    ftm = FTMSong(n_rows=32)
    ftm.sequences.append(FTMSequence(index=0, seq_type=0, data=[15]))
    inst = FTMInstrument(index=0, name="Pulse", sequences=[(True, 0), (False, 0), (False, 0), (False, 0), (False, 0)])
    ftm.instruments.append(inst)
    for r in range(25):
        ftm.set_cell(0, r, 0, note="C-4", instrument=0, volume=10)
    rep_all = check_driver(ftm, "famitone2")
    ft2002 = [d for d in rep_all.errors if d.code == "FT2002"]
    assert len(ft2002) == 25 and rep_all.truncated is False

    # Explicit max_diagnostics caps cleanly with truncated=True
    rep_cap = lint_song(ftm, "famitone2", max_diagnostics=10)
    assert len(rep_cap.diagnostics) == 10 and rep_cap.truncated is True

    # Defensive guard if caller mutates inst.sequences post-construction to a non-list
    inst.sequences = {0: 0}  # type: ignore[assignment]
    rep_mut = check_driver(ftm, "famitone2")
    assert any(d.code == "FT2006" for d in rep_mut.errors)
