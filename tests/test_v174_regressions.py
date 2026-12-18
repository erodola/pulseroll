"""Regression tests for v1.7.4 issues (#258, #259)."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from pulseroll import (
    BTM_INST_FM,
    FUR_CHIP_NES,
    BambooTrackerSong,
    BTMFMEnvelope,
    BTMFMLFO,
    BTMFMOperator,
    BTMInstrument,
    BTMSequence,
    Effect,
    FTMSong,
    FurnaceSong,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    LintDiagnostic,
    LSDJSong,
    PROP_FM_ARPEGGIO,
    UGESong,
    VT2Song,
    concatenate_songs,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    optimize_song,
)
from pulseroll.cli import main as cli_main

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _parse_smf_track_names(raw: bytes) -> list[str]:
    assert raw[:4] == b"MThd"
    pos = 8 + struct.unpack(">I", raw[4:8])[0]
    names: list[str] = []
    while pos < len(raw):
        assert raw[pos : pos + 4] == b"MTrk"
        tlen = struct.unpack(">I", raw[pos + 4 : pos + 8])[0]
        end = pos + 8 + tlen
        p = pos + 8
        running = 0
        tname = ""
        while p < end:
            while True:
                b = raw[p]
                p += 1
                if not (b & 0x80):
                    break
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
                if mtype == 0x03:
                    tname = raw[p : p + mlen].decode("utf-8", errors="replace")
                p += mlen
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
                p += 1 if hi in (0xC0, 0xD0) else 2
        names.append(tname)
        pos = end
    return names


# ---------------------------------------------------------------------------
# #259 — optimize_song(), to_midi(), to_html(), CLI/lint fixes
# ---------------------------------------------------------------------------


def test_259_gt2_inst62_normal_instrument_tables_preserved() -> None:
    gt = GoatTrackerSong(n_rows=8)
    gt.wave_table = [
        GoatTableEntry(0x41, 0x00),  # 1: unused
        GoatTableEntry(0xFF, 0x00),  # 2: unused
        GoatTableEntry(0x21, 0x00),  # 3: used by slot 62!
        GoatTableEntry(0xFF, 0x00),  # 4: stop
    ]
    gt.pulse_table = [
        GoatTableEntry(0x88, 0x00),  # 1: unused
        GoatTableEntry(0xFF, 0x00),  # 2: unused
        GoatTableEntry(0x84, 0x00),  # 3: used by slot 62!
        GoatTableEntry(0xFF, 0x00),  # 4: stop
    ]
    # Populate 63 instruments; slot 62 (1-based 63) is a REGULAR instrument with wave_ptr=3, pulse_ptr=3!
    gt.instruments = [GoatInstrument() for _ in range(63)]
    gt.instruments[62] = GoatInstrument(name="Inst63", ad=0x09, wave_ptr=3, pulse_ptr=3)
    gt.set_note(0, 0, 0, "C-4", instrument=62)

    opt, rep = optimize_song(gt, prune_unused_instruments=False)
    assert rep.sequences_removed == 4
    assert len(opt.wave_table) == 2
    assert len(opt.pulse_table) == 2
    assert opt.instruments[62].wave_ptr == 1
    assert opt.instruments[62].pulse_ptr == 1
    assert opt.wave_table[0] == GoatTableEntry(0x21, 0x00)
    assert opt.pulse_table[0] == GoatTableEntry(0x84, 0x00)


def test_259_lsdj_short_instruments_to_midi_and_transpose() -> None:
    lsdj = LSDJSong(name="SHORT")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_note(0, 0, 0, "C-5", instrument=3)
    lsdj._projects[0].instruments = []

    midi = lsdj.to_midi()
    assert midi.startswith(b"MThd")
    lsdj.transpose(+2)
    assert lsdj.get_cell(0, 0, 0).note == "D-5"


def test_259_uge_and_lsdj_midi_honor_custom_channel_names() -> None:
    uge = UGESong(title="UGEMidi")
    uge.subsongs[0].channel_names = ["Lead Sq", "", "Sub Wave", "Perc"]
    uge.set_note(0, 0, 0, "C-4", instrument=0)
    uge.set_note(0, 0, 1, "E-4", instrument=0)
    uge_names = _parse_smf_track_names(uge.to_midi())[1:]
    assert uge_names == ["Lead Sq", "Duty 2"]

    lsdj = LSDJSong(name="LSDJMIDI")
    lsdj.subsongs[0].channel_names = ["Acid PU1", "", "Bass WAV", "Drums"]
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_note(0, 0, 0, "C-5", instrument=0)
    lsdj.set_song_chain(0, 1, 1)
    lsdj.set_chain_step(1, 0, 1)
    lsdj.set_note(0, 0, 1, "G-5", instrument=0)
    lsdj_names = _parse_smf_track_names(lsdj.to_midi())[1:]
    assert lsdj_names == ["Acid PU1", "PU2"]


def test_259_btm_prune_orphaned_properties() -> None:
    btm = BambooTrackerSong(n_rows=8, title="BTMPrune")
    ops = [BTMFMOperator(ar=31, dr=6, sr=3, rr=7, tl=20, ml=1) for _ in range(4)]
    btm.properties.fm_envelopes[0] = BTMFMEnvelope(index=0, al=4, fb=3, operators=[BTMFMOperator(**op.__dict__) for op in ops])
    btm.properties.fm_envelopes[5] = BTMFMEnvelope(index=5, al=4, fb=3, operators=[BTMFMOperator(**op.__dict__) for op in ops])
    btm.properties.fm_lfos[2] = BTMFMLFO(index=2)  # orphaned LFO
    btm.properties.sequences[(PROP_FM_ARPEGGIO, 3)] = BTMSequence(prop_id=PROP_FM_ARPEGGIO, index=3, data=[0, 4, 7])
    btm.instruments.append(BTMInstrument(index=0, name="Brass", inst_type=BTM_INST_FM, env_idx=0))
    btm.instruments.append(BTMInstrument(index=1, name="Brass", inst_type=BTM_INST_FM, env_idx=5))
    btm.set_note(0, 0, 0, "C-4", instrument=0)
    btm.set_note(0, 4, 0, "E-4", instrument=1)

    opt, rep = optimize_song(btm, deduplicate_instruments=True, prune_unused_assets=True)
    assert rep.instruments_deduplicated == 1
    assert rep.sequences_removed == 3  # orphaned env 5, lfo 2, arp seq 3
    assert set(opt.properties.fm_envelopes) == {0}
    assert opt.properties.fm_lfos == {}
    assert opt.properties.sequences == {}
    assert opt.diff(load_song_from_bytes(opt.to_bytes(), filename="pruned.btm")) == []


def test_259_vt2_html_chip1_empty_channel_name_fallback() -> None:
    vt2 = VT2Song(n_rows=4, title="EmptyCh1")
    vt2.subsongs[0].channel_names = ["", "Lead", ""]
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    html = vt2.to_html()
    assert "AY A" in html
    assert "Lead" in html
    assert "AY C" in html
    assert "Ch 0" not in html


def test_259_cli_missing_path_and_lint_diagnostic_sanitization(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["probe", "/nonexistent/\x1b[31mEvil\x9b2J\nInjected"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\x9b" not in err and "[31m" not in err and "\nInjected" not in err

    diag = LintDiagnostic(
        severity="warning",
        code="GEN008",
        target="general",
        message="Warning: \x1b[31mEvil\x1b[0m\x9b2J\x07\nFakeLine",
        suggestion="Fix \x1b[1mnow\x1b[0m\nLine2",
    )
    rendered = diag.format_line()
    assert "\x1b" not in rendered and "\x9b" not in rendered and "\x07" not in rendered and "[31m" not in rendered
    assert "\nFakeLine" not in rendered


# ---------------------------------------------------------------------------
# #258 — concatenate_songs() live-engine & stress-test bugfixes
# ---------------------------------------------------------------------------


def test_258_lsdj_dead_scratchpad_chain_not_resurrected() -> None:
    s1 = LSDJSong(name="SCRATCH", tempo=120)
    s1.set_song_chain(0, 0, 0)
    s1.set_chain_step(0, 0, 0)
    s1.set_note(0, 0, 0, "C-5", instrument=0)
    # Plant a dead scratchpad chain 127 below the None sentinel at row 1 (like UNTOLDST)!
    s1.set_chain_step(127, 0, 200)
    s1._projects[0].phrases[200].set_note(0, "F#6", instrument=0)
    s1._projects[0].song_chains[2][0] = 127
    s1._projects[0].song_chains[3][0] = 127

    s2 = LSDJSong(name="PART2", tempo=120)
    s2.set_song_chain(0, 0, 0)
    s2.set_chain_step(0, 0, 0)
    s2.set_note(0, 0, 0, "E-5", instrument=0)

    joined = concatenate_songs([s1, s2])
    assert joined.get_duration() == pytest.approx(s1.get_duration() + s2.get_duration(), rel=1e-4)
    notes = [e.note for e in joined.iter_note_events()]
    assert "F#6" not in notes
    assert notes == ["C-5", "E-5"]


def test_258_lsdj_sav_self_concat_and_empty_channel_h00_no_blowup() -> None:
    sav = load_song(FIXTURES_DIR / "lsdj_bank_multi.sav")
    assert isinstance(sav, LSDJSong)
    d1 = sav.get_duration()
    joined = concatenate_songs([sav, sav])
    # Exact 2x duration (no 4x H00 LCM blowup on unused channels 1..3!)
    assert joined.get_duration() == pytest.approx(d1 * 2.0, rel=1e-3)
    # Save -> reload produces zero diffs (no dangling .sav active_project wiping metadata!)
    reloaded = load_song_from_bytes(joined.to_bytes(), filename="joined.lsdsng")
    assert joined.diff(reloaded) == []


def test_258_lsdj_groove_propagation_and_safe_g00_to_txx() -> None:
    # 1. Differing grooves[0] ([6, 6] + [4, 4]) merges grooves[0] and injects Gxx on section 1
    s1 = LSDJSong(name="GRV6", tempo=120)
    s1.set_song_chain(0, 0, 0)
    s1.set_chain_step(0, 0, 0)
    s1.set_note(0, 0, 0, "C-5", instrument=0)
    s1._projects[0].grooves[0] = [6, 6] + [0] * 14

    s2 = LSDJSong(name="GRV4", tempo=120)
    s2.set_song_chain(0, 0, 0)
    s2.set_chain_step(0, 0, 0)
    s2.set_note(0, 0, 0, "E-5", instrument=0)
    s2._projects[0].grooves[0] = [4, 4] + [0] * 14

    j_grv = concatenate_songs([s1, s2], preserve_tempo=True)
    assert j_grv.get_duration() == pytest.approx(s1.get_duration() + s2.get_duration(), rel=1e-3)

    # 2. Active G01 from section 0 must NOT leak into section 1 expecting default G00
    a1 = LSDJSong(name="LEAK1", tempo=120)
    a1.set_song_chain(0, 0, 0)
    a1.set_chain_step(0, 0, 0)
    a1._projects[0].grooves[1] = [4, 4] + [0] * 14
    a1.set_note(0, 0, 0, "C-5", instrument=0, effect="G01")

    a2 = LSDJSong(name="LEAK2", tempo=120)
    a2.set_song_chain(0, 0, 0)
    a2.set_chain_step(0, 0, 0)
    a2.set_note(0, 0, 0, "G-5", instrument=0)

    j_leak = concatenate_songs([a1, a2], preserve_tempo=True)
    assert j_leak.get_duration() == pytest.approx(a1.get_duration() + a2.get_duration(), rel=1e-3)

    # 3. Safe G00 -> Txx: ch0 ends section 0 on G01 while ch1..3 end on G00; section 1 has G00 on all 4 ch
    #    at a new BPM -> MUST NOT overwrite ch0's non-redundant G00 (must pick ch1..3 instead)!
    b1 = LSDJSong(name="DES1", tempo=120)
    b1._projects[0].grooves[1] = [4, 4] + [0] * 14
    for ch in range(4):
        b1.set_song_chain(0, ch, ch)
        b1.set_chain_step(ch, 0, ch)
        b1.set_note(0, 0, ch, "C-5", instrument=0, effect="G01" if ch == 0 else None)

    b2 = LSDJSong(name="DES2", tempo=150)
    for ch in range(4):
        b2.set_song_chain(0, ch, ch)
        b2.set_chain_step(ch, 0, ch)
        b2.set_note(0, 0, ch, "E-5", instrument=0, effect="G00")

    j_des = concatenate_songs([b1, b2], preserve_tempo=True)
    # ch0 must keep G00 on row 0 of section 1 so all 4 channels stay in lockstep on groove 0!
    assert j_des.get_duration() == pytest.approx(b1.get_duration() + b2.get_duration(), rel=1e-3)


def test_258_gt2_wave_embedded_commands_and_speed_table_0xff() -> None:
    gt1 = GoatTrackerSong(n_rows=8)
    gt1.wave_table = [GoatTableEntry(0x41, 0x00), GoatTableEntry(0xFF, 0x00)]
    gt1.pulse_table = [GoatTableEntry(0x88, 0x00), GoatTableEntry(0xFF, 0x00)]
    gt1.filter_table = [GoatTableEntry(0x90, 0xF1), GoatTableEntry(0xFF, 0x00)]
    gt1.speed_table = [GoatTableEntry(0x01, 0x10), GoatTableEntry(0x02, 0x20)]
    gt1.instruments.append(GoatInstrument(name="A", wave_ptr=1, pulse_ptr=1, filter_ptr=1, speed_ptr=1))
    gt1.set_note(0, 0, 0, "C-4", instrument=0)

    gt2 = GoatTrackerSong(n_rows=8)
    # Embedded wave commands referencing pulse(1), filter(1), speed(2), wave(1) + raw 0xFF speed_table entries!
    gt2.wave_table = [
        GoatTableEntry(0x21, 0x00),
        GoatTableEntry(0xF1, 0x02),  # speed_table[2] -> must offset to 4!
        GoatTableEntry(0xF9, 0x01),  # pulse_table[1] -> must offset to 3!
        GoatTableEntry(0xFA, 0x01),  # filter_table[1] -> must offset to 3!
        GoatTableEntry(0xF8, 0x01),  # wave_table[1] -> must offset to 3!
        GoatTableEntry(0xFF, 0x01),
    ]
    gt2.pulse_table = [GoatTableEntry(0x84, 0x00), GoatTableEntry(0xFF, 0x00)]
    gt2.filter_table = [GoatTableEntry(0x88, 0xF2), GoatTableEntry(0xFF, 0x00)]
    gt2.speed_table = [GoatTableEntry(0xFF, 0xF0), GoatTableEntry(0xFF, 0xFF)]  # raw 16-bit values, NOT jumps!
    gt2.instruments.append(GoatInstrument(name="B", wave_ptr=1, pulse_ptr=1, filter_ptr=1, speed_ptr=2))
    gt2.set_note(0, 0, 0, "E-4", instrument=0)

    joined = concatenate_songs([gt1, gt2], deduplicate_instruments=True)
    # speed_table 0xFF entries must NOT be mutated or raise overflow!
    assert joined.speed_table[2] == GoatTableEntry(0xFF, 0xF0)
    assert joined.speed_table[3] == GoatTableEntry(0xFF, 0xFF)
    # Embedded wave_table commands must all be relocated cleanly!
    assert joined.wave_table[3] == GoatTableEntry(0xF1, 0x04)
    assert joined.wave_table[4] == GoatTableEntry(0xF9, 0x03)
    assert joined.wave_table[5] == GoatTableEntry(0xFA, 0x03)
    assert joined.wave_table[6] == GoatTableEntry(0xF8, 0x03)
    # Subsequent optimize_song() must NOT delete gt2's speed_table row 4!
    opt, _ = optimize_song(joined)
    assert GoatTableEntry(0xFF, 0xFF) in opt.speed_table


def test_258_zerocc_and_btm_grooves_preserved_in_concat() -> None:
    # 1. Real 0CC-FamiTracker groove fixture
    zcc = load_song(FIXTURES_DIR / "zerocc_echo_s5b.0cc")
    assert isinstance(zcc, FTMSong)
    d_zcc = zcc.get_duration()
    j_zcc = concatenate_songs([zcc, zcc], preserve_tempo=True)
    assert j_zcc.get_duration() == pytest.approx(d_zcc * 2.0, rel=1e-4)

    # 2. Real BambooTracker groove fixture (subsong using groove mode)
    btm = load_song(FIXTURES_DIR / "btm_v161_fm3_multisubsong.btm")
    assert isinstance(btm, BambooTrackerSong)
    groove_sub = next((i for i, s in enumerate(btm.subsongs) if not getattr(s, "use_tempo", True)), 0)
    d_btm = btm.get_duration(subsong=groove_sub)
    j_btm = concatenate_songs([btm, btm], subsong=groove_sub, preserve_tempo=True)
    assert j_btm.get_duration() == pytest.approx(d_btm * 2.0, rel=1e-4)


def test_258_furnace_3song_speed_slots_and_mid_song_virtual_tempo() -> None:
    # 1. 3-song speed-slot tracking: [6] + [6,6] (no fx) + [6,6] (with 0F0A)
    s0 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    s0.set_note(0, 0, 0, "C-4")
    s1 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6, 6])
    s1.set_note(0, 0, 0, "E-4")
    s2 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6, 6])
    s2.set_note(0, 0, 0, "G-4")
    s2.set_effect(0, 2, 0, "0F0A")

    j3 = concatenate_songs([s0, s1, s2], preserve_tempo=True)
    expected = s0.get_duration() + s1.get_duration() + s2.get_duration()
    assert j3.get_duration() == pytest.approx(expected, rel=1e-4)
    assert get_loop_info(j3).loop_seconds == pytest.approx(expected, rel=1e-4)

    # 2. Mid-song FDxx/FExx virtual tempo must restore via FD/FE and NOT inject spurious F0xx!
    vt0 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    vt0.set_note(0, 0, 0, "C-4")
    vt0.set_effect(0, 2, 0, "FD78")  # virtual_tempo_num = 120 mid-song!
    vt1 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    vt1.set_note(0, 0, 0, "E-4")

    j_vt = concatenate_songs([vt0, vt1], preserve_tempo=True)
    exp_vt = vt0.get_duration() + vt1.get_duration()
    assert j_vt.get_duration() == pytest.approx(exp_vt, rel=1e-4)
    assert get_loop_info(j_vt).loop_seconds == pytest.approx(exp_vt, rel=1e-4)
    # Confirm FD96 restored virtual tempo and NO spurious F0xx was injected on order 1 row 0!
    row0_fxs = [fx for ch in range(j_vt.n_channels) for fx in j_vt.get_cell(1, 0, ch).effects if fx is not None]
    assert Effect("FD", 150) in row0_fxs
    assert all(fx.code.upper() != "F0" for fx in row0_fxs)


def test_258_ftm_intermediate_c00_exact_rows_and_split_point_guard() -> None:
    # 1. Real ftm_0440_classic.ftm has C00 on row 2 -> self-concat must be exact 2x duration!
    ftm = load_song(FIXTURES_DIR / "ftm_0440_classic.ftm")
    assert isinstance(ftm, FTMSong)
    d1 = ftm.get_duration()
    j = concatenate_songs([ftm, ftm])
    assert j.get_duration() == pytest.approx(d1 * 2.0, rel=1e-4)

    # 2. Mismatched speed_split_point raises ValueError
    a = FTMSong(n_rows=8)
    b = FTMSong(n_rows=8)
    a.speed_split_point = 32
    b.speed_split_point = 20
    with pytest.raises(ValueError, match="speed_split_point"):
        concatenate_songs([a, b])
