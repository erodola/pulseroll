"""Frame/tick/groove-driven playback timing engine shared across all chip-tracker formats."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Literal, NamedTuple

from ._validation import validate_bool, validate_float, validate_int

__all__ = [
    "EventKind",
    "LoopRules",
    "PlayedRow",
    "TerminationReason",
    "TimingEvent",
    "TimingSetup",
    "simulate",
]


class EventKind(Enum):
    """Canonical timing and flow-control events extracted from a played row."""

    SET_SPEED = "set_speed"
    SET_GROOVE = "set_groove"
    SET_TICK_HZ = "set_tick_hz"
    SET_VIRTUAL_TEMPO = "set_virtual_tempo"
    JUMP_ORDER = "jump_order"
    BREAK_ROW = "break_row"
    HALT = "halt"
    ROW_DELAY = "row_delay"
    FINE_ROW_DELAY = "fine_row_delay"
    LOOP_START = "loop_start"
    LOOP_END = "loop_end"


@dataclass(frozen=True, slots=True)
class TimingEvent:
    """One timing or flow-control command occurring on a row."""

    kind: EventKind
    arg: int = 0
    arg2: int = -1
    float_arg: float = 0.0
    channel: int = 0


@dataclass(frozen=True, slots=True)
class LoopRules:
    """Format-specific rules for pattern loops, order jumps, breaks, and halts."""

    reset_loops_on_order_change: bool = True
    jump_out_of_range_restarts: bool = True
    halt_stops_immediately: bool = True
    stop_at_order_end: bool = False


@dataclass(frozen=True, slots=True)
class TimingSetup:
    """Complete playback timing specification for one subsong.

    Format handlers translate their native effects into :class:`TimingEvent`
    sequences via ``row_events(order_idx, row)`` while :func:`simulate` executes
    the frame-clock, groove, loop, and cycle-termination state machine.
    """

    n_orders: int
    n_rows_for_order: Callable[[int], int]
    row_events: Callable[[int, int], Sequence[TimingEvent]]
    tick_hz: float = 60.0
    speeds: tuple[int, ...] = (6,)
    grooves: tuple[tuple[int, ...], ...] = ()
    virtual_tempo: tuple[int, int] = (150, 150)
    start_order: int = 0
    restart_order: int = 0
    loop_rules: LoopRules = LoopRules()
    tick_duration: Callable[[float, tuple[int, int]], float] | None = None
    row_duration: Callable[[int, int, int, float, tuple[int, int]], float] | None = None
    state_key: Callable[[], object] | None = None


class PlayedRow(NamedTuple):
    """One row visited during playback simulation."""

    visit_idx: int
    order_idx: int
    row: int
    start_sec: float
    end_sec: float
    ticks: int
    tick_hz: float
    jumped: bool


#: Literal union of pass-1 playback termination causes reported in :class:`~pulseroll.analysis.LoopInfo`.
TerminationReason = Literal["backward_jump", "order_wrap", "halt", "order_end", "empty"]


@dataclass(frozen=True, slots=True)
class _PlaybackOutcome:
    """Internal summary recorded at the end of pass 1 of playback simulation."""

    loops: bool
    intro_seconds: float
    loop_seconds: float
    total_seconds: float
    loop_target: tuple[int, int] | None
    termination_reason: TerminationReason
    visited_rows: int
    visited_orders: tuple[int, ...]
    intro_ticks: int
    loop_ticks: int
    total_ticks: int


def _validate_playback_options(*, include_cells: object, max_steps: object) -> tuple[bool, int]:
    """Validate common ``iter_playback_rows`` arguments ``(include_cells, max_steps)``."""
    return (
        validate_bool(include_cells, name="include_cells"),
        validate_int(max_steps, min_value=1, name="max_steps"),
    )


def _check_step_limit(visit_idx: int, max_steps: int) -> None:
    """Raise ``RuntimeError`` when playback simulation reaches ``max_steps`` visited rows."""
    if visit_idx >= max_steps:
        raise RuntimeError(f"Playback exceeded max_steps={max_steps}; possible runaway loop.")


def _default_tick_seconds(tick_hz: float, virtual_tempo: tuple[int, int]) -> float:
    vnum, vden = virtual_tempo
    if vnum <= 0 or vden <= 0:
        return 1.0 / tick_hz
    return (vden / vnum) / tick_hz


def _simulate_with_outcome(
    setup: TimingSetup,
    *,
    max_loops: int = 1,
    max_steps: int = 250_000,
    outcome_out: list[_PlaybackOutcome] | None = None,
    steady_state_loops: bool = False,
) -> Iterator[tuple[PlayedRow, int]]:
    """Yield ``(PlayedRow, loop_iteration)`` tuples and record pass-1 :class:`_PlaybackOutcome`.

    When ``max_loops == 1``, behavior matches :func:`simulate` identically. When
    ``max_loops > 1`` and the subsong loops, simulation continues cleanly across
    ``max_loops`` loop iterations carrying active speed/tempo/groove state.
    """
    loops_limit = validate_int(max_loops, min_value=1, name="max_loops")
    step_limit = validate_int(max_steps, min_value=1, name="max_steps")
    n_orders = validate_int(setup.n_orders, min_value=0, name="n_orders")

    def _emit_outcome(res: _PlaybackOutcome) -> None:
        if outcome_out is not None and not outcome_out:
            outcome_out.append(res)

    if n_orders == 0:
        _emit_outcome(
            _PlaybackOutcome(
                loops=False,
                intro_seconds=0.0,
                loop_seconds=0.0,
                total_seconds=0.0,
                loop_target=None,
                termination_reason="empty",
                visited_rows=0,
                visited_orders=(),
                intro_ticks=0,
                loop_ticks=0,
                total_ticks=0,
            )
        )
        return

    tick_hz = validate_float(setup.tick_hz, min_value=0.001, name="tick_hz")
    if not setup.speeds:
        raise ValueError("TimingSetup.speeds must contain at least one speed entry.")
    active_speeds: tuple[int, ...] = tuple(
        validate_int(s, min_value=1, max_value=65535, name="speed") for s in setup.speeds
    )
    vnum, vden = setup.virtual_tempo
    virtual_tempo: tuple[int, int] = (
        validate_int(vnum, min_value=1, name="virtual_tempo[0]"),
        validate_int(vden, min_value=1, name="virtual_tempo[1]"),
    )

    raw_start = validate_int(setup.start_order, min_value=0, name="start_order")
    raw_restart = validate_int(setup.restart_order, min_value=0, name="restart_order")
    order_idx = raw_start if raw_start < n_orders else 0
    restart_order = raw_restart if raw_restart < n_orders else 0
    row = 0
    groove_step = 0
    elapsed = 0.0
    total_ticks = 0
    visit_idx = 0
    jumped = False
    consecutive_empty = 0
    pending_halt = False
    last_cycle_cause: Literal["order_wrap", "backward_jump"] = "backward_jump"

    loop_start: dict[int, int] = {}
    loop_count: dict[tuple[int, int], int] = {}
    visited_pass1: dict[
        tuple[
            int,
            int,
            tuple[tuple[int, int, int], ...],
            tuple[tuple[int, int], ...],
            tuple[tuple[int, ...], int, float, tuple[int, int], object] | None,
        ],
        tuple[float, int],
    ] = {}
    visited_orders: set[int] = set()
    loop_iter = 0
    loop_anchor: (
        tuple[
            int,
            int,
            tuple[tuple[int, int, int], ...],
            tuple[tuple[int, int], ...],
            tuple[tuple[int, ...], int, float, tuple[int, int], object] | None,
        ]
        | None
    ) = None
    visited_loop: set[
        tuple[
            int,
            int,
            tuple[tuple[int, int, int], ...],
            tuple[tuple[int, int], ...],
            tuple[tuple[int, ...], int, float, tuple[int, int], object] | None,
        ]
    ] = set()

    tick_fn = setup.tick_duration or _default_tick_seconds
    row_fn = setup.row_duration
    rules = setup.loop_rules

    def _finish_non_loop(reason: TerminationReason) -> None:
        if loop_iter == 0:
            eff_reason: TerminationReason = "empty" if visit_idx == 0 else reason
            _emit_outcome(
                _PlaybackOutcome(
                    loops=False,
                    intro_seconds=elapsed,
                    loop_seconds=0.0,
                    total_seconds=elapsed,
                    loop_target=None,
                    termination_reason=eff_reason,
                    visited_rows=visit_idx,
                    visited_orders=tuple(sorted(visited_orders)),
                    intro_ticks=total_ticks,
                    loop_ticks=0,
                    total_ticks=total_ticks,
                )
            )

    while True:
        if order_idx >= n_orders or order_idx < 0:
            if rules.stop_at_order_end and order_idx >= n_orders:
                _finish_non_loop("order_end")
                return
            order_idx = restart_order
            row = 0
            jumped = True
            last_cycle_cause = "order_wrap"
            if rules.reset_loops_on_order_change:
                loop_start.clear()
                loop_count.clear()

        n_rows = setup.n_rows_for_order(order_idx)
        if n_rows <= 0:
            consecutive_empty += 1
            if consecutive_empty >= n_orders:
                _finish_non_loop("empty")
                return
            order_idx += 1
            row = 0
            continue
        consecutive_empty = 0
        if row >= n_rows:
            row = 0

        _check_step_limit(visit_idx, step_limit)

        loops_key = tuple(sorted((ch, r, cnt) for (ch, r), cnt in loop_count.items() if cnt > 0))
        loop_starts_key = (
            tuple(sorted(loop_start.items()))
            if (steady_state_loops or not rules.reset_loops_on_order_change)
            else ()
        )
        events = setup.row_events(order_idx, row)

        # Apply row timing-state updates before cycle detection so songs that set
        # initial speed/tempo/groove on row 0 do not double-pass, while mid-loop
        # speed/tempo/groove changes resolve to the true steady-state loop period.
        for ev in events:
            kind = ev.kind
            if kind is EventKind.SET_SPEED:
                if ev.arg >= 1:
                    if ev.arg2 < 0:
                        active_speeds = (ev.arg,)
                        groove_step = 0
                    else:
                        slot = ev.arg2
                        if slot >= 256:
                            raise ValueError(f"TimingEvent SET_SPEED slot {slot} exceeds maximum (255).")
                        lst = list(active_speeds)
                        if slot >= len(lst):
                            lst.extend([lst[-1]] * (slot - len(lst) + 1))
                        lst[slot] = ev.arg
                        active_speeds = tuple(lst)
            elif kind is EventKind.SET_GROOVE:
                if 0 <= ev.arg < len(setup.grooves) and setup.grooves[ev.arg]:
                    active_speeds = tuple(max(1, s) for s in setup.grooves[ev.arg])
                    groove_step = 0
            elif kind is EventKind.SET_TICK_HZ:
                if math.isfinite(ev.float_arg) and ev.float_arg > 0.0:
                    tick_hz = ev.float_arg
            elif kind is EventKind.SET_VIRTUAL_TEMPO:
                new_num = ev.arg if ev.arg > 0 else virtual_tempo[0]
                new_den = ev.arg2 if ev.arg2 > 0 else virtual_tempo[1]
                virtual_tempo = (new_num, new_den)

        extra_state = setup.state_key() if (steady_state_loops and setup.state_key is not None) else None
        timing_sig = (
            (active_speeds, groove_step % len(active_speeds), round(tick_hz, 9), virtual_tempo, extra_state)
            if steady_state_loops
            else None
        )
        state_key = (order_idx, row, loops_key, loop_starts_key, timing_sig)
        if loop_iter == 0:
            if state_key in visited_pass1:
                intro_sec, intro_t = visited_pass1[state_key]
                reason: TerminationReason = last_cycle_cause
                _emit_outcome(
                    _PlaybackOutcome(
                        loops=True,
                        intro_seconds=intro_sec,
                        loop_seconds=elapsed - intro_sec,
                        total_seconds=elapsed,
                        loop_target=(order_idx, row),
                        termination_reason=reason,
                        visited_rows=visit_idx,
                        visited_orders=tuple(sorted(visited_orders)),
                        intro_ticks=intro_t,
                        loop_ticks=total_ticks - intro_t,
                        total_ticks=total_ticks,
                    )
                )
                if loops_limit <= 1:
                    return
                loop_iter = 1
                loop_anchor = state_key
                visited_loop = {state_key}
            else:
                visited_pass1[state_key] = (elapsed, total_ticks)
                visited_orders.add(order_idx)
        else:
            if state_key == loop_anchor or state_key in visited_loop:
                loop_iter += 1
                if loop_iter >= loops_limit:
                    return
                visited_loop = {state_key}
            else:
                visited_loop.add(state_key)

        jump_target: int | None = None
        break_target: int | None = None
        halt = False
        halt_before_ticks = False
        row_delay = 0
        fine_delay = 0
        loop_jump_row: int | None = None

        for ev in events:
            kind = ev.kind
            if kind is EventKind.JUMP_ORDER:
                jump_target = ev.arg
            elif kind is EventKind.BREAK_ROW:
                break_target = max(0, ev.arg)
            elif kind is EventKind.HALT:
                halt = True
                if ev.arg:
                    halt_before_ticks = True
            elif kind is EventKind.ROW_DELAY:
                if ev.arg > 0:
                    row_delay = max(row_delay, ev.arg)
            elif kind is EventKind.FINE_ROW_DELAY:
                if ev.arg > 0:
                    fine_delay += ev.arg
            elif kind is EventKind.LOOP_START:
                loop_start[ev.channel] = row
            elif kind is EventKind.LOOP_END:
                if ev.arg > 0 and loop_jump_row is None:
                    ch = ev.channel
                    lk = (ch, row)
                    remaining = loop_count.get(lk, 0)
                    if remaining == 0:
                        loop_count[lk] = ev.arg
                        loop_jump_row = loop_start.get(ch, 0)
                    elif remaining > 1:
                        loop_count[lk] = remaining - 1
                        loop_jump_row = loop_start.get(ch, 0)
                    else:
                        loop_count.pop(lk, None)

        base_speed = active_speeds[groove_step % len(active_speeds)]
        ticks = 0 if halt_before_ticks else (base_speed * (1 + row_delay) + fine_delay)
        if row_fn is not None:
            dur = row_fn(order_idx, row, ticks, tick_hz, virtual_tempo)
        else:
            dur = ticks * tick_fn(tick_hz, virtual_tempo)

        start_sec = elapsed
        end_sec = elapsed + dur
        elapsed = end_sec
        total_ticks += ticks

        yield (
            PlayedRow(
                visit_idx=visit_idx,
                order_idx=order_idx,
                row=row,
                start_sec=start_sec,
                end_sec=end_sec,
                ticks=ticks,
                tick_hz=tick_hz * (virtual_tempo[0] / virtual_tempo[1]),
                jumped=jumped,
            ),
            loop_iter,
        )
        visit_idx += 1
        groove_step = (groove_step + 1) % len(active_speeds)

        if halt:
            if rules.halt_stops_immediately:
                _finish_non_loop("halt")
                return
            pending_halt = True

        # Resolve next play position
        if loop_jump_row is not None:
            row = loop_jump_row
            jumped = True
            last_cycle_cause = "backward_jump"
            continue

        if jump_target is not None or break_target is not None:
            if pending_halt:
                _finish_non_loop("halt")
                return
            next_order = jump_target if jump_target is not None else order_idx + 1
            next_row = break_target if break_target is not None else 0
            wrapped = False
            if next_order < 0 or next_order >= n_orders:
                if jump_target is not None:
                    if rules.jump_out_of_range_restarts:
                        next_order = restart_order
                        next_row = 0
                        wrapped = True
                    else:
                        _finish_non_loop("order_end")
                        return
                else:
                    if rules.stop_at_order_end and next_order >= n_orders:
                        _finish_non_loop("order_end")
                        return
                    if rules.jump_out_of_range_restarts:
                        next_order = restart_order
                        next_row = break_target if break_target is not None else 0
                        wrapped = True
                    else:
                        _finish_non_loop("order_end")
                        return
            if (jump_target is not None or next_order != order_idx or wrapped) and rules.reset_loops_on_order_change:
                loop_start.clear()
                loop_count.clear()
            order_idx = next_order
            row = next_row
            jumped = True
            if wrapped and jump_target is None:
                last_cycle_cause = "order_wrap"
            elif jump_target is not None:
                last_cycle_cause = "backward_jump"
            continue

        if row + 1 < n_rows:
            row += 1
            jumped = False
        else:
            if pending_halt:
                _finish_non_loop("halt")
                return
            order_idx += 1
            row = 0
            jumped = False
            if rules.reset_loops_on_order_change:
                loop_start.clear()
                loop_count.clear()


def simulate(setup: TimingSetup, *, max_steps: int = 250_000) -> Iterator[PlayedRow]:
    """Yield :class:`PlayedRow` entries in playback order until halt or loop revisit.

    :raises RuntimeError: If playback exceeds ``max_steps`` visited rows.
    """
    for played, _loop_iter in _simulate_with_outcome(setup, max_loops=1, max_steps=max_steps):
        yield played
