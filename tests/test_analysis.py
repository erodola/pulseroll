"""Tests for exact loop-point timing, unreachable orders, and subsong discovery (#92)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pulseroll import (
    A2MSong,
    AHXSong,
    BambooTrackerSong,
    DiscoveredSubsong,
    DMFSong,
    FTMSong,
    FurnaceSong,
    GoatOrderList,
    GoatOrderStep,
    GoatTrackerSong,
    HVLSong,
    LoopInfo,
    RADRiff,
    RADSong,
    Song,
    UnreachableOrderSpan,
    VT2Song,
    discover_subsongs,
    find_unreachable_orders,
    get_loop_info,
    load_song,
    probe_file,
)
from pulseroll.types import Cell

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_get_loop_info_all_termination_reasons_and_duration_agreement() -> None:
    # 1. Natural order wrap (intro=0, loop=total)
    fur_wrap = FurnaceSong(n_rows=8)
    fur_wrap.subsong.orders.append_order([1] * fur_wrap.n_channels)
    info = get_loop_info(fur_wrap)
    assert isinstance(info, LoopInfo)
    assert info.loops is True
    assert info.termination_reason == "order_wrap"
    assert info.loop_target == (0, 0)
    assert info.intro_seconds == pytest.approx(0.0)
    assert info.loop_seconds == pytest.approx(fur_wrap.get_duration())
    assert info.total_seconds == pytest.approx(fur_wrap.get_duration())
    assert info.visited_orders == (0, 1)

    # 2. Intro + backward jump (B01 on order 2 jumps back to order 1)
    fur_jump = FurnaceSong(n_rows=8)
    fur_jump.subsong.tick_hz = 60.0
    fur_jump.subsong.speeds = [6]
    fur_jump.subsong.orders.append_order([1] * fur_jump.n_channels)
    fur_jump.subsong.orders.append_order([2] * fur_jump.n_channels)
    fur_jump.set_effect(2, 3, 0, "0B01")
    info_j = get_loop_info(fur_jump)
    assert info_j.loops is True
    assert info_j.termination_reason == "backward_jump"
    assert info_j.loop_target == (1, 0)
    # Order 0 = 8 rows = 0.8s; Order 1 = 8 rows = 0.8s; Order 2 = 4 rows = 0.4s -> loop = 1.2s
    assert info_j.intro_seconds == pytest.approx(0.8)
    assert info_j.loop_seconds == pytest.approx(1.2)
    assert info_j.total_seconds == pytest.approx(2.0)
    assert info_j.total_seconds == pytest.approx(fur_jump.get_duration())

    # 3. Self-loop on row 0 (no infinite loop!)
    fur_self = FurnaceSong(n_rows=8)
    fur_self.subsong.tick_hz = 60.0
    fur_self.subsong.speeds = [6]
    fur_self.set_effect(0, 0, 0, "0B00")
    info_self = get_loop_info(fur_self)
    assert info_self.loops is True
    assert info_self.termination_reason == "backward_jump"
    assert info_self.loop_target == (0, 0)
    assert info_self.visited_rows == 1
    assert info_self.loop_seconds == pytest.approx(0.1)

    # 4. Explicit halt (FTM C00, Furnace FF00, BTM 0C00)
    ftm_halt = FTMSong(n_rows=8)
    ftm_halt.set_effect(0, 4, 0, "C00")
    info_h = get_loop_info(ftm_halt)
    assert info_h.loops is False
    assert info_h.termination_reason == "halt"
    assert info_h.loop_target is None
    assert info_h.loop_seconds == pytest.approx(0.0)
    assert info_h.intro_seconds == pytest.approx(ftm_halt.get_duration())
    assert info_h.total_seconds == pytest.approx(ftm_halt.get_duration())

    btm_halt = BambooTrackerSong(n_rows=8)
    btm_halt.set_effect(0, 3, 0, "0C00")
    info_bh = get_loop_info(btm_halt)
    assert info_bh.loops is False and info_bh.termination_reason == "halt"
    assert info_bh.total_seconds == pytest.approx(btm_halt.get_duration())

    # 5. GoatTracker 2 per-channel loops vs halting order lists
    gt_loop = GoatTrackerSong(n_rows=8)
    for ch in range(3):
        gt_loop.set_order_list(
            ch,
            GoatOrderList(
                [GoatOrderStep(ch, repeat=1), GoatOrderStep(ch + 3, repeat=1)],
                loop_step=1,
            ),
        )
    info_gt = get_loop_info(gt_loop)
    assert info_gt.loops is True
    assert info_gt.termination_reason == "order_wrap"
    assert info_gt.loop_target == (1, 0)
    assert info_gt.intro_seconds == pytest.approx(info_gt.loop_seconds)
    assert info_gt.total_seconds == pytest.approx(gt_loop.get_duration())

    gt_halt = GoatTrackerSong(n_rows=8)
    for ch in range(3):
        gt_halt.set_order_list(ch, GoatOrderList([GoatOrderStep(ch)], loop_step=1))
    info_gth = get_loop_info(gt_halt)
    assert info_gth.loops is False
    assert info_gth.termination_reason == "order_end"
    assert info_gth.loop_target is None
    assert info_gth.total_seconds == pytest.approx(gt_halt.get_duration())

    # 6. RAD v2 order-jump loop + riffs, and A2M order-jump loop vs implicit stop
    rad = RADSong()
    rad.subsong.orders.append_order([1] * rad.n_channels)
    rad.append_order_jump(1)
    rad.set_riff(0, 1, RADRiff(cells={(0, 0): Cell(note="C-4", instrument=0)}))
    info_rad = get_loop_info(rad)
    assert info_rad.loops is True
    assert info_rad.termination_reason == "backward_jump"
    assert info_rad.loop_target == (1, 0)
    assert info_rad.intro_seconds == pytest.approx(info_rad.loop_seconds)
    assert info_rad.total_seconds == pytest.approx(rad.get_duration())

    a2m_stop = A2MSong(n_rows=8)
    info_a2m = get_loop_info(a2m_stop)
    assert info_a2m.loops is False and info_a2m.termination_reason == "order_end"
    assert info_a2m.total_seconds == pytest.approx(a2m_stop.get_duration())

    a2m_loop = A2MSong(n_rows=8)
    a2m_loop.subsong.orders.append_order([1] * a2m_loop.n_channels)
    a2m_loop.append_order_jump(1)
    info_a2ml = get_loop_info(a2m_loop)
    assert info_a2ml.loops is True
    assert info_a2ml.loop_target == (1, 0)
    assert info_a2ml.total_seconds == pytest.approx(a2m_loop.get_duration())


def test_find_unreachable_orders_and_discover_subsongs() -> None:
    # Build a Furnace song with:
    # - Main declared track: orders 0 -> 1 -> B00 (loops 0..1)
    # - Hidden subsong A: orders 2 -> 3 -> B02 (loops 2..3, has notes)
    # - Blank padding order: order 4 (empty, unreachable)
    # - Hidden subsong B: order 5 -> FF00 (halts, has notes)
    fur = FurnaceSong(n_rows=8)
    fur.subsong.tick_hz = 60.0
    fur.subsong.speeds = [6]
    for pat in range(1, 6):
        fur.subsong.orders.append_order([pat] * fur.n_channels)

    fur.set_note(0, 0, 0, "C-4", instrument=0)
    fur.set_effect(1, 7, 0, "0B00")

    fur.set_note(2, 0, 0, "E-4", instrument=0)
    fur.set_effect(3, 7, 0, "0B02")

    # Order 4 left completely blank
    fur.set_note(5, 0, 0, "G-4", instrument=0)
    fur.set_effect(5, 3, 0, "FF00")

    spans = find_unreachable_orders(fur)
    assert len(spans) == 1
    assert isinstance(spans[0], UnreachableOrderSpan)
    assert spans[0].subsong == 0
    assert spans[0].start_order == 2
    assert spans[0].end_order == 5
    assert spans[0].orders == (2, 3, 4, 5)
    assert spans[0].has_notes is True

    # discover_subsongs (default include_empty=False) finds declared + hidden A + hidden B
    # Note: order 4 falls through into order 5 so starting at 4 reaches (4, 5) which has notes;
    # let's also verify a truly isolated empty trailing order 6 is skipped when include_empty=False!
    fur.subsong.orders.append_order([6] * fur.n_channels)
    fur.set_effect(5, 3, 0, "FF00")  # order 5 halts before reaching 6

    found = discover_subsongs(fur)
    assert all(isinstance(d, DiscoveredSubsong) for d in found)
    # Declared (0,1), hidden (2,3), hidden (5,) (blank separator order 4 and trailing empty order 6 skipped)
    assert [(d.is_declared, d.start_order, d.orders, d.has_notes) for d in found] == [
        (True, 0, (0, 1), True),
        (False, 2, (2, 3), True),
        (False, 5, (5,), True),
    ]
    assert found[1].loop_info.loops is True and found[1].loop_info.loop_target == (2, 0)
    assert found[1].duration_seconds == pytest.approx(1.6)
    assert found[2].loop_info.loops is False and found[2].loop_info.termination_reason == "halt"

    # With include_empty=True, blank trailing order 6 stops cleanly before covered order 0
    # without absorbing the main song, so orders == (6,) and has_notes is False.
    found_all = discover_subsongs(fur, include_empty=True)
    ord6 = [d for d in found_all if d.start_order == 6 and not d.is_declared]
    assert len(ord6) == 1
    assert ord6[0].orders == (6,)
    assert ord6[0].has_notes is False

    # A self-contained empty order (halts before wrapping) has has_notes=False when include_empty=True
    a2m_empty = A2MSong(n_rows=4)
    a2m_empty.set_note(0, 0, 0, "C-4", instrument=0)
    a2m_empty.append_order_jump(0)  # slot 1 jumps back to 0
    a2m_empty.subsong.orders.append_order([1] * a2m_empty.n_channels)  # slot 2 is empty and terminates
    assert len(discover_subsongs(a2m_empty)) == 1
    a2m_all = discover_subsongs(a2m_empty, include_empty=True)
    assert any(d.start_order == 2 and d.orders == (2,) and not d.has_notes and not d.is_declared for d in a2m_all)

    # RAD order-jump slot is NOT falsely reported as an unreachable pattern order
    rad = RADSong()
    rad.set_note(0, 0, 0, "C-4", instrument=0)
    rad.append_order_jump(0)  # order 1 is a jump marker
    rad.subsong.orders.append_order([2] * rad.n_channels)  # order 2 is unreachable hidden tune
    rad.set_note(2, 0, 0, "A-4", instrument=0)
    rad_spans = find_unreachable_orders(rad)
    assert len(rad_spans) == 1 and rad_spans[0].orders == (2,)
    rad_subs = discover_subsongs(rad)
    assert [(d.is_declared, d.start_order) for d in rad_subs] == [(True, 0), (False, 2)]


def test_discover_subsongs_native_multi_subsong_ftm_and_validation() -> None:
    ftm = FTMSong(n_rows=8)
    ftm.set_note(0, 0, 0, "C-4", instrument=0)
    sub1 = ftm.add_subsong("Stage 2")
    ftm.set_note(0, 0, 0, "G-4", instrument=0, subsong=sub1)
    ftm.subsongs[sub1].orders.append_order([1] * ftm.n_channels)
    ftm.set_effect(0, 3, 0, "C00", subsong=sub1)
    ftm.set_note(1, 0, 0, "A-4", instrument=0, subsong=sub1)

    # Subsong 0 has no unreachable orders; subsong 1 has order 1 unreachable
    assert find_unreachable_orders(ftm, subsong=0) == []
    s1_spans = find_unreachable_orders(ftm, subsong=1)
    assert len(s1_spans) == 1 and s1_spans[0].orders == (1,) and s1_spans[0].subsong == 1

    all_found = discover_subsongs(ftm)
    assert [(d.subsong, d.is_declared, d.start_order) for d in all_found] == [
        (0, True, 0),
        (1, True, 0),
        (1, False, 1),
    ]

    # Validation checks
    with pytest.raises(TypeError):
        get_loop_info("not_a_song")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        find_unreachable_orders("not_a_song")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        discover_subsongs("not_a_song")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        get_loop_info(ftm, subsong=99)


def test_loop_info_and_discovery_across_all_10_formats_and_fixtures() -> None:
    songs: list[Song] = [
        FurnaceSong(n_rows=8),
        FTMSong(n_rows=8),
        AHXSong(n_rows=8),
        HVLSong(n_rows=8),
        DMFSong(n_rows=8),
        VT2Song(n_rows=8),
        GoatTrackerSong(n_rows=8),
        BambooTrackerSong(n_rows=8),
        RADSong(),
        A2MSong(n_rows=8),
    ]
    for song in songs:
        info = get_loop_info(song)
        assert info.total_seconds == pytest.approx(song.get_duration())
        assert info.intro_seconds + info.loop_seconds == pytest.approx(info.total_seconds)
        assert find_unreachable_orders(song) == []
        subs = discover_subsongs(song)
        assert len(subs) == 1 and subs[0].is_declared is True

    # Real fixtures sweep
    checked = 0
    for path in sorted(FIXTURES_DIR.iterdir()):
        if not path.is_file() or not probe_file(path).supported:
            continue
        song = load_song(path)
        for s_idx in range(song.n_subsongs):
            info = get_loop_info(song, subsong=s_idx)
            dur = song.get_duration(subsong=s_idx)
            assert info.total_seconds >= dur - 1e-9
            assert info.intro_seconds >= 0.0
            assert info.loop_seconds >= 0.0
            assert info.intro_seconds + info.loop_seconds == pytest.approx(info.total_seconds)
            if info.loops:
                assert info.loop_target is not None
            else:
                assert info.loop_target is None and info.loop_seconds == 0.0
            checked += 1
        _ = find_unreachable_orders(song)
        discovered = discover_subsongs(song)
        assert sum(1 for d in discovered if d.is_declared) == song.n_subsongs
    assert checked >= 10


def test_audit_regressions_loop_info_and_discovery() -> None:
    from pulseroll import EventKind, TimingEvent, TimingSetup, Track
    from pulseroll.timing import _PlaybackOutcome, _simulate_with_outcome

    # 1. Shared OrderMatrix in multi-subsong AHX / HVL: unioned reachability, no duplicate discovery
    ahx_ms = AHXSong(n_rows=4, speed_multiplier=1)
    for tid in range(1, 5):
        ahx_ms.track_pool[tid] = Track(4)
    ahx_ms.orders.set(0, 0, 1)
    ahx_ms.orders.append_order([2, 0, 0, 0])  # order 1: subsong 1
    ahx_ms.orders.append_order([3, 0, 0, 0])  # order 2: truly unreachable hidden subsong
    ahx_ms.orders.append_order([4, 0, 0, 0])  # order 3: subsong 2
    ahx_ms.set_note(0, 0, 0, "C-4", instrument=0)
    ahx_ms.set_effect(0, 3, 0, "F00")
    ahx_ms.set_note(1, 0, 0, "E-4", instrument=0)
    ahx_ms.set_effect(1, 3, 0, "F00")
    ahx_ms.set_note(2, 0, 0, "G-4", instrument=0)
    ahx_ms.set_effect(2, 3, 0, "F00")
    ahx_ms.set_note(3, 0, 0, "A-4", instrument=0)
    ahx_ms.add_subsong(start_order=1)
    ahx_ms.add_subsong(start_order=3)

    spans = find_unreachable_orders(ahx_ms)
    assert len(spans) == 1 and spans[0].orders == (2,)
    subs = discover_subsongs(ahx_ms)
    assert [(d.is_declared, d.start_order, d.orders) for d in subs] == [
        (True, 0, (0,)),
        (True, 1, (1,)),
        (True, 3, (3,)),
        (False, 2, (2,)),
    ]
    # Positional subsong arg works
    subs_s0 = discover_subsongs(ahx_ms, 0)
    assert subs_s0[0].subsong == 0 and subs_s0[0].is_declared is True

    # Real multi-subsong HVL fixture must not report declared subsongs as unreachable or duplicate hidden tracks
    hvl_ms = load_song(FIXTURES_DIR / "hvl_v1_multisubsong.hvl")
    assert hvl_ms.n_subsongs > 1
    hvl_subs = discover_subsongs(hvl_ms)
    decl_orders = set().union(*(d.orders for d in hvl_subs if d.is_declared))
    for u in find_unreachable_orders(hvl_ms):
        assert not (set(u.orders) & decl_orders)
    hidden_starts = [d.start_order for d in hvl_subs if not d.is_declared]
    assert len(hidden_starts) == len(set(hidden_starts))

    # 2. AHX / HVL backward Bxx loop + same-row B00 + D02 precedence
    ahx_loop = AHXSong(n_rows=4, speed_multiplier=1)
    ahx_loop.track_pool[1] = Track(4)
    ahx_loop.track_pool[2] = Track(4)
    ahx_loop.orders.set(0, 0, 1)
    ahx_loop.orders.append_order([2, 0, 0, 0])
    ahx_loop.set_note(0, 0, 0, "C-4", instrument=0)
    ahx_loop.set_note(1, 0, 0, "E-4", instrument=0)
    ahx_loop.set_effect(1, 3, 0, "B00")
    info_ahx = get_loop_info(ahx_loop)
    assert info_ahx.loops is True
    assert info_ahx.termination_reason == "backward_jump"
    assert info_ahx.loop_target == (0, 0)
    assert info_ahx.intro_seconds == pytest.approx(0.0)
    assert info_ahx.loop_seconds == pytest.approx(ahx_loop.get_duration())
    evs_ahx_2 = list(ahx_loop.iter_note_events(max_loops=2))
    assert [(e.note, e.loop_iteration) for e in evs_ahx_2] == [
        ("C-4", 0),
        ("E-4", 0),
        ("C-4", 1),
        ("E-4", 1),
    ]

    # Same-row B00 followed by D02 -> D02 overrides B00 (no spurious HALT!)
    ahx_prec = AHXSong(n_rows=4, speed_multiplier=1)
    ahx_prec.track_pool[1] = Track(4)
    ahx_prec.track_pool[2] = Track(4)
    ahx_prec.track_pool[3] = Track(4)
    ahx_prec.orders.set(0, 0, 1)
    ahx_prec.orders.set(0, 1, 2)
    ahx_prec.orders.append_order([3, 0, 0, 0])
    ahx_prec.set_effect(0, 0, 0, "B00")
    ahx_prec.set_effect(0, 0, 1, "D02")
    prec_rows = list(ahx_prec.iter_playback_rows())
    assert [(r.order_idx, r.row) for r in prec_rows] == [(0, 0), (1, 2), (1, 3)]

    # 3. Sticky termination_reason == "order_wrap" when wrapping into an unvisited order before cycling
    fur_wrap = FurnaceSong(n_rows=4)
    fur_wrap.subsong.orders.append_order([1] * fur_wrap.n_channels)
    fur_wrap.subsong.orders.append_order([2] * fur_wrap.n_channels)
    fur_wrap.subsong.restart_order = 1
    fur_wrap.set_effect(0, 0, 0, "0B02")  # jump over order 1 to order 2; order 2 wraps -> order 1 -> visits (2, 0)
    info_fw = get_loop_info(fur_wrap)
    assert info_fw.loops is True
    assert info_fw.termination_reason == "order_wrap"
    assert info_fw.loop_target == (2, 0)

    # 4. GoatTracker 2 asymmetric intro + LCM steady-state loop
    gt_mis = GoatTrackerSong(n_rows=4)
    gt_mis.set_order_list(0, GoatOrderList([GoatOrderStep(0), GoatOrderStep(1)], loop_step=1))
    gt_mis.set_order_list(1, GoatOrderList([GoatOrderStep(2), GoatOrderStep(3)], loop_step=0))
    gt_mis.set_order_list(2, GoatOrderList([GoatOrderStep(4), GoatOrderStep(5)], loop_step=1))
    info_gtm = get_loop_info(gt_mis)
    assert info_gtm.loops is True
    assert info_gtm.intro_ticks == 24
    assert info_gtm.loop_ticks == 48
    assert info_gtm.total_ticks == 72
    assert info_gtm.loop_target == (1, 0)

    # 5. Sequential LOOP_END commands on the same channel do not collide on loop_count keys
    def _seq_loop_events(_o: int, r: int) -> list[TimingEvent]:
        if r == 0:
            return [TimingEvent(EventKind.LOOP_START, channel=0)]
        if r == 1:
            return [TimingEvent(EventKind.LOOP_END, arg=1, channel=0)]
        if r == 2:
            return [TimingEvent(EventKind.LOOP_START, channel=0)]
        if r == 3:
            return [TimingEvent(EventKind.LOOP_END, arg=1, channel=0)]
        return []

    out: list[_PlaybackOutcome] = []
    setup = TimingSetup(n_orders=1, n_rows_for_order=lambda _o: 4, row_events=_seq_loop_events)
    rows = [p.row for p, _ in _simulate_with_outcome(setup, max_loops=1, outcome_out=out)]
    assert rows == [0, 1, 0, 1, 2, 3, 2, 3]
    assert out and out[0].loops is True and out[0].termination_reason == "order_wrap"


def test_v121_timing_loop_simulators_and_discovery_regressions() -> None:
    from pulseroll import EventKind, TimingEvent, TimingSetup, Track
    from pulseroll.timing import _simulate_with_outcome

    # 1. #128(1): Steady-state timing state in LoopInfo (RAD fixture, Furnace mid-loop speed, DMF odd groove)
    rad_fix = load_song(FIXTURES_DIR / "rad_v10_slow_timer.rad")
    rad_li = get_loop_info(rad_fix)
    assert rad_li.loops is True
    assert rad_li.intro_ticks == 30
    assert rad_li.loop_ticks == 36
    assert rad_li.total_ticks == 66
    assert rad_li.intro_seconds + rad_li.loop_seconds == pytest.approx(rad_li.total_seconds)
    rad_evs3 = list(rad_fix.iter_note_events(max_loops=3))
    assert max(e.end_seconds for e in rad_evs3) == pytest.approx((30 + 3 * 36) / 18.2)

    fur_spd = FurnaceSong(n_rows=8, tick_hz=60.0, speeds=(6,))
    fur_spd.subsong.orders.append_order([1] * fur_spd.n_channels)
    fur_spd.set_effect(1, 4, 0, "0F03")
    fur_spd.set_effect(1, 7, 0, "0B01")
    fur_li = get_loop_info(fur_spd)
    assert fur_li.loops is True and fur_li.loop_ticks == 24 and fur_li.loop_seconds == pytest.approx(0.4)

    dmf_odd = DMFSong(n_rows=5, tick_time_1=6, tick_time_2=4)
    dmf_li = get_loop_info(dmf_odd)
    assert dmf_li.loops is True and dmf_li.intro_ticks == 0 and dmf_li.loop_ticks == 50

    # 2. #128(2): Same-order JUMP_ORDER clears loop_start/loop_count (no forward jump on iter 1)
    def _same_ord_ev(_o: int, r: int) -> list[TimingEvent]:
        if r == 2:
            return [TimingEvent(EventKind.LOOP_END, arg=1, channel=0)]
        if r == 4:
            return [TimingEvent(EventKind.LOOP_START, channel=0)]
        if r == 5:
            return [TimingEvent(EventKind.JUMP_ORDER, arg=0)]
        return []

    same_rows = list(
        _simulate_with_outcome(
            TimingSetup(n_orders=1, n_rows_for_order=lambda _o: 6, row_events=_same_ord_ev),
            max_loops=2,
            steady_state_loops=True,
        )
    )
    iter0_r = [p.row for p, li in same_rows if li == 0]
    iter1_r = [p.row for p, li in same_rows if li == 1]
    assert iter0_r == [0, 1, 2, 0, 1, 2, 3, 4, 5]
    assert iter1_r == [0, 1, 2, 0, 1, 2, 3, 4, 5]

    # 3. #128(3): AHX/HVL ht_Restart (restart_order) wrapping and out-of-range B99 restart
    ahx_r = AHXSong(n_rows=4, speed_multiplier=1)
    ahx_r.track_pool[1] = Track(4)
    ahx_r.track_pool[2] = Track(4)
    ahx_r.orders.set(0, 0, 1)
    ahx_r.orders.append_order([2, 0, 0, 0])
    ahx_r.subsong.restart_order = 1
    ahx_r.set_note(0, 0, 0, "C-4", instrument=0)
    ahx_r.set_note(1, 0, 0, "E-4", instrument=0)
    li_ahx_r = get_loop_info(ahx_r)
    assert li_ahx_r.loops is True and li_ahx_r.termination_reason == "order_wrap" and li_ahx_r.loop_target == (1, 0)

    ahx_r.set_effect(1, 2, 0, "B99")
    li_ahx_b99 = get_loop_info(ahx_r)
    assert li_ahx_b99.loops is True and li_ahx_b99.loop_target == (1, 0)

    # 4. #128(4): Sequential closure after initial jump reports order_wrap, not stale backward_jump
    fur_seq = FurnaceSong(n_rows=4)
    fur_seq.subsong.orders.append_order([1] * fur_seq.n_channels)
    fur_seq.subsong.start_order = 1
    fur_seq.set_effect(1, 0, 0, "0B00")  # jump to unvisited 0 -> order 0 flows sequentially into visited 1
    li_seq = get_loop_info(fur_seq)
    assert li_seq.loops is True and li_seq.termination_reason == "order_wrap" and li_seq.loop_target == (1, 0)

    # 5. #130(2,3,4): GoatTracker asymmetric intro + coprime LCM, 1-ch SFX subtune, start_order & negative loop_step
    gt_a = GoatTrackerSong(n_channels=3, n_rows=8, pal=True)
    gt_a.subsong.tracks[0][0] = Track(8)
    gt_a.subsong.tracks[0][1] = Track(4)
    gt_a.subsong.tracks[0][2] = Track(8)
    gt_a.order_lists[0][0] = GoatOrderList([GoatOrderStep(0), GoatOrderStep(1)], loop_step=1)
    gt_a.order_lists[0][1] = GoatOrderList([GoatOrderStep(2)], loop_step=0)
    gt_a.order_lists[0][2] = GoatOrderList([GoatOrderStep(2)], loop_step=0)
    li_gta = get_loop_info(gt_a)
    assert li_gta.loops is True and li_gta.intro_ticks == 48 and li_gta.loop_ticks == 48

    # Coprime 2 / 3 / 4 bars -> LCM = 12 bars = 288 ticks
    gt_cop = GoatTrackerSong(n_channels=3, n_rows=4, pal=True)
    gt_cop.subsong.tracks[0][0] = Track(8)   # 48t
    gt_cop.subsong.tracks[0][1] = Track(12)  # 72t
    gt_cop.subsong.tracks[0][2] = Track(16)  # 96t
    gt_cop.order_lists[0][0] = GoatOrderList([GoatOrderStep(0)], loop_step=0)
    gt_cop.order_lists[0][1] = GoatOrderList([GoatOrderStep(1)], loop_step=0)
    gt_cop.order_lists[0][2] = GoatOrderList([GoatOrderStep(2)], loop_step=0)
    li_cop = get_loop_info(gt_cop)
    assert li_cop.loops is True and li_cop.intro_ticks == 0 and li_cop.loop_ticks == 288

    # 1-channel SFX subtune (ch1/ch2 empty)
    gt_sfx = GoatTrackerSong(n_rows=4)
    gt_sfx.set_order_list(0, GoatOrderList([GoatOrderStep(0)], loop_step=0))
    gt_sfx.set_order_list(1, GoatOrderList([], loop_step=0))
    gt_sfx.set_order_list(2, GoatOrderList([], loop_step=0))
    gt_sfx.set_note(0, 0, 0, "C-4", instrument=0)
    assert get_loop_info(gt_sfx).termination_reason == "order_wrap"
    assert [e.note for e in gt_sfx.iter_note_events()] == ["C-4"]

    # GoatTracker subsong.start_order & negative loop_step guard
    gt_st = GoatTrackerSong(n_rows=4)
    gt_st.subsong.tracks[0][1] = Track(4)
    gt_st.subsong.tracks[0][1].set_cell(0, Cell("G-4", 0))
    gt_st.set_order_list(0, GoatOrderList([GoatOrderStep(0), GoatOrderStep(1)], loop_step=2))
    gt_st.set_order_list(1, GoatOrderList([GoatOrderStep(0), GoatOrderStep(1)], loop_step=2))
    gt_st.set_order_list(2, GoatOrderList([GoatOrderStep(0), GoatOrderStep(1)], loop_step=2))
    gt_st.subsong.start_order = 1
    assert [e.note for e in gt_st.iter_note_events()] == ["G-4", "G-4", "G-4"]
    gt_st.order_lists[0][0].loop_step = -1
    li_neg = get_loop_info(gt_st)
    assert li_neg.loops is False and li_neg.termination_reason == "order_end"

    # 6. #131: A2M negative order_jumps & n_rows==0, RAD multi-hop jump chain, subsong.start_order on RAD & A2M
    a2m_neg = A2MSong()
    a2m_neg.order_jumps[0] = -1
    assert get_loop_info(a2m_neg).termination_reason == "empty"
    a2m_zero = A2MSong(n_rows=4)
    a2m_zero.subsong.n_rows = 0
    assert get_loop_info(a2m_zero).termination_reason == "empty"

    rad_hop = RADSong()
    rad_hop.append_order_pattern(1)
    rad_hop.append_order_pattern(2)
    rad_hop.set_order_jump(1, 2)
    rad_hop.set_order_jump(2, 0)  # 2-hop loop chain 1 -> 2 -> 0
    rad_hop.set_note(0, 0, 0, "C-4", instrument=0)
    li_hop = get_loop_info(rad_hop)
    assert li_hop.loops is True and li_hop.loop_target == (0, 0) and li_hop.termination_reason == "backward_jump"
    assert len(list(rad_hop.iter_note_events(max_loops=2))) == 2

    # subsong.start_order honored in both A2M and RAD, plus public start_order kwarg
    a2m_so = A2MSong(n_rows=8)
    a2m_so.set_note(0, 0, 0, "C-4", instrument=0)
    a2m_so.append_order_jump(0)
    a2m_so.subsong.orders.append_order([1] * a2m_so.n_channels)
    a2m_so.set_note(2, 0, 0, "G-4", instrument=0)
    a2m_so.append_order_jump(2)
    assert [e.note for e in a2m_so.iter_note_events(start_order=2)] == ["G-4"]
    assert len(list(a2m_so.iter_note_events(start_order=2, max_loops=2))) == 2
    a2m_so.subsongs[0].start_order = 2
    assert [e.note for e in a2m_so.iter_note_events()] == ["G-4"]

    rad_so = RADSong()
    rad_so.set_note(0, 0, 0, "C-4", instrument=0)
    rad_so.append_order_jump(0)
    rad_so.subsong.orders.append_order([1] * rad_so.n_channels)
    rad_so.set_note(2, 0, 0, "A-4", instrument=0)
    rad_so.append_order_jump(2)
    assert [e.note for e in rad_so.iter_note_events(start_order=2)] == ["A-4"]
    rad_so.subsongs[0].start_order = 2
    assert [e.note for e in rad_so.iter_note_events()] == ["A-4"]

    # 7. #132(1): Shared-matrix AHX/HVL with explicit subsong=0 must NOT flag sibling declared subsong 1
    hvl_sh = HVLSong(n_channels=4, n_rows=8)
    for t in range(1, 5):
        hvl_sh.track_pool[t] = Track(8)
    hvl_sh.orders.set(0, 0, 1)
    hvl_sh.orders.append_order([2, 0, 0, 0])
    hvl_sh.orders.append_order([3, 0, 0, 0])
    hvl_sh.orders.append_order([4, 0, 0, 0])
    hvl_sh.set_note(0, 0, 0, "C-4", instrument=0)
    hvl_sh.set_effect(1, 7, 0, "B00")
    hvl_sh.set_note(2, 0, 0, "E-4", instrument=0)
    hvl_sh.set_effect(3, 7, 0, "B02")
    hvl_sh.add_subsong(start_order=2)
    assert find_unreachable_orders(hvl_sh, subsong=0) == []
    hvl_s0 = discover_subsongs(hvl_sh, subsong=0)
    assert len(hvl_s0) == 1 and hvl_s0[0].is_declared is True

    # 8. #132(2): Non-looping hidden jingle stops cleanly before absorbing covered main-song orders
    fur_jin = FurnaceSong(n_rows=8, tick_hz=60.0, speeds=(6,))
    for i in range(1, 4):
        fur_jin.subsong.orders.append_order([i] * fur_jin.n_channels)
    fur_jin.set_note(0, 0, 0, "C-4", instrument=0)
    fur_jin.set_note(1, 0, 0, "D-4", instrument=0)
    fur_jin.set_effect(1, 7, 0, "0B00")
    fur_jin.set_note(2, 0, 0, "G-4", instrument=0)
    fur_jin.set_note(3, 0, 0, "A-4", instrument=0)
    hidden_j = [d for d in discover_subsongs(fur_jin) if not d.is_declared]
    assert len(hidden_j) == 1
    assert hidden_j[0].orders == (2, 3)
    assert hidden_j[0].duration_seconds == pytest.approx(1.6)
    assert hidden_j[0].loop_info.loops is False and hidden_j[0].loop_info.loop_target is None

    # 9. #132(3): start_order across get_duration, iter_playback_rows, get_loop_info, iter_note_events + validation
    assert fur_jin.get_duration(start_order=2) == pytest.approx(3.2)
    assert list(fur_jin.iter_playback_rows(start_order=2))[0].order_idx == 2
    assert get_loop_info(fur_jin, start_order=2).visited_orders == (0, 1, 2, 3)
    assert list(fur_jin.iter_note_events(start_order=2))[0].note == "G-4"
    with pytest.raises(ValueError, match="start_order"):
        get_loop_info(fur_jin, start_order=99)

    # 10. #133(3): empty termination_reason, multiple non-contiguous UnreachableOrderSpans,
    # dense-track _order_has_content, max_steps RuntimeError, and validation errors
    fur_empty = FurnaceSong(n_rows=4)
    fur_empty.subsong.orders._rows.clear()
    assert get_loop_info(fur_empty).termination_reason == "empty"

    # Two non-contiguous unreachable spans: orders 1 and 3 (0 jumps to 2 -> 0B00)
    fur_multi = FurnaceSong(n_rows=4)
    for p in range(1, 4):
        fur_multi.subsong.orders.append_order([p] * fur_multi.n_channels)
    fur_multi.set_effect(0, 0, 0, "0B02")
    fur_multi.set_effect(2, 0, 0, "0B00")
    # Force dense Track (tr._cells is not None) on unreachable order 3
    dense_tr = Track(4)
    _ = dense_tr.cells
    assert dense_tr.is_materialized
    dense_tr.set_cell(0, Cell("F-4", 0))
    fur_multi.subsong.set_track(0, 3, dense_tr)
    multi_spans = find_unreachable_orders(fur_multi)
    assert [(s.start_order, s.end_order, s.has_notes) for s in multi_spans] == [(1, 1, False), (3, 3, True)]

    with pytest.raises(RuntimeError, match="max_steps"):
        get_loop_info(fur_jin, max_steps=2)
    with pytest.raises(ValueError, match="max_steps"):
        find_unreachable_orders(fur_jin, max_steps=0)
    with pytest.raises(TypeError):
        discover_subsongs(fur_jin, include_empty="yes")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        discover_subsongs(fur_jin, subsong=99)
