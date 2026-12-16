"""Frame/tick/groove-driven playback timing engine shared across all chip-tracker formats."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, NamedTuple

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
    ignore_out_of_range_jump: bool = False
    ignore_out_of_range_break: bool = False
    sequential_flow_override: bool = False


@dataclass(frozen=True, slots=True)
class TimingSetup:
    """Complete playback timing specification for one subsong.

    Format handlers translate their native effects into :class:`TimingEvent`
    sequences via ``row_events(order_idx, row)`` while :func:`simulate` executes
    the frame-clock, groove, loop, and cycle-termination state machine.

    Optional hooks:

    - ``state_key``: Zero-argument callback returning a hashable snapshot of any
      format-specific mutable timing state (such as groove-mode flags or pending
      high-byte jump registers) included in steady-state loop cycle detection
      (:func:`~pulseroll.analysis.get_loop_info` and multi-loop
      :meth:`~pulseroll.song.Song.iter_note_events`).
    - ``order_resolver``: Optional ``(order_idx) -> (resolved_order_or_none, used_jump)``
      callback for formats whose order list embeds jump-marker slots (e.g. RAD
      ``0x80 | target`` markers). Returning ``None`` stops playback cleanly with
      ``"empty"`` (on initial entry) or ``"order_end"`` (mid-song).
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
    order_resolver: Callable[[int], tuple[int | None, bool]] | None = None
    slot_parity_sensitive: bool = False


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
    first_order: int | None = None


_EMPTY_OUTCOME = _PlaybackOutcome(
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


class _LoopTracker:
    """Shared cycle detector, ``max_loops`` rollout tracker, and pass-1 outcome builder."""

    __slots__ = (
        "first_order",
        "loop_anchor",
        "loop_iter",
        "max_loops",
        "outcome",
        "visited_loop",
        "visited_orders",
        "visited_pass1",
    )

    def __init__(self, max_loops: int = 1) -> None:
        self.max_loops: int = max_loops
        self.visited_pass1: dict[Any, tuple[float, int]] = {}
        self.visited_orders: set[int] = set()
        self.visited_loop: set[Any] = set()
        self.loop_anchor: Any = None
        self.loop_iter: int = 0
        self.outcome: _PlaybackOutcome | None = None
        self.first_order: int | None = None

    def record_empty(self) -> _PlaybackOutcome:
        if self.outcome is None:
            self.outcome = _EMPTY_OUTCOME
        return self.outcome

    def check_state(
        self,
        state_key: Any,
        *,
        elapsed: float,
        total_ticks: int,
        visit_idx: int,
        loop_target: tuple[int, int],
        reason: TerminationReason,
        order_for_visited: int | None = None,
        orders_for_visited: Iterable[int] | None = None,
        first_order_candidate: int | None = None,
    ) -> bool:
        """Register ``state_key``; return ``False`` when simulation should stop."""
        if self.loop_iter == 0:
            prev = self.visited_pass1.get(state_key)
            if prev is not None:
                intro_sec, intro_t = prev
                if self.outcome is None:
                    self.outcome = _PlaybackOutcome(
                        loops=True,
                        intro_seconds=intro_sec,
                        loop_seconds=max(0.0, elapsed - intro_sec),
                        total_seconds=elapsed,
                        loop_target=loop_target,
                        termination_reason=reason,
                        visited_rows=visit_idx,
                        visited_orders=tuple(sorted(self.visited_orders)),
                        intro_ticks=intro_t,
                        loop_ticks=max(0, total_ticks - intro_t),
                        total_ticks=total_ticks,
                        first_order=self.first_order,
                    )
                if self.max_loops <= 1:
                    return False
                self.loop_iter = 1
                self.loop_anchor = state_key
                self.visited_loop = {state_key}
                self.visited_pass1.clear()
                return True
            self.visited_pass1[state_key] = (elapsed, total_ticks)
            if self.first_order is None:
                self.first_order = (
                    first_order_candidate
                    if first_order_candidate is not None
                    else (order_for_visited if order_for_visited is not None else loop_target[0])
                )
            if order_for_visited is not None:
                self.visited_orders.add(order_for_visited)
            if orders_for_visited is not None:
                self.visited_orders.update(orders_for_visited)
            return True

        if state_key == self.loop_anchor or state_key in self.visited_loop:
            self.loop_iter += 1
            if self.loop_iter >= self.max_loops:
                return False
            self.visited_loop = {state_key}
            return True
        self.visited_loop.add(state_key)
        return True

    def finish_non_loop(
        self,
        reason: TerminationReason,
        *,
        elapsed: float,
        total_ticks: int,
        visit_idx: int,
    ) -> None:
        """Record a non-looping pass-1 termination outcome if not already recorded."""
        if self.outcome is None and self.loop_iter == 0:
            eff_reason: TerminationReason = "empty" if visit_idx == 0 else reason
            self.outcome = _PlaybackOutcome(
                loops=False,
                intro_seconds=elapsed,
                loop_seconds=0.0,
                total_seconds=elapsed,
                loop_target=None,
                termination_reason=eff_reason,
                visited_rows=visit_idx,
                visited_orders=tuple(sorted(self.visited_orders)),
                intro_ticks=total_ticks,
                loop_ticks=0,
                total_ticks=total_ticks,
                first_order=self.first_order,
            )


def _resolve_order_jump_chain(
    order_jumps: Mapping[int, int],
    n_orders: int,
    start_o: int,
    *,
    max_orders: int | None = None,
) -> tuple[int | None, bool]:
    """Resolve multi-hop ``0x80 | target`` order-list jump chains with cycle protection."""
    if max_orders is not None and (start_o < 0 or start_o >= max_orders):
        return None, False
    cur = start_o
    seen_jumps: set[int] = set()
    used_jump = False
    while True:
        if cur < 0 or cur >= n_orders:
            return None, used_jump
        nxt = order_jumps.get(cur)
        if nxt is None:
            return cur, used_jump
        if cur in seen_jumps:
            return None, used_jump
        seen_jumps.add(cur)
        used_jump = True
        cur = nxt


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


def _apply_row_timing_events(
    events: Sequence[TimingEvent],
    active_speeds: tuple[int, ...],
    groove_step: int,
    tick_hz: float,
    virtual_tempo: tuple[int, int],
    grooves: tuple[tuple[int, ...], ...],
) -> tuple[tuple[int, ...], int, float, tuple[int, int], bool]:
    """Apply speed/groove/tick-rate/virtual-tempo events for one row before cycle detection."""
    dirty = False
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
                dirty = True
        elif kind is EventKind.SET_GROOVE:
            if 0 <= ev.arg < len(grooves) and grooves[ev.arg]:
                active_speeds = tuple(max(1, s) for s in grooves[ev.arg])
                groove_step = 0
                dirty = True
        elif kind is EventKind.SET_TICK_HZ:
            if math.isfinite(ev.float_arg) and ev.float_arg > 0.0:
                tick_hz = ev.float_arg
                dirty = True
        elif kind is EventKind.SET_VIRTUAL_TEMPO:
            new_num = ev.arg if ev.arg > 0 else virtual_tempo[0]
            new_den = ev.arg2 if ev.arg2 > 0 else virtual_tempo[1]
            virtual_tempo = (new_num, new_den)
            dirty = True
    return active_speeds, groove_step, tick_hz, virtual_tempo, dirty


def _resolve_next_position(
    *,
    order_idx: int,
    row: int,
    n_rows: int,
    n_orders: int,
    restart_order: int,
    rules: LoopRules,
    order_resolver: Callable[[int], tuple[int | None, bool]] | None,
    pending_halt: bool,
    loop_jump_row: int | None,
    jump_target: int | None,
    break_target: int | None,
    loop_start: dict[int, int],
    loop_count: dict[tuple[int, int], int],
    last_cycle_cause: Literal["order_wrap", "backward_jump"],
) -> tuple[int | None, int, bool, Literal["order_wrap", "backward_jump"], TerminationReason | None]:
    """Compute the next ``(order_idx, row, jumped, last_cycle_cause, stop_reason)`` after a played row."""
    if loop_jump_row is not None:
        return order_idx, loop_jump_row, True, "backward_jump", None

    if jump_target is not None or break_target is not None:
        if pending_halt:
            return None, row, False, last_cycle_cause, "halt"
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
                    return None, row, False, last_cycle_cause, "order_end"
            else:
                if rules.stop_at_order_end and next_order >= n_orders:
                    return None, row, False, last_cycle_cause, "order_end"
                if rules.jump_out_of_range_restarts:
                    next_order = restart_order
                    next_row = break_target if break_target is not None else 0
                    wrapped = True
                else:
                    return None, row, False, last_cycle_cause, "order_end"

        used_jump = False
        if order_resolver is not None:
            resolved, used_jump = order_resolver(next_order)
            if resolved is None:
                return None, row, False, last_cycle_cause, "order_end"
            next_order = resolved

        if (jump_target is not None or next_order != order_idx or wrapped) and rules.reset_loops_on_order_change:
            if loop_start:
                loop_start.clear()
            if loop_count:
                loop_count.clear()

        if used_jump or jump_target is not None:
            last_cycle_cause = "backward_jump"
        elif wrapped:
            last_cycle_cause = "order_wrap"
        return next_order, next_row, True, last_cycle_cause, None

    if row + 1 < n_rows:
        return order_idx, row + 1, False, last_cycle_cause, None

    if pending_halt:
        return None, row, False, last_cycle_cause, "halt"

    next_order = order_idx + 1
    if rules.reset_loops_on_order_change:
        if loop_start:
            loop_start.clear()
        if loop_count:
            loop_count.clear()

    if order_resolver is not None:
        wrapped = False
        if next_order >= n_orders:
            if rules.stop_at_order_end:
                return None, 0, False, last_cycle_cause, "order_end"
            next_order = restart_order
            wrapped = True
        resolved, used_jump = order_resolver(next_order)
        if resolved is None:
            return None, 0, False, last_cycle_cause, "order_end"
        if used_jump:
            last_cycle_cause = "backward_jump"
        elif wrapped:
            last_cycle_cause = "order_wrap"
        return resolved, 0, wrapped or used_jump, last_cycle_cause, None

    return next_order, 0, False, last_cycle_cause, None


def _simulate_with_outcome(
    setup: TimingSetup,
    *,
    max_loops: int = 1,
    max_steps: int = 250_000,
    steady_state_loops: bool = False,
    tracker: _LoopTracker | None = None,
    yield_rows: bool = True,
) -> Iterator[tuple[PlayedRow, int]]:
    """Yield ``(PlayedRow, loop_iteration)`` tuples and record pass-1 :class:`_PlaybackOutcome`.

    When ``max_loops == 1``, behavior matches :func:`simulate` identically. When
    ``max_loops > 1`` and the subsong loops, simulation continues cleanly across
    ``max_loops`` loop iterations carrying active speed/tempo/groove state.
    """
    loops_limit = validate_int(max_loops, min_value=1, name="max_loops")
    step_limit = validate_int(max_steps, min_value=1, name="max_steps")
    n_orders = validate_int(setup.n_orders, min_value=0, name="n_orders")

    trk = tracker if tracker is not None else _LoopTracker(max_loops=loops_limit)
    trk.max_loops = loops_limit

    if n_orders == 0:
        trk.record_empty()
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

    order_resolver = setup.order_resolver
    if order_resolver is not None:
        first_opt, _ = order_resolver(order_idx)
        if first_opt is None:
            trk.record_empty()
            return
        order_idx = first_opt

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

    tick_fn = setup.tick_duration or _default_tick_seconds
    row_fn = setup.row_duration
    rules = setup.loop_rules
    state_key_fn = setup.state_key
    grooves = setup.grooves
    n_rows_for_order = setup.n_rows_for_order
    row_events_fn = setup.row_events
    track_loop_starts = steady_state_loops or not rules.reset_loops_on_order_change

    # Cached derived timing values (recomputed only when speed/tempo/tick_hz change).
    slot_parity_sensitive = setup.slot_parity_sensitive
    cached_tick_sec = tick_fn(tick_hz, virtual_tempo)
    eff_tick_hz = tick_hz * (virtual_tempo[0] / virtual_tempo[1])
    rounded_hz = round(tick_hz, 9)
    n_speeds = len(active_speeds)
    speeds_constant = n_speeds == 1 or min(active_speeds) == max(active_speeds)
    canon_speeds = (active_speeds[0],) if (not slot_parity_sensitive and speeds_constant) else active_speeds
    cached_timing_sig: tuple[tuple[int, ...], int, float, tuple[int, int], object] | None = (
        (canon_speeds, 0, rounded_hz, virtual_tempo, None)
        if (steady_state_loops and state_key_fn is None and len(canon_speeds) == 1)
        else None
    )

    while True:
        if order_idx >= n_orders or order_idx < 0:
            if rules.stop_at_order_end and order_idx >= n_orders:
                trk.finish_non_loop("order_end", elapsed=elapsed, total_ticks=total_ticks, visit_idx=visit_idx)
                return
            order_idx = restart_order
            row = 0
            jumped = True
            last_cycle_cause = "order_wrap"
            if rules.reset_loops_on_order_change:
                if loop_start:
                    loop_start.clear()
                if loop_count:
                    loop_count.clear()

        n_rows = n_rows_for_order(order_idx)
        if n_rows <= 0:
            consecutive_empty += 1
            if consecutive_empty >= n_orders:
                trk.finish_non_loop("empty", elapsed=elapsed, total_ticks=total_ticks, visit_idx=visit_idx)
                return
            order_idx += 1
            row = 0
            continue
        consecutive_empty = 0
        if row >= n_rows:
            row = 0

        _check_step_limit(visit_idx, step_limit)

        loops_key = () if not loop_count else tuple(sorted((ch, r, cnt) for (ch, r), cnt in loop_count.items() if cnt > 0))
        loop_starts_key = () if (not loop_start or not track_loop_starts) else tuple(sorted(loop_start.items()))
        events = row_events_fn(order_idx, row)

        if events:
            active_speeds, groove_step, tick_hz, virtual_tempo, dirty = _apply_row_timing_events(
                events,
                active_speeds,
                groove_step,
                tick_hz,
                virtual_tempo,
                grooves,
            )
            if dirty:
                cached_tick_sec = tick_fn(tick_hz, virtual_tempo)
                eff_tick_hz = tick_hz * (virtual_tempo[0] / virtual_tempo[1])
                rounded_hz = round(tick_hz, 9)
                n_speeds = len(active_speeds)
                speeds_constant = n_speeds == 1 or min(active_speeds) == max(active_speeds)
                canon_speeds = (
                    (active_speeds[0],) if (not slot_parity_sensitive and speeds_constant) else active_speeds
                )
                cached_timing_sig = (
                    (canon_speeds, 0, rounded_hz, virtual_tempo, None)
                    if (steady_state_loops and state_key_fn is None and len(canon_speeds) == 1)
                    else None
                )

        if steady_state_loops:
            if cached_timing_sig is not None:
                timing_sig: tuple[tuple[int, ...], int, float, tuple[int, int], object] | None = cached_timing_sig
            else:
                extra_state = state_key_fn() if state_key_fn is not None else None
                canon_phase = 0 if len(canon_speeds) == 1 else (groove_step % n_speeds)
                timing_sig = (
                    canon_speeds,
                    canon_phase,
                    rounded_hz,
                    virtual_tempo,
                    extra_state,
                )
        else:
            timing_sig = None

        state_key = (order_idx, row, loops_key, loop_starts_key, timing_sig)
        if not trk.check_state(
            state_key,
            elapsed=elapsed,
            total_ticks=total_ticks,
            visit_idx=visit_idx,
            loop_target=(order_idx, row),
            reason=last_cycle_cause,
            order_for_visited=order_idx,
        ):
            return

        jump_target: int | None = None
        break_target: int | None = None
        halt = False
        halt_before_ticks = False
        row_delay = 0
        fine_delay = 0
        loop_jump_row: int | None = None

        if events:
            for ev in events:
                kind = ev.kind
                if kind is EventKind.JUMP_ORDER:
                    if rules.ignore_out_of_range_jump and not (0 <= ev.arg < n_orders):
                        continue
                    jump_target = ev.arg
                    if rules.sequential_flow_override:
                        break_target = None
                        halt = False
                        halt_before_ticks = False
                elif kind is EventKind.BREAK_ROW:
                    target_r = max(0, ev.arg)
                    if rules.ignore_out_of_range_break:
                        next_ord = order_idx + 1
                        if next_ord >= n_orders:
                            if rules.stop_at_order_end:
                                continue
                            next_ord = restart_order
                        if ev.arg < 0 or target_r >= n_rows_for_order(next_ord):
                            continue
                    break_target = target_r
                    if rules.sequential_flow_override:
                        jump_target = None
                        halt = False
                        halt_before_ticks = False
                elif kind is EventKind.HALT:
                    halt = True
                    halt_before_ticks = bool(ev.arg)
                    if rules.sequential_flow_override:
                        jump_target = None
                        break_target = None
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

        base_speed = active_speeds[0] if n_speeds == 1 else active_speeds[groove_step % n_speeds]
        ticks = 0 if halt_before_ticks else (base_speed * (1 + row_delay) + fine_delay)
        if row_fn is not None:
            dur = row_fn(order_idx, row, ticks, tick_hz, virtual_tempo)
        else:
            dur = ticks * cached_tick_sec

        start_sec = elapsed
        end_sec = elapsed + dur
        elapsed = end_sec
        total_ticks += ticks

        if yield_rows:
            yield (
                PlayedRow(
                    visit_idx=visit_idx,
                    order_idx=order_idx,
                    row=row,
                    start_sec=start_sec,
                    end_sec=end_sec,
                    ticks=ticks,
                    tick_hz=eff_tick_hz,
                    jumped=jumped,
                ),
                trk.loop_iter,
            )
        visit_idx += 1
        if n_speeds > 1:
            groove_step = (groove_step + 1) % n_speeds

        if halt:
            if rules.halt_stops_immediately:
                trk.finish_non_loop("halt", elapsed=elapsed, total_ticks=total_ticks, visit_idx=visit_idx)
                return
            pending_halt = True

        nxt_order, row, jumped, last_cycle_cause, stop_reason = _resolve_next_position(
            order_idx=order_idx,
            row=row,
            n_rows=n_rows,
            n_orders=n_orders,
            restart_order=restart_order,
            rules=rules,
            order_resolver=order_resolver,
            pending_halt=pending_halt,
            loop_jump_row=loop_jump_row,
            jump_target=jump_target,
            break_target=break_target,
            loop_start=loop_start,
            loop_count=loop_count,
            last_cycle_cause=last_cycle_cause,
        )
        if stop_reason is not None or nxt_order is None:
            trk.finish_non_loop(
                stop_reason or "order_end",
                elapsed=elapsed,
                total_ticks=total_ticks,
                visit_idx=visit_idx,
            )
            return
        order_idx = nxt_order


def simulate(setup: TimingSetup, *, max_steps: int = 250_000) -> Iterator[PlayedRow]:
    """Yield :class:`PlayedRow` entries in playback order until halt or loop revisit.

    :raises RuntimeError: If playback exceeds ``max_steps`` visited rows.
    """
    for played, _loop_iter in _simulate_with_outcome(setup, max_loops=1, max_steps=max_steps):
        yield played
