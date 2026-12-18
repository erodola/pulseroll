"""Sync-safe stem splitting (``split_stems``) and seamless song concatenation (``concatenate_songs``)."""

from __future__ import annotations

import copy as _copy
from collections.abc import Mapping, Sequence
from typing import Any, Literal, TypeVar

from ._validation import validate_bool, validate_int
from .effects import Effect
from .song import Song
from .types import Cell, Subsong, Track, _norm_cell_effects

__all__ = [
    "concatenate_songs",
    "split_stems",
]

_SongT = TypeVar("_SongT", bound=Song)

_ORDER_JUMP_CODE: dict[str, str] = {
    "fur": "0B",
    "dmf": "0B",
    "btm": "0B",
    "ftm": "B",
    "ahx": "B",
    "hvl": "B",
    "a2m": "B",
    "uge": "B",
}

_HALT_CODE: dict[str, str] = {
    "fur": "FF",
    "ftm": "C",
    "btm": "0C",
    "lsdj": "H",  # HFF only
}

_MAX_ORDERS_BY_FORMAT: dict[str, int] = {
    "fur": 256,
    "ftm": 128,
    "dmf": 128,
    "ahx": 999,
    "hvl": 999,
    "vt2": 256,
    "btm": 256,
    "rad": 128,
    "a2m": 128,
    "uge": 255,
    "arkos": 256,
    "lsdj": 256,
    "goattracker": 255,
}


# ===========================================================================
# Part 1: Sync-Safe Stem Splitting
# ===========================================================================


def _nonnull_effects(effects: Any) -> tuple[Effect, ...]:
    return tuple(fx for fx in _norm_cell_effects(effects) if fx is not None)


def _resolve_stem_groups(
    song: Song,
    sub_idx: int,
    sub: Subsong,
    *,
    groups: Mapping[str, Sequence[int]] | Sequence[Sequence[int]] | None,
    by: Literal["channel", "chip"],
) -> dict[str, tuple[int, ...]]:
    aux = song._auxiliary_song()
    total_ch = sub.n_channels + (aux.n_channels if aux is not None else 0)

    if groups is not None:
        resolved: dict[str, tuple[int, ...]] = {}
        if isinstance(groups, Mapping):
            if not groups:
                raise ValueError("groups mapping must not be empty.")
            for raw_name, ch_seq in groups.items():
                if not isinstance(raw_name, str) or not raw_name.strip():
                    raise ValueError("Each stem group name must be a non-empty str.")
                chs = _validate_group_channels(ch_seq, total_ch, name=raw_name)
                resolved[raw_name] = chs
            return resolved
        if isinstance(groups, (str, bytes, bytearray)) or not isinstance(groups, Sequence):
            raise TypeError(f"groups must be a mapping or sequence of channel groups, got {type(groups).__name__}.")
        if not groups:
            raise ValueError("groups sequence must not be empty.")
        for idx, ch_seq in enumerate(groups):
            gname = f"group_{idx}"
            resolved[gname] = _validate_group_channels(ch_seq, total_ch, name=gname)
        return resolved

    if by == "channel":
        result: dict[str, tuple[int, ...]] = {}
        seen_names: dict[str, int] = {}
        for ch in range(total_ch):
            if ch < sub.n_channels:
                base = song._midi_channel_name(sub_idx, ch, None)
            else:
                assert aux is not None
                base = f"Chip2 {aux._midi_channel_name(0, ch - sub.n_channels, None)}"
            count = seen_names.get(base, 0) + 1
            seen_names[base] = count
            key = base if count == 1 else f"{base} ({ch})"
            result[key] = (ch,)
        return result

    if by == "chip":
        return _group_channels_by_chip(song, sub_idx, sub)

    raise ValueError(f"Invalid by={by!r}; expected 'channel' or 'chip'.")


def _validate_group_channels(ch_seq: Any, total_ch: int, *, name: str) -> tuple[int, ...]:
    if isinstance(ch_seq, (str, bytes, bytearray)) or not isinstance(ch_seq, Sequence):
        raise TypeError(f"Group {name!r} channels must be a sequence of ints, got {type(ch_seq).__name__}.")
    if not ch_seq:
        raise ValueError(f"Group {name!r} must contain at least one channel.")
    out: list[int] = []
    seen: set[int] = set()
    for ch in ch_seq:
        c = validate_int(ch, min_value=0, max_value=total_ch - 1, name=f"groups[{name!r}] channel")
        if c not in seen:
            seen.add(c)
            out.append(c)
    return tuple(out)


def _group_channels_by_chip(song: Song, sub_idx: int, sub: Subsong) -> dict[str, tuple[int, ...]]:
    fmt = song.FORMAT_NAME
    raw_groups: list[tuple[str, tuple[int, ...]]] = []

    if fmt == "fur":
        from .formats.furnace.chips import chip_name
        from .formats.furnace.song import FurnaceSong

        if isinstance(song, FurnaceSong):
            cursor = 0
            for chip in song.chips:
                chs = tuple(range(cursor, min(cursor + chip.channels, sub.n_channels)))
                cursor += chip.channels
                if chs:
                    raw_groups.append((chip_name(chip.chip_id), chs))
    elif fmt == "vt2":
        aux = song._auxiliary_song()
        if aux is not None:
            raw_groups.append(("AY1", tuple(range(sub.n_channels))))
            raw_groups.append(("AY2", tuple(range(sub.n_channels, sub.n_channels + aux.n_channels))))
        else:
            raw_groups.append(("AY-3-8910", tuple(range(sub.n_channels))))
    elif fmt == "arkos":
        from .formats.arkos.instruments import ArkosSubsong

        if isinstance(sub, ArkosSubsong) and sub.psgs:
            cursor = 0
            for idx, psg in enumerate(sub.psgs):
                chs = tuple(range(cursor, min(cursor + 3, sub.n_channels)))
                cursor += 3
                if chs:
                    raw_groups.append((f"PSG {idx + 1} ({psg.psg_type})", chs))
    else:
        # Group contiguous channels sharing the same _channel_chip() label.
        cur_name: str | None = None
        cur_chs: list[int] = []
        for ch in range(sub.n_channels):
            label = song._channel_chip(sub_idx, ch) or "Chip"
            if label != cur_name:
                if cur_chs and cur_name is not None:
                    raw_groups.append((cur_name, tuple(cur_chs)))
                cur_name = label
                cur_chs = [ch]
            else:
                cur_chs.append(ch)
        if cur_chs and cur_name is not None:
            raw_groups.append((cur_name, tuple(cur_chs)))

    if not raw_groups:
        return {"Chip": tuple(range(sub.n_channels))}

    # Deduplicate identical chip names (e.g. dual YM2612 or dual AY-3-8910).
    counts: dict[str, int] = {}
    for name, _ in raw_groups:
        counts[name] = counts.get(name, 0) + 1
    seen: dict[str, int] = {}
    result: dict[str, tuple[int, ...]] = {}
    for name, chs in raw_groups:
        if counts[name] == 1:
            result[name] = chs
        else:
            seen[name] = seen.get(name, 0) + 1
            result[f"{name} #{seen[name]}"] = chs
    return result


def _is_timing_critical_effect(song: Song, fx: Effect) -> bool:
    """Return True if ``fx`` affects global playback timing, tempo, groove, or flow control."""
    if song._is_global_effect(fx):
        return True
    if song.FORMAT_NAME == "lsdj" and fx.code.upper() in ("T", "G", "H"):
        return True
    return False


def _is_relocatable_global_effect(song: Song, fx: Effect) -> bool:
    """Return True if ``fx`` can safely move from a muted channel to an active channel on the same row."""
    fmt = song.FORMAT_NAME
    if fmt == "lsdj":
        # LSDJ channels have independent grooves/hops; keep T/G/H on their native channel for exact tick parity.
        return False
    if fmt == "a2m" and fx.code.upper() == "Z":
        # ZCx/ZDx are per-channel pattern-loop state machines; keep them paired on their original silent channel.
        return False
    return song._is_global_effect(fx)


def _cell_has_free_effect_slot(
    song: Song,
    sub: Subsong,
    ch: int,
    cell: Cell,
    fx: Effect,
) -> tuple[bool, tuple[Effect | None, ...]]:
    """Try inserting ``fx`` into ``cell.effects`` without colliding with existing effects.

    Returns ``(placed, new_effects)``. Expands ``sub.effect_columns[ch]`` up to
    ``song.MAX_EFFECT_COLUMNS`` when needed and supported.
    """
    max_cols = type(song).MAX_EFFECT_COLUMNS
    cur_cols = max(1, sub.effect_columns[ch])
    effects = list(cell.effects)
    # Deduplicate exact identical global effect already present on the active channel.
    for existing in effects:
        if existing is not None and existing.code.upper() == fx.code.upper() and existing.param == fx.param:
            return True, tuple(effects)
    # Don't overwrite or duplicate a conflicting global effect from the same family on the same row.
    for existing in effects:
        if existing is not None and song._is_global_effect(existing) and song._same_global_effect_family(existing, fx):
            return False, tuple(effects)

    # First look for a None slot within cur_cols.
    for idx in range(min(len(effects), cur_cols)):
        if effects[idx] is None:
            effects[idx] = fx
            return True, tuple(effects)
    if len(effects) < cur_cols:
        effects.append(fx)
        return True, tuple(effects)

    # Expand effect_columns[ch] if format supports variable effect columns (Furnace, FTM, DMF, BTM, Arkos).
    if cur_cols < max_cols and song.FORMAT_NAME in ("fur", "ftm", "dmf", "btm", "arkos"):
        sub.effect_columns[ch] = cur_cols + 1
        effects.append(fx)
        return True, tuple(effects)

    return False, tuple(effects)


def _alloc_free_track_id(bank: Mapping[int, Track], max_tid: int) -> int | None:
    for tid in range(max_tid + 1):
        if tid not in bank:
            return tid
    return None


def _mute_channel_single_chip(
    stem: Song,
    sub_idx: int,
    keep_channels: set[int],
    *,
    relocate_global_effects: bool,
) -> None:
    """Mute all channels outside ``keep_channels`` on ``stem`` while keeping 100% timing lockstep."""
    fmt = stem.FORMAT_NAME
    sub = stem.subsongs[sub_idx]
    n_ch = sub.n_channels
    mute_channels = [ch for ch in range(n_ch) if ch not in keep_channels]
    if not mute_channels:
        return
    active_channels = sorted(keep_channels)

    if fmt == "lsdj":
        _mute_lsdj_stem(stem, sub_idx, keep_channels)
        return
    if fmt == "goattracker":
        _mute_goattracker_stem(stem, sub_idx, keep_channels, relocate_global_effects=relocate_global_effects)
        return
    if fmt in ("ahx", "hvl", "uge"):
        _mute_shared_pool_stem(stem, sub_idx, keep_channels, relocate_global_effects=relocate_global_effects)
        return

    # Whole-pattern formats (VT2, RAD, A2M) & per-channel bank formats (Furnace, FTM, DMF, BTM, Arkos).
    is_whole_pattern = fmt in ("vt2", "rad", "a2m")
    order_jumps: dict[int, int] = getattr(stem, "order_jumps", {}) or {}
    eff_orders = stem._effective_n_orders(sub)

    # Track order-reuse counts for active channels so relocating an effect onto a shared active track
    # clones that track on write when needed (preventing accidental leaks into other orders!).
    active_tid_orders: dict[tuple[int, int], set[int]] = {}
    if not is_whole_pattern:
        for o in range(eff_orders):
            for ach in active_channels:
                tid = stem._channel_order_track(sub, o, ach)
                if tid is not None:
                    active_tid_orders.setdefault((ach, tid), set()).add(o)

    # First pass: collect timing-critical effects from muted channels at each (order, row).
    # For whole-pattern formats, iterate unique used pattern IDs once.
    if is_whole_pattern:
        used_pats = sorted(
            {
                sub.orders.get(o, 0)
                for o in range(eff_orders)
                if o not in order_jumps
            }
        )
        for pat in used_pats:
            for mch in mute_channels:
                tr = sub.tracks[mch].get(pat)
                if tr is None:
                    continue
                for r, cell in list(tr.iter_nonempty()):
                    kept_fx: list[Effect] = []
                    for fx in _nonnull_effects(cell.effects):
                        if not _is_timing_critical_effect(stem, fx):
                            continue
                        placed = False
                        if relocate_global_effects and active_channels and _is_relocatable_global_effect(stem, fx):
                            for ach in active_channels:
                                atr = sub.tracks[ach].get(pat)
                                if atr is None or r >= atr.n_rows:
                                    continue
                                acell = atr.peek_cell(r)
                                ok, new_fx = _cell_has_free_effect_slot(stem, sub, ach, acell, fx)
                                if ok:
                                    upd = acell.copy()
                                    upd.effects = new_fx
                                    atr.set_cell(r, upd)
                                    placed = True
                                    break
                        if not placed:
                            kept_fx.append(fx)
                    if kept_fx:
                        tr.set_cell(r, Cell(note="", instrument=None, volume=None, effects=tuple(kept_fx)))
                    else:
                        tr.set_cell(r, Cell())
            # Clean format-specific per-cell side tables for muted channels.
            if fmt == "vt2":
                from .formats.vt2.song import VT2Song

                if isinstance(stem, VT2Song):
                    for key in [k for k in stem.cell_env_orn if k[0] == pat and k[2] in mute_channels]:
                        del stem.cell_env_orn[key]
            elif fmt == "rad":
                from .formats.rad.song import RADSong

                if isinstance(stem, RADSong):
                    rt = stem.retrigger_cells.get(pat)
                    if rt:
                        for coord in [c for c in rt if c[1] in mute_channels]:
                            rt.discard(coord)
                        if not rt:
                            del stem.retrigger_cells[pat]
            elif fmt == "a2m":
                from .formats.a2m.song import A2MSong

                if isinstance(stem, A2MSong):
                    fn = stem.fixed_note_cells.get(pat)
                    if fn:
                        for coord in [c for c in fn if c[1] in mute_channels]:
                            fn.discard(coord)
                        if not fn:
                            del stem.fixed_note_cells[pat]
        return

    # Per-channel bank formats (Furnace, FTM, DMF, BTM, Arkos):
    # Break any accidental aliasing between kept and muted tracks first.
    keep_track_ids = {
        id(sub.tracks[ach][tid])
        for ach in active_channels
        for tid in sub.tracks[ach]
    }
    for mch in mute_channels:
        for tid, tr in list(sub.tracks[mch].items()):
            if id(tr) in keep_track_ids:
                sub.tracks[mch][tid] = tr.copy()

    # For each order, inspect muted channels and relocate or retain timing-critical effects.
    # Track which muted (mch, tid) tracks have been cleaned vs need per-order relocation.
    # To avoid mutating a muted track before checking all orders it appears in, collect per-order relocations first.
    muted_tid_orders: dict[tuple[int, int], list[int]] = {}
    for o in range(eff_orders):
        for mch in mute_channels:
            tid = stem._channel_order_track(sub, o, mch)
            if tid is not None:
                muted_tid_orders.setdefault((mch, tid), []).append(o)

    for (mch, mtid), order_list in muted_tid_orders.items():
        mtr = sub.tracks[mch].get(mtid)
        if mtr is None:
            continue
        # Inspect every row of mtr.
        for r, cell in list(mtr.iter_nonempty()):
            timing_fxs = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
            retained_fx: list[Effect] = []
            for fx in timing_fxs:
                relocated_all = False
                if relocate_global_effects and active_channels and _is_relocatable_global_effect(stem, fx):
                    # Relocate onto an active channel for EVERY order where (mch, mtid) appears.
                    relocated_orders: list[tuple[int, int, int, Cell]] = []
                    can_all = True
                    for o in order_list:
                        placed_o = False
                        for ach in active_channels:
                            atid = stem._channel_order_track(sub, o, ach)
                            if atid is None:
                                continue
                            atr = sub.tracks[ach].get(atid)
                            if atr is None or r >= atr.n_rows:
                                continue
                            # Check whether (ach, atid) is reused at orders outside order_list;
                            # if so, we must clone it for order o before writing!
                            used_orders = active_tid_orders.get((ach, atid), {o})
                            needs_clone = not used_orders.issubset(order_list)
                            if needs_clone:
                                free_tid = _alloc_free_track_id(sub.tracks[ach], sub.orders._max_track_idx)
                                if free_tid is None:
                                    continue
                                cloned_tr = atr.copy()
                                sub.tracks[ach][free_tid] = cloned_tr
                                sub.orders.set(o, ach, free_tid)
                                used_orders.discard(o)
                                active_tid_orders[(ach, free_tid)] = {o}
                                atid = free_tid
                                atr = cloned_tr
                            acell = atr.peek_cell(r)
                            ok, new_fx = _cell_has_free_effect_slot(stem, sub, ach, acell, fx)
                            if ok:
                                upd = acell.copy()
                                upd.effects = new_fx
                                relocated_orders.append((ach, atid, r, upd))
                                placed_o = True
                                break
                        if not placed_o:
                            can_all = False
                            break
                    if can_all and relocated_orders:
                        for ach, atid, row_i, upd_cell in relocated_orders:
                            sub.tracks[ach][atid].set_cell(row_i, upd_cell)
                        relocated_all = True
                if not relocated_all:
                    retained_fx.append(fx)
            if retained_fx:
                mtr.set_cell(r, Cell(note="", instrument=None, volume=None, effects=tuple(retained_fx)))
            else:
                mtr.set_cell(r, Cell())

    # Clear unreferenced tracks on muted channels as well so stem has no leftover muted notes.
    for mch in mute_channels:
        for mtid, mtr in sub.tracks[mch].items():
            if (mch, mtid) in muted_tid_orders:
                continue
            for r, cell in list(mtr.iter_nonempty()):
                kept_fx = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
                if kept_fx:
                    mtr.set_cell(r, Cell(note="", instrument=None, volume=None, effects=tuple(kept_fx)))
                else:
                    mtr.set_cell(r, Cell())

    # On Arkos, keep ArkosPattern.track_indexes synchronized with any cloned tracks.
    if fmt == "arkos":
        stem.remove_unused_tracks(subsong=sub_idx)


def _mute_shared_pool_stem(
    stem: Song,
    sub_idx: int,
    keep_channels: set[int],
    *,
    relocate_global_effects: bool,
) -> None:
    fmt = stem.FORMAT_NAME
    sub = stem.subsongs[sub_idx]
    pool = sub.tracks[0]
    mute_channels = [ch for ch in range(sub.n_channels) if ch not in keep_channels]
    active_channels = sorted(keep_channels)
    eff_orders = stem._effective_n_orders(sub)
    max_tid = sub.orders._max_track_idx

    # Determine an empty track ID (track 0 on AHX/HVL; allocate one lazily on UGE).
    empty_tid: int | None = 0 if fmt in ("ahx", "hvl") and 0 in pool else None

    def _get_empty_tid() -> int:
        nonlocal empty_tid
        if empty_tid is not None:
            return empty_tid
        # Reuse any already-empty track in pool, or allocate a fresh one.
        for tid, tr in sorted(pool.items()):
            if tr.n_rows == sub.n_rows and all(c.is_empty() for _, c in tr.iter_nonempty()):
                empty_tid = tid
                return tid
        new_tid = _alloc_free_track_id(pool, max_tid)
        if new_tid is None:
            raise ValueError(f"{fmt.upper()} shared track pool is full; cannot allocate empty stem track.")
        pool[new_tid] = Track(sub.n_rows)
        empty_tid = new_tid
        return new_tid

    # Track pool reuse counts across all orders/channels so we clone before writing any relocated FX!
    tid_refs: dict[int, set[tuple[int, int]]] = {}
    for o in range(eff_orders):
        for ch in range(sub.n_channels):
            tid_refs.setdefault(sub.orders.get(o, ch), set()).add((o, ch))

    for o in range(eff_orders):
        for mch in mute_channels:
            mtid = sub.orders.get(o, mch)
            mtr = pool.get(mtid)
            if mtr is None:
                continue
            # Extract timing-critical effects from mtr.
            timing_by_row: dict[int, list[Effect]] = {}
            for r, cell in mtr.iter_nonempty():
                tfx = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
                if tfx:
                    timing_by_row[r] = tfx

            retained_by_row: dict[int, list[Effect]] = {}
            for r, tfx_list in timing_by_row.items():
                for fx in tfx_list:
                    placed = False
                    if relocate_global_effects and active_channels and _is_relocatable_global_effect(stem, fx):
                        for ach in active_channels:
                            atid = sub.orders.get(o, ach)
                            atr = pool.get(atid)
                            if atr is None or r >= atr.n_rows:
                                continue
                            # Clone if track 0 (immutable on AHX/HVL) or referenced at any other (order, ch).
                            refs = tid_refs.get(atid, {(o, ach)})
                            if (fmt in ("ahx", "hvl") and atid == 0) or len(refs) > 1:
                                free_tid = _alloc_free_track_id(pool, max_tid)
                                if free_tid is None:
                                    continue
                                cloned = atr.copy()
                                pool[free_tid] = cloned
                                sub.orders.set(o, ach, free_tid)
                                refs.discard((o, ach))
                                tid_refs[free_tid] = {(o, ach)}
                                atid = free_tid
                                atr = cloned
                            acell = atr.peek_cell(r)
                            ok, new_fx = _cell_has_free_effect_slot(stem, sub, ach, acell, fx)
                            if ok:
                                upd = acell.copy()
                                upd.effects = new_fx
                                atr.set_cell(r, upd)
                                placed = True
                                break
                    if not placed:
                        retained_by_row.setdefault(r, []).append(fx)

            if not retained_by_row:
                new_etid = _get_empty_tid()
                tid_refs.get(mtid, set()).discard((o, mch))
                sub.orders.set(o, mch, new_etid)
                tid_refs.setdefault(new_etid, set()).add((o, mch))
            else:
                # Build a silent global-effects-only track in a fresh slot so keep_channels is untouched.
                new_tid = _alloc_free_track_id(pool, max_tid)
                if new_tid is None:
                    raise ValueError(
                        f"{fmt.upper()} shared track pool is full; cannot isolate global timing effects on muted channel {mch}."
                    )
                silent_cells = {
                    r: Cell(note="", instrument=None, volume=None, effects=tuple(fxs))
                    for r, fxs in retained_by_row.items()
                }
                pool[new_tid] = Track._from_cells(mtr.n_rows, silent_cells)
                tid_refs.get(mtid, set()).discard((o, mch))
                sub.orders.set(o, mch, new_tid)
                tid_refs[new_tid] = {(o, mch)}


def _mute_goattracker_stem(
    stem: Song,
    sub_idx: int,
    keep_channels: set[int],
    *,
    relocate_global_effects: bool,
) -> None:
    del relocate_global_effects
    from .formats.goattracker.instruments import MAX_GT_PATTERNS
    from .formats.goattracker.song import GoatTrackerSong

    if not isinstance(stem, GoatTrackerSong):
        return
    pool = stem._shared_pool()
    sub_ols = stem.order_lists[sub_idx]
    mute_channels = [ch for ch in range(len(sub_ols)) if ch not in keep_channels]
    # Cache silent timing-only clones of muted patterns by source pattern ID.
    silent_cache: dict[int, int] = {}
    empty_pid: int | None = None

    def _get_empty_pid(n_rows: int) -> int:
        nonlocal empty_pid
        if empty_pid is not None:
            return empty_pid
        for pid, tr in sorted(pool.items()):
            if tr.n_rows == n_rows and all(c.is_empty() for _, c in tr.iter_nonempty()):
                empty_pid = pid
                return pid
        new_pid = _alloc_free_track_id(pool, MAX_GT_PATTERNS - 1)
        if new_pid is None:
            raise ValueError("GoatTracker pattern pool is full; cannot allocate silent stem pattern.")
        pool[new_pid] = Track(n_rows)
        empty_pid = new_pid
        return new_pid

    for mch in mute_channels:
        for step in sub_ols[mch].steps:
            old_pid = step.pattern
            if old_pid in silent_cache:
                step.pattern = silent_cache[old_pid]
                continue
            src = pool.get(old_pid)
            if src is None:
                continue
            timing_cells: dict[int, Cell] = {}
            for r, cell in src.iter_nonempty():
                tfx = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
                if tfx:
                    timing_cells[r] = Cell(note="", instrument=None, volume=None, effects=tuple(tfx))
            if not timing_cells:
                new_pid = _get_empty_pid(src.n_rows)
            else:
                alloc_pid = _alloc_free_track_id(pool, MAX_GT_PATTERNS - 1)
                if alloc_pid is None:
                    raise ValueError("GoatTracker pattern pool is full; cannot clone timing-only stem pattern.")
                pool[alloc_pid] = Track._from_cells(src.n_rows, timing_cells)
                new_pid = alloc_pid
            silent_cache[old_pid] = new_pid
            step.pattern = new_pid

    stem.sync_orders_from_order_lists(subsong=sub_idx)


def _mute_lsdj_stem(stem: Song, sub_idx: int, keep_channels: set[int]) -> None:
    from .formats.lsdj.instruments import LSDJ_CHAIN_COUNT, LSDJ_PHRASE_COUNT
    from .formats.lsdj.song import LSDJSong

    if not isinstance(stem, LSDJSong):
        return
    proj = stem._projects[sub_idx]
    mute_channels = [ch for ch in range(4) if ch not in keep_channels]

    # Collect chains & phrases used by kept channels so we NEVER mutate them.
    keep_chains: set[int] = set()
    for row in proj.song_chains:
        for kch in keep_channels:
            cid = row[kch]
            if cid is not None:
                keep_chains.add(cid)

    free_cids = [
        cid
        for cid in range(LSDJ_CHAIN_COUNT)
        if not proj.chains[cid].allocated and all(st.phrase is None for st in proj.chains[cid].steps)
    ]
    free_pids = [pid for pid in range(LSDJ_PHRASE_COUNT) if pid not in proj.phrases]

    chain_clone_map: dict[int, int] = {}
    phrase_silent_map: dict[int, int] = {}

    for r in range(len(proj.song_chains)):
        for mch in mute_channels:
            cid = proj.song_chains[r][mch]
            if cid is None:
                continue
            if cid in keep_chains:
                if cid not in chain_clone_map:
                    if not free_cids:
                        raise ValueError("LSDJ chain bank is full; cannot clone shared chain for stem.")
                    ncid = free_cids.pop(0)
                    proj.chains[ncid] = proj.chains[cid].copy()
                    proj.chains[ncid].allocated = True
                    chain_clone_map[cid] = ncid
                cid = chain_clone_map[cid]
                proj.song_chains[r][mch] = cid

            # Clone/strip every phrase in this muted chain so only T/G/H timing effects remain.
            for st in proj.chains[cid].steps:
                pid = st.phrase
                if pid is None:
                    continue
                if pid in phrase_silent_map:
                    st.phrase = phrase_silent_map[pid]
                    continue
                src = proj.phrases.get(pid)
                if src is None:
                    continue
                if not free_pids:
                    raise ValueError("LSDJ phrase bank is full; cannot isolate silent stem phrase.")
                npid = free_pids.pop(0)
                silent_cells: dict[int, Cell] = {}
                for row_i, cell in src.iter_nonempty():
                    tfx = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
                    if tfx:
                        silent_cells[row_i] = Cell(note="", instrument=None, volume=None, effects=tuple(tfx))
                proj.phrases[npid] = Track._from_cells(16, silent_cells)
                proj.phrase_allocated[npid] = True
                phrase_silent_map[pid] = npid
                st.phrase = npid

    stem.sync_orders(subsong=sub_idx)


def split_stems(
    song: _SongT,
    *,
    groups: Mapping[str, Sequence[int]] | Sequence[Sequence[int]] | None = None,
    by: Literal["channel", "chip"] = "channel",
    subsong: int | None = None,
    relocate_global_effects: bool = True,
    prune_unused: bool = False,
) -> dict[str, _SongT]:
    """Split ``song`` into independent sync-safe playable stem songs.

    Every returned stem preserves global timing, tempo, speed, groove, order
    jumps, and pattern breaks from muted channels (relocating global effects
    onto active channels where possible and falling back to silent muted-channel
    effect slots) so all stems play in exact lockstep with the source song.

    Parameters
    ----------
    song:
        Source :class:`Song` instance (never mutated).
    groups:
        Optional explicit channel groups, either a ``{stem_name: [ch, ...]}``
        mapping or a sequence of channel lists (named ``group_0``, ``group_1``, ...).
    by:
        Automatic grouping when ``groups`` is ``None``: ``"channel"`` (default,
        one stem per channel) or ``"chip"`` (one stem per sound chip instance).
    subsong:
        Optional 0-based subsong index to split (defaults to ``song.current_subsong``).
    relocate_global_effects:
        When ``True`` (default), relocate global timing/flow effects from muted
        channels onto active channels whenever a safe free slot exists.
    prune_unused:
        When ``True``, run :meth:`Song.remove_unused_tracks` and
        :meth:`Song.remove_unused_instruments` on each stem after splitting.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    reloc_flag = validate_bool(relocate_global_effects, name="relocate_global_effects")
    prune_flag = validate_bool(prune_unused, name="prune_unused")
    sub_idx, sub = song._resolve_subsong(subsong)

    group_map = _resolve_stem_groups(song, sub_idx, sub, groups=groups, by=by)
    stems: dict[str, _SongT] = {}
    base_n_ch = sub.n_channels

    for stem_name, group_chs in group_map.items():
        stem = song.copy()
        stem.current_subsong = sub_idx
        aux = stem._auxiliary_song()

        keep_primary = {ch for ch in group_chs if ch < base_n_ch}
        _mute_channel_single_chip(stem, sub_idx, keep_primary, relocate_global_effects=reloc_flag)

        if aux is not None:
            keep_aux = {ch - base_n_ch for ch in group_chs if ch >= base_n_ch}
            _mute_channel_single_chip(aux, 0, keep_aux, relocate_global_effects=reloc_flag)

        # On Arkos, mute digidrum event_tracks on stems unless ALL channels are kept or event_tracks have none.
        if stem.FORMAT_NAME == "arkos":
            from .formats.arkos.instruments import ArkosSubsong

            stem_sub = stem.subsongs[sub_idx]
            if isinstance(stem_sub, ArkosSubsong) and len(keep_primary) < base_n_ch:
                for et in stem_sub.event_tracks.values():
                    et.cells.clear()

        if prune_flag:
            stem.remove_unused_tracks(subsong=sub_idx)
            stem.remove_unused_instruments()
            if aux is not None:
                aux.remove_unused_tracks(subsong=0)
                aux.remove_unused_instruments()

        stems[stem_name] = stem

    return stems


# ===========================================================================
# Part 2: Seamless Song Concatenation
# ===========================================================================


def _check_concat_compatible(songs: Sequence[Song], resolved_subs: Sequence[tuple[int, Subsong]]) -> None:
    first = songs[0]
    first_sub = resolved_subs[0][1]
    fmt = first.FORMAT_NAME

    for idx in range(1, len(songs)):
        s = songs[idx]
        sub = resolved_subs[idx][1]
        if type(s) is not type(first):
            raise TypeError(
                f"Cannot concatenate {type(first).__name__} with {type(s).__name__}; all songs must have the same format."
            )
        if fmt == "fur":
            from .formats.furnace.song import FurnaceSong

            assert isinstance(first, FurnaceSong) and isinstance(s, FurnaceSong)
            sig0 = [(c.chip_id, c.channels) for c in first.chips]
            sig1 = [(c.chip_id, c.channels) for c in s.chips]
            if sig0 != sig1:
                raise ValueError(f"Furnace chip configuration mismatch at song[{idx}]: {sig0} != {sig1}.")
        elif fmt == "dmf":
            from .formats.dmf.song import DMFSong

            assert isinstance(first, DMFSong) and isinstance(s, DMFSong)
            if first.system_id != s.system_id:
                raise ValueError(
                    f"DefleMask system_id mismatch at song[{idx}]: 0x{first.system_id:02X} != 0x{s.system_id:02X}."
                )
        elif fmt == "ftm":
            from .formats.famitracker.song import FTMSong

            assert isinstance(first, FTMSong) and isinstance(s, FTMSong)
            if first.expansion != s.expansion or first.channel_ids != s.channel_ids:
                raise ValueError(
                    f"FamiTracker expansion/channel mismatch at song[{idx}]: "
                    f"expansion {first.expansion} != {s.expansion}."
                )
        elif fmt == "btm":
            from .formats.bambootracker.instruments import BTMSubsong

            if isinstance(first_sub, BTMSubsong) and isinstance(sub, BTMSubsong):
                if first_sub.song_type != sub.song_type:
                    raise ValueError(
                        f"BambooTracker song_type mismatch at song[{idx}]: {first_sub.song_type} != {sub.song_type}."
                    )
        elif fmt == "arkos":
            from .formats.arkos.instruments import ArkosSubsong

            assert isinstance(first_sub, ArkosSubsong) and isinstance(sub, ArkosSubsong)
            if len(first_sub.psgs) != len(sub.psgs):
                raise ValueError(
                    f"Arkos PSG count mismatch at song[{idx}]: {len(first_sub.psgs)} != {len(sub.psgs)}."
                )
        if sub.n_channels != first_sub.n_channels:
            raise ValueError(
                f"Channel count mismatch at song[{idx}]: expected {first_sub.n_channels}, got {sub.n_channels}."
            )
        if fmt in ("fur", "ftm", "dmf", "btm", "ahx", "hvl", "rad", "a2m", "uge"):
            if first_sub.n_rows != sub.n_rows:
                raise ValueError(
                    f"{fmt.upper()} requires uniform pattern length (n_rows) across concatenated songs "
                    f"({first_sub.n_rows} != {sub.n_rows})."
                )


def _merge_instruments_and_assets(
    dst: Song,
    src: Song,
    src_sub_idx: int,
) -> dict[int, int]:
    """Merge instruments (and format-native assets) used in ``src`` into ``dst``; return ``old->new`` map."""
    fmt = dst.FORMAT_NAME
    used_src = src.get_used_instruments(scope="order", order="sorted", subsong=src_sub_idx)
    if not used_src:
        return {}

    if fmt == "fur":
        return _merge_furnace_assets(dst, src, used_src)
    if fmt == "ftm":
        return _merge_ftm_assets(dst, src, used_src)
    if fmt == "dmf":
        return _merge_dmf_assets(dst, src, used_src)
    if fmt == "vt2":
        return _merge_vt2_assets(dst, src, used_src)
    if fmt == "uge":
        return _merge_uge_assets(dst, src)
    if fmt == "lsdj":
        return _merge_lsdj_assets(dst, src, src_sub_idx, used_src)
    if fmt == "arkos":
        return _merge_arkos_assets(dst, src, used_src)
    if fmt == "goattracker":
        return _merge_goattracker_assets(dst, src, used_src)

    # Generic dynamic-list formats (AHX, HVL, BTM, RAD, A2M)
    max_ins = type(dst).MAX_INSTRUMENTS
    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        inst_copy = _copy.deepcopy(src.instruments[old_idx])
        if max_ins is not None and len(dst.instruments) >= max_ins:
            raise ValueError(
                f"{fmt.upper()} instrument limit ({max_ins}) exceeded during concatenation."
            )
        new_idx = len(dst.instruments)
        if hasattr(inst_copy, "index"):
            # BTM/RAD/A2M use 0-based or 1-based index; preserve existing convention from dst.
            if fmt == "rad":
                inst_copy.index = new_idx + 1
            elif fmt == "btm":
                inst_copy.index = new_idx
        dst.instruments.append(inst_copy)
        remap[old_idx] = new_idx
    return remap


def _merge_furnace_assets(dst: Song, src: Song, used_src: list[int]) -> dict[int, int]:
    from .formats.furnace.song import FurnaceSong

    assert isinstance(dst, FurnaceSong) and isinstance(src, FurnaceSong)
    max_ins = FurnaceSong.MAX_INSTRUMENTS or 256

    # Merge wavetables and samples from src if referenced.
    w_offset = len(dst.wavetables)
    s_offset = len(dst.samples)
    if src.wavetables:
        if w_offset + len(src.wavetables) > 256:
            raise ValueError("Furnace wavetable limit (256) exceeded during concatenation.")
        dst.wavetables.extend(_copy.deepcopy(w) for w in src.wavetables)
    if src.samples:
        if s_offset + len(src.samples) > 256:
            raise ValueError("Furnace sample limit (256) exceeded during concatenation.")
        dst.samples.extend(_copy.deepcopy(s) for s in src.samples)

    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        if len(dst.instruments) >= max_ins:
            raise ValueError(f"Furnace instrument limit ({max_ins}) exceeded during concatenation.")
        ic = _copy.deepcopy(src.instruments[old_idx])
        if w_offset:
            if ic.wave_synth is not None:
                ic.wave_synth.wave1 += w_offset
                ic.wave_synth.wave2 += w_offset
            if ic.n163 is not None and ic.n163.wave >= 0:
                ic.n163.wave += w_offset
            for m in ic.macros:
                if m.code == 2:
                    m.data = [v + w_offset if v >= 0 else v for v in m.data]
        if s_offset and ic.sample_map is not None:
            if 0 <= ic.sample_map.init_sample < len(src.samples):
                ic.sample_map.init_sample += s_offset
            if ic.sample_map.sample_map:
                ic.sample_map.sample_map = [
                    (n, smp + s_offset if 0 <= smp < len(src.samples) else smp)
                    for n, smp in ic.sample_map.sample_map
                ]
        new_idx = len(dst.instruments)
        dst.instruments.append(ic)
        remap[old_idx] = new_idx
    return remap


def _merge_ftm_assets(dst: Song, src: Song, used_src: list[int]) -> dict[int, int]:
    from .formats.famitracker.instruments import INST_2A03, INST_N163, INST_S5B, INST_VRC6
    from .formats.famitracker.song import FTMSong

    assert isinstance(dst, FTMSong) and isinstance(src, FTMSong)
    chip_map = {INST_2A03: "2a03", INST_VRC6: "vrc6", INST_N163: "n163", INST_S5B: "s5b"}
    src_seqs = {(s.chip, s.seq_type, s.index): s for s in src.sequences}
    used_seq_ids: dict[tuple[str, int], set[int]] = {}
    for s in dst.sequences:
        used_seq_ids.setdefault((s.chip, s.seq_type), set()).add(s.index)
    seq_remap: dict[tuple[str, int, int], int] = {}

    # Merge DPCM samples referenced by used instruments.
    src_dpcm_by_1 = {s.index + 1: s for s in src.samples}
    dst_used_dpcm = {s.index for s in dst.samples}
    dpcm_remap_1: dict[int, int] = {}

    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        if len(dst.instruments) >= 64:
            raise ValueError("FamiTracker instrument limit (64) exceeded during concatenation.")
        ic = _copy.deepcopy(src.instruments[old_idx])
        chip_key = chip_map.get(ic.inst_type)
        if chip_key is not None:
            new_bindings: list[tuple[bool, int]] = []
            for stype, (enabled, sidx) in enumerate(ic.sequences):
                if not enabled:
                    new_bindings.append((False, 0))
                    continue
                skey = (chip_key, stype, sidx)
                if skey not in seq_remap:
                    taken = used_seq_ids.setdefault((chip_key, stype), set())
                    free_s = next((i for i in range(128) if i not in taken), None)
                    if free_s is None:
                        raise ValueError(f"FamiTracker sequence limit (128) exceeded for {chip_key} type {stype}.")
                    taken.add(free_s)
                    seq_remap[skey] = free_s
                    if skey in src_seqs:
                        sc = _copy.deepcopy(src_seqs[skey])
                        sc.index = free_s
                        dst.sequences.append(sc)
                new_bindings.append((True, seq_remap[skey]))
            ic.sequences = new_bindings

        if ic.dpcm_keymap:
            new_km: dict[int, tuple[int, int, int]] = {}
            for note_k, (s1, pl, dlt) in ic.dpcm_keymap.items():
                if s1 > 0 and s1 in src_dpcm_by_1:
                    if s1 not in dpcm_remap_1:
                        free_d = next((i for i in range(64) if i not in dst_used_dpcm), None)
                        if free_d is None:
                            raise ValueError("FamiTracker DPCM sample limit (64) exceeded during concatenation.")
                        dst_used_dpcm.add(free_d)
                        ds = _copy.deepcopy(src_dpcm_by_1[s1])
                        ds.index = free_d
                        dst.samples.append(ds)
                        dpcm_remap_1[s1] = free_d + 1
                    new_km[note_k] = (dpcm_remap_1[s1], pl, dlt)
            ic.dpcm_keymap = new_km

        new_idx = len(dst.instruments)
        ic.index = new_idx
        dst.instruments.append(ic)
        remap[old_idx] = new_idx
    return remap


def _merge_dmf_assets(dst: Song, src: Song, used_src: list[int]) -> dict[int, int]:
    from .formats.dmf.song import DMFSong

    assert isinstance(dst, DMFSong) and isinstance(src, DMFSong)
    w_offset = len(dst.wavetables)
    if src.wavetables:
        if w_offset + len(src.wavetables) > 256:
            raise ValueError("DefleMask wavetable limit (256) exceeded during concatenation.")
        dst.wavetables.extend(_copy.deepcopy(w) for w in src.wavetables)
    if src.samples:
        if len(dst.samples) + len(src.samples) > 256:
            raise ValueError("DefleMask sample limit (256) exceeded during concatenation.")
        dst.samples.extend(_copy.deepcopy(s) for s in src.samples)

    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        if len(dst.instruments) >= 256:
            raise ValueError("DefleMask instrument limit (256) exceeded during concatenation.")
        ic = _copy.deepcopy(src.instruments[old_idx])
        if w_offset and ic.wave_macro is not None:
            ic.wave_macro.values = [v + w_offset if v >= 0 else v for v in ic.wave_macro.values]
        new_idx = len(dst.instruments)
        dst.instruments.append(ic)
        remap[old_idx] = new_idx
    return remap


def _merge_vt2_assets(dst: Song, src: Song, used_src: list[int]) -> dict[int, int]:
    from .formats.vt2.song import VT2Song
    from .optimize import _vt2_sample_is_blank

    assert isinstance(dst, VT2Song) and isinstance(src, VT2Song)
    used_dst = set(dst.get_used_instruments(scope="order", order="sorted"))
    # Map existing 0-based indices
    dst_by_0 = {s.index - 1: idx for idx, s in enumerate(dst.instruments)}
    src_by_0 = {s.index - 1: s for s in src.instruments}
    free_slots = [
        i
        for i in range(VT2Song.MAX_INSTRUMENTS)
        if i not in used_dst and (i not in dst_by_0 or _vt2_sample_is_blank(dst.instruments[dst_by_0[i]]))
    ]
    remap: dict[int, int] = {}
    for old_0 in used_src:
        if old_0 not in src_by_0:
            continue
        if not free_slots:
            raise ValueError("Vortex Tracker II sample limit (31) exceeded during concatenation.")
        new_0 = free_slots.pop(0)
        sc = _copy.deepcopy(src_by_0[old_0])
        sc.index = new_0 + 1
        if new_0 in dst_by_0:
            dst.instruments[dst_by_0[new_0]] = sc
        else:
            dst.instruments.append(sc)
            dst_by_0[new_0] = len(dst.instruments) - 1
        remap[old_0] = new_0
    return remap


def _merge_uge_assets(dst: Song, src: Song) -> dict[int, int]:
    """Merge UGE bank-local instruments; returns flat ``bank*15 + local -> new_local`` mapping."""
    from .formats.uge.instruments import UGE_INSTRUMENTS_PER_BANK
    from .formats.uge.song import UGESong

    assert isinstance(dst, UGESong) and isinstance(src, UGESong)

    def _used_by_bank(song_obj: UGESong) -> tuple[set[int], set[int], set[int]]:
        d_u: set[int] = set()
        w_u: set[int] = set()
        n_u: set[int] = set()
        s = song_obj.subsongs[0]
        for o in range(s.n_orders):
            for ch in range(4):
                tr = s.get_track_at(o, ch)
                if tr is None:
                    continue
                tgt = d_u if ch < 2 else (w_u if ch == 2 else n_u)
                for _, cell in tr.iter_nonempty():
                    if cell.instrument is not None:
                        tgt.add(cell.instrument)
        return d_u, w_u, n_u

    dst_d, dst_w, dst_n = _used_by_bank(dst)
    src_d, src_w, src_n = _used_by_bank(src)
    remap: dict[int, int] = {}

    for bank_idx, (dst_used, src_used, dst_bank, src_bank) in enumerate(
        (
            (dst_d, src_d, dst._duty_instruments, src._duty_instruments),
            (dst_w, src_w, dst._wave_instruments, src._wave_instruments),
            (dst_n, src_n, dst._noise_instruments, src._noise_instruments),
        )
    ):
        free = [i for i in range(UGE_INSTRUMENTS_PER_BANK) if i not in dst_used]
        for old_local in sorted(src_used):
            if old_local < 0 or old_local >= UGE_INSTRUMENTS_PER_BANK:
                continue
            if not free:
                bank_name = ("duty", "wave", "noise")[bank_idx]
                raise ValueError(
                    f"hUGETracker {bank_name} instrument bank limit ({UGE_INSTRUMENTS_PER_BANK}) "
                    "exceeded during concatenation."
                )
            new_local = free.pop(0)
            dst_bank[new_local] = _copy.deepcopy(src_bank[old_local])
            remap[bank_idx * UGE_INSTRUMENTS_PER_BANK + old_local] = new_local
    return remap


def _merge_lsdj_assets(dst: Song, src: Song, src_sub_idx: int, used_src: list[int]) -> dict[int, int]:
    from .formats.lsdj.instruments import LSDJ_INSTRUMENT_COUNT
    from .formats.lsdj.song import LSDJSong

    assert isinstance(dst, LSDJSong) and isinstance(src, LSDJSong)
    dproj = dst._projects[0]
    sproj = src._projects[src_sub_idx]
    used_dst = set(dst.get_used_instruments(scope="order", order="sorted", subsong=0))
    free = [
        i
        for i in range(LSDJ_INSTRUMENT_COUNT)
        if i not in used_dst and not dproj.instruments[i].allocated
    ]
    remap: dict[int, int] = {}
    for old_i in used_src:
        if old_i < 0 or old_i >= LSDJ_INSTRUMENT_COUNT:
            continue
        if not free:
            raise ValueError(f"LSDJ instrument limit ({LSDJ_INSTRUMENT_COUNT}) exceeded during concatenation.")
        new_i = free.pop(0)
        dproj.instruments[new_i] = _copy.deepcopy(sproj.instruments[old_i])
        dproj.instruments[new_i].allocated = True
        if old_i < len(sproj._raw_instrument_names) and new_i < len(dproj._raw_instrument_names):
            dproj._raw_instrument_names[new_i] = sproj._raw_instrument_names[old_i]
        remap[old_i] = new_i
    return remap


def _merge_arkos_assets(dst: Song, src: Song, used_src: list[int]) -> dict[int, int]:
    from .formats.arkos.song import ArkosSong

    assert isinstance(dst, ArkosSong) and isinstance(src, ArkosSong)
    remap: dict[int, int] = {}
    for old_i in used_src:
        if old_i <= 0 or old_i >= len(src.instruments):
            continue
        if len(dst.instruments) >= 256:
            raise ValueError("Arkos instrument limit (255 playable slots) exceeded during concatenation.")
        new_i = len(dst.instruments)
        dst.instruments.append(_copy.deepcopy(src.instruments[old_i]))
        remap[old_i] = new_i
    return remap


def _merge_goattracker_assets(dst: Song, src: Song, used_src: list[int]) -> dict[int, int]:
    from .formats.goattracker.instruments import MAX_GT_INSTRUMENTS
    from .formats.goattracker.song import GoatTrackerSong

    assert isinstance(dst, GoatTrackerSong) and isinstance(src, GoatTrackerSong)
    limit = MAX_GT_INSTRUMENTS - 1  # Keep slot 63 available for initial-tempo override if present
    remap: dict[int, int] = {}
    for old_i in used_src:
        if old_i < 0 or old_i >= len(src.instruments):
            continue
        if len(dst.instruments) >= limit:
            raise ValueError(f"GoatTracker instrument limit ({limit}) exceeded during concatenation.")
        new_i = len(dst.instruments)
        dst.instruments.append(_copy.deepcopy(src.instruments[old_i]))
        remap[old_i] = new_i
    return remap


def _neutralize_and_offset_section_jumps(
    song: Song,
    sub: Subsong,
    *,
    section_start: int,
    section_end: int,
    is_final: bool,
    next_section_start: int | None,
    order_offset: int,
) -> None:
    """Adjust order-jump and halt effects in ``[section_start, section_end)``.

    - For non-final sections, backward loops and halts are redirected to
      ``next_section_start`` (or removed on the final row of the section so
      playback flows naturally into the next section).
    - Internal forward jumps and final-section jumps are shifted by ``order_offset``.
    """
    fmt = song.FORMAT_NAME
    jump_code = _ORDER_JUMP_CODE.get(fmt)
    halt_code = _HALT_CODE.get(fmt)
    if jump_code is None and halt_code is None:
        return
    order_jumps: dict[int, int] = getattr(song, "order_jumps", {}) or {}
    is_whole = fmt in ("vt2", "rad", "a2m")
    is_shared = sub.shared_track_pool

    # Track reuse map so we clone tracks before editing if shared outside [section_start, section_end).
    track_orders: dict[tuple[int, int], set[int]] = {}
    for o in range(sub.n_orders):
        if o in order_jumps:
            continue
        for ch in range(sub.n_channels):
            tid = sub.orders.get(o, ch)
            key = (-1 if is_shared else ch, tid)
            track_orders.setdefault(key, set()).add(o)

    def _make_jump(target_order: int) -> Effect | None:
        if jump_code is None:
            return None
        if fmt == "uge":
            return Effect("B", target_order + 1)
        return Effect(jump_code, target_order)

    # First ensure any track appearing in multiple orders within [section_start, section_end)
    # that has a jump/halt gets isolated per order if needed.
    for o in range(section_start, section_end):
        if o in order_jumps:
            continue
        is_last_order = o == section_end - 1
        for ch in range(sub.n_channels):
            tid = sub.orders.get(o, ch)
            bank = sub.tracks[0] if is_shared else sub.tracks[ch]
            tr = bank.get(tid)
            if tr is None:
                continue

            # Check whether this track contains any jump/halt effect needing edits.
            edits: dict[int, Cell] = {}
            for r, cell in tr.iter_nonempty():
                changed = False
                new_fx: list[Effect | None] = []
                for fx in cell.effects:
                    if fx is None:
                        new_fx.append(None)
                        continue
                    code = fx.code.upper()
                    # Handle order jumps
                    if jump_code is not None and code == jump_code and fx.param is not None:
                        if fmt == "uge" and fx.param == 0:
                            new_fx.append(fx)
                            continue
                        orig_target = (fx.param - 1) if fmt == "uge" else fx.param
                        shifted = orig_target + order_offset
                        if not is_final and next_section_start is not None:
                            # Backward loop or jump past section -> transition to next section!
                            if shifted <= o or shifted >= section_end:
                                if is_last_order and r == tr.n_rows - 1:
                                    # Natural fall-through to next_section_start
                                    changed = True
                                    continue
                                jmp = _make_jump(next_section_start)
                                if jmp is not None:
                                    new_fx.append(jmp)
                                changed = True
                                continue
                        if shifted != orig_target:
                            jmp = _make_jump(shifted)
                            if jmp is not None:
                                new_fx.append(jmp)
                            changed = True
                            continue
                        new_fx.append(fx)
                        continue

                    # Handle song halts on non-final sections
                    if not is_final and halt_code is not None and code == halt_code and next_section_start is not None:
                        if fmt == "lsdj" and fx.param != 0xFF:
                            new_fx.append(fx)
                            continue
                        if is_last_order and r == tr.n_rows - 1:
                            changed = True
                            continue
                        jmp = _make_jump(next_section_start)
                        if jmp is not None:
                            new_fx.append(jmp)
                        changed = True
                        continue

                    new_fx.append(fx)

                if changed:
                    upd = cell.copy()
                    upd.effects = tuple(new_fx)
                    edits[r] = upd

            if not edits:
                continue

            # Clone track if shared outside this order (except whole-pattern formats where all channels share pat).
            key = (-1 if is_shared else ch, tid)
            refs = track_orders.get(key, {o})
            if not is_whole and len(refs) > 1:
                free_tid = _alloc_free_track_id(bank, sub.orders._max_track_idx)
                if free_tid is not None:
                    cloned = tr.copy()
                    bank[free_tid] = cloned
                    sub.orders.set(o, ch, free_tid)
                    refs.discard(o)
                    track_orders[(-1 if is_shared else ch, free_tid)] = {o}
                    tr = cloned
            for r, upd_cell in edits.items():
                if upd_cell.is_empty():
                    tr.set_cell(r, Cell())
                else:
                    tr.set_cell(r, upd_cell)


def _inject_section_tempo_init(
    out: Song,
    out_sub: Subsong,
    section_start: int,
    prev_song: Song,
    prev_sub_idx: int,
    cur_song: Song,
    cur_sub_idx: int,
) -> None:
    """Inject initial speed/tempo commands at row 0 of ``section_start`` when tempo/speed changes."""
    fmt = out.FORMAT_NAME
    prev_sub = prev_song.subsongs[prev_sub_idx]
    cur_sub = cur_song.subsongs[cur_sub_idx]

    # Determine ending speed / tick_hz of previous section by simulating 1 loop.
    prev_end_speed = prev_sub.speeds[0] if prev_sub.speeds else 6
    prev_end_hz = prev_sub.tick_hz
    try:
        last_row = None
        for pr in prev_song.iter_playback_rows(subsong=prev_sub_idx):
            last_row = pr
        if last_row is not None:
            prev_end_speed = last_row.ticks
            prev_end_hz = last_row.tick_hz
    except Exception:
        pass

    cur_init_speed = cur_sub.speeds[0] if cur_sub.speeds else 6
    cur_init_hz = cur_sub.tick_hz

    effects_to_inject: list[Effect] = []
    if cur_init_speed != prev_end_speed:
        if fmt == "fur":
            if 1 <= cur_init_speed <= 0xFF:
                effects_to_inject.append(Effect("0F", cur_init_speed))
        elif fmt == "dmf":
            if 1 <= cur_init_speed <= 0xFF:
                effects_to_inject.append(Effect("0F", cur_init_speed))
            if len(cur_sub.speeds) > 1 and cur_sub.speeds[1] != cur_init_speed:
                effects_to_inject.append(Effect("09", cur_sub.speeds[1]))
        elif fmt == "ftm":
            if 1 <= cur_init_speed <= 0x1F:
                effects_to_inject.append(Effect("F", cur_init_speed))
        elif fmt == "btm":
            if 1 <= cur_init_speed <= 0x1F:
                effects_to_inject.append(Effect("0F", cur_init_speed))
        elif fmt in ("ahx", "hvl"):
            if 1 <= cur_init_speed <= 0x1F:
                effects_to_inject.append(Effect("F", cur_init_speed))
        elif fmt == "vt2":
            if 1 <= cur_init_speed <= 0xFF:
                effects_to_inject.append(Effect("B0", cur_init_speed))
        elif fmt == "rad":
            if 1 <= cur_init_speed <= 99:
                # RAD Fxx uses decimal parameter value stored directly in param
                effects_to_inject.append(Effect("F", cur_init_speed))
        elif fmt == "a2m":
            if 1 <= cur_init_speed <= 0xFF:
                effects_to_inject.append(Effect("F", cur_init_speed))
        elif fmt == "uge":
            if 1 <= cur_init_speed <= 0xFF:
                effects_to_inject.append(Effect("F", cur_init_speed))
        elif fmt == "goattracker":
            if 3 <= cur_init_speed <= 0x7F:
                effects_to_inject.append(Effect("F", cur_init_speed))

    if abs(cur_init_hz - prev_end_hz) > 0.05:
        if fmt == "ftm":
            from .formats.famitracker.blocks import FTMSubsong

            if isinstance(cur_sub, FTMSubsong) and 0x20 <= cur_sub.tempo <= 0xFF:
                effects_to_inject.append(Effect("F", cur_sub.tempo))
        elif fmt == "btm":
            from .formats.bambootracker.song import BambooTrackerSong

            if isinstance(cur_song, BambooTrackerSong):
                bpm = round(cur_sub.tick_hz * 2.5)
                if 0x20 <= bpm <= 0xFF:
                    effects_to_inject.append(Effect("0F", bpm))
        elif fmt == "a2m":
            hz_int = round(cur_init_hz)
            if 1 <= hz_int <= 0xFF:
                effects_to_inject.append(Effect("E", hz_int))
        elif fmt == "fur":
            bpm = round(cur_init_hz * 2.5)
            if 1 <= bpm <= 0xFF:
                effects_to_inject.append(Effect("F0", bpm))

    if not effects_to_inject:
        return

    # Place each effect at row 0 of section_start on any channel with a free slot.
    is_shared = out_sub.shared_track_pool
    is_whole = fmt in ("vt2", "rad", "a2m")
    for fx in effects_to_inject:
        for ch in range(out_sub.n_channels):
            tid = out_sub.orders.get(section_start, ch)
            bank = out_sub.tracks[0] if is_shared else out_sub.tracks[ch]
            tr = bank.get(tid)
            if tr is None or tr.n_rows == 0:
                continue
            # Clone if shared with any other order (unless whole-pattern).
            if not is_whole:
                reused = any(
                    out_sub.orders.get(o2, ch2) == tid
                    for o2 in range(out_sub.n_orders)
                    for ch2 in (range(out_sub.n_channels) if is_shared else (ch,))
                    if not (o2 == section_start and ch2 == ch)
                )
                if reused or (fmt in ("ahx", "hvl") and tid == 0):
                    free_tid = _alloc_free_track_id(bank, out_sub.orders._max_track_idx)
                    if free_tid is None:
                        continue
                    tr = tr.copy()
                    bank[free_tid] = tr
                    out_sub.orders.set(section_start, ch, free_tid)
            cell = tr.peek_cell(0)
            ok, new_fx = _cell_has_free_effect_slot(out, out_sub, ch, cell, fx)
            if ok:
                upd = cell.copy()
                upd.effects = new_fx
                tr.set_cell(0, upd)
                break


def _remap_track_copy(
    src_track: Track,
    inst_remap: dict[int, int],
    *,
    uge_channel: int | None = None,
) -> Track:
    if not inst_remap:
        return src_track.copy()
    new_cells: dict[int, Cell] = {}
    uge_bank_offset = 0
    if uge_channel is not None:
        uge_bank_offset = (0 if uge_channel < 2 else (1 if uge_channel == 2 else 2)) * 15
    for r, cell in src_track.iter_nonempty():
        c = cell.copy()
        if c.instrument is not None:
            lookup = (uge_bank_offset + c.instrument) if uge_channel is not None else c.instrument
            if lookup in inst_remap:
                c.instrument = inst_remap[lookup]
        new_cells[r] = c
    return Track._from_cells(src_track.n_rows, new_cells, name=src_track.name)


def _concat_goattracker(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
) -> Song:
    from .formats.goattracker.instruments import MAX_GT_PATTERNS, GoatOrderStep
    from .formats.goattracker.song import GoatTrackerSong

    out = songs[0].copy()
    assert isinstance(out, GoatTrackerSong)
    sub0_idx = resolved_subs[0][0]
    if sub0_idx != 0:
        out.order_lists = [out.order_lists[sub0_idx]]
        out.subsongs = [out.subsongs[sub0_idx]]
        out.current_subsong = 0
    else:
        out.order_lists = [out.order_lists[0]]
        out.subsongs = [out.subsongs[0]]
        out.current_subsong = 0

    pool = out._shared_pool()
    n_ch = out.n_channels
    last_step_offsets = [0] * n_ch

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, GoatTrackerSong)
        src_idx = resolved_subs[k][0]
        inst_remap = _merge_instruments_and_assets(out, src, src_idx)

        # Optional gap orders: allocate one empty pattern and append gap_orders steps per channel.
        if gap_orders > 0:
            gap_pid = _alloc_free_track_id(pool, MAX_GT_PATTERNS - 1)
            if gap_pid is None:
                raise ValueError("GoatTracker pattern pool limit exceeded during concatenation.")
            pool[gap_pid] = Track(out.subsongs[0].n_rows)
            for ch in range(n_ch):
                for _ in range(gap_orders):
                    out.order_lists[0][ch].steps.append(GoatOrderStep(pattern=gap_pid, repeat=1, transpose=0))

        # Clone src patterns into free pool IDs.
        src_pool = src._shared_pool()
        pid_remap: dict[int, int] = {}
        for ch in range(n_ch):
            last_step_offsets[ch] = len(out.order_lists[0][ch].steps)
            for step in src.order_lists[src_idx][ch].steps:
                old_p = step.pattern
                if old_p not in pid_remap:
                    new_p = _alloc_free_track_id(pool, MAX_GT_PATTERNS - 1)
                    if new_p is None:
                        raise ValueError("GoatTracker pattern pool limit (208) exceeded during concatenation.")
                    src_tr = src_pool.get(old_p)
                    pool[new_p] = (
                        _remap_track_copy(src_tr, inst_remap)
                        if src_tr is not None
                        else Track(out.subsongs[0].n_rows)
                    )
                    pid_remap[old_p] = new_p
                out.order_lists[0][ch].steps.append(
                    GoatOrderStep(
                        pattern=pid_remap[old_p],
                        repeat=step.repeat,
                        transpose=step.transpose,
                    )
                )

        # Preserve initial speed if different.
        if preserve_tempo:
            prev_spd = songs[k - 1].subsongs[resolved_subs[k - 1][0]].speeds[0]
            cur_spd = src.subsongs[src_idx].speeds[0]
            if cur_spd != prev_spd and 3 <= cur_spd <= 0x7F and out.order_lists[0][0].steps:
                first_step = out.order_lists[0][0].steps[last_step_offsets[0]]
                tr0 = pool.get(first_step.pattern)
                if tr0 is not None and tr0.n_rows > 0:
                    c0 = tr0.peek_cell(0)
                    ok, nfx = _cell_has_free_effect_slot(out, out.subsongs[0], 0, c0, Effect("F", cur_spd))
                    if ok:
                        upd = c0.copy()
                        upd.effects = nfx
                        tr0.set_cell(0, upd)

        # Set final loop target from the last song.
        if k == len(songs) - 1:
            for ch in range(n_ch):
                src_ol = src.order_lists[src_idx][ch]
                out.order_lists[0][ch].loop_step = min(
                    last_step_offsets[ch] + src_ol.loop_step,
                    len(out.order_lists[0][ch].steps),
                )

    out.sync_orders_from_order_lists(subsong=0)
    return out


def _concat_lsdj(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
) -> Song:
    from .formats.lsdj.instruments import LSDJ_CHAIN_COUNT, LSDJ_PHRASE_COUNT, LSDJ_SONG_ROW_COUNT
    from .formats.lsdj.song import LSDJSong

    out = songs[0].copy()
    assert isinstance(out, LSDJSong)
    sub0_idx = resolved_subs[0][0]
    if sub0_idx != 0:
        out._projects = [out._projects[sub0_idx]]
        out.subsongs = [out.subsongs[sub0_idx]]
        out._channel_steps = [out._channel_steps[sub0_idx]]
        out.current_subsong = 0
    elif len(out._projects) > 1:
        out._projects = [out._projects[0]]
        out.subsongs = [out.subsongs[0]]
        out._channel_steps = [out._channel_steps[0]]
        out.current_subsong = 0

    dproj = out._projects[0]

    def _active_song_rows(proj: Any) -> int:
        # Find length of contiguous block starting from first non-empty row across all 4 channels.
        max_len = 0
        for ch in range(4):
            r = 0
            while r < LSDJ_SONG_ROW_COUNT and proj.song_chains[r][ch] is not None:
                r += 1
            if r > max_len:
                max_len = r
        return max_len

    # Strip HFF halts from section 0 since len(songs) > 1.
    for pid, tr in list(dproj.phrases.items()):
        for row_i, cell in list(tr.iter_nonempty()):
            new_fx = [fx for fx in cell.effects if not (fx is not None and fx.code.upper() == "H" and fx.param == 0xFF)]
            if len(new_fx) != len(cell.effects):
                upd = cell.copy()
                upd.effects = tuple(new_fx)
                if upd.is_empty():
                    tr.set_cell(row_i, Cell())
                else:
                    tr.set_cell(row_i, upd)

    cursor_row = _active_song_rows(dproj)
    free_cids = [
        cid
        for cid in range(LSDJ_CHAIN_COUNT)
        if not dproj.chains[cid].allocated and all(st.phrase is None for st in dproj.chains[cid].steps)
    ]
    free_pids = [pid for pid in range(LSDJ_PHRASE_COUNT) if pid not in dproj.phrases]

    def _alloc_empty_chain() -> int:
        if not free_cids or not free_pids:
            raise ValueError("LSDJ chain/phrase bank full during concatenation.")
        cid = free_cids.pop(0)
        pid = free_pids.pop(0)
        dproj.phrases[pid] = Track(16)
        dproj.phrase_allocated[pid] = True
        dproj.chains[cid].steps[0].phrase = pid
        dproj.chains[cid].allocated = True
        return cid

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, LSDJSong)
        s_idx = resolved_subs[k][0]
        sproj = src._projects[s_idx]
        inst_remap = _merge_instruments_and_assets(out, src, s_idx)

        # Pad any shorter channel in dproj up to cursor_row so section k aligns across all 4 channels.
        pad_cid: int | None = None
        for ch in range(4):
            for r in range(cursor_row):
                if dproj.song_chains[r][ch] is None:
                    if pad_cid is None:
                        pad_cid = _alloc_empty_chain()
                    dproj.song_chains[r][ch] = pad_cid

        # Optional gap_orders
        if gap_orders > 0:
            if cursor_row + gap_orders > LSDJ_SONG_ROW_COUNT:
                raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
            if pad_cid is None:
                pad_cid = _alloc_empty_chain()
            for _ in range(gap_orders):
                for ch in range(4):
                    dproj.song_chains[cursor_row][ch] = pad_cid
                cursor_row += 1

        src_rows = _active_song_rows(sproj)
        if cursor_row + src_rows > LSDJ_SONG_ROW_COUNT:
            raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")

        is_final = k == len(songs) - 1
        c_remap: dict[int, int] = {}
        p_remap: dict[int, int] = {}
        section_first_row = cursor_row

        for r in range(src_rows):
            for ch in range(4):
                old_c = sproj.song_chains[r][ch]
                if old_c is None:
                    continue
                if old_c not in c_remap:
                    if not free_cids:
                        raise ValueError(f"LSDJ chain limit ({LSDJ_CHAIN_COUNT}) exceeded during concatenation.")
                    nc = free_cids.pop(0)
                    chain_copy = sproj.chains[old_c].copy()
                    chain_copy.allocated = True
                    for st in chain_copy.steps:
                        if st.phrase is None:
                            continue
                        old_p = st.phrase
                        if old_p not in p_remap:
                            if not free_pids:
                                raise ValueError(
                                    f"LSDJ phrase limit ({LSDJ_PHRASE_COUNT}) exceeded during concatenation."
                                )
                            np = free_pids.pop(0)
                            src_tr = sproj.phrases.get(old_p)
                            cloned_p = _remap_track_copy(src_tr, inst_remap) if src_tr is not None else Track(16)
                            if not is_final:
                                for row_i, cell in list(cloned_p.iter_nonempty()):
                                    nfx = [
                                        fx
                                        for fx in cell.effects
                                        if not (fx is not None and fx.code.upper() == "H" and fx.param == 0xFF)
                                    ]
                                    if len(nfx) != len(cell.effects):
                                        upd = cell.copy()
                                        upd.effects = tuple(nfx)
                                        if upd.is_empty():
                                            cloned_p.set_cell(row_i, Cell())
                                        else:
                                            cloned_p.set_cell(row_i, upd)
                            dproj.phrases[np] = cloned_p
                            dproj.phrase_allocated[np] = True
                            p_remap[old_p] = np
                        st.phrase = p_remap[old_p]
                    dproj.chains[nc] = chain_copy
                    c_remap[old_c] = nc
                dproj.song_chains[cursor_row + r][ch] = c_remap[old_c]

        # Inject tempo change Txx on row 0 of section k if tempo differs.
        if preserve_tempo:
            prev_tempo = songs[k - 1]._projects[resolved_subs[k - 1][0]].tempo  # type: ignore[attr-defined]
            if sproj.tempo != prev_tempo:
                t_byte = sproj.tempo & 0xFF
                for ch in range(4):
                    c0 = dproj.song_chains[section_first_row][ch]
                    if c0 is None:
                        continue
                    p0 = dproj.chains[c0].steps[0].phrase
                    if p0 is None or p0 not in dproj.phrases:
                        continue
                    tr0 = dproj.phrases[p0]
                    cell0 = tr0.peek_cell(0)
                    if not _norm_cell_effects(cell0.effects):
                        upd = cell0.copy()
                        upd.effects = (Effect("T", t_byte),)
                        tr0.set_cell(0, upd)
                        break

        cursor_row += src_rows

    out.sync_orders(subsong=0)
    return out


def _concat_arkos(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
) -> Song:
    from .formats.arkos.instruments import ArkosPattern, ArkosPosition, ArkosSpecialTrack, ArkosSubsong
    from .formats.arkos.song import ArkosSong

    out = songs[0].copy()
    assert isinstance(out, ArkosSong)
    sub0_idx = resolved_subs[0][0]
    if len(out.subsongs) > 1 or sub0_idx != 0:
        out.subsongs = [out.subsongs[sub0_idx]]
        out.current_subsong = 0
    out_sub = out.subsongs[0]
    assert isinstance(out_sub, ArkosSubsong)

    # Trim any inactive tail beyond end_position on song 0 before appending.
    eff0 = out._effective_n_orders(out_sub)
    while len(out_sub.orders) > eff0:
        out.delete_order(len(out_sub.orders) - 1, subsong=0)

    n_ch = out_sub.n_channels
    next_tid = max((max(b.keys(), default=-1) for b in out_sub.tracks), default=-1) + 1
    next_sp = max(out_sub.speed_tracks.keys(), default=-1) + 1
    next_ev = max(out_sub.event_tracks.keys(), default=-1) + 1
    last_section_start = 0

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, ArkosSong)
        s_idx = resolved_subs[k][0]
        src_sub = src.subsongs[s_idx]
        assert isinstance(src_sub, ArkosSubsong)
        inst_remap = _merge_instruments_and_assets(out, src, s_idx)

        # Optional gap orders
        if gap_orders > 0:
            if len(out_sub.orders) + gap_orders > 256:
                raise ValueError("Arkos order limit (256) exceeded during concatenation.")
            gap_row = []
            for ch in range(n_ch):
                out_sub.tracks[ch][next_tid] = Track(out_sub.n_rows)
                gap_row.append(next_tid)
                next_tid += 1
            gap_pat_idx = len(out_sub.patterns)
            out_sub.patterns.append(
                ArkosPattern(track_indexes=list(gap_row), speed_track_index=0, event_track_index=0)
            )
            for _ in range(gap_orders):
                out_sub.orders.append_order(list(gap_row), transposes=[0] * n_ch)
                out_sub.positions.append(
                    ArkosPosition(pattern_index=gap_pat_idx, height=out_sub.n_rows, transpositions=[0] * n_ch)
                )

        eff_k = src._effective_n_orders(src_sub)
        if len(out_sub.orders) + eff_k > 256:
            raise ValueError("Arkos order limit (256) exceeded during concatenation.")

        last_section_start = len(out_sub.orders)
        # Clone tracks, speed_tracks, event_tracks, patterns for src_sub.
        tr_remap: dict[tuple[int, int], int] = {}
        sp_remap: dict[int, int] = {}
        ev_remap: dict[int, int] = {}

        for pos_i in range(eff_k):
            src_pos = src_sub.positions[pos_i]
            src_pat = src_sub.patterns[src_pos.pattern_index]
            new_row: list[int] = []
            for ch in range(n_ch):
                old_t = src_sub.orders.get(pos_i, ch)
                tkey = (ch, old_t)
                if tkey not in tr_remap:
                    src_tr = src_sub.tracks[ch].get(old_t)
                    out_sub.tracks[ch][next_tid] = (
                        _remap_track_copy(src_tr, inst_remap)
                        if src_tr is not None
                        else Track(max(src_pos.height, out_sub.n_rows))
                    )
                    tr_remap[tkey] = next_tid
                    next_tid += 1
                new_row.append(tr_remap[tkey])

            old_sp = src_pat.speed_track_index
            if old_sp not in sp_remap:
                st_obj = src_sub.speed_tracks.get(old_sp)
                cells_sp = dict(st_obj.cells) if st_obj is not None else {}
                if cells_sp:
                    out_sub.speed_tracks[next_sp] = ArkosSpecialTrack(index=next_sp, cells=cells_sp)
                    sp_remap[old_sp] = next_sp
                    next_sp += 1
                else:
                    sp_remap[old_sp] = 0
            eff_sp = sp_remap[old_sp]

            # Preserve initial_speed at row 0 of section k's first position if different!
            if preserve_tempo and pos_i == 0 and src_sub.initial_speed != out_sub.initial_speed:
                # Clone speed track so we don't mutate a shared speed track used at later positions.
                base_st = out_sub.speed_tracks.get(eff_sp)
                st_cells = dict(base_st.cells) if base_st is not None else {}
                if 0 not in st_cells:
                    st_cells[0] = src_sub.initial_speed
                if next_sp == 0:
                    next_sp = 1
                out_sub.speed_tracks[next_sp] = ArkosSpecialTrack(index=next_sp, cells=st_cells)
                eff_sp = next_sp
                next_sp += 1

            old_ev = src_pat.event_track_index
            if old_ev not in ev_remap:
                et_obj = src_sub.event_tracks.get(old_ev)
                cells_ev = (
                    {r: inst_remap.get(v, v) for r, v in et_obj.cells.items()}
                    if et_obj is not None
                    else {}
                )
                if cells_ev:
                    out_sub.event_tracks[next_ev] = ArkosSpecialTrack(index=next_ev, cells=cells_ev)
                    ev_remap[old_ev] = next_ev
                    next_ev += 1
                else:
                    ev_remap[old_ev] = 0

            new_pat_idx = len(out_sub.patterns)
            out_sub.patterns.append(
                ArkosPattern(
                    track_indexes=list(new_row),
                    speed_track_index=eff_sp,
                    event_track_index=ev_remap[old_ev],
                    color_argb=src_pat.color_argb,
                )
            )
            out_sub.orders.append_order(list(new_row), transposes=list(src_pos.transpositions))
            out_sub.positions.append(
                ArkosPosition(
                    pattern_index=new_pat_idx,
                    height=src_pos.height,
                    transpositions=list(src_pos.transpositions),
                )
            )
            if src_pos.height > out_sub.n_rows:
                out_sub.n_rows = src_pos.height

        if k == len(songs) - 1:
            out_sub.end_position = len(out_sub.positions) - 1
            out_sub.loop_start_position = min(
                last_section_start + src_sub.loop_start_position,
                out_sub.end_position,
            )
            out_sub.restart_order = out_sub.loop_start_position

    out.remove_unused_tracks(subsong=0)
    return out


def concatenate_songs(
    songs: Sequence[_SongT],
    *,
    subsong: int | Sequence[int | None] | None = None,
    gap_orders: int = 0,
    title: str | None = None,
    author: str | None = None,
    preserve_tempo: bool = True,
) -> _SongT:
    """Concatenate two or more compatible songs sequentially into one playable module.

    Remaps order tables, track/pattern indices, instruments, wavetables,
    samples, and format-native side tables cleanly, neutralizes intermediate
    loop/halt jumps so each section flows into the next, and injects speed/tempo
    initialization commands at section boundaries when ``preserve_tempo=True``.
    """
    if isinstance(songs, (str, bytes, bytearray)) or not isinstance(songs, Sequence):
        raise TypeError(f"Expected a sequence of Song instances, got {type(songs).__name__}.")
    if not songs:
        raise ValueError("concatenate_songs requires at least one Song.")
    for idx, s in enumerate(songs):
        if not isinstance(s, Song):
            raise TypeError(f"songs[{idx}] must be a Song, got {type(s).__name__}.")
    gap = validate_int(gap_orders, min_value=0, max_value=64, name="gap_orders")
    tempo_flag = validate_bool(preserve_tempo, name="preserve_tempo")
    if title is not None and not isinstance(title, str):
        raise TypeError(f"title must be str or None, got {type(title).__name__}.")
    if author is not None and not isinstance(author, str):
        raise TypeError(f"author must be str or None, got {type(author).__name__}.")

    # Resolve per-song subsong indices.
    if subsong is None or isinstance(subsong, int):
        sub_args: list[int | None] = [subsong] * len(songs)
    elif isinstance(subsong, Sequence) and not isinstance(subsong, (str, bytes, bytearray)):
        if len(subsong) != len(songs):
            raise ValueError(f"subsong sequence length ({len(subsong)}) must match songs length ({len(songs)}).")
        sub_args = list(subsong)
    else:
        raise TypeError(f"subsong must be int, sequence of int|None, or None, got {type(subsong).__name__}.")

    resolved_subs = [s._resolve_subsong(sa) for s, sa in zip(songs, sub_args)]
    _check_concat_compatible(songs, resolved_subs)

    if len(songs) == 1:
        out_single = songs[0].copy()
        out_single.current_subsong = resolved_subs[0][0]
        if title is not None:
            out_single.title = title
        if author is not None:
            out_single.author = author
        return out_single

    fmt = songs[0].FORMAT_NAME
    if fmt == "goattracker":
        result: Any = _concat_goattracker(songs, resolved_subs, gap_orders=gap, preserve_tempo=tempo_flag)
    elif fmt == "lsdj":
        result = _concat_lsdj(songs, resolved_subs, gap_orders=gap, preserve_tempo=tempo_flag)
    elif fmt == "arkos":
        result = _concat_arkos(songs, resolved_subs, gap_orders=gap, preserve_tempo=tempo_flag)
    else:
        result = _concat_order_matrix_songs(songs, resolved_subs, gap_orders=gap, preserve_tempo=tempo_flag)

    if title is not None:
        result.title = title
    if author is not None:
        result.author = author
    return result  # type: ignore[no-any-return]


def _concat_order_matrix_songs(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
) -> Song:
    out = songs[0].copy()
    fmt = out.FORMAT_NAME
    sub0_idx = resolved_subs[0][0]
    if len(out.subsongs) > 1 or sub0_idx != 0:
        out.subsongs = [out.subsongs[sub0_idx]]
        out.current_subsong = 0
    out_sub = out.subsongs[0]

    # On AHX/HVL, if subsong 0 started after order 0, keep full order table starting at start_order.
    if fmt in ("ahx", "hvl") and out_sub.start_order > 0:
        out_sub.start_order = 0

    max_orders = _MAX_ORDERS_BY_FORMAT.get(fmt, 256)
    is_whole = fmt in ("vt2", "rad", "a2m")
    is_shared = out_sub.shared_track_pool
    n_ch = out_sub.n_channels
    out_jumps: dict[int, int] | None = getattr(out, "order_jumps", None)

    # Strip trailing order_jumps from section 0 (on RAD/A2M) so section 0 flows into section 1!
    if out_jumps:
        while out_sub.n_orders > 0 and (out_sub.n_orders - 1) in out_jumps:
            last_o = out_sub.n_orders - 1
            del out_jumps[last_o]
            out_sub.orders.remove_order(last_o)

    section_ranges: list[tuple[int, int, int]] = []  # (start_order, end_order, order_offset_from_src)
    sec0_end = out_sub.n_orders
    section_ranges.append((0, sec0_end, 0))

    # Append gap + sections 1..N-1.
    for k in range(1, len(songs)):
        src = songs[k]
        src_idx, src_sub = resolved_subs[k]
        src_jumps: dict[int, int] = getattr(src, "order_jumps", {}) or {}
        inst_remap = _merge_instruments_and_assets(out, src, src_idx)

        # Optional gap_orders
        if gap_orders > 0:
            if out_sub.n_orders + gap_orders > max_orders:
                raise ValueError(f"{fmt.upper()} order limit ({max_orders}) exceeded during concatenation.")
            gap_row = _allocate_empty_order_row(out, out_sub, is_whole=is_whole, is_shared=is_shared)
            tr_zeros = [0] * n_ch if out_sub.orders._transposes is not None else None
            for _ in range(gap_orders):
                out_sub.orders.append_order(list(gap_row), transposes=tr_zeros)

        # Effective order range of src (strip trailing jump slots on non-final RAD/A2M sections).
        src_n_orders = src._effective_n_orders(src_sub)
        if src_jumps and k < len(songs) - 1:
            while src_n_orders > 0 and (src_n_orders - 1) in src_jumps:
                src_n_orders -= 1

        if out_sub.n_orders + src_n_orders > max_orders:
            raise ValueError(f"{fmt.upper()} order limit ({max_orders}) exceeded during concatenation.")

        sec_start = out_sub.n_orders

        if is_whole:
            pat_remap: dict[int, int] = {}
            for o in range(src_n_orders):
                if o in src_jumps:
                    out_sub.orders.append_order([0] * n_ch)
                    if out_jumps is not None:
                        out_jumps[sec_start + o] = sec_start + src_jumps[o]
                    continue
                old_p = src_sub.orders.get(o, 0)
                if old_p not in pat_remap:
                    new_p = _alloc_free_track_id(out_sub.tracks[0], out_sub.orders._max_track_idx)
                    if new_p is None:
                        raise ValueError(f"{fmt.upper()} pattern limit exceeded during concatenation.")
                    for ch in range(n_ch):
                        src_tr = src_sub.tracks[ch].get(old_p)
                        out_sub.tracks[ch][new_p] = (
                            _remap_track_copy(src_tr, inst_remap)
                            if src_tr is not None
                            else Track(src_sub.n_rows)
                        )
                    _copy_whole_pattern_side_tables(out, src, old_p, new_p)
                    pat_remap[old_p] = new_p
                np = pat_remap[old_p]
                out_sub.orders.append_order([np] * n_ch)
        elif is_shared:
            pool = out_sub.tracks[0]
            src_pool = src_sub.tracks[0]
            tid_remap: dict[int, int] = {}
            if fmt in ("ahx", "hvl") and 0 in pool:
                tid_remap[0] = 0
            for o in range(src_n_orders):
                row_tids: list[int] = []
                for ch in range(n_ch):
                    old_t = src_sub.orders.get(o, ch)
                    # For UGE, tracks can differ in bank-local instrument remapping per channel!
                    if fmt == "uge":
                        key_t = (ch, old_t)
                        new_t = _alloc_free_track_id(pool, out_sub.orders._max_track_idx)
                        if new_t is None:
                            raise ValueError("hUGETracker pattern pool limit exceeded during concatenation.")
                        src_tr = src_pool.get(old_t)
                        pool[new_t] = (
                            _remap_track_copy(src_tr, inst_remap, uge_channel=ch)
                            if src_tr is not None
                            else Track(src_sub.n_rows)
                        )
                        if getattr(src, "_raw_cell_volumes", None):
                            for (pid_v, r_v), val_v in src._raw_cell_volumes.items():  # type: ignore[attr-defined]
                                if pid_v == old_t:
                                    out._raw_cell_volumes[(new_t, r_v)] = val_v  # type: ignore[attr-defined]
                        del key_t
                        row_tids.append(new_t)
                    else:
                        if old_t not in tid_remap:
                            new_t = _alloc_free_track_id(pool, out_sub.orders._max_track_idx)
                            if new_t is None:
                                raise ValueError(f"{fmt.upper()} track pool limit exceeded during concatenation.")
                            src_tr = src_pool.get(old_t)
                            pool[new_t] = (
                                _remap_track_copy(src_tr, inst_remap)
                                if src_tr is not None
                                else Track(src_sub.n_rows)
                            )
                            tid_remap[old_t] = new_t
                        row_tids.append(tid_remap[old_t])
                tr_vals = (
                    list(src_sub.orders._transposes[o])
                    if out_sub.orders._transposes is not None and src_sub.orders._transposes is not None
                    else ([0] * n_ch if out_sub.orders._transposes is not None else None)
                )
                out_sub.orders.append_order(row_tids, transposes=tr_vals)
        else:
            # Per-channel track banks (Furnace, FTM, DMF, BTM)
            ch_remaps: list[dict[int, int]] = [{} for _ in range(n_ch)]
            # Ensure effect_columns[ch] accommodates src's effect column count.
            for ch in range(n_ch):
                if src_sub.effect_columns[ch] > out_sub.effect_columns[ch]:
                    out_sub.effect_columns[ch] = src_sub.effect_columns[ch]
            for o in range(src_n_orders):
                row_tids = []
                for ch in range(n_ch):
                    old_t = src_sub.orders.get(o, ch)
                    if old_t not in ch_remaps[ch]:
                        new_t = _alloc_free_track_id(out_sub.tracks[ch], out_sub.orders._max_track_idx)
                        if new_t is None:
                            raise ValueError(
                                f"{fmt.upper()} track limit exceeded on channel {ch} during concatenation."
                            )
                        src_tr = src_sub.tracks[ch].get(old_t)
                        out_sub.tracks[ch][new_t] = (
                            _remap_track_copy(src_tr, inst_remap)
                            if src_tr is not None
                            else Track(src_sub.n_rows)
                        )
                        ch_remaps[ch][old_t] = new_t
                    row_tids.append(ch_remaps[ch][old_t])
                out_sub.orders.append_order(row_tids)

        sec_end = out_sub.n_orders
        section_ranges.append((sec_start, sec_end, sec_start))

        # Preserve VT2 restart_order (loop point) from final section.
        if fmt == "vt2" and k == len(songs) - 1:
            out_sub.restart_order = min(sec_start + src_sub.restart_order, max(0, out_sub.n_orders - 1))

    # Neutralize intermediate loops/halts & offset jumps for every section now that all section starts are known.
    for idx_s, (s_start, s_end, s_offset) in enumerate(section_ranges):
        is_final = idx_s == len(section_ranges) - 1
        next_start = None if is_final else section_ranges[idx_s + 1][0]
        _neutralize_and_offset_section_jumps(
            out,
            out_sub,
            section_start=s_start,
            section_end=s_end,
            is_final=is_final,
            next_section_start=next_start,
            order_offset=s_offset,
        )
        # Also redirect any mid-section RAD/A2M order_jumps in non-final sections that loop backward.
        if not is_final and out_jumps and next_start is not None:
            for slot in list(out_jumps):
                if s_start <= slot < s_end:
                    tgt = out_jumps[slot]
                    if tgt <= slot or tgt >= s_end:
                        out_jumps[slot] = next_start

    # Inject tempo/speed initializations at section boundaries 1..N-1.
    if preserve_tempo:
        for k in range(1, len(songs)):
            s_start = section_ranges[k][0]
            if s_start < out_sub.n_orders:
                _inject_section_tempo_init(
                    out,
                    out_sub,
                    s_start,
                    songs[k - 1],
                    resolved_subs[k - 1][0],
                    songs[k],
                    resolved_subs[k][0],
                )

    return out


def _allocate_empty_order_row(
    out: Song,
    out_sub: Subsong,
    *,
    is_whole: bool,
    is_shared: bool,
) -> list[int]:
    fmt = out.FORMAT_NAME
    n_ch = out_sub.n_channels
    if is_whole:
        new_p = _alloc_free_track_id(out_sub.tracks[0], out_sub.orders._max_track_idx)
        if new_p is None:
            raise ValueError(f"{fmt.upper()} pattern limit exceeded while inserting gap orders.")
        for ch in range(n_ch):
            out_sub.tracks[ch][new_p] = Track(out_sub.n_rows)
        return [new_p] * n_ch
    if is_shared:
        pool = out_sub.tracks[0]
        if fmt in ("ahx", "hvl") and 0 in pool:
            return [0] * n_ch
        new_t = _alloc_free_track_id(pool, out_sub.orders._max_track_idx)
        if new_t is None:
            raise ValueError(f"{fmt.upper()} track pool limit exceeded while inserting gap orders.")
        pool[new_t] = Track(out_sub.n_rows)
        return [new_t] * n_ch
    row: list[int] = []
    for ch in range(n_ch):
        new_t = _alloc_free_track_id(out_sub.tracks[ch], out_sub.orders._max_track_idx)
        if new_t is None:
            raise ValueError(f"{fmt.upper()} track limit exceeded while inserting gap orders.")
        out_sub.tracks[ch][new_t] = Track(out_sub.n_rows)
        row.append(new_t)
    return row


def _copy_whole_pattern_side_tables(dst: Song, src: Song, old_p: int, new_p: int) -> None:
    fmt = dst.FORMAT_NAME
    if fmt == "vt2":
        from .formats.vt2.song import VT2Song

        assert isinstance(dst, VT2Song) and isinstance(src, VT2Song)
        if old_p in src.pattern_env_noise:
            dst.pattern_env_noise[new_p] = dict(src.pattern_env_noise[old_p])
        for (p, r, ch), val in src.cell_env_orn.items():
            if p == old_p:
                dst.cell_env_orn[(new_p, r, ch)] = val
    elif fmt == "rad":
        from .formats.rad.song import RADSong

        assert isinstance(dst, RADSong) and isinstance(src, RADSong)
        if old_p in src.retrigger_cells:
            dst.retrigger_cells[new_p] = set(src.retrigger_cells[old_p])
    elif fmt == "a2m":
        from .formats.a2m.song import A2MSong

        assert isinstance(dst, A2MSong) and isinstance(src, A2MSong)
        if old_p in src.fixed_note_cells:
            dst.fixed_note_cells[new_p] = set(src.fixed_note_cells[old_p])
        if old_p in src.pattern_names:
            dst.pattern_names[new_p] = src.pattern_names[old_p]
