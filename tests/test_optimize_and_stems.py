"""Comprehensive tests for v1.7.0: #90 (compact/optimize), #94 (split_stems/concatenate_songs), and #237 polish."""

from __future__ import annotations

import array
import math
from typing import Any

import pytest

from pulseroll import (
    A2MInstrument,
    A2MSong,
    AHXInstrument,
    AHXSong,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSong,
    BTMInstrument,
    BambooTrackerSong,
    CompactReport,
    DMFInstrument,
    DMFMacro,
    DMFSong,
    DMFWavetable,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_NES,
    EXP_VRC6,
    Effect,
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
    GoatTrackerSong,
    HVLSong,
    LSDJInstrument,
    LSDJSong,
    RADInstrument,
    RADSong,
    SEQ_VOLUME,
    SampleMapFeature,
    Track,
    UGESong,
    VT2Sample,
    VT2SampleLine,
    VT2Song,
    concatenate_songs,
    load_song_from_bytes,
    optimize_song,
    split_stems,
)
from pulseroll.formats.furnace.chips import FUR_CHIP_NES, FUR_CHIP_SN76489, FUR_CHIP_YM2612


def _note_sig(song: Any, *, subsong: int | None = None) -> list[tuple[int, str, float, float]]:
    return [
        (ev.channel, ev.note, round(ev.start_seconds, 6), round(ev.end_seconds, 6))
        for ev in song.iter_note_events(subsong=subsong, max_loops=1)
    ]


# ===========================================================================
# #237 Follow-up polish tests
# ===========================================================================


def test_v170_furnace_int_chip_ids_and_to_ascii_edge_cases() -> None:
    # 1. FurnaceSong accepts int FUR_CHIP_* IDs in chips=
    f_nes = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8)
    assert f_nes.n_channels == 5 and f_nes.chips[0].chip_id == 0x06
    f_gen = FurnaceSong(chips=[FUR_CHIP_YM2612, FUR_CHIP_SN76489], n_rows=8)
    assert f_gen.n_channels == 10
    with pytest.raises(ValueError, match="Unknown Furnace chip_id"):
        FurnaceSong(chips=[0xFE])
    with pytest.raises(TypeError, match="FurnaceChip or int"):
        FurnaceSong(chips=[True])  # type: ignore[list-item]

    # 2. Song.to_ascii() slice bool raises TypeError before step == 0 ValueError
    with pytest.raises(TypeError, match="step"):
        f_nes.to_ascii(rows=slice(0, 4, False))
    with pytest.raises(TypeError, match="start"):
        f_nes.to_ascii(rows=slice(True, 4))

    # 3. rows=[] header renders "Rows: empty" instead of blank
    empty_rows_ascii = f_nes.to_ascii(rows=[])
    assert "| Rows: empty |" in empty_rows_ascii

    # 4. order_only=False, channels=[0] on shared-pool format (AHX/UGE) filters pool tracks to referenced ones
    ahx = AHXSong(n_rows=4, title="PoolFilt")
    ahx.track_pool[1] = Track(4)
    ahx.track_pool[2] = Track(4)
    ahx.track_pool[3] = Track(4)  # unreferenced by ch 0
    ahx.orders.set(0, 0, 1)
    ahx.orders.set(0, 1, 2)
    ahx.set_note(0, 0, 0, "C-4")
    ahx.set_note(0, 0, 1, "E-4")
    out_pool = ahx.to_ascii(order_only=False, channels=0)
    assert "--- Track pool:01" in out_pool
    assert "--- Track pool:02" not in out_pool
    assert "--- Track pool:03" not in out_pool


def test_v170_lsdj_repeated_chain_distinct_step_masks_cow() -> None:
    # Regression #237 item 2: same chain cid=0 on song rows 0 and 1, with steps 0 & 1 -> phrase 5.
    # Transposing orders=[0, 3] on ch 0 must transpose ONLY order 0 (row 0, step 0) and order 3 (row 1, step 1),
    # leaving orders 1 (row 0, step 1) and 2 (row 1, step 0) untouched!
    s = LSDJSong(name="STEPMASK")
    s.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    s.set_song_chain(0, 0, 0)
    s.set_song_chain(1, 0, 0)
    s.set_chain_step(0, 0, 5)
    s.set_chain_step(0, 1, 5)
    s.set_cell(0, 0, 0, note="C-5", instrument=0)
    # All 4 orders initially see C-5 via shared chain 0 -> phrase 5
    assert [s.get_cell(o, 0, 0).note for o in range(4)] == ["C-5", "C-5", "C-5", "C-5"]

    s.transpose(+2, orders=[0, 3], channels=[0])
    assert [s.get_cell(o, 0, 0).note for o in range(4)] == ["D-5", "C-5", "C-5", "D-5"]
    # Song rows 0 and 1 must now reference distinct chain IDs
    assert s._projects[0].song_chains[0][0] != s._projects[0].song_chains[1][0]
    rt = LSDJSong.from_bytes(s.to_bytes())
    assert s.diff(rt) == []


def test_v170_cli_tracks_rows_option(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from pulseroll.cli import main as cli_main

    ftm = FTMSong(n_rows=8, title="CLIRows")
    ftm.set_note(0, 0, 0, "C-4")
    ftm.set_note(0, 3, 0, "E-4")
    ftm.set_note(0, 6, 0, "G-4")
    p = tmp_path / "rows.ftm"
    ftm.save(p)

    assert cli_main(["tracks", "--order", "0", "--channel", "0", "--rows", "2:5", str(p)]) == 0
    out_slice = capsys.readouterr().out
    assert "03 | E-4" in out_slice
    assert "00 | C-4" not in out_slice
    assert "06 | G-4" not in out_slice

    assert cli_main(["tracks", "--order", "0", "--channel", "0", "--rows", "0,6", "--no-headers", str(p)]) == 0
    out_list = capsys.readouterr().out
    assert "00 | C-4" in out_list and "06 | G-4" in out_list and "03 | E-4" not in out_list

    assert cli_main(["tracks", "--rows", "bad:slice:x:y", str(p)]) == 2
    assert "error:" in capsys.readouterr().err


# ===========================================================================
# #90 Song Compactor & Optimizer (compact() / optimize_song() / CompactReport)
# ===========================================================================


def test_optimize_furnace_full_pipeline_and_playback_equivalence() -> None:
    from pulseroll import FUR_CHIP_YM2612

    fur = FurnaceSong(chips=[FUR_CHIP_YM2612], n_rows=8, title="OptFur", compressed=False)
    fur.instruments.append(FurnaceInstrument(name="Unused0"))
    fur.instruments.append(
        FurnaceInstrument(
            name="UsedLead",
            macros=[FurnaceMacro(code=3, data=[1]), FurnaceMacro(code=2, data=[1])],
            sample_map=SampleMapFeature(init_sample=1),
        )
    )
    fur.wavetables.append(FurnaceWavetable(width=8, max_val=15, data=[0] * 8))
    fur.wavetables.append(FurnaceWavetable(width=8, max_val=15, data=[1, 2, 3, 4, 5, 6, 7, 8]))
    fur.samples.append(FurnaceSample(name="UnusedSmp", data=array.array("h", [0] * 8)))
    fur.samples.append(FurnaceSample(name="UsedSmp", data=array.array("h", [1000] * 8)))

    # Order 0 -> jump 0B02 to Order 2 (Order 1 is unreachable!). Order 2 duplicates Order 0's ch0 track!
    fur.orders.append_order([1] * 6)  # order 1 (unreachable)
    fur.orders.append_order([2] * 6)  # order 2 (reachable, identical ch0 to order 0!)
    for ch in range(6):
        fur.subsongs[0].tracks[ch][1] = Track(8)
        fur.subsongs[0].tracks[ch][2] = Track(8)
    fur.set_cell(0, 0, 0, note="C-4", instrument=1, volume=12)
    fur.set_cell(0, 4, 0, volume=12)  # redundant volume cell!
    fur.set_cell(0, 7, 1, effects=[Effect("0B", 2)])  # jump to order 2
    fur.set_cell(1, 0, 0, note="G-5", instrument=0)  # unreachable order 1
    fur.set_cell(2, 0, 0, note="C-4", instrument=1, volume=12)
    fur.set_cell(2, 4, 0, volume=12)
    fur.set_cell(2, 7, 1, effects=[Effect("0B", 0)])

    orig_dur = fur.get_duration()
    orig_notes = _note_sig(fur)

    opt, report = optimize_song(fur, strip_redundant_cells=True)
    assert isinstance(report, CompactReport)
    assert report.orders_removed == 1
    assert report.tracks_deduplicated >= 1
    assert report.instruments_removed == 1
    assert report.wavetables_removed == 1
    assert report.samples_removed == 1
    assert report.redundant_cells_cleaned >= 2
    assert report.bytes_saved > 0
    assert 0.0 < report.compression_ratio < 1.0
    assert "CompactReport (FUR)" in report.format_text()
    assert report.to_dict()["bytes_saved"] == report.bytes_saved

    # Original song was NOT mutated (in_place=False default)
    assert fur.n_orders == 3 and len(fur.instruments) == 2

    # Playback equivalence & round-trip validity
    assert math.isclose(opt.get_duration(), orig_dur, rel_tol=1e-9)
    assert _note_sig(opt) == orig_notes
    rt = load_song_from_bytes(opt.to_bytes())
    assert opt.diff(rt) == []


def test_optimize_ftm_prunes_orders_tracks_instruments_sequences_and_dpcm() -> None:
    ftm = FTMSong(n_rows=8, title="OptFTM")
    ftm.sequences.append(FTMSequence(chip="2a03", seq_type=SEQ_VOLUME, index=0, data=[15, 10, 5]))
    ftm.sequences.append(FTMSequence(chip="2a03", seq_type=SEQ_VOLUME, index=1, data=[12]))
    ftm.samples.append(FTMDPCMSample(index=0, name="Unused", raw_payload=b"\xaa" * 17))
    ftm.samples.append(FTMDPCMSample(index=1, name="Kick", raw_payload=b"\x55" * 17))
    ftm.instruments.append(FTMInstrument(index=0, name="Unused", sequences=[(True, 1)] + [(False, 0)] * 4))
    ftm.instruments.append(
        FTMInstrument(
            index=1,
            name="Used",
            sequences=[(True, 0)] + [(False, 0)] * 4,
            dpcm_keymap={36: (2, 0x0F, 0)},  # 1-based sample 2 -> index 1
        )
    )
    ftm.orders.append_order([1, 1, 1, 1, 1])  # identical ch0 track to order 0
    ftm.orders.append_order([2, 2, 2, 2, 2])  # unreachable after B00 on order 1
    for ch in range(5):
        ftm.subsongs[0].tracks[ch][1] = Track(8)
        ftm.subsongs[0].tracks[ch][2] = Track(8)
    ftm.set_cell(0, 0, 0, note="C-4", instrument=1)
    ftm.set_cell(1, 0, 0, note="C-4", instrument=1)
    ftm.set_cell(1, 7, 1, effects=[Effect("B", 0)])
    ftm.set_cell(2, 0, 0, note="F-5", instrument=0)

    orig_dur = ftm.get_duration()
    orig_notes = _note_sig(ftm)

    rep = ftm.compact()
    assert rep.orders_removed == 1
    assert rep.tracks_deduplicated >= 1
    assert rep.instruments_removed == 1
    assert rep.samples_removed == 1
    assert len(ftm.sequences) == 1 and ftm.sequences[0].index == 0
    assert len(ftm.samples) == 1
    assert ftm.instruments[0].dpcm_keymap[36][0] == 1  # remapped 2 -> 1
    assert math.isclose(ftm.get_duration(), orig_dur, rel_tol=1e-9)
    assert _note_sig(ftm) == orig_notes
    rt = load_song_from_bytes(ftm.to_bytes())
    assert ftm.diff(rt) == []


def test_optimize_all_remaining_11_formats_playback_equivalent() -> None:
    # 1. AHX
    ahx = AHXSong(n_rows=8, title="OptAHX")
    ahx.instruments.extend([AHXInstrument(name="Unused"), AHXInstrument(name="Lead")])
    ahx.track_pool[1] = Track(8)
    ahx.track_pool[2] = Track(8)  # duplicate of track 1
    ahx.track_pool[3] = Track(8)  # empty -> deduplicates to track 0!
    ahx.orders.set(0, 0, 1)
    ahx.orders.append_order([2, 3, 0, 0])
    ahx.set_cell(0, 0, 0, note="C-3", instrument=1)
    ahx.set_cell(1, 0, 0, note="C-3", instrument=1)
    dur, notes = ahx.get_duration(), _note_sig(ahx)
    rep = ahx.compact()
    assert rep.tracks_deduplicated >= 2 and rep.instruments_removed == 1
    assert math.isclose(ahx.get_duration(), dur, rel_tol=1e-9) and _note_sig(ahx) == notes
    assert ahx.diff(load_song_from_bytes(ahx.to_bytes())) == []

    # 2. HVL
    hvl = HVLSong(n_channels=4, n_rows=8, title="OptHVL")
    hvl.instruments.extend([AHXInstrument(name="Unused"), AHXInstrument(name="Lead")])
    hvl.track_pool[1] = Track(8)
    hvl.track_pool[2] = Track(8)
    hvl.orders.set(0, 0, 1)
    hvl.orders.append_order([2, 0, 0, 0])
    hvl.set_cell(0, 0, 0, note="D-3", instrument=1)
    hvl.set_cell(1, 0, 0, note="D-3", instrument=1)
    dur, notes = hvl.get_duration(), _note_sig(hvl)
    rep = hvl.compact()
    assert rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1
    assert math.isclose(hvl.get_duration(), dur, rel_tol=1e-9) and _note_sig(hvl) == notes
    assert hvl.diff(load_song_from_bytes(hvl.to_bytes())) == []

    # 3. DMF
    dmf = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8, title="OptDMF", compressed=False)
    dmf.wavetables.extend([DMFWavetable(data=[0] * 16), DMFWavetable(data=[1] * 16)])
    dmf.instruments.append(DMFInstrument(name="Unused"))
    dmf.instruments.append(DMFInstrument(name="Used", wave_macro=DMFMacro(values=[1])))
    dmf.orders.append_order([1, 1, 1, 1, 1])
    for ch in range(5):
        dmf.subsongs[0].tracks[ch][1] = Track(8)
    dmf.set_cell(0, 0, 0, note="C-4", instrument=1)
    dmf.set_cell(1, 0, 0, note="C-4", instrument=1)
    dur, notes = dmf.get_duration(), _note_sig(dmf)
    rep = dmf.compact()
    assert rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1 and rep.wavetables_removed == 1
    assert math.isclose(dmf.get_duration(), dur, rel_tol=1e-9) and _note_sig(dmf) == notes
    assert dmf.diff(load_song_from_bytes(dmf.to_bytes())) == []

    # 4. VT2 (with duplicate whole-pattern + TurboSound second_chip)
    vt2 = VT2Song(n_rows=8, title="OptVT2")
    vt2.instruments[0] = VT2Sample(index=1, lines=[VT2SampleLine(tone=True, volume=15)])
    vt2.instruments[2] = VT2Sample(index=3, lines=[VT2SampleLine(tone=True, volume=12)])
    vt2.orders.append_order([1, 1, 1])
    for ch in range(3):
        vt2.subsongs[0].tracks[ch][1] = Track(8)
    vt2.set_cell(0, 0, 0, note="C-4", instrument=2)
    vt2.set_cell(1, 0, 0, note="C-4", instrument=2)
    chip2 = VT2Song(n_rows=8, title="Chip2")
    chip2.orders.append_order([1, 1, 1])
    for ch in range(3):
        chip2.subsongs[0].tracks[ch][1] = Track(8)
    chip2.set_cell(0, 0, 0, note="E-4", instrument=0)
    chip2.set_cell(1, 0, 0, note="E-4", instrument=0)
    vt2.second_chip = chip2
    dur, notes = vt2.get_duration(), _note_sig(vt2)
    rep = vt2.compact()
    assert rep.tracks_deduplicated >= 2
    assert math.isclose(vt2.get_duration(), dur, rel_tol=1e-9) and _note_sig(vt2) == notes

    # 5. GoatTracker
    gt = GoatTrackerSong(n_rows=8)
    gt.instruments.extend([GoatInstrument(name="Unused"), GoatInstrument(name="Lead")])
    gt.subsongs[0].tracks[0][1] = Track(8)
    gt.order_lists[0][0].steps[0].pattern = 0
    gt.order_lists[0][0].steps.append(gt.order_lists[0][0].steps[0].__class__(pattern=1))
    gt.sync_orders_from_order_lists()
    gt.set_cell(0, 0, 0, note="C-4", instrument=1)
    gt.set_cell(1, 0, 0, note="C-4", instrument=1)
    dur, notes = gt.get_duration(), _note_sig(gt)
    rep = gt.compact()
    assert rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1
    assert math.isclose(gt.get_duration(), dur, rel_tol=1e-9) and _note_sig(gt) == notes
    assert gt.diff(load_song_from_bytes(gt.to_bytes())) == []

    # 6. BambooTracker
    btm = BambooTrackerSong(n_rows=8, title="OptBTM")
    btm.instruments.extend([BTMInstrument(index=0, name="Unused"), BTMInstrument(index=1, name="Used")])
    btm.orders.append_order([1] * btm.n_channels)
    for ch in range(btm.n_channels):
        btm.subsongs[0].tracks[ch][1] = Track(8)
    btm.set_cell(0, 0, 0, note="C-4", instrument=1)
    btm.set_cell(1, 0, 0, note="C-4", instrument=1)
    dur, notes = btm.get_duration(), _note_sig(btm)
    rep = btm.compact()
    assert rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1
    assert math.isclose(btm.get_duration(), dur, rel_tol=1e-9) and _note_sig(btm) == notes
    assert btm.diff(load_song_from_bytes(btm.to_bytes())) == []

    # 7. RAD (with order_jumps + unreachable order + duplicate whole pattern)
    rad = RADSong()
    rad.instruments.extend([RADInstrument(index=1, name="Unused"), RADInstrument(index=2, name="Used")])
    for ch in range(9):
        rad.subsongs[0].tracks[ch][1] = Track(64)
        rad.subsongs[0].tracks[ch][2] = Track(64)
    rad.append_order_pattern(1)  # duplicate of pattern 0
    rad.append_order_jump(0)     # order 2 jumps back to 0
    rad.append_order_pattern(2)  # order 3 is unreachable!
    rad.set_cell(0, 0, 0, note="C-4", instrument=1)
    rad.set_cell(1, 0, 0, note="C-4", instrument=1)
    rad.set_cell(3, 0, 0, note="G-5", instrument=0)
    dur, notes = rad.get_duration(), _note_sig(rad)
    rep = rad.compact()
    assert rep.orders_removed == 1 and rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1
    assert math.isclose(rad.get_duration(), dur, rel_tol=1e-9) and _note_sig(rad) == notes
    assert rad.diff(load_song_from_bytes(rad.to_bytes())) == []

    # 8. A2M (slots 0..8 are pinned for initial voice_table; slot 9 is unused and pruned)
    a2m = A2MSong(n_channels=9, n_rows=64, title="OptA2M")
    a2m.instruments.extend(
        [A2MInstrument(name=f"Voice{i}") for i in range(9)]
        + [A2MInstrument(name="UnusedExtra"), A2MInstrument(name="Used")]
    )
    for ch in range(9):
        a2m.subsongs[0].tracks[ch][1] = Track(64)
    a2m.append_order_pattern(1)
    a2m.set_cell(0, 0, 0, note="C-5", instrument=10)
    a2m.set_cell(1, 0, 0, note="C-5", instrument=10)
    dur, notes = a2m.get_duration(), _note_sig(a2m)
    rep = a2m.compact()
    assert rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1
    assert math.isclose(a2m.get_duration(), dur, rel_tol=1e-9) and _note_sig(a2m) == notes
    assert a2m.diff(load_song_from_bytes(a2m.to_bytes())) == []

    # 9. LSDJ (duplicate phrases + duplicate chains + unused instruments)
    lsdj = LSDJSong(name="OPTLSDJ")
    lsdj.instruments[1] = LSDJInstrument(name="Unused", allocated=True)
    lsdj.instruments[2] = LSDJInstrument(name="Used", allocated=True)
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_song_chain(1, 0, 1)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_chain_step(1, 0, 1)
    lsdj.set_cell(0, 0, 0, note="C-5", instrument=2)
    lsdj.set_cell(1, 0, 0, note="C-5", instrument=2)
    dur, notes = lsdj.get_duration(), _note_sig(lsdj)
    rep = lsdj.compact()
    assert rep.tracks_deduplicated >= 2  # phrase 1 == phrase 0, then chain 1 == chain 0!
    assert math.isclose(lsdj.get_duration(), dur, rel_tol=1e-9) and _note_sig(lsdj) == notes
    assert lsdj.diff(load_song_from_bytes(lsdj.to_bytes())) == []

    # 10. UGE (duplicate patterns + unreachable order via 1-based B01)
    uge = UGESong(title="OptUGE")
    uge.track_pool[4] = Track(64)
    uge.track_pool[5] = Track(64)
    uge.track_pool[6] = Track(64)
    uge.orders.append_order([4, 6, 2, 3])
    uge.orders.append_order([5, 1, 2, 3])  # unreachable after B01 on order 1
    uge.set_cell(0, 0, 0, note="C-5", instrument=0)
    uge.set_cell(1, 0, 0, note="C-5", instrument=0)
    uge.set_cell(1, 63, 1, effects=[Effect("B", 1)])  # 1-based jump to order 0
    uge.set_cell(2, 0, 0, note="G-5", instrument=1)
    dur, notes = uge.get_duration(), _note_sig(uge)
    rep = uge.compact()
    assert rep.orders_removed == 1 and rep.tracks_deduplicated >= 1
    assert math.isclose(uge.get_duration(), dur, rel_tol=1e-9) and _note_sig(uge) == notes
    assert uge.diff(load_song_from_bytes(uge.to_bytes())) == []

    # 11. Arkos (trailing position beyond end_position + duplicate track + unused instrument)
    aks = ArkosSong(n_rows=8, title="OptAKS")
    aks.instruments.append(ArkosInstrument(name="Unused", cells=[ArkosInstrumentCell(volume=15)]))
    aks.instruments.append(ArkosInstrument(name="Used", cells=[ArkosInstrumentCell(volume=15)]))
    aks.insert_order(1)  # position 1 (active)
    aks.insert_order(2)  # position 2 (will mark beyond end_position)
    aks.set_cell(0, 0, 0, note="C-5", instrument=2)
    aks.set_cell(1, 0, 0, note="C-5", instrument=2)
    aks.set_cell(2, 0, 0, note="G-5", instrument=1)
    aks.subsongs[0].end_position = 1  # type: ignore[attr-defined]
    dur, notes = aks.get_duration(), _note_sig(aks)
    rep = aks.compact()
    assert rep.orders_removed == 1 and rep.tracks_deduplicated >= 1 and rep.instruments_removed == 1
    assert math.isclose(aks.get_duration(), dur, rel_tol=1e-9) and _note_sig(aks) == notes
    assert aks.diff(load_song_from_bytes(aks.to_bytes())) == []


# ===========================================================================
# #94 Sync-Safe Stem Splitting (split_stems())
# ===========================================================================


def test_split_stems_sync_safe_relocates_tempo_and_breaks_from_muted_channels() -> None:
    # Speed change (F03), pattern break (D02), and order jump (B00) ALL live on ch 3 (Noise)!
    # When we split ch 0 (Pulse 1) alone, its stem MUST have the EXACT same duration and timestamps!
    ftm = FTMSong(n_rows=16, title="SyncStemFTM")
    ftm.instruments.append(FTMInstrument(index=0, name="Pulse"))
    ftm.instruments.append(FTMInstrument(index=1, name="Tri"))
    ftm.orders.append_order([0, 1, 1, 1, 1])  # Notice ch 0 REUSES track 0 across order 0 & order 1!
    for ch in range(1, 5):
        ftm.subsongs[0].tracks[ch][1] = Track(16)

    ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    ftm.set_cell(0, 4, 0, note="E-4", instrument=0)
    ftm.set_cell(0, 2, 2, note="C-3", instrument=1)
    ftm.set_cell(1, 4, 2, note="G-3", instrument=1)
    # Put timing/flow commands exclusively on ch 3 (muted for ch0 & ch2 stems!)
    ftm.set_cell(0, 4, 3, effects=[Effect("F", 3)])  # speed doubles at row 4 of order 0
    ftm.set_cell(0, 8, 3, effects=[Effect("D", 2)])  # break to row 2 of order 1!
    ftm.set_cell(1, 10, 3, effects=[Effect("B", 0)])  # loop back to order 0 at row 10!

    src_dur = ftm.get_duration()
    src_events = list(ftm.iter_note_events(max_loops=1))

    stems = split_stems(ftm, groups={"pulse1": [0], "tri": [2]})
    assert set(stems) == {"pulse1", "tri"}

    for name, keep_ch in (("pulse1", 0), ("tri", 2)):
        st = stems[name]
        # Exact sample-accurate duration parity!
        assert math.isclose(st.get_duration(), src_dur, rel_tol=1e-9)
        stem_evs = list(st.iter_note_events(max_loops=1))
        expected_evs = [ev for ev in src_events if ev.channel == keep_ch]
        assert len(stem_evs) == len(expected_evs) and len(stem_evs) > 0
        for a, b in zip(stem_evs, expected_evs):
            assert a.channel == b.channel
            assert a.note == b.note
            assert math.isclose(a.start_seconds, b.start_seconds, abs_tol=1e-9)
            assert math.isclose(a.end_seconds, b.end_seconds, abs_tol=1e-9)
        # Round-trip save cleanly!
        rt = load_song_from_bytes(st.to_bytes())
        assert st.diff(rt) == []


def test_split_stems_by_chip_multichip_furnace_and_shared_pool_formats() -> None:
    # 1. Multi-chip Furnace (YM2612 + SN76489) with by="chip"
    fur = FurnaceSong(chips=[FUR_CHIP_YM2612, FUR_CHIP_SN76489], n_rows=8, title="GenChips")
    fur.set_note(0, 0, 0, "C-4")  # YM2612 ch 0
    fur.set_note(0, 2, 6, "E-3")  # SN76489 ch 6
    fur.set_cell(0, 4, 9, effects=[Effect("0F", 3)])  # speed change on SN76489 noise ch 9
    src_dur = fur.get_duration()
    chip_stems = fur.split_stems(by="chip")
    assert len(chip_stems) == 2
    for st in chip_stems.values():
        assert math.isclose(st.get_duration(), src_dur, rel_tol=1e-9)
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []

    # 2. Shared-pool UGE: ch 0 and ch 1 share track 0; speed F03 on ch 1!
    uge = UGESong(title="StemUGE")
    uge.orders.set(0, 0, 0)
    uge.orders.set(0, 1, 0)  # shared pattern!
    uge.set_cell(0, 0, 0, note="C-5", instrument=0)
    uge.set_cell(0, 4, 0, effects=[Effect("F", 3)])
    uge_dur = uge.get_duration()
    uge_ch0_evs = _note_sig(uge)
    uge_ch0_only = [e for e in uge_ch0_evs if e[0] == 0]
    uge_stems = split_stems(uge, groups={"duty1": [0], "duty2": [1]})
    assert math.isclose(uge_stems["duty1"].get_duration(), uge_dur, rel_tol=1e-9)
    assert math.isclose(uge_stems["duty2"].get_duration(), uge_dur, rel_tol=1e-9)
    assert _note_sig(uge_stems["duty1"]) == uge_ch0_only
    assert all(ev.channel == 1 for ev in uge_stems["duty2"].iter_note_events(max_loops=1))

    # 3. LSDJ: ch 0 and ch 1 share chain 0 -> phrase 0, plus global tempo T180 on ch 1!
    lsdj = LSDJSong(name="STEMLSDJ")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_song_chain(0, 1, 1)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_chain_step(1, 0, 1)
    lsdj.set_cell(0, 0, 0, note="C-5", instrument=0)
    lsdj.set_cell(0, 4, 1, note="E-5", instrument=0, effects=[Effect("T", 180)])
    lsdj_dur = lsdj.get_duration()
    lsdj_stems = split_stems(lsdj, groups=[[0], [1]])
    assert set(lsdj_stems) == {"group_0", "group_1"}
    assert math.isclose(lsdj_stems["group_0"].get_duration(), lsdj_dur, rel_tol=1e-9)
    assert all(ev.channel == 0 for ev in lsdj_stems["group_0"].iter_note_events(max_loops=1))
    assert all(ev.channel == 1 for ev in lsdj_stems["group_1"].iter_note_events(max_loops=1))

    # 4. VT2 TurboSound 6-ch by="chip"
    vt2 = VT2Song(n_rows=8, title="TS1")
    vt2.set_cell(0, 0, 0, note="C-4", instrument=0)
    vt2.set_cell(0, 4, 2, effects=[Effect("B0", 3)])
    vt2_b = VT2Song(n_rows=8, title="TS2")
    vt2_b.set_cell(0, 0, 0, note="G-4", instrument=0)
    vt2.second_chip = vt2_b
    ts_stems = split_stems(vt2, by="chip")
    assert set(ts_stems) == {"AY1", "AY2"}
    assert math.isclose(ts_stems["AY1"].get_duration(), vt2.get_duration(), rel_tol=1e-9)

    # 5. GoatTracker + Arkos + RAD + A2M stems
    gt = GoatTrackerSong(n_rows=8)
    gt.set_cell(0, 0, 0, note="C-4", instrument=0)
    gt.set_cell(0, 4, 1, note="E-4", instrument=0, effects=[Effect("F", 4)])
    gt_stems = split_stems(gt, groups={"ch0": [0]})
    assert math.isclose(gt_stems["ch0"].get_duration(), gt.get_duration(), rel_tol=1e-9)
    assert all(ev.channel == 0 for ev in gt_stems["ch0"].iter_note_events(max_loops=1))

    aks = ArkosSong(n_rows=8, psgs=[ArkosPSGConfig.cpc(), ArkosPSGConfig.cpc()])
    aks.instruments.append(ArkosInstrument(name="L", cells=[ArkosInstrumentCell(volume=15)]))
    aks.set_cell(0, 0, 0, note="C-5", instrument=1)
    aks.set_cell(0, 0, 3, note="G-5", instrument=1)
    aks_stems = split_stems(aks, by="chip")
    assert len(aks_stems) == 2
    assert math.isclose(next(iter(aks_stems.values())).get_duration(), aks.get_duration(), rel_tol=1e-9)

    # Validation errors
    with pytest.raises(ValueError, match="by"):
        split_stems(ftm := FTMSong(n_rows=4), by="invalid")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="empty"):
        split_stems(ftm, groups={})
    with pytest.raises(ValueError, match="at least one channel"):
        split_stems(ftm, groups={"empty": []})


# ===========================================================================
# #94 Seamless Song Concatenation (concatenate_songs())
# ===========================================================================


def test_concatenate_ftm_neutralizes_loop_remaps_instruments_and_preserves_tempo() -> None:
    a = FTMSong(n_rows=8, title="PartA", speed=6, tempo=150)
    a.instruments.append(FTMInstrument(index=0, name="LeadA"))
    a.set_cell(0, 0, 0, note="C-4", instrument=0)
    a.set_cell(0, 7, 1, effects=[Effect("B", 0)])  # loops back to order 0 -> must be neutralized!

    b = FTMSong(n_rows=8, title="PartB", speed=3, tempo=120)
    b.instruments.append(FTMInstrument(index=0, name="LeadB"))
    b.set_cell(0, 0, 0, note="G-4", instrument=0)
    b.set_cell(0, 7, 1, effects=[Effect("B", 0)])  # final loop -> must be offset to order 1!

    dur_a = a.get_duration()
    dur_b = b.get_duration()

    joined = concatenate_songs([a, b], title="MedleyAB")
    assert joined.title == "MedleyAB"
    assert joined.n_orders == 2
    assert len(joined.instruments) == 2
    # Order 1 uses remapped instrument 1 (LeadB)
    assert joined.get_cell(1, 0, 0).note == "G-4"
    assert joined.get_cell(1, 0, 0).instrument == 1
    # Final duration equals dur_a + dur_b because intermediate loop neutralized and PartB speed/tempo restored!
    assert math.isclose(joined.get_duration(), dur_a + dur_b, rel_tol=1e-4)
    # Round-trips cleanly
    rt = load_song_from_bytes(joined.to_bytes())
    assert joined.diff(rt) == []


def test_concatenate_multi_formats_gap_orders_and_error_handling() -> None:
    # 1. Furnace with gap_orders=1 and wavetable/sample remapping
    f1 = FurnaceSong(n_rows=8, speeds=(6,), compressed=False)
    f1.instruments.append(FurnaceInstrument(name="I1"))
    f1.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[1, 2, 3, 4]))
    f1.set_cell(0, 0, 0, note="C-4", instrument=0)
    f1.set_cell(0, 7, 1, effects=[Effect("FF", 0)])  # halt in section 0 -> neutralized!

    f2 = FurnaceSong(n_rows=8, speeds=(4,), compressed=False)
    f2.instruments.append(FurnaceInstrument(name="I2", macros=[FurnaceMacro(code=3, data=[0])]))
    f2.wavetables.append(FurnaceWavetable(width=4, max_val=15, data=[8, 7, 6, 5]))
    f2.set_cell(0, 0, 0, note="E-4", instrument=0)

    fj = concatenate_songs([f1, f2], gap_orders=1)
    assert fj.n_orders == 3  # section 0 + 1 gap + section 1
    assert len(fj.wavetables) == 2
    assert fj.instruments[1].macros[0].data == [1]  # remapped wave 0 -> 1!
    assert fj.get_cell(2, 0, 0).note == "E-4" and fj.get_cell(2, 0, 0).instrument == 1
    assert fj.diff(load_song_from_bytes(fj.to_bytes())) == []

    # 2. RAD with trailing order_jump neutralized
    r1 = RADSong(speed=6)
    r1.instruments.append(RADInstrument(index=1, name="R1"))
    r1.set_cell(0, 0, 0, note="C-4", instrument=0)
    r1.append_order_jump(0)
    r2 = RADSong(speed=4)
    r2.instruments.append(RADInstrument(index=1, name="R2"))
    r2.set_cell(0, 0, 0, note="G-4", instrument=0)
    rj = concatenate_songs([r1, r2])
    assert rj.n_orders == 2 and rj.get_cell(1, 0, 0).note == "G-4"
    assert rj.diff(load_song_from_bytes(rj.to_bytes())) == []

    # 3. Arkos with different initial speeds preserved via speed_tracks
    k1 = ArkosSong(n_rows=8, initial_speed=6)
    k1.instruments.append(ArkosInstrument(name="K1", cells=[ArkosInstrumentCell(volume=15)]))
    k1.set_cell(0, 0, 0, note="C-5", instrument=1)
    k2 = ArkosSong(n_rows=8, initial_speed=3)
    k2.instruments.append(ArkosInstrument(name="K2", cells=[ArkosInstrumentCell(volume=15)]))
    k2.set_cell(0, 0, 0, note="G-5", instrument=1)
    kj = concatenate_songs([k1, k2])
    assert math.isclose(kj.get_duration(), k1.get_duration() + k2.get_duration(), rel_tol=1e-4)
    assert kj.diff(load_song_from_bytes(kj.to_bytes())) == []

    # 4. LSDJ with different tempos
    l1 = LSDJSong(name="L1", tempo=120)
    l1.instruments[0] = LSDJInstrument(name="P1", allocated=True)
    l1.set_song_chain(0, 0, 0)
    l1.set_chain_step(0, 0, 0)
    l1.set_cell(0, 0, 0, note="C-5", instrument=0)
    l2 = LSDJSong(name="L2", tempo=160)
    l2.instruments[0] = LSDJInstrument(name="P2", allocated=True)
    l2.set_song_chain(0, 0, 0)
    l2.set_chain_step(0, 0, 0)
    l2.set_cell(0, 0, 0, note="E-5", instrument=0)
    lj = concatenate_songs([l1, l2])
    assert lj.get_cell(1, 0, 0).note == "E-5"
    assert lj.diff(load_song_from_bytes(lj.to_bytes())) == []

    # 5. GoatTracker + UGE + VT2 + AHX + DMF + BTM + A2M
    u1, u2 = UGESong(title="U1", ticks_per_row=6), UGESong(title="U2", ticks_per_row=3)
    u1.set_cell(0, 0, 0, note="C-5", instrument=0)
    u2.set_cell(0, 0, 0, note="G-5", instrument=0)
    uj = concatenate_songs([u1, u2])
    assert uj.n_orders == 2 and uj.get_cell(1, 0, 0).instrument == 1
    assert uj.diff(load_song_from_bytes(uj.to_bytes())) == []

    v1, v2 = VT2Song(n_rows=8, speed=6), VT2Song(n_rows=8, speed=3)
    v1.set_cell(0, 0, 0, note="C-4", instrument=0)
    v2.set_cell(0, 0, 0, note="E-4", instrument=0)
    vj = concatenate_songs([v1, v2])
    assert vj.n_orders == 2 and math.isclose(vj.get_duration(), v1.get_duration() + v2.get_duration(), rel_tol=1e-4)

    g1, g2 = GoatTrackerSong(n_rows=8), GoatTrackerSong(n_rows=8)
    g1.instruments.append(GoatInstrument(name="G1"))
    g2.instruments.append(GoatInstrument(name="G2"))
    g1.set_cell(0, 0, 0, note="C-4", instrument=0)
    g2.set_cell(0, 0, 0, note="E-4", instrument=0)
    gj = concatenate_songs([g1, g2])
    assert len(gj.instruments) == 2 and gj.diff(load_song_from_bytes(gj.to_bytes())) == []

    # 6. Error handling: empty list, format mismatch, chip/expansion mismatch, n_rows mismatch, slot overflow
    with pytest.raises(ValueError, match="at least one"):
        concatenate_songs([])
    with pytest.raises(TypeError, match="same format"):
        concatenate_songs([f1, FTMSong()])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="chip configuration mismatch"):
        concatenate_songs([FurnaceSong(chips=[FUR_CHIP_NES]), FurnaceSong(chips=[FUR_CHIP_YM2612])])
    with pytest.raises(ValueError, match="chip configuration mismatch"):
        concatenate_songs([FurnaceSong(chips=[FUR_CHIP_NES]), FurnaceSong(chips=[0xF1])])  # 5E01 is also 5-ch!
    with pytest.raises(ValueError, match="system_id mismatch"):
        concatenate_songs([DMFSong(system_id=DMF_SYSTEM_NES), DMFSong(system_id=DMF_SYSTEM_GENESIS)])
    with pytest.raises(ValueError, match="expansion/channel mismatch"):
        concatenate_songs([FTMSong(expansion=0), FTMSong(expansion=EXP_VRC6)])
    with pytest.raises(ValueError, match="pattern length"):
        concatenate_songs([FTMSong(n_rows=8), FTMSong(n_rows=16)])

    # Slot overflow detection: UGE duty bank has 15 slots max -> 10 used + 6 used = 16 > 15 -> ValueError!
    uo1, uo2 = UGESong(), UGESong()
    for i in range(10):
        uo1.set_cell(0, i, 0, note="C-5", instrument=i)
    for i in range(6):
        uo2.set_cell(0, i, 0, note="D-5", instrument=i)
    with pytest.raises(ValueError, match="duty instrument bank limit"):
        concatenate_songs([uo1, uo2])


def test_v170_remaining_formats_stems_concat_single_song_and_compact_idempotency() -> None:
    # 1. AHX/HVL split_stems (active ch uses immutable track 0 while muted ch holds F03!) + concat round-trip
    ahx1 = AHXSong(n_rows=8, title="A1")
    ahx1.instruments.append(AHXInstrument(name="I1"))
    ahx1.track_pool[1] = Track(8)
    ahx1.orders.set(0, 1, 1)  # ch 0 stays on immutable track 0, ch 1 has F03!
    ahx1.set_cell(0, 0, 1, note="C-3", instrument=0, effects=[Effect("F", 3)])
    ahx_stems = split_stems(ahx1, by="channel")
    assert len(ahx_stems) == 4
    for st in ahx_stems.values():
        assert math.isclose(st.get_duration(), ahx1.get_duration(), rel_tol=1e-9)
        assert st.diff(load_song_from_bytes(st.to_bytes())) == []

    ahx2 = AHXSong(n_rows=8, title="A2")
    ahx2.instruments.append(AHXInstrument(name="I2"))
    ahx2.track_pool[1] = Track(8)
    ahx2.orders.set(0, 0, 1)
    ahx2.set_cell(0, 0, 0, note="G-3", instrument=0)
    ahx_j = concatenate_songs([ahx1, ahx2])
    assert ahx_j.n_orders == 2 and ahx_j.diff(load_song_from_bytes(ahx_j.to_bytes())) == []

    hvl1, hvl2 = HVLSong(n_channels=4, n_rows=8), HVLSong(n_channels=4, n_rows=8)
    hvl1.track_pool[1] = Track(8)
    hvl2.track_pool[1] = Track(8)
    hvl1.orders.set(0, 0, 1)
    hvl2.orders.set(0, 0, 1)
    hvl1.set_note(0, 0, 0, "C-3")
    hvl2.set_note(0, 0, 0, "E-3")
    hvl_j = concatenate_songs([hvl1, hvl2])
    assert hvl_j.n_orders == 2 and hvl_j.diff(load_song_from_bytes(hvl_j.to_bytes())) == []

    # 2. DMF, BambooTracker, A2M concatenation round-trips
    d1 = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8, compressed=False)
    d2 = DMFSong(system_id=DMF_SYSTEM_NES, n_rows=8, compressed=False)
    d1.set_note(0, 0, 0, "C-4")
    d2.set_note(0, 0, 0, "G-4")
    dj = concatenate_songs([d1, d2])
    assert dj.n_orders == 2 and dj.diff(load_song_from_bytes(dj.to_bytes())) == []

    b1, b2 = BambooTrackerSong(n_rows=8, speed=6), BambooTrackerSong(n_rows=8, speed=4)
    b1.set_note(0, 0, 0, "C-4")
    b2.set_note(0, 0, 0, "E-4")
    bj = concatenate_songs([b1, b2])
    assert bj.n_orders == 2 and bj.diff(load_song_from_bytes(bj.to_bytes())) == []

    m1, m2 = A2MSong(n_channels=9, n_rows=64, speed=6), A2MSong(n_channels=9, n_rows=64, speed=3)
    m1.set_note(0, 0, 0, "C-5")
    m2.set_note(0, 0, 0, "G-5")
    mj = concatenate_songs([m1, m2])
    assert mj.n_orders == 2 and mj.diff(load_song_from_bytes(mj.to_bytes())) == []

    # 3. Single-song concatenate_songs returns a detached copy
    single = concatenate_songs([d1], title="Solo", author="Me")
    assert single is not d1 and single.title == "Solo" and single.author == "Me" and d1.title != "Solo"

    # 4. compact() is idempotent on an already-compacted song
    rep1 = dj.compact()
    rep2 = dj.compact()
    assert rep1.bytes_after == rep2.bytes_before == rep2.bytes_after
    assert rep2.orders_removed == 0 and rep2.tracks_deduplicated == 0 and rep2.tracks_removed == 0
    assert rep2.instruments_removed == 0 and rep2.bytes_saved == 0
