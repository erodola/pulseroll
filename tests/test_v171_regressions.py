"""Comprehensive v1.7.1 regression tests for #239, #240, #241, #242, and #243."""

from __future__ import annotations

import array
import math
import subprocess
import sys

import pytest

from pulseroll import (
    A2MArpeggioTable,
    A2MFMRegTable,
    A2MInstrument,
    A2MSong,
    A2MVibratoTable,
    AHXInstrument,
    AHXSong,
    ArkosArpeggio,
    ArkosInstrument,
    ArkosPattern,
    ArkosPitchTable,
    ArkosPosition,
    ArkosPSGConfig,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
    BTMADPCMSample,
    BTMInstrument,
    BTMSequence,
    BambooTrackerSong,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES,
    DMF_SYSTEM_PCE,
    DMFGBParams,
    DMFInstrument,
    DMFSong,
    DMFWavetable,
    Effect,
    FTMInstrument,
    FTMSong,
    FUR_CHIP_GB,
    FUR_CHIP_NES,
    FUR_CHIP_SN76489,
    FUR_CHIP_YM2612,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceSong,
    FurnaceWavetable,
    GoatInstrument,
    GoatOrderStep,
    GoatTableEntry,
    GoatTrackerSong,
    HVLSong,
    LSDJInstrument,
    LSDJSong,
    LSDJTableStep,
    RADInstrument,
    RADSong,
    SampleMapFeature,
    Track,
    UGEInstrument,
    UGESong,
    VT2Ornament,
    VT2Song,
    arkos_effect,
    concatenate_songs,
    lint_song,
    load_song_from_bytes,
    optimize_song,
    split_stems,
)


def _note_sig(song: object) -> list[tuple[int, str, float]]:
    from pulseroll import Song

    assert isinstance(song, Song)
    return [(e.channel, e.note, round(e.start_seconds, 6)) for e in song.iter_note_events()]


# ===========================================================================
# #239 — optimize.py live-engine, Furnace WAV/sample, volume slides & A2M fixes
# ===========================================================================


def test_239_furnace_wave_macro_code_3_vs_duty_code_2_and_implicit_wave0_sample0() -> None:
    # 1. Furnace macro code=2 is Duty/Noise (MUST NOT be treated as Wave or remapped!).
    #    Macro code=3 is Wave (MUST be preserved and remapped!).
    fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    fur.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[0, 0, 0, 0]))
    fur.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[9, 8, 7, 6]))
    fur.instruments.append(
        FurnaceInstrument(
            name="DutyAndWave",
            macros=[FurnaceMacro(code=2, data=[1, 2, 3]), FurnaceMacro(code=3, data=[1])],
        )
    )
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    opt, rep = optimize_song(fur)
    assert rep.wavetables_removed == 1
    assert len(opt.wavetables) == 1
    assert opt.wavetables[0].data == [9, 8, 7, 6]
    duty_m = next(m for m in opt.instruments[0].macros if m.code == 2)
    wave_m = next(m for m in opt.instruments[0].macros if m.code == 3)
    assert duty_m.data == [1, 2, 3]  # Duty macro untouched!
    assert wave_m.data == [0]  # Wave macro remapped 1 -> 0!

    # 2. Implicit wavetable 0 on wavetable chip (Game Boy 0x04) preserved when no wave macro is set
    gb = FurnaceSong(chips=[FUR_CHIP_GB], n_rows=8, compressed=False)
    gb.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[1, 2, 3, 4]))
    gb.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[9, 9, 9, 9]))
    gb.instruments.append(FurnaceInstrument(name="GBWave", type=2))
    gb.set_note(0, 0, 2, "C-4", instrument=0)
    gb_opt, gb_rep = optimize_song(gb)
    assert gb_rep.wavetables_removed == 1
    assert len(gb_opt.wavetables) == 1
    assert gb_opt.wavetables[0].data == [1, 2, 3, 4]  # Implicit wave 0 kept!

    # 3. Implicit sample 0 on Furnace sample-based instrument (type=4 Amiga/Generic PCM) with sample_map=None
    smp_fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    smp_fur.samples.append(FurnaceSample(name="S0", data=array.array("h", [100] * 8)))
    smp_fur.samples.append(FurnaceSample(name="S1", data=array.array("h", [200] * 8)))
    smp_fur.instruments.append(FurnaceInstrument(name="PCM", type=4, sample_map=None))
    smp_fur.set_note(0, 0, 0, "C-4", instrument=0)
    smp_opt, smp_rep = optimize_song(smp_fur)
    assert smp_rep.samples_removed == 1
    assert len(smp_opt.samples) == 1 and smp_opt.samples[0].name == "S0"

    # 4. Sample macro code=10 remapped cleanly during sample pruning
    sm_fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    sm_fur.samples.append(FurnaceSample(name="Unused", data=array.array("h", [0] * 8)))
    sm_fur.samples.append(FurnaceSample(name="Used", data=array.array("h", [500] * 8)))
    sm_fur.instruments.append(
        FurnaceInstrument(
            name="MacroSmp",
            macros=[FurnaceMacro(code=10, data=[1])],
            sample_map=SampleMapFeature(init_sample=1),
        )
    )
    sm_fur.set_note(0, 0, 0, "C-4", instrument=0)
    sm_opt, sm_rep = optimize_song(sm_fur)
    assert sm_rep.samples_removed == 1
    assert sm_opt.instruments[0].macros[0].data == [0]


def test_239_strip_redundant_cells_continuous_slides_delays_and_hw_vol_chips() -> None:
    # 1. Continuous volume slide 0A01 stays active across rows until stopped by 0A00!
    fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    fur.instruments.append(FurnaceInstrument(name="FM"))
    fur.set_cell(0, 0, 0, note="C-4", instrument=0, volume=64, effects=[Effect("0A", 0x01)])
    fur.set_cell(0, 2, 0, volume=64)  # MUST NOT be stripped because 0A01 is still active!
    fur.set_cell(0, 3, 0, effects=[Effect("0A", 0x00)])  # slide stops
    fur.set_cell(0, 4, 0, volume=64)  # sets known volume 64 after slide
    fur.set_cell(0, 5, 0, volume=64)  # redundant!
    fur.set_cell(0, 6, 0, volume=64, effects=[Effect("ED", 0x02)])  # delayed row -> MUST NOT strip!
    opt, rep = optimize_song(fur, strip_redundant_cells=True)
    assert opt.get_cell(0, 2, 0).volume == 64
    assert opt.get_cell(0, 5, 0).volume is None
    assert opt.get_cell(0, 6, 0).volume == 64
    assert rep.redundant_cells_cleaned == 1

    # 2. Hardware volume side-effect chips (Furnace GB & NES, DMF GB & NES) skip redundant volume stripping
    for chip_id in (FUR_CHIP_GB, FUR_CHIP_NES):
        s_hw = FurnaceSong(chips=[chip_id], n_rows=8, compressed=False)
        s_hw.instruments.append(FurnaceInstrument(name="I0"))
        s_hw.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15)
        s_hw.set_cell(0, 2, 0, volume=15)
        opt_hw, rep_hw = optimize_song(s_hw, strip_redundant_cells=True)
        assert rep_hw.redundant_cells_cleaned == 0
        assert opt_hw.get_cell(0, 2, 0).volume == 15

    for sys_id in (DMF_SYSTEM_GB, DMF_SYSTEM_NES):
        d_hw = DMFSong(system_id=sys_id, n_rows=8, compressed=False)
        d_hw.instruments.append(DMFInstrument(name="I0", gb=DMFGBParams() if sys_id == DMF_SYSTEM_GB else None))
        d_hw.set_cell(0, 0, 0, note="C-4", instrument=0, volume=15)
        d_hw.set_cell(0, 2, 0, volume=15)
        d_opt, d_rep = optimize_song(d_hw, strip_redundant_cells=True)
        assert d_rep.redundant_cells_cleaned == 0
        assert d_opt.get_cell(0, 2, 0).volume == 15


def test_239_a2m_voice_table_arkos_height_resync_uge_gt2_rad_btm_assets() -> None:
    # 1. A2M preserves initial voice_table slots when channel triggers note before explicit instrument
    a2m = A2MSong(n_channels=9, n_rows=16, title="VoiceTbl")
    for i in range(11):
        a2m.instruments.append(A2MInstrument(name=f"Inst{i}"))
    # Channel 2 plays a note with NO explicit instrument -> uses initial voice_table[2] (slot 2)!
    a2m.set_cell(0, 0, 2, note="C-4")
    a2m.set_cell(0, 4, 0, note="E-4", instrument=10)
    remap = a2m.remove_unused_instruments()
    assert 2 in remap and remap[2] == 2  # slot 2 pinned!
    # compact() preserves ALL 0..8 voice_table slots unconditionally
    a2m2 = A2MSong(n_channels=9, n_rows=16, title="VoiceCompact")
    for i in range(11):
        a2m2.instruments.append(A2MInstrument(name=f"I{i}"))
    a2m2.set_cell(0, 0, 0, note="C-4", instrument=10)
    rep_a = a2m2.compact()
    assert rep_a.instruments_removed == 1  # only slot 9 removed; 0..8 pinned!
    assert len(a2m2.instruments) == 10

    # 2. Arkos unreachable order pruning resyncs sub.n_rows and Track.n_rows to max remaining position height
    aks = ArkosSong(n_rows=8, title="HeightResync")
    aks.instruments.append(ArkosInstrument(name="Lead"))
    sub_a = aks.subsongs[0]
    for ch in range(3):
        sub_a.tracks[ch][1] = Track(16)
    sub_a.patterns.append(ArkosPattern(track_indexes=[1, 1, 1], speed_track_index=0, event_track_index=0))
    sub_a.positions.append(ArkosPosition(pattern_index=1, height=16))
    sub_a.orders.append_order([1, 1, 1])
    sub_a.n_rows = 16
    sub_a.loop_start_position = 0
    sub_a.end_position = 0  # position 1 (height 16) is unreachable!
    assert sub_a.n_rows == 16
    aks.set_note(0, 0, 0, "C-4", instrument=1)
    rep_aks = aks.compact()
    assert rep_aks.orders_removed == 1
    assert sub_a.n_rows == 8
    assert all(tr.n_rows == 8 for ch in range(3) for tr in sub_a.tracks[ch].values())
    assert aks.diff(load_song_from_bytes(aks.to_bytes())) == []

    # 3. UGE & GT2 report accurate instruments_removed counts
    uge = UGESong(title="OptUGE")
    uge.duty_instruments[0] = UGEInstrument(name="Used", instrument_type="duty", duty=2)
    uge.duty_instruments[1] = UGEInstrument(name="Unused", instrument_type="duty", duty=3)
    uge.set_note(0, 0, 0, "C-4", instrument=0)
    rep_u = uge.compact()
    assert rep_u.instruments_removed == 1

    gt = GoatTrackerSong(n_rows=8)
    gt.instruments.extend([GoatInstrument(name="Used"), GoatInstrument(name="Unused")])
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    rep_gt = gt.compact()
    assert rep_gt.instruments_removed == 1

    # 4. RAD sparse slots are NOT silently renumbered when 0 instruments are removed
    rad = RADSong()
    rad.instruments.append(RADInstrument(index=5, name="Sparse5"))
    rad.set_note(0, 0, 0, "C-4", instrument=4)
    rep_r = rad.compact()
    assert rep_r.instruments_removed == 0
    assert rad.instruments[0].index == 5
    assert rad.get_cell(0, 0, 0).instrument == 4

    # 5. BTM ADPCM sample pruning
    btm = BambooTrackerSong(n_rows=8)
    btm.samples.append(BTMADPCMSample(index=0, raw_adpcm=b"\x11\x22"))
    btm.samples.append(BTMADPCMSample(index=1, raw_adpcm=b"\x33\x44"))
    btm.instruments.append(BTMInstrument(index=0, name="ADPCM", inst_type=2, adpcm_sample_idx=1))
    btm.set_note(0, 0, 0, "C-4", instrument=0)
    rep_b = btm.compact()
    assert rep_b.samples_removed == 1
    assert len(btm.samples) == 1 and btm.samples[0].index == 0 and btm.instruments[0].adpcm_sample_idx == 0
    assert btm.diff(load_song_from_bytes(btm.to_bytes())) == []


# ===========================================================================
# #240 — split_stems() 7 live-engine lockstep & audio fixes
# ===========================================================================


def test_240_split_stems_sparse_tid_rightmost_winner_and_ym2612_dac() -> None:
    # 1. Sparse order-referenced TIDs on FTM are never clobbered by _alloc_free_track_id
    ftm = FTMSong(n_rows=8)
    ftm.instruments.append(FTMInstrument(index=0, name="Lead"))
    # Order 0 references TID 0 (in tracks[0]) and order 1 references TID 1 (NOT in tracks[0] yet!)
    ftm.orders.append_order([1, 1, 1, 1, 1])
    ftm.subsongs[0].tracks[1][1] = Track(8)
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    ftm.set_cell(0, 0, 1, note="E-4", instrument=0, effects=[Effect("F", 4)])
    ftm.set_cell(1, 0, 1, note="G-4", instrument=0, effects=[Effect("F", 8)])
    stems = split_stems(ftm, groups={"ch0": [0], "ch1": [1]})
    for st in stems.values():
        assert math.isclose(st.get_duration(), ftm.get_duration(), rel_tol=1e-9)
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []

    # 2. Global-FX rightmost-winner precedence: ch3 sets F05, ch4 sets F08 -> rightmost ch4 (F08) MUST win!
    ftm2 = FTMSong(n_rows=8)
    ftm2.instruments.append(FTMInstrument(index=0, name="I0"))
    ftm2.set_note(0, 0, 0, "C-4", instrument=0)
    ftm2.set_cell(0, 2, 3, effects=[Effect("F", 5)])
    ftm2.set_cell(0, 2, 4, effects=[Effect("F", 8)])  # rightmost winner!
    stems2 = split_stems(ftm2, groups={"ch0": [0]})
    assert math.isclose(stems2["ch0"].get_duration(), ftm2.get_duration(), rel_tol=1e-9)
    fx_ch0 = [fx for fx in stems2["ch0"].get_cell(0, 2, 0).effects if fx is not None]
    assert Effect("F", 8) in fx_ch0 and Effect("F", 5) not in fx_ch0

    # 3. Furnace Genesis YM2612 chip-global 17xx DAC enable on ch0 relocated onto FM6 (ch5) stem!
    gen = FurnaceSong(chips=[FUR_CHIP_YM2612, FUR_CHIP_SN76489], n_rows=8, compressed=False)
    gen.instruments.append(FurnaceInstrument(name="FM"))
    gen.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("17", 0x01)])  # DAC enable on FM1!
    gen.set_cell(0, 2, 5, note="C-3", instrument=0)  # DAC drum on FM6 (ch5)!
    gen_stems = split_stems(gen, groups={"fm6": [5], "psg": [6, 7, 8, 9]})
    fm6_fx = [fx for fx in gen_stems["fm6"].get_cell(0, 0, 5).effects if fx is not None]
    psg_fx = [fx for fx in gen_stems["psg"].get_cell(0, 0, 6).effects if fx is not None]
    assert Effect("17", 0x01) in fm6_fx  # Relocated onto FM6 stem!
    assert Effect("17", 0x01) not in psg_fx  # NOT leaked onto PSG stem!

    # 4. DMF Genesis 17xx DAC enable on ch0 relocated onto FM6 (ch5) stem
    dmf_gen = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8, compressed=False)
    dmf_gen.instruments.append(DMFInstrument(name="FM"))
    dmf_gen.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("17", 0x01)])
    dmf_gen.set_cell(0, 2, 5, note="C-3", instrument=0)
    dmf_stems = split_stems(dmf_gen, groups={"fm6": [5]})
    assert Effect("17", 0x01) in [fx for fx in dmf_stems["fm6"].get_cell(0, 0, 5).effects if fx is not None]


def test_240_split_stems_ahx_nonempty_track0_gt2_lengths_lsdj_chains_and_arkos_digidrum() -> None:
    # 1. AHX non-empty Track 0 (track0_saved=True): MUST NOT reuse Track 0 as empty_tid!
    ahx = AHXSong(n_rows=8, title="Track0Saved")
    ahx.track0_saved = True
    ahx.instruments.append(AHXInstrument(name="I0"))
    ahx.track_pool[0].set_note(0, "C-3", instrument=0)  # Track 0 has a real note!
    ahx.track_pool[1] = Track(8)
    ahx.track_pool[1].set_note(0, "G-3", instrument=0)
    ahx.orders.set(0, 0, 0)
    ahx.orders.set(0, 1, 1)
    stems_a = split_stems(ahx, groups={"ch0": [0], "ch1": [1]})
    assert _note_sig(stems_a["ch0"]) == [(0, "C-3", 0.0)]
    assert _note_sig(stems_a["ch1"]) == [(1, "G-3", 0.0)]

    # 2. GoatTracker 2 multi-length patterns: each pattern length gets its own empty pattern!
    gt = GoatTrackerSong(n_rows=8)
    gt.instruments.append(GoatInstrument(name="Lead"))
    gt.subsongs[0].tracks[0][0] = Track(8)
    gt.subsongs[0].tracks[0][1] = Track(16)
    gt.subsongs[0].tracks[1][0] = Track(8)
    gt.subsongs[0].tracks[1][1] = Track(16)
    gt.order_lists[0][0].steps = [GoatOrderStep(pattern=0), GoatOrderStep(pattern=1)]
    gt.order_lists[0][1].steps = [GoatOrderStep(pattern=0), GoatOrderStep(pattern=1)]
    gt.sync_orders_from_order_lists()
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt.set_note(1, 0, 1, "E-4", instrument=0)
    gt_stems = split_stems(gt, groups={"ch0": [0], "ch1": [1]})
    for st in gt_stems.values():
        assert math.isclose(st.get_duration(), gt.get_duration(), rel_tol=1e-9)
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []

    # 3. LSDJ repeated chains do NOT overflow the 255-phrase bank!
    lsdj = LSDJSong(name="MANYCH")
    lsdj.instruments[0] = LSDJInstrument(name="P", allocated=True)
    # 20 song rows all referencing chain 0 (with 16 steps of phrase 0) on ch0 and chain 1 on ch1
    for step_i in range(16):
        lsdj.set_chain_step(0, step_i, 0)
        lsdj.set_chain_step(1, step_i, 1)
    for row_i in range(20):
        lsdj.set_song_chain(row_i, 0, 0)
        lsdj.set_song_chain(row_i, 1, 1)
    lsdj._projects[0].phrases[0].set_note(0, "C-4", instrument=0)
    lsdj._projects[0].phrases[1].set_note(0, "E-4", instrument=0)
    lsdj.sync_orders()
    lsdj_stems = split_stems(lsdj, groups={"ch0": [0], "ch1": [1]})
    for st in lsdj_stems.values():
        assert math.isclose(st.get_duration(), lsdj.get_duration(), rel_tol=1e-9)
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []

    # 4. Arkos digidrums: automatic split emits a dedicated "Digidrum" stem AND non-digidrum stems reload cleanly!
    aks = ArkosSong(n_rows=8, title="DigiSplit")
    aks.instruments.append(ArkosInstrument(name="Lead"))
    aks.instruments.append(
        ArkosInstrument(
            name="Kick",
            instrument_type="digi",
            end_index=1,
            sample=ArkosSampleData(pcm_u8=b"\x80\x80", end_index=1),
        )
    )
    aks.set_note(0, 0, 0, "C-4", instrument=1)
    aks.subsongs[0].event_tracks[1] = ArkosSpecialTrack(index=1, cells={0: 2, 4: 2})
    aks.subsongs[0].patterns[0].event_track_index = 1
    aks_stems = split_stems(aks, by="channel")
    assert "Digidrum" in aks_stems
    assert aks_stems["Digidrum"].subsongs[0].event_tracks[1].cells == {0: 2, 4: 2}
    # Channel stems cleared event_tracks cleanly and reload with diff() == []
    for name, st in aks_stems.items():
        if name != "Digidrum":
            assert st.subsongs[0].event_tracks == {}
            assert st.subsongs[0].patterns[0].event_track_index == 0
        assert math.isclose(st.get_duration(), aks.get_duration(), rel_tol=1e-9)
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []


# ===========================================================================
# #241 — concatenate_songs() core crashes, data corruption & timing/flow fixes
# ===========================================================================


def test_241_sparse_instrument_slots_arkos_ev0_and_row0_tempo_skip() -> None:
    # 1. Sparse instrument indices on BTM, RAD, FTM concatenate cleanly with no index collisions
    btm1, btm2 = BambooTrackerSong(n_rows=8), BambooTrackerSong(n_rows=8)
    btm1.instruments.append(BTMInstrument(index=5, name="B1"))
    btm1.set_note(0, 0, 0, "C-4", instrument=5)
    btm2.instruments.append(BTMInstrument(index=5, name="B2"))
    btm2.set_note(0, 0, 0, "E-4", instrument=5)
    bj = concatenate_songs([btm1, btm2])
    assert len({i.index for i in bj.instruments}) == 2
    assert bj.diff(load_song_from_bytes(bj.to_bytes())) == []

    rad1, rad2 = RADSong(speed=6), RADSong(speed=6)
    rad1.instruments.append(RADInstrument(index=10, name="R1"))
    rad1.set_note(0, 0, 0, "C-4", instrument=9)
    rad2.instruments.append(RADInstrument(index=10, name="R2"))
    rad2.set_note(0, 0, 0, "G-4", instrument=9)
    rj = concatenate_songs([rad1, rad2])
    assert len({i.index for i in rj.instruments}) == 2
    assert rj.diff(load_song_from_bytes(rj.to_bytes())) == []

    ftm1, ftm2 = FTMSong(n_rows=8, speed=6), FTMSong(n_rows=8, speed=3)
    ftm1.instruments.append(FTMInstrument(index=4, name="F1"))
    ftm1.set_note(0, 0, 0, "C-4", instrument=4)
    ftm2.instruments.append(FTMInstrument(index=4, name="F2"))
    # Song B already explicitly sets F02 on row 0 -> row-0 tempo injection MUST NOT clobber it!
    ftm2.set_cell(0, 0, 0, note="E-4", instrument=4, effects=[Effect("F", 2)])
    fj = concatenate_songs([ftm1, ftm2])
    assert len({i.index for i in fj.instruments}) == 2
    row0_fxs = [fx for ch in range(fj.n_channels) for fx in fj.get_cell(1, 0, ch).effects if fx is not None]
    assert Effect("F", 2) in row0_fxs and Effect("F", 3) not in row0_fxs
    assert fj.diff(load_song_from_bytes(fj.to_bytes())) == []

    # 2. Arkos event_tracks[0] is never overwritten (next_ev >= 1)
    aks1, aks2 = ArkosSong(n_rows=8), ArkosSong(n_rows=8)
    aks1.instruments.append(ArkosInstrument(name="A1"))
    aks2.instruments.append(ArkosInstrument(name="A2"))
    aks1.set_note(0, 0, 0, "C-4", instrument=1)
    aks2.set_note(0, 0, 0, "E-4", instrument=1)
    aks2.subsongs[0].event_tracks[1] = ArkosSpecialTrack(index=1, cells={0: 1})
    aks2.subsongs[0].patterns[0].event_track_index = 1
    aj = concatenate_songs([aks1, aks2])
    assert 0 not in aj.subsongs[0].event_tracks
    assert aj.subsongs[0].patterns[1].event_track_index >= 1
    assert aj.diff(load_song_from_bytes(aj.to_bytes())) == []


def test_241_whole_pattern_cloning_furnace_grooves_3song_speed_and_ahx_lsdj_uge() -> None:
    # 1. Whole-pattern format (VT2) clones shared patterns before injecting row-0 speed so repeats don't leak!
    v1 = VT2Song(n_rows=8, speed=6)
    v1.set_note(0, 0, 0, "C-4", instrument=0)
    v2 = VT2Song(n_rows=8, speed=3)
    v2.orders.append_order([0, 0, 0])  # order 0 and order 1 share pattern 0!
    v2.set_note(0, 0, 0, "E-4", instrument=0)
    v2.set_cell(0, 4, 0, effects=[Effect("B0", 4)])  # mid-pattern speed change
    vj = concatenate_songs([v1, v2])
    # Order 1 (first order of v2) gets B03 on row 0, but order 2 (repeat of v2 pat 0) MUST NOT share that B03!
    assert vj.orders.get(1, 0) != vj.orders.get(2, 0)
    assert vj.diff(load_song_from_bytes(vj.to_bytes())) == []

    # 2. Furnace multi-speed groove + virtual_tempo_num/den synchronization
    f1 = FurnaceSong(n_rows=8, speeds=(6,), compressed=False)
    f1.instruments.append(FurnaceInstrument(name="I1"))
    f1.set_note(0, 0, 0, "C-4", instrument=0)
    f2 = FurnaceSong(n_rows=8, speeds=(4, 3, 4, 3), compressed=False)
    f2.subsongs[0].virtual_tempo_num = 120
    f2.subsongs[0].virtual_tempo_den = 150
    f2.instruments.append(FurnaceInstrument(name="I2"))
    f2.set_note(0, 0, 0, "E-4", instrument=0)
    fj = concatenate_songs([f1, f2])
    assert math.isclose(fj.get_duration(), f1.get_duration() + f2.get_duration(), rel_tol=1e-4)
    assert fj.diff(load_song_from_bytes(fj.to_bytes())) == []

    # 3. DMF dual-speed (09xx / 0Fxx) sync
    d1 = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8, compressed=False)
    d1.tick_time_1 = 6
    d1.tick_time_2 = 6
    d1.instruments.append(DMFInstrument(name="D1"))
    d1.set_note(0, 0, 0, "C-4", instrument=0)
    d2 = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8, compressed=False)
    d2.tick_time_1 = 4
    d2.tick_time_2 = 2
    d2.instruments.append(DMFInstrument(name="D2"))
    d2.set_note(0, 0, 0, "G-4", instrument=0)
    dj = concatenate_songs([d1, d2])
    assert math.isclose(dj.get_duration(), d1.get_duration() + d2.get_duration(), rel_tol=1e-4)
    assert dj.diff(load_song_from_bytes(dj.to_bytes())) == []

    # 4. 3-song Arkos [speed=6, speed=3, speed=6]: section 2 MUST reset speed back to 6!
    a1 = ArkosSong(n_rows=8, initial_speed=6)
    a2 = ArkosSong(n_rows=8, initial_speed=3)
    a3 = ArkosSong(n_rows=8, initial_speed=6)
    for a, note in ((a1, "C-4"), (a2, "E-4"), (a3, "G-4")):
        a.instruments.append(ArkosInstrument(name=note))
        a.set_note(0, 0, 0, note, instrument=1)
    aj3 = concatenate_songs([a1, a2, a3])
    assert math.isclose(aj3.get_duration(), a1.get_duration() + a2.get_duration() + a3.get_duration(), rel_tol=1e-4)

    # 5. LSDJ intermediate HFF halt neutralized to H00 (never stops at section 0!)
    l1, l2 = LSDJSong(name="L1"), LSDJSong(name="L2")
    l1.instruments[0] = LSDJInstrument(name="I1", allocated=True)
    l2.instruments[0] = LSDJInstrument(name="I2", allocated=True)
    l1.set_song_chain(0, 0, 0)
    l1.set_chain_step(0, 0, 0)
    l1._projects[0].phrases[0].set_note(0, "C-4", instrument=0)
    l1._projects[0].phrases[0].set_note(4, "", effect="HFF")
    l1.sync_orders()
    l2.set_song_chain(0, 0, 0)
    l2.set_chain_step(0, 0, 0)
    l2._projects[0].phrases[0].set_note(0, "G-4", instrument=0)
    l2.sync_orders()
    lj = concatenate_songs([l1, l2])
    notes_l = [e.note for e in lj.iter_note_events()]
    assert "C-4" in notes_l and "G-4" in notes_l

    # 6. AHX non-empty Track 0 preserved + restart_order updated
    x1, x2 = AHXSong(n_rows=8), AHXSong(n_rows=8)
    x1.track0_saved = True
    x1.instruments.append(AHXInstrument(name="X1"))
    x1.track_pool[0].set_note(0, "C-3", instrument=0)
    x2.track0_saved = True
    x2.instruments.append(AHXInstrument(name="X2"))
    x2.track_pool[0].set_note(0, "E-3", instrument=0)
    x2.subsongs[0].restart_order = 0
    xj = concatenate_songs([x1, x2], gap_orders=1)
    assert xj.n_orders == 3
    assert xj.subsongs[0].restart_order == 2
    assert {e.note for e in xj.iter_note_events()} == {"C-3", "E-3"}

    # 7. UGE caches (ch, old_t) per channel and enforces 127-order cap
    u1, u2 = UGESong(), UGESong()
    u1.set_note(0, 0, 0, "C-4", instrument=0)
    u2.orders.append_order([0, 0, 0, 0])  # reuses pattern 0 twice!
    u2.set_note(0, 0, 0, "E-4", instrument=0)
    uj = concatenate_songs([u1, u2])
    assert uj.n_orders == 3
    assert uj.orders.get(1, 0) == uj.orders.get(2, 0)  # reused via (ch, old_t) cache!
    assert uj.diff(load_song_from_bytes(uj.to_bytes())) == []


# ===========================================================================
# #242 — concatenate_songs() side-table merges, VT2 TurboSound & guards
# ===========================================================================


def test_242_side_table_merges_gt2_btm_lsdj_uge_vt2_arkos_a2m_fur() -> None:
    # 1. GoatTracker 2 merges wave/pulse/filter/speed tables + offsets instrument ptrs & pattern FX!
    g1, g2 = GoatTrackerSong(n_rows=8), GoatTrackerSong(n_rows=8)
    g1.wave_table = [GoatTableEntry(0x41, 0x00), GoatTableEntry(0xFF, 0x01)]
    g1.speed_table = [GoatTableEntry(0x01, 0x10)]
    g1.instruments.append(GoatInstrument(name="G1", wave_ptr=1))
    g1.set_note(0, 0, 0, "C-4", instrument=0)

    g2.wave_table = [GoatTableEntry(0x21, 0x00), GoatTableEntry(0xFF, 0x01)]
    g2.speed_table = [GoatTableEntry(0x02, 0x20)]
    g2.instruments.append(GoatInstrument(name="G2", wave_ptr=1))
    g2.set_cell(0, 0, 0, note="E-4", instrument=0, effects=[Effect("4", 0x01)])  # 401 -> speed_table[1]
    gj = concatenate_songs([g1, g2])
    assert len(gj.wave_table) == 4
    assert gj.wave_table[3] == GoatTableEntry(0xFF, 0x03)  # internal jump target offset by +2!
    assert gj.instruments[1].wave_ptr == 3  # wave_ptr offset by +2!
    assert gj.get_cell(1, 0, 0).get_effect(0) == Effect("4", 0x02)  # speed FX offset by +1!
    assert gj.diff(load_song_from_bytes(gj.to_bytes())) == []

    # 2. BTM merges properties (FM envelope / SSG waveform), samples, and grooves + 0Oxx
    b1, b2 = BambooTrackerSong(n_rows=8), BambooTrackerSong(n_rows=8)
    b1.grooves = [[6, 6]]
    b1.properties.sequences[(0x30, 0)] = BTMSequence(prop_id=0x30, index=0, data=[0, 1])
    b1.instruments.append(BTMInstrument(index=0, name="B1", inst_type=1, ssg_wave_enabled=True, ssg_wave_idx=0))
    b1.set_note(0, 0, 6, "C-4", instrument=0)

    b2.grooves = [[4, 3]]
    b2.properties.sequences[(0x30, 0)] = BTMSequence(prop_id=0x30, index=0, data=[2, 3])
    b2.instruments.append(BTMInstrument(index=0, name="B2", inst_type=1, ssg_wave_enabled=True, ssg_wave_idx=0))
    b2.set_cell(0, 0, 6, note="G-4", instrument=0, effects=[Effect("0O", 0)])
    bj = concatenate_songs([b1, b2])
    assert len(bj.grooves) == 2 and bj.grooves[1] == [4, 3]
    assert bj.get_cell(1, 0, 6).get_effect(0) == Effect("0O", 1)
    assert bj.diff(load_song_from_bytes(bj.to_bytes())) == []

    # 3. LSDJ merges tables, grooves, synths, and wavetables + Axx/Gxx remapping
    l1, l2 = LSDJSong(name="LT1"), LSDJSong(name="LT2")
    l1._projects[0].tables[0].allocated = True
    l1._projects[0].tables[0].steps[0] = LSDJTableStep(transpose=12)
    l1.instruments[0] = LSDJInstrument(name="I1", allocated=True, table=0)
    l1.set_song_chain(0, 0, 0)
    l1.set_chain_step(0, 0, 0)
    l1._projects[0].phrases[0].set_note(0, "C-4", instrument=0)
    l1.sync_orders()

    l2._projects[0].tables[0].allocated = True
    l2._projects[0].tables[0].steps[0] = LSDJTableStep(transpose=7)
    l2._projects[0].grooves[1] = [4, 4, 3, 3] + [0] * 12
    l2.instruments[0] = LSDJInstrument(name="I2", allocated=True, table=0)
    l2.set_song_chain(0, 0, 0)
    l2.set_chain_step(0, 0, 0)
    l2._projects[0].phrases[0].set_note(0, "E-4", instrument=0, effect="G01")
    l2.sync_orders()
    lj = concatenate_songs([l1, l2])
    assert lj._projects[0].instruments[1].table == 1
    assert lj._projects[0].tables[1].steps[0].transpose == 7
    assert lj.diff(load_song_from_bytes(lj.to_bytes())) == []

    # 4. UGE merges custom wavetables and routines (remapping 6xx)
    u1, u2 = UGESong(), UGESong()
    u1.routines[0] = "call _r1"
    u1.set_cell(0, 0, 0, note="C-4", instrument=0, effects=[Effect("6", 0)])
    u2.routines[0] = "call _r2"
    u2.wavetables[1].data = [15 - i for i in range(16)] * 2
    u2.wave_instruments[0].waveform = 1
    u2.set_cell(0, 0, 2, note="C-4", instrument=0, effects=[Effect("6", 0)])
    uj = concatenate_songs([u1, u2])
    assert "call _r2" in uj.routines
    r2_idx = uj.routines.index("call _r2")
    assert uj.get_cell(1, 0, 2).get_effect(0) == Effect("6", r2_idx)
    assert uj.diff(load_song_from_bytes(uj.to_bytes())) == []

    # 5. VT2 merges ornaments + TurboSound second_chip recursively
    v1, v2 = VT2Song(n_rows=8), VT2Song(n_rows=8)
    v1.ornaments[0] = VT2Ornament(index=1, values=[0, 4, 7])
    v1.set_note(0, 0, 0, "C-4", instrument=0)
    v1.cell_env_orn[(0, 0, 0)] = (15, 1)
    v1.second_chip = VT2Song(n_rows=8)
    v1.second_chip.set_note(0, 0, 0, "C-3", instrument=0)

    v2.ornaments[0] = VT2Ornament(index=1, values=[0, 3, 7])
    v2.set_note(0, 0, 0, "E-4", instrument=0)
    v2.cell_env_orn[(0, 0, 0)] = (15, 1)
    v2.second_chip = VT2Song(n_rows=8)
    v2.second_chip.set_note(0, 0, 0, "E-3", instrument=0)
    vj = concatenate_songs([v1, v2])
    assert vj.second_chip is not None and vj.second_chip.n_orders == 2
    assert vj.cell_env_orn[(1, 0, 0)] == (15, 2)  # ornament 1 -> 2!
    assert vj.diff(load_song_from_bytes(vj.to_bytes())) == []

    # 6. Arkos merges arpeggios & pitch_tables and remaps A/P effects
    ak1, ak2 = ArkosSong(n_rows=8), ArkosSong(n_rows=8)
    ak1.instruments.append(ArkosInstrument(name="A1"))
    ak1.arpeggios.append(ArkosArpeggio(name="Maj", values=[0, 4, 7]))
    ak1.set_note(0, 0, 0, "C-4", instrument=1)

    ak2.instruments.append(ArkosInstrument(name="A2"))
    ak2.arpeggios.append(ArkosArpeggio(name="Min", values=[0, 3, 7]))
    ak2.pitch_tables.append(ArkosPitchTable(name="Vib", values=[0, 2, -2]))
    ak2.set_cell(
        0, 0, 0, note="E-4", instrument=1, effects=[arkos_effect("arpeggioTable", 1), arkos_effect("pitchTable", 1)]
    )
    akj = concatenate_songs([ak1, ak2])
    assert len(akj.arpeggios) == 3 and len(akj.pitch_tables) == 2
    assert akj.get_cell(1, 0, 0).get_effect(0) == arkos_effect("arpeggioTable", 2)
    assert akj.diff(load_song_from_bytes(akj.to_bytes())) == []

    # 7. A2M merges arpeggio_tables and vibrato_tables and remaps fmreg_table refs
    m1, m2 = A2MSong(n_channels=9, n_rows=16), A2MSong(n_channels=9, n_rows=16)
    m1.arpeggio_tables[1] = A2MArpeggioTable(length=2, data=[0, 4])
    m1.instruments.extend([A2MInstrument(name=f"M1_{i}") for i in range(9)])
    m1.set_note(0, 0, 0, "C-4", instrument=0)

    m2.arpeggio_tables[1] = A2MArpeggioTable(length=2, data=[0, 7])
    m2.vibrato_tables[1] = A2MVibratoTable(length=2, data=[1, -1])
    m2.instruments.append(A2MInstrument(name="M2", fmreg_table=A2MFMRegTable(arpeggio_table=1, vibrato_table=1)))
    m2.set_note(0, 0, 0, "E-4", instrument=0)
    mj = concatenate_songs([m1, m2])
    assert 2 in mj.arpeggio_tables and 1 in mj.vibrato_tables
    remapped_ins = mj.instruments[mj.get_cell(1, 0, 0).instrument or 0]
    assert remapped_ins.fmreg_table is not None and remapped_ins.fmreg_table.arpeggio_table == 2
    assert mj.diff(load_song_from_bytes(mj.to_bytes())) == []

    # 8. Furnace & DMF 10xx wavetable effect remapping
    pf1 = FurnaceSong(chips=[FUR_CHIP_GB], n_rows=8, compressed=False)
    pf1.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[1, 2, 3, 4]))
    pf1.set_note(0, 0, 2, "C-4")
    pf2 = FurnaceSong(chips=[FUR_CHIP_GB], n_rows=8, compressed=False)
    pf2.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[8, 7, 6, 5]))
    pf2.set_cell(0, 0, 2, note="E-4", effects=[Effect("10", 0)])
    pfj = concatenate_songs([pf1, pf2])
    assert pfj.get_cell(1, 0, 2).get_effect(0) == Effect("10", 1)

    dm1 = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=8, compressed=False)
    dm1.wavetables.append(DMFWavetable(data=[1] * 32))
    dm2 = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=8, compressed=False)
    dm2.wavetables.append(DMFWavetable(data=[2] * 32))
    dm2.set_cell(0, 0, 0, note="E-4", effects=[Effect("10", 0)])
    dmj = concatenate_songs([dm1, dm2])
    assert dmj.get_cell(1, 0, 0).get_effect(0) == Effect("10", 1)


def test_242_compatibility_guards_raise_value_error() -> None:
    # Furnace time_base mismatch
    f1, f2 = FurnaceSong(n_rows=8), FurnaceSong(n_rows=8)
    f2.subsongs[0].time_base = 1
    with pytest.raises(ValueError, match="time_base"):
        concatenate_songs([f1, f2])

    # DMF time_base & PAL/NTSC mismatch
    d1, d2 = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8), DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8)
    d2.time_base = 1
    with pytest.raises(ValueError, match="time_base"):
        concatenate_songs([d1, d2])
    d3 = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8)
    d3.subsongs[0].tick_hz = 50.0
    with pytest.raises(ValueError, match="tick rate"):
        concatenate_songs([d1, d3])

    # FTM machine & engine_speed mismatch
    ft1, ft2 = FTMSong(n_rows=8), FTMSong(n_rows=8)
    ft2.machine = 1
    with pytest.raises(ValueError, match="machine"):
        concatenate_songs([ft1, ft2])
    ft3 = FTMSong(n_rows=8)
    ft3.engine_speed = 120
    with pytest.raises(ValueError, match="engine_speed"):
        concatenate_songs([ft1, ft3])

    # AHX/HVL speed_multiplier mismatch
    ah1, ah2 = AHXSong(n_rows=8, speed_multiplier=1), AHXSong(n_rows=8, speed_multiplier=2)
    with pytest.raises(ValueError, match="speed_multiplier"):
        concatenate_songs([ah1, ah2])
    hv1, hv2 = HVLSong(n_rows=8, speed_multiplier=1), HVLSong(n_rows=8, speed_multiplier=3)
    with pytest.raises(ValueError, match="speed_multiplier"):
        concatenate_songs([hv1, hv2])

    # VT2 single vs TurboSound, int_freq, note_table mismatch
    v1, v2 = VT2Song(n_rows=8), VT2Song(n_rows=8)
    v2.second_chip = VT2Song(n_rows=8)
    with pytest.raises(ValueError, match="TurboSound"):
        concatenate_songs([v1, v2])
    v3 = VT2Song(n_rows=8)
    v3.int_freq = 60000
    with pytest.raises(ValueError, match="int_freq"):
        concatenate_songs([v1, v3])
    v4 = VT2Song(n_rows=8)
    v4.note_table = 2
    with pytest.raises(ValueError, match="note_table"):
        concatenate_songs([v1, v4])

    # Arkos replay_frequency_hz & PSG type/clock mismatch
    ak1, ak2 = ArkosSong(n_rows=8), ArkosSong(n_rows=8)
    ak2.subsongs[0].replay_frequency_hz = 60.0
    with pytest.raises(ValueError, match="replay_frequency_hz"):
        concatenate_songs([ak1, ak2])
    ak3 = ArkosSong(n_rows=8)
    ak3.subsongs[0].psgs = [ArkosPSGConfig(psg_type="ay", frequency_hz=1_773_400)]
    with pytest.raises(ValueError, match="PSG"):
        concatenate_songs([ak1, ak3])

    # RAD bpm/slow_timer mismatch
    r1, r2 = RADSong(bpm=125), RADSong(bpm=140)
    with pytest.raises(ValueError, match="RAD playback rate"):
        concatenate_songs([r1, r2])

    # UGE timer mismatch
    u1, u2 = UGESong(), UGESong()
    u2.timer_enabled = True
    with pytest.raises(ValueError, match="timer"):
        concatenate_songs([u1, u2])

    # BTM tick_frequency mismatch
    b1, b2 = BambooTrackerSong(n_rows=8), BambooTrackerSong(n_rows=8)
    b2.tick_frequency = 50
    with pytest.raises(ValueError, match="tick_frequency"):
        concatenate_songs([b1, b2])

    # A2M percussion_mode / flag_4op mismatch
    m1, m2 = A2MSong(n_channels=9, n_rows=16), A2MSong(n_channels=9, n_rows=16)
    m2.percussion_mode = True
    with pytest.raises(ValueError, match="percussion_mode"):
        concatenate_songs([m1, m2])


# ===========================================================================
# #243 — Composer UX QoL polish
# ===========================================================================


def test_243_top_level_fur_chip_lazy_exports() -> None:
    # Top-level constants work directly
    assert FUR_CHIP_NES == 0x06
    assert FUR_CHIP_YM2612 == 0x83
    assert FUR_CHIP_SN76489 == 0x03

    # Verify cold import of pulseroll stays lazy (does NOT eagerly load furnace submodules)
    out = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "import sys, pulseroll; "
            "assert 'pulseroll.formats.furnace.chips' not in sys.modules; "
            "assert pulseroll.FUR_CHIP_YM2612 == 0x83; "
            "print('OK')",
        ],
        text=True,
    )
    assert out.strip() == "OK"


def test_243_deduplicate_instruments_in_optimize_and_concatenate() -> None:
    # 1. optimize_song(..., deduplicate_instruments=True)
    fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    fur.instruments.append(FurnaceInstrument(name="Bass"))
    fur.instruments.append(FurnaceInstrument(name="Bass"))  # exact duplicate of slot 0!
    fur.set_note(0, 0, 0, "C-3", instrument=0)
    fur.set_note(0, 4, 0, "E-3", instrument=1)
    opt, rep = optimize_song(fur, deduplicate_instruments=True)
    assert rep.instruments_deduplicated == 1
    assert rep.instruments_removed == 1
    assert len(opt.instruments) == 1
    assert opt.get_cell(0, 4, 0).instrument == 0
    assert opt.diff(load_song_from_bytes(opt.to_bytes())) == []

    # 2. concatenate_songs(..., deduplicate_instruments=True)
    f1 = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    f1.instruments.append(FurnaceInstrument(name="Lead"))
    f1.set_note(0, 0, 0, "C-4", instrument=0)
    f2 = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, compressed=False)
    f2.instruments.append(FurnaceInstrument(name="Lead"))
    f2.set_note(0, 0, 0, "G-4", instrument=0)
    j_dup = concatenate_songs([f1, f2], deduplicate_instruments=False)
    j_dedup = concatenate_songs([f1, f2], deduplicate_instruments=True)
    assert len(j_dup.instruments) == 2
    assert len(j_dedup.instruments) == 1
    assert j_dedup.get_cell(1, 0, 0).instrument == 0


def test_243_track_set_note_ascii_channel_headers_and_lint_counts() -> None:
    # 1. Track.set_note()
    tr = Track(16)
    tr.set_note(0, "C-4", instrument=1, volume=12, effect="F04")
    tr.set_note(4, "E-4", instrument=2, effects=["0481", Effect("0B", 0)])
    assert tr._cells is None  # remained lazy sparse!
    assert tr.peek_cell(0).note == "C-4" and tr.peek_cell(0).instrument == 1
    assert tr.peek_cell(0).get_effect(0) == Effect("F", 4)
    assert tr.peek_cell(4).get_effect(0) == Effect("04", 0x81)
    assert tr.peek_cell(4).get_effect(1) == Effect("0B", 0)
    with pytest.raises(ValueError, match="not both"):
        tr.set_note(0, "C-4", effect="F04", effects=["F04"])

    # 2. Song.to_ascii() channel column headers (Furnace chip defaults + custom names + FTM)
    gen = FurnaceSong(chips=[FUR_CHIP_YM2612, FUR_CHIP_SN76489], n_rows=4, compressed=False)
    gen.set_note(0, 0, 0, "C-4")
    ascii_gen = gen.to_ascii()
    assert "YM2612 1" in ascii_gen and "SN76489 1" in ascii_gen
    gen.subsongs[0].channel_names[0] = "FM Lead"
    assert "FM Lead" in gen.to_ascii()
    assert "FM Lead" not in gen.to_ascii(include_headers=False)

    ftm = FTMSong(n_rows=4)
    ftm.set_note(0, 0, 0, "C-4")
    assert "Pulse 1" in ftm.to_ascii()

    # 3. LintReport.error_count, .warning_count, .info_count
    rep = lint_song(ftm, "general")
    assert rep.error_count == len(rep.errors)
    assert rep.warning_count == len(rep.warnings)
    assert rep.info_count == len(rep.infos)
    assert rep.to_dict()["summary"]["errors"] == rep.error_count
