"""Sync-safe stem splitting (``split_stems``) and seamless song concatenation (``concatenate_songs``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any, Literal, TypeVar

from ._concat import _concatenate_songs
from ._validation import validate_bool, validate_int
from .effects import Effect
from .song import Song
from .types import Cell, Subsong, Track, _norm_cell_effects

__all__ = [
    "concatenate_songs",
    "split_stems",
]

_SongT = TypeVar("_SongT", bound=Song)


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


def _ym2612_dac_channel_map(song: Song, sub_idx: int) -> dict[int, int]:
    """Map every YM2612 channel index to its chip instance's FM6/DAC channel index."""
    fmt = song.FORMAT_NAME
    sub = song.subsongs[sub_idx]
    dac_map: dict[int, int] = {}
    if fmt == "fur":
        from .formats.furnace.chips import FUR_YM2612_CHIP_IDS, FUR_YM2612_EXT_CHIP_IDS
        from .formats.furnace.song import FurnaceSong

        if isinstance(song, FurnaceSong):
            cursor = 0
            for chip in song.chips:
                if chip.chip_id in FUR_YM2612_CHIP_IDS or chip.chip_id in FUR_YM2612_EXT_CHIP_IDS:
                    # FM6 is local ch 5 on standard YM2612 (6ch), local ch 8 on Extended Ch3 (9ch/11ch/13ch), local ch 9 on CSM (10ch).
                    if chip.chip_id == 0xC1:  # CSM
                        fm6_local = 9
                    elif chip.chip_id in FUR_YM2612_EXT_CHIP_IDS:
                        fm6_local = 8
                    else:
                        fm6_local = 5
                    fm6_ch = cursor + fm6_local
                    if fm6_ch < sub.n_channels:
                        for local in range(chip.channels):
                            if cursor + local < sub.n_channels:
                                dac_map[cursor + local] = fm6_ch
                cursor += chip.channels
    elif fmt == "dmf":
        from .formats.dmf.song import DMFSong
        from .formats.dmf.systems import DMF_SYSTEM_GENESIS, DMF_SYSTEM_GENESIS_EXT

        if isinstance(song, DMFSong):
            if song.system_id == DMF_SYSTEM_GENESIS and sub.n_channels >= 6:
                for ch in range(6):
                    dac_map[ch] = 5
            elif song.system_id == DMF_SYSTEM_GENESIS_EXT and sub.n_channels >= 9:
                for ch in range(9):
                    dac_map[ch] = 8
    return dac_map


def _is_timing_critical_effect(
    song: Song,
    fx: Effect,
    *,
    ch: int = -1,
    keep_channels: AbstractSet[int] = frozenset(),
    ym2612_dac_map: Mapping[int, int] = {},
) -> bool:
    """Return True if ``fx`` affects global playback timing, flow control, or chip-global YM2612 DAC state."""
    if song._is_global_effect(fx):
        return True
    if song.FORMAT_NAME == "lsdj" and fx.code.upper() in ("T", "G", "H"):
        return True
    if song.FORMAT_NAME == "goattracker" and fx.code.upper() in ("E", "F"):
        # GT2 per-channel tempo (F80..FFF) shifts when muted channels hit global F0x/Exx!
        return True
    if (
        fx.code.upper() == "17"
        and ch in ym2612_dac_map
        and ym2612_dac_map[ch] in keep_channels
    ):
        return True
    return False


def _is_relocatable_global_effect(
    song: Song,
    fx: Effect,
    *,
    ch: int = -1,
    keep_channels: AbstractSet[int] = frozenset(),
    ym2612_dac_map: Mapping[int, int] = {},
) -> bool:
    """Return True if ``fx`` can safely move from a muted channel to an active channel on the same row."""
    fmt = song.FORMAT_NAME
    if fmt == "lsdj":
        # LSDJ channels have independent grooves/hops; keep T/G/H on their native channel for exact tick parity.
        return False
    if fmt == "a2m" and fx.code.upper() == "Z":
        # ZCx/ZDx are per-channel pattern-loop state machines; keep them paired on their original silent channel.
        return False
    if (
        fx.code.upper() == "17"
        and ch in ym2612_dac_map
        and ym2612_dac_map[ch] in keep_channels
    ):
        return True
    return song._is_global_effect(fx)


def _same_stem_effect_family(
    song: Song,
    a: Effect,
    b: Effect,
    *,
    ch_a: int,
    ch_b: int,
    ym2612_dac_map: Mapping[int, int],
) -> bool:
    if a.code.upper() == "17" and b.code.upper() == "17":
        return ym2612_dac_map.get(ch_a, -1) == ym2612_dac_map.get(ch_b, -2)
    if a.code.upper() == "17" or b.code.upper() == "17":
        return False
    return song._same_global_effect_family(a, b)


def _resolve_row_winning_muted_effects(
    song: Song,
    row_effects_by_ch: Sequence[tuple[int, Sequence[Effect]]],
    keep_channels: set[int],
    ym2612_dac_map: Mapping[int, int],
) -> list[tuple[int, Effect, int]]:
    """Resolve rightmost winning global/chip-global effects on muted channels for one row.

    Returns ``[(win_ch, win_fx, min_active_ch), ...]`` where ``min_active_ch`` is the
    smallest active channel index allowed to receive ``win_fx`` without inverting
    left-to-right row execution precedence against any same-family effect already on an
    active channel.
    """
    # Group all timing/chip-global effects on this row by family in exact (ch, col) execution order.
    families: list[list[tuple[int, Effect]]] = []
    for ch, fxs in row_effects_by_ch:
        for fx in fxs:
            if not _is_timing_critical_effect(
                song,
                fx,
                ch=ch,
                keep_channels=keep_channels,
                ym2612_dac_map=ym2612_dac_map,
            ):
                continue
            placed_fam = False
            for fam in families:
                ref_ch, ref_fx = fam[-1]
                if _same_stem_effect_family(
                    song,
                    ref_fx,
                    fx,
                    ch_a=ref_ch,
                    ch_b=ch,
                    ym2612_dac_map=ym2612_dac_map,
                ):
                    fam.append((ch, fx))
                    placed_fam = True
                    break
            if not placed_fam:
                families.append([(ch, fx)])

    winners: list[tuple[int, Effect, int]] = []
    for fam in families:
        win_ch, win_fx = fam[-1]
        if win_ch in keep_channels:
            # Active channel already owns the rightmost winning effect -> drop shadowed muted effects.
            continue
        active_left = [c for c, _ in fam[:-1] if c in keep_channels]
        min_active_ch = (max(active_left) + 1) if active_left else 0
        winners.append((win_ch, win_fx, min_active_ch))
    return winners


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


def _used_order_tids(
    sub: Subsong,
    ch: int | None,
    *,
    skip_orders: AbstractSet[int] = frozenset(),
) -> set[int]:
    """Collect all track/pattern IDs referenced in ``sub.orders`` (including sparse empty IDs)."""
    used: set[int] = set()
    n_ord = sub.n_orders
    if ch is None:
        for o in range(n_ord):
            if o in skip_orders:
                continue
            for c in range(sub.n_channels):
                used.add(sub.orders.get(o, c))
    else:
        for o in range(n_ord):
            if o in skip_orders:
                continue
            used.add(sub.orders.get(o, ch))
    return used


def _alloc_free_track_id(
    bank: Mapping[int, Track],
    max_tid: int,
    *,
    used_tids: AbstractSet[int] = frozenset(),
) -> int | None:
    for tid in range(max_tid + 1):
        if tid not in bank and tid not in used_tids:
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
    ym2612_dac_map = _ym2612_dac_channel_map(stem, sub_idx)

    if fmt == "lsdj":
        _mute_lsdj_stem(stem, sub_idx, keep_channels)
        return
    if fmt == "goattracker":
        _mute_goattracker_stem(stem, sub_idx, keep_channels, relocate_global_effects=relocate_global_effects)
        return
    if fmt == "sf2":
        _mute_sf2_stem(stem, sub_idx, keep_channels)
        return
    if fmt in ("ahx", "hvl", "uge"):
        _mute_shared_pool_stem(stem, sub_idx, keep_channels, relocate_global_effects=relocate_global_effects)
        return

    # Whole-pattern formats (VT2, RAD, A2M) & per-channel bank formats (Furnace, FTM, DMF, BTM, Arkos).
    is_whole_pattern = fmt in ("vt2", "rad", "a2m")
    order_jumps: dict[int, int] = getattr(stem, "order_jumps", {}) or {}
    eff_orders = stem._effective_n_orders(sub)

    if is_whole_pattern:
        used_pats = sorted(
            {
                sub.orders.get(o, 0)
                for o in range(eff_orders)
                if o not in order_jumps
            }
        )
        for pat in used_pats:
            # Determine max row count across channels in this pattern.
            max_rows = max(
                (sub.tracks[ch][pat].n_rows for ch in range(n_ch) if pat in sub.tracks[ch]),
                default=sub.n_rows,
            )
            # Collect per-row effects across all channels before mutating muted channels,
            # so rightmost-winner global-effect precedence is preserved exactly.
            retained_by_mch: dict[tuple[int, int], list[Effect]] = {}
            for r in range(max_rows):
                row_fx_by_ch: list[tuple[int, Sequence[Effect]]] = []
                for ch in range(n_ch):
                    tr = sub.tracks[ch].get(pat)
                    if tr is None or r >= tr.n_rows:
                        continue
                    c = tr._peek_fast(r)
                    if c is not None and c.effects:
                        nf = _nonnull_effects(c.effects)
                        if nf:
                            row_fx_by_ch.append((ch, nf))
                if not row_fx_by_ch:
                    continue
                winners = _resolve_row_winning_muted_effects(stem, row_fx_by_ch, keep_channels, ym2612_dac_map)
                for win_ch, win_fx, min_ach in winners:
                    placed = False
                    if (
                        relocate_global_effects
                        and active_channels
                        and _is_relocatable_global_effect(
                            stem,
                            win_fx,
                            ch=win_ch,
                            keep_channels=keep_channels,
                            ym2612_dac_map=ym2612_dac_map,
                        )
                    ):
                        for ach in active_channels:
                            if ach < min_ach:
                                continue
                            atr = sub.tracks[ach].get(pat)
                            if atr is None or r >= atr.n_rows:
                                continue
                            acell = atr.peek_cell(r)
                            ok, new_fx = _cell_has_free_effect_slot(stem, sub, ach, acell, win_fx)
                            if ok:
                                upd = acell.copy()
                                upd.effects = new_fx
                                atr.set_cell(r, upd)
                                placed = True
                                break
                    if not placed:
                        retained_by_mch.setdefault((win_ch, r), []).append(win_fx)

            # Clear all muted channels in this pattern, writing back only retained un-relocated winners.
            for mch in mute_channels:
                tr = sub.tracks[mch].get(pat)
                if tr is None:
                    continue
                for r, _cell in list(tr.iter_nonempty()):
                    kept = retained_by_mch.get((mch, r))
                    if kept:
                        tr.set_cell(r, Cell(note="", instrument=None, volume=None, effects=tuple(kept)))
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

    # Track ALL order-referenced TIDs (including sparse missing ones!) per channel so _alloc_free_track_id
    # NEVER clobbers an empty sparse track referenced in sub.orders!
    used_tids_by_ch: list[set[int]] = [_used_order_tids(sub, ch) for ch in range(n_ch)]
    tid_orders_by_ch: list[dict[int, set[int]]] = [{} for _ in range(n_ch)]
    for o in range(eff_orders):
        for ch in range(n_ch):
            ord_tid = stem._channel_order_track(sub, o, ch)
            if ord_tid is not None:
                tid_orders_by_ch[ch].setdefault(ord_tid, set()).add(o)

    # Process order-by-order, row-by-row, resolving rightmost-winner global/chip-global effects
    # BEFORE stripping muted channels, cloning any track on write if it is shared across orders!
    # First snapshot all timing-critical effects needed at each (o, r) from original unmutated tracks.
    order_winners: dict[int, list[tuple[int, int, Effect, int]]] = {}  # o -> [(r, win_ch, win_fx, min_ach)]
    for o in range(eff_orders):
        row_tids = [stem._channel_order_track(sub, o, ch) for ch in range(n_ch)]
        row_tracks = [
            None if row_tids[ch] is None else sub.tracks[ch].get(row_tids[ch])  # type: ignore[arg-type]
            for ch in range(n_ch)
        ]
        # Only inspect rows where at least one muted channel has a non-empty cell.
        candidate_rows: set[int] = set()
        for mch in mute_channels:
            mtr = row_tracks[mch]
            if mtr is not None:
                for r, cell in mtr.iter_nonempty():
                    if cell.effects:
                        candidate_rows.add(r)
        if not candidate_rows:
            continue
        for r in sorted(candidate_rows):
            row_fx_by_ch = []
            for ch in range(n_ch):
                tr = row_tracks[ch]
                if tr is None or r >= tr.n_rows:
                    continue
                c = tr._peek_fast(r)
                if c is not None and c.effects:
                    nf = _nonnull_effects(c.effects)
                    if nf:
                        row_fx_by_ch.append((ch, nf))
            winners = _resolve_row_winning_muted_effects(stem, row_fx_by_ch, keep_channels, ym2612_dac_map)
            for win_ch, win_fx, min_ach in winners:
                order_winners.setdefault(o, []).append((r, win_ch, win_fx, min_ach))

    # Strip ALL muted channel tracks to completely empty first; we'll place retained un-relocated winners back cleanly.
    for mch in mute_channels:
        for _mtid, mtr in sub.tracks[mch].items():
            for r, _cell in list(mtr.iter_nonempty()):
                mtr.set_cell(r, Cell())

    # Now relocate winning effects onto active channels (or place back onto silent muted channel if full).
    def _ensure_exclusive_track(ch: int, o: int) -> Track | None:
        tid = stem._channel_order_track(sub, o, ch)
        if tid is None:
            return None
        tr = sub.tracks[ch].get(tid)
        orders_using = tid_orders_by_ch[ch].get(tid, {o})
        if tr is None:
            # Sparse empty track: materialize in a fresh exclusive slot if shared, or in place if exclusive.
            if len(orders_using) <= 1:
                tr = Track(sub.n_rows)
                sub.tracks[ch][tid] = tr
                return tr
            free_tid = _alloc_free_track_id(
                sub.tracks[ch], sub.orders._max_track_idx, used_tids=used_tids_by_ch[ch]
            )
            if free_tid is None:
                return None
            tr = Track(sub.n_rows)
            sub.tracks[ch][free_tid] = tr
            sub.orders.set(o, ch, free_tid)
            used_tids_by_ch[ch].add(free_tid)
            orders_using.discard(o)
            tid_orders_by_ch[ch][free_tid] = {o}
            return tr
        if len(orders_using) > 1:
            free_tid = _alloc_free_track_id(
                sub.tracks[ch], sub.orders._max_track_idx, used_tids=used_tids_by_ch[ch]
            )
            if free_tid is None:
                return None
            cloned_tr = tr.copy()
            sub.tracks[ch][free_tid] = cloned_tr
            sub.orders.set(o, ch, free_tid)
            used_tids_by_ch[ch].add(free_tid)
            orders_using.discard(o)
            tid_orders_by_ch[ch][free_tid] = {o}
            return cloned_tr
        return tr

    for o, win_list in order_winners.items():
        for r, win_ch, win_fx, min_ach in win_list:
            placed = False
            if (
                relocate_global_effects
                and active_channels
                and _is_relocatable_global_effect(
                    stem,
                    win_fx,
                    ch=win_ch,
                    keep_channels=keep_channels,
                    ym2612_dac_map=ym2612_dac_map,
                )
            ):
                # Prefer YM2612 FM6 channel directly when relocating 17xx DAC enable.
                cand_channels: list[int] = []
                if win_fx.code.upper() == "17" and win_ch in ym2612_dac_map:
                    fm6 = ym2612_dac_map[win_ch]
                    if fm6 in keep_channels and fm6 >= min_ach:
                        cand_channels.append(fm6)
                for ach in active_channels:
                    if ach >= min_ach and ach not in cand_channels:
                        cand_channels.append(ach)
                for ach in cand_channels:
                    atid = stem._channel_order_track(sub, o, ach)
                    if atid is None:
                        continue
                    cur_atr = sub.tracks[ach].get(atid)
                    if cur_atr is not None and r >= cur_atr.n_rows:
                        continue
                    probe_cell = cur_atr.peek_cell(r) if cur_atr is not None else Cell()
                    ok, _preview_fx = _cell_has_free_effect_slot(stem, sub, ach, probe_cell, win_fx)
                    if not ok:
                        continue
                    atr = _ensure_exclusive_track(ach, o)
                    if atr is None or r >= atr.n_rows:
                        continue
                    acell = atr.peek_cell(r)
                    ok2, new_fx = _cell_has_free_effect_slot(stem, sub, ach, acell, win_fx)
                    if ok2:
                        upd = acell.copy()
                        upd.effects = new_fx
                        atr.set_cell(r, upd)
                        placed = True
                        break
            if not placed:
                mtr = _ensure_exclusive_track(win_ch, o)
                if mtr is not None and r < mtr.n_rows:
                    mcell = mtr.peek_cell(r)
                    cur_fxs = list(_nonnull_effects(mcell.effects))
                    cur_fxs.append(win_fx)
                    mtr.set_cell(r, Cell(note="", instrument=None, volume=None, effects=tuple(cur_fxs)))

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
    ym2612_dac_map: dict[int, int] = {}

    used_pool_tids = _used_order_tids(sub, None)

    # On AHX/HVL, ONLY reuse Track 0 as empty_tid if pool[0] is ACTUALLY empty!
    # (Some AHX modules save non-empty notes in Track 0 via track0_saved=True.)
    empty_tid: int | None = None
    if fmt in ("ahx", "hvl") and 0 in pool and all(c.is_empty() for _, c in pool[0].iter_nonempty()):
        empty_tid = 0

    def _get_empty_tid() -> int:
        nonlocal empty_tid
        if empty_tid is not None:
            return empty_tid
        for tid, tr in sorted(pool.items()):
            if tr.n_rows == sub.n_rows and all(c.is_empty() for _, c in tr.iter_nonempty()):
                empty_tid = tid
                return tid
        new_tid = _alloc_free_track_id(pool, max_tid, used_tids=used_pool_tids)
        if new_tid is None:
            raise ValueError(f"{fmt.upper()} shared track pool is full; cannot allocate empty stem track.")
        pool[new_tid] = Track(sub.n_rows)
        used_pool_tids.add(new_tid)
        empty_tid = new_tid
        return new_tid

    # Track pool reuse counts across all orders/channels so we clone before writing any relocated FX!
    tid_refs: dict[int, set[tuple[int, int]]] = {}
    for o in range(eff_orders):
        for ch in range(sub.n_channels):
            tid_refs.setdefault(sub.orders.get(o, ch), set()).add((o, ch))

    for o in range(eff_orders):
        # Resolve rightmost-winner global effects across ALL channels for each row of order o first!
        row_tracks = [pool.get(sub.orders.get(o, ch)) for ch in range(sub.n_channels)]
        candidate_rows: set[int] = set()
        for mch in mute_channels:
            mtr = row_tracks[mch]
            if mtr is not None:
                for r, cell in mtr.iter_nonempty():
                    if cell.effects:
                        candidate_rows.add(r)

        retained_by_mch: dict[int, dict[int, list[Effect]]] = {mch: {} for mch in mute_channels}
        for r in sorted(candidate_rows):
            row_fx_by_ch: list[tuple[int, Sequence[Effect]]] = []
            for ch in range(sub.n_channels):
                tr = row_tracks[ch]
                if tr is None or r >= tr.n_rows:
                    continue
                c = tr._peek_fast(r)
                if c is not None and c.effects:
                    nf = _nonnull_effects(c.effects)
                    if nf:
                        row_fx_by_ch.append((ch, nf))
            winners = _resolve_row_winning_muted_effects(stem, row_fx_by_ch, keep_channels, ym2612_dac_map)
            for win_ch, win_fx, min_ach in winners:
                placed = False
                if relocate_global_effects and active_channels and _is_relocatable_global_effect(stem, win_fx):
                    for ach in active_channels:
                        if ach < min_ach:
                            continue
                        atid = sub.orders.get(o, ach)
                        atr = pool.get(atid)
                        if atr is None or r >= atr.n_rows:
                            continue
                        # Clone if track 0 (immutable on AHX/HVL) or referenced at any other (order, ch).
                        refs = tid_refs.get(atid, {(o, ach)})
                        if (fmt in ("ahx", "hvl") and atid == 0) or len(refs) > 1:
                            free_tid = _alloc_free_track_id(pool, max_tid, used_tids=used_pool_tids)
                            if free_tid is None:
                                continue
                            cloned = atr.copy()
                            pool[free_tid] = cloned
                            used_pool_tids.add(free_tid)
                            sub.orders.set(o, ach, free_tid)
                            refs.discard((o, ach))
                            tid_refs[free_tid] = {(o, ach)}
                            atid = free_tid
                            atr = cloned
                            row_tracks[ach] = cloned
                        acell = atr.peek_cell(r)
                        ok, new_fx = _cell_has_free_effect_slot(stem, sub, ach, acell, win_fx)
                        if ok:
                            upd = acell.copy()
                            upd.effects = new_fx
                            atr.set_cell(r, upd)
                            placed = True
                            break
                if not placed:
                    retained_by_mch[win_ch].setdefault(r, []).append(win_fx)

        for mch in mute_channels:
            mtid = sub.orders.get(o, mch)
            mtr = row_tracks[mch]
            if mtr is None:
                continue
            rem = retained_by_mch[mch]
            if not rem:
                new_etid = _get_empty_tid()
                tid_refs.get(mtid, set()).discard((o, mch))
                sub.orders.set(o, mch, new_etid)
                tid_refs.setdefault(new_etid, set()).add((o, mch))
            else:
                new_tid = _alloc_free_track_id(pool, max_tid, used_tids=used_pool_tids)
                if new_tid is None:
                    raise ValueError(
                        f"{fmt.upper()} shared track pool is full; cannot isolate global timing effects on muted channel {mch}."
                    )
                silent_cells = {
                    r: Cell(note="", instrument=None, volume=None, effects=tuple(fxs))
                    for r, fxs in rem.items()
                }
                pool[new_tid] = Track._from_cells(mtr.n_rows, silent_cells)
                used_pool_tids.add(new_tid)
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
    used_pids: set[int] = {
        step.pattern
        for ols in stem.order_lists
        for ol in ols
        for step in ol.steps
    }
    # Cache silent timing-only clones by source pattern ID, and empty patterns keyed by exact n_rows!
    silent_cache: dict[int, int] = {}
    empty_pid_by_len: dict[int, int] = {}

    def _get_empty_pid(n_rows: int) -> int:
        cached = empty_pid_by_len.get(n_rows)
        if cached is not None:
            return cached
        for pid, tr in sorted(pool.items()):
            if tr.n_rows == n_rows and all(c.is_empty() for _, c in tr.iter_nonempty()):
                empty_pid_by_len[n_rows] = pid
                return pid
        new_pid = _alloc_free_track_id(pool, MAX_GT_PATTERNS - 1, used_tids=used_pids)
        if new_pid is None:
            raise ValueError("GoatTracker pattern pool is full; cannot allocate silent stem pattern.")
        pool[new_pid] = Track(n_rows)
        used_pids.add(new_pid)
        empty_pid_by_len[n_rows] = new_pid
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
                alloc_pid = _alloc_free_track_id(pool, MAX_GT_PATTERNS - 1, used_tids=used_pids)
                if alloc_pid is None:
                    raise ValueError("GoatTracker pattern pool is full; cannot clone timing-only stem pattern.")
                pool[alloc_pid] = Track._from_cells(src.n_rows, timing_cells)
                used_pids.add(alloc_pid)
                new_pid = alloc_pid
            silent_cache[old_pid] = new_pid
            step.pattern = new_pid

    stem.sync_orders_from_order_lists(subsong=sub_idx)


def _mute_sf2_stem(stem: Song, sub_idx: int, keep_channels: set[int]) -> None:
    from .formats.sf2.song import SF2Song

    if not isinstance(stem, SF2Song):
        return
    pool = stem.sequences
    max_seq_id = stem.music_data.sequence_count - 1
    sub_ols = stem.order_lists[sub_idx]
    mute_channels = [ch for ch in range(len(sub_ols)) if ch not in keep_channels]

    # Sequences still referenced by kept channels or other subsongs must NEVER be overwritten.
    kept_sids: set[int] = set()
    for s_i, ols in enumerate(stem.order_lists):
        for ch_i, ol in enumerate(ols):
            if s_i != sub_idx or ch_i in keep_channels:
                for step in ol.steps:
                    kept_sids.add(step.sequence)
    muted_only_sids: set[int] = {
        step.sequence
        for mch in mute_channels
        for step in sub_ols[mch].steps
        if step.sequence not in kept_sids
    }
    used_sids: set[int] = set(kept_sids)
    # Snapshot original muted tracks before reusing any muted-only slot IDs
    orig_tracks: dict[int, Track] = {sid: pool[sid].copy() for sid in muted_only_sids if sid in pool}
    reusable_sids: list[int] = sorted(muted_only_sids)
    silent_cache: dict[int, int] = {}
    empty_sid_by_len: dict[int, int] = {}

    def _alloc_stem_sid() -> int:
        while reusable_sids:
            cand = reusable_sids.pop(0)
            if cand not in used_sids:
                used_sids.add(cand)
                return cand
        new_sid = _alloc_free_track_id(pool, max_seq_id, used_tids=used_sids)
        if new_sid is None:
            raise ValueError("SF2 sequence pool is full; cannot allocate silent stem sequence.")
        used_sids.add(new_sid)
        return new_sid

    def _get_empty_sid(n_rows: int) -> int:
        cached = empty_sid_by_len.get(n_rows)
        if cached is not None:
            return cached
        for sid in sorted(kept_sids):
            tr = pool.get(sid)
            if tr is not None and tr.n_rows == n_rows and all(c.is_empty() for _, c in tr.iter_nonempty()):
                empty_sid_by_len[n_rows] = sid
                return sid
        new_sid = _alloc_stem_sid()
        pool[new_sid] = Track(n_rows)
        empty_sid_by_len[n_rows] = new_sid
        return new_sid

    for mch in mute_channels:
        for step in sub_ols[mch].steps:
            old_sid = step.sequence
            if old_sid in silent_cache:
                step.sequence = silent_cache[old_sid]
                continue
            src = orig_tracks.get(old_sid) if old_sid in orig_tracks else pool.get(old_sid)
            if src is None:
                continue
            timing_cells: dict[int, Cell] = {}
            for r, cell in src.iter_nonempty():
                tfx = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
                if tfx:
                    timing_cells[r] = Cell(note="", instrument=None, volume=None, effects=tuple(tfx))
            if not timing_cells:
                new_sid = _get_empty_sid(src.n_rows)
            else:
                alloc_sid = _alloc_stem_sid()
                pool[alloc_sid] = Track._from_cells(src.n_rows, timing_cells)
                new_sid = alloc_sid
            silent_cache[old_sid] = new_sid
            step.sequence = new_sid

    # Drop trailing unreferenced muted-only sequences above highest used slot,
    # and clear any intermediate gap slots cleanly to empty tracks of subsong height.
    max_used = max(used_sids, default=-1)
    for orphan_sid in reusable_sids:
        if orphan_sid not in used_sids:
            if orphan_sid > max_used:
                pool.pop(orphan_sid, None)
            else:
                pool[orphan_sid] = Track(stem.subsongs[sub_idx].n_rows)

    stem._orig_ol_snapshots.clear()
    stem._orig_seq_snapshots.clear()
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
    keep_phrases: set[int] = set()
    for cid in keep_chains:
        for st in proj.chains[cid].steps:
            if st.phrase is not None:
                keep_phrases.add(st.phrase)

    free_cids = [
        cid
        for cid in range(LSDJ_CHAIN_COUNT)
        if not proj.chains[cid].allocated and all(st.phrase is None for st in proj.chains[cid].steps)
    ]
    free_pids = [pid for pid in range(LSDJ_PHRASE_COUNT) if pid not in proj.phrases]

    chain_clone_map: dict[int, int] = {}
    phrase_silent_map: dict[int, int] = {}
    processed_chains: set[int] = set()
    shared_empty_pid: int | None = None

    def _get_shared_empty_pid(reusable_pid: int | None) -> int:
        nonlocal shared_empty_pid
        if shared_empty_pid is not None:
            return shared_empty_pid
        if reusable_pid is not None:
            proj.phrases[reusable_pid] = Track(16)
            proj.phrase_allocated[reusable_pid] = True
            shared_empty_pid = reusable_pid
            return reusable_pid
        if not free_pids:
            raise ValueError("LSDJ phrase bank is full; cannot allocate empty silent stem phrase.")
        npid = free_pids.pop(0)
        proj.phrases[npid] = Track(16)
        proj.phrase_allocated[npid] = True
        shared_empty_pid = npid
        return npid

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

            if cid in processed_chains:
                continue
            processed_chains.add(cid)

            # Strip every phrase in this muted chain once, reusing a single empty phrase and rewriting unshared phrases in place.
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
                silent_cells: dict[int, Cell] = {}
                for row_i, cell in src.iter_nonempty():
                    tfx = [fx for fx in _nonnull_effects(cell.effects) if _is_timing_critical_effect(stem, fx)]
                    if tfx:
                        silent_cells[row_i] = Cell(note="", instrument=None, volume=None, effects=tuple(tfx))
                is_shared = pid in keep_phrases
                if not silent_cells:
                    npid = _get_shared_empty_pid(None if is_shared else pid)
                elif not is_shared:
                    # Unshared muted phrase with timing effects: rewrite in place (0 extra phrase slots!).
                    proj.phrases[pid] = Track._from_cells(16, silent_cells)
                    npid = pid
                else:
                    if not free_pids:
                        raise ValueError("LSDJ phrase bank is full; cannot isolate silent stem phrase.")
                    npid = free_pids.pop(0)
                    proj.phrases[npid] = Track._from_cells(16, silent_cells)
                    proj.phrase_allocated[npid] = True
                phrase_silent_map[pid] = npid
                st.phrase = npid

    stem.sync_orders(subsong=sub_idx)


def _arkos_has_digidrums(song: Song, sub_idx: int) -> bool:
    if song.FORMAT_NAME != "arkos":
        return False
    from .formats.arkos.instruments import ArkosSubsong

    sub = song.subsongs[sub_idx]
    if not isinstance(sub, ArkosSubsong):
        return False
    return any(bool(et.cells) for et in sub.event_tracks.values())


def _clear_arkos_digidrums(stem: Song, sub_idx: int) -> None:
    from .formats.arkos.instruments import ArkosSubsong

    stem_sub = stem.subsongs[sub_idx]
    if isinstance(stem_sub, ArkosSubsong):
        stem_sub.event_tracks.clear()
        for pat in stem_sub.patterns:
            pat.event_track_index = 0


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
    arkos_digidrums = _arkos_has_digidrums(song, sub_idx)
    emit_digidrum_stem = groups is None and arkos_digidrums

    for stem_name, group_chs in group_map.items():
        stem = song.copy()
        stem.current_subsong = sub_idx
        aux = stem._auxiliary_song()

        keep_primary = {ch for ch in group_chs if ch < base_n_ch}
        _mute_channel_single_chip(stem, sub_idx, keep_primary, relocate_global_effects=reloc_flag)

        if aux is not None:
            keep_aux = {ch - base_n_ch for ch in group_chs if ch >= base_n_ch}
            _mute_channel_single_chip(aux, 0, keep_aux, relocate_global_effects=reloc_flag)

        # On Arkos, delete event_tracks cleanly when muting digidrums (including single-PSG by="chip"
        # when a dedicated "Digidrum" stem is emitted) and resync per-track n_rows to match XML reload!
        if stem.FORMAT_NAME == "arkos":
            from .optimize import _normalize_arkos_track_heights

            if len(keep_primary) < base_n_ch or emit_digidrum_stem:
                _clear_arkos_digidrums(stem, sub_idx)
            _normalize_arkos_track_heights(stem.subsongs[sub_idx])

        if prune_flag:
            stem.remove_unused_tracks(subsong=sub_idx)
            stem.remove_unused_instruments()
            if aux is not None:
                aux.remove_unused_tracks(subsong=0)
                aux.remove_unused_instruments()

        stems[stem_name] = stem

    # When splitting an Arkos song with digidrums automatically (groups is None), emit a dedicated
    # "Digidrum" stem preserving all event_tracks triggers in exact lockstep!
    if emit_digidrum_stem:
        from .optimize import _normalize_arkos_track_heights

        dd_stem = song.copy()
        dd_stem.current_subsong = sub_idx
        _mute_channel_single_chip(dd_stem, sub_idx, set(), relocate_global_effects=False)
        _normalize_arkos_track_heights(dd_stem.subsongs[sub_idx])
        if prune_flag:
            dd_stem.remove_unused_tracks(subsong=sub_idx)
            dd_stem.remove_unused_instruments()
        dd_name = "Digidrum" if "Digidrum" not in stems else "Digidrum (Events)"
        stems[dd_name] = dd_stem

    return stems


def concatenate_songs(
    songs: Sequence[_SongT],
    *,
    subsong: int | Sequence[int | None] | None = None,
    gap_orders: int = 0,
    title: str | None = None,
    author: str | None = None,
    preserve_tempo: bool = True,
    deduplicate_instruments: bool = False,
) -> _SongT:
    """Concatenate two or more compatible songs sequentially into one playable module.

    Remaps order tables, track/pattern indices, instruments, wavetables,
    samples, grooves, and format-native side tables cleanly, neutralizes
    intermediate loop/halt jumps so each section flows into the next, and
    injects speed/tempo initialization commands at section boundaries when
    ``preserve_tempo=True``.

    Note: ``songs[0]`` serves as the base module (preserving its existing
    instrument bank), while only instruments referenced by ``songs[1:]`` are
    imported and remapped. Pass ``deduplicate_instruments=True`` to reuse
    exact-content identical instruments across sections instead of appending
    duplicate slots.
    """
    return _concatenate_songs(
        songs,
        subsong=subsong,
        gap_orders=gap_orders,
        title=title,
        author=author,
        preserve_tempo=preserve_tempo,
        deduplicate_instruments=deduplicate_instruments,
    )
