"""Exact loop-point timing, unreachable-order reporting, and hidden-subsong discovery."""

from __future__ import annotations

from dataclasses import dataclass

from ._validation import ECHO_NOTE_SLOTS, NON_TRIGGER_SPECIAL_NOTES, validate_bool, validate_int
from .song import Song
from .timing import TerminationReason, _LoopTracker, _PlaybackOutcome

__all__ = [
    "DiscoveredSubsong",
    "LoopInfo",
    "UnreachableOrderSpan",
    "discover_subsongs",
    "find_unreachable_orders",
    "get_loop_info",
]

_NON_TRIGGER_NOTES = frozenset({""}) | NON_TRIGGER_SPECIAL_NOTES | frozenset(ECHO_NOTE_SLOTS)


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
        """Total duration in seconds through the first steady-state loop (``loop_info.total_seconds``)."""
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
    raw_outcome = song._simulate_outcome(
        sub_idx,
        start_order=start_order,
        max_steps=max_steps,
        steady_state_loops=True,
    )
    combined = song._combine_loop_outcome(
        sub_idx,
        raw_outcome,
        start_order=start_order,
        max_steps=max_steps,
    )
    return _outcome_to_loop_info(sub_idx, combined), raw_outcome.first_order


def _order_has_content(
    song: Song,
    sub_idx: int,
    order_idx: int,
    cache: dict[tuple[int, int], tuple[bool, bool]] | None = None,
) -> tuple[bool, bool]:
    """Return ``(has_any_cell, has_note_trigger)`` for ``order_idx`` without materializing empty cells."""
    if cache is not None:
        key = (sub_idx, order_idx)
        cached = cache.get(key)
        if cached is not None:
            return cached
    sub = song.subsongs[sub_idx]
    has_any = False
    for ch in range(sub.n_channels):
        tid = song._channel_order_track(sub, order_idx, ch)
        if tid is None:
            continue
        tr = sub.get_track(ch, tid)
        if tr is None:
            continue
        for _, cell in tr.iter_nonempty():
            has_any = True
            if cell.note not in _NON_TRIGGER_NOTES:
                if cache is not None:
                    cache[(sub_idx, order_idx)] = (True, True)
                return True, True
    res = (has_any, False)
    if cache is not None:
        cache[(sub_idx, order_idx)] = res
    return res


def _simulate_hidden_candidate(
    song: Song,
    sub_idx: int,
    *,
    start_order: int,
    covered: set[int],
    max_steps: int,
) -> tuple[LoopInfo, int | None]:
    """Simulate a hidden-subsong candidate, stopping cleanly before absorbing already-covered orders."""
    tracker = _LoopTracker(max_loops=1)
    first_order: int | None = None
    kept_orders: set[int] = set()
    kept_rows = 0
    kept_ticks = 0
    last_end_sec = 0.0
    hit_covered = False

    for step in song._simulate_playback_rows(
        sub_idx,
        start_order=start_order,
        max_loops=1,
        max_steps=max_steps,
        include_cells=False,
        steady_state_loops=True,
        tracker=tracker,
    ):
        rv = step.row_view
        if rv.order_idx in covered:
            hit_covered = True
            break
        if first_order is None:
            first_order = rv.order_idx
        if step.step_orders:
            for so in step.step_orders:
                if so not in covered:
                    kept_orders.add(so)
        else:
            kept_orders.add(rv.order_idx)
        kept_rows += 1
        kept_ticks += rv.ticks
        last_end_sec = rv.end_sec

    if hit_covered:
        return (
            LoopInfo(
                subsong=sub_idx,
                loops=False,
                intro_seconds=last_end_sec,
                loop_seconds=0.0,
                total_seconds=last_end_sec,
                loop_target=None,
                termination_reason="empty" if kept_rows == 0 else "order_end",
                visited_rows=kept_rows,
                visited_orders=tuple(sorted(kept_orders)),
                intro_ticks=kept_ticks,
                loop_ticks=0,
                total_ticks=kept_ticks,
            ),
            first_order,
        )

    if tracker.outcome is not None:
        combined = song._combine_loop_outcome(
            sub_idx,
            tracker.outcome,
            start_order=start_order,
            max_steps=max_steps,
        )
        return _outcome_to_loop_info(sub_idx, combined), first_order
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


def _build_shared_matrix_peer_map(song: Song) -> dict[int, list[int]]:
    """Map ``id(subsong.orders) -> list[subsong_idx]`` once in O(M) time."""
    peers: dict[int, list[int]] = {}
    for i, sub in enumerate(song.subsongs):
        oid = id(sub.orders)
        bucket = peers.get(oid)
        if bucket is None:
            peers[oid] = [i]
        else:
            bucket.append(i)
    return peers


def get_loop_info(
    song: Song,
    subsong: int | None = None,
    *,
    max_steps: int = 250_000,
    start_order: int | None = None,
) -> LoopInfo:
    """Compute exact intro duration, loop duration, loop target, and termination reason for ``song``.

    :param song: Loaded :class:`~pulseroll.song.Song` instance (any of the 10 supported formats).
    :param subsong: 0-based subsong index (defaults to ``song.current_subsong``).
    :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
    :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    sub_idx, sub = song._resolve_subsong(subsong)
    start_ord = song._validate_start_order(sub, start_order)
    info, _ = _simulate_for_loop_info(song, sub_idx, start_order=start_ord, max_steps=steps_limit)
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


def _unreachable_spans_from_reachable(
    song: Song,
    rep_idx: int,
    reachable: set[int],
    jump_slots: set[int],
    content_cache: dict[tuple[int, int], tuple[bool, bool]],
) -> list[UnreachableOrderSpan]:
    """Build contiguous :class:`UnreachableOrderSpan` entries for one ``OrderMatrix``."""
    n_orders = song._effective_n_orders(song.subsongs[rep_idx])
    if n_orders <= 0:
        return []
    unreach = [o for o in range(n_orders) if o not in reachable and o not in jump_slots]
    if not unreach:
        return []
    spans: list[UnreachableOrderSpan] = []
    run: list[int] = [unreach[0]]
    for o in unreach[1:]:
        if o == run[-1] + 1:
            run.append(o)
        else:
            has_notes = any(_order_has_content(song, rep_idx, idx, content_cache)[1] for idx in run)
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
    has_notes = any(_order_has_content(song, rep_idx, idx, content_cache)[1] for idx in run)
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


def find_unreachable_orders(
    song: Song,
    subsong: int | None = None,
    *,
    max_steps: int = 250_000,
) -> list[UnreachableOrderSpan]:
    """Find contiguous spans of order indices never reached by playback from declared entry points.

    When ``subsong`` is ``None``, checks all subsongs in ``song``; when an integer
    is provided, checks that subsong's order matrix. On formats where multiple declared
    subsongs share a single :class:`~pulseroll.types.OrderMatrix` (such as AHX and
    HivelyTracker), reachability is always unioned across all declared subsongs sharing
    that matrix so sibling declared subsongs are never falsely flagged as unreachable.
    Order-list jump markers (such as RAD and A2M ``0x80 | target`` slots) are excluded
    from unreachable pattern spans.

    :param song: Loaded :class:`~pulseroll.song.Song` instance.
    :param subsong: Optional 0-based subsong index to restrict scanning; ``None`` scans all subsongs.
    :param max_steps: Maximum visited rows safety bound per simulation before raising :exc:`RuntimeError`.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
    if subsong is None:
        sub_indices = list(range(len(song.subsongs)))
    else:
        sub_indices = [song._resolve_subsong(subsong)[0]]

    peer_map = _build_shared_matrix_peer_map(song)
    content_cache: dict[tuple[int, int], tuple[bool, bool]] = {}
    spans: list[UnreachableOrderSpan] = []
    for rep_idx, _group_indices in _group_subsongs_by_orders(song, sub_indices):
        sub = song.subsongs[rep_idx]
        if song._effective_n_orders(sub) <= 0:
            continue
        # Always union reachability across every declared subsong sharing this OrderMatrix.
        peer_indices = peer_map[id(sub.orders)]
        reachable: set[int] = set()
        jump_slots: set[int] = set()
        for s_idx in peer_indices:
            info, _ = _simulate_for_loop_info(song, s_idx, start_order=None, max_steps=steps_limit)
            reachable.update(info.visited_orders)
            jump_slots.update(song._order_jump_slots(s_idx))
        spans.extend(_unreachable_spans_from_reachable(song, rep_idx, reachable, jump_slots, content_cache))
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
    :class:`LoopInfo` durations. Hidden-candidate simulations stop cleanly before
    absorbing orders already owned by declared or previously discovered subsongs.
    When multiple declared subsongs share one :class:`~pulseroll.types.OrderMatrix`
    (e.g. AHX and HivelyTracker), all sibling declared subsongs contribute to the
    covered set so they are never misclassified as hidden tracks.

    :param song: Loaded :class:`~pulseroll.song.Song` instance.
    :param subsong: Optional 0-based subsong index to restrict scanning; ``None`` scans all subsongs.
    :param include_empty: When ``False`` (default), skips unreachable components whose newly
        covered orders contain no non-empty pattern cells at all (e.g. blank trailing padding
        or blank separator patterns).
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

    peer_map = _build_shared_matrix_peer_map(song)
    content_cache: dict[tuple[int, int], tuple[bool, bool]] = {}
    discovered: list[DiscoveredSubsong] = []
    for rep_idx, group_indices in _group_subsongs_by_orders(song, sub_indices):
        rep_sub = song.subsongs[rep_idx]
        n_orders = song._effective_n_orders(rep_sub)
        covered: set[int] = set()
        jump_slots: set[int] = set()
        group_set = set(group_indices)

        # Always account for all sibling declared subsongs sharing this OrderMatrix.
        for s_idx in peer_map[id(rep_sub.orders)]:
            sub = song.subsongs[s_idx]
            jump_slots.update(song._order_jump_slots(s_idx))
            decl_info, first_ord = _simulate_for_loop_info(song, s_idx, start_order=None, max_steps=steps_limit)
            decl_start = (
                first_ord
                if first_ord is not None
                else (sub.start_order if 0 <= sub.start_order < n_orders else 0)
            )
            if s_idx in group_set:
                decl_has_notes = (
                    any(_order_has_content(song, s_idx, o, content_cache)[1] for o in decl_info.visited_orders)
                    or song._extra_subsong_has_notes(s_idx, start_order=None, max_steps=steps_limit)
                )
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
            if not include_empty_flag and not _order_has_content(song, rep_idx, candidate, content_cache)[0]:
                # Skip leading blank separator/padding orders without marking them covered,
                # so a later hidden subsong jumping back into a blank rest bar is not truncated.
                continue
            cand_info, cand_first = _simulate_hidden_candidate(
                song,
                rep_idx,
                start_order=candidate,
                covered=covered,
                max_steps=steps_limit,
            )
            new_orders = tuple(o for o in cand_info.visited_orders if o not in covered)
            covered.add(candidate)
            covered.update(cand_info.visited_orders)

            if not cand_info.visited_orders:
                continue

            new_has_any = any(_order_has_content(song, rep_idx, o, content_cache)[0] for o in new_orders)
            if not include_empty_flag and not new_has_any:
                continue

            has_notes = (
                any(_order_has_content(song, rep_idx, o, content_cache)[1] for o in cand_info.visited_orders)
                or song._extra_subsong_has_notes(rep_idx, start_order=candidate, max_steps=steps_limit)
            )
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
