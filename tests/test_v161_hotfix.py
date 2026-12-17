"""Comprehensive regression tests for v1.6.1 hotfix issues (#201–#206)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from pulseroll import (
    A2MInstrument,
    A2MSong,
    ArkosInstrument,
    ArkosSong,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES,
    DMFInstrument,
    DMFFMParams,
    DMFSong,
    Effect,
    FTMDPCMSample,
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
    LSDJInstrument,
    LSDJSong,
    SampleMapFeature,
    UGESong,
    VT2Sample,
    VT2Song,
    check_driver,
    lint_song,
    register_lint_target,
    song_to_html,
)
from pulseroll.cli import main as cli_main

_JSON_TAG_RE = re.compile(
    r'<script type="application/json" id="pulseroll-report-data">(.*?)</script>',
    re.DOTALL,
)
_SVG_RE = re.compile(r"<svg\b.*?</svg>", re.DOTALL)


# ---------------------------------------------------------------------------
# #201: LSDJ003, GEN004, GEN003 (Arkos), GEN002 (VT2/A2M & multi-subsong)
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# #202: NES substring misclassification, Furnace/DMF NES rules, $4013, YM2612
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# #203: Game Boy HUGE003/HUGE004/HUGE006 and DMG001 octave/Wave/multi-chip
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# #204: CLI comma targets, GT2003/SID003, FST004, PSG001, API validation
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# #205 & #206: HTML Report SVG xmlns, LSDJ .sav scoping, lazy waves, ticks, size
# ---------------------------------------------------------------------------


def test_205_html_svg_xmlns_lsdj_sav_scoping_and_lazy_waves() -> None:
    # 1. Lazy wavetables remain undecoded after to_html()
    uge = UGESong(title="LazyWave")
    assert all(not w.is_decoded for w in uge.wavetables)
    doc_uge = uge.to_html()
    assert all(not w.is_decoded for w in uge.wavetables)
    assert 'xmlns="http://www.w3.org/2000/svg"' in doc_uge
    # Single-subsong report omits duplicated piano_roll_svg from JSON
    m = _JSON_TAG_RE.search(doc_uge)
    assert m is not None
    payload = json.loads(m.group(1))
    assert "piano_roll_svg" not in payload["subsongs"][0]
    # No duplicated data-tip on <rect class="pr-note">
    assert 'data-tip="' not in doc_uge

    # 2. Multi-subsong LSDJ .sav subsong asset scoping
    p0 = LSDJSong(name="SUBZERO", container_format="sav")
    p0.instruments[0] = LSDJInstrument(name="LEAD0")
    p0.set_song_chain(0, 0, 0)
    p0.set_chain_step(0, 0, 0)
    p0.set_cell(0, 0, 0, note="C-5", instrument=0)

    p1 = LSDJSong(name="SUBONE")
    p1.instruments[0] = LSDJInstrument(name="BASS1")
    p1.set_song_chain(0, 0, 0)
    p1.set_chain_step(0, 0, 0)
    p1.set_cell(0, 0, 0, note="C-4", instrument=0)
    p0.import_project(0, p1, name="SUBONE")

    doc_sub1 = p0.to_html(subsong=1)
    assert "BASS1" in doc_sub1
    assert "LEAD0" not in doc_sub1

    # Multi-subsong report embeds both project asset blocks and SVG with xmlns
    doc_all = p0.to_html()
    assert "LEAD0" in doc_all and "BASS1" in doc_all
    assert 'data-sub-pos="0"' in doc_all and 'data-sub-pos="1"' in doc_all
    m_all = _JSON_TAG_RE.search(doc_all)
    assert m_all is not None
    p_all = json.loads(m_all.group(1))
    assert 'xmlns="http://www.w3.org/2000/svg"' in p_all["subsongs"][1]["piano_roll_svg"]


def test_206_html_ticks_max_seconds_max_notes_and_polish() -> None:
    # Slow song (> 15 min) must NOT emit trailing dot ("0:00.") or explode tick count
    song = FTMSong(n_rows=256, speed=200, tempo=32, title="VeryLong\ufffe\uffff")
    song.instruments.append(FTMInstrument(index=0, name="Pad"))
    for r in range(0, 256, 2):
        song.set_cell(0, r, 0, note="C-4", instrument=0)

    doc = song.to_html(max_notes=20, include_lint="famitone2")
    assert "\ufffe" not in doc and "\uffff" not in doc
    assert ">0:00.<" not in doc
    assert ">0:00<" in doc
    # Tick count bounded (<= 20 vertical gridlines even on >15 min song)
    assert doc.count('class="pr-grid-v"') <= 20
    # Visible truncation banner for max_notes=20
    assert "Showing first 20 of" in doc
    # Styled severity badges in CSS
    assert ".badge.sev-err" in doc and ".badge.sev-warn" in doc and ".badge.sev-info" in doc

    # max_seconds scales x-axis duration so notes are NOT squished to the left edge
    doc_5s = song.to_html(max_seconds=5.0)
    svgs = _SVG_RE.findall(doc_5s)
    root = ET.fromstring(svgs[0])
    assert int(root.attrib["width"]) <= 800

    # Non-str title raises TypeError
    with pytest.raises(TypeError, match="title"):
        song_to_html(song, title=123)  # type: ignore[arg-type]
