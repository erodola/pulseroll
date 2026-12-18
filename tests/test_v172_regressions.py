"""Comprehensive v1.7.2 regression tests for #245, #246, and #247."""

from __future__ import annotations

import array
import math

from pulseroll import (
    A2MFMOPLData,
    A2MInstrument,
    A2MSong,
    ArkosInstrument,
    ArkosPattern,
    ArkosPosition,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
    BTMInstrument,
    BambooTrackerSong,
    DMF_SYSTEM_PCE,
    DMFInstrument,
    DMFMacro,
    DMFSong,
    DMFWavetable,
    EXP_VRC6,
    Effect,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FUR_CHIP_GB,
    FUR_CHIP_NES,
    FUR_CHIP_YM2612,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    INST_2A03,
    INST_VRC6,
    LSDJInstrument,
    LSDJSong,
    LSDJTableStep,
    SampleMapFeature,
    Track,
    UGESong,
    VT2Ornament,
    VT2Song,
    concatenate_songs,
    load_song_from_bytes,
    optimize_song,
    split_stems,
)


# ===========================================================================
# #245 — _concat.py 7 remaining audit fixes
# ===========================================================================


def test_245_furnace_legacy_09xx_no_groove_poisoning() -> None:
    # 1. Song A uses legacy 0909 (speed1=9, grooves=[]); Song B has uniform [6, 6] speeds.
    #    Must NOT flip out.grooves to non-empty (which would turn 0909 into invalid groove #9)!
    f1 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=(6, 6), compressed=False)
    f1.instruments.append(FurnaceInstrument(name="A"))
    f1.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("09", 9)])
    f1.set_cell(0, 0, 1, effects=[Effect("0F", 9)])

    f2 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=(8, 8), compressed=False)
    f2.instruments.append(FurnaceInstrument(name="B"))
    f2.set_cell(0, 0, 0, note="E-4", instrument=0)

    joined = concatenate_songs([f1, f2])
    assert joined.grooves == []
    assert math.isclose(joined.get_duration(), f1.get_duration() + f2.get_duration(), rel_tol=1e-4)
    assert joined.diff(load_song_from_bytes(joined.to_bytes())) == []

    # 2. Song A uses legacy 0909 (grooves=[]); Song B has genuine 4-slot groove [4, 4, 3, 3].
    #    Legacy 0909 in Song A must be upgraded to a valid groove entry before enabling groove mode!
    f3 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=(6,), compressed=False)
    f3.instruments.append(FurnaceInstrument(name="A"))
    f3.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("09", 9)])

    f4 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=(4, 4, 3, 3), compressed=False)
    f4.instruments.append(FurnaceInstrument(name="B"))
    f4.set_cell(0, 0, 0, note="G-4", instrument=0)

    joined2 = concatenate_songs([f3, f4])
    assert math.isclose(joined2.get_duration(), f3.get_duration() + f4.get_duration(), rel_tol=1e-4)
    assert joined2.diff(load_song_from_bytes(joined2.to_bytes())) == []

    # 3. Song B already has 09xx on row 0 -> out.grooves must NOT be mutated unnecessarily!
    f5 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=(6,), compressed=False)
    f5.set_cell(0, 0, 0, note="C-4")
    f6 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=(4, 4, 3, 3), compressed=False)
    f6.set_cell(0, 0, 0, note="E-4", effects=[Effect("09", 5)])
    joined3 = concatenate_songs([f5, f6])
    assert joined3.grooves == []


def test_245_ftm_and_btm_speed_vs_tempo_family_split() -> None:
    # 1. FTM: Song A tempo=150; Song B tempo=225 (0xE1) AND row 0 sets speed F02!
    #    F02 (< split_point) must NOT suppress injecting FE1 (>= split_point)!
    ft1 = FTMSong(n_rows=8, speed=6, tempo=150)
    ft1.instruments.append(FTMInstrument(index=0, name="A"))
    ft1.set_note(0, 0, 0, "C-4", instrument=0)

    ft2 = FTMSong(n_rows=8, speed=6, tempo=225)
    ft2.instruments.append(FTMInstrument(index=0, name="B"))
    ft2.set_cell(0, 0, 0, note="E-4", instrument=0, effects=[Effect("F", 2)])

    fj = concatenate_songs([ft1, ft2])
    row0_fxs = [fx for ch in range(fj.n_channels) for fx in fj.get_cell(1, 0, ch).effects if fx is not None]
    assert Effect("F", 2) in row0_fxs
    assert Effect("F", 225) in row0_fxs
    assert math.isclose(fj.get_duration(), ft1.get_duration() + ft2.get_duration(), rel_tol=1e-4)
    assert fj.diff(load_song_from_bytes(fj.to_bytes())) == []

    # 2. BTM: Song A tempo=120; Song B tempo=180 (0xB4) AND row 0 sets speed 0F04!
    b1 = BambooTrackerSong(n_rows=8, speed=6, tempo=120)
    b1.instruments.append(BTMInstrument(index=0, name="A"))
    b1.set_note(0, 0, 0, "C-4", instrument=0)

    b2 = BambooTrackerSong(n_rows=8, speed=6, tempo=180)
    b2.instruments.append(BTMInstrument(index=0, name="B"))
    b2.set_cell(0, 0, 0, note="G-4", instrument=0, effects=[Effect("0F", 4)])

    bj = concatenate_songs([b1, b2])
    b_row0_fxs = [fx for ch in range(bj.n_channels) for fx in bj.get_cell(1, 0, ch).effects if fx is not None]
    assert Effect("0F", 4) in b_row0_fxs
    assert Effect("0F", 180) in b_row0_fxs
    assert math.isclose(bj.get_duration(), b1.get_duration() + b2.get_duration(), rel_tol=1e-4)


def test_245_vt2_dict_iteration_and_ornament_blank_a2m_is_empty_ftm_seq_order_lsdj_title() -> None:
    # 1. VT2 repeated pattern [0, 0] with cell_env_orn + speed change does NOT raise RuntimeError!
    v1 = VT2Song(n_rows=8, speed=6)
    v1.ornaments[0] = VT2Ornament(index=1, values=[0, 4, 7])
    v1.ornaments[1] = VT2Ornament(index=2, values=[0, 5, 12])  # unreferenced but NON-BLANK!
    v1.set_note(0, 0, 0, "C-4", instrument=0)
    v1.cell_env_orn[(0, 0, 0)] = (15, 1)

    v2 = VT2Song(n_rows=8, speed=3)
    v2.ornaments[0] = VT2Ornament(index=1, values=[0, 3, 7])
    v2.orders.append_order([0, 0, 0])  # shared pattern 0 repeated across 2 orders!
    v2.set_note(0, 0, 0, "E-4", instrument=0)
    v2.cell_env_orn[(0, 0, 0)] = (15, 1)

    vj = concatenate_songs([v1, v2])
    # Unreferenced non-blank ornament #2 in v1 MUST NOT be overwritten; v2's ornament gets #3!
    orn_by_idx = {o.index: o.values for o in vj.ornaments}
    assert orn_by_idx[2] == [0, 5, 12]
    assert orn_by_idx[3] == [0, 3, 7]
    assert vj.orders.get(1, 0) != vj.orders.get(2, 0)  # pattern 0 cloned cleanly!
    assert vj.diff(load_song_from_bytes(vj.to_bytes())) == []

    # 2. A2M blank-slot reuse uses .is_empty() so pre-named blank slots (' st-021: ') are reused!
    m1 = A2MSong(n_channels=9, n_rows=16)
    m1.instruments = [A2MInstrument(name=f" st-{i + 1:03d}: ") for i in range(255)]
    m1.instruments[0] = A2MInstrument(name="RealLead", fm_data=A2MFMOPLData(am_vib_eg_car=0x21))
    m1.set_note(0, 0, 0, "C-4", instrument=0)

    m2 = A2MSong(n_channels=9, n_rows=16)
    m2.instruments = [A2MInstrument(name="RealBass", fm_data=A2MFMOPLData(am_vib_eg_car=0x22))]
    m2.set_note(0, 0, 0, "G-3", instrument=0)

    mj = concatenate_songs([m1, m2])
    assert len(mj.instruments) == 255
    assert mj.diff(load_song_from_bytes(mj.to_bytes())) == []

    # 3. FTM VRC6 sequences stay in canonical chip order (2a03 before vrc6) -> reload diff() == []!
    fv1 = FTMSong(expansion=EXP_VRC6, n_rows=8)
    fv1.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 10]))
    fv1.sequences.append(FTMSequence(index=0, seq_type=0, chip="vrc6", data=[12, 8]))
    fv1.instruments.append(FTMInstrument(index=0, name="P", inst_type=INST_2A03, sequences=[(True, 0)] + [(False, 0)] * 4))
    fv1.instruments.append(FTMInstrument(index=1, name="V", inst_type=INST_VRC6, sequences=[(True, 0)] + [(False, 0)] * 4))
    fv1.set_note(0, 0, 0, "C-4", instrument=0)
    fv1.set_note(0, 0, 5, "C-4", instrument=1)

    fv2 = FTMSong(expansion=EXP_VRC6, n_rows=8)
    fv2.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=[14, 7]))
    fv2.instruments.append(FTMInstrument(index=0, name="P2", inst_type=INST_2A03, sequences=[(True, 0)] + [(False, 0)] * 4))
    fv2.set_note(0, 0, 0, "E-4", instrument=0)

    fvj = concatenate_songs([fv1, fv2])
    chips_order = [s.chip for s in fvj.sequences]
    assert chips_order == sorted(chips_order, key=lambda c: {"2a03": 0, "vrc6": 1, "n163": 2, "s5b": 3}[c])
    assert fvj.diff(load_song_from_bytes(fvj.to_bytes())) == []

    # 4. LSDJ concatenate_songs(..., title=...) syncs _projects[0].name so reload diff() == []!
    l1, l2 = LSDJSong(name="ORIG1"), LSDJSong(name="ORIG2")
    l1.instruments[0] = LSDJInstrument(name="I1", allocated=True)
    l2.instruments[0] = LSDJInstrument(name="I2", allocated=True)
    l1.set_song_chain(0, 0, 0)
    l1.set_chain_step(0, 0, 0)
    l1._projects[0].phrases[0].set_note(0, "C-4", instrument=0)
    l1.sync_orders()
    l2.set_song_chain(0, 0, 0)
    l2.set_chain_step(0, 0, 0)
    l2._projects[0].phrases[0].set_note(0, "G-4", instrument=0)
    l2.sync_orders()

    lj = concatenate_songs([l1, l2], title="MEDLEY")
    assert lj.title == "MEDLEY"
    assert lj._projects[0].name == "MEDLEY"
    assert lj.diff(load_song_from_bytes(lj.to_bytes())) == []


# ===========================================================================
# #246 — GT2 F80..FFF stems, Arkos track heights & single-PSG digidrum, dedup
# ===========================================================================


def test_246_gt2_per_channel_tempo_f80_fff_preserved_in_split_stems() -> None:
    gt = GoatTrackerSong(n_rows=8)
    gt.instruments.append(GoatInstrument(name="Lead"))
    # Channel 0 plays notes; Channel 1 sets per-channel tempo F83 (speed=3 on ch1) at row 0,
    # then triggers global F08 at row 4! Without keeping F83 on muted ch1, ch1 hits F08 at the wrong time!
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt.set_cell(0, 0, 1, note="E-4", instrument=0, effects=[Effect("F", 0x83)])
    gt.set_cell(0, 4, 1, effects=[Effect("F", 0x08)])

    stems = split_stems(gt, groups={"ch0": [0], "ch1": [1]})
    # Ch0 stem MUST keep F83 on muted ch1 so global F08 fires at the exact same tick!
    assert stems["ch0"].get_cell(0, 0, 1).get_effect(0) == Effect("F", 0x83)
    assert math.isclose(stems["ch0"].get_duration(), gt.get_duration(), rel_tol=1e-9)
    assert math.isclose(stems["ch1"].get_duration(), gt.get_duration(), rel_tol=1e-9)


def test_246_arkos_per_track_n_rows_resync_and_single_psg_digidrum_dedup() -> None:
    # 1. Per-track n_rows resync when sub.n_rows stays 64 (another surviving pos has height 64!),
    #    while track 1 on ch0 was referenced by an unreachable height-64 pos and a surviving height-32 pos!
    aks = ArkosSong(n_rows=64, title="PerTrackHeight")
    aks.instruments.append(ArkosInstrument(name="Lead"))
    sub = aks.subsongs[0]
    for ch in range(3):
        sub.tracks[ch][0] = Track(64)
        sub.tracks[ch][1] = Track(64)  # currently 64 rows, will only be referenced by height-32 pos!
    sub.patterns = [
        ArkosPattern(track_indexes=[0, 0, 0], speed_track_index=0, event_track_index=0),
        ArkosPattern(track_indexes=[1, 1, 1], speed_track_index=0, event_track_index=0),
    ]
    sub.positions = [
        ArkosPosition(pattern_index=0, height=64, transpositions=[0, 0, 0]),  # surviving pos 0: height 64 -> sub.n_rows stays 64!
        ArkosPosition(pattern_index=1, height=32, transpositions=[0, 0, 0]),  # surviving pos 1: height 32 (track 1!)
        ArkosPosition(pattern_index=1, height=64, transpositions=[0, 0, 0]),  # unreachable pos 2: height 64 (track 1!)
    ]
    sub.orders.append_order([1, 1, 1])
    sub.orders.append_order([1, 1, 1])
    sub.end_position = 1  # pos 2 is unreachable!
    aks.set_note(0, 0, 0, "C-4", instrument=1)
    aks.set_note(1, 0, 0, "E-4", instrument=1)

    opt, rep = optimize_song(aks)
    assert rep.orders_removed == 1
    assert opt.subsongs[0].n_rows == 64
    assert opt.subsongs[0].tracks[0][1].n_rows == 32  # Resynced per-track even though sub.n_rows stayed 64!
    assert opt.diff(load_song_from_bytes(opt.to_bytes())) == []

    # 2. split_stems() on Arkos track with cells past position height normalizes n_rows cleanly!
    aks2 = ArkosSong(n_rows=32, title="PastHeight")
    aks2.instruments.append(ArkosInstrument(name="Lead"))
    aks2.instruments.append(
        ArkosInstrument(name="Kick", instrument_type="digi", end_index=1, sample=ArkosSampleData(pcm_u8=b"\x80\x80", end_index=1))
    )
    aks2.subsongs[0].tracks[1][1] = Track(127)
    aks2.subsongs[0].tracks[1][1].set_note(126, "C-4", instrument=1)  # cell past height 32!
    aks2.set_note(0, 0, 0, "C-4", instrument=1)
    aks2.subsongs[0].event_tracks[1] = ArkosSpecialTrack(index=1, cells={0: 2})
    aks2.subsongs[0].patterns[0].event_track_index = 1

    # 2a. Single-PSG by="chip" emits PSG stem (WITH digidrums cleared!) + dedicated "Digidrum" stem!
    chip_stems = split_stems(aks2, by="chip")
    assert "Digidrum" in chip_stems
    psg_stems = [st for nm, st in chip_stems.items() if nm != "Digidrum"]
    assert len(psg_stems) == 1
    assert psg_stems[0].subsongs[0].event_tracks == {}
    assert psg_stems[0].subsongs[0].patterns[0].event_track_index == 0
    assert chip_stems["Digidrum"].subsongs[0].tracks[1][1].n_rows == 32  # normalized from 127 -> 32!
    for st in chip_stems.values():
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []


def test_246_concatenate_deduplicate_instruments_with_sub_assets() -> None:
    # 1. Furnace with wavetable + sample + groove
    fur = FurnaceSong(chips=[FUR_CHIP_GB], n_rows=8, compressed=False)
    fur.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[1, 2, 3, 4]))
    fur.samples.append(FurnaceSample(name="Kick", data=array.array("h", [100] * 8)))
    fur.grooves.append([4, 3])
    fur.instruments.append(
        FurnaceInstrument(
            name="WaveLead",
            macros=[FurnaceMacro(code=3, data=[0])],
            sample_map=SampleMapFeature(init_sample=0),
        )
    )
    fur.set_note(0, 0, 2, "C-4", instrument=0)
    fur_j = concatenate_songs([fur, fur.copy()], deduplicate_instruments=True)
    assert len(fur_j.instruments) == 1
    assert len(fur_j.wavetables) == 1
    assert len(fur_j.samples) == 1
    assert len(fur_j.grooves) == 1

    # 2. DMF with wavetable
    dmf = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=8, compressed=False)
    dmf.wavetables.append(DMFWavetable(data=[1] * 32))
    dmf.instruments.append(DMFInstrument(name="PCE", wave_macro=DMFMacro(values=[0])))
    dmf.set_note(0, 0, 0, "C-4", instrument=0)
    dmf_j = concatenate_songs([dmf, dmf.copy()], deduplicate_instruments=True)
    assert len(dmf_j.instruments) == 1
    assert len(dmf_j.wavetables) == 1

    # 3. FTM with sequences + DPCM sample
    ftm = FTMSong(n_rows=8)
    ftm.sequences.append(FTMSequence(index=0, seq_type=0, chip="2a03", data=[15, 8]))
    ftm.sequences.append(FTMSequence(index=1, seq_type=0, chip="2a03", data=[15, 8]))  # duplicate slot!
    ftm.samples.append(FTMDPCMSample(index=0, name="Kick", raw_payload=b"\xAA" * 17))
    ftm.instruments.append(
        FTMInstrument(
            index=0,
            name="Lead",
            sequences=[(True, 1)] + [(False, 0)] * 4,
            dpcm_keymap={36: (1, 15, 64)},
        )
    )
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    ftm_j = concatenate_songs([ftm, ftm.copy()], deduplicate_instruments=True)
    assert len(ftm_j.instruments) == 1
    assert len(ftm_j.samples) == 1

    # 4. GT2 with wave/pulse/filter/speed tables
    gt = GoatTrackerSong(n_rows=8)
    gt.wave_table = [GoatTableEntry(0x41, 0x00), GoatTableEntry(0xFF, 0x01)]
    gt.pulse_table = [GoatTableEntry(0x88, 0x00), GoatTableEntry(0xFF, 0x01)]
    gt.instruments.append(GoatInstrument(name="SID", wave_ptr=1, pulse_ptr=1))
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt_j = concatenate_songs([gt, gt.copy()], deduplicate_instruments=True)
    assert len(gt_j.instruments) == 1
    assert len(gt_j.wave_table) == 2
    assert len(gt_j.pulse_table) == 2

    # 5. LSDJ with table + wave synth instrument
    lsdj = LSDJSong(name="DEDUP")
    lsdj._projects[0].tables[0].allocated = True
    lsdj._projects[0].tables[0].steps[0] = LSDJTableStep(transpose=12)
    lsdj.instruments[0] = LSDJInstrument(name="P", instrument_type="pulse", allocated=True, table=0)
    lsdj.instruments[1] = LSDJInstrument(name="W", instrument_type="wave", allocated=True, synth=0, wave=0, table=0)
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_song_chain(0, 2, 1)
    lsdj.set_chain_step(1, 0, 1)
    lsdj._projects[0].phrases[0].set_note(0, "C-4", instrument=0)
    lsdj._projects[0].phrases[1].set_note(0, "C-4", instrument=1)
    lsdj.sync_orders()
    lsdj_j = concatenate_songs([lsdj, lsdj.copy()], deduplicate_instruments=True)
    alloc_count = sum(1 for ins in lsdj_j._projects[0].instruments if ins.allocated)
    assert alloc_count == 2


# ===========================================================================
# #247 — UX & to_ascii() header polish
# ===========================================================================


def test_247_custom_channel_names_uge_lsdj_arkos_and_header_sanitization() -> None:
    # 1. UGE honors custom sub.channel_names, falling back to hardware defaults when blank
    uge = UGESong()
    uge.subsongs[0].channel_names[0] = "Lead Sq"
    uge.subsongs[0].channel_names[1] = ""
    uge.set_note(0, 0, 0, "C-4", instrument=0)
    u_ascii = uge.to_ascii(rows=slice(0, 2))
    assert "Lead Sq" in u_ascii and "Duty 2" in u_ascii

    # 2. LSDJ honors custom sub.channel_names, falling back to PU1..NOI
    lsdj = LSDJSong(name="HDR")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.sync_orders()
    lsdj.subsongs[0].channel_names[0] = "Acid"
    lsdj.subsongs[0].channel_names[1] = ""
    l_ascii = lsdj.to_ascii(rows=slice(0, 2))
    assert "Acid" in l_ascii and "PU2" in l_ascii

    # 3. Arkos honors custom sub.channel_names, falling back to A/B/C
    aks = ArkosSong(n_rows=4)
    aks.instruments.append(ArkosInstrument(name="I1"))
    aks.subsongs[0].channel_names[0] = "Bass"
    aks.set_note(0, 0, 0, "C-4", instrument=1)
    a_ascii = aks.to_ascii(rows=slice(0, 2))
    assert "Bass" in a_ascii and " | B " in a_ascii

    # 4. Control characters (\n, \r, \t, \x00) in channel names are sanitized to single-line headers!
    fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=4, compressed=False)
    fur.subsongs[0].channel_names[0] = "Bad\nInjected\r\tName"
    fur.subsongs[0].channel_names[1] = "\n\r\t"
    fur.set_note(0, 0, 0, "C-4")
    f_ascii = fur.to_ascii(rows=slice(0, 1))
    hdr_lines = [ln for ln in f_ascii.splitlines() if ln.startswith("   | ")]
    assert len(hdr_lines) == 1  # Never split across multiple lines!
    assert "Bad Injected Name" in hdr_lines[0]
    assert "YM2612 2" in hdr_lines[0]

    # 5. Track.set_note() replaces omitted fields with None (explicitly documented in docstring)
    tr = Track(8)
    tr.set_note(0, "C-4", instrument=1, volume=10, effect="F04")
    tr.set_note(0, "D-4")
    c0 = tr.peek_cell(0)
    assert c0.note == "D-4" and c0.instrument is None and c0.volume is None and c0.effects == ()
    assert "UNSET" in (Track.set_note.__doc__ or "")
