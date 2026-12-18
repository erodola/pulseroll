"""Regression tests for post-v1.7.4 deep-edge fixes folded into v1.8.0 (#261)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulseroll import (
    FTMSong,
    FUR_CHIP_NES,
    FurnaceSong,
    GoatInstrument,
    GoatTableEntry,
    GoatTrackerSong,
    LSDJSong,
    concatenate_songs,
    get_loop_info,
)
from pulseroll.cli import main as cli_main
from pulseroll.formats.lsdj.instruments import LSDJInstrument
from pulseroll.html_report import _esc, _safe_json_for_script

FIXTURES = Path(__file__).parent / "fixtures"


def _make_4ch_lsdj(tempo: int, groove0: list[int], *, row0_fx: str | None = None) -> LSDJSong:
    s = LSDJSong(tempo=tempo)
    proj = s._projects[0]
    proj.grooves[0] = groove0 + [0] * (16 - len(groove0))
    for ch in range(4):
        s.set_note(0, 0, ch, "C-4", instrument=0)
        if row0_fx is not None and ch == 0:
            s.set_effect(0, 0, ch, row0_fx)
    s.sync_orders(subsong=0)
    return s


def test_261_1_lsdj_groove0_plus_tempo_no_self_sabotage_and_gap_normalization() -> None:
    # 1a. Both grooves[0] AND tempo differ across all 4 active channels (gap_orders=0)
    s0 = _make_4ch_lsdj(120, [6, 6])
    s1 = _make_4ch_lsdj(150, [8, 4])
    j0 = concatenate_songs([s0, s1], preserve_tempo=True, gap_orders=0)
    assert j0.get_duration() == pytest.approx(s0.get_duration() + s1.get_duration(), rel=1e-4)
    assert j0.diff(LSDJSong.from_bytes(j0.to_bytes())) == []

    # 1b. Same pair with gap_orders=1 AND channels ending on different grooves (Ch0 on G01=[4, 4])
    s0g = _make_4ch_lsdj(120, [6, 6])
    s0g._projects[0].grooves[1] = [4, 4] + [0] * 14
    s0g.set_effect(0, 8, 0, "G01")
    j_gap = concatenate_songs([s0g, s1], preserve_tempo=True, gap_orders=1)
    # Gap plays 16 rows at s1's groove [8, 4] (= 96 ticks) at s0g's tempo (120 BPM = 48 Hz -> 2.0s)
    assert j_gap.get_duration() == pytest.approx(s0g.get_duration() + 2.0 + s1.get_duration(), rel=1e-3)
    assert j_gap.diff(LSDJSong.from_bytes(j_gap.to_bytes())) == []

    # 1c. Occupied non-G row-0 effect on Ch0 in section 1: bridge groove preserves exact timing!
    s1_occ = _make_4ch_lsdj(120, [8, 4], row0_fx="E02")
    j_occ = concatenate_songs([s0, s1_occ], preserve_tempo=True, gap_orders=0)
    assert j_occ.get_duration() == pytest.approx(s0.get_duration() + s1_occ.get_duration(), rel=1e-4)


def test_261_2_gt2_funktempo_to_normal_tempo_and_ch1_fallback() -> None:
    # 2a. Section 0 ends in funktempo [12, 4] (last row ticks = 4), section 1 has normal tempo 4!
    g0 = GoatTrackerSong(n_channels=3, n_rows=8)
    g0.instruments.append(GoatInstrument(ad=0x09, sr=0xA0))
    g0.speed_table.append(GoatTableEntry(left=12, right=4))
    g0.set_note(0, 0, 0, "C-4", instrument=0, effect="E01")

    g1 = GoatTrackerSong(n_channels=3, n_rows=8)
    g1.instruments.append(GoatInstrument(ad=0x09, sr=0xA0))
    # Set section 1 initial tempo = 4 via slot 62 override
    while len(g1.instruments) < 63:
        g1.instruments.append(GoatInstrument())
    g1.instruments[62] = GoatInstrument(ad=4, wave_ptr=0)
    g1._sync_subsong_timing()
    # Put a non-global effect on Ch0 row 0 so F04 MUST fall back to Ch1!
    g1.set_note(0, 0, 0, "E-4", instrument=0, effect="511")
    g1.set_note(0, 0, 1, "G-4", instrument=0)

    joined = concatenate_songs([g0, g1], preserve_tempo=True)
    assert joined.get_duration() == pytest.approx(g0.get_duration() + g1.get_duration(), rel=1e-4)
    assert joined.diff(GoatTrackerSong.from_bytes(joined.to_bytes())) == []


def test_261_3_furnace_0fxx_after_groove_09xx_parity() -> None:
    # 3a. Live Furnace 0.6.8.3 parity: 0900 ([3, 6]) does NOT overwrite sub.speeds ([6, 6]);
    #     subsequent 0F08 exits groove mode and plays [6, 8] rather than [3, 8]!
    f = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6, 6])
    f.grooves.append([3, 6])
    f.set_note(0, 0, 0, "C-4")
    f.set_effect(0, 0, 0, "0900")
    f.set_effect(0, 2, 0, "0F08")
    ticks = [pr.ticks for pr in f.iter_playback_rows()]
    assert ticks == [3, 6, 6, 8, 6, 8, 6, 8]

    # 3b. Concatenating legacy non-groove 09xx + 0Fxx song with a groove song upgrades post-09xx 0Fxx cleanly!
    legacy = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6, 6])
    legacy.set_note(0, 0, 0, "C-4")
    legacy.set_effect(0, 0, 0, "0903")
    legacy.set_effect(0, 2, 0, "0F08")
    assert [pr.ticks for pr in legacy.iter_playback_rows()] == [3, 6, 3, 8, 3, 8, 3, 8]

    g_song = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6])
    g_song.grooves.append([4, 8])
    g_song.set_note(0, 0, 0, "E-4")
    g_song.set_effect(0, 0, 0, "0900")

    joined = concatenate_songs([legacy, g_song], preserve_tempo=True)
    assert joined.get_duration() == pytest.approx(legacy.get_duration() + g_song.get_duration(), rel=1e-4)


def test_261_4_furnace_high_tick_hz_and_virtual_tempo_over_255() -> None:
    # 4a. 120 Hz + 60 Hz and 60 Hz + 120 Hz (including loop wrap!)
    f120 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6], tick_hz=120.0)
    f120.set_note(0, 0, 0, "C-4")
    f60 = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6], tick_hz=60.0)
    f60.set_note(0, 0, 0, "E-4")

    j_a = concatenate_songs([f120, f60], preserve_tempo=True)
    assert j_a.get_duration() == pytest.approx(f120.get_duration() + f60.get_duration(), rel=1e-4)
    assert get_loop_info(j_a).loop_seconds == pytest.approx(f120.get_duration() + f60.get_duration(), rel=1e-4)

    j_b = concatenate_songs([f60, f120], preserve_tempo=True)
    assert j_b.get_duration() == pytest.approx(f60.get_duration() + f120.get_duration(), rel=1e-4)
    assert get_loop_info(j_b).loop_seconds == pytest.approx(f60.get_duration() + f120.get_duration(), rel=1e-4)

    # 4b. virtual_tempo_num > 255 reducible (300/150 -> 2/1) vs irreducible (257/256 -> ValueError)
    vt_hi = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6], tick_hz=60.0)
    vt_hi.subsongs[0].virtual_tempo_num = 300
    vt_hi.subsongs[0].virtual_tempo_den = 150
    vt_hi.set_note(0, 0, 0, "G-4")

    j_vt = concatenate_songs([vt_hi, f60], preserve_tempo=True)
    assert j_vt.get_duration() == pytest.approx(vt_hi.get_duration() + f60.get_duration(), rel=1e-4)
    assert get_loop_info(j_vt).loop_seconds == pytest.approx(vt_hi.get_duration() + f60.get_duration(), rel=1e-4)

    vt_coprime = FurnaceSong(chips=[FUR_CHIP_NES], n_rows=8, speeds=[6], tick_hz=60.0)
    vt_coprime.subsongs[0].virtual_tempo_num = 257
    vt_coprime.subsongs[0].virtual_tempo_den = 256
    vt_coprime.set_note(0, 0, 0, "A-4")
    with pytest.raises(ValueError, match="virtual tempo"):
        concatenate_songs([f60, vt_coprime], preserve_tempo=True)


def test_261_5_lsdj_h00_hop_padding_and_cross_version_concat() -> None:
    # 5a. H00 hop at row 4 on Ch0 (4-row chain) + 4-channel song -> Ch1..Ch3 padded to exact 4 rows!
    s_hop = LSDJSong(tempo=120)
    s_hop.set_note(0, 0, 0, "C-4", instrument=0)
    s_hop.set_effect(0, 4, 0, "H00")
    s_hop.sync_orders(subsong=0)

    s_full = _make_4ch_lsdj(120, [6, 6])
    j_hop = concatenate_songs([s_hop, s_full], preserve_tempo=True)
    assert j_hop.get_duration() == pytest.approx(s_hop.get_duration() + s_full.get_duration(), rel=1e-4)
    assert j_hop.diff(LSDJSong.from_bytes(j_hop.to_bytes())) == []

    # 5b. Cross-version LSDJ concat (v22 + v7 AND v7 + v22) must round-trip with empty diff!
    s_v22 = LSDJSong(tempo=120, format_version=22)
    s_v22._projects[0].instruments[0] = LSDJInstrument(
        name="ADSR", instrument_type="pulse", allocated=True, attack_level=15, sustain_level=13
    )
    s_v22.set_note(0, 0, 0, "C-4", instrument=0)

    s_v7 = LSDJSong(tempo=120, format_version=7)
    s_v7._projects[0].instruments[0] = LSDJInstrument(
        name="WAV7", instrument_type="wave", allocated=True, synth=1, wave=0
    )
    s_v7.set_note(0, 0, 2, "C-4", instrument=0)

    j_22_7 = concatenate_songs([s_v22, s_v7])
    assert j_22_7.diff(LSDJSong.from_bytes(j_22_7.to_bytes())) == []

    j_7_22 = concatenate_songs([s_v7, s_v22])
    assert j_7_22.format_version == 22
    assert j_7_22.diff(LSDJSong.from_bytes(j_7_22.to_bytes())) == []


def test_261_6_ftm_c00_halt_at_row0() -> None:
    # 6a. C00 at Order 1 row 0: Order 0 plays fully, Order 1 plays 0 rows (no phantom row 0 ticks!)
    f1 = FTMSong(n_rows=8)
    f1.subsongs[0].orders.append_order([1, 0, 0, 0, 0])
    f1.set_note(0, 0, 0, "C-4")
    f1.set_note(1, 0, 0, "D-4")
    f1.set_effect(1, 0, 0, "C00")

    f2 = FTMSong(n_rows=8)
    f2.set_note(0, 0, 0, "E-4")

    j1 = concatenate_songs([f1, f2], preserve_tempo=True)
    assert j1.get_duration() == pytest.approx(f1.get_duration() + f2.get_duration(), rel=1e-4)

    # 6b. C00 at Order 0 row 0: entire section 0 plays 0.0s (dropped cleanly!)
    f0 = FTMSong(n_rows=8)
    f0.set_note(0, 0, 0, "C-4")
    f0.set_effect(0, 0, 0, "C00")
    assert f0.get_duration() == 0.0

    j0 = concatenate_songs([f0, f2], preserve_tempo=True)
    assert j0.get_duration() == pytest.approx(f2.get_duration(), rel=1e-4)


def test_261_7_html_c1_del_cr_sanitization_and_cli_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    evil = "Title\r\x7f\x9b2J\x85Hello"
    cleaned_html = _esc(evil)
    assert "\r" not in cleaned_html
    assert "\x7f" not in cleaned_html
    assert "\x9b" not in cleaned_html
    assert "\x85" not in cleaned_html
    assert "Title2JHello" == cleaned_html

    cleaned_json = _safe_json_for_script({"title": evil})
    assert "\r" not in cleaned_json
    assert "\x7f" not in cleaned_json
    assert "\x9b" not in cleaned_json
    assert "\\u007f" in cleaned_json and "\\u009b" in cleaned_json

    # Full HTML report strips/escapes C1/DEL/CR everywhere
    s = FTMSong(n_rows=4)
    s.title = evil
    doc = s.to_html()
    assert "\x7f" not in doc and "\x9b" not in doc and "\x85" not in doc

    # CLI fallback exception handler sanitizes terminal escapes in stderr
    rc = cli_main(["info", "nonexistent\x1b[31m\x9b2J.fur"])
    assert rc != 0
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\x9b" not in err
