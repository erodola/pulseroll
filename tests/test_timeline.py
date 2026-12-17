"""Tests for full-simulation note-event timeline (Song.iter_note_events / NoteEvent, #85)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulseroll import (
    DMF_SYSTEM_NES_VRC7,
    EXP_FDS,
    EXP_MMC5,
    EXP_N163,
    EXP_S5B,
    EXP_VRC6,
    EXP_VRC7,
    FTM_INST_HOLD,
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    Cell,
    DMFSong,
    Effect,
    FTMSong,
    FurnaceChip,
    FurnaceSong,
    GoatOrderList,
    GoatOrderStep,
    GoatTrackerSong,
    HVLSong,
    NoteEvent,
    RADSong,
    Song,
    Track,
    VT2Song,
    get_loop_info,
    load_song,
    probe_file,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _make_all_10_songs() -> list[tuple[str, Song, str]]:
    """Return ``(label, song, expected_chip_substr)`` across all 10 supported formats."""
    fur = FurnaceSong(chips=[FurnaceChip(0x06, 5)], n_rows=8)
    fur.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    fur.set_note(0, 4, 0, "off")

    ftm = FTMSong(n_rows=8)
    ftm.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    ftm.set_note(0, 4, 0, "cut")

    ahx = AHXSong(n_rows=8)
    ahx.subsong.orders.set(0, 0, 1)
    ahx.set_note(0, 0, 0, "C-4", instrument=0)

    hvl = HVLSong(n_channels=4, n_rows=8)
    hvl.subsong.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "C-4", instrument=0)

    dmf = DMFSong(n_rows=8)
    dmf.set_note(0, 0, 0, "C-4", instrument=0, volume=127)
    dmf.set_note(0, 4, 0, "off")

    vt2 = VT2Song(n_rows=8)
    vt2.set_note(0, 0, 0, "C-4", instrument=0, volume=15)
    vt2.set_note(0, 4, 0, "off")

    gt = GoatTrackerSong(n_rows=8)
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt.set_note(0, 4, 0, "off")

    btm = BambooTrackerSong(n_rows=8)
    btm.set_note(0, 0, 0, "C-4", instrument=0, volume=0)
    btm.set_note(0, 4, 0, "off")

    rad = RADSong()
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    rad.set_note(0, 4, 0, "off")

    a2m = A2MSong(n_rows=8)
    a2m.set_note(0, 0, 0, "C-4", instrument=0)
    a2m.set_note(0, 4, 0, "off")

    return [
        ("fur", fur, "NES"),
        ("ftm", ftm, "2A03"),
        ("ahx", ahx, "Paula"),
        ("hvl", hvl, "Paula"),
        ("dmf", dmf, "YM2612"),
        ("vt2", vt2, "AY-3-8910"),
        ("goattracker", gt, "SID"),
        ("btm", btm, "YM2608"),
        ("rad", rad, "OPL3"),
        ("a2m", a2m, "OPL3"),
    ]


def test_iter_note_events_all_10_formats_basic_and_duration_agreement() -> None:
    expected_midi = {
        "fur": 72,   # NES 2A03 Pulse 1 (+12 st)
        "ftm": 72,   # NES 2A03 Pulse 1 (+12 st)
        "vt2": 58,   # Sound Tracker NoteTable=1 @ 1.75 MHz
        "a2m": 48,   # AdLib Tracker II (-12 st)
    }
    for label, song, chip_substr in _make_all_10_songs():
        dur = song.get_duration()
        events = list(song.iter_note_events())
        assert len(events) == 1, f"{label}: expected 1 event, got {events}"
        ev = events[0]
        assert isinstance(ev, NoteEvent)
        assert ev.note == "C-4"
        assert ev.midi_note == expected_midi.get(label, 60)
        assert ev.channel == 0
        assert ev.order_idx == 0
        assert ev.row == 0
        assert ev.subsong == 0
        assert ev.start_seconds == pytest.approx(0.0)
        assert ev.duration_seconds > 0.0
        assert ev.end_seconds <= dur + 1e-12
        assert ev.chip is not None and chip_substr in ev.chip, f"{label}: chip={ev.chip!r}"
        if label in ("ahx", "hvl"):
            assert ev.end_seconds == pytest.approx(dur)
            assert ev.end_reason == "song_end"
        elif label == "ftm":
            assert ev.end_reason == "note_cut"
            assert ev.end_seconds == pytest.approx(dur / 2.0)
        elif label == "rad":
            assert ev.end_reason == "key_off"
            assert ev.end_seconds == pytest.approx(dur * (4.0 / 64.0))
        else:
            assert ev.end_reason == "key_off"
            assert ev.end_seconds == pytest.approx(dur / 2.0)


def test_note_delay_note_cut_and_delayed_release_precision() -> None:
    # Furnace: 60 Hz, speed 6 => 0.1s per row, 1/60s per tick
    fur = FurnaceSong(n_rows=8)
    fur.subsong.speeds = [6]
    fur.subsong.tick_hz = 60.0
    # Row 0: Ch 0 delayed 3 ticks (ED03), Ch 1 no delay -> Ch 1 MUST be yielded before Ch 0!
    fur.set_note(0, 0, 0, "E-4", instrument=0, effect="ED03")
    fur.set_note(0, 0, 1, "C-4", instrument=0)
    # Row 1: Ch 0 cut at tick 2 (EC02) -> duration = (6 - 3) + 2 = 5 ticks
    fur.set_effect(0, 1, 0, "EC02")
    # Row 2: Ch 0 delayed past row length (ED06) -> suppressed (never triggers!)
    fur.set_note(0, 2, 0, "G-4", instrument=0, effect="ED06")
    # Row 3: Ch 1 note with same-row delayed release FC04 -> 4 ticks
    fur.set_note(0, 3, 1, "D-4", instrument=0, effect="FC04")

    events = list(fur.iter_note_events())
    assert [(e.channel, e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in events] == [
        (1, "C-4", 0, 18, "next_note"),
        (0, "E-4", 3, 5, "note_cut"),
        (1, "D-4", 18, 4, "release"),
    ]
    # Strictly monotonic start_seconds
    assert [e.start_seconds for e in events] == sorted(e.start_seconds for e in events)
    assert events[1].start_seconds == pytest.approx(3 / 60.0)
    assert events[1].duration_seconds == pytest.approx(5 / 60.0)

    # FTM: Gxx delay, Sxx cut, Lxx release, and FTM_INST_HOLD (0x41)
    ftm = FTMSong(n_rows=8)
    ftm.subsong.speeds = [6]
    ftm.set_note(0, 0, 0, "C-4", instrument=2, volume=12, effect="G02")
    ftm.set_note(0, 1, 0, "D-4", instrument=FTM_INST_HOLD, effect="S03")
    ftm.set_note(0, 2, 0, "E-4", effect="L01")
    ftm_events = list(ftm.iter_note_events())
    assert [(e.note, e.instrument, e.volume, e.start_tick, e.duration_ticks, e.end_reason) for e in ftm_events] == [
        ("C-4", 2, 12, 2, 4, "next_note"),
        ("D-4", 2, 12, 6, 3, "note_cut"),
        ("E-4", 2, 12, 12, 1, "release"),
    ]

    # BambooTracker: 0Gxx note delay & ESxx note cut
    btm = BambooTrackerSong(n_rows=8)
    btm.subsong.speeds = [6]
    btm.set_note(0, 0, 0, "A-4", instrument=1, effect="0G01")
    btm.set_effect(0, 1, 0, "ES02")
    btm_events = list(btm.iter_note_events())
    assert len(btm_events) == 1
    assert btm_events[0].start_tick == 1
    assert btm_events[0].duration_ticks == 7
    assert btm_events[0].end_reason == "note_cut"

    # A2M: &2x note delay & &3x note cut
    a2m = A2MSong(n_rows=8, speed=6, tempo=50)
    a2m.set_note(0, 0, 0, "C-4", instrument=0, effect="&22")
    a2m.set_effect(0, 0, 0, "&35", column=1)
    a2m_events = list(a2m.iter_note_events())
    assert len(a2m_events) == 1
    assert a2m_events[0].start_tick == 2
    assert a2m_events[0].duration_ticks == 3
    assert a2m_events[0].end_reason == "note_cut"


def test_legato_and_tone_portamento_continuation() -> None:
    fur = FurnaceSong(n_rows=8)
    fur.subsong.speeds = [6]
    fur.subsong.tick_hz = 60.0
    # Row 0: C-4 starts; Row 1: D-4 with 0304 (tone portamento -> continues C-4 without retrigger!)
    # Row 2: EA01 enables legato on E-4 -> continues C-4; Row 4: EA00 disables legato on G-4 -> retriggers!
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    fur.set_note(0, 1, 0, "D-4", effect="0304")
    fur.set_note(0, 2, 0, "E-4", effect="EA01")
    fur.set_note(0, 4, 0, "G-4", effect="EA00")
    fur.set_note(0, 6, 0, "off")

    events = list(fur.iter_note_events())
    assert [(e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in events] == [
        ("C-4", 0, 24, "next_note"),
        ("G-4", 24, 12, "key_off"),
    ]

    # Tone portamento on a silent channel still triggers cleanly
    fur2 = FurnaceSong(n_rows=4)
    fur2.set_note(0, 0, 0, "A-4", effect="0304")
    ev2 = list(fur2.iter_note_events())
    assert len(ev2) == 1 and ev2[0].note == "A-4"


def test_order_and_channel_transposes_ahx_and_goattracker() -> None:
    # AHX per-order transpose (+5 semitones on order 1)
    ahx = AHXSong(n_rows=4)
    ahx.subsong.orders.set(0, 0, 1)
    ahx.subsong.orders.append_order([1, 0, 0, 0], transposes=[5, 0, 0, 0])
    ahx.set_note(0, 0, 0, "C-4", instrument=0)
    events = list(ahx.iter_note_events())
    assert [(e.order_idx, e.note, e.midi_note) for e in events] == [
        (0, "C-4", 60),
        (1, "F-4", 65),
    ]

    # GoatTracker 2 sticky per-channel transpose + keyon sustain
    gt = GoatTrackerSong(n_rows=4)
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    gt.set_note(0, 2, 0, "keyon")  # +++ must NOT cut or retrigger
    gt.set_order_list(
        0,
        GoatOrderList(
            [
                GoatOrderStep(0, repeat=1, transpose=0),
                GoatOrderStep(0, repeat=1, transpose=7),
                GoatOrderStep(0, repeat=1, transpose=None),  # sticky +7!
            ],
            loop_step=3,  # halt
        ),
    )
    gt_events = list(gt.iter_note_events())
    assert [(e.order_idx, e.note, e.midi_note) for e in gt_events] == [
        (0, "C-4", 60),
        (1, "G-4", 67),
        (2, "G-4", 67),
    ]


def test_grooves_multi_loops_and_max_seconds() -> None:
    # Furnace song with intro (order 0) + groove + loop body (order 1 looping to order 1 via B01)
    fur = FurnaceSong(n_rows=4)
    fur.subsong.tick_hz = 60.0
    fur.subsong.speeds = [4, 2]  # groove: 4+2+4+2 = 12 ticks per 4-row order = 0.2s
    fur.subsong.orders.append_order([1] * fur.n_channels)
    fur.set_note(0, 0, 0, "C-4", instrument=0)  # intro note (sustains into order 1!)
    fur.set_note(1, 0, 0, "E-4", instrument=0)  # loop note
    fur.set_effect(1, 3, 0, "0B01")

    pass1_dur = fur.get_duration()
    assert pass1_dur == pytest.approx(24 / 60.0)

    ev_1 = list(fur.iter_note_events(max_loops=1))
    assert len(ev_1) == 2
    assert ev_1[0].loop_iteration == 0 and ev_1[1].end_seconds == pytest.approx(pass1_dur)

    ev_3 = list(fur.iter_note_events(max_loops=3))
    # Intro C-4 + 3 iterations of E-4
    assert len(ev_3) == 4
    assert [e.loop_iteration for e in ev_3] == [0, 0, 1, 2]
    assert ev_3[-1].end_seconds == pytest.approx((12 + 3 * 12) / 60.0)

    # max_seconds truncates cleanly
    ev_cap = list(fur.iter_note_events(max_loops=5, max_seconds=0.35))
    assert ev_cap
    assert all(e.end_seconds <= 0.35 + 1e-12 for e in ev_cap)
    assert ev_cap[-1].end_seconds == pytest.approx(0.35)
    assert ev_cap[-1].end_reason == "max_seconds"

    assert list(fur.iter_note_events(max_seconds=0.0)) == []

    # Halting song ignores max_loops > 1
    ftm = FTMSong(n_rows=8)
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    ftm.set_effect(0, 4, 0, "C00")
    assert len(list(ftm.iter_note_events(max_loops=5))) == 1

    # Validation errors
    with pytest.raises(ValueError, match="max_loops"):
        list(fur.iter_note_events(max_loops=0))
    with pytest.raises(ValueError, match="max_seconds"):
        list(fur.iter_note_events(max_seconds=-1.0))


def test_iter_note_events_real_fixtures_agreement() -> None:
    checked = 0
    for path in sorted(FIXTURES_DIR.iterdir()):
        if not path.is_file():
            continue
        if not probe_file(path).supported:
            continue
        song = load_song(path)
        for s_idx in range(song.n_subsongs):
            loop_info = get_loop_info(song, subsong=s_idx)
            events = list(song.iter_note_events(subsong=s_idx))
            prev_start = -1.0
            for ev in events:
                assert ev.start_seconds >= prev_start - 1e-12
                assert ev.duration_seconds >= 0.0
                assert ev.end_seconds <= loop_info.total_seconds + 1e-9
                assert ev.subsong == s_idx
                prev_start = ev.start_seconds
            checked += 1
    assert checked >= 10


def test_audit_regressions_timeline_all_formats() -> None:
    # 1. VT2 tone portamento uses 2-char hex codes (e.g. "30".."3F"), not "3"
    vt2 = VT2Song(n_rows=8)
    vt2.set_note(0, 0, 0, "C-4", instrument=0)
    vt2.set_note(0, 2, 0, "E-4", effect="3010")
    vt2_events = list(vt2.iter_note_events())
    assert len(vt2_events) == 1 and vt2_events[0].note == "C-4"

    # 2. FamiTracker FDS chip (canonical channel_id=19) + sticky 3xx auto-portamento
    ftm_fds = FTMSong(expansion=EXP_FDS, n_rows=8)
    ftm_fds.set_note(0, 0, 5, "C-4", instrument=0)
    fds_evs = list(ftm_fds.iter_note_events())
    assert len(fds_evs) == 1 and fds_evs[0].chip == "FDS"

    ftm_porta = FTMSong(n_rows=8)
    ftm_porta.set_note(0, 0, 0, "C-4", instrument=0)
    ftm_porta.set_note(0, 1, 0, "D-4", effect="304")  # enables sticky auto-porta -> continues C-4
    ftm_porta.set_note(0, 2, 0, "E-4")                # STILL continues C-4 because 3xx is sticky
    ftm_porta.set_note(0, 3, 0, "G-4", effect="300")  # disables sticky auto-porta -> retriggers G-4
    ftm_porta.set_note(0, 4, 0, "A-4", effect="304")  # re-enables -> continues G-4
    ftm_porta.set_note(0, 5, 0, "B-4", effect="104")  # 1xx disables auto-porta -> retriggers B-4
    assert [e.note for e in ftm_porta.iter_note_events()] == ["C-4", "G-4", "B-4"]

    # 3. DMF NES+VRC7 chip attribution (index-based, resilient to renaming), 05xx, EA..
    dmf = DMFSong(system_id=DMF_SYSTEM_NES_VRC7, n_rows=8)
    dmf.subsong.channel_names[5] = "Custom Lead"
    dmf.set_note(0, 0, 0, "C-4", instrument=0)
    dmf.set_note(0, 0, 5, "E-4", instrument=0)
    dmf.set_note(0, 2, 5, "G-4", effect="0500")  # tone porta + vol slide 0 -> continues E-4
    dmf.set_note(0, 3, 5, "A-4", effect="EA01")  # legato on -> continues E-4
    dmf.set_note(0, 4, 5, "B-4", effect=Effect("EA", None))  # EA.. == EA00 -> disables legato -> retriggers!
    dmf_evs = list(dmf.iter_note_events())
    assert [(e.channel, e.chip, e.note) for e in dmf_evs] == [
        (0, "2A03", "C-4"),
        (5, "VRC7", "E-4"),
        (5, "VRC7", "B-4"),
    ]

    # 4. Furnace missing-param effects (EA.., EC.., FC..), multi-column 0304+0300,
    # suppressed delayed EA01, and max_seconds=0.5 1-ULP float boundary
    fur = FurnaceSong(n_rows=8)
    fur.subsong.tick_hz = 60.0
    fur.subsong.speeds = [6]
    fur.subsong.effect_columns[0] = 2
    fur.set_note(0, 0, 0, "C-4", instrument=0)
    fur.set_note(0, 1, 0, "D-4", effect="EA01")                 # legato on -> continues C-4
    fur.set_note(0, 2, 0, "E-4", effect=Effect("EA", None))     # EA.. -> legato off -> retriggers E-4
    fur.set_effect(0, 3, 0, Effect("EC", None))                 # EC.. -> note cut at tick 0 of row 3
    fur.set_note(0, 4, 0, "F-4", instrument=0)
    fur.set_effect(0, 5, 0, Effect("FC", None))                 # FC.. -> release at tick 0 of row 5
    fur.set_note(0, 6, 0, "G-4", instrument=0)
    fur.set_note(0, 7, 0, "A-4", effect="0304", column=0)
    fur.set_effect(0, 7, 0, "0300", column=1)                   # rightmost 0300 overrides 0304 -> retriggers!
    fur_evs = list(fur.iter_note_events())
    assert [(e.note, e.end_reason) for e in fur_evs] == [
        ("C-4", "next_note"),
        ("E-4", "note_cut"),
        ("F-4", "release"),
        ("G-4", "next_note"),
        ("A-4", "song_end"),
    ]

    # Suppressed delayed row (ED06 >= speed 6) must NOT mutate sticky legato_on
    fur_sup = FurnaceSong(n_rows=4)
    fur_sup.subsong.speeds = [6]
    fur_sup.subsong.effect_columns[0] = 2
    fur_sup.set_note(0, 0, 0, "C-4", instrument=0)
    fur_sup.set_effect(0, 1, 0, "EA01", column=0)
    fur_sup.set_effect(0, 1, 0, "ED06", column=1)
    fur_sup.set_note(0, 2, 0, "E-4", instrument=0)
    assert [e.note for e in fur_sup.iter_note_events()] == ["C-4", "E-4"]

    # Floating-point 1-ULP boundary: 6 rows at speed 5 / 60 Hz accumulates to 0.49999999999999994 < 0.5
    fur_ulp = FurnaceSong(n_rows=10)
    fur_ulp.subsong.tick_hz = 60.0
    fur_ulp.subsong.speeds = [5]
    for r in range(10):
        fur_ulp.set_note(0, r, 0, "C-4", instrument=0)
    ulp_evs = list(fur_ulp.iter_note_events(max_seconds=0.5))
    assert len(ulp_evs) == 6
    assert all(e.duration_ticks == 5 for e in ulp_evs)

    # 5. BambooTracker 0Sxx delayed Note Release
    btm = BambooTrackerSong(n_rows=4)
    btm.subsong.speeds = [6]
    btm.set_note(0, 0, 0, "C-4", instrument=0, effect="0S02")
    btm_evs = list(btm.iter_note_events())
    assert len(btm_evs) == 1 and btm_evs[0].duration_ticks == 2 and btm_evs[0].end_reason == "release"

    # 6. AHX / HVL 300/500 tone porta + ECx note cut + EDx note delay
    hvl = HVLSong(n_channels=4, n_rows=8)
    hvl.subsong.orders.set(0, 0, 1)
    hvl.set_note(0, 0, 0, "C-4", instrument=0, effect="ED2", column=0)
    hvl.set_effect(0, 0, 0, "EC5", column=1)
    hvl.set_note(0, 1, 0, "D-4", instrument=0)
    hvl.set_note(0, 2, 0, "E-4", effect="300")
    hvl.set_note(0, 3, 0, "F-4", effect="500")
    hvl_evs = list(hvl.iter_note_events())
    assert [(e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in hvl_evs] == [
        ("C-4", 2, 3, "note_cut"),
        ("D-4", 6, 42, "song_end"),
    ]

    # 7. RAD 300/500 and A2M 300/500/G00 tone portamento continuation
    rad = RADSong()
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    rad.set_note(0, 1, 0, "D-4", effect="300")
    rad.set_note(0, 2, 0, "E-4", effect="500")
    assert [e.note for e in rad.iter_note_events()] == ["C-4"]

    a2m = A2MSong(n_rows=8)
    a2m.set_note(0, 0, 0, "C-4", instrument=0)
    a2m.set_note(0, 1, 0, "D-4", effect="300")
    a2m.set_note(0, 2, 0, "E-4", effect="500")
    a2m.set_note(0, 3, 0, "F-4", effect="G00")
    assert [e.note for e in a2m.iter_note_events()] == ["C-4"]

    # 8. GoatTracker 2 loop_iteration on last row & polyrhythmic channels
    gt_sym = GoatTrackerSong(n_rows=4)
    gt_sym.set_note(0, 0, 0, "C-4", instrument=0)
    gt_sym.set_note(0, 3, 0, "E-4", instrument=0)  # last row of order 0!
    gt_sym_evs = list(gt_sym.iter_note_events(max_loops=3))
    assert [(e.row, e.loop_iteration) for e in gt_sym_evs] == [
        (0, 0),
        (3, 0),
        (0, 1),
        (3, 1),
        (0, 2),
        (3, 2),
    ]

    # Polyrhythmic: ch0 has 1-step loop, ch1 has 2-step loop -> must NOT skip loop_iteration == 1
    gt_poly = GoatTrackerSong(n_rows=4)
    gt_poly.set_order_list(0, GoatOrderList([GoatOrderStep(0)], loop_step=0))
    gt_poly.set_order_list(1, GoatOrderList([GoatOrderStep(1), GoatOrderStep(2)], loop_step=0))
    gt_poly.set_order_list(2, GoatOrderList([GoatOrderStep(3)], loop_step=1))  # halted
    gt_poly.set_note(0, 0, 0, "C-4", instrument=0)
    gt_poly.set_note(0, 0, 1, "E-4", instrument=0)
    poly_iters = {e.loop_iteration for e in gt_poly.iter_note_events(max_loops=3)}
    assert poly_iters == {0, 1, 2}


def test_v121_timeline_delay_cut_legato_echo_and_format_controls() -> None:
    # 1. #129(1a): Suppressed delayed row (ED06 >= speed 6) must NOT fire EC02
    fur_sup = FurnaceSong(n_rows=4)
    fur_sup.subsong.speeds = [6]
    fur_sup.subsong.effect_columns[0] = 2
    fur_sup.set_note(0, 0, 0, "C-4", instrument=0)
    fur_sup.set_note(0, 1, 0, "E-4", instrument=0, effect="ED06", column=0)
    fur_sup.set_effect(0, 1, 0, "EC02", column=1)
    assert [(e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in fur_sup.iter_note_events()] == [
        ("C-4", 0, 24, "song_end"),
    ]

    # 2. #129(1b): FTM staccato G02 + S01 defers S01 to tick 2+1=3 (cuts E-4, NOT prior C-4!)
    ftm_stac = FTMSong(n_rows=4)
    ftm_stac.subsong.speeds = [6]
    ftm_stac.subsong.effect_columns[0] = 2
    ftm_stac.set_note(0, 0, 0, "C-4", instrument=0)
    ftm_stac.set_note(0, 1, 0, "E-4", instrument=0, effect="G02", column=0)
    ftm_stac.set_effect(0, 1, 0, "S01", column=1)
    assert [(e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in ftm_stac.iter_note_events()] == [
        ("C-4", 0, 8, "next_note"),
        ("E-4", 8, 1, "note_cut"),
    ]

    # 3. #129(1c): Same-tick EC00 / FC00 / S00 / L00 must NOT emit 0-tick phantom notes
    fur0 = FurnaceSong(n_rows=4)
    fur0.subsong.speeds = [6]
    fur0.set_note(0, 0, 0, "C-4", instrument=0, effect="EC00")
    assert list(fur0.iter_note_events()) == []

    # Same-tick EC00 on row 1 cuts prior C-4 cleanly without emitting a 0-tick E-4
    fur0b = FurnaceSong(n_rows=4)
    fur0b.subsong.speeds = [6]
    fur0b.set_note(0, 0, 0, "C-4", instrument=0)
    fur0b.set_note(0, 1, 0, "E-4", instrument=0, effect="EC00")
    assert [(e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in fur0b.iter_note_events()] == [
        ("C-4", 0, 6, "note_cut"),
    ]

    # 4. #129(2a): Sticky legato_on must NOT leak across loop boundaries
    ftm_leak = FTMSong(n_rows=16, speed=6, tempo=150)
    ftm_leak.set_note(0, 0, 0, "C-4", instrument=0)
    ftm_leak.set_note(0, 6, 0, "cut")
    ftm_leak.set_note(0, 12, 0, "A-4")
    ftm_leak.set_note(0, 14, 0, "B-4", effect="304")  # sticky porta ON right before wrap
    leak_evs = list(ftm_leak.iter_note_events(max_loops=2))
    assert any(e.loop_iteration == 1 and e.row == 0 and e.note == "C-4" for e in leak_evs)

    # 5. #129(2b): legato_mode="split" preserves target melody pitches with end_reason="legato" and is_legato=True
    fur_mel = FurnaceSong(n_rows=4)
    fur_mel.subsong.speeds = [6]
    fur_mel.set_note(0, 0, 0, "C-4", instrument=0)
    fur_mel.set_note(0, 1, 0, "E-4", effect="0304")
    fur_mel.set_note(0, 2, 0, "G-4", effect="0304")
    fur_mel.set_note(0, 3, 0, "off")
    assert [e.note for e in fur_mel.iter_note_events(legato_mode="merge")] == ["C-4"]
    split_evs = list(fur_mel.iter_note_events(legato_mode="split"))
    assert [(e.note, e.is_legato, e.end_reason, e.duration_ticks) for e in split_evs] == [
        ("C-4", False, "legato", 6),
        ("E-4", True, "legato", 6),
        ("G-4", True, "key_off", 6),
    ]
    with pytest.raises(ValueError, match="legato_mode"):
        list(fur_mel.iter_note_events(legato_mode="invalid"))  # type: ignore[arg-type]

    # 6. #129(3): Echo-buffer notes on repo fixtures btm_v161_standard.btm and zerocc_echo_s5b.0cc
    btm_fix = load_song(FIXTURES_DIR / "btm_v161_standard.btm")
    btm_ch0 = [(e.row, e.note, e.midi_note) for e in btm_fix.iter_note_events() if e.channel == 0]
    assert btm_ch0 == [(0, "C-4", 60), (8, "C-4", 60), (0, "E-4", 64)]

    occ_fix = load_song(FIXTURES_DIR / "zerocc_echo_s5b.0cc")
    assert list(occ_fix.iter_note_events()) == []

    # Echo buffer slot ^1 recalls the second-most-recent pitch note
    ftm_echo = FTMSong(n_rows=4)
    ftm_echo.set_note(0, 0, 0, "C-4", instrument=0)
    ftm_echo.set_note(0, 1, 0, "E-4", instrument=0)
    ftm_echo.set_note(0, 2, 0, "^1")
    assert [(e.note, e.midi_note) for e in ftm_echo.iter_note_events()] == [
        ("C-4", 72),
        ("E-4", 76),
        ("C-4", 72),
    ]

    # 7. #129(4): GT2 300 tied note, FTM Qxy/Rxy cancelling sticky 3xx, Furnace E7xx, AHX/HVL EC0 no-op
    gt300 = GoatTrackerSong(n_rows=4)
    gt300.set_note(0, 0, 0, "C-4", instrument=0)
    gt300.set_note(0, 1, 0, "E-4", effect="300")
    gt300.set_note(0, 2, 0, "G-4", effect="310")
    assert [e.note for e in gt300.iter_note_events()] == ["C-4"]
    assert [e.note for e in gt300.iter_note_events(legato_mode="split")] == ["C-4", "E-4", "G-4"]

    ftm_qr = FTMSong(n_rows=6)
    ftm_qr.set_note(0, 0, 0, "C-4", instrument=0)
    ftm_qr.set_note(0, 1, 0, "D-4", effect="304")
    ftm_qr.set_note(0, 2, 0, "E-4", effect="Q12")  # cancels sticky 3xx -> retriggers!
    ftm_qr.set_note(0, 3, 0, "F-4", effect="304")
    ftm_qr.set_note(0, 4, 0, "G-4", effect="R12")  # cancels sticky 3xx -> retriggers!
    assert [e.note for e in ftm_qr.iter_note_events()] == ["C-4", "E-4", "G-4"]

    fur_e7 = FurnaceSong(n_rows=4)
    fur_e7.subsong.speeds = [6]
    fur_e7.set_note(0, 0, 0, "C-4", instrument=0, effect="E703")
    e7_evs = list(fur_e7.iter_note_events())
    assert len(e7_evs) == 1 and e7_evs[0].duration_ticks == 3 and e7_evs[0].end_reason == "release"

    ahx_ec0 = AHXSong(n_rows=4)
    ahx_ec0.orders.set(0, 0, 1)
    ahx_ec0.set_note(0, 0, 0, "C-4", instrument=0, effect="EC0")  # EC0 is a no-op in AHX/HVL!
    ec0_evs = list(ahx_ec0.iter_note_events())
    assert len(ec0_evs) == 1 and ec0_evs[0].duration_ticks == 24 and ec0_evs[0].end_reason == "song_end"

    # 8. #132(4): VT2 TurboSound dual-chip merges Chip 1 (ch 0..2) and Chip 2 (ch 3..5)
    ts = load_song(FIXTURES_DIR / "vt2_turbosound_dual.vt2")
    assert isinstance(ts, VT2Song) and ts.is_turbosound
    ts_evs = list(ts.iter_note_events())
    assert [(e.channel, e.chip, e.note) for e in ts_evs] == [
        (0, "AY-3-8910 #1", "C-4"),
        (3, "AY-3-8910 #2", "G-4"),
    ]
    ts_ch1_only = list(ts.iter_note_events(include_second_chip=False))
    assert [(e.channel, e.chip, e.note) for e in ts_ch1_only] == [(0, "AY-3-8910 #1", "C-4")]

    # 9. #133(3): Note-less rows carrying EA01/vol/inst memory, release/macro_release cells,
    # max_seconds edge paths, isolated DMF/BTM controls, and all FTM expansion chip names
    fur_mem = FurnaceSong(n_rows=6)
    fur_mem.subsong.speeds = [6]
    fur_mem.subsong.tick_hz = 60.0
    fur_mem.set_cell(0, 0, 0, instrument=3, volume=12, effects=["EA01"])  # note-less state memory
    fur_mem.set_note(0, 1, 0, "C-4")                                   # inherits inst=3, vol=12
    fur_mem.set_note(0, 2, 0, "E-4")                                   # continues because EA01 was on row 0
    fur_mem.set_note(0, 3, 0, "release")
    fur_mem.set_note(0, 4, 0, "G-4")
    fur_mem.set_note(0, 5, 0, "macro_release")
    mem_evs = list(fur_mem.iter_note_events())
    assert [(e.note, e.instrument, e.volume, e.end_reason) for e in mem_evs] == [
        ("C-4", 3, 12, "release"),
        ("G-4", 3, 12, "release"),
    ]

    # max_seconds hitting row_start >= sec_limit AND suppressing a delayed sub-row note
    fur_ms = FurnaceSong(n_rows=4)
    fur_ms.subsong.tick_hz = 60.0
    fur_ms.subsong.speeds = [6]  # 0.1s per row
    fur_ms.set_note(0, 0, 0, "C-4", instrument=0)
    fur_ms.set_note(0, 0, 1, "E-4", instrument=0, effect="ED04")  # starts at 4/60 = 0.0667s
    fur_ms.set_note(0, 1, 0, "G-4", instrument=0)                 # starts at 0.1s
    cap_evs = list(fur_ms.iter_note_events(max_seconds=0.05))
    assert [(e.note, e.end_reason) for e in cap_evs] == [("C-4", "max_seconds")]
    cap_row1 = list(fur_ms.iter_note_events(max_seconds=0.1))
    assert [e.note for e in cap_row1] == ["C-4", "E-4"]

    # DMF EDxx/ECxx/03xx & BambooTracker 03xx in isolation
    dmf_ctl = DMFSong(n_rows=4, tick_time_1=6, tick_time_2=6)
    dmf_ctl.subsong.effect_columns[0] = 2
    dmf_ctl.set_note(0, 0, 0, "C-4", instrument=0, effect="ED01", column=0)
    dmf_ctl.set_effect(0, 0, 0, "EC03", column=1)  # deferred to tick 1+3=4 -> dur 3
    dmf_ctl.set_note(0, 1, 0, "D-4", instrument=0)
    dmf_ctl.set_note(0, 2, 0, "E-4", effect="0304")
    assert [(e.note, e.start_tick, e.duration_ticks, e.end_reason) for e in dmf_ctl.iter_note_events()] == [
        ("C-4", 1, 3, "note_cut"),
        ("D-4", 6, 18, "song_end"),
    ]

    btm_p = BambooTrackerSong(n_rows=4)
    btm_p.set_note(0, 0, 0, "C-4", instrument=0)
    btm_p.set_note(0, 1, 0, "E-4", effect="0304")
    assert [e.note for e in btm_p.iter_note_events()] == ["C-4"]

    # All FTM expansion chip attributions (VRC6, MMC5, N163, VRC7, S5B)
    for exp_flag, expected_chip in (
        (EXP_VRC6, "VRC6"),
        (EXP_MMC5, "MMC5"),
        (EXP_N163, "N163"),
        (EXP_VRC7, "VRC7"),
        (EXP_S5B, "S5B"),
    ):
        s_exp = FTMSong(expansion=exp_flag, n163_channels=2 if exp_flag == EXP_N163 else 0, n_rows=4)
        s_exp.set_note(0, 0, 5, "C-4", instrument=0)
        evs_exp = list(s_exp.iter_note_events())
        assert len(evs_exp) == 1 and evs_exp[0].chip == expected_chip

    # GoatTracker halting+looping mix (#130 item 1)
    gt_mix = GoatTrackerSong()
    gt_mix.subsongs[0].tracks[0][0] = Track(2)
    gt_mix.subsongs[0].tracks[0][1] = Track(20)
    gt_mix.subsongs[0].tracks[0][2] = Track(2)
    gt_mix.subsongs[0].tracks[0][0].set_cell(0, Cell("C-4", 1))
    gt_mix.subsongs[0].tracks[0][1].set_cell(0, Cell("G-4", 1))
    gt_mix.order_lists[0][0].steps, gt_mix.order_lists[0][0].loop_step = [GoatOrderStep(0)], 0
    gt_mix.order_lists[0][1].steps, gt_mix.order_lists[0][1].loop_step = [GoatOrderStep(1)], 1
    gt_mix.order_lists[0][2].steps, gt_mix.order_lists[0][2].loop_step = [GoatOrderStep(2)], 1
    for ml in (1, 2, 3, 5):
        mix_evs = list(gt_mix.iter_note_events(max_loops=ml))
        assert sorted({e.loop_iteration for e in mix_evs}) == list(range(ml))
        assert len(mix_evs) == 11 + ml  # 10 intro C-4 + 1 G-4 + ml steady-state C-4 loops


def test_v122_timeline_and_vt2_turbosound_regressions() -> None:
    # 1. #135(1): Loop-boundary entry_legato must NOT resurrect intro-only legato disabled in loop body
    fur = FurnaceSong(n_rows=4, speeds=(6,))
    fur.orders.append_order([1] + [0] * (fur.n_channels - 1))
    fur.set_cell(0, 0, 0, note="A-3", instrument=0, effects=[Effect("EA", 1)])  # intro turns legato ON
    fur.set_cell(1, 0, 0, note="C-4", instrument=0)                            # loop start
    fur.set_cell(1, 1, 0, effects=[Effect("EA", 0)])                           # loop turns legato OFF
    fur.set_cell(1, 2, 0, note="D-4", instrument=0)
    fur.set_cell(1, 3, 0, effects=[Effect("0B", 1)])
    merge_evs = list(fur.iter_note_events(max_loops=2, legato_mode="merge"))
    assert [(e.loop_iteration, e.order_idx, e.row, e.note) for e in merge_evs] == [
        (0, 0, 0, "A-3"),
        (0, 1, 2, "D-4"),
        (1, 1, 0, "C-4"),
        (1, 1, 2, "D-4"),
    ]
    split_evs = list(fur.iter_note_events(max_loops=2, legato_mode="split"))
    iter1_c4 = [e for e in split_evs if e.loop_iteration == 1 and e.order_idx == 1 and e.row == 0]
    assert len(iter1_c4) == 1 and iter1_c4[0].is_legato is False

    # Same reproducer on FamiTracker 304 (intro) -> 300 (loop)
    ftm_leg = FTMSong(n_rows=4, speed=6, tempo=150)
    ftm_leg.orders.append_order([1] + [0] * (ftm_leg.n_channels - 1))
    ftm_leg.set_cell(0, 0, 0, note="A-3", instrument=0, effects=[Effect("3", 4)])
    ftm_leg.set_cell(1, 0, 0, note="C-4", instrument=0)
    ftm_leg.set_cell(1, 1, 0, effects=[Effect("3", 0)])
    ftm_leg.set_cell(1, 2, 0, note="D-4", instrument=0)
    ftm_leg.set_cell(1, 3, 0, effects=[Effect("B", 1)])
    ftm_merge = list(ftm_leg.iter_note_events(max_loops=2, legato_mode="merge"))
    assert any(e.loop_iteration == 1 and e.order_idx == 1 and e.row == 0 and e.note == "C-4" for e in ftm_merge)
    ftm_split = list(ftm_leg.iter_note_events(max_loops=2, legato_mode="split"))
    ftm_i1_c4 = [e for e in ftm_split if e.loop_iteration == 1 and e.order_idx == 1 and e.row == 0]
    assert len(ftm_i1_c4) == 1 and ftm_i1_c4[0].is_legato is False

    # 2. #135(2): 0CC/Dn-FTM echo buffer pushes & recalls cut and release (BambooTracker stays pitch-only)
    ftm_echo = FTMSong(n_rows=6, variant="0cc")
    ftm_echo.set_cell(0, 0, 0, note="C-4", instrument=0)
    ftm_echo.set_cell(0, 1, 0, note="cut")
    ftm_echo.set_cell(0, 2, 0, note="E-4", instrument=0)
    ftm_echo.set_cell(0, 3, 0, note="^1")  # recalls cut -> cuts E-4!
    ftm_echo.set_cell(0, 4, 0, note="G-4", instrument=0)
    ftm_echo.set_cell(0, 5, 0, note="release")
    assert [(e.row, e.note, e.end_reason) for e in ftm_echo.iter_note_events()] == [
        (0, "C-4", "note_cut"),
        (2, "E-4", "note_cut"),
        (4, "G-4", "release"),
    ]

    ftm_rel_echo = FTMSong(n_rows=4, variant="0cc")
    ftm_rel_echo.set_cell(0, 0, 0, note="C-4", instrument=0)
    ftm_rel_echo.set_cell(0, 1, 0, note="release")
    ftm_rel_echo.set_cell(0, 2, 0, note="E-4", instrument=0)
    ftm_rel_echo.set_cell(0, 3, 0, note="^1")  # recalls release -> releases E-4!
    assert [(e.row, e.note, e.end_reason) for e in ftm_rel_echo.iter_note_events()] == [
        (0, "C-4", "release"),
        (2, "E-4", "release"),
    ]

    # 3. #137: VT2 TurboSound dual-chip start_order validation/omission, horizon sync, get_duration/get_loop_info
    vt1 = VT2Song(n_rows=4, speed=6)  # 24t / 50Hz = 0.48s per order
    vt1.orders.append_order([1, 1, 1])
    vt1.orders.append_order([2, 2, 2])
    vt1.set_cell(0, 0, 0, note="C-4", instrument=0)
    vt1.set_cell(2, 0, 0, note="E-4", instrument=0)

    vt2 = VT2Song(n_rows=4, speed=3)  # 12t / 50Hz = 0.24s (1 order only)
    vt2.set_cell(0, 0, 0, note="G-5", instrument=0)
    vt1.second_chip = vt2

    # Invalid start_order raises consistent TypeError (not raw '<' comparison TypeError)
    with pytest.raises(TypeError, match="start_order"):
        list(vt1.iter_note_events(start_order="bad"))  # type: ignore[arg-type]

    # Out-of-range start_order for shorter Chip 2 omits Chip 2 instead of rewinding to order 0
    evs_so2 = list(vt1.iter_note_events(start_order=2))
    assert all(e.channel < 3 for e in evs_so2)
    assert [(e.channel, e.order_idx, e.note) for e in evs_so2[:1]] == [(0, 2, "E-4")]

    # Synchronized horizon under max_seconds: Chip 1 = 0.48s, Chip 2 = 0.24s, max_seconds = 0.40s
    vt_a = VT2Song(n_rows=4, speed=6)  # 0.48s
    vt_a.set_cell(0, 0, 0, note="C-4", instrument=0)
    vt_b = VT2Song(n_rows=4, speed=3)  # 0.24s
    vt_b.set_cell(0, 0, 0, note="G-5", instrument=0)
    vt_a.second_chip = vt_b
    sync_evs = list(vt_a.iter_note_events(max_loops=1, max_seconds=0.40))
    ch2_evs = [e for e in sync_evs if e.channel == 3]
    assert len(ch2_evs) == 2
    assert ch2_evs[-1].end_seconds == pytest.approx(0.40)

    # Longer Chip 2 dominates get_duration() & get_loop_info() and syncs Chip 1 in iter_note_events()
    vt_short = VT2Song(n_rows=4, speed=3, int_freq=50_000)  # 0.24s
    vt_short.set_cell(0, 0, 0, note="C-4", instrument=0)
    vt_long = VT2Song(n_rows=16, speed=6, int_freq=50_000)  # 1.92s
    vt_long.set_cell(0, 0, 0, note="A-4", instrument=0)
    vt_short.second_chip = vt_long
    assert vt_short.get_duration() == pytest.approx(1.92)
    ts_li = get_loop_info(vt_short)
    assert ts_li.total_seconds == pytest.approx(1.92)
    ts_all = list(vt_short.iter_note_events(max_loops=1))
    assert max(e.end_seconds for e in ts_all if e.channel == 0) == pytest.approx(1.92)
    assert max(e.end_seconds for e in ts_all if e.channel == 3) == pytest.approx(1.92)

    # Empty Chip 1 + non-empty Chip 2
    vt_empty1 = VT2Song(n_rows=4, speed=3, int_freq=50_000)
    vt_empty1.subsong.orders._rows.clear()
    vt_empty1.second_chip = vt_long
    assert vt_empty1.get_duration() == pytest.approx(1.92)
    assert get_loop_info(vt_empty1).total_seconds == pytest.approx(1.92)

    # 4. #139(4): out-of-range start_order on iter_note_events() and 0-order song
    with pytest.raises(ValueError, match="start_order"):
        list(fur.iter_note_events(start_order=99))
    fur_zero = FurnaceSong(n_rows=4)
    fur_zero.subsong.orders._rows.clear()
    with pytest.raises(ValueError, match="start_order"):
        list(fur_zero.iter_note_events(start_order=1))
    assert list(fur_zero.iter_note_events(start_order=0)) == []


# ---------------------------------------------------------------------------
# Regressions folded from v1.6.4 (#219) + #224 hardware pitch parity
# ---------------------------------------------------------------------------


from pulseroll import (  # noqa: E402
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_PCE,
    DMF_SYSTEM_SMS,
    LSDJInstrument,
    LSDJSong,
    UGESong,
)
from pulseroll.formats.furnace.chips import FUR_CHIP_SN76489, FUR_CHIP_T6W28  # noqa: E402


# regression #219, #224
def test_219_cross_format_hardware_pitch_parity() -> None:
    # 1. SN76489 (+24 st) on Furnace & DMF
    fur_sn = FurnaceSong(chips=[FurnaceChip(chip_id=0x03, channels=4)], n_rows=8)
    fur_sn.set_note(0, 0, 0, "A-4")  # 1747.82 Hz = ISO A6 = MIDI 93
    assert list(fur_sn.iter_note_events())[0].midi_note == 93

    dmf_gen = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8)
    dmf_gen.set_note(0, 0, 6, "D-2")  # exception.vgm: 293.60 Hz = MIDI 62
    dmf_gen.set_note(0, 1, 6, "G-1")  # exception.vgm: 195.90 Hz = MIDI 55
    assert [e.midi_note for e in dmf_gen.iter_note_events()] == [62, 55]

    dmf_sms = DMFSong(system_id=DMF_SYSTEM_SMS, n_rows=8)
    dmf_sms.set_note(0, 0, 0, "A-4")
    assert list(dmf_sms.iter_note_events())[0].midi_note == 93

    # 2. NES 2A03 Pulse (+12 st) vs Triangle (0 st), VRC6 (+12 st), MMC5 (+12 st), FDS (-12 st)
    ftm = FTMSong(n_rows=8, expansion=EXP_VRC6 | EXP_MMC5 | EXP_FDS)
    ftm.set_note(0, 0, 0, "A-4")   # 2A03 Pulse 1 -> 81
    ftm.set_note(0, 0, 2, "A-4")   # 2A03 Triangle -> 69
    for ch, cid in enumerate(ftm.channel_ids):
        if cid in (5, 7, 8, 19):
            ftm.set_note(0, 0, ch, "A-4")
    by_cid = {ftm.channel_ids[e.channel]: e.midi_note for e in ftm.iter_note_events()}
    assert by_cid[0] == 81   # 2A03 Pulse 1
    assert by_cid[2] == 69   # 2A03 Triangle
    assert by_cid[5] == 81   # VRC6 Pulse 1
    assert by_cid[7] == 81   # VRC6 Saw
    assert by_cid[8] == 81   # MMC5 Pulse 1
    assert by_cid[19] == 57  # FDS (-12 st)

    fur_nes = FurnaceSong(
        chips=[FurnaceChip(0x06, 5), FurnaceChip(0x8A, 1), FurnaceChip(0x05, 6)],
        n_rows=8,
    )
    fur_nes.set_note(0, 0, 0, "A-4")  # NES Pulse 1 -> 81
    fur_nes.set_note(0, 0, 2, "A-4")  # NES Triangle -> 69
    fur_nes.set_note(0, 0, 5, "A-4")  # Furnace FDS (+12 st; A-4 = 880 Hz) -> 81
    fur_nes.set_note(0, 0, 6, "A-4")  # PC Engine HuC6280 -> 81
    by_ch = {e.channel: e.midi_note for e in fur_nes.iter_note_events()}
    assert by_ch == {0: 81, 2: 69, 5: 81, 6: 81}

    dmf_pce = DMFSong(system_id=DMF_SYSTEM_PCE, n_rows=8)
    dmf_pce.set_note(0, 0, 0, "A-4")
    assert list(dmf_pce.iter_note_events())[0].midi_note == 81

    dmf_fds = DMFSong(system_id=DMF_SYSTEM_NES_FDS, n_rows=8)
    dmf_fds.set_note(0, 0, 0, "A-4")
    dmf_fds.set_note(0, 0, 2, "A-4")
    dmf_fds.set_note(0, 0, 5, "A-4")
    assert {e.channel: e.midi_note for e in dmf_fds.iter_note_events()} == {0: 81, 2: 69, 5: 81}

    # 3. Game Boy Wave CH3 (-12 st) across all 4 GB formats
    fur_gb = FurnaceSong(chips=[FurnaceChip(0x04, 4)], n_rows=8)
    fur_gb.set_note(0, 0, 0, "A-4")  # Pulse 1 -> 69
    fur_gb.set_note(0, 0, 2, "A-4")  # Wave CH3 -> 57
    assert {e.channel: e.midi_note for e in fur_gb.iter_note_events()} == {0: 69, 2: 57}

    dmf_gb = DMFSong(system_id=DMF_SYSTEM_GB, n_rows=8)
    dmf_gb.set_note(0, 0, 0, "A-4")
    dmf_gb.set_note(0, 0, 2, "A-4")
    assert {e.channel: e.midi_note for e in dmf_gb.iter_note_events()} == {0: 69, 2: 57}

    uge = UGESong(title="GBWave")
    uge.set_cell(0, 0, 0, note="A-5", instrument=0)  # Pulse 1 -> 69
    uge.set_cell(0, 0, 2, note="A-5", instrument=0)  # Wave CH3 -> 57
    assert {e.channel: e.midi_note for e in uge.iter_note_events()} == {0: 69, 2: 57}

    lsdj = LSDJSong(name="WAVEFFT")
    lsdj.set_song_chain(0, 0, 0)
    lsdj.set_song_chain(0, 2, 1)
    lsdj.set_chain_step(0, 0, 0)
    lsdj.set_chain_step(1, 0, 1)
    lsdj.instruments[0] = LSDJInstrument(name="PU", instrument_type="pulse")
    lsdj.instruments[1] = LSDJInstrument(name="WV", instrument_type="wave")
    lsdj.set_cell(0, 0, 0, note="A-5", instrument=0)  # PU1 A-5 = 439.92 Hz -> MIDI 69
    lsdj.set_cell(0, 0, 2, note="A-5", instrument=1)  # WAV A-5 = 219.87 Hz -> MIDI 57
    lsdj.set_cell(0, 1, 2, note="C-5", instrument=1)  # WAV C-5 = 130.71 Hz -> MIDI 48
    lsdj_evs = [(e.channel, e.note, e.midi_note) for e in lsdj.iter_note_events()]
    assert lsdj_evs == [(0, "A-5", 69), (2, "A-5", 57), (2, "C-5", 48)]

    # 4. AdLib Tracker II (-12 st on every note: C-1=12, C-5=60, A-5=69)
    a2m = A2MSong(n_rows=8)
    a2m.set_note(0, 0, 0, "C-1")
    a2m.set_note(0, 1, 0, "C-5")
    a2m.set_note(0, 2, 0, "A-5")
    assert [e.midi_note for e in a2m.iter_note_events()] == [12, 60, 69]

    # 5. VT2 ChipFreq and NoteTable (ASM=2 @ 1.75MHz -> A-4=69; @ 894,887 Hz -> 57; Sound Tracker=1 -> 67)
    vt_asm = VT2Song(n_rows=8, note_table=2, chip_freq=1_750_000)
    vt_asm.set_note(0, 0, 0, "A-4", instrument=0)
    assert list(vt_asm.iter_note_events())[0].midi_note == 69

    vt_low = VT2Song(n_rows=8, note_table=2, chip_freq=894_887)
    vt_low.set_note(0, 0, 0, "A-4", instrument=0)
    assert list(vt_low.iter_note_events())[0].midi_note == 57

    vt_st = VT2Song(n_rows=8, note_table=1, chip_freq=1_750_000)
    vt_st.set_note(0, 0, 0, "A-4", instrument=0)
    assert list(vt_st.iter_note_events())[0].midi_note == 67


# regression #224
def test_224_t6w28_and_sn76489_noise_pitch_parity() -> None:
    # 1. Furnace T6W28 (0xBF) has NO +24 st shift (A-4 = 440.37 Hz = MIDI 69)
    fur_ngp = FurnaceSong(chips=[FurnaceChip(chip_id=FUR_CHIP_T6W28, channels=4)], n_rows=8)
    fur_ngp.set_note(0, 0, 0, "A-4")
    fur_ngp.set_note(0, 0, 3, "A-4")  # Noise
    assert {e.channel: e.midi_note for e in fur_ngp.iter_note_events()} == {0: 69, 3: 69}

    # 2. SN76489 +24 st applies ONLY to tone channels (0..2), NOT Noise (ch 3 / ch 9 / ch 12)
    fur_sn = FurnaceSong(chips=[FurnaceChip(chip_id=FUR_CHIP_SN76489, channels=4)], n_rows=8)
    fur_sn.set_note(0, 0, 0, "A-4")  # Tone -> 69 + 24 = 93
    fur_sn.set_note(0, 0, 3, "C-8")  # Noise -> 108 (NOT 132 -> None!)
    assert {e.channel: e.midi_note for e in fur_sn.iter_note_events()} == {0: 93, 3: 108}

    dmf_gen = DMFSong(system_id=DMF_SYSTEM_GENESIS, n_rows=8)
    dmf_gen.set_note(0, 0, 6, "A-4")  # PSG tone -> 93
    dmf_gen.set_note(0, 0, 9, "C-8")  # PSG noise -> 108
    assert {e.channel: e.midi_note for e in dmf_gen.iter_note_events()} == {6: 93, 9: 108}

    dmf_ext = DMFSong(system_id=DMF_SYSTEM_GENESIS_EXT, n_rows=8)
    dmf_ext.set_note(0, 0, 9, "A-4")   # PSG tone -> 93
    dmf_ext.set_note(0, 0, 12, "C-8")  # PSG noise -> 108
    assert {e.channel: e.midi_note for e in dmf_ext.iter_note_events()} == {9: 93, 12: 108}

    dmf_sms = DMFSong(system_id=DMF_SYSTEM_SMS, n_rows=8)
    dmf_sms.set_note(0, 0, 0, "A-4")  # Tone -> 93
    dmf_sms.set_note(0, 0, 3, "C-8")  # Noise -> 108
    assert {e.channel: e.midi_note for e in dmf_sms.iter_note_events()} == {0: 93, 3: 108}
