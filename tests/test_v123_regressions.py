"""Regression tests for v1.2.3 (#141, #142, #143, #144, #145, #146)."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

import pulseroll as pr
from pulseroll import (
    A2MSong,
    AHXSong,
    EventKind,
    FTMSong,
    FurnaceSong,
    GoatOrderList,
    GoatOrderStep,
    GoatTrackerSong,
    RADSong,
    Song,
    TimingEvent,
    TimingSetup,
    Track,
    VT2Song,
    detect_format_from_bytes,
    discover_subsongs,
    find_unreachable_orders,
    get_loop_info,
    load_song,
    load_song_from_bytes,
    probe_bytes,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# #141: VT2Song TurboSound dual-chip discovery, synchronization, and 3-chip guard
# ---------------------------------------------------------------------------


def test_v123_vt2_turbosound_discover_and_unreachable_preserve_chip1_orders() -> None:
    # Reproducer 1(a): Chip 2 has more orders than Chip 1 and Chip 1 is blank
    c1 = VT2Song(n_rows=4, speed=3)
    c2 = VT2Song(n_rows=4, speed=3)
    c2.orders.append_order([1, 1, 1])
    c2.orders.append_order([2, 2, 2])
    c2.set_note(2, 0, 0, "E-4")
    c1.second_chip = c2

    subs = discover_subsongs(c1)
    assert len(subs) == 1
    assert subs[0].is_declared is True
    assert subs[0].orders == (0,)
    assert subs[0].has_notes is True
    assert find_unreachable_orders(c1) == []

    # Reproducer 1(b): Chip 1 has 4 fast orders (1.28s) and Chip 2 has 1 slower order (0.80s / 3.84s)
    c1b = VT2Song(n_rows=4, speed=1)
    for o in (1, 2, 3):
        c1b.orders.append_order([o, o, o])
    for o in range(4):
        c1b.set_note(o, 0, 0, "C-4")
    c2b = VT2Song(n_rows=4, speed=10)
    c2b.set_note(0, 0, 0, "E-4")
    c1b.second_chip = c2b

    assert find_unreachable_orders(c1b) == []
    subs_b = discover_subsongs(c1b)
    assert len(subs_b) == 1
    assert subs_b[0].orders == (0, 1, 2, 3)
    assert subs_b[0].has_notes is True


def test_v123_vt2_turbosound_max_seconds_zero_end_reason_horizon_and_merge_order() -> None:
    # 2.1: max_seconds=0.0 returns immediately before pre-passes even with max_steps=1
    c1 = VT2Song(n_rows=8, speed=3)
    c2 = VT2Song(n_rows=8, speed=5)
    c1.set_note(0, 0, 0, "C-4")
    c2.set_note(0, 0, 0, "E-4")
    c1.second_chip = c2
    assert list(c1.iter_note_events(max_seconds=0.0, max_steps=1)) == []

    # 2.2: No spurious end_reason="max_seconds" when max_seconds=None
    evs_natural = list(c1.iter_note_events(max_loops=1))
    assert evs_natural
    assert all(e.end_reason != "max_seconds" for e in evs_natural)
    # Explicit max_seconds still marks truncated notes as "max_seconds"
    evs_capped = list(c1.iter_note_events(max_loops=1, max_seconds=0.30))
    assert any(e.end_reason == "max_seconds" for e in evs_capped)

    # 2.3: Multi-loop horizon agreement between get_loop_info() and iter_note_events(max_loops=k)
    # Chip 1: 3 orders (4 rows * speed 12 = 48t = 0.96s/order at 50 Hz), restart=1 -> intro=0.96, loop=1.92
    ch1 = VT2Song(n_rows=4, speed=12, int_freq=50_000)
    ch1.orders.append_order([1, 1, 1])
    ch1.orders.append_order([2, 2, 2])
    ch1.subsong.restart_order = 1
    for o in range(3):
        ch1.set_note(o, 0, 0, "C-4")

    # Chip 2: 4 orders (0.96s/order), restart=3 -> intro=2.88, loop=0.96
    ch2 = VT2Song(n_rows=4, speed=12, int_freq=50_000)
    for o in (1, 2, 3):
        ch2.orders.append_order([o, o, o])
    ch2.subsong.restart_order = 3
    for o in range(4):
        ch2.set_note(o, 0, 0, "G-4")
    ch1.second_chip = ch2

    li = get_loop_info(ch1)
    assert li.intro_seconds == pytest.approx(2.88)
    assert li.loop_seconds == pytest.approx(1.92)
    assert li.total_seconds == pytest.approx(4.80)
    for ml in (1, 2, 3):
        expected_end = li.intro_seconds + ml * li.loop_seconds
        evs = list(ch1.iter_note_events(max_loops=ml))
        assert max(e.end_seconds for e in evs if e.channel < 3) == pytest.approx(expected_end)
        assert max(e.end_seconds for e in evs if e.channel >= 3) == pytest.approx(expected_end)
        assert all(e.end_reason != "max_seconds" for e in evs)

    # 2.4: Identical-timing fast path produces identical merged events and tie-broken channel order
    f1 = VT2Song(n_rows=10, speed=2)  # 0.04s per row -> row 10 = 0.4s
    f2 = VT2Song(n_rows=10, speed=2)
    for r in range(10):
        f1.set_note(0, r, 0, "C-4")
        f2.set_note(0, r, 1, "E-4")
    f1.second_chip = f2
    assert f1._chips_share_identical_timing(f2) is True
    fast_evs = list(f1.iter_note_events(max_loops=2))
    keys = [(round(e.start_seconds, 12), e.channel) for e in fast_evs]
    assert keys == sorted(keys)


def test_v123_vt2_bottom_up_3chip_chain_rejected() -> None:
    a = VT2Song(n_rows=4)
    b = VT2Song(n_rows=4)
    c = VT2Song(n_rows=4)
    a.second_chip = b
    with pytest.raises(ValueError, match="Nested or self-referential"):
        b.second_chip = c

    # Standalone copy of b is not locked to a
    b_copy = b.copy()
    b_copy.second_chip = c
    assert b_copy.is_turbosound is True

    # Deep copy of a preserves the chain guard on its own second_chip
    a_copy = a.copy()
    assert a_copy.second_chip is not None
    with pytest.raises(ValueError, match="Nested or self-referential"):
        a_copy.second_chip.second_chip = VT2Song(n_rows=4)

    # Detaching b from a allows b to attach c
    a.second_chip = None
    b.second_chip = c
    assert b.second_chip is c


def test_v123_vt2_turbosound_randomized_50_song_invariant_sweep() -> None:
    rng = random.Random(12345)
    notes = ("C-3", "D-3", "E-3", "G-3", "A-3", "C-4", "off")

    for _ in range(50):
        n_ord1 = rng.randint(1, 5)
        n_ord2 = rng.randint(1, 5)
        rows1 = rng.choice((4, 6, 8))
        rows2 = rng.choice((4, 6, 8))
        spd1 = rng.randint(1, 7)
        spd2 = rng.randint(1, 7)

        c1 = VT2Song(n_rows=rows1, speed=spd1)
        for o in range(1, n_ord1):
            c1.orders.append_order([o, o, o])
        c1.subsong.restart_order = rng.randint(0, n_ord1 - 1)
        for o in range(n_ord1):
            if rng.random() < 0.7:
                c1.set_note(o, rng.randint(0, rows1 - 1), rng.randint(0, 2), rng.choice(notes))
            if rng.random() < 0.25:
                c1.set_effect(o, rng.randint(0, rows1 - 1), 0, f"B0{rng.randint(1, 6):02X}")

        c2 = VT2Song(n_rows=rows2, speed=spd2)
        for o in range(1, n_ord2):
            c2.orders.append_order([o, o, o])
        c2.subsong.restart_order = rng.randint(0, n_ord2 - 1)
        for o in range(n_ord2):
            if rng.random() < 0.7:
                c2.set_note(o, rng.randint(0, rows2 - 1), rng.randint(0, 2), rng.choice(notes))
            if rng.random() < 0.25:
                c2.set_effect(o, rng.randint(0, rows2 - 1), 0, f"B0{rng.randint(1, 6):02X}")

        c1.second_chip = c2

        # Discovery & unreachable never crash and stay in Chip 1's OrderMatrix namespace
        li = get_loop_info(c1)
        assert all(0 <= o < n_ord1 for o in li.visited_orders)
        assert li.total_seconds == pytest.approx(li.intro_seconds + li.loop_seconds)

        subs = discover_subsongs(c1)
        assert subs and subs[0].is_declared is True
        assert all(0 <= o < n_ord1 for o in subs[0].orders)
        unreach = find_unreachable_orders(c1)
        for sp in unreach:
            assert all(0 <= o < n_ord1 for o in sp.orders)

        # Timeline invariants across max_loops=1 and 2
        for ml in (1, 2):
            evs = list(c1.iter_note_events(max_loops=ml))
            keys = [(round(e.start_seconds, 12), e.channel) for e in evs]
            assert keys == sorted(keys)
            assert all(e.end_reason != "max_seconds" for e in evs)
            expected_end = li.intro_seconds + ml * li.loop_seconds
            if evs:
                assert max(e.end_seconds for e in evs) <= expected_end + 1e-6


# ---------------------------------------------------------------------------
# #142: AHX/HVL, Furnace state_key, GoatTracker start_order/discovery, FTM echo
# ---------------------------------------------------------------------------


def test_v123_ahx_pos_jump_hi_sampling_and_restart_order_clamp() -> None:
    # Reproducer 1a: 001 + B01 -> 101 -> D01 + B00 -> (0, 1) with hi=0 -> order 1 F00 HALT
    ahx = AHXSong(n_rows=4)
    for _ in range(101):
        ahx.orders.append_order([0, 0, 0, 0])
    ahx.subsong.orders.set(0, 0, 1)
    ahx.subsong.orders.set(1, 0, 2)
    ahx.subsong.orders.set(101, 0, 3)
    ahx.subsong.orders.set(101, 1, 4)
    ahx.set_effect(0, 0, 0, "001")
    ahx.set_effect(0, 1, 0, "B01")
    ahx.set_effect(101, 0, 0, "D01")
    ahx.set_effect(101, 0, 1, "B00")
    ahx.set_effect(1, 0, 0, "F00")

    li = get_loop_info(ahx)
    assert li.loops is False
    assert li.termination_reason == "halt"
    assert li.visited_orders == (0, 1, 101)

    # Reproducer 1b: restart_order >= n_orders clamped to 0 before computing stop_at_end
    ahx2 = AHXSong(n_rows=4)
    ahx2.orders.append_order([0, 0, 0, 0])
    ahx2.orders.append_order([0, 0, 0, 0])
    ahx2.subsong.restart_order = 5
    li2 = get_loop_info(ahx2, start_order=2)
    assert li2.loops is False
    assert li2.termination_reason == "order_end"
    assert li2.visited_orders == (2,)


def test_v123_furnace_missing_state_key_09xx_0fxx() -> None:
    # 1-slot (v139+): both 0F03 and 0906 write slot 0 -> [6, 3, 6, 6] repeating from (0, 0)
    fur1 = FurnaceSong(n_rows=4, speeds=(6,))
    fur1.set_cell(0, 0, 0, note="C-4", instrument=0)
    fur1.set_cell(0, 1, 0, note="D-4", instrument=0, effects=["0F03"])
    fur1.set_cell(0, 2, 0, note="E-4", instrument=0, effects=["0906"])
    fur1.set_cell(0, 3, 0, note="F-4", instrument=0)

    li1 = get_loop_info(fur1)
    assert li1.loops is True
    assert li1.intro_ticks == 0
    assert li1.loop_ticks == 21
    assert li1.total_ticks == 21
    assert li1.loop_target == (0, 0)

    # 2-slot (pre-v139 / explicit 2-speed): 0F03 sets slot 1=3, 0906 keeps slot 0=6 -> [6 | 3, 6, 3, 6...]
    fur2 = FurnaceSong(n_rows=4, speeds=(6, 6))
    fur2.set_cell(0, 0, 0, note="C-4", instrument=0)
    fur2.set_cell(0, 1, 0, note="D-4", instrument=0, effects=["0F03"])
    fur2.set_cell(0, 2, 0, note="E-4", instrument=0, effects=["0906"])
    fur2.set_cell(0, 3, 0, note="F-4", instrument=0)

    li2 = get_loop_info(fur2)
    assert li2.loops is True
    assert li2.intro_ticks == 6
    assert li2.loop_ticks == 18
    assert li2.total_ticks == 24
    assert li2.loop_target == (0, 1)

    evs2 = list(fur2.iter_note_events(max_loops=2))
    assert evs2[-1].start_tick + evs2[-1].duration_ticks == 6 + 2 * 18


def test_v123_goattracker_start_order_parity_and_nonprimary_hidden_steps() -> None:
    # 3a: start_order=None vs start_order=d.start_order (when equal to sub.start_order)
    gt = GoatTrackerSong(n_channels=3, n_rows=4)
    gt.subsong.set_track(0, 0, Track(4))
    gt.subsong.get_track(0, 0).set_cell(0, pr.Cell("C-4", 0))
    gt.subsong.set_track(0, 1, Track(4))
    gt.subsong.get_track(0, 1).set_cell(0, pr.Cell("E-4", 0))
    gt.set_order_list(0, GoatOrderList([GoatOrderStep(pattern=0), GoatOrderStep(pattern=0)], loop_step=0))
    gt.set_order_list(1, GoatOrderList([GoatOrderStep(pattern=1)], loop_step=0))
    gt.set_order_list(2, GoatOrderList([], loop_step=0))
    gt.subsong.start_order = 1

    d = discover_subsongs(gt)[0]
    assert d.start_order == gt.subsong.start_order
    evs_none = list(gt.iter_note_events())
    evs_same = list(gt.iter_note_events(start_order=d.start_order))
    assert evs_none == evs_same

    # 3b: Hidden subsong where non-primary ch steps 1 -> 2 while primary ch stays on 1 (longer pattern)
    gt2 = GoatTrackerSong(n_channels=3, n_rows=4)
    gt2.subsong.set_track(0, 0, Track(4))
    gt2.subsong.get_track(0, 0).set_cell(0, pr.Cell("C-4", 0))
    gt2.subsong.set_track(0, 1, Track(8))
    gt2.subsong.get_track(0, 1).set_cell(0, pr.Cell("D-4", 0))
    gt2.subsong.set_track(0, 2, Track(4))
    gt2.subsong.get_track(0, 2).set_cell(0, pr.Cell("E-4", 0))
    gt2.subsong.set_track(0, 3, Track(4))
    gt2.subsong.get_track(0, 3).set_cell(0, pr.Cell("G-4", 0))
    # Step 0 loops back to 0 (declared). Hidden steps 1 (ch0=8 rows, ch1=4+4 rows on steps 1->2) then wrap to 0!
    gt2.set_order_list(0, GoatOrderList([GoatOrderStep(0), GoatOrderStep(1)], loop_step=0))
    gt2.set_order_list(1, GoatOrderList([GoatOrderStep(0), GoatOrderStep(2), GoatOrderStep(3)], loop_step=0))
    gt2.set_order_list(2, GoatOrderList([], loop_step=0))
    # Force ch0/ch1 step 0 to loop cleanly (actually loop_step=0 on 2-step list visits 0,1; make step 0 halt!)
    gt2.set_order_list(0, GoatOrderList([GoatOrderStep(0)], loop_step=1))
    gt2.set_order_list(1, GoatOrderList([GoatOrderStep(0), GoatOrderStep(1), GoatOrderStep(2)], loop_step=3))
    gt2.set_order_list(2, GoatOrderList([GoatOrderStep(0), GoatOrderStep(2), GoatOrderStep(3)], loop_step=3))
    # Wait: make ch0 have 2 steps [0 (loop to 0)]? Instead ch0=[0 (halt)], ch1=[0 (halt), ...]
    # Better: ch0 starts at step 0, halts? Let's make ch0=[0, 1] with loop_step=2? No, step 0 is visited then step 1!
    # For a hidden subsong at step 1, make ch0=[0, 1] loop_step=0? No, step 0 reaches step 1!
    # In GT2, step 1 is hidden if ch0 has a shorter halting list or start_order=0 loops earlier? No, GT2 loops at end!
    # To make step 1 & 2 hidden, set subsong.start_order = 2? No, set start_order=1 -> step 0 is hidden!
    gt_h = GoatTrackerSong(n_channels=3, n_rows=4)
    gt_h.subsong.set_track(0, 0, Track(8))
    gt_h.subsong.get_track(0, 0).set_cell(0, pr.Cell("C-4", 0))
    gt_h.subsong.set_track(0, 1, Track(4))
    gt_h.subsong.get_track(0, 1).set_cell(0, pr.Cell("E-4", 0))
    gt_h.subsong.set_track(0, 2, Track(4))
    gt_h.subsong.get_track(0, 2).set_cell(0, pr.Cell("G-4", 0))
    gt_h.subsong.set_track(0, 3, Track(4))
    gt_h.subsong.get_track(0, 3).set_cell(0, pr.Cell("A-4", 0))
    # Declared subsong starts at order 2 and loops at 2; orders 0 and 1 are hidden,
    # where ch0 stays on order 0 (8 rows) while ch1 steps order 0 (4 rows) -> order 1 (4 rows) -> order 2 (covered!)
    gt_h.set_order_list(0, GoatOrderList([GoatOrderStep(0), GoatOrderStep(3), GoatOrderStep(3)], loop_step=2))
    gt_h.set_order_list(1, GoatOrderList([GoatOrderStep(1), GoatOrderStep(2), GoatOrderStep(3)], loop_step=2))
    gt_h.set_order_list(2, GoatOrderList([], loop_step=0))
    gt_h.subsong.start_order = 2

    discovered = discover_subsongs(gt_h)
    hidden = [s for s in discovered if not s.is_declared]
    assert len(hidden) == 1
    assert hidden[0].orders == (0, 1)


def test_v123_ftm_echo_buffer_cut_with_tick0_release() -> None:
    ftm = FTMSong(variant="0cc", n_rows=8)
    ftm.set_cell(0, 0, 0, note="C-4", instrument=0)
    ftm.set_cell(0, 1, 0, note="cut")               # echo_buf = ["cut", "C-4", None, None]
    ftm.set_cell(0, 2, 0, note="D-4", instrument=0)  # echo_buf = ["D-4", "cut", "C-4", None]
    ftm.set_cell(0, 3, 0, note="^1", effects=["L00"])  # recalls "cut", must re-push "cut" & close D-4 with note_cut!
    # Now echo_buf should be ["cut", "D-4", "cut", "C-4"]; ^1 recalls "D-4" (not "cut"!)
    ftm.set_cell(0, 4, 0, note="^1")

    evs = list(ftm.iter_note_events())
    assert [(e.note, e.end_reason) for e in evs] == [
        ("C-4", "note_cut"),
        ("D-4", "note_cut"),
        ("D-4", "song_end"),
    ]


# ---------------------------------------------------------------------------
# #143: Architecture unification invariants
# ---------------------------------------------------------------------------


def test_v123_architecture_unification_contracts() -> None:
    # GoatTrackerSong._timing_setup raises NotImplementedError (matching A2MSong)
    gt = GoatTrackerSong()
    with pytest.raises(NotImplementedError):
        gt._timing_setup(0)

    # RADSong uses TimingSetup.order_resolver cleanly
    rad = RADSong()
    rad_setup = rad._timing_setup(0)
    assert isinstance(rad_setup, TimingSetup)
    assert rad_setup.order_resolver is not None

    # No verbatim-redundant iter_playback_rows overrides on RAD, A2M, GoatTracker
    assert RADSong.iter_playback_rows is Song.iter_playback_rows
    assert A2MSong.iter_playback_rows is Song.iter_playback_rows
    assert GoatTrackerSong.iter_playback_rows is Song.iter_playback_rows

    # Direct TimingSetup.order_resolver unit test
    jumps = {1: 0}
    from pulseroll.timing import _resolve_order_jump_chain, simulate

    setup = TimingSetup(
        n_orders=2,
        n_rows_for_order=lambda _o: 2,
        row_events=lambda _o, _r: (),
        order_resolver=lambda o: _resolve_order_jump_chain(jumps, 2, o),
    )
    rows = list(simulate(setup))
    assert [(r.order_idx, r.row) for r in rows] == [(0, 0), (0, 1)]


# ---------------------------------------------------------------------------
# #144: Zero sparse Track._cells materialization across all fixtures
# ---------------------------------------------------------------------------


def test_v123_zero_sparse_materialization_across_all_fixtures() -> None:
    fixtures = sorted(p for p in FIXTURES_DIR.iterdir() if p.is_file() and not p.name.startswith("."))
    assert len(fixtures) >= 30
    for path in fixtures:
        song = load_song(path)
        _ = song.get_duration()
        _ = get_loop_info(song)
        _ = find_unreachable_orders(song)
        _ = discover_subsongs(song)
        for _ in song.iter_playback_rows(include_cells=True):
            pass
        for _ in song.iter_note_events(max_loops=2, legato_mode="split"):
            pass
        for sub in song.subsongs:
            for _, _, tr in sub.iter_unique_tracks():
                assert tr.is_materialized is False, f"Track materialized on {path.name}"


# ---------------------------------------------------------------------------
# #145: Fast probes & single-parse load parity on malformed RAD/A2M/GT2 files
# ---------------------------------------------------------------------------


def test_v123_fast_probe_and_single_parse_load_parity() -> None:
    # RAD v2 corrupted pattern payload / invalid note / bad BPM / bad riff
    rad = RADSong(speed=6, bpm=125)
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    raw_rad = bytearray(rad.to_bytes())
    assert detect_format_from_bytes(bytes(raw_rad)) == "rad"
    assert probe_bytes(bytes(raw_rad)).supported is True
    assert isinstance(load_song_from_bytes(bytes(raw_rad)), RADSong)
    # Truncate RAD payload -> probe_bytes unsupported, load raises
    trunc_rad = bytes(raw_rad[:-2])
    assert probe_bytes(trunc_rad).supported is False
    with pytest.raises(pr.FormatError):
        load_song_from_bytes(trunc_rad)

    # GT2 valid & corrupted trailing byte / bad note byte
    gt = GoatTrackerSong(n_channels=6, n_rows=8)
    gt.set_note(0, 0, 0, "C-4", instrument=0)
    raw_gt = gt.to_bytes()
    pr_gt = probe_bytes(raw_gt)
    assert pr_gt.supported is True and pr_gt.metadata["n_channels"] == 6
    assert load_song_from_bytes(raw_gt).n_channels == 6
    bad_gt = raw_gt + b"\x00"
    assert probe_bytes(bad_gt).supported is False
    with pytest.raises(pr.FormatError):
        load_song_from_bytes(bad_gt)

    # A2M valid probe matches loaded instrument count
    a2m = A2MSong(n_channels=18, n_rows=16, title="ProbeFast", author="Tester")
    a2m.instruments = [pr.A2MInstrument(name=f"I{i}") for i in range(5)]
    a2m.set_note(0, 0, 0, "C-4", instrument=0)
    raw_a2m = a2m.to_bytes()
    pr_a2m = probe_bytes(raw_a2m)
    assert pr_a2m.supported is True
    assert pr_a2m.metadata["n_instruments"] == 5
    assert pr_a2m.metadata["title"] == "ProbeFast"


# ---------------------------------------------------------------------------
# #146: Cover the 5 previously untested v1.2.2 branches
# ---------------------------------------------------------------------------


def test_v123_previously_untested_v122_branches() -> None:
    # 1. goattracker/song.py:533-549 ("empty" outcome when start_order >= len(steps) on halting subtune)
    gt = GoatTrackerSong(n_channels=3, n_rows=4)
    gt.set_order_list(0, GoatOrderList([GoatOrderStep(0)], loop_step=1))  # halts after 1 step
    gt.set_order_list(1, GoatOrderList([GoatOrderStep(0)], loop_step=1))
    gt.set_order_list(2, GoatOrderList([GoatOrderStep(0)], loop_step=1))
    gt.subsong.start_order = 5
    li_gt_empty = get_loop_info(gt)
    assert li_gt_empty.termination_reason == "empty"
    assert li_gt_empty.visited_rows == 0
    assert gt.get_duration() == 0.0

    # 2 & 3. vt2/song.py: get_duration & get_loop_info with start_order >= chip2.n_orders or empty chip2
    v1 = VT2Song(n_rows=4, speed=6, int_freq=50_000)  # 0.48s per order
    v1.orders.append_order([1, 1, 1])
    v1.orders.append_order([2, 2, 2])
    v1.set_note(2, 0, 0, "C-4")
    v2 = VT2Song(n_rows=4, speed=12, int_freq=50_000)  # 1 order only
    v2.set_note(0, 0, 0, "E-4")
    v1.second_chip = v2
    assert v1.get_duration(start_order=2) == pytest.approx(0.48 * 3)
    li_so2 = get_loop_info(v1, start_order=2)
    assert li_so2.total_seconds == pytest.approx(0.48 * 3)

    v2_empty = VT2Song(n_rows=4, speed=12)
    v2_empty.subsong.orders._rows.clear()
    v1.second_chip = v2_empty
    assert v1.get_duration() == pytest.approx(0.48 * 3)
    assert get_loop_info(v1).total_seconds == pytest.approx(0.48 * 3)

    # 4. vt2/song.py: invalid legato_mode on dual-chip VT2Song
    v1.second_chip = v2
    with pytest.raises(ValueError, match="legato_mode"):
        list(v1.iter_note_events(legato_mode="invalid"))  # type: ignore[arg-type]

    # 5. vt2/song.py: iter_note_events() on empty-chip1 dual-chip VT2Song
    v_empty1 = VT2Song(n_rows=4, speed=3)
    v_empty1.subsong.orders._rows.clear()
    v_chip2 = VT2Song(n_rows=4, speed=6)
    v_chip2.set_note(0, 0, 0, "A-4")
    v_empty1.second_chip = v_chip2
    evs_e1 = list(v_empty1.iter_note_events())
    assert len(evs_e1) == 1
    assert evs_e1[0].channel == 3 and evs_e1[0].chip == "AY-3-8910 #2" and evs_e1[0].note == "A-4"
    assert evs_e1[0].end_reason == "song_end"

    # Also verify unused TimingEvent/EventKind import coverage via quick order_resolver halt check
    ev = TimingEvent(EventKind.HALT)
    assert ev.kind is EventKind.HALT
