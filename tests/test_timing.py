"""Unit tests for pulseroll.timing (Issue #4)."""

from __future__ import annotations

from typing import BinaryIO

import pytest

from pulseroll import (
    EventKind,
    LoopRules,
    Song,
    TimingEvent,
    TimingSetup,
    simulate,
)


def test_ntsc_pal_and_custom_tick_hz() -> None:
    setup_ntsc = TimingSetup(
        n_orders=1,
        n_rows_for_order=lambda _: 10,
        row_events=lambda _o, _r: (),
        tick_hz=60.0,
        speeds=(6,),
    )
    rows = list(simulate(setup_ntsc))
    assert len(rows) == 10
    assert rows[-1].end_sec == pytest.approx(10 * 6 / 60.0)

    setup_pal = TimingSetup(
        n_orders=1,
        n_rows_for_order=lambda _: 10,
        row_events=lambda _o, _r: (),
        tick_hz=50.0,
        speeds=(5,),
    )
    rows_pal = list(simulate(setup_pal))
    assert rows_pal[-1].end_sec == pytest.approx(10 * 5 / 50.0)


def test_grooves_and_virtual_tempo() -> None:
    # Alternating groove [6, 4] at 60 Hz with virtual tempo 120/150 (0.8x speed -> 1.25x duration)
    def events(order_idx: int, row: int) -> tuple[TimingEvent, ...]:
        if order_idx == 0 and row == 2:
            return (TimingEvent(EventKind.SET_GROOVE, arg=0),)
        return ()

    setup = TimingSetup(
        n_orders=1,
        n_rows_for_order=lambda _: 4,
        row_events=events,
        tick_hz=60.0,
        speeds=(6, 4),
        grooves=((3, 3),),
        virtual_tempo=(120, 150),
    )
    rows = list(simulate(setup))
    assert [r.ticks for r in rows] == [6, 4, 3, 3]
    assert rows[-1].end_sec == pytest.approx((6 + 4 + 3 + 3) * (150 / 120) / 60.0)


def test_jump_break_halt_and_restart_loop_termination() -> None:
    # Order 0 (4 rows): row 1 breaks to row 2 of order 1
    # Order 1 (4 rows): row 3 jumps back to order 1 -> visits (1,0), (1,1), then hits (1,2) already visited and stops!
    def events(o: int, r: int) -> tuple[TimingEvent, ...]:
        if (o, r) == (0, 1):
            return (TimingEvent(EventKind.BREAK_ROW, arg=2),)
        if (o, r) == (1, 3):
            return (TimingEvent(EventKind.JUMP_ORDER, arg=1),)
        return ()

    setup = TimingSetup(
        n_orders=2,
        n_rows_for_order=lambda _: 4,
        row_events=events,
        tick_hz=60.0,
        speeds=(6,),
    )
    coords = [(r.order_idx, r.row) for r in simulate(setup)]
    assert coords == [(0, 0), (0, 1), (1, 2), (1, 3), (1, 0), (1, 1)]

    # HALT stops immediately after its row
    def halt_events(o: int, r: int) -> tuple[TimingEvent, ...]:
        if (o, r) == (0, 2):
            return (TimingEvent(EventKind.HALT),)
        return ()

    setup_halt = TimingSetup(
        n_orders=2,
        n_rows_for_order=lambda _: 8,
        row_events=halt_events,
        tick_hz=50.0,
        speeds=(5,),
    )
    halt_rows = list(simulate(setup_halt))
    assert [(r.order_idx, r.row) for r in halt_rows] == [(0, 0), (0, 1), (0, 2)]


def test_pattern_loops_and_row_delays() -> None:
    # Row 1: loop start on ch 0; Row 2: row delay 1 (+1 repeat) & fine delay +2 ticks; Row 3: loop end x2
    def events(_o: int, r: int) -> tuple[TimingEvent, ...]:
        if r == 1:
            return (TimingEvent(EventKind.LOOP_START, channel=0),)
        if r == 2:
            return (
                TimingEvent(EventKind.ROW_DELAY, arg=1),
                TimingEvent(EventKind.FINE_ROW_DELAY, arg=2),
            )
        if r == 3:
            return (TimingEvent(EventKind.LOOP_END, arg=2, channel=0),)
        return ()

    setup = TimingSetup(
        n_orders=1,
        n_rows_for_order=lambda _: 5,
        row_events=events,
        tick_hz=60.0,
        speeds=(6,),
        loop_rules=LoopRules(),
    )
    rows = list(simulate(setup))
    assert [r.row for r in rows] == [0, 1, 2, 3, 1, 2, 3, 1, 2, 3, 4]
    # Row 2 had speed 6 * (1 + 1) + 2 = 14 ticks
    assert [r.ticks for r in rows if r.row == 2] == [14, 14, 14]


def test_runaway_max_steps_guard() -> None:
    setup = TimingSetup(
        n_orders=10,
        n_rows_for_order=lambda _: 16,
        row_events=lambda _o, _r: (),
        tick_hz=60.0,
        speeds=(6,),
    )
    with pytest.raises(RuntimeError, match="max_steps"):
        list(simulate(setup, max_steps=10))


def test_audit_regressions_timing_edge_cases() -> None:
    import math

    # n_rows_for_order returning 0 terminates immediately (no infinite loop)
    setup_empty = TimingSetup(
        n_orders=2,
        n_rows_for_order=lambda _: 0,
        row_events=lambda _o, _r: (),
    )
    assert list(simulate(setup_empty, max_steps=10)) == []

    # start_order / restart_order reject bool
    with pytest.raises(TypeError):
        list(simulate(TimingSetup(n_orders=1, n_rows_for_order=lambda _: 4, row_events=lambda _o, _r: (), start_order=True)))  # type: ignore[arg-type]

    # Non-finite SET_TICK_HZ ignored cleanly
    rows_inf = list(
        simulate(
            TimingSetup(
                n_orders=1,
                n_rows_for_order=lambda _: 2,
                row_events=lambda _o, r: (TimingEvent(EventKind.SET_TICK_HZ, float_arg=math.inf),) if r == 0 else (),
                tick_hz=50.0,
                speeds=(5,),
            )
        )
    )
    assert all(math.isfinite(r.tick_hz) and r.tick_hz == pytest.approx(50.0) for r in rows_inf)

    # BREAK_ROW on final order preserves target row when wrapping to restart_order
    rows_wrap = list(
        simulate(
            TimingSetup(
                n_orders=1,
                n_rows_for_order=lambda _: 4,
                row_events=lambda _o, r: (TimingEvent(EventKind.BREAK_ROW, arg=2),) if r == 0 else (),
                tick_hz=60.0,
                speeds=(6,),
            )
        )
    )
    assert [(r.order_idx, r.row) for r in rows_wrap] == [(0, 0), (0, 2), (0, 3)]

    # stop_at_order_end stops subsong starting at order 1 instead of wrapping into order 0
    rows_end = list(
        simulate(
            TimingSetup(
                n_orders=2,
                n_rows_for_order=lambda _: 2,
                row_events=lambda _o, _r: (),
                start_order=1,
                restart_order=0,
                loop_rules=LoopRules(stop_at_order_end=True),
            )
        )
    )
    assert [(r.order_idx, r.row) for r in rows_end] == [(1, 0), (1, 1)]


def test_song_timing_and_reachable_instruments_stay_lazy() -> None:
    class _TimedSong(Song):
        FORMAT_NAME = "timed"

        def load(self, source: str | bytes | BinaryIO, *, filename: str = "") -> None:  # type: ignore[override]
            pass

        def to_bytes(self) -> bytes:
            return b""

        def _timing_setup(self, subsong_idx: int) -> TimingSetup:
            sub = self.subsongs[subsong_idx]

            def row_events(o: int, r: int) -> list[TimingEvent]:
                evs: list[TimingEvent] = []
                for ch in range(sub.n_channels):
                    tr = sub.get_track_at(o, ch)
                    if tr is None or r >= tr.n_rows:
                        continue
                    for fx in tr.peek_cell(r).effects:
                        if fx is not None and fx.code == "C":
                            evs.append(TimingEvent(EventKind.HALT))
                return evs

            return TimingSetup(
                n_orders=sub.n_orders,
                n_rows_for_order=lambda _o: sub.n_rows,
                row_events=row_events,
                tick_hz=sub.tick_hz,
                speeds=tuple(sub.speeds),
            )

    song = _TimedSong(n_channels=2, n_rows=8, tick_hz=60.0, speeds=(6,))
    song.instruments = ["used", "unreachable"]
    song.set_note(0, 0, 0, "C-4", instrument=0)
    song.set_effect(0, 1, 0, "C00")
    song.set_note(0, 5, 0, "E-4", instrument=1)  # after halt!

    assert song.get_duration() == pytest.approx(2 * 6 / 60.0)
    assert song.get_used_instruments(scope="order") == [0, 1]
    assert song.get_used_instruments(scope="reachable") == [0]
    tr = song.get_track_at(0, 0)
    assert tr is not None and not tr.is_materialized
