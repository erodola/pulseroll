"""Regression tests for v1.7.3 issues (#252, #253, #254, #255)."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

import pulseroll
from pulseroll import (
    BTM_INST_FM,
    FUR_CHIP_NES,
    FUR_INST_FM,
    FUR_INST_GB,
    FUR_INST_NES,
    FUR_INST_STD,
    FUR_MACRO_ARP,
    FUR_MACRO_DUTY,
    FUR_MACRO_PITCH,
    FUR_MACRO_VOL,
    PROP_ADPCM_SAMPLE,
    PROP_FM_ENVELOPE,
    PROP_SSG_WAVEFORM,
    ArkosInstrument,
    ArkosInstrumentCell,
    ArkosPSGConfig,
    ArkosSampleData,
    ArkosSong,
    ArkosSpecialTrack,
    BambooTrackerSong,
    BTMADPCMSample,
    BTMFMEnvelope,
    BTMFMOperator,
    BTMInstrument,
    C64Feature,
    Effect,
    FMFeature,
    FMOperator,
    FTMDPCMSample,
    FTMInstrument,
    FTMSequence,
    FTMSong,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSong,
    GBFeature,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    LSDJSong,
    NESFeature,
    SampleMapFeature,
    Track,
    UGEInstrument,
    UGESong,
    VT2SampleLine,
    VT2Song,
    concatenate_songs,
    lint_song,
    load_song_from_bytes,
    optimize_song,
)
from pulseroll.cli import main as cli_main


def _parse_smf_tracks(raw: bytes) -> list[tuple[str, list[tuple[int, int, int, int]]]]:
    """Minimal pure-Python SMF parser returning [(track_name, [(tick, status_hi, ch, note), ...])]."""
    assert raw[:4] == b"MThd"
    pos = 8 + struct.unpack(">I", raw[4:8])[0]
    tracks: list[tuple[str, list[tuple[int, int, int, int]]]] = []
    while pos < len(raw):
        assert raw[pos : pos + 4] == b"MTrk"
        tlen = struct.unpack(">I", raw[pos + 4 : pos + 8])[0]
        end = pos + 8 + tlen
        p = pos + 8
        tick = 0
        running = 0
        name = ""
        events: list[tuple[int, int, int, int]] = []
        while p < end:
            delta = 0
            while True:
                b = raw[p]
                p += 1
                delta = (delta << 7) | (b & 0x7F)
                if not (b & 0x80):
                    break
            tick += delta
            st = raw[p]
            if st & 0x80:
                p += 1
                if st < 0xF0:
                    running = st
            else:
                st = running
            if st == 0xFF:
                mtype = raw[p]
                p += 1
                mlen = 0
                while True:
                    b = raw[p]
                    p += 1
                    mlen = (mlen << 7) | (b & 0x7F)
                    if not (b & 0x80):
                        break
                payload = raw[p : p + mlen]
                p += mlen
                if mtype == 0x03:
                    name = payload.decode("utf-8", errors="replace")
            elif st in (0xF0, 0xF7):
                slen = 0
                while True:
                    b = raw[p]
                    p += 1
                    slen = (slen << 7) | (b & 0x7F)
                    if not (b & 0x80):
                        break
                p += slen
            else:
                hi = st & 0xF0
                ch = st & 0x0F
                if hi in (0xC0, 0xD0):
                    p += 1
                else:
                    d1 = raw[p]
                    d2 = raw[p + 1]
                    p += 2
                    if hi == 0x90 and d2 > 0:
                        events.append((tick, 0x90, ch, d1))
                    elif hi == 0x80 or (hi == 0x90 and d2 == 0):
                        events.append((tick, 0x80, ch, d1))
        tracks.append((name, events))
        pos = end
    return tracks


# ---------------------------------------------------------------------------
# #252 — optimize_song() bugfixes and GT2 table pruning
# ---------------------------------------------------------------------------


def test_252_uge_shared_track_cross_bank_dedup_no_corruption() -> None:
    uge = UGESong(title="CrossBank")
    # Make duty[0] and duty[1] identical, while noise[0] and noise[1] are DISTINCT!
    uge.duty_instruments[0] = UGEInstrument(instrument_type="duty", duty=2, initial_volume=15)
    uge.duty_instruments[1] = UGEInstrument(instrument_type="duty", duty=2, initial_volume=15)
    uge.noise_instruments[0] = UGEInstrument(instrument_type="noise", initial_volume=15, counter_step=15)
    uge.noise_instruments[1] = UGEInstrument(instrument_type="noise", initial_volume=8, counter_step=7)

    # Share pattern 0 across BOTH CH0 (Duty) and CH3 (Noise) referencing instrument slot 1,
    # while CH1 references duty[0] so duty[1] deduplicates into duty[0]!
    uge.track_pool[0] = Track(64)
    uge.track_pool[0].set_note(0, "C-4", instrument=1)
    uge.track_pool[1] = Track(64)
    uge.track_pool[1].set_note(0, "G-4", instrument=0)
    uge.subsongs[0].orders.set(0, 0, 0)
    uge.subsongs[0].orders.set(0, 1, 1)
    uge.subsongs[0].orders.set(0, 3, 0)

    opt, rep = optimize_song(uge, deduplicate_instruments=True)
    assert rep.instruments_deduplicated >= 1
    # Duty CH0 was deduplicated to slot 0 (identical to duty[1]), while Noise CH3 MUST keep its distinct noise[1]!
    ch0_cell = opt.get_cell(0, 0, 0)
    ch3_cell = opt.get_cell(0, 0, 3)
    assert ch0_cell.instrument == 0
    assert ch3_cell.instrument is not None
    assert opt.noise_instruments[ch3_cell.instrument].counter_step == 7
    assert opt.noise_instruments[ch3_cell.instrument].initial_volume == 8
    assert opt.subsongs[0].orders.get(0, 0) != opt.subsongs[0].orders.get(0, 3)


def test_252_vt2_dedup_hashable_and_blank_sample_fields() -> None:
    vt2 = VT2Song(n_rows=8, title="VT2Dedup")
    # Two identical samples with non-zero tone_shift/volume_slide + one distinct sample differing only in tone_shift
    line_a = VT2SampleLine(tone=True, volume=14, tone_shift=-3, noise_or_env_shift=1, volume_slide=-1)
    line_b = VT2SampleLine(tone=True, volume=0, tone_shift=4, noise_or_env_accum=True)
    vt2.instruments[0].lines = [line_a]
    vt2.instruments[1].lines = [
        VT2SampleLine(tone=True, volume=14, tone_shift=-3, noise_or_env_shift=1, volume_slide=-1)
    ]
    vt2.instruments[2].lines = [line_b]
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    vt2.set_note(0, 2, 0, "E-4", instrument=1, volume=15)
    vt2.set_note(0, 4, 0, "G-4", instrument=2, volume=15)

    opt, rep = optimize_song(vt2, deduplicate_instruments=True)
    assert rep.instruments_deduplicated >= 1
    # Slot 1 merged into slot 0, while slot 2 (with tone_shift=4 only, volume=0!) MUST NOT be treated as blank!
    assert opt.get_cell(0, 0, 0).instrument == opt.get_cell(0, 2, 0).instrument
    inst2 = opt.get_cell(0, 4, 0).instrument
    assert inst2 is not None and inst2 != opt.get_cell(0, 0, 0).instrument
    assert opt.instruments[inst2].lines[0].tone_shift == 4


def test_252_arkos_dedup_remaps_digidrum_event_tracks() -> None:
    aks = ArkosSong(title="DigiDedup", psgs=[ArkosPSGConfig.cpc()], n_rows=8)
    aks.instruments.append(
        ArkosInstrument(name="Lead", cells=[ArkosInstrumentCell(volume=15, link="softwareOnly")])
    )
    pcm = bytes([128, 220, 40, 128] * 4)
    aks.instruments.append(ArkosInstrument(name="Kick", instrument_type="digi", sample=ArkosSampleData(pcm_u8=pcm)))
    aks.instruments.append(ArkosInstrument(name="Kick", instrument_type="digi", sample=ArkosSampleData(pcm_u8=pcm)))
    aks.set_note(0, 0, 0, "C-5", instrument=1)
    aks.subsongs[0].event_tracks[1] = ArkosSpecialTrack(index=1, cells={0: 2, 4: 3})
    aks.subsongs[0].patterns[0].event_track_index = 1

    ev_before = list(aks.iter_note_events())
    opt, rep = optimize_song(aks, deduplicate_instruments=True)
    assert rep.instruments_deduplicated >= 1
    # Both digidrum triggers in event_track must now point to the surviving single digidrum instrument slot (2)
    et_idx = opt.subsongs[0].patterns[0].event_track_index
    et = opt.subsongs[0].event_tracks[et_idx]
    assert et.cells[0] == et.cells[4]
    assert opt.instruments[et.cells[0]].instrument_type == "digi"
    assert len(list(opt.iter_note_events())) == len(ev_before)


def test_252_uge_post_reload_idempotence() -> None:
    uge = UGESong(title="Idempotent")
    uge.set_note(0, 0, 0, "C-4", instrument=0)
    reloaded = load_song_from_bytes(uge.to_bytes(), filename="idem.uge")
    assert isinstance(reloaded, UGESong)

    opt1, _ = optimize_song(reloaded, deduplicate_instruments=True)
    opt2, rep2 = optimize_song(opt1, deduplicate_instruments=True)
    assert rep2.instruments_deduplicated == 0
    assert opt1.diff(opt2) == []
    # Also reload opt1 and re-optimize to confirm post-reload idempotence
    reloaded_opt1 = load_song_from_bytes(opt1.to_bytes(), filename="idem_opt.uge")
    opt3, rep3 = optimize_song(reloaded_opt1, deduplicate_instruments=True)
    assert rep3.instruments_deduplicated == 0
    assert opt1.diff(opt3) == []


def test_252_btm_fm_envelope_dedup() -> None:
    btm = BambooTrackerSong(n_rows=8, title="BTMEnvDedup")
    ops = [BTMFMOperator(ar=31, dr=6, sr=3, rr=7, tl=20, ml=1) for _ in range(4)]
    btm.properties.fm_envelopes[0] = BTMFMEnvelope(index=0, al=4, fb=3, operators=[BTMFMOperator(**op.__dict__) for op in ops])
    btm.properties.fm_envelopes[5] = BTMFMEnvelope(index=5, al=4, fb=3, operators=[BTMFMOperator(**op.__dict__) for op in ops])
    btm.instruments.append(BTMInstrument(index=0, name="Brass", inst_type=BTM_INST_FM, env_idx=0))
    btm.instruments.append(BTMInstrument(index=1, name="Brass", inst_type=BTM_INST_FM, env_idx=5))
    btm.set_note(0, 0, 0, "C-4", instrument=0)
    btm.set_note(0, 4, 0, "E-4", instrument=1)

    opt, rep = optimize_song(btm, deduplicate_instruments=True)
    assert rep.instruments_deduplicated == 1
    assert len(opt.instruments) == 1
    assert opt.get_cell(0, 0, 0).instrument == opt.get_cell(0, 4, 0).instrument == 0


def test_252_gt2_table_pruning_and_sequences_removed() -> None:
    gt = GoatTrackerSong(n_rows=8)
    # Tables (1-based indexing): put dead rows before reachable rows so pointers & effects must remap!
    gt.wave_table = [
        GoatTableEntry(0x41, 0x00),  # 1: UNREACHABLE
        GoatTableEntry(0xFF, 0x00),  # 2: UNREACHABLE
        GoatTableEntry(0x21, 0x00),  # 3: REACHABLE via inst[0].wave_ptr
        GoatTableEntry(0xF1, 0x02),  # 4: embedded speed cmd -> speed_table[2]
        GoatTableEntry(0xFF, 0x03),  # 5: jump back to 3 -> remaps to 1!
    ]
    gt.pulse_table = [
        GoatTableEntry(0x88, 0x00),  # 1: UNREACHABLE
        GoatTableEntry(0xFF, 0x00),  # 2: UNREACHABLE
        GoatTableEntry(0x84, 0x00),  # 3: REACHABLE via inst[0].pulse_ptr
        GoatTableEntry(0xFF, 0x00),  # 4: stop
    ]
    gt.filter_table = [
        GoatTableEntry(0x90, 0xF1),  # 1: UNREACHABLE
        GoatTableEntry(0xFF, 0x00),  # 2: UNREACHABLE
        GoatTableEntry(0x88, 0xF2),  # 3: REACHABLE via pattern effect A03
        GoatTableEntry(0xFF, 0x00),  # 4: stop
    ]
    gt.speed_table = [
        GoatTableEntry(0x01, 0x20),  # 1: UNREACHABLE
        GoatTableEntry(0x02, 0x40),  # 2: REACHABLE via wave_table embedded 0xF1->2
        GoatTableEntry(0x03, 0x60),  # 3: REACHABLE via pattern effect 103
    ]
    gt.instruments.append(GoatInstrument(name="Lead", wave_ptr=3, pulse_ptr=3))
    gt.set_note(0, 0, 0, "C-4", instrument=0, effect="A03")
    gt.set_note(0, 2, 0, "E-4", instrument=0, effect="103")

    opt, rep = optimize_song(gt)
    assert rep.sequences_removed == 7  # 2 wave + 2 pulse + 2 filter + 1 speed
    assert len(opt.wave_table) == 3
    assert len(opt.pulse_table) == 2
    assert len(opt.filter_table) == 2
    assert len(opt.speed_table) == 2
    assert opt.instruments[0].wave_ptr == 1
    assert opt.instruments[0].pulse_ptr == 1
    # Wave table jump remapped 3->1, embedded speed command remapped 2->1
    assert opt.wave_table[1] == GoatTableEntry(0xF1, 0x01)
    assert opt.wave_table[2] == GoatTableEntry(0xFF, 0x01)
    # Pattern effects A03 -> A01, 103 -> 102
    assert opt.get_cell(0, 0, 0).get_effect(0) == Effect("A", 1)
    assert opt.get_cell(0, 2, 0).get_effect(0) == Effect("1", 2)
    assert opt.diff(load_song_from_bytes(opt.to_bytes(), filename="pruned.sng")) == []

    # FTM unused sequences also reported in CompactReport.sequences_removed
    ftm = FTMSong(n_rows=8)
    ftm.sequences.append(FTMSequence(seq_type=0, index=0, data=[15, 10]))
    ftm.sequences.append(FTMSequence(seq_type=0, index=1, data=[8, 4]))  # unused!
    inst = FTMInstrument(index=0, name="Lead")
    inst.sequences[0] = (True, 0)
    ftm.instruments.append(inst)
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    opt_ftm, rep_ftm = optimize_song(ftm)
    assert rep_ftm.sequences_removed == 1
    assert len(opt_ftm.sequences) == 1
    assert "sequences" in rep_ftm.format_text().lower()


# ---------------------------------------------------------------------------
# #253 — concatenate_songs() bugfixes
# ---------------------------------------------------------------------------


def test_253_lsdj_final_section_silence_and_polyrhythmic_lockstep() -> None:
    s1 = LSDJSong(name="SEC1", tempo=120)
    # Polyrhythmic section 1: CH0 has 2 phrases (chain 0), CH1 has 5 phrases (chain 1), CH2/CH3 None
    s1.set_song_chain(0, 0, 0)
    s1.set_chain_step(0, 0, 0)
    s1.set_chain_step(0, 1, 1)
    s1.set_note(0, 0, 0, "C-5", instrument=0)
    s1.set_note(1, 0, 0, "D-5", instrument=0)
    s1.set_song_chain(0, 1, 1)
    for st in range(5):
        s1.set_chain_step(1, st, 2 + st)
        s1.set_note(st, 0, 1, "G-4", instrument=0)

    s2 = LSDJSong(name="SEC2", tempo=120)
    # Final section has ONLY CH0 active (2 phrases); CH1 is None!
    s2.set_song_chain(0, 0, 0)
    s2.set_chain_step(0, 0, 0)
    s2.set_chain_step(0, 1, 1)
    s2.set_note(0, 0, 0, "E-5", instrument=0)
    s2.set_note(1, 0, 0, "F-5", instrument=0)

    joined = concatenate_songs([s1, s2], preserve_tempo=True)
    # Duration must match exact sum of section durations (5 phrases + 2 phrases = 7 phrases)
    assert joined.get_duration() == pytest.approx(s1.get_duration() + s2.get_duration(), rel=1e-3)
    # CH1 MUST be completely silent during section 2 (orders 5..6) — zero wrap-around bleed from s1!
    evs = list(joined.iter_note_events(max_loops=1))
    ch1_sec2_notes = [e for e in evs if e.channel == 1 and e.start_seconds >= s1.get_duration() - 1e-4]
    assert ch1_sec2_notes == []
    # CH0 section 2 starts at the exact boundary time s1.get_duration() (no polyrhythmic desync!)
    ch0_e5 = [e for e in evs if e.channel == 0 and e.note == "E-5"]
    assert len(ch0_e5) == 1
    assert ch0_e5[0].start_seconds == pytest.approx(s1.get_duration(), abs=1e-3)


def test_253_lsdj_preserve_tempo_redundant_g00_fallback_and_error() -> None:
    s1 = LSDJSong(name="SLOW", tempo=120)
    s1.set_song_chain(0, 0, 0)
    s1.set_chain_step(0, 0, 0)
    s1.set_note(0, 0, 0, "C-5", instrument=0)

    # All 4 channels have row-0 effects (K00, G00, G00, G00) — redundant G00 allows Txx fallback!
    s2_ok = LSDJSong(name="FAST", tempo=160)
    for ch in range(4):
        s2_ok.set_song_chain(0, ch, ch)
        s2_ok.set_chain_step(ch, 0, ch)
        s2_ok.set_note(0, 0, ch, "C-5", instrument=0, effect="K00" if ch == 0 else "G00")
    joined = concatenate_songs([s1, s2_ok], preserve_tempo=True)
    assert joined.get_duration() == pytest.approx(s1.get_duration() + s2_ok.get_duration(), rel=1e-3)

    # All 4 channels have NON-redundant row-0 effects -> must raise ValueError instead of silently dropping Txx!
    s2_bad = LSDJSong(name="FULL", tempo=160)
    for ch, fx in enumerate(("K00", "E01", "P02", "V03")):
        s2_bad.set_song_chain(0, ch, ch)
        s2_bad.set_chain_step(ch, 0, ch)
        s2_bad.set_note(0, 0, ch, "C-5", instrument=0, effect=fx)
    with pytest.raises(ValueError, match="tempo command"):
        concatenate_songs([s1, s2_bad], preserve_tempo=True)


def test_253_loop_wrap_speed_tempo_restoration() -> None:
    # 1. FTM: sec0 speed=6 tempo=150, sec1 speed=3 tempo=120 -> loop 2 must match loop 1!
    ftm1 = FTMSong(n_rows=8, speed=6, tempo=150)
    ftm1.set_note(0, 0, 0, "C-4")
    ftm2 = FTMSong(n_rows=8, speed=3, tempo=120)
    ftm2.set_note(0, 0, 0, "G-4")
    j_ftm = concatenate_songs([ftm1, ftm2], preserve_tempo=True)
    li_ftm = pulseroll.get_loop_info(j_ftm)
    assert li_ftm.loop_seconds == pytest.approx(ftm1.get_duration() + ftm2.get_duration(), rel=1e-3)

    # 2. UGE: sec0 ticks_per_row=8, sec1 ticks_per_row=4 -> loop 2 must restore speed 8 at order 0!
    u1 = UGESong(ticks_per_row=8)
    u1.set_note(0, 0, 0, "C-4", instrument=0)
    u2 = UGESong(ticks_per_row=4)
    u2.set_note(0, 0, 0, "G-4", instrument=0)
    j_uge = concatenate_songs([u1, u2], preserve_tempo=True)
    li_uge = pulseroll.get_loop_info(j_uge)
    assert li_uge.loop_seconds == pytest.approx(u1.get_duration() + u2.get_duration(), rel=1e-3)

    # 3. Furnace: sec0 speeds=[6], sec1 speeds=[3] -> loop 2 must restore speed 6 at order 0!
    f1 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    f1.set_note(0, 0, 0, "C-4")
    f2 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[3])
    f2.set_note(0, 0, 0, "G-4")
    j_fur = concatenate_songs([f1, f2], preserve_tempo=True)
    li_fur = pulseroll.get_loop_info(j_fur)
    assert li_fur.loop_seconds == pytest.approx(f1.get_duration() + f2.get_duration(), rel=1e-3)


def test_253_furnace_1speed_vs_2speed_0fxx_semantics() -> None:
    # sec0 is 1-speed ([6]); sec1 is 2-speed ([6, 6]) and uses 0F03 on row 2 (which sets ODD rows only to 3!)
    f1 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    f1.set_note(0, 0, 0, "C-4")
    f2 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6, 6])
    f2.set_note(0, 0, 0, "E-4")
    f2.set_effect(0, 2, 0, "0F03")

    joined = concatenate_songs([f1, f2], preserve_tempo=True)
    assert joined.get_duration() == pytest.approx(f1.get_duration() + f2.get_duration(), rel=1e-4)
    # Also check reverse direction (2-speed -> 1-speed using 0F03 on ALL rows!)
    f3 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6, 6])
    f3.set_note(0, 0, 0, "C-4")
    f4 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    f4.set_note(0, 0, 0, "G-4")
    f4.set_effect(0, 2, 0, "0F03")
    joined_rev = concatenate_songs([f3, f4], preserve_tempo=True)
    assert joined_rev.get_duration() == pytest.approx(f3.get_duration() + f4.get_duration(), rel=1e-4)


def test_253_ftm_dedup_stale_disabled_sequence_indices() -> None:
    s1 = FTMSong(n_rows=8)
    s1.sequences.append(FTMSequence(seq_type=0, index=0, data=[15, 12]))
    i1 = FTMInstrument(index=0, name="Lead")
    i1.sequences[0] = (True, 0)
    i1.sequences[1] = (False, 0)
    s1.instruments.append(i1)
    s1.set_note(0, 0, 0, "C-4", instrument=0)

    s2 = FTMSong(n_rows=8)
    s2.sequences.append(FTMSequence(seq_type=0, index=0, data=[15, 12]))
    i2 = FTMInstrument(index=0, name="Lead")
    i2.sequences[0] = (True, 0)
    i2.sequences[1] = (False, 7)  # stale disabled sequence index!
    s2.instruments.append(i2)
    s2.set_note(0, 0, 0, "E-4", instrument=0)

    joined = concatenate_songs([s1, s2], deduplicate_instruments=True)
    assert len(joined.instruments) == 1
    assert joined.get_cell(1, 0, 0).instrument == 0


# ---------------------------------------------------------------------------
# #254 — Security, HTML parity, round-trip diff parity, degenerate hardening
# ---------------------------------------------------------------------------


def test_254_terminal_ansi_c0_c1_newline_sanitization(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fur = FurnaceSong(
        chips=[FUR_CHIP_NES],
        n_rows=4,
        title="\x1b[31mEvil\x1b[0m\nFAKE\x9b31mC1\x07\x7f\x85Title",
        author="\x1b]0;pwn\x07Auth\r\nInjected",
    )
    fur.subsongs[0].name = "\x1b[2JSub\nFake"
    fur.subsongs[0].channel_names[0] = "\x9b1mCh\x1b[31m0\x00\x85"
    fur.set_note(0, 0, 0, "C-4")

    for order_only in (True, False):
        ascii_out = fur.to_ascii(order_only=order_only)
        assert "\x1b" not in ascii_out
        assert "\x9b" not in ascii_out
        assert "\x00" not in ascii_out
        assert "\x07" not in ascii_out
        assert "\x7f" not in ascii_out
        assert "\x85" not in ascii_out
        assert "[31m" not in ascii_out
        assert "\nFAKE" not in ascii_out

    # Remove NUL before saving to .fur C-strings, keeping ANSI/C0/C1/DEL/newlines intact on wire
    fur.subsongs[0].channel_names[0] = "\x9b1mCh\x1b[31m0\x07\x85"
    p = tmp_path / "evil.fur"
    fur.save(p)
    assert cli_main(["info", str(p)]) == 0
    out_info = capsys.readouterr().out
    assert "\x1b" not in out_info and "\x9b" not in out_info and "\x07" not in out_info and "\x85" not in out_info
    assert "[31m" not in out_info

    assert cli_main(["tracks", str(p)]) == 0
    out_tracks = capsys.readouterr().out
    assert "\x1b" not in out_tracks and "\x9b" not in out_tracks

    assert cli_main(["probe", str(p)]) == 0
    out_probe = capsys.readouterr().out
    assert "\x1b" not in out_probe and "\x9b" not in out_probe

    # JSON output remains strictly lossless raw metadata
    assert cli_main(["info", str(p), "--json"]) == 0
    info_json = json.loads(capsys.readouterr().out)
    assert "\x1b[31mEvil" in info_json["title"]


def test_254_vt2_to_html_custom_channel_names() -> None:
    vt2 = VT2Song(n_rows=4, title="CustomVT2")
    vt2.subsongs[0].channel_names = ["Lead", "Chord", "Bass"]
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    html = vt2.to_html()
    assert "Lead" in html and "Chord" in html and "Bass" in html
    assert "AY A" not in html

    # TurboSound dual-chip: custom names on chip 2 honored, default names fall back to AY2
    chip2 = VT2Song(n_rows=4)
    chip2.subsongs[0].channel_names = ["SubBass", "B", "C"]
    chip2.set_note(0, 0, 0, "G-3", instrument=0, volume=14)
    vt2.second_chip = chip2
    html2 = vt2.to_html()
    assert "SubBass" in html2 and "AY2 B" in html2


def test_254_roundtrip_diff_parity_uge_lsdj_arkos_btm_channel_names() -> None:
    # 1. UGESong.title & concatenate_songs(..., title=...)
    u1 = UGESong(title="Orig")
    u1.title = "Renamed"
    assert u1.subsongs[0].name == "Renamed"
    assert u1.diff(load_song_from_bytes(u1.to_bytes(), filename="u.uge")) == []
    medley = concatenate_songs([u1, u1.copy()], title="Medley")
    assert medley.subsongs[0].name == "Medley"
    assert medley.diff(load_song_from_bytes(medley.to_bytes(), filename="m.uge")) == []

    # 2. LSDJSong .sav set_working_song() with active_project=None
    sav = LSDJSong(container_format="sav")
    src = LSDJSong(name="WORK1", tempo=132)
    src.set_song_chain(0, 0, 0)
    src.set_chain_step(0, 0, 0)
    src.set_note(0, 0, 0, "C-5", instrument=0)
    sav.set_working_song(src)
    assert sav.active_project is None
    assert sav.diff(load_song_from_bytes(sav.to_bytes(), filename="bank.sav")) == []

    # 3. ArkosInstrument vs ArkosSampleData loop sync + instrument_type="sample"
    aks = ArkosSong(title="DigiRT", psgs=[ArkosPSGConfig.cpc()], n_rows=8)
    aks.instruments.append(
        ArkosInstrument(
            name="LoopDigi",
            instrument_type="sample",
            sample=ArkosSampleData(pcm_u8=b"\x80" * 32, loop_start_index=4, end_index=28, is_looping=True),
        )
    )
    assert aks.instruments[1].instrument_type == "digi"
    assert aks.instruments[1].loop_start_index == 4
    assert aks.instruments[1].end_index == 28
    assert aks.instruments[1].is_looping is True
    assert aks.diff(load_song_from_bytes(aks.to_bytes(), filename="digi.aks")) == []

    # 4. BTMADPCMSample(name=...) non-wire name ignored in diff()
    btm = BambooTrackerSong(n_rows=8, title="ADPCMRT")
    btm.samples.append(BTMADPCMSample(index=0, name="KickLabel", raw_adpcm=b"\x01\x23" * 8))
    assert btm.diff(load_song_from_bytes(btm.to_bytes(), filename="adpcm.btm")) == []

    # 5. Non-wire custom sub.channel_names on Arkos, VT2, BTM do not break save->reload diff
    aks.subsongs[0].channel_names = ["Melody", "Harmony", "Bass"]
    assert aks.diff(load_song_from_bytes(aks.to_bytes(), filename="cn.aks")) == []
    vt2 = VT2Song(n_rows=8)
    vt2.subsongs[0].channel_names = ["Lead", "Arp", "Bass"]
    assert vt2.diff(load_song_from_bytes(vt2.to_bytes(), filename="cn.vt2")) == []
    btm.subsongs[0].channel_names[0] = "FM Lead"
    assert btm.diff(load_song_from_bytes(btm.to_bytes(), filename="cn.btm")) == []

    # Furnace still diffs wire-persisted channel_names!
    fur_a = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=4)
    fur_b = fur_a.copy()
    fur_b.subsongs[0].channel_names[0] = "CustomPulse"
    assert any(d.field == "channel_names[0]" for d in fur_a.diff(fur_b))


def test_254_degenerate_lsdj_zero_order_html_and_track_set_note() -> None:
    # 1. LSDJSong with empty/short proj.instruments never raises raw IndexError
    s1 = LSDJSong(name="SHORT1")
    s1.set_song_chain(0, 0, 0)
    s1.set_chain_step(0, 0, 0)
    s1.set_note(0, 0, 0, "C-5", instrument=2)
    s1._projects[0].instruments = []
    assert s1.remove_unused_instruments() == {}
    assert len(list(s1.iter_note_events())) >= 1
    s2 = LSDJSong(name="SHORT2")
    s2.set_song_chain(0, 0, 0)
    s2.set_chain_step(0, 0, 0)
    s2.set_note(0, 0, 0, "E-5", instrument=0)
    s2._projects[0].instruments = []
    joined = concatenate_songs([s1, s2])
    assert joined.n_orders >= 2

    # 2. 0-order OrderMatrix in to_html() renders cleanly instead of ValueError
    ftm = FTMSong(n_rows=8, title="EmptyOrders")
    ftm.subsongs[0].orders._rows.clear()
    html = ftm.to_html()
    assert html.startswith("<!DOCTYPE html>")
    assert "No playable orders in this subsong." in html

    # 3. Track.set_note() rejects invalid notes like "H-4" while accepting all valid formats
    tr = Track(16)
    tr.set_note(0, "c-4")
    assert tr.peek_cell(0).note == "C-4"
    tr.set_note(1, "off")
    tr.set_note(2, "0-#")
    tr.set_note(3, "FREQ:440")
    tr.set_note(4, "")
    for bad in ("H-4", "XYZ", "C4", "FREQ:abc", "G-#"):
        with pytest.raises(ValueError):
            tr.set_note(5, bad)


# ---------------------------------------------------------------------------
# #255 — MIDI collision/naming, linter accuracy, exports, LSDJ subsong_index
# ---------------------------------------------------------------------------


def test_255_midi_nes_noise_dpcm_no_dropped_hits_and_track_names() -> None:
    # Simultaneous Noise D-# (49) + DPCM C#3 (49) hits across 8 beats -> ZERO hits dropped!
    ftm = FTMSong(n_rows=16, title="NESDrums")
    ftm.subsongs[0].channel_names[0] = "Lead Pulse"
    ftm.set_note(0, 0, 0, "C-4")
    for r in range(0, 16, 2):
        ftm.set_note(0, r, 3, "D-#")  # MIDI 49
        ftm.set_note(0, r, 4, "C#3")  # MIDI 49 — simultaneous collision!

    tracks = _parse_smf_tracks(ftm.to_midi(gm_percussion=True))
    track_by_name = {name: evs for name, evs in tracks[1:]}
    assert "Lead Pulse" in track_by_name
    assert "Noise" in track_by_name
    assert "DPCM" in track_by_name
    noise_ons = [e for e in track_by_name["Noise"] if e[1] == 0x90]
    dpcm_ons = [e for e in track_by_name["DPCM"] if e[1] == 0x90]
    assert len(noise_ons) == 8
    assert len(dpcm_ons) == 8
    # Both tracks route to GM Ch 10 (ch=9) and use disjoint keys so zero simultaneous overlaps occur
    assert all(e[2] == 9 for e in noise_ons + dpcm_ons)
    assert {e[3] for e in noise_ons}.isdisjoint({e[3] for e in dpcm_ons})

    # BambooTracker MIDI track names use built-in BD/SD/TOP/HH/TOM/RIM names
    btm = BambooTrackerSong(n_rows=8)
    for offset in range(6):
        btm.set_note(0, 0, 9 + offset, "C-4")
    btm_tracks = _parse_smf_tracks(btm.to_midi(gm_percussion=True))
    assert [name for name, _ in btm_tracks[1:]] == ["BD", "SD", "TOP", "HH", "TOM", "RIM"]


def test_255_linter_dmg_nr43_shift14_and_fst002_rationale() -> None:
    # 1. dmg_hardware flags NR43 clock shift 14/15 on UGE CH4 C-3..D#3, passes E-3
    uge = UGESong(title="NoiseShift")
    uge.set_note(0, 0, 3, "C-3", instrument=0)
    uge.set_note(0, 2, 3, "D#3", instrument=0)
    uge.set_note(0, 4, 3, "E-3", instrument=0)
    rep = lint_song(uge, "dmg_hardware")
    dmg2 = [d for d in rep.diagnostics if d.code == "DMG002"]
    assert len(dmg2) == 2
    assert all("NR43" in d.message and "14/15" in d.message for d in dmg2)

    # 2. famistudio FST002 warning explains exceeding 16,369-byte unbanked $C000-$FFF0 window
    ftm = FTMSong(n_rows=8)
    for i in range(5):
        ftm.samples.append(FTMDPCMSample(index=i, name=f"s{i}", raw_payload=b"\x55" * 4001))
    rep_fst = lint_song(ftm, "famistudio")
    fst2 = [d for d in rep_fst.diagnostics if d.code == "FST002" and d.severity == "warning"]
    assert len(fst2) == 1
    assert "16369" in fst2[0].message
    assert "$C000-$FFF0" in fst2[0].message
    assert "bankswitching" in fst2[0].message.lower()


def test_255_top_level_exports_and_lsdj_subsong_index() -> None:
    # Top-level Furnace feature classes, FUR_INST_*, FUR_MACRO_*, and BTM PROP_*
    assert pulseroll.FMFeature is FMFeature
    assert pulseroll.FMOperator is FMOperator
    assert pulseroll.C64Feature is C64Feature
    assert pulseroll.GBFeature is GBFeature
    assert pulseroll.SampleMapFeature is SampleMapFeature
    assert pulseroll.NESFeature is NESFeature
    assert (FUR_INST_STD, FUR_INST_FM, FUR_INST_GB, FUR_INST_NES) == (0, 1, 2, 34)
    assert (FUR_MACRO_VOL, FUR_MACRO_ARP, FUR_MACRO_DUTY, FUR_MACRO_PITCH) == (0, 1, 2, 4)
    assert (PROP_FM_ENVELOPE, PROP_SSG_WAVEFORM, PROP_ADPCM_SAMPLE) == (0x00, 0x30, 0x40)
    inst = FurnaceInstrument(name="FM", type=FUR_INST_FM, macros=[FurnaceMacro(code=FUR_MACRO_VOL, data=[15, 10])])
    assert inst.type == 1 and inst.macros[0].code == 0

    # LSDJProjectSlot.subsong_index on .sav and .lsdsng
    single = LSDJSong(name="ONE")
    assert single.bank_info().projects[0].subsong_index == 0

    sav = LSDJSong(container_format="sav")
    p0 = LSDJSong(name="PROJ0")
    p1 = LSDJSong(name="PROJ1")
    sav.import_project(2, p0)
    sav.import_project(5, p1)
    bi = sav.bank_info()
    assert len(bi.projects) == 2
    for slot in bi.projects:
        assert sav.subsongs[slot.subsong_index].name == slot.name
    assert [p.subsong_index for p in bi.projects] == [1, 2]
