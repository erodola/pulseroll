"""Exact loop-point timing, unreachable-order reporting, and hidden-subsong discovery."""

from __future__ import annotations

from dataclasses import dataclass

from ._validation import validate_bool, validate_int
from .song import Song
from .timing import TerminationReason, _PlaybackOutcome

__all__ = [
    "DiscoveredSubsong",
    "LoopInfo",
    "UnreachableOrderSpan",
    "discover_subsongs",
    "find_unreachable_orders",
    "get_loop_info",
]

_NON_TRIGGER_NOTES = frozenset({"", "off", "cut", "release", "macro_release", "keyon"})


@dataclass(frozen=True, slots=True)
class LoopInfo:
    """Exact intro/loop timing and termination report for one subsong."""

    subsong: int
    loops: bool
    intro_seconds: float
    loop_seconds: float
    total_seconds: float
    loop_target: tuple[int, int] | None
    termination_reason: TerminationReason
    visited_rows: int = 0
    visited_orders: tuple[int, ...] = ()
    intro_ticks: int = 0
    loop_ticks: int = 0
    total_ticks: int = 0


@dataclass(frozen=True, slots=True)
class UnreachableOrderSpan:
    """One contiguous span of order indices not reached from a subsong's declared entry point."""

    subsong: int
    start_order: int
    end_order: int
    orders: tuple[int, ...]
    has_notes: bool = False


@dataclass(frozen=True, slots=True)
class DiscoveredSubsong:
    """One declared or hidden (unreachable-component) subsong discovered via playback simulation."""

    subsong: int
    start_order: int
    orders: tuple[int, ...]
    is_declared: bool
    has_notes: bool
    loop_info: LoopInfo

    @property
    def duration_seconds(self) -> float:
        """Total first-pass duration in seconds (``loop_info.total_seconds``)."""
        return self.loop_info.total_seconds


def _outcome_to_loop_info(sub_idx: int, out: _PlaybackOutcome) -> LoopInfo:
    return LoopInfo(
        subsong=sub_idx,
        loops=out.loops,
        intro_seconds=out.intro_seconds,
        loop_seconds=out.loop_seconds,
        total_seconds=out.total_seconds,
        loop_target=out.loop_target,
        termination_reason=out.termination_reason,
        visited_rows=out.visited_rows,
        visited_orders=out.visited_orders,
        intro_ticks=out.intro_ticks,
        loop_ticks=out.loop_ticks,
        total_ticks=out.total_ticks,
    )


def _simulate_for_loop_info(
    song: Song,
    sub_idx: int,
    *,
    start_order: int | None,
    max_steps: int,
) -> tuple[LoopInfo, int | None]:
    outcome_out: list[_PlaybackOutcome] = []
    first_order: int | None = None
    for step in song._simulate_playback_rows(
        sub_idx,
        start_order=start_order,
        max_loops=1,
        max_steps=max_steps,
        include_cells=False,
        outcome_out=outcome_out,
    ):
        if first_order is None:
            first_order = step.row_view.order_idx
    if outcome_out:
        return _outcome_to_loop_info(sub_idx, outcome_out[0]), first_order
    return (
        LoopInfo(
            subsong=sub_idx,
            loops=False,
            intro_seconds=0.0,
            loop_seconds=0.0,
            total_seconds=0.0,
            loop_target=None,
            termination_reason="empty",
        ),
        first_order,
    )


def _order_has_content(song: Song, sub_idx: int, order_idx: int) -> tuple[bool, bool]:
    """Return ``(has_any_cell, has_note_trigger)`` for ``order_idx`` without materializing empty cells."""
    sub = song.subsongs[sub_idx]
    has_any = False
    has_note = False
    for ch in range(sub.n_channels):
        tid = song._channel_order_track(sub, order_idx, ch)
        if tid is None:
            continue
        tr = sub.get_track(ch, tid)
        if tr is None:
            continue
        if tr._cells is not None:
            for cell in tr._cells:
                if not cell.is_empty():
                    has_any = True
                    if cell.note not in _NON_TRIGGER_NOTES:
                        return True, True
        elif tr._sparse is not None:
            for cell in tr._sparse.values():
                if not cell.is_empty():
                    has_any = True
                    if cell.note not in _NON_TRIGGER_NOTES:
                        return True, True
    return has_any, has_note


def get_loop_info(
    song: Song,
    subsong: int | None = None,
    *,
    max_steps: int = 250_000,
) -> LoopInfo:
    """Compute exact intro duration, loop duration, loop target, and termination reason for ``song``.

    :param song: Loaded :class:`~pulseroll.Song` instance (any of the 10 supported formats).
    :param subsong: 0-based subsong index (defaults to ``song.current_subsong``, i.e. ``0``).
    :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    sub_idx, _sub = song._resolve_subsong(subsong)
    info, _ = _simulate_for_loop_info(song, sub_idx, start_order=None, max_steps=steps_limit)
    return info


def _group_subsongs_by_orders(song: Song, sub_indices: list[int]) -> list[tuple[int, list[int]]]:
    """Group ``sub_indices`` that share the exact same ``OrderMatrix`` (e.g. AHX/HVL multi-subsong)."""
    groups: dict[int, list[int]] = {}
    order_keys: list[int] = []
    for sub_idx in sub_indices:
        oid = id(song.subsongs[sub_idx].orders)
        if oid not in groups:
            groups[oid] = []
            order_keys.append(oid)
        groups[oid].append(sub_idx)
    return [(groups[oid][0], groups[oid]) for oid in order_keys]


def find_unreachable_orders(
    song: Song,
    subsong: int | None = None,
    *,
    max_steps: int = 250_000,
) -> list[UnreachableOrderSpan]:
    """Find contiguous spans of order indices never reached by playback from declared entry points.

    When ``subsong`` is ``None``, checks all subsongs in ``song`` (unioning reachability
    across subsongs that share a single :class:`~pulseroll.OrderMatrix`, such as AHX and
    HivelyTracker); when an integer is provided, checks only that subsong. Order-list jump
    markers (such as RAD and A2M ``0x80 | target`` slots) are excluded from unreachable
    pattern spans.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    if subsong is None:
        sub_indices = list(range(len(song.subsongs)))
    else:
        sub_indices = [song._resolve_subsong(subsong)[0]]

    spans: list[UnreachableOrderSpan] = []
    for rep_idx, group_indices in _group_subsongs_by_orders(song, sub_indices):
        sub = song.subsongs[rep_idx]
        n_orders = song._effective_n_orders(sub)
        if n_orders <= 0:
            continue
        reachable: set[int] = set()
        jump_slots: set[int] = set()
        for s_idx in group_indices:
            info, _ = _simulate_for_loop_info(song, s_idx, start_order=None, max_steps=steps_limit)
            reachable.update(info.visited_orders)
            jump_slots.update(song._order_jump_slots(s_idx))
        unreach = [o for o in range(n_orders) if o not in reachable and o not in jump_slots]
        if not unreach:
            continue

        run: list[int] = [unreach[0]]
        for o in unreach[1:]:
            if o == run[-1] + 1:
                run.append(o)
            else:
                has_notes = any(_order_has_content(song, rep_idx, idx)[1] for idx in run)
                spans.append(
                    UnreachableOrderSpan(
                        subsong=rep_idx,
                        start_order=run[0],
                        end_order=run[-1],
                        orders=tuple(run),
                        has_notes=has_notes,
                    )
                )
                run = [o]
        has_notes = any(_order_has_content(song, rep_idx, idx)[1] for idx in run)
        spans.append(
            UnreachableOrderSpan(
                subsong=rep_idx,
                start_order=run[0],
                end_order=run[-1],
                orders=tuple(run),
                has_notes=has_notes,
            )
        )
    return spans


def discover_subsongs(
    song: Song,
    subsong: int | None = None,
    *,
    include_empty: bool = False,
    max_steps: int = 250_000,
) -> list[DiscoveredSubsong]:
    """Discover all declared subsongs plus hidden unreachable order components in ``song``.

    Traces each declared entry point first (``is_declared=True``), then simulates
    every remaining uncovered playable order index to identify disconnected hidden
    subsongs or alternate tracks (``is_declared=False``) together with their exact
    :class:`LoopInfo` durations. When ``subsong`` is ``None`` and multiple declared
    subsongs share one :class:`~pulseroll.OrderMatrix` (e.g. AHX and HivelyTracker),
    all declared subsongs contribute to the covered set before scanning for hidden
    components once per unique order matrix.

    :param song: Loaded :class:`~pulseroll.Song` instance.
    :param subsong: Optional 0-based subsong index to restrict scanning; ``None`` scans all subsongs.
    :param include_empty: When ``False`` (default), skips unreachable components whose newly
        covered orders contain no non-empty pattern cells at all (e.g. blank trailing padding).
    :param max_steps: Maximum visited rows safety bound per simulation before raising :exc:`RuntimeError`.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    include_empty_flag = validate_bool(include_empty, name="include_empty")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    if subsong is None:
        sub_indices = list(range(len(song.subsongs)))
    else:
        sub_indices = [song._resolve_subsong(subsong)[0]]

    discovered: list[DiscoveredSubsong] = []
    for rep_idx, group_indices in _group_subsongs_by_orders(song, sub_indices):
        rep_sub = song.subsongs[rep_idx]
        n_orders = song._effective_n_orders(rep_sub)
        covered: set[int] = set()
        jump_slots: set[int] = set()

        for s_idx in group_indices:
            sub = song.subsongs[s_idx]
            jump_slots.update(song._order_jump_slots(s_idx))
            decl_info, first_ord = _simulate_for_loop_info(song, s_idx, start_order=None, max_steps=steps_limit)
            decl_start = (
                first_ord
                if first_ord is not None
                else (sub.start_order if 0 <= sub.start_order < n_orders else 0)
            )
            decl_has_notes = any(_order_has_content(song, s_idx, o)[1] for o in decl_info.visited_orders)
            discovered.append(
                DiscoveredSubsong(
                    subsong=s_idx,
                    start_order=decl_start,
                    orders=decl_info.visited_orders,
                    is_declared=True,
                    has_notes=decl_has_notes,
                    loop_info=decl_info,
                )
            )
            if n_orders > 0:
                covered.add(decl_start)
            covered.update(decl_info.visited_orders)

        for candidate in range(n_orders):
            if candidate in covered or candidate in jump_slots:
                continue
            cand_info, cand_first = _simulate_for_loop_info(
                song, rep_idx, start_order=candidate, max_steps=steps_limit
            )
            new_orders = tuple(o for o in cand_info.visited_orders if o not in covered)
            covered.add(candidate)
            covered.update(cand_info.visited_orders)

            if not cand_info.visited_orders:
                continue

            new_has_any = any(_order_has_content(song, rep_idx, o)[0] for o in new_orders)
            if not include_empty_flag and not new_has_any:
                continue

            has_notes = any(_order_has_content(song, rep_idx, o)[1] for o in cand_info.visited_orders)
            discovered.append(
                DiscoveredSubsong(
                    subsong=rep_idx,
                    start_order=cand_first if cand_first is not None else candidate,
                    orders=cand_info.visited_orders,
                    is_declared=False,
                    has_notes=has_notes,
                    loop_info=cand_info,
                )
            )
    return discovered
