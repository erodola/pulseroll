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
