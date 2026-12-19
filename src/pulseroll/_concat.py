"""Seamless multi-section song concatenation across all 14 chip-tracker formats."""

from __future__ import annotations

import copy as _copy
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from ._validation import validate_bool, validate_int
from .effects import Effect
from .song import Song
from .types import Cell, Subsong, Track, _norm_cell_effects

__all__ = ["_concatenate_songs"]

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
    "uge": 127,  # hUGEDriver 127-order cap (HUGE006)
    "arkos": 256,
    "lsdj": 256,
    "goattracker": 255,
    "sf2": 128,
}


@dataclass
class _MergeContext:
    """Remapping tables produced when merging one source song's assets into ``dst``."""

    inst_remap: dict[int, int] = field(default_factory=dict)
    effect_rewriter: Callable[[Effect], Effect] | None = None
    ornament_remap: dict[int, int] = field(default_factory=dict)  # VT2 1-based ornament map
    groove_remap: dict[int, int] = field(default_factory=dict)  # LSDJ groove map (including default groove 0)


def _nonnull_effects(effects: Any) -> tuple[Effect, ...]:
    return tuple(fx for fx in _norm_cell_effects(effects) if fx is not None)


def _track_is_empty(tr: Track | None) -> bool:
    return tr is None or all(c.is_empty() for _, c in tr.iter_nonempty())


def _effects_same_global_family(song: Song, existing: Effect, fx: Effect) -> bool:
    fmt = song.FORMAT_NAME
    ex_code = existing.code.upper()
    fx_code = fx.code.upper()
    if fmt == "ftm":
        split_pt = int(getattr(song, "speed_split_point", 0x20))
        if fx_code == "F" and ex_code == "F":
            if existing.param is not None and fx.param is not None:
                return (existing.param >= split_pt) == (fx.param >= split_pt)
            return True
        if (fx_code == "O" and ex_code == "F" and existing.param is not None and existing.param < split_pt) or (
            ex_code == "O" and fx_code == "F" and fx.param is not None and fx.param < split_pt
        ):
            return True
    if fmt == "btm":
        if fx_code == "0F" and ex_code == "0F":
            if existing.param is not None and fx.param is not None:
                return (existing.param >= 0x20) == (fx.param >= 0x20)
            return True
        if (fx_code == "0O" and ex_code == "0F") or (ex_code == "0O" and fx_code == "0F"):
            return True
    if fmt == "fur":
        tick_rate_codes = ("F0", "C0", "C1", "C2", "C3")
        if fx_code in tick_rate_codes and ex_code in tick_rate_codes:
            return True
    return song._is_global_effect(existing) and song._same_global_effect_family(existing, fx)


def _cell_has_free_effect_slot(
    song: Song,
    sub: Subsong,
    ch: int,
    cell: Cell,
    fx: Effect,
) -> tuple[bool, tuple[Effect | None, ...]]:
    max_cols = type(song).MAX_EFFECT_COLUMNS
    cur_cols = max(1, sub.effect_columns[ch])
    effects = list(cell.effects)
    for existing in effects:
        if existing is not None and existing.code.upper() == fx.code.upper() and existing.param == fx.param:
            return True, tuple(effects)
    for existing in effects:
        if existing is not None and _effects_same_global_family(song, existing, fx):
            return False, tuple(effects)
    for idx in range(min(len(effects), cur_cols)):
        if effects[idx] is None:
            effects[idx] = fx
            return True, tuple(effects)
    if len(effects) < cur_cols:
        effects.append(fx)
        return True, tuple(effects)
    if cur_cols < max_cols and song.FORMAT_NAME in ("fur", "ftm", "dmf", "btm", "arkos"):
        sub.effect_columns[ch] = cur_cols + 1
        effects.append(fx)
        return True, tuple(effects)
    return False, tuple(effects)


def _alloc_free_tid(
    bank: dict[int, Track],
    max_tid: int,
    used_tids: set[int],
) -> int | None:
    for tid in range(max_tid + 1):
        if tid not in bank and tid not in used_tids:
            return tid
    return None


def _collect_used_order_tids(
    sub: Subsong,
    ch: int | None,
    *,
    skip_orders: set[int] | frozenset[int] = frozenset(),
) -> set[int]:
    used: set[int] = set()
    for o in range(sub.n_orders):
        if o in skip_orders:
            continue
        if ch is None:
            for c in range(sub.n_channels):
                used.add(sub.orders.get(o, c))
        else:
            used.add(sub.orders.get(o, ch))
    return used


# ---------------------------------------------------------------------------
# Compatibility validation
# ---------------------------------------------------------------------------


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
            from .formats.furnace.blocks import FurnaceSubsong
            from .formats.furnace.song import FurnaceSong

            assert isinstance(first, FurnaceSong) and isinstance(s, FurnaceSong)
            sig0 = [(c.chip_id, c.channels) for c in first.chips]
            sig1 = [(c.chip_id, c.channels) for c in s.chips]
            if sig0 != sig1:
                raise ValueError(f"Furnace chip configuration mismatch at song[{idx}]: {sig0} != {sig1}.")
            if isinstance(first_sub, FurnaceSubsong) and isinstance(sub, FurnaceSubsong):
                if first_sub.time_base != sub.time_base:
                    raise ValueError(
                        f"Furnace time_base mismatch at song[{idx}]: {first_sub.time_base} != {sub.time_base}."
                    )
        elif fmt == "dmf":
            from .formats.dmf.song import DMFSong

            assert isinstance(first, DMFSong) and isinstance(s, DMFSong)
            if first.system_id != s.system_id:
                raise ValueError(
                    f"DefleMask system_id mismatch at song[{idx}]: 0x{first.system_id:02X} != 0x{s.system_id:02X}."
                )
            if first.time_base != s.time_base:
                raise ValueError(
                    f"DefleMask time_base mismatch at song[{idx}]: {first.time_base} != {s.time_base}."
                )
            if abs(first_sub.tick_hz - sub.tick_hz) > 0.05:
                raise ValueError(
                    f"DefleMask PAL/NTSC tick rate mismatch at song[{idx}]: "
                    f"{first_sub.tick_hz:g} Hz != {sub.tick_hz:g} Hz."
                )
        elif fmt == "ftm":
            from .formats.famitracker.song import FTMSong

            assert isinstance(first, FTMSong) and isinstance(s, FTMSong)
            if first.expansion != s.expansion or first.channel_ids != s.channel_ids:
                raise ValueError(
                    f"FamiTracker expansion/channel mismatch at song[{idx}]: "
                    f"expansion {first.expansion} != {s.expansion}."
                )
            if first.machine != s.machine:
                raise ValueError(
                    f"FamiTracker machine (NTSC/PAL) mismatch at song[{idx}]: {first.machine} != {s.machine}."
                )
            if first.engine_speed != s.engine_speed:
                raise ValueError(
                    f"FamiTracker engine_speed mismatch at song[{idx}]: {first.engine_speed} != {s.engine_speed}."
                )
            if first.speed_split_point != s.speed_split_point:
                raise ValueError(
                    f"FamiTracker speed_split_point mismatch at song[{idx}]: "
                    f"{first.speed_split_point} != {s.speed_split_point}."
                )
        elif fmt == "btm":
            from .formats.bambootracker.instruments import BTMSubsong
            from .formats.bambootracker.song import BambooTrackerSong

            assert isinstance(first, BambooTrackerSong) and isinstance(s, BambooTrackerSong)
            if isinstance(first_sub, BTMSubsong) and isinstance(sub, BTMSubsong):
                if first_sub.song_type != sub.song_type:
                    raise ValueError(
                        f"BambooTracker song_type mismatch at song[{idx}]: {first_sub.song_type} != {sub.song_type}."
                    )
            if first.tick_frequency != s.tick_frequency:
                raise ValueError(
                    f"BambooTracker tick_frequency mismatch at song[{idx}]: "
                    f"{first.tick_frequency} != {s.tick_frequency}."
                )
        elif fmt in ("ahx", "hvl"):
            from .formats.ahx.song import AHXSong, HVLSong

            assert isinstance(first, (AHXSong, HVLSong)) and isinstance(s, (AHXSong, HVLSong))
            if first.speed_multiplier != s.speed_multiplier:
                raise ValueError(
                    f"{fmt.upper()} speed_multiplier mismatch at song[{idx}]: "
                    f"{first.speed_multiplier} != {s.speed_multiplier}."
                )
        elif fmt == "sf2":
            from .formats.sf2.song import SF2Song

            assert isinstance(first, SF2Song) and isinstance(s, SF2Song)
            if first.pal != s.pal or first.speed_multiplier != s.speed_multiplier:
                raise ValueError(
                    f"SF2 timing mismatch at song[{idx}]: "
                    f"(pal={first.pal}, speed_multiplier={first.speed_multiplier}) != "
                    f"(pal={s.pal}, speed_multiplier={s.speed_multiplier})."
                )
            if first.driver_version[0] != s.driver_version[0]:
                raise ValueError(
                    f"SF2 driver family mismatch at song[{idx}]: "
                    f"Driver {first.driver_version[0]} != Driver {s.driver_version[0]}."
                )
            if first.driver_version[1] != s.driver_version[1]:
                raise ValueError(
                    f"SF2 driver version mismatch at song[{idx}]: "
                    f"Driver {first.driver_version[0]}.{first.driver_version[1]:02d} != "
                    f"Driver {s.driver_version[0]}.{s.driver_version[1]:02d}."
                )
            d_it = first._get_instrument_table()
            s_it = s._get_instrument_table()
            if (d_it is not None and s_it is not None) and d_it.definition.column_count != s_it.definition.column_count:
                raise ValueError(
                    f"SF2 instrument table column mismatch at song[{idx}]: "
                    f"{d_it.definition.column_count} != {s_it.definition.column_count}."
                )
            d_ct = first._get_commands_table()
            s_ct = s._get_commands_table()
            if (d_ct is not None and s_ct is not None) and d_ct.definition.column_count != s_ct.definition.column_count:
                raise ValueError(
                    f"SF2 commands table column mismatch at song[{idx}]: "
                    f"{d_ct.definition.column_count} != {s_ct.definition.column_count}."
                )
        elif fmt == "vt2":
            from .formats.vt2.song import VT2Song

            assert isinstance(first, VT2Song) and isinstance(s, VT2Song)
            if first.int_freq != s.int_freq:
                raise ValueError(
                    f"Vortex Tracker II int_freq mismatch at song[{idx}]: {first.int_freq} != {s.int_freq}."
                )
            if first.note_table != s.note_table:
                raise ValueError(
                    f"Vortex Tracker II note_table mismatch at song[{idx}]: {first.note_table} != {s.note_table}."
                )
            if (first.second_chip is None) != (s.second_chip is None):
                raise ValueError(
                    f"Vortex Tracker II TurboSound mismatch at song[{idx}]: cannot mix single-chip and dual-chip modules."
                )
        elif fmt == "arkos":
            from .formats.arkos.instruments import ArkosSubsong

            assert isinstance(first_sub, ArkosSubsong) and isinstance(sub, ArkosSubsong)
            if len(first_sub.psgs) != len(sub.psgs):
                raise ValueError(
                    f"Arkos PSG count mismatch at song[{idx}]: {len(first_sub.psgs)} != {len(sub.psgs)}."
                )
            if abs(first_sub.replay_frequency_hz - sub.replay_frequency_hz) > 0.05:
                raise ValueError(
                    f"Arkos replay_frequency_hz mismatch at song[{idx}]: "
                    f"{first_sub.replay_frequency_hz:g} != {sub.replay_frequency_hz:g}."
                )
            psg0 = [(p.psg_type, p.frequency_hz) for p in first_sub.psgs]
            psg1 = [(p.psg_type, p.frequency_hz) for p in sub.psgs]
            if psg0 != psg1:
                raise ValueError(f"Arkos PSG type/clock mismatch at song[{idx}]: {psg0} != {psg1}.")
        elif fmt == "rad":
            from .formats.rad.song import RADSong

            assert isinstance(first, RADSong) and isinstance(s, RADSong)
            if first.bpm != s.bpm or first.slow_timer != s.slow_timer:
                raise ValueError(
                    f"RAD playback rate mismatch at song[{idx}]: "
                    f"(bpm={first.bpm}, slow_timer={first.slow_timer}) != (bpm={s.bpm}, slow_timer={s.slow_timer})."
                )
        elif fmt == "uge":
            from .formats.uge.song import UGESong

            assert isinstance(first, UGESong) and isinstance(s, UGESong)
            if first.timer_enabled != s.timer_enabled or (
                first.timer_enabled and first.timer_divider != s.timer_divider
            ):
                raise ValueError(
                    f"hUGETracker timer clock mismatch at song[{idx}]: "
                    f"(timer_enabled={first.timer_enabled}, divider={first.timer_divider}) != "
                    f"(timer_enabled={s.timer_enabled}, divider={s.timer_divider})."
                )
        elif fmt == "a2m":
            from .formats.a2m.song import A2MSong

            assert isinstance(first, A2MSong) and isinstance(s, A2MSong)
            if first.percussion_mode != s.percussion_mode:
                raise ValueError(
                    f"AdLib Tracker II percussion_mode mismatch at song[{idx}]: "
                    f"{first.percussion_mode} != {s.percussion_mode}."
                )
            if first.flag_4op != s.flag_4op:
                raise ValueError(
                    f"AdLib Tracker II flag_4op mismatch at song[{idx}]: {first.flag_4op} != {s.flag_4op}."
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


# ---------------------------------------------------------------------------
# Per-format asset & side-table mergers
# ---------------------------------------------------------------------------


def _find_identical_instrument(
    dst_instruments: Sequence[Any],
    candidate: Any,
    *,
    ignore_index: bool = False,
    skip_slots: set[int] | frozenset[int] = frozenset(),
) -> int | None:
    """Return 0-based list index (or ``.index`` slot when ``ignore_index``) of an identical instrument, if any."""
    for i, existing in enumerate(dst_instruments):
        if i in skip_slots:
            continue
        if ignore_index and hasattr(existing, "index") and hasattr(candidate, "index"):
            saved = candidate.index
            try:
                candidate.index = existing.index
                if existing == candidate:
                    return i
            finally:
                candidate.index = saved
        elif existing == candidate:
            return i
    return None


def _merge_assets(
    dst: Song,
    src: Song,
    src_sub_idx: int,
    *,
    deduplicate_instruments: bool = False,
) -> _MergeContext:
    fmt = dst.FORMAT_NAME
    used_src = src.get_used_instruments(scope="order", order="sorted", subsong=src_sub_idx)

    if fmt == "fur":
        return _merge_furnace_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "ftm":
        return _merge_ftm_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "dmf":
        return _merge_dmf_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "btm":
        return _merge_btm_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "rad":
        return _merge_rad_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "a2m":
        return _merge_a2m_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "vt2":
        return _merge_vt2_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "uge":
        return _merge_uge_assets(dst, src, deduplicate=deduplicate_instruments)
    if fmt == "lsdj":
        return _merge_lsdj_assets(dst, src, src_sub_idx, used_src, deduplicate=deduplicate_instruments)
    if fmt == "arkos":
        return _merge_arkos_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "goattracker":
        return _merge_goattracker_assets(dst, src, used_src, deduplicate=deduplicate_instruments)
    if fmt == "sf2":
        return _merge_sf2_assets(dst, src, src_sub_idx, used_src, deduplicate=deduplicate_instruments)

    # AHX / HVL (contiguous 0-based instruments, max 63)
    max_ins = type(dst).MAX_INSTRUMENTS
    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        inst_copy = _copy.deepcopy(src.instruments[old_idx])
        if deduplicate_instruments:
            match = _find_identical_instrument(dst.instruments, inst_copy)
            if match is not None:
                remap[old_idx] = match
                continue
        if max_ins is not None and len(dst.instruments) >= max_ins:
            raise ValueError(f"{fmt.upper()} instrument limit ({max_ins}) exceeded during concatenation.")
        new_idx = len(dst.instruments)
        dst.instruments.append(inst_copy)
        remap[old_idx] = new_idx
    return _MergeContext(inst_remap=remap)


def _furnace_upgrade_legacy_09_to_grooves(
    song: Any,
    sub: Subsong,
    end_order: int | None = None,
    *,
    start_order: int = 0,
    base_speeds: Sequence[int] | None = None,
    upgrade_all_0f: bool = False,
    legacy_09: bool = True,
) -> None:
    """Convert legacy ``09xx`` / mismatched-base ``0Fxx`` speed effects into groove-table lookups."""
    lo_ord = max(0, start_order)
    limit = sub.n_orders if end_order is None else min(end_order, sub.n_orders)
    if limit <= lo_ord:
        return

    # Fast check: does any order in [lo_ord, limit) contain a relevant 09xx or 0Fxx?
    has_target_fx = False
    for o in range(lo_ord, limit):
        for ch in range(sub.n_channels):
            tr = sub.tracks[ch].get(sub.orders.get(o, ch))
            if tr is None:
                continue
            for _r, cell in tr.iter_nonempty():
                for fx in _nonnull_effects(cell.effects):
                    uc = fx.code.upper()
                    if fx.param is not None and fx.param >= 1:
                        if (legacy_09 and uc == "09") or (upgrade_all_0f and uc == "0F"):
                            has_target_fx = True
                            break
                if has_target_fx:
                    break
            if has_target_fx:
                break
        if has_target_fx:
            break
    if not has_target_fx:
        return

    init_speeds = list(base_speeds) if base_speeds else (list(sub.speeds) if sub.speeds else [6])
    two_slot = len(init_speeds) == 2
    used_tids_ch = [_collect_used_order_tids(sub, ch) for ch in range(sub.n_channels)]
    track_orders: dict[tuple[int, int], set[int]] = {}
    for o in range(sub.n_orders):
        for ch in range(sub.n_channels):
            tid = sub.orders.get(o, ch)
            track_orders.setdefault((ch, tid), set()).add(o)

    def _get_or_add_groove(pat: list[int]) -> int | None:
        existing = next((i for i, g in enumerate(song.grooves) if g == pat), None)
        if existing is not None:
            return existing
        if len(song.grooves) >= 256:
            return None
        idx = len(song.grooves)
        song.grooves.append(list(pat))
        return idx

    cur_s1 = init_speeds[0]
    cur_s2 = init_speeds[1] if two_slot else init_speeds[0]
    seen_09 = False
    for o in range(lo_ord, limit):
        row_tracks = [sub.tracks[ch].get(sub.orders.get(o, ch)) for ch in range(sub.n_channels)]
        max_r = max((tr.n_rows for tr in row_tracks if tr is not None), default=sub.n_rows)
        per_ch_edits: list[dict[int, Cell]] = [{} for _ in range(sub.n_channels)]
        for r in range(max_r):
            row_09_ch: list[int] = []
            row_0f_ch: list[int] = []
            row_09_val: int | None = None
            row_0f_val: int | None = None
            for ch in range(sub.n_channels):
                tr = row_tracks[ch]
                if tr is None:
                    continue
                c = tr._peek_fast(r)
                if c is None or not c.effects:
                    continue
                for fx in _nonnull_effects(c.effects):
                    code = fx.code.upper()
                    if code == "0F" and fx.param is not None and fx.param >= 1:
                        row_0f_val = fx.param
                        row_0f_ch.append(ch)
                    elif legacy_09 and code == "09" and fx.param is not None and fx.param >= 1:
                        row_09_val = fx.param
                        row_09_ch.append(ch)
            if row_09_val is not None:
                cur_s1 = row_09_val
                seen_09 = True
            if row_0f_val is not None:
                if two_slot:
                    cur_s2 = row_0f_val
                else:
                    cur_s1 = row_0f_val
            upgrade_this_0f = bool(row_0f_ch) and (upgrade_all_0f or (seen_09 and two_slot))
            if not row_09_ch and not upgrade_this_0f:
                continue
            target_pat = [cur_s1, cur_s2] if two_slot else [cur_s1]
            g_idx = _get_or_add_groove(target_pat)
            if g_idx is None:
                continue
            touched_ch = set(row_09_ch) | (set(row_0f_ch) if upgrade_this_0f else set())
            emitted_row_groove = False
            for ch in sorted(touched_ch):
                tr = row_tracks[ch]
                assert tr is not None
                c = tr._peek_fast(r)
                assert c is not None
                new_fxs: list[Effect | None] = []
                changed = False
                for fx_opt in _norm_cell_effects(c.effects):
                    if fx_opt is not None and fx_opt.param is not None and fx_opt.param >= 1:
                        u_code = fx_opt.code.upper()
                        if legacy_09 and u_code == "09":
                            new_fxs.append(Effect("09", g_idx))
                            emitted_row_groove = True
                            changed = True
                            continue
                        if u_code == "0F" and upgrade_this_0f:
                            if not emitted_row_groove and not row_09_ch:
                                new_fxs.append(Effect("09", g_idx))
                                emitted_row_groove = True
                            else:
                                # Same-row 09xx already carries the combined [cur_s1, cur_s2] groove;
                                # drop the redundant 0Fxx so Furnace does not exit groove mode!
                                new_fxs.append(None)
                            changed = True
                            continue
                    new_fxs.append(fx_opt)
                if changed:
                    upd = c.copy()
                    upd.effects = tuple(new_fxs)
                    per_ch_edits[ch][r] = upd
        for ch, edits in enumerate(per_ch_edits):
            if not edits:
                continue
            tid = sub.orders.get(o, ch)
            tr = sub.tracks[ch].get(tid)
            if tr is None:
                continue
            refs = track_orders.get((ch, tid), {o})
            if len(refs) > 1:
                free_tid = _alloc_free_tid(sub.tracks[ch], sub.orders._max_track_idx, used_tids_ch[ch])
                if free_tid is not None:
                    cloned = tr.copy()
                    sub.tracks[ch][free_tid] = cloned
                    used_tids_ch[ch].add(free_tid)
                    sub.orders.set(o, ch, free_tid)
                    refs.discard(o)
                    track_orders[(ch, free_tid)] = {o}
                    tr = cloned
            for r, upd_cell in edits.items():
                tr.set_cell(r, upd_cell)


def _merge_furnace_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.furnace.song import FurnaceSong

    assert isinstance(dst, FurnaceSong) and isinstance(src, FurnaceSong)
    max_ins = FurnaceSong.MAX_INSTRUMENTS or 256

    # If dst has no grooves yet but src does, upgrade any legacy 09xx in dst before adding grooves!
    if not dst.grooves and src.grooves:
        _furnace_upgrade_legacy_09_to_grooves(dst, dst.subsongs[0])

    wave_remap: dict[int, int] = {}
    if src.wavetables:
        for old_w, w in enumerate(src.wavetables):
            if deduplicate:
                match_w = next((i for i, dw in enumerate(dst.wavetables) if dw == w), None)
                if match_w is not None:
                    wave_remap[old_w] = match_w
                    continue
            if len(dst.wavetables) >= 256:
                raise ValueError("Furnace wavetable limit (256) exceeded during concatenation.")
            wave_remap[old_w] = len(dst.wavetables)
            dst.wavetables.append(_copy.deepcopy(w))

    sample_remap: dict[int, int] = {}
    if src.samples:
        for old_s, s in enumerate(src.samples):
            if deduplicate:
                match_s = next((i for i, ds in enumerate(dst.samples) if ds == s), None)
                if match_s is not None:
                    sample_remap[old_s] = match_s
                    continue
            if len(dst.samples) >= 256:
                raise ValueError("Furnace sample limit (256) exceeded during concatenation.")
            sample_remap[old_s] = len(dst.samples)
            dst.samples.append(_copy.deepcopy(s))

    groove_remap: dict[int, int] = {}
    if src.grooves:
        for old_g, g in enumerate(src.grooves):
            if deduplicate:
                match_g = next((i for i, dg in enumerate(dst.grooves) if dg == g), None)
                if match_g is not None:
                    groove_remap[old_g] = match_g
                    continue
            if len(dst.grooves) >= 256:
                raise ValueError("Furnace groove limit (256) exceeded during concatenation.")
            groove_remap[old_g] = len(dst.grooves)
            dst.grooves.append(list(g))

    # If dst is in groove mode (dst.grooves non-empty) while src was in legacy mode (src.grooves empty),
    # map any legacy 09<val> speed1 commands in src to groove entries in dst.grooves!
    legacy_09_remap: dict[int, int] = {}
    if dst.grooves and not src.grooves:
        src_sub0 = src.subsongs[src.current_subsong]
        src_spds = list(src_sub0.speeds) if src_sub0.speeds else [6]
        src_two = len(src_spds) == 2
        for ch in range(src_sub0.n_channels):
            for tr in src_sub0.tracks[ch].values():
                for _r, cell in tr.iter_nonempty():
                    for fx in _nonnull_effects(cell.effects):
                        if fx.code.upper() == "09" and fx.param is not None and fx.param >= 1:
                            if fx.param not in legacy_09_remap:
                                pat = [fx.param, src_spds[1]] if src_two else [fx.param]
                                existing_g = next((i for i, dg in enumerate(dst.grooves) if dg == pat), None)
                                if existing_g is None and len(dst.grooves) < 256:
                                    existing_g = len(dst.grooves)
                                    dst.grooves.append(pat)
                                if existing_g is not None:
                                    legacy_09_remap[fx.param] = existing_g

    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        ic = _copy.deepcopy(src.instruments[old_idx])
        if wave_remap:
            if ic.wave_synth is not None:
                if ic.wave_synth.wave1 in wave_remap:
                    ic.wave_synth.wave1 = wave_remap[ic.wave_synth.wave1]
                if ic.wave_synth.wave2 in wave_remap:
                    ic.wave_synth.wave2 = wave_remap[ic.wave_synth.wave2]
            if ic.n163 is not None and ic.n163.wave in wave_remap:
                ic.n163.wave = wave_remap[ic.n163.wave]
            for m in ic.macros:
                if m.code == 3:  # Furnace macro code 3 == Wave!
                    m.data = [wave_remap.get(v, v) if v >= 0 else v for v in m.data]
        if sample_remap:
            if ic.sample_map is not None:
                if ic.sample_map.init_sample in sample_remap:
                    ic.sample_map.init_sample = sample_remap[ic.sample_map.init_sample]
                if ic.sample_map.sample_map:
                    ic.sample_map.sample_map = [
                        (n, sample_remap.get(smp, smp))
                        for n, smp in ic.sample_map.sample_map
                    ]
            for m in ic.macros:
                if m.code == 10:  # sample macro
                    m.data = [sample_remap.get(v, v) for v in m.data]

        if deduplicate:
            match = _find_identical_instrument(dst.instruments, ic)
            if match is not None:
                remap[old_idx] = match
                continue

        if len(dst.instruments) >= max_ins:
            raise ValueError(f"Furnace instrument limit ({max_ins}) exceeded during concatenation.")
        new_idx = len(dst.instruments)
        dst.instruments.append(ic)
        remap[old_idx] = new_idx

    waves_changed = any(k != v for k, v in wave_remap.items())
    grooves_changed = any(k != v for k, v in groove_remap.items()) or bool(legacy_09_remap)

    def _rewrite_fur_fx(fx: Effect) -> Effect:
        code = fx.code.upper()
        if waves_changed and code == "10" and fx.param is not None and fx.param in wave_remap:
            return Effect(fx.code, wave_remap[fx.param])
        if code == "09" and fx.param is not None:
            if groove_remap and fx.param in groove_remap:
                return Effect(fx.code, groove_remap[fx.param])
            if legacy_09_remap and fx.param in legacy_09_remap:
                return Effect(fx.code, legacy_09_remap[fx.param])
        return fx

    rewriter = _rewrite_fur_fx if (waves_changed or grooves_changed) else None
    return _MergeContext(inst_remap=remap, effect_rewriter=rewriter)


def _merge_ftm_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.famitracker.instruments import INST_2A03, INST_N163, INST_S5B, INST_VRC6
    from .formats.famitracker.song import FTMSong

    assert isinstance(dst, FTMSong) and isinstance(src, FTMSong)
    chip_map = {INST_2A03: "2a03", INST_VRC6: "vrc6", INST_N163: "n163", INST_S5B: "s5b"}
    src_by_slot = {ins.index: ins for ins in src.instruments}
    dst_slots = {ins.index for ins in dst.instruments}

    src_seqs = {(s.chip, s.seq_type, s.index): s for s in src.sequences}
    used_seq_ids: dict[tuple[str, int], set[int]] = {}
    for s in dst.sequences:
        used_seq_ids.setdefault((s.chip, s.seq_type), set()).add(s.index)
    seq_remap: dict[tuple[str, int, int], int] = {}

    src_dpcm_by_1 = {s.index + 1: s for s in src.samples}
    dst_used_dpcm = {s.index for s in dst.samples}
    dpcm_remap_1: dict[int, int] = {}

    remap: dict[int, int] = {}
    for old_slot in used_src:
        src_ins = src_by_slot.get(old_slot)
        if src_ins is None:
            continue
        ic = _copy.deepcopy(src_ins)
        chip_key = chip_map.get(ic.inst_type)
        if chip_key is not None:
            new_bindings: list[tuple[bool, int]] = []
            for stype, (enabled, sidx) in enumerate(ic.sequences):
                if not enabled:
                    new_bindings.append((False, 0))
                    continue
                skey = (chip_key, stype, sidx)
                if skey not in seq_remap:
                    # Reuse identical sequence if deduplicate is enabled!
                    src_s_obj = src_seqs.get(skey)
                    reused_s: int | None = None
                    if deduplicate and src_s_obj is not None:
                        # Prefer an identical sequence at the same slot index sidx first!
                        for ds in sorted(dst.sequences, key=lambda seq: (0 if seq.index == sidx else 1, seq.index)):
                            if (
                                ds.chip == src_s_obj.chip
                                and ds.seq_type == src_s_obj.seq_type
                                and ds.data == src_s_obj.data
                                and ds.loop == src_s_obj.loop
                                and ds.release == src_s_obj.release
                                and ds.setting == src_s_obj.setting
                            ):
                                reused_s = ds.index
                                break
                    if reused_s is not None:
                        seq_remap[skey] = reused_s
                    else:
                        taken = used_seq_ids.setdefault((chip_key, stype), set())
                        free_s = next((i for i in range(128) if i not in taken), None)
                        if free_s is None:
                            raise ValueError(f"FamiTracker sequence limit (128) exceeded for {chip_key} type {stype}.")
                        taken.add(free_s)
                        seq_remap[skey] = free_s
                        if src_s_obj is not None:
                            sc = _copy.deepcopy(src_s_obj)
                            sc.index = free_s
                            dst.sequences.append(sc)
                new_bindings.append((True, seq_remap[skey]))
            ic.sequences = new_bindings

        if ic.dpcm_keymap:
            new_km: dict[int, tuple[int, int, int]] = {}
            for note_k, (s1, pl, dlt) in ic.dpcm_keymap.items():
                if s1 > 0 and s1 in src_dpcm_by_1:
                    if s1 not in dpcm_remap_1:
                        src_smp = src_dpcm_by_1[s1]
                        reused_d1: int | None = None
                        if deduplicate:
                            for ds_ex in sorted(dst.samples, key=lambda s: (0 if s.index == src_smp.index else 1, s.index)):
                                if ds_ex.name == src_smp.name and ds_ex.encoded_dpcm_bytes() == src_smp.encoded_dpcm_bytes():
                                    reused_d1 = ds_ex.index + 1
                                    break
                        if reused_d1 is not None:
                            dpcm_remap_1[s1] = reused_d1
                        else:
                            free_d = next((i for i in range(64) if i not in dst_used_dpcm), None)
                            if free_d is None:
                                raise ValueError("FamiTracker DPCM sample limit (64) exceeded during concatenation.")
                            dst_used_dpcm.add(free_d)
                            ds_smp = _copy.deepcopy(src_smp)
                            ds_smp.index = free_d
                            dst.samples.append(ds_smp)
                            dpcm_remap_1[s1] = free_d + 1
                    new_km[note_k] = (dpcm_remap_1[s1], pl, dlt)
            ic.dpcm_keymap = new_km

        if deduplicate:
            # Normalize disabled sequence slots (False, stale_idx) -> (False, 0) on BOTH sides before comparing!
            ic_norm = _copy.deepcopy(ic)
            ic_norm.index = 0
            ic_norm.sequences = [(en, idx if en else 0) for en, idx in ic_norm.sequences]
            match_i: int | None = None
            for di, existing_ins in enumerate(dst.instruments):
                ex_norm = _copy.deepcopy(existing_ins)
                ex_norm.index = 0
                ex_norm.sequences = [(en, idx if en else 0) for en, idx in ex_norm.sequences]
                if ex_norm == ic_norm:
                    match_i = di
                    break
            if match_i is not None:
                remap[old_slot] = dst.instruments[match_i].index
                continue

        free_slot = next((i for i in range(64) if i not in dst_slots), None)
        if free_slot is None:
            raise ValueError("FamiTracker instrument limit (64) exceeded during concatenation.")
        dst_slots.add(free_slot)
        ic.index = free_slot
        dst.instruments.append(ic)
        remap[old_slot] = free_slot
    dst.instruments.sort(key=lambda i: i.index)
    # Keep dst.sequences in canonical chip block order matching serialize_ftm (2a03 -> vrc6 -> n163 -> s5b).
    _chip_order = {"2a03": 0, "vrc6": 1, "n163": 2, "s5b": 3}
    dst.sequences.sort(key=lambda s: _chip_order.get(s.chip, 99))
    dst.samples.sort(key=lambda s: s.index)

    # Merge 0CC/Dn-FamiTracker grooves (0..31) and remap Oxx groove-select effects on section k!
    groove_remap: dict[int, int] = {}
    if src.grooves:
        for old_g in sorted(src.grooves):
            sg = src.grooves[old_g]
            if not sg:
                continue
            if old_g in dst.grooves and dst.grooves[old_g] == sg:
                groove_remap[old_g] = old_g
                continue
            existing_g = next((k for k, dg in dst.grooves.items() if dg == sg), None)
            if existing_g is not None:
                groove_remap[old_g] = existing_g
                continue
            free_g = next((k for k in range(32) if k not in dst.grooves), None)
            if free_g is None:
                raise ValueError("FamiTracker groove limit (32) exceeded during concatenation.")
            dst.grooves[free_g] = list(sg)
            groove_remap[old_g] = free_g

    grooves_changed = any(k != v for k, v in groove_remap.items())

    def _rewrite_ftm_fx(fx: Effect) -> Effect:
        if grooves_changed and fx.code.upper() == "O" and fx.param is not None and fx.param in groove_remap:
            return Effect(fx.code, groove_remap[fx.param])
        return fx

    return _MergeContext(
        inst_remap=remap,
        effect_rewriter=_rewrite_ftm_fx if grooves_changed else None,
        groove_remap=groove_remap,
    )


def _merge_dmf_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.dmf.song import DMFSong

    assert isinstance(dst, DMFSong) and isinstance(src, DMFSong)
    wave_remap: dict[int, int] = {}
    if src.wavetables:
        for old_w, w in enumerate(src.wavetables):
            if deduplicate:
                match_w = next((i for i, dw in enumerate(dst.wavetables) if dw == w), None)
                if match_w is not None:
                    wave_remap[old_w] = match_w
                    continue
            if len(dst.wavetables) >= 256:
                raise ValueError("DefleMask wavetable limit (256) exceeded during concatenation.")
            wave_remap[old_w] = len(dst.wavetables)
            dst.wavetables.append(_copy.deepcopy(w))
    if src.samples:
        if not (deduplicate and len(src.samples) <= len(dst.samples) and dst.samples[: len(src.samples)] == src.samples):
            if len(dst.samples) + len(src.samples) > 256:
                raise ValueError("DefleMask sample limit (256) exceeded during concatenation.")
            dst.samples.extend(_copy.deepcopy(s) for s in src.samples)

    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        ic = _copy.deepcopy(src.instruments[old_idx])
        if wave_remap and ic.wave_macro is not None:
            ic.wave_macro.values = [wave_remap.get(v, v) if v >= 0 else v for v in ic.wave_macro.values]
        if deduplicate:
            match = _find_identical_instrument(dst.instruments, ic)
            if match is not None:
                remap[old_idx] = match
                continue
        if len(dst.instruments) >= 256:
            raise ValueError("DefleMask instrument limit (256) exceeded during concatenation.")
        new_idx = len(dst.instruments)
        dst.instruments.append(ic)
        remap[old_idx] = new_idx

    waves_changed = any(k != v for k, v in wave_remap.items())

    def _rewrite_dmf_fx(fx: Effect) -> Effect:
        if waves_changed and fx.code.upper() == "10" and fx.param is not None and fx.param in wave_remap:
            return Effect(fx.code, wave_remap[fx.param])
        return fx

    return _MergeContext(inst_remap=remap, effect_rewriter=_rewrite_dmf_fx if waves_changed else None)


def _merge_btm_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.bambootracker.song import BambooTrackerSong

    assert isinstance(dst, BambooTrackerSong) and isinstance(src, BambooTrackerSong)
    src_slots = {ins.index for ins in src.instruments}
    remap: dict[int, int] = {}
    for old_slot in used_src:
        if old_slot not in src_slots:
            continue
        exported = src.export_instrument(old_slot)
        if deduplicate:
            from .optimize import _normalize_btm_exported_instrument

            norm_exp = _normalize_btm_exported_instrument(exported)
            matched_slot: int | None = None
            for existing in dst.instruments:
                if existing.name == exported.name and existing.inst_type == exported.inst_type:
                    try:
                        ex_exp = _normalize_btm_exported_instrument(dst.export_instrument(existing.index))
                        if ex_exp == norm_exp:
                            matched_slot = existing.index
                            break
                    except Exception:
                        pass
            if matched_slot is not None:
                remap[old_slot] = matched_slot
                continue
        new_slot = dst.import_instrument(exported)
        remap[old_slot] = new_slot
    dst.instruments.sort(key=lambda i: i.index)

    # Merge grooves (reusing identical existing grooves) and remap 0Oxx groove-select effects on section k.
    groove_remap: dict[int, int] = {}
    for old_g, sg in enumerate(src.grooves):
        existing_g = next((i for i, dg in enumerate(dst.grooves) if dg == sg), None)
        if existing_g is not None:
            groove_remap[old_g] = existing_g
            continue
        if len(dst.grooves) >= 128:
            raise ValueError("BambooTracker groove limit (128) exceeded during concatenation.")
        groove_remap[old_g] = len(dst.grooves)
        dst.grooves.append(list(sg))

    grooves_changed = any(k != v for k, v in groove_remap.items())

    def _rewrite_btm_fx(fx: Effect) -> Effect:
        if grooves_changed and fx.code.upper() == "0O" and fx.param is not None and fx.param in groove_remap:
            return Effect(fx.code, groove_remap[fx.param])
        return fx

    return _MergeContext(
        inst_remap=remap,
        effect_rewriter=_rewrite_btm_fx if grooves_changed else None,
        groove_remap=groove_remap,
    )


def _merge_rad_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.rad.song import RADSong

    assert isinstance(dst, RADSong) and isinstance(src, RADSong)
    src_by_0 = {ins.index - 1: ins for ins in src.instruments}
    dst_used_1 = {ins.index for ins in dst.instruments}
    remap: dict[int, int] = {}
    for old_0 in used_src:
        src_ins = src_by_0.get(old_0)
        if src_ins is None:
            continue
        ic = _copy.deepcopy(src_ins)
        if deduplicate:
            match_i = _find_identical_instrument(dst.instruments, ic, ignore_index=True)
            if match_i is not None:
                remap[old_0] = dst.instruments[match_i].index - 1
                continue
        free_1 = next((i for i in range(1, 128) if i not in dst_used_1), None)
        if free_1 is None:
            raise ValueError("RAD instrument limit (127) exceeded during concatenation.")
        dst_used_1.add(free_1)
        ic.index = free_1
        dst.instruments.append(ic)
        remap[old_0] = free_1 - 1
    dst.instruments.sort(key=lambda i: i.index)
    return _MergeContext(inst_remap=remap)


def _merge_a2m_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.a2m.instruments import A2M_MAX_INSTRUMENTS, A2M_MAX_MACRO_TABLES
    from .formats.a2m.song import A2MSong

    assert isinstance(dst, A2MSong) and isinstance(src, A2MSong)

    # Merge arpeggio_tables and vibrato_tables (1..255) referenced by src.
    arp_remap: dict[int, int] = {}
    for old_k, atab in sorted(src.arpeggio_tables.items()):
        if deduplicate:
            existing_k = next((dk for dk, dt in dst.arpeggio_tables.items() if dt == atab), None)
            if existing_k is not None:
                arp_remap[old_k] = existing_k
                continue
        free_k = next((i for i in range(1, A2M_MAX_MACRO_TABLES + 1) if i not in dst.arpeggio_tables), None)
        if free_k is None:
            raise ValueError(f"AdLib Tracker II arpeggio table limit ({A2M_MAX_MACRO_TABLES}) exceeded.")
        dst.arpeggio_tables[free_k] = _copy.deepcopy(atab)
        arp_remap[old_k] = free_k

    vib_remap: dict[int, int] = {}
    for old_k, vtab in sorted(src.vibrato_tables.items()):
        if deduplicate:
            existing_k = next((dk for dk, dt in dst.vibrato_tables.items() if dt == vtab), None)
            if existing_k is not None:
                vib_remap[old_k] = existing_k
                continue
        free_k = next((i for i in range(1, A2M_MAX_MACRO_TABLES + 1) if i not in dst.vibrato_tables), None)
        if free_k is None:
            raise ValueError(f"AdLib Tracker II vibrato table limit ({A2M_MAX_MACRO_TABLES}) exceeded.")
        dst.vibrato_tables[free_k] = _copy.deepcopy(vtab)
        vib_remap[old_k] = free_k

    # Identify reusable blank unreferenced slots in dst (keeping 0..n_channels-1 pinned for voice_table!).
    # Check OPL/macro data emptiness (not name) because AT2 pre-fills blank slot names like ' st-021: '.
    def _a2m_slot_has_no_patch(ins: Any) -> bool:
        return bool(
            ins.fm_data.is_zero()
            and ins.panning == 0
            and ins.fine_tune == 0
            and ins.perc_voice == 0
            and (ins.fmreg_table is None or ins.fmreg_table.is_empty())
            and not any(ins.disabled_fmreg_cols)
            and ins.second_voice is None
        )

    used_dst = set(dst.get_used_instruments(scope="order", order="sorted"))
    free_slots = [
        i
        for i in range(dst.n_channels, len(dst.instruments))
        if i not in used_dst and dst.instruments[i].is_empty()
    ] + [
        i
        for i in range(dst.n_channels, len(dst.instruments))
        if i not in used_dst and not dst.instruments[i].is_empty() and _a2m_slot_has_no_patch(dst.instruments[i])
    ]

    remap: dict[int, int] = {}
    for old_idx in used_src:
        if old_idx < 0 or old_idx >= len(src.instruments):
            continue
        ic = _copy.deepcopy(src.instruments[old_idx])
        if ic.fmreg_table is not None:
            if ic.fmreg_table.arpeggio_table in arp_remap:
                ic.fmreg_table.arpeggio_table = arp_remap[ic.fmreg_table.arpeggio_table]
            if ic.fmreg_table.vibrato_table in vib_remap:
                ic.fmreg_table.vibrato_table = vib_remap[ic.fmreg_table.vibrato_table]
        if deduplicate:
            match = _find_identical_instrument(dst.instruments, ic)
            if match is not None:
                remap[old_idx] = match
                continue
        if free_slots:
            slot = free_slots.pop(0)
            dst.instruments[slot] = ic
            remap[old_idx] = slot
        else:
            if len(dst.instruments) >= A2M_MAX_INSTRUMENTS:
                raise ValueError(
                    f"AdLib Tracker II instrument limit ({A2M_MAX_INSTRUMENTS}) exceeded during concatenation."
                )
            slot = len(dst.instruments)
            dst.instruments.append(ic)
            remap[old_idx] = slot
    return _MergeContext(inst_remap=remap)


def _vt2_ornament_is_blank(orn: Any) -> bool:
    vals = getattr(orn, "values", ())
    return not vals or (list(vals) == [0] and getattr(orn, "loop", 0) == 0)


def _merge_vt2_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.vt2.song import VT2Song
    from .optimize import _vt2_sample_is_blank

    assert isinstance(dst, VT2Song) and isinstance(src, VT2Song)
    used_dst = set(dst.get_used_instruments(scope="order", order="sorted"))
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
        sc = _copy.deepcopy(src_by_0[old_0])
        if deduplicate:
            match_i = _find_identical_instrument(dst.instruments, sc, ignore_index=True)
            if match_i is not None:
                remap[old_0] = dst.instruments[match_i].index - 1
                continue
        if not free_slots:
            raise ValueError("Vortex Tracker II sample limit (31) exceeded during concatenation.")
        new_0 = free_slots.pop(0)
        sc.index = new_0 + 1
        if new_0 in dst_by_0:
            dst.instruments[dst_by_0[new_0]] = sc
        else:
            dst.instruments.append(sc)
            dst_by_0[new_0] = len(dst.instruments) - 1
        remap[old_0] = new_0

    # Merge ornaments (1..15) referenced by src.cell_env_orn!
    used_dst_orns: set[int] = {
        orn for (_p, _r, _ch), (_env, orn) in dst.cell_env_orn.items() if orn is not None and 1 <= orn <= 15
    }
    used_src_orns: set[int] = {
        orn for (_p, _r, _ch), (_env, orn) in src.cell_env_orn.items() if orn is not None and 1 <= orn <= 15
    }
    dst_orn_by_1 = {o.index: idx for idx, o in enumerate(dst.ornaments)}
    src_orn_by_1 = {o.index: o for o in src.ornaments}
    free_orns = [
        i
        for i in range(1, 16)
        if i not in used_dst_orns and (i not in dst_orn_by_1 or _vt2_ornament_is_blank(dst.ornaments[dst_orn_by_1[i]]))
    ]
    orn_remap: dict[int, int] = {}
    for old_o in sorted(used_src_orns):
        src_o = src_orn_by_1.get(old_o)
        if src_o is None:
            continue
        if deduplicate:
            matched_o = next(
                (
                    do.index
                    for do in dst.ornaments
                    if do.values == src_o.values and do.loop == src_o.loop
                ),
                None,
            )
            if matched_o is not None:
                orn_remap[old_o] = matched_o
                continue
        if not free_orns:
            raise ValueError("Vortex Tracker II ornament limit (15) exceeded during concatenation.")
        new_o = free_orns.pop(0)
        oc = _copy.deepcopy(src_o)
        oc.index = new_o
        if new_o in dst_orn_by_1:
            dst.ornaments[dst_orn_by_1[new_o]] = oc
        else:
            dst.ornaments.append(oc)
            dst_orn_by_1[new_o] = len(dst.ornaments) - 1
        orn_remap[old_o] = new_o

    return _MergeContext(inst_remap=remap, ornament_remap=orn_remap)


def _merge_uge_assets(dst: Song, src: Song, *, deduplicate: bool) -> _MergeContext:
    from .formats.uge.instruments import UGE_DEFAULT_WAVES, UGE_INSTRUMENTS_PER_BANK, UGE_ROUTINE_COUNT, UGE_WAVE_COUNT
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

    # Merge wavetables referenced by src wave instruments into dst._wavetables (16-slot bank).
    dst_used_waves: set[int] = {dst._wave_instruments[i].waveform for i in dst_w if 0 <= i < UGE_INSTRUMENTS_PER_BANK}
    src_used_waves: set[int] = {src._wave_instruments[i].waveform for i in src_w if 0 <= i < UGE_INSTRUMENTS_PER_BANK}
    wave_remap: dict[int, int] = {}
    for old_w in sorted(src_used_waves):
        if not (0 <= old_w < UGE_WAVE_COUNT):
            continue
        raw_w = src._wavetables[old_w].to_raw_bytes()
        # Reuse existing identical wavetable in dst if present!
        existing_w = next(
            (i for i in range(UGE_WAVE_COUNT) if dst._wavetables[i].to_raw_bytes() == raw_w),
            None,
        )
        if existing_w is not None:
            wave_remap[old_w] = existing_w
            dst_used_waves.add(existing_w)
            continue
        free_w = next(
            (
                i
                for i in range(UGE_WAVE_COUNT)
                if i not in dst_used_waves
                and dst._wavetables[i].to_raw_bytes() == UGE_DEFAULT_WAVES[i % len(UGE_DEFAULT_WAVES)]
            ),
            None,
        )
        if free_w is None:
            free_w = next((i for i in range(UGE_WAVE_COUNT) if i not in dst_used_waves), None)
        if free_w is None:
            raise ValueError(f"hUGETracker wavetable limit ({UGE_WAVE_COUNT}) exceeded during concatenation.")
        dst._wavetables[free_w] = _copy.deepcopy(src._wavetables[old_w])
        dst_used_waves.add(free_w)
        wave_remap[old_w] = free_w

    # Merge non-empty routines (0..15) and remap 6xx calls!
    routine_remap: dict[int, int] = {}
    for old_r, rcode in enumerate(src.routines):
        if not rcode.strip():
            continue
        existing_r = next((i for i, dc in enumerate(dst.routines) if dc == rcode), None)
        if existing_r is not None:
            routine_remap[old_r] = existing_r
            continue
        free_r = next((i for i in range(UGE_ROUTINE_COUNT) if not dst.routines[i].strip()), None)
        if free_r is None:
            raise ValueError(f"hUGETracker routine limit ({UGE_ROUTINE_COUNT}) exceeded during concatenation.")
        dst.routines[free_r] = rcode
        routine_remap[old_r] = free_r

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
            ic = _copy.deepcopy(src_bank[old_local])
            if bank_idx == 1 and ic.waveform in wave_remap:
                ic.waveform = wave_remap[ic.waveform]
            if deduplicate:
                match = next((i for i in dst_used if dst_bank[i] == ic), None)
                if match is not None:
                    remap[bank_idx * UGE_INSTRUMENTS_PER_BANK + old_local] = match
                    continue
            if not free:
                bank_name = ("duty", "wave", "noise")[bank_idx]
                raise ValueError(
                    f"hUGETracker {bank_name} instrument bank limit ({UGE_INSTRUMENTS_PER_BANK}) "
                    "exceeded during concatenation."
                )
            new_local = free.pop(0)
            dst_bank[new_local] = ic
            dst_used.add(new_local)
            remap[bank_idx * UGE_INSTRUMENTS_PER_BANK + old_local] = new_local

    def _rewrite_uge_fx(fx: Effect) -> Effect:
        if routine_remap and fx.code.upper() == "6" and fx.param is not None and fx.param in routine_remap:
            return Effect(fx.code, routine_remap[fx.param])
        return fx

    return _MergeContext(inst_remap=remap, effect_rewriter=_rewrite_uge_fx if routine_remap else None)


def _merge_lsdj_assets(
    dst: Song,
    src: Song,
    src_sub_idx: int,
    used_src: list[int],
    *,
    deduplicate: bool = False,
) -> _MergeContext:
    from .formats.lsdj.instruments import (
        LSDJ_GROOVE_COUNT,
        LSDJ_INSTRUMENT_COUNT,
        LSDJ_SYNTH_COUNT,
        LSDJ_TABLE_COUNT,
        LSDJ_WAVE_COUNT,
    )
    from .formats.lsdj.song import LSDJSong

    assert isinstance(dst, LSDJSong) and isinstance(src, LSDJSong)
    dproj = dst._projects[0]
    sproj = src._projects[src_sub_idx]

    # 1. Collect tables, grooves, synths, waves referenced by src phrases & used instruments.
    src_tables_used: set[int] = set()
    # Always include default groove 0 so differing grooves[0] between sections gets merged & remapped!
    src_grooves_used: set[int] = {0}
    for pid in sproj.phrases:
        for _r, cell in sproj.phrases[pid].iter_nonempty():
            for fx in _nonnull_effects(cell.effects):
                c = fx.code.upper()
                if c == "A" and fx.param is not None and 0 <= fx.param < LSDJ_TABLE_COUNT:
                    src_tables_used.add(fx.param)
                elif c == "G" and fx.param is not None and 0 <= fx.param < LSDJ_GROOVE_COUNT:
                    src_grooves_used.add(fx.param)
    for old_i in used_src:
        if 0 <= old_i < min(LSDJ_INSTRUMENT_COUNT, len(sproj.instruments)):
            t_idx = sproj.instruments[old_i].table
            if t_idx is not None and 0 <= t_idx < LSDJ_TABLE_COUNT:
                src_tables_used.add(t_idx)
    # Transitive closure of table-to-table Axx & Gxx references!
    queue_t = list(src_tables_used)
    while queue_t:
        ti = queue_t.pop()
        for step in sproj.tables[ti].steps:
            for cmd, val in ((step.cmd1, step.val1), (step.cmd2, step.val2)):
                if cmd == "A" and 0 <= val < LSDJ_TABLE_COUNT and val not in src_tables_used:
                    src_tables_used.add(val)
                    queue_t.append(val)
                elif cmd == "G" and 0 <= val < LSDJ_GROOVE_COUNT:
                    src_grooves_used.add(val)

    # Merge grooves FIRST (32-slot limit; groove 0 is default) so table dedup can compare remapped Gxx!
    dst_grooves_used: set[int] = {0}
    for pid in dproj.phrases:
        for _r, cell in dproj.phrases[pid].iter_nonempty():
            for fx in _nonnull_effects(cell.effects):
                if fx.code.upper() == "G" and fx.param is not None and 0 <= fx.param < LSDJ_GROOVE_COUNT:
                    dst_grooves_used.add(fx.param)
    free_grooves = [i for i in range(1, LSDJ_GROOVE_COUNT) if i not in dst_grooves_used]
    groove_remap: dict[int, int] = {}
    for old_g in sorted(src_grooves_used):
        sg = sproj.grooves[old_g]
        if old_g in dst_grooves_used and dproj.grooves[old_g] == sg:
            groove_remap[old_g] = old_g
            continue
        existing_g = next((i for i in dst_grooves_used if dproj.grooves[i] == sg), None)
        if existing_g is not None:
            groove_remap[old_g] = existing_g
            continue
        if not free_grooves:
            raise ValueError(f"LSDJ groove limit ({LSDJ_GROOVE_COUNT}) exceeded during concatenation.")
        new_g = free_grooves.pop(0)
        dproj.grooves[new_g] = list(sg)
        dst_grooves_used.add(new_g)
        groove_remap[old_g] = new_g

    # Merge tables (32-slot limit), deduplicating identical allocated tables when deduplicate=True!
    free_tables = [i for i in range(LSDJ_TABLE_COUNT) if not dproj.tables[i].allocated]
    table_remap: dict[int, int] = {}
    newly_allocated_tables: set[int] = set()

    def _lsdj_table_steps_match(dt: Any, st: Any, t_identity: bool) -> bool:
        for ds_st, ss_st in zip(dt.steps, st.steps):
            if ds_st.envelope != ss_st.envelope or ds_st.transpose != ss_st.transpose:
                return False
            for d_c, d_v, s_c, s_v in (
                (ds_st.cmd1, ds_st.val1, ss_st.cmd1, ss_st.val1),
                (ds_st.cmd2, ds_st.val2, ss_st.cmd2, ss_st.val2),
            ):
                if d_c != s_c:
                    return False
                if s_c == "G" and s_v in groove_remap:
                    if d_v != groove_remap[s_v]:
                        return False
                elif s_c == "A":
                    if not t_identity or d_v != s_v:
                        return False
                elif d_v != s_v:
                    return False
        return True

    if deduplicate and src_tables_used and all(
        dproj.tables[t].allocated and _lsdj_table_steps_match(dproj.tables[t], sproj.tables[t], True)
        for t in src_tables_used
    ):
        for old_t in src_tables_used:
            table_remap[old_t] = old_t
    else:
        for old_t in sorted(src_tables_used):
            if deduplicate:
                cand_order = [old_t] + [i for i in range(LSDJ_TABLE_COUNT) if i != old_t]
                matched_t = next(
                    (
                        ci
                        for ci in cand_order
                        if dproj.tables[ci].allocated
                        and _lsdj_table_steps_match(dproj.tables[ci], sproj.tables[old_t], False)
                    ),
                    None,
                )
                if matched_t is not None:
                    table_remap[old_t] = matched_t
                    continue
            if not free_tables:
                raise ValueError(f"LSDJ table limit ({LSDJ_TABLE_COUNT}) exceeded during concatenation.")
            new_t = free_tables.pop(0)
            dproj.tables[new_t] = _copy.deepcopy(sproj.tables[old_t])
            dproj.tables[new_t].allocated = True
            table_remap[old_t] = new_t
            newly_allocated_tables.add(new_t)

    # Remap Axx / Gxx ONLY inside newly allocated tables!
    for new_t in newly_allocated_tables:
        for step in dproj.tables[new_t].steps:
            if step.cmd1 == "A" and step.val1 in table_remap:
                step.val1 = table_remap[step.val1]
            elif step.cmd1 == "G" and step.val1 in groove_remap:
                step.val1 = groove_remap[step.val1]
            if step.cmd2 == "A" and step.val2 in table_remap:
                step.val2 = table_remap[step.val2]
            elif step.cmd2 == "G" and step.val2 in groove_remap:
                step.val2 = groove_remap[step.val2]

    # Merge synths (16-slot limit) & waves (256-slot limit: 16 waves per synth) for wave instruments
    dst_used_synths: set[int] = {
        ins.synth for ins in dproj.instruments if ins.allocated and ins.instrument_type == "wave"
    }
    free_synths = [i for i in range(LSDJ_SYNTH_COUNT) if i not in dst_used_synths]
    synth_remap: dict[int, int] = {}

    def _lsdj_synth_bank_matches(dst_syn: int, src_syn: int) -> bool:
        if dproj.synths[dst_syn] != sproj.synths[src_syn]:
            return False
        for w_off in range(16):
            dw_i = dst_syn * 16 + w_off
            sw_i = src_syn * 16 + w_off
            if dw_i < LSDJ_WAVE_COUNT and sw_i < LSDJ_WAVE_COUNT:
                if dproj.wavetables[dw_i].to_raw_bytes() != sproj.wavetables[sw_i].to_raw_bytes():
                    return False
        return True

    # Merge instruments (64-slot limit); guard degenerate short instrument banks cleanly.
    from .formats.lsdj.instruments import LSDJInstrument

    while len(dproj.instruments) < LSDJ_INSTRUMENT_COUNT:
        dproj.instruments.append(LSDJInstrument(allocated=False))
    used_dst = set(dst.get_used_instruments(scope="order", order="sorted", subsong=0))
    free_insts = [
        i
        for i in range(LSDJ_INSTRUMENT_COUNT)
        if i not in used_dst and not dproj.instruments[i].allocated
    ]
    remap: dict[int, int] = {}
    for old_i in used_src:
        if old_i < 0 or old_i >= min(LSDJ_INSTRUMENT_COUNT, len(sproj.instruments)):
            continue
        ic = _copy.deepcopy(sproj.instruments[old_i])
        ic.allocated = True
        if ic.table is not None and ic.table in table_remap:
            ic.table = table_remap[ic.table]
        if ic.instrument_type == "wave":
            old_syn = ic.synth
            if old_syn not in synth_remap:
                matched_syn: int | None = None
                if deduplicate:
                    cand_syns = ([old_syn] if old_syn in dst_used_synths else []) + [
                        s for s in sorted(dst_used_synths) if s != old_syn
                    ]
                    matched_syn = next((cs for cs in cand_syns if _lsdj_synth_bank_matches(cs, old_syn)), None)
                if matched_syn is not None:
                    synth_remap[old_syn] = matched_syn
                else:
                    if not free_synths:
                        raise ValueError(
                            f"LSDJ synth/wave bank limit ({LSDJ_SYNTH_COUNT}) exceeded during concatenation."
                        )
                    new_syn = free_synths.pop(0)
                    dproj.synths[new_syn] = _copy.deepcopy(sproj.synths[old_syn])
                    for w_off in range(16):
                        src_w_idx = old_syn * 16 + w_off
                        dst_w_idx = new_syn * 16 + w_off
                        if src_w_idx < LSDJ_WAVE_COUNT and dst_w_idx < LSDJ_WAVE_COUNT:
                            dproj.wavetables[dst_w_idx] = _copy.deepcopy(sproj.wavetables[src_w_idx])
                    dst_used_synths.add(new_syn)
                    synth_remap[old_syn] = new_syn
            new_syn = synth_remap[old_syn]
            wave_local = ic.wave - old_syn * 16
            ic.synth = new_syn
            if 0 <= wave_local < 16:
                ic.wave = new_syn * 16 + wave_local
            elif dproj.format_version >= 16:
                ic.wave = (new_syn << 4) | (ic.wave & 0x0F)
        if sproj.format_version != dproj.format_version:
            ic._raw_bytes = b""
            ic._adsr_speed_bits = 4 if dproj.format_version >= 13 else 3
            ic = LSDJInstrument.from_raw_bytes(
                ic.to_raw_bytes(format_version=dproj.format_version),
                name=ic.name,
                allocated=ic.allocated,
                format_version=dproj.format_version,
            )
        if deduplicate:
            match_i = next(
                (
                    i
                    for i, existing in enumerate(dproj.instruments)
                    if existing.allocated and existing == ic
                ),
                None,
            )
            if match_i is not None:
                remap[old_i] = match_i
                continue
        if not free_insts:
            raise ValueError(f"LSDJ instrument limit ({LSDJ_INSTRUMENT_COUNT}) exceeded during concatenation.")
        new_i = free_insts.pop(0)
        dproj.instruments[new_i] = ic
        if old_i < len(sproj._raw_instrument_names) and new_i < len(dproj._raw_instrument_names):
            dproj._raw_instrument_names[new_i] = sproj._raw_instrument_names[old_i]
        remap[old_i] = new_i

    def _rewrite_lsdj_fx(fx: Effect) -> Effect:
        c = fx.code.upper()
        if c == "A" and fx.param is not None and fx.param in table_remap:
            return Effect(fx.code, table_remap[fx.param])
        if c == "G" and fx.param is not None and fx.param in groove_remap:
            return Effect(fx.code, groove_remap[fx.param])
        return fx

    rewriter = _rewrite_lsdj_fx if (table_remap or groove_remap) else None
    return _MergeContext(inst_remap=remap, effect_rewriter=rewriter, groove_remap=groove_remap)


def _merge_sf2_assets(
    dst: Song,
    src: Song,
    src_sub_idx: int,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.sf2.instruments import SF2Table
    from .formats.sf2.song import SF2Song

    assert isinstance(dst, SF2Song) and isinstance(src, SF2Song)

    # Helper to copy/deduplicate and relocate sound-table slices (Wave, Pulse, Filter, Arp, HR, Tempo)
    dst_free_end: dict[str, int] = {}
    slice_cache: dict[tuple[str, int], int] = {}

    def _table_used_end(tbl: SF2Table, extra_min_end: int = 0) -> int:
        last = -1
        for i, row in enumerate(tbl.rows):
            if any(row) or tbl.get_text(i):
                last = i
        return max(last + 1, extra_min_end)

    def _relocate_table_slice(table_name: str, start_idx: int, kind: str) -> int:
        key = (table_name, start_idx)
        if key in slice_cache:
            return slice_cache[key]
        dst_tbl = dst.get_table(table_name)
        src_tbl = src.get_table(table_name)
        if dst_tbl is None or src_tbl is None:
            return start_idx
        if dst_tbl.definition.column_count != src_tbl.definition.column_count:
            raise ValueError(
                f"SF2 {table_name} table column mismatch during concatenation: "
                f"{dst_tbl.definition.column_count} != {src_tbl.definition.column_count}."
            )
        n_src = len(src_tbl.rows)
        n_dst = len(dst_tbl.rows)
        if not (0 <= start_idx < n_src):
            return start_idx

        if table_name not in dst_free_end:
            end = _table_used_end(dst_tbl)
            if kind == "jump_last" and 0 < end < n_dst:
                prev_row = dst_tbl.rows[end - 1]
                if prev_row and any(prev_row) and prev_row[0] != 0x7F:
                    end += 1
            dst_free_end[table_name] = end
        used_end = dst_free_end[table_name]

        if kind == "single_row":
            target_row = list(src_tbl.rows[start_idx])
            for cand in range(used_end):
                if dst_tbl.rows[cand] == target_row:
                    slice_cache[key] = cand
                    return cand
            if used_end >= n_dst:
                raise ValueError(f"SF2 {table_name} table limit ({n_dst}) exceeded during concatenation.")
            dst_tbl.rows[used_end] = target_row
            s_txt = src_tbl.get_text(start_idx)
            if s_txt:
                dst_tbl.set_text(used_end, s_txt)
            dst_free_end[table_name] = used_end + 1
            slice_cache[key] = used_end
            return used_end

        if kind in ("arp", "tempo"):
            end_i = start_idx
            while end_i < n_src:
                v0 = src_tbl.rows[end_i][0] if src_tbl.rows[end_i] else 0x7F
                if kind == "arp" and (0x70 <= v0 <= 0x7F):
                    break
                if kind == "tempo" and v0 == 0x7F:
                    break
                end_i += 1
            if end_i >= n_src:
                end_i = n_src - 1
            raw_slice = [list(src_tbl.rows[i]) for i in range(start_idx, end_i + 1)]
            span = len(raw_slice)
            for cand in range(max(0, used_end - span + 1)):
                if all(dst_tbl.rows[cand + j] == raw_slice[j] for j in range(span)):
                    slice_cache[key] = cand
                    return cand
            if used_end + span > n_dst:
                raise ValueError(f"SF2 {table_name} table limit ({n_dst}) exceeded during concatenation.")
            for j, rvals in enumerate(raw_slice):
                dst_tbl.rows[used_end + j] = rvals
                s_txt = src_tbl.get_text(start_idx + j)
                if s_txt:
                    dst_tbl.set_text(used_end + j, s_txt)
            dst_free_end[table_name] = used_end + span
            slice_cache[key] = used_end
            return used_end

        # kind == "jump_last" (Wave col 1, Pulse/Filter col 2): trace reachable indices via linear advance + 0x7F jumps
        visited: set[int] = set()
        stack: list[int] = [start_idx]
        while stack:
            cur = stack.pop()
            if cur in visited or not (0 <= cur < n_src):
                continue
            visited.add(cur)
            row = src_tbl.rows[cur]
            if row and row[0] == 0x7F:
                if len(row) >= 2:
                    jump_col = len(row) - 1
                    tgt = row[jump_col]
                    if 0 <= tgt < n_src and tgt not in visited:
                        stack.append(tgt)
            elif not row or not any(row):
                # All-zero halting row (e.g. Filter/Pulse program end): include this
                # single halting row in the relocated slice and stop DFS so the
                # program neither scans to row 255 nor falls through in dst.
                continue
            elif cur + 1 < n_src:
                stack.append(cur + 1)

        min_idx = min(visited)
        max_idx = max(visited)
        span = max_idx - min_idx + 1
        entry_off = start_idx - min_idx

        def _relocated_rows(dst_base: int) -> list[list[int]]:
            delta = dst_base - min_idx
            out_rows: list[list[int]] = []
            for src_i in range(min_idx, max_idx + 1):
                rvals = list(src_tbl.rows[src_i])
                if src_i in visited and rvals and rvals[0] == 0x7F and len(rvals) >= 2:
                    jump_col = len(rvals) - 1
                    tgt_new = rvals[jump_col] + delta
                    if not (0 <= tgt_new < n_dst):
                        raise ValueError(
                            f"SF2 {table_name} jump target 0x{tgt_new:02X} exceeds table size ({n_dst})."
                        )
                    rvals[jump_col] = tgt_new
                out_rows.append(rvals)
            return out_rows

        for cand in range(max(0, used_end - span + 1)):
            try:
                expected = _relocated_rows(cand)
            except ValueError:
                continue
            if all(dst_tbl.rows[cand + j] == expected[j] for j in range(span)):
                for s_i in visited:
                    slice_cache[(table_name, s_i)] = cand + (s_i - min_idx)
                return cand + entry_off

        if used_end + span > n_dst:
            raise ValueError(f"SF2 {table_name} table limit ({n_dst}) exceeded during concatenation.")
        reloc = _relocated_rows(used_end)
        for j, rvals in enumerate(reloc):
            dst_tbl.rows[used_end + j] = rvals
            s_txt = src_tbl.get_text(min_idx + j)
            if s_txt:
                dst_tbl.set_text(used_end + j, s_txt)
        dst_free_end[table_name] = used_end + span
        for s_i in visited:
            slice_cache[(table_name, s_i)] = used_end + (s_i - min_idx)
        return used_end + entry_off

    # Seed dst_free_end for Wave/Pulse/Filter/HR so existing dst instrument pointers (even to zeroed row 0) aren't clobbered
    used_dst_insts = set(dst.get_used_instruments(scope="order", order="sorted", subsong=0))
    if dst.instruments:
        used_dst_insts.add(0)
    for tname in ("Wave", "Pulse", "Filter", "Arp", "HR", "Tempo"):
        dt = dst.get_table(tname)
        if dt is not None:
            min_end = 0
            if tname == "Wave":
                for di in used_dst_insts:
                    if 0 <= di < len(dst.instruments) and len(dst.instruments[di].raw_bytes) >= 5:
                        min_end = max(min_end, dst.instruments[di].wave_ptr + 1)
            elif tname == "Pulse":
                for di in used_dst_insts:
                    if 0 <= di < len(dst.instruments) and len(dst.instruments[di].raw_bytes) >= 6:
                        if (dst.instruments[di].raw_bytes[2] & 0x10) or dst.instruments[di].pulse_ptr:
                            min_end = max(min_end, dst.instruments[di].pulse_ptr + 1)
            elif tname == "Filter":
                for di in used_dst_insts:
                    if 0 <= di < len(dst.instruments) and len(dst.instruments[di].raw_bytes) >= 6:
                        if (dst.instruments[di].raw_bytes[2] & 0x20) or dst.instruments[di].filter_ptr:
                            min_end = max(min_end, dst.instruments[di].filter_ptr + 1)
            elif tname == "HR":
                for di in used_dst_insts:
                    if 0 <= di < len(dst.instruments) and len(dst.instruments[di].raw_bytes) >= 3:
                        if dst.instruments[di].raw_bytes[2] & 0x80:
                            min_end = max(min_end, (dst.instruments[di].raw_bytes[2] & 0x0F) + 1)
            end = _table_used_end(dt, extra_min_end=min_end)
            if tname in ("Wave", "Pulse", "Filter") and 0 < end < len(dt.rows):
                prev_row = dt.rows[end - 1]
                if prev_row and any(prev_row) and prev_row[0] != 0x7F:
                    end += 1
            dst_free_end[tname] = end

    # 1. Merge Commands table rows referenced by Cxx effects in src's active subsong
    cmd_remap: dict[int, int] = {}
    dst_cmd_tbl = dst._get_commands_table()
    src_cmd_tbl = src._get_commands_table()
    if dst_cmd_tbl is not None and src_cmd_tbl is not None:
        if dst_cmd_tbl.definition.column_count != src_cmd_tbl.definition.column_count:
            raise ValueError(
                f"SF2 Commands table column mismatch during concatenation: "
                f"{dst_cmd_tbl.definition.column_count} != {src_cmd_tbl.definition.column_count}."
            )
        used_src_cmds: set[int] = set()
        for ol in src.order_lists[src_sub_idx]:
            for st in ol.steps:
                tr = src.sequences.get(st.sequence)
                if tr is None:
                    continue
                for _r, cell in tr.iter_nonempty():
                    for fx in _nonnull_effects(cell.effects):
                        if fx.code.upper() == "C" and fx.param is not None:
                            used_src_cmds.add(fx.param)
        used_dst_cmds: set[int] = set()
        for ol in dst.order_lists[0]:
            for st in ol.steps:
                tr = dst.sequences.get(st.sequence)
                if tr is None:
                    continue
                for _r, cell in tr.iter_nonempty():
                    for fx in _nonnull_effects(cell.effects):
                        if fx.code.upper() == "C" and fx.param is not None:
                            used_dst_cmds.add(fx.param)

        free_cmds = [
            i
            for i in range(len(dst_cmd_tbl.rows))
            if i not in used_dst_cmds and not any(dst_cmd_tbl.rows[i])
        ]
        is_drv11_or_14 = dst.driver_version[0] in (11, 14) and dst_cmd_tbl.definition.column_count >= 3
        can_td = dst.driver_version[0] == 11 and dst.driver_version[1] >= 2 and dst_cmd_tbl.definition.column_count >= 3
        for old_c in sorted(used_src_cmds):
            if not (0 <= old_c < len(src_cmd_tbl.rows)):
                continue
            s_row = list(src_cmd_tbl.rows[old_c])
            if is_drv11_or_14:
                op = s_row[0] & 0x0F
                if op == 0x03:
                    s_row[2] = _relocate_table_slice("Arp", s_row[2], "arp")
                elif op == 0x0A:
                    s_row[2] = _relocate_table_slice("Filter", s_row[2], "jump_last")
                elif op == 0x0B:
                    s_row[2] = _relocate_table_slice("Wave", s_row[2], "jump_last")
                elif op == 0x0C:
                    s_row[2] = _relocate_table_slice("Pulse", s_row[2], "jump_last")
                elif op == 0x0D and can_td:
                    s_row[2] = _relocate_table_slice("Tempo", s_row[2], "tempo")
            match_c = next(
                (i for i in sorted(used_dst_cmds) if 0 <= i < len(dst_cmd_tbl.rows) and dst_cmd_tbl.rows[i] == s_row),
                None,
            )
            if match_c is not None:
                cmd_remap[old_c] = match_c
                continue
            if not free_cmds:
                raise ValueError(f"SF2 command table limit ({len(dst_cmd_tbl.rows)}) exceeded during concatenation.")
            new_c = free_cmds.pop(0)
            dst_cmd_tbl.rows[new_c] = s_row
            s_txt = src_cmd_tbl.get_text(old_c)
            if s_txt:
                dst_cmd_tbl.set_text(new_c, s_txt)
            used_dst_cmds.add(new_c)
            cmd_remap[old_c] = new_c

    # 2. Relocate sound-table pointers for referenced src instruments, THEN deduplicate/merge into free empty slots
    free_insts = [
        i
        for i, inst in enumerate(dst.instruments)
        if i not in used_dst_insts and inst.is_empty()
    ]
    remap: dict[int, int] = {}
    drv_major = dst.driver_version[0]
    src_pulse_tbl = src.get_table("Pulse")
    src_filter_tbl = src.get_table("Filter")
    for old_i in used_src:
        if not (0 <= old_i < len(src.instruments)):
            continue
        ic = src.instruments[old_i].copy()
        rb = ic.raw_bytes
        if drv_major in (11, 14) and len(rb) >= 6:
            # Wave pointer (byte 5)
            rb[5] = _relocate_table_slice("Wave", rb[5], "jump_last")
            # Pulse pointer (byte 4) when pulse flag (bit 4) or non-zero ptr or non-empty Pulse[0]
            if src_pulse_tbl is not None and (
                (rb[2] & 0x10) or rb[4] != 0 or (rb[4] < len(src_pulse_tbl.rows) and any(src_pulse_tbl.rows[rb[4]]))
            ):
                rb[4] = _relocate_table_slice("Pulse", rb[4], "jump_last")
            # Filter pointer (byte 3) when filter flag (bit 5) or non-zero ptr or non-empty Filter[0]
            if src_filter_tbl is not None and (
                (rb[2] & 0x20) or rb[3] != 0 or (rb[3] < len(src_filter_tbl.rows) and any(src_filter_tbl.rows[rb[3]]))
            ):
                rb[3] = _relocate_table_slice("Filter", rb[3], "jump_last")
            # Hard Restart table index (low nibble of byte 2) when HR bit (0x80) is set
            if (rb[2] & 0x80) and src.get_table("HR") is not None and dst.get_table("HR") is not None:
                hr_new = _relocate_table_slice("HR", rb[2] & 0x0F, "single_row")
                rb[2] = (rb[2] & 0xF0) | (hr_new & 0x0F)
        elif drv_major in (15, 16) and len(rb) >= 5 and src.get_table("Wave") is not None:
            rb[4] = _relocate_table_slice("Wave", rb[4], "jump_last")

        if deduplicate:
            match_i = next(
                (
                    i
                    for i, existing in enumerate(dst.instruments)
                    if i in used_dst_insts and existing.raw_bytes == ic.raw_bytes
                ),
                None,
            )
            if match_i is not None:
                remap[old_i] = match_i
                continue
        if not free_insts:
            raise ValueError(f"SF2 instrument limit ({len(dst.instruments)}) exceeded during concatenation.")
        new_i = free_insts.pop(0)
        dst.instruments[new_i] = ic
        used_dst_insts.add(new_i)
        remap[old_i] = new_i

    # Sync merged instrument rows & table texts into dst.table_list and dst.auxiliary.table_texts
    dst_inst_tbl = dst._get_instrument_table()
    if dst_inst_tbl is not None:
        n_cols = dst_inst_tbl.definition.column_count
        for idx_i, inst_obj in enumerate(dst.instruments):
            if idx_i < len(dst_inst_tbl.rows):
                r_padded = inst_obj.raw_bytes[:n_cols] + [0] * max(0, n_cols - len(inst_obj.raw_bytes))
                dst_inst_tbl.rows[idx_i] = list(r_padded)
                inst_obj.raw_bytes = dst_inst_tbl.rows[idx_i]
            if inst_obj.name or idx_i < len(dst_inst_tbl.row_texts):
                dst_inst_tbl.set_text(idx_i, inst_obj.name)
        dst._orig_inst_rows = [r[:] for r in dst_inst_tbl.rows]
        dst._orig_inst_names = [inst.name for inst in dst.instruments]
    for tbl_obj in dst.table_list:
        if tbl_obj.row_texts:
            tid_t = tbl_obj.definition.table_id
            if tid_t in dst.auxiliary.table_texts and dst.auxiliary.table_texts[tid_t]:
                dst.auxiliary.table_texts[tid_t][0] = list(tbl_obj.row_texts)
            else:
                dst.auxiliary.table_texts[tid_t] = [list(tbl_obj.row_texts)]

    def _rewrite_sf2_fx(fx: Effect) -> Effect:
        if fx.code.upper() == "C" and fx.param is not None and fx.param in cmd_remap:
            return Effect("C", cmd_remap[fx.param])
        return fx

    rewriter = _rewrite_sf2_fx if cmd_remap else None
    return _MergeContext(inst_remap=remap, effect_rewriter=rewriter)


def _merge_arkos_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.arkos.effects import arkos_effect, decode_arkos_effect
    from .formats.arkos.song import ArkosSong

    assert isinstance(dst, ArkosSong) and isinstance(src, ArkosSong)
    remap: dict[int, int] = {}
    for old_i in used_src:
        if old_i <= 0 or old_i >= len(src.instruments):
            continue
        ic = _copy.deepcopy(src.instruments[old_i])
        if deduplicate:
            match = _find_identical_instrument(dst.instruments, ic, skip_slots={0})
            if match is not None:
                remap[old_i] = match
                continue
        if len(dst.instruments) >= 256:
            raise ValueError("Arkos instrument limit (255 playable slots) exceeded during concatenation.")
        new_i = len(dst.instruments)
        dst.instruments.append(ic)
        remap[old_i] = new_i

    # Merge 1-based arpeggios and pitch_tables (index 0 is always reserved Empty in ArkosSong lists!).
    from .formats.arkos.instruments import ArkosArpeggio, ArkosPitchTable

    src_arps = src.arpeggios[1:] if len(src.arpeggios) > 1 else []
    arp_offset = 0
    if src_arps:
        if not dst.arpeggios:
            dst.arpeggios.append(ArkosArpeggio.empty())
        arp_offset = len(dst.arpeggios) - 1
        if len(dst.arpeggios) + len(src_arps) > 256:
            raise ValueError("Arkos arpeggio table limit (255 playable slots) exceeded during concatenation.")
        dst.arpeggios.extend(_copy.deepcopy(a) for a in src_arps)

    src_pitches = src.pitch_tables[1:] if len(src.pitch_tables) > 1 else []
    pitch_offset = 0
    if src_pitches:
        if not dst.pitch_tables:
            dst.pitch_tables.append(ArkosPitchTable.empty())
        pitch_offset = len(dst.pitch_tables) - 1
        if len(dst.pitch_tables) + len(src_pitches) > 256:
            raise ValueError("Arkos pitch table limit (255 playable slots) exceeded during concatenation.")
        dst.pitch_tables.extend(_copy.deepcopy(p) for p in src_pitches)

    has_arp = bool(src_arps) and arp_offset > 0
    has_pitch = bool(src_pitches) and pitch_offset > 0

    def _rewrite_arkos_fx(fx: Effect) -> Effect:
        if not fx.code:
            return fx
        letter = fx.code[0].upper()
        if has_arp and letter == "A":
            _name, val = decode_arkos_effect(fx)
            if val > 0 and val + arp_offset <= 0xFF:
                return arkos_effect("arpeggioTable", val + arp_offset)
        elif has_pitch and letter == "P":
            _name, val = decode_arkos_effect(fx)
            if val > 0 and val + pitch_offset <= 0xFF:
                return arkos_effect("pitchTable", val + pitch_offset)
        return fx

    rewriter = _rewrite_arkos_fx if (has_arp or has_pitch) else None
    return _MergeContext(inst_remap=remap, effect_rewriter=rewriter)


def _merge_goattracker_assets(
    dst: Song,
    src: Song,
    used_src: list[int],
    *,
    deduplicate: bool,
) -> _MergeContext:
    from .formats.goattracker.instruments import MAX_GT_INSTRUMENTS, GoatInstrument
    from .formats.goattracker.song import GoatTrackerSong

    assert isinstance(dst, GoatTrackerSong) and isinstance(src, GoatTrackerSong)

    # 1. Merge pulse, filter, and speed tables FIRST so their offsets are known when merging and
    #    slice-deduplicating wave_table (which can contain embedded 0xF1..0xFE commands referencing them!).
    #    Note: speed_table entries are raw 16-bit values (NO $FF jump semantics!).
    offsets: dict[str, int] = {}
    for attr in ("pulse_table", "filter_table", "speed_table"):
        dst_tbl = getattr(dst, attr)
        src_tbl = getattr(src, attr)
        if not src_tbl:
            offsets[attr] = 0
            continue
        has_jumps = attr != "speed_table"
        reused_off: int | None = None
        if deduplicate and len(src_tbl) <= len(dst_tbl):
            for start in range(len(dst_tbl) - len(src_tbl) + 1):
                matched_slice = True
                for j, entry in enumerate(src_tbl):
                    de = dst_tbl[start + j]
                    if has_jumps and entry.is_jump and entry.right > 0:
                        if not (de.left == entry.left and de.right == entry.right + start):
                            matched_slice = False
                            break
                    elif de != entry:
                        matched_slice = False
                        break
                if matched_slice:
                    reused_off = start
                    break
        if reused_off is not None:
            offsets[attr] = reused_off
            continue
        off = len(dst_tbl)
        offsets[attr] = off
        if off + len(src_tbl) > 255:
            raise ValueError(
                f"GoatTracker {attr} limit (255) exceeded during concatenation ({off} + {len(src_tbl)})."
            )
        for entry in src_tbl:
            ec = entry.copy()
            if has_jumps and ec.is_jump and ec.right > 0:
                if ec.right + off > 255:
                    raise ValueError(f"GoatTracker {attr} jump target overflow ({ec.right} + {off} > 255).")
                ec.right += off
            dst_tbl.append(ec)

    p_off = offsets["pulse_table"]
    f_off = offsets["filter_table"]
    s_off = offsets["speed_table"]

    # Now merge wave_table, accounting for both $FF jumps and embedded 0xF1..0xFE table commands!
    def _relocated_wave_pair(entry: Any, w_shift: int) -> tuple[int, int]:
        left = entry.left
        right = entry.right
        if right > 0:
            if entry.is_jump or left == 0xF8:
                return left, right + w_shift
            if left == 0xF9:
                return left, right + p_off
            if left == 0xFA:
                return left, right + f_off
            if left in (0xF1, 0xF2, 0xF3, 0xF4, 0xFE):
                return left, right + s_off
        return left, right

    dst_wt = dst.wave_table
    src_wt = src.wave_table
    if not src_wt:
        offsets["wave_table"] = 0
    else:
        reused_w: int | None = None
        if deduplicate and len(src_wt) <= len(dst_wt):
            for start in range(len(dst_wt) - len(src_wt) + 1):
                matched_slice = True
                for j, entry in enumerate(src_wt):
                    de = dst_wt[start + j]
                    exp_l, exp_r = _relocated_wave_pair(entry, start)
                    if not (de.left == exp_l and de.right == exp_r):
                        matched_slice = False
                        break
                if matched_slice:
                    reused_w = start
                    break
        if reused_w is not None:
            offsets["wave_table"] = reused_w
        else:
            off_w = len(dst_wt)
            offsets["wave_table"] = off_w
            if off_w + len(src_wt) > 255:
                raise ValueError(
                    f"GoatTracker wave_table limit (255) exceeded during concatenation ({off_w} + {len(src_wt)})."
                )
            for entry in src_wt:
                ec = entry.copy()
                _, new_r = _relocated_wave_pair(ec, off_w)
                if new_r > 255:
                    raise ValueError(
                        f"GoatTracker wave_table command/jump target overflow ({ec.right} -> {new_r} > 255)."
                    )
                ec.right = new_r
                dst_wt.append(ec)

    w_off = offsets["wave_table"]

    # 2. Reuse unreferenced blank slots in 0..61 (keeping slot 62 reserved for initial-tempo override if present!).
    limit = MAX_GT_INSTRUMENTS - 1  # 62 regular slots (0..61); slot 62 is tempo override
    used_dst = set(dst.get_used_instruments(scope="order", order="sorted"))
    blank_gt = GoatInstrument()
    free_slots = [
        i
        for i in range(min(len(dst.instruments), limit))
        if i not in used_dst and dst.instruments[i] == blank_gt
    ]

    remap: dict[int, int] = {}
    for old_i in used_src:
        if old_i < 0 or old_i >= len(src.instruments):
            continue
        ic = src.instruments[old_i].copy()
        if ic.wave_ptr > 0 and w_off:
            ic.wave_ptr += w_off
        if ic.pulse_ptr > 0 and p_off:
            ic.pulse_ptr += p_off
        if ic.filter_ptr > 0 and f_off:
            ic.filter_ptr += f_off
        if ic.speed_ptr > 0 and s_off:
            ic.speed_ptr += s_off

        if deduplicate:
            match = _find_identical_instrument(dst.instruments[:limit], ic)
            if match is not None:
                remap[old_i] = match
                continue

        if free_slots:
            slot = free_slots.pop(0)
            dst.instruments[slot] = ic
            remap[old_i] = slot
        else:
            if len(dst.instruments) >= limit:
                raise ValueError(f"GoatTracker instrument limit ({limit}) exceeded during concatenation.")
            slot = len(dst.instruments)
            dst.instruments.append(ic)
            remap[old_i] = slot

    has_any_off = bool(w_off or p_off or f_off or s_off)

    def _rewrite_gt_fx(fx: Effect) -> Effect:
        code = fx.code.upper()
        p = fx.param
        if p is None or p == 0:
            return fx
        if code in ("1", "2", "3", "4", "E") and s_off:
            if p + s_off <= 0xFF:
                return Effect(fx.code, p + s_off)
        elif code == "8" and w_off:
            if p + w_off <= 0xFF:
                return Effect(fx.code, p + w_off)
        elif code == "9" and p_off:
            if p + p_off <= 0xFF:
                return Effect(fx.code, p + p_off)
        elif code == "A" and f_off:
            if p + f_off <= 0xFF:
                return Effect(fx.code, p + f_off)
        return fx

    return _MergeContext(inst_remap=remap, effect_rewriter=_rewrite_gt_fx if has_any_off else None)


# ---------------------------------------------------------------------------
# Track cloning, jump neutralization & tempo/speed initialization
# ---------------------------------------------------------------------------


def _remap_track_copy(
    src_track: Track,
    ctx: _MergeContext,
    *,
    uge_channel: int | None = None,
) -> Track:
    if not ctx.inst_remap and ctx.effect_rewriter is None:
        return src_track.copy()
    new_cells: dict[int, Cell] = {}
    uge_bank_offset = 0
    if uge_channel is not None:
        uge_bank_offset = (0 if uge_channel < 2 else (1 if uge_channel == 2 else 2)) * 15
    rw = ctx.effect_rewriter
    for r, cell in src_track.iter_nonempty():
        c = cell.copy()
        if c.instrument is not None and ctx.inst_remap:
            lookup = (uge_bank_offset + c.instrument) if uge_channel is not None else c.instrument
            if lookup in ctx.inst_remap:
                c.instrument = ctx.inst_remap[lookup]
        if rw is not None and c.effects:
            c.effects = tuple(None if fx is None else rw(fx) for fx in c.effects)
        new_cells[r] = c
    return Track._from_cells(src_track.n_rows, new_cells, name=src_track.name)


def _clone_whole_pattern(
    song: Song,
    sub: Subsong,
    old_p: int,
    used_pats: set[int],
) -> int | None:
    """Clone all channel tracks and format side-tables of whole pattern ``old_p`` into a fresh ID."""
    new_p = _alloc_free_tid(sub.tracks[0], sub.orders._max_track_idx, used_pats)
    if new_p is None:
        return None
    for ch in range(sub.n_channels):
        src_tr = sub.tracks[ch].get(old_p)
        sub.tracks[ch][new_p] = src_tr.copy() if src_tr is not None else Track(sub.n_rows)
    _copy_whole_pattern_side_tables(song, song, old_p, new_p)
    used_pats.add(new_p)
    return new_p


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
    fmt = song.FORMAT_NAME
    jump_code = _ORDER_JUMP_CODE.get(fmt)
    halt_code = _HALT_CODE.get(fmt)
    if jump_code is None and halt_code is None:
        return
    order_jumps: dict[int, int] = getattr(song, "order_jumps", {}) or {}
    is_whole = fmt in ("vt2", "rad", "a2m")
    is_shared = sub.shared_track_pool

    # Track reuse map across the ENTIRE order table so shared patterns/tracks are ALWAYS cloned before editing
    # (preventing double-offsetting B01 -> B03 -> B05 on repeated whole patterns!).
    track_orders: dict[tuple[int, int], set[int]] = {}
    for o in range(sub.n_orders):
        if o in order_jumps:
            continue
        if is_whole:
            track_orders.setdefault((-2, sub.orders.get(o, 0)), set()).add(o)
        else:
            for ch in range(sub.n_channels):
                tid = sub.orders.get(o, ch)
                key = (-1 if is_shared else ch, tid)
                track_orders.setdefault(key, set()).add(o)

    used_tids_whole = _collect_used_order_tids(sub, 0, skip_orders=set(order_jumps)) if is_whole else set()
    used_tids_shared = _collect_used_order_tids(sub, None) if is_shared else set()
    used_tids_ch = [_collect_used_order_tids(sub, ch) for ch in range(sub.n_channels)] if (not is_whole and not is_shared) else []

    def _make_jump(target_order: int) -> Effect | None:
        if jump_code is None:
            return None
        if fmt == "uge":
            return Effect("B", target_order + 1)
        return Effect(jump_code, target_order)

    for o in range(section_start, section_end):
        if o in order_jumps:
            continue
        is_last_order = o == section_end - 1

        # Whole-pattern formats: check if ANY channel in this order's pattern needs jump edits;
        # if so and the pattern is shared across multiple orders, clone the ENTIRE whole pattern first!
        if is_whole:
            pat = sub.orders.get(o, 0)
            pat_refs = track_orders.get((-2, pat), {o})
            pat_needs_edit = False
            for ch in range(sub.n_channels):
                tr_chk = sub.tracks[ch].get(pat)
                if tr_chk is None:
                    continue
                for _r, cell in tr_chk.iter_nonempty():
                    for fx in _nonnull_effects(cell.effects):
                        c_u = fx.code.upper()
                        if (jump_code is not None and c_u == jump_code) or (
                            not is_final and halt_code is not None and c_u == halt_code
                        ):
                            pat_needs_edit = True
                            break
                    if pat_needs_edit:
                        break
                if pat_needs_edit:
                    break
            if pat_needs_edit and len(pat_refs) > 1:
                cloned_p = _clone_whole_pattern(song, sub, pat, used_tids_whole)
                if cloned_p is not None:
                    for ch_c in range(sub.n_channels):
                        sub.orders.set(o, ch_c, cloned_p)
                    pat_refs.discard(o)
                    track_orders[(-2, cloned_p)] = {o}

        for ch in range(sub.n_channels):
            tid = sub.orders.get(o, ch)
            bank = sub.tracks[0] if is_shared else sub.tracks[ch]
            tr = bank.get(tid)
            if tr is None:
                continue

            edits: dict[int, Cell] = {}
            for r, cell in tr.iter_nonempty():
                changed = False
                new_fx: list[Effect | None] = []
                for fx_item in _norm_cell_effects(cell.effects):
                    if fx_item is None:
                        new_fx.append(None)
                        continue
                    code = fx_item.code.upper()
                    if jump_code is not None and code == jump_code and fx_item.param is not None:
                        if fmt == "uge" and fx_item.param == 0:
                            new_fx.append(fx_item)
                            continue
                        orig_target = (fx_item.param - 1) if fmt == "uge" else fx_item.param
                        shifted = orig_target + order_offset
                        if not is_final and next_section_start is not None:
                            if shifted <= o or shifted >= section_end:
                                if is_last_order and r == tr.n_rows - 1:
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
                        new_fx.append(fx_item)
                        continue

                    if not is_final and halt_code is not None and code == halt_code and next_section_start is not None:
                        if fmt == "lsdj" and fx_item.param != 0xFF:
                            new_fx.append(fx_item)
                            continue
                        if fmt == "ftm" and (r > 0 or o > section_start):
                            # FTM Cxx halts BEFORE executing row r's ticks; remove Cxx from row r and
                            # schedule B<next_section_start> on row r - 1 (or prev order's last row when r == 0)!
                            changed = True
                            continue
                        if is_last_order and r == tr.n_rows - 1:
                            changed = True
                            continue
                        jmp = _make_jump(next_section_start)
                        if jmp is not None:
                            new_fx.append(jmp)
                        changed = True
                        continue

                    new_fx.append(fx_item)

                if changed:
                    upd = cell.copy()
                    upd.effects = tuple(new_fx)
                    edits[r] = upd

            # For FTM intermediate Cxx halts:
            # - r > 0: place B<next_section_start> on (o, r - 1)
            # - r == 0 and o > section_start: place B<next_section_start> on Order (o - 1)'s exit row
            if not is_final and fmt == "ftm" and next_section_start is not None:
                for r, cell in tr.iter_nonempty():
                    if not any(fx.code.upper() == "C" for fx in _nonnull_effects(cell.effects)):
                        continue
                    jmp = _make_jump(next_section_start)
                    if jmp is None:
                        continue
                    if r > 0:
                        if not _row_already_has_family(song, sub, o, r - 1, jmp):
                            prev_cell = edits.get(r - 1, tr.peek_cell(r - 1))
                            ok_prev, prev_fx = _cell_has_free_effect_slot(song, sub, ch, prev_cell, jmp)
                            if ok_prev:
                                upd_prev = prev_cell.copy()
                                upd_prev.effects = prev_fx
                                edits[r - 1] = upd_prev
                            else:
                                # Fallback: place Bxx on another channel at (o, r - 1)
                                for ch_alt in range(sub.n_channels):
                                    if ch_alt == ch:
                                        continue
                                    tid_alt = sub.orders.get(o, ch_alt)
                                    tr_alt = sub.tracks[ch_alt].get(tid_alt)
                                    if tr_alt is None or r - 1 >= tr_alt.n_rows:
                                        continue
                                    alt_cell = tr_alt.peek_cell(r - 1)
                                    ok_alt, alt_fx = _cell_has_free_effect_slot(song, sub, ch_alt, alt_cell, jmp)
                                    if ok_alt:
                                        alt_refs = track_orders.get((ch_alt, tid_alt), {o})
                                        if len(alt_refs) > 1:
                                            free_alt = _alloc_free_tid(
                                                sub.tracks[ch_alt], sub.orders._max_track_idx, used_tids_ch[ch_alt]
                                            )
                                            if free_alt is not None:
                                                tr_alt = tr_alt.copy()
                                                sub.tracks[ch_alt][free_alt] = tr_alt
                                                used_tids_ch[ch_alt].add(free_alt)
                                                sub.orders.set(o, ch_alt, free_alt)
                                                alt_refs.discard(o)
                                                track_orders[(ch_alt, free_alt)] = {o}
                                        upd_alt = alt_cell.copy()
                                        upd_alt.effects = alt_fx
                                        tr_alt.set_cell(r - 1, upd_alt)
                                        break
                    elif o > section_start:
                        prev_o = o - 1
                        # Find earliest Dxx break on prev_o (if any), else last row of prev_o.
                        exit_r = sub.n_rows - 1
                        for ch_p in range(sub.n_channels):
                            tr_p = sub.tracks[ch_p].get(sub.orders.get(prev_o, ch_p))
                            if tr_p is None:
                                continue
                            for r_p, c_p in tr_p.iter_nonempty():
                                if r_p < exit_r and any(fx.code.upper() == "D" for fx in _nonnull_effects(c_p.effects)):
                                    exit_r = r_p
                        if exit_r >= 0 and not _row_already_has_family(song, sub, prev_o, exit_r, jmp):
                            for ch_p in range(sub.n_channels):
                                tid_p = sub.orders.get(prev_o, ch_p)
                                tr_p = sub.tracks[ch_p].get(tid_p)
                                if tr_p is None or exit_r >= tr_p.n_rows:
                                    continue
                                cell_p = tr_p.peek_cell(exit_r)
                                ok_p, fx_p = _cell_has_free_effect_slot(song, sub, ch_p, cell_p, jmp)
                                if ok_p:
                                    p_refs = track_orders.get((ch_p, tid_p), {prev_o})
                                    if len(p_refs) > 1:
                                        free_p = _alloc_free_tid(
                                            sub.tracks[ch_p], sub.orders._max_track_idx, used_tids_ch[ch_p]
                                        )
                                        if free_p is not None:
                                            tr_p = tr_p.copy()
                                            sub.tracks[ch_p][free_p] = tr_p
                                            used_tids_ch[ch_p].add(free_p)
                                            sub.orders.set(prev_o, ch_p, free_p)
                                            p_refs.discard(prev_o)
                                            track_orders[(ch_p, free_p)] = {prev_o}
                                    upd_p = cell_p.copy()
                                    upd_p.effects = fx_p
                                    tr_p.set_cell(exit_r, upd_p)
                                    break

            if not edits:
                continue

            if not is_whole:
                key = (-1 if is_shared else ch, tid)
                refs = track_orders.get(key, {o})
                if len(refs) > 1:
                    used_set = used_tids_shared if is_shared else used_tids_ch[ch]
                    free_tid = _alloc_free_tid(bank, sub.orders._max_track_idx, used_set)
                    if free_tid is not None:
                        cloned = tr.copy()
                        bank[free_tid] = cloned
                        used_set.add(free_tid)
                        sub.orders.set(o, ch, free_tid)
                        refs.discard(o)
                        track_orders[(-1 if is_shared else ch, free_tid)] = {o}
                        tr = cloned
            for r, upd_cell in edits.items():
                if upd_cell.is_empty():
                    tr.set_cell(r, Cell())
                else:
                    tr.set_cell(r, upd_cell)


def _row_already_has_family(song: Song, sub: Subsong, order_idx: int, row: int, fx: Effect) -> bool:
    """Return True if ANY channel on ``(order_idx, row)`` already sets an effect from ``fx``'s global family."""
    for ch in range(sub.n_channels):
        tid = song._channel_order_track(sub, order_idx, ch)
        if tid is None:
            continue
        tr = sub.tracks[ch].get(tid)
        if tr is None or row >= tr.n_rows:
            continue
        c = tr._peek_fast(row)
        if c is None or not c.effects:
            continue
        for existing in _nonnull_effects(c.effects):
            if _effects_same_global_family(song, existing, fx):
                return True
    return False


def _furnace_section_uses_speed_fx(song: Song, sub_idx: int) -> bool:
    """Return True if any reachable/order track in ``song.subsongs[sub_idx]`` contains ``0Fxx`` or ``09xx``."""
    sub = song.subsongs[sub_idx]
    for o in range(sub.n_orders):
        for ch in range(sub.n_channels):
            tr = sub.tracks[ch].get(sub.orders.get(o, ch))
            if tr is None:
                continue
            for _r, cell in tr.iter_nonempty():
                for fx in _nonnull_effects(cell.effects):
                    if fx.code.upper() in ("0F", "09") and fx.param is not None and fx.param >= 1:
                        return True
    return False


def _furnace_section_uses_0f(song: Song, sub_idx: int) -> bool:
    """Return True if any order track in ``song.subsongs[sub_idx]`` contains ``0Fxx`` (xx >= 1)."""
    sub = song.subsongs[sub_idx]
    for o in range(sub.n_orders):
        for ch in range(sub.n_channels):
            tr = sub.tracks[ch].get(sub.orders.get(o, ch))
            if tr is None:
                continue
            for _r, cell in tr.iter_nonempty():
                for fx in _nonnull_effects(cell.effects):
                    if fx.code.upper() == "0F" and fx.param is not None and fx.param >= 1:
                        return True
    return False


def _simulate_furnace_end_speed_count(song: Song, sub_idx: int) -> int:
    """Return the active Furnace speed-slot count (1, 2, ...) at the end of 1 loop of ``song``."""
    from .formats.furnace.song import FurnaceSong

    sub = song.subsongs[sub_idx]
    sc = max(1, len(sub.speeds))
    if not isinstance(song, FurnaceSong) or not song.grooves:
        return sc
    grooves = song.grooves
    try:
        for pr in song.iter_playback_rows(subsong=sub_idx):
            fxs = song._collect_row_effects(sub, pr.order_idx, pr.row, skip_codes=frozenset({".."}))
            for fx in fxs:
                if fx.code.upper() == "09" and fx.param is not None and 0 <= fx.param < len(grooves):
                    sc = max(1, len(grooves[fx.param]))
    except Exception:
        pass
    return sc


def _simulate_section_end_state(song: Song, sub_idx: int) -> tuple[int, int, float, int, int]:
    """Return ``(end_speed1, end_speed2, end_tick_hz, end_vtn, end_vtd)`` at the end of 1 loop.

    On Furnace, ``end_tick_hz`` is the base clock rate (modified only by ``F0xx``/``C0xx..C3xx``)
    while ``end_vtn`` / ``end_vtd`` track mid-song ``FDxx`` / ``FExx`` virtual tempo mutations.
    """
    sub = song.subsongs[sub_idx]
    spd1 = sub.speeds[0] if sub.speeds else 6
    spd2 = sub.speeds[1] if len(sub.speeds) > 1 else spd1
    end_hz = sub.tick_hz
    vtn = getattr(sub, "virtual_tempo_num", 150)
    vtd = getattr(sub, "virtual_tempo_den", 150)
    is_fur = song.FORMAT_NAME == "fur"

    # Track last 2 row ticks to capture 2-speed / groove end state accurately.
    prev_ticks: list[int] = []
    try:
        last_row = None
        for pr in song.iter_playback_rows(subsong=sub_idx):
            last_row = pr
            prev_ticks.append(pr.ticks)
            if len(prev_ticks) > 2:
                prev_ticks.pop(0)
            if is_fur:
                fxs = song._collect_row_effects(sub, pr.order_idx, pr.row, skip_codes=frozenset({".."}))
                for fx in fxs:
                    c = fx.code.upper()
                    val = 0 if fx.param is None else fx.param
                    if c == "FD" and val >= 1:
                        vtn = val
                    elif c == "FE" and val >= 1:
                        vtd = val
                    elif c == "F0" and val >= 1:
                        end_hz = val / 2.5
                    elif c in ("C0", "C1", "C2", "C3"):
                        hz = (int(c[1], 16) << 8) | val
                        if hz >= 1:
                            end_hz = float(hz)
        if last_row is not None:
            if not is_fur:
                end_hz = last_row.tick_hz
            spd1 = last_row.ticks
            spd2 = prev_ticks[0] if len(prev_ticks) == 2 else spd1
    except Exception:
        pass
    return spd1, spd2, end_hz, vtn, vtd


def _simulate_section_groove_end_state(song: Song, sub_idx: int) -> tuple[bool, int | None, int]:
    """Return ``(in_groove, groove_idx, next_step_pos)`` at the end of 1 loop for FTM (0CC/Dn) or BTM."""
    fmt = song.FORMAT_NAME
    sub = song.subsongs[sub_idx]
    if fmt == "ftm":
        from .formats.famitracker.blocks import FTMSubsong
        from .formats.famitracker.song import FTMSong

        if not isinstance(song, FTMSong):
            return False, None, 0
        grooves = song.grooves
        split_pt = song.speed_split_point
        in_g = False
        g_idx: int | None = None
        if isinstance(sub, FTMSubsong) and sub.use_groove and (sub.speed in grooves) and bool(grooves[sub.speed]):
            in_g = True
            g_idx = sub.speed
        g_pos = 0
        try:
            for pr in song.iter_playback_rows(subsong=sub_idx):
                for fx in song._collect_row_effects(sub, pr.order_idx, pr.row):
                    c = fx.code.upper()
                    val = 0 if fx.param is None else fx.param
                    if c == "O" and val in grooves and grooves[val]:
                        in_g = True
                        g_idx = val
                        g_pos = 0
                    elif c == "F" and 1 <= val < split_pt:
                        in_g = False
                        g_idx = None
                        g_pos = 0
                if in_g and g_idx is not None and grooves.get(g_idx):
                    g_pos = (g_pos + 1) % len(grooves[g_idx])
        except Exception:
            pass
        return in_g, g_idx, g_pos

    if fmt == "btm":
        from .formats.bambootracker.instruments import BTMSubsong
        from .formats.bambootracker.song import BambooTrackerSong

        if not isinstance(song, BambooTrackerSong):
            return False, None, 0
        btm_grooves = song.grooves
        in_g = False
        g_idx = None
        if (
            isinstance(sub, BTMSubsong)
            and (not sub.use_tempo)
            and (0 <= sub.groove_idx < len(btm_grooves))
            and bool(btm_grooves[sub.groove_idx])
        ):
            in_g = True
            g_idx = sub.groove_idx
        g_pos = 0
        try:
            for pr in song.iter_playback_rows(subsong=sub_idx):
                for fx in song._collect_row_effects(sub, pr.order_idx, pr.row):
                    c = fx.code.upper()
                    val = 0 if fx.param is None else fx.param
                    if c == "0O" and 0 <= val < len(btm_grooves) and btm_grooves[val]:
                        in_g = True
                        g_idx = val
                        g_pos = 0
                    elif c == "0F" and val >= 1:
                        in_g = False
                        g_idx = None
                        g_pos = 0
                if in_g and g_idx is not None and 0 <= g_idx < len(btm_grooves) and btm_grooves[g_idx]:
                    g_pos = (g_pos + 1) % len(btm_grooves[g_idx])
        except Exception:
            pass
        return in_g, g_idx, g_pos

    return False, None, 0


def _scale_furnace_vtempo(vtn: int, vtd: int) -> tuple[int, int]:
    """Scale Furnace ``virtual_tempo_num/den`` into ``1..255`` preserving exact ratio and high Bresenham precision."""
    n = max(1, vtn)
    d = max(1, vtd)
    if n <= 0xFF and d <= 0xFF:
        return n, d
    g = math.gcd(n, d)
    rn = n // g
    rd = d // g
    if rn > 0xFF or rd > 0xFF:
        raise ValueError(
            f"Cannot represent Furnace virtual tempo {vtn}/{vtd} via FDxx/FExx (range 1..255) during concatenation."
        )
    scale = 0xFF // max(rn, rd)
    return rn * scale, rd * scale


def _inject_section_tempo_init(
    out: Song,
    out_sub: Subsong,
    section_start: int,
    prev_song: Song,
    prev_sub_idx: int,
    cur_song: Song,
    cur_sub_idx: int,
    *,
    prev_speed_count_override: int | None = None,
    prev_groove_remap: dict[int, int] | None = None,
    cur_groove_remap: dict[int, int] | None = None,
) -> int:
    fmt = out.FORMAT_NAME
    cur_sub = cur_song.subsongs[cur_sub_idx]
    prev_spd1, prev_spd2, prev_end_hz, prev_vtn, prev_vtd = _simulate_section_end_state(prev_song, prev_sub_idx)

    cur_speeds = list(cur_sub.speeds) if cur_sub.speeds else [6]
    cur_spd1 = cur_speeds[0]
    cur_spd2 = cur_speeds[1] if len(cur_speeds) > 1 else cur_spd1
    cur_init_hz = cur_sub.tick_hz

    effects_to_inject: list[Effect] = []
    entry_speed_count = prev_speed_count_override if prev_speed_count_override is not None else len(cur_speeds)

    if fmt == "fur":
        from .formats.furnace.blocks import FurnaceSubsong
        from .formats.furnace.song import FurnaceSong

        assert isinstance(out, FurnaceSong)
        is_uniform_speed = len(set(cur_speeds)) == 1
        prev_speed_count = (
            prev_speed_count_override
            if prev_speed_count_override is not None
            else _simulate_furnace_end_speed_count(prev_song, prev_sub_idx)
        )
        entry_speed_count = prev_speed_count
        cur_speed_count = len(cur_speeds)
        # In Furnace, 0Fxx semantics depend on speed_count (1-slot: sets all rows; 2-slot: sets odd rows only!).
        # When cur_song uses 0Fxx/09xx and its speed_count differs from prev_speed_count, we MUST switch speed_count
        # via a groove of exact length cur_speed_count (even if cur_speeds is uniform like [6, 6] vs [6])!
        needs_slot_count_switch = (
            cur_speed_count != prev_speed_count and _furnace_section_uses_speed_fx(cur_song, cur_sub_idx)
        )
        if not is_uniform_speed or needs_slot_count_switch:
            if not out.grooves and cur_speed_count == 2 and len(out_sub.speeds) == 2 and prev_speed_count == 2:
                # Stay in legacy 2-speed mode without flipping out.grooves to non-empty!
                if 1 <= cur_speeds[0] <= 0xFF:
                    effects_to_inject.append(Effect("09", cur_speeds[0]))
                if 1 <= cur_speeds[1] <= 0xFF:
                    effects_to_inject.append(Effect("0F", cur_speeds[1]))
                entry_speed_count = 2
            elif not _row_already_has_family(out, out_sub, section_start, 0, Effect("09", 0)):
                # Only mutate out.grooves AFTER confirming row 0 does not already set 09xx,
                # and upgrade any prior legacy 09xx speed1 commands across the whole song before enabling groove mode!
                if not out.grooves:
                    _furnace_upgrade_legacy_09_to_grooves(out, out_sub)
                existing_g = next((i for i, g in enumerate(out.grooves) if g == cur_speeds), None)
                if existing_g is None and len(out.grooves) < 256:
                    existing_g = len(out.grooves)
                    out.grooves.append(list(cur_speeds))
                if existing_g is not None:
                    effects_to_inject.append(Effect("09", existing_g))
                    entry_speed_count = len(out.grooves[existing_g])
        elif cur_spd1 != prev_spd1 or prev_spd1 != prev_spd2:
            # Uniform speed (e.g. [6], [6, 6], [8, 8]) with matching slot count or no 0Fxx in cur_song!
            if not out.grooves:
                if len(out_sub.speeds) == 2:
                    if 1 <= cur_spd1 <= 0xFF:
                        effects_to_inject.append(Effect("09", cur_spd1))
                        effects_to_inject.append(Effect("0F", cur_spd1))
                    entry_speed_count = 2
                elif len(out_sub.speeds) == 1:
                    if 1 <= cur_spd1 <= 0xFF:
                        effects_to_inject.append(Effect("0F", cur_spd1))
                    entry_speed_count = 1
                elif not _row_already_has_family(out, out_sub, section_start, 0, Effect("09", 0)):
                    _furnace_upgrade_legacy_09_to_grooves(out, out_sub)
                    existing_g = next((i for i, g in enumerate(out.grooves) if g == [cur_spd1]), None)
                    if existing_g is None and len(out.grooves) < 256:
                        existing_g = len(out.grooves)
                        out.grooves.append([cur_spd1])
                    if existing_g is not None:
                        effects_to_inject.append(Effect("09", existing_g))
                        entry_speed_count = len(out.grooves[existing_g])
            elif prev_spd1 != prev_spd2 or prev_speed_count != cur_speed_count or len(out_sub.speeds) >= 2:
                if not _row_already_has_family(out, out_sub, section_start, 0, Effect("09", 0)):
                    target_g = list(cur_speeds) if cur_speed_count != prev_speed_count else [cur_spd1]
                    existing_g = next((i for i, g in enumerate(out.grooves) if g == target_g), None)
                    if existing_g is None and len(out.grooves) < 256:
                        existing_g = len(out.grooves)
                        out.grooves.append(target_g)
                    if existing_g is not None:
                        effects_to_inject.append(Effect("09", existing_g))
                        entry_speed_count = len(out.grooves[existing_g])
            elif 1 <= cur_spd1 <= 0xFF:
                effects_to_inject.append(Effect("0F", cur_spd1))

        if isinstance(cur_sub, FurnaceSubsong):
            tgt_vtn = max(1, cur_sub.virtual_tempo_num)
            tgt_vtd = max(1, cur_sub.virtual_tempo_den)
            if tgt_vtn * max(1, prev_vtd) != max(1, prev_vtn) * tgt_vtd:
                was_scaled = tgt_vtn > 0xFF or tgt_vtd > 0xFF or prev_vtn > 0xFF or prev_vtd > 0xFF
                tgt_vtn, tgt_vtd = _scale_furnace_vtempo(tgt_vtn, tgt_vtd)
                if was_scaled or tgt_vtn != prev_vtn:
                    effects_to_inject.append(Effect("FD", tgt_vtn))
                if was_scaled or tgt_vtd != prev_vtd:
                    effects_to_inject.append(Effect("FE", tgt_vtd))

        if abs(cur_init_hz - prev_end_hz) > 0.05:
            bpm = round(cur_init_hz * 2.5)
            if 1 <= bpm <= 0xFF and abs((bpm / 2.5) - cur_init_hz) <= 0.05:
                effects_to_inject.append(Effect("F0", bpm))
            else:
                hz_int = round(cur_init_hz)
                if 1 <= hz_int <= 0x3FF:
                    hi = (hz_int >> 8) & 0x03
                    lo = hz_int & 0xFF
                    effects_to_inject.append(Effect(f"C{hi}", lo))
                elif 1 <= bpm <= 0xFF:
                    effects_to_inject.append(Effect("F0", bpm))
                else:
                    raise ValueError(
                        f"Cannot represent Furnace tick rate {cur_init_hz:.2f} Hz via "
                        "F0xx/C0xx..C3xx during concatenation."
                    )
    elif fmt == "dmf":
        # Always sync BOTH speed1 (0Fxx) and speed2 (09xx) when either differs from prev!
        if cur_spd1 != prev_spd1 and 1 <= cur_spd1 <= 0xFF:
            effects_to_inject.append(Effect("0F", cur_spd1))
        if (cur_spd2 != prev_spd2 or cur_spd2 != prev_spd1) and 1 <= cur_spd2 <= 0xFF:
            effects_to_inject.append(Effect("09", cur_spd2))
    elif fmt == "ftm":
        from .formats.famitracker.blocks import FTMSubsong
        from .formats.famitracker.song import FTMSong

        assert isinstance(out, FTMSong)
        assert isinstance(cur_song, FTMSong)
        split_pt = out.speed_split_point
        prev_in_g, prev_g_raw, prev_g_pos = _simulate_section_groove_end_state(prev_song, prev_sub_idx)
        prev_g_out = (
            prev_groove_remap.get(prev_g_raw, prev_g_raw)
            if (prev_g_raw is not None and prev_groove_remap)
            else prev_g_raw
        )
        cur_in_g = (
            isinstance(cur_sub, FTMSubsong)
            and cur_sub.use_groove
            and (cur_sub.speed in cur_song.grooves)
            and bool(cur_song.grooves[cur_sub.speed])
        )
        if cur_in_g:
            assert isinstance(cur_sub, FTMSubsong)
            tgt_g = cur_groove_remap.get(cur_sub.speed, cur_sub.speed) if cur_groove_remap else cur_sub.speed
            if not (prev_in_g and prev_g_out == tgt_g and prev_g_pos == 0):
                effects_to_inject.append(Effect("O", tgt_g))
        else:
            if (prev_in_g or cur_spd1 != prev_spd1) and 1 <= cur_spd1 < split_pt:
                effects_to_inject.append(Effect("F", cur_spd1))
        if abs(cur_init_hz - prev_end_hz) > 0.05 and isinstance(cur_sub, FTMSubsong):
            if split_pt <= cur_sub.tempo <= 0xFF:
                effects_to_inject.append(Effect("F", cur_sub.tempo))
    elif fmt == "btm":
        from .formats.bambootracker.instruments import BTMSubsong
        from .formats.bambootracker.song import BambooTrackerSong

        assert isinstance(out, BambooTrackerSong)
        assert isinstance(cur_song, BambooTrackerSong)
        prev_in_g, prev_g_raw, prev_g_pos = _simulate_section_groove_end_state(prev_song, prev_sub_idx)
        prev_g_out = (
            prev_groove_remap.get(prev_g_raw, prev_g_raw)
            if (prev_g_raw is not None and prev_groove_remap)
            else prev_g_raw
        )
        cur_in_g = (
            isinstance(cur_sub, BTMSubsong)
            and (not cur_sub.use_tempo)
            and (0 <= cur_sub.groove_idx < len(cur_song.grooves))
            and bool(cur_song.grooves[cur_sub.groove_idx])
        )
        if cur_in_g:
            assert isinstance(cur_sub, BTMSubsong)
            tgt_g = cur_groove_remap.get(cur_sub.groove_idx, cur_sub.groove_idx) if cur_groove_remap else cur_sub.groove_idx
            # NEVER inject 0Fxx in BTM groove mode (both speed and BPM 0Fxx cancel groove playback!).
            if not (prev_in_g and prev_g_out == tgt_g and prev_g_pos == 0):
                effects_to_inject.append(Effect("0O", tgt_g))
        else:
            if (prev_in_g or cur_spd1 != prev_spd1) and 1 <= cur_spd1 <= 0x1F:
                effects_to_inject.append(Effect("0F", cur_spd1))
            if prev_in_g or abs(cur_init_hz - prev_end_hz) > 0.05:
                bpm = cur_sub.tempo if isinstance(cur_sub, BTMSubsong) else round(cur_init_hz * 2.5)
                if 0x20 <= bpm <= 0xFF:
                    effects_to_inject.append(Effect("0F", bpm))
    elif fmt in ("ahx", "hvl"):
        if cur_spd1 != prev_spd1 and 1 <= cur_spd1 <= 0x1F:
            effects_to_inject.append(Effect("F", cur_spd1))
    elif fmt == "vt2":
        if cur_spd1 != prev_spd1 and 1 <= cur_spd1 <= 0xFF:
            effects_to_inject.append(Effect("B0", cur_spd1))
    elif fmt == "rad":
        if cur_spd1 != prev_spd1 and 1 <= cur_spd1 <= 99:
            effects_to_inject.append(Effect("F", cur_spd1))
    elif fmt == "a2m":
        if cur_spd1 != prev_spd1 and 1 <= cur_spd1 <= 0xFF:
            effects_to_inject.append(Effect("F", cur_spd1))
        if abs(cur_init_hz - prev_end_hz) > 0.05:
            hz_int = round(cur_init_hz)
            if 1 <= hz_int <= 0xFF:
                effects_to_inject.append(Effect("E", hz_int))
    elif fmt == "uge":
        if cur_spd1 != prev_spd1 and 1 <= cur_spd1 <= 0xFF:
            effects_to_inject.append(Effect("F", cur_spd1))
    elif fmt == "goattracker":
        if cur_spd1 != prev_spd1 and 3 <= cur_spd1 <= 0x7F:
            effects_to_inject.append(Effect("F", cur_spd1))

    # Skip any injected effect whose global family is ALREADY explicitly set on row 0 of section_start!
    # (Prevents overriding Song B's own row-0 F04/F07 with Song B's header default F06!)
    effects_to_inject = [
        fx for fx in effects_to_inject if not _row_already_has_family(out, out_sub, section_start, 0, fx)
    ]
    if not effects_to_inject:
        return entry_speed_count

    is_shared = out_sub.shared_track_pool
    is_whole = fmt in ("vt2", "rad", "a2m")
    order_jumps: dict[int, int] = getattr(out, "order_jumps", {}) or {}

    # For whole-pattern formats, clone the whole pattern BEFORE injecting row-0 tempo if it's reused elsewhere!
    if is_whole:
        pat0 = out_sub.orders.get(section_start, 0)
        reused_whole = any(
            o2 != section_start and o2 not in order_jumps and out_sub.orders.get(o2, 0) == pat0
            for o2 in range(out_sub.n_orders)
        )
        if reused_whole:
            used_w = _collect_used_order_tids(out_sub, 0, skip_orders=set(order_jumps))
            cloned_p = _clone_whole_pattern(out, out_sub, pat0, used_w)
            if cloned_p is not None:
                for ch_c in range(out_sub.n_channels):
                    out_sub.orders.set(section_start, ch_c, cloned_p)

    for fx in effects_to_inject:
        for ch in range(out_sub.n_channels):
            tid = out_sub.orders.get(section_start, ch)
            bank = out_sub.tracks[0] if is_shared else out_sub.tracks[ch]
            tr = bank.get(tid)
            if tr is None or tr.n_rows == 0:
                continue
            if not is_whole:
                reused = any(
                    out_sub.orders.get(o2, ch2) == tid
                    for o2 in range(out_sub.n_orders)
                    for ch2 in (range(out_sub.n_channels) if is_shared else (ch,))
                    if not (o2 == section_start and ch2 == ch)
                )
                if reused or (fmt in ("ahx", "hvl") and tid == 0):
                    used_set = _collect_used_order_tids(out_sub, None if is_shared else ch)
                    free_tid = _alloc_free_tid(bank, out_sub.orders._max_track_idx, used_set)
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
    return entry_speed_count


# ---------------------------------------------------------------------------
# Format-specific concatenation backends
# ---------------------------------------------------------------------------


def _concat_goattracker(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
    deduplicate_instruments: bool,
) -> Song:
    from .formats.goattracker.instruments import MAX_GT_PATTERNS, GoatOrderStep
    from .formats.goattracker.song import GoatTrackerSong

    out = songs[0].copy()
    assert isinstance(out, GoatTrackerSong)
    sub0_idx = resolved_subs[0][0]
    out.order_lists = [out.order_lists[sub0_idx]]
    out.subsongs = [out.subsongs[sub0_idx]]
    out.current_subsong = 0

    pool = out._shared_pool()
    used_pids: set[int] = {
        step.pattern for ol in out.order_lists[0] for step in ol.steps
    }
    n_ch = out.n_channels
    last_step_offsets = [0] * n_ch

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, GoatTrackerSong)
        src_idx = resolved_subs[k][0]
        ctx = _merge_assets(out, src, src_idx, deduplicate_instruments=deduplicate_instruments)

        if gap_orders > 0:
            gap_pid = _alloc_free_tid(pool, MAX_GT_PATTERNS - 1, used_pids)
            if gap_pid is None:
                raise ValueError("GoatTracker pattern pool limit exceeded during concatenation.")
            pool[gap_pid] = Track(out.subsongs[0].n_rows)
            used_pids.add(gap_pid)
            for ch in range(n_ch):
                for _ in range(gap_orders):
                    out.order_lists[0][ch].steps.append(GoatOrderStep(pattern=gap_pid, repeat=1, transpose=0))

        src_pool = src._shared_pool()
        pid_remap: dict[int, int] = {}
        for ch in range(n_ch):
            last_step_offsets[ch] = len(out.order_lists[0][ch].steps)
            for step in src.order_lists[src_idx][ch].steps:
                old_p = step.pattern
                if old_p not in pid_remap:
                    new_p = _alloc_free_tid(pool, MAX_GT_PATTERNS - 1, used_pids)
                    if new_p is None:
                        raise ValueError("GoatTracker pattern pool limit (208) exceeded during concatenation.")
                    src_tr = src_pool.get(old_p)
                    pool[new_p] = (
                        _remap_track_copy(src_tr, ctx)
                        if src_tr is not None
                        else Track(out.subsongs[0].n_rows)
                    )
                    used_pids.add(new_p)
                    pid_remap[old_p] = new_p
                out.order_lists[0][ch].steps.append(
                    GoatOrderStep(
                        pattern=pid_remap[old_p],
                        repeat=step.repeat,
                        transpose=step.transpose,
                    )
                )

        if preserve_tempo:
            prev_spd, prev_spd2, _, _, _ = _simulate_section_end_state(songs[k - 1], resolved_subs[k - 1][0])
            cur_spd = src.subsongs[src_idx].speeds[0]
            if (cur_spd != prev_spd or prev_spd != prev_spd2) and 3 <= cur_spd <= 0x7F:
                # Check if row 0 of section k already sets speed on any channel.
                row0_sets_speed = False
                for ch_c in range(n_ch):
                    if last_step_offsets[ch_c] < len(out.order_lists[0][ch_c].steps):
                        st_c = out.order_lists[0][ch_c].steps[last_step_offsets[ch_c]]
                        tr_c = pool.get(st_c.pattern)
                        if tr_c is not None and tr_c.n_rows > 0:
                            c_c = tr_c._peek_fast(0)
                            if c_c is not None and any(
                                out._is_global_effect(fx) for fx in _nonnull_effects(c_c.effects)
                            ):
                                row0_sets_speed = True
                                break
                if not row0_sets_speed:
                    fx_spd = Effect("F", cur_spd)
                    for ch_try in range(n_ch):
                        if last_step_offsets[ch_try] >= len(out.order_lists[0][ch_try].steps):
                            continue
                        first_step = out.order_lists[0][ch_try].steps[last_step_offsets[ch_try]]
                        tr_probe = pool.get(first_step.pattern)
                        if tr_probe is None or tr_probe.n_rows <= 0:
                            continue
                        c_probe = tr_probe.peek_cell(0)
                        # In GT2, channels evaluate left-to-right: NEVER inject global F03..F7F to the
                        # right of a channel that sets per-channel tempo F80..FFF (it would clobber it!).
                        has_per_ch_tempo = any(
                            fx.code.upper() == "F" and fx.param is not None and fx.param >= 0x80
                            for fx in _nonnull_effects(c_probe.effects)
                        )
                        if has_per_ch_tempo:
                            break
                        ok_probe, _ = _cell_has_free_effect_slot(out, out.subsongs[0], ch_try, c_probe, fx_spd)
                        if not ok_probe:
                            continue
                        # Clone first_step.pattern if reused anywhere else in order_lists!
                        pat_id = first_step.pattern
                        ref_count = sum(
                            1 for ol in out.order_lists[0] for st in ol.steps if st.pattern == pat_id
                        )
                        if ref_count > 1 or first_step.repeat > 1:
                            clone_p = _alloc_free_tid(pool, MAX_GT_PATTERNS - 1, used_pids)
                            if clone_p is not None and pat_id in pool:
                                pool[clone_p] = pool[pat_id].copy()
                                used_pids.add(clone_p)
                                if first_step.repeat > 1:
                                    # Split repeat=R into (repeat=1 with tempo init) + (repeat=R-1 original)
                                    first_step.repeat -= 1
                                    out.order_lists[0][ch_try].steps.insert(
                                        last_step_offsets[ch_try],
                                        GoatOrderStep(pattern=clone_p, repeat=1, transpose=first_step.transpose),
                                    )
                                    first_step = out.order_lists[0][ch_try].steps[last_step_offsets[ch_try]]
                                else:
                                    first_step.pattern = clone_p
                        tr0 = pool.get(first_step.pattern)
                        if tr0 is not None and tr0.n_rows > 0:
                            c0 = tr0.peek_cell(0)
                            ok, nfx = _cell_has_free_effect_slot(out, out.subsongs[0], ch_try, c0, fx_spd)
                            if ok:
                                upd = c0.copy()
                                upd.effects = nfx
                                tr0.set_cell(0, upd)
                                break

        if k == len(songs) - 1:
            for ch in range(n_ch):
                src_ol = src.order_lists[src_idx][ch]
                out.order_lists[0][ch].loop_step = min(
                    last_step_offsets[ch] + src_ol.loop_step,
                    len(out.order_lists[0][ch].steps),
                )

    out.sync_orders_from_order_lists(subsong=0)
    return out


def _concat_sf2(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
    deduplicate_instruments: bool,
) -> Song:
    from .formats.sf2.instruments import MAX_SF2_SEQUENCE_EVENTS, SF2OrderStep
    from .formats.sf2.song import SF2Song

    out = songs[0].copy()
    assert isinstance(out, SF2Song)
    sub0_idx = resolved_subs[0][0]
    out.order_lists = [out.order_lists[sub0_idx]]
    out.subsongs = [out.subsongs[sub0_idx]]
    out.auxiliary.song_names = [out.subsongs[0].name]
    out.current_subsong = 0
    out._orig_ol_snapshots.clear()
    out._orig_seq_snapshots.clear()

    # Copy Init row sub0_idx -> row 0 if sub0_idx != 0
    init_tbl = out.get_table("Init")
    if init_tbl is not None and sub0_idx != 0 and sub0_idx < len(init_tbl.rows):
        init_tbl.rows[0] = list(init_tbl.rows[sub0_idx])

    pool = out.sequences
    max_seq_id = out.music_data.sequence_count - 1
    used_sids: set[int] = {st.sequence for ol in out.order_lists[0] for st in ol.steps}
    n_ch = out.music_data.track_count
    silent_by_rows: dict[int, int] = {}

    def _get_silent_seq(n_rows: int) -> int:
        if n_rows in silent_by_rows:
            return silent_by_rows[n_rows]
        sid = _alloc_free_tid(pool, max_seq_id, used_sids)
        if sid is None:
            raise ValueError(f"SF2 sequence pool limit ({out.music_data.sequence_count}) exceeded during concatenation.")
        pool[sid] = Track(n_rows)
        used_sids.add(sid)
        silent_by_rows[n_rows] = sid
        return sid

    def _pad_section_rows(sec_start_steps: list[int]) -> None:
        ch_rows = [
            sum(
                pool[st.sequence].n_rows if st.sequence in pool else out.subsongs[0].n_rows
                for st in out.order_lists[0][ch].steps[sec_start_steps[ch] :]
            )
            for ch in range(n_ch)
        ]
        target = max(ch_rows, default=0)
        if target <= 0:
            return
        for ch in range(n_ch):
            missing = target - ch_rows[ch]
            while missing > 0:
                chunk = min(MAX_SF2_SEQUENCE_EVENTS, missing)
                out.order_lists[0][ch].steps.append(SF2OrderStep(sequence=_get_silent_seq(chunk), transpose=0))
                missing -= chunk

    def _alloc_sf2_tempo_cmd(target_groove: tuple[int, ...]) -> int | None:
        """Allocate a Driver 11.02+ Td -- XX command pointing to ``target_groove`` in ``out``'s Tempo table."""
        if out.driver_version < (11, 2, 0) or out.driver_version[0] != 11:
            return None
        tempo_tbl = out.get_table("Tempo")
        cmd_tbl = out._get_commands_table()
        if tempo_tbl is None or cmd_tbl is None or cmd_tbl.definition.column_count < 3:
            return None
        raw_pat = [((t - 1) & 0x7F) for t in target_groove] + [0x7F]
        n_trows = len(tempo_tbl.rows)
        t_idx: int | None = None
        for i in range(n_trows - len(raw_pat) + 1):
            if [tempo_tbl.rows[i + j][0] if tempo_tbl.rows[i + j] else 0x7F for j in range(len(raw_pat))] == raw_pat:
                t_idx = i
                break
        if t_idx is None:
            last_used = -1
            for i, row in enumerate(tempo_tbl.rows):
                if row and row[0] != 0:
                    last_used = i
            cand = last_used + 1
            if cand + len(raw_pat) > n_trows:
                return None
            for j, bval in enumerate(raw_pat):
                tempo_tbl.rows[cand + j] = [bval]
            t_idx = cand

        target_cmd = [0x0D, 0x00, t_idx]
        for ci, crow in enumerate(cmd_tbl.rows):
            if crow == target_cmd:
                return ci
        used_cmds = {
            fx.param
            for ol in out.order_lists[0]
            for st in ol.steps
            if st.sequence in pool
            for _r, cell in pool[st.sequence].iter_nonempty()
            for fx in _nonnull_effects(cell.effects)
            if fx.code.upper() == "C" and fx.param is not None
        }
        for ci, crow in enumerate(cmd_tbl.rows):
            if ci not in used_cmds and not any(crow):
                cmd_tbl.rows[ci] = target_cmd
                return ci
        return None

    def _sf2_row0_has_tempo_cmd(step_offsets: list[int]) -> bool:
        if out.driver_version[0] != 11 or out.driver_version[1] < 2:
            return False
        cmd_tbl = out._get_commands_table()
        if cmd_tbl is None or cmd_tbl.definition.column_count < 3:
            return False
        for ch_c in range(n_ch):
            if step_offsets[ch_c] >= len(out.order_lists[0][ch_c].steps):
                continue
            st_c = out.order_lists[0][ch_c].steps[step_offsets[ch_c]]
            tr_c = pool.get(st_c.sequence)
            if tr_c is None or tr_c.n_rows <= 0:
                continue
            c0 = tr_c._peek_fast(0)
            if c0 is None:
                continue
            for fx in _nonnull_effects(c0.effects):
                if fx.code.upper() == "C" and fx.param is not None and 0 <= fx.param < len(cmd_tbl.rows):
                    if (cmd_tbl.rows[fx.param][0] & 0x0F) == 0x0D:
                        return True
        return False

    def _inject_sf2_row0_cmd(step_offsets: list[int], cmd_idx: int) -> bool:
        fx = Effect("C", cmd_idx)
        for ch_try in range(n_ch):
            if step_offsets[ch_try] >= len(out.order_lists[0][ch_try].steps):
                continue
            st0 = out.order_lists[0][ch_try].steps[step_offsets[ch_try]]
            tr0 = pool.get(st0.sequence)
            if tr0 is None or tr0.n_rows <= 0:
                continue
            c0 = tr0.peek_cell(0)
            if any(e.code.upper() == "C" for e in _nonnull_effects(c0.effects)):
                continue
            ref_cnt = sum(1 for ol in out.order_lists[0] for s in ol.steps if s.sequence == st0.sequence)
            if ref_cnt > 1:
                new_s = _alloc_free_tid(pool, max_seq_id, used_sids)
                if new_s is None:
                    continue
                pool[new_s] = tr0.copy()
                used_sids.add(new_s)
                st0.sequence = new_s
                tr0 = pool[new_s]
            upd = tr0.peek_cell(0).copy()
            fxs = list(_nonnull_effects(upd.effects))
            fxs.insert(0, fx)
            upd.effects = tuple(fxs[:2])
            tr0.set_cell(0, upd)
            return True
        return False

    def _simulate_out_tempo_end(start_steps: list[int], init_t_idx: int, init_phase: int) -> tuple[int, tuple[int, ...], int]:
        """Advance SF2 global tempo state across ``out`` rows from ``start_steps`` to current end."""
        tempo_tbl = out.get_table("Tempo")
        t_rows = [r[0] if r else 0x7F for r in tempo_tbl.rows] if (tempo_tbl is not None and tempo_tbl.rows) else [5, 0x7F]
        n_t = len(t_rows)
        cmd_tbl = out._get_commands_table()
        can_td = (
            out.driver_version[0] == 11
            and out.driver_version[1] >= 2
            and cmd_tbl is not None
            and cmd_tbl.definition.column_count >= 3
        )
        c_rows = cmd_tbl.rows if (can_td and cmd_tbl is not None) else []

        t_start = init_t_idx % n_t
        cur_g = out.get_tempo_groove(start_idx=t_start)
        phase = init_phase % max(1, len(cur_g))
        # Build flat per-channel row stream for the slice [start_steps .. end]
        ch_streams: list[list[Cell | None]] = []
        for ch_i in range(n_ch):
            stream: list[Cell | None] = []
            for st in out.order_lists[0][ch_i].steps[start_steps[ch_i] :]:
                tr = pool.get(st.sequence)
                nr = tr.n_rows if tr is not None else out.subsongs[0].n_rows
                if tr is None:
                    stream.extend([None] * nr)
                else:
                    for r_i in range(nr):
                        stream.append(tr._peek_fast(r_i))
            ch_streams.append(stream)
        total_rows = max((len(s) for s in ch_streams), default=0)
        for row_i in range(total_rows):
            if can_td:
                for ch_i in range(n_ch):
                    if row_i < len(ch_streams[ch_i]):
                        cell = ch_streams[ch_i][row_i]
                        if cell is not None and cell.effects:
                            for fx in _nonnull_effects(cell.effects):
                                if fx.code.upper() == "C" and fx.param is not None and 0 <= fx.param < len(c_rows):
                                    if (c_rows[fx.param][0] & 0x0F) == 0x0D:
                                        t_start = c_rows[fx.param][2] % n_t
                                        cur_g = out.get_tempo_groove(start_idx=t_start)
                                        phase = 0
            phase = (phase + 1) % max(1, len(cur_g))
        return t_start, cur_g, phase

    _pad_section_rows([0] * n_ch)
    prev_t_idx = out._initial_tempo_index(0)
    prev_t_idx, prev_groove, prev_phase = _simulate_out_tempo_end([0] * n_ch, prev_t_idx, 0)
    last_step_offsets = [0] * n_ch

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, SF2Song)
        src_idx = resolved_subs[k][0]
        ctx = _merge_assets(out, src, src_idx, deduplicate_instruments=deduplicate_instruments)

        if gap_orders > 0:
            gap_start = [len(out.order_lists[0][ch].steps) for ch in range(n_ch)]
            gap_sid = _get_silent_seq(out.subsongs[0].n_rows)
            for ch in range(n_ch):
                for _ in range(gap_orders):
                    out.order_lists[0][ch].steps.append(SF2OrderStep(sequence=gap_sid, transpose=0))
            prev_t_idx, prev_groove, prev_phase = _simulate_out_tempo_end(gap_start, prev_t_idx, prev_phase)

        sec_start_steps = [len(out.order_lists[0][ch].steps) for ch in range(n_ch)]
        last_step_offsets = list(sec_start_steps)
        src_pool = src.sequences
        sid_remap: dict[int, int] = {}

        for ch in range(n_ch):
            for st in src.order_lists[src_idx][ch].steps:
                old_s = st.sequence
                if old_s not in sid_remap:
                    new_s = _alloc_free_tid(pool, max_seq_id, used_sids)
                    if new_s is None:
                        raise ValueError(
                            f"SF2 sequence pool limit ({out.music_data.sequence_count}) exceeded during concatenation."
                        )
                    src_tr = src_pool.get(old_s)
                    pool[new_s] = (
                        _remap_track_copy(src_tr, ctx)
                        if src_tr is not None
                        else Track(out.subsongs[0].n_rows)
                    )
                    used_sids.add(new_s)
                    sid_remap[old_s] = new_s
                out.order_lists[0][ch].steps.append(
                    SF2OrderStep(sequence=sid_remap[old_s], transpose=st.transpose)
                )

        _pad_section_rows(sec_start_steps)

        cur_groove = src.get_tempo_groove(subsong=src_idx)
        needs_tempo = (cur_groove != prev_groove) or (len(cur_groove) > 1 and prev_phase != 0)
        if preserve_tempo and needs_tempo and not _sf2_row0_has_tempo_cmd(sec_start_steps):
            cmd_i = _alloc_sf2_tempo_cmd(cur_groove)
            if cmd_i is None:
                raise ValueError(
                    f"Cannot preserve SF2 tempo {prev_groove} (phase {prev_phase}) -> {cur_groove} at song[{k}]: "
                    f"driver {out.driver_name!r} (v{out.driver_version[0]}.{out.driver_version[1]:02d}) "
                    "lacks Driver 11.02+ Td tempo-program support or its Tempo/Commands table is full."
                )
            if not _inject_sf2_row0_cmd(sec_start_steps, cmd_i):
                raise ValueError(
                    f"Cannot preserve SF2 tempo {prev_groove} -> {cur_groove} at song[{k}]: "
                    "all channels at row 0 of this section already hold a Cxx command."
                )

        prev_t_idx, prev_groove, prev_phase = _simulate_out_tempo_end(sec_start_steps, prev_t_idx, prev_phase)

        if k == len(songs) - 1:
            for ch in range(n_ch):
                src_ol = src.order_lists[src_idx][ch]
                if src_ol.loop_step is None:
                    out.order_lists[0][ch].loop_step = None
                else:
                    out.order_lists[0][ch].loop_step = min(
                        last_step_offsets[ch] + src_ol.loop_step,
                        max(0, len(out.order_lists[0][ch].steps) - 1),
                    )

    out.sync_orders_from_order_lists(subsong=0)
    return out


def _simulate_lsdj_slice_state(
    proj: Any,
    start_ch: Sequence[int],
    end_ch: Sequence[int],
    init_g_ch: Sequence[int],
    init_gpos_ch: Sequence[int],
) -> tuple[list[int], list[int], list[int], list[tuple[int, int, int, int] | None]]:
    """Simulate each LSDJ channel independently across song rows ``[start_ch[ch], end_ch[ch])``.

    Returns ``(ch_ticks, end_g, end_gpos, last_loc)`` where ``last_loc[ch]`` is
    ``(song_row, chain_step_idx, phrase_row, row_ticks)`` of the last executed row on ``ch``.
    """
    from .formats.lsdj.song import _active_groove_ticks

    groove_tables = [_active_groove_ticks(g) for g in proj.grooves]
    ch_ticks = [0, 0, 0, 0]
    end_g = [init_g_ch[c] & 0x1F for c in range(4)]
    end_gpos = [init_gpos_ch[c] for c in range(4)]
    last_loc: list[tuple[int, int, int, int] | None] = [None, None, None, None]

    for ch in range(4):
        # Flatten chain steps in [start_ch[ch], end_ch[ch]) as (song_row, step_idx, phrase_id)
        steps: list[tuple[int, int, int]] = []
        for sr in range(start_ch[ch], end_ch[ch]):
            cid = proj.song_chains[sr][ch]
            if cid is None:
                break
            for st_i, st in enumerate(proj.chains[cid].steps):
                if st.phrase is None:
                    break
                steps.append((sr, st_i, st.phrase))
        if not steps:
            continue

        g_idx = end_g[ch]
        g_tbl = groove_tables[g_idx] if g_idx < len(groove_tables) else (6,)
        g_pos = end_gpos[ch] % len(g_tbl)
        s_idx = 0
        r_pos = 0
        hop_src_row = -1
        hop_rem = 0
        ticks = 0
        guard = 0
        max_guard = max(2048, len(steps) * 512)

        while s_idx < len(steps) and guard < max_guard:
            guard += 1
            sr, st_i, pid = steps[s_idx]
            tr = proj.phrases.get(pid)
            cell = None if tr is None else tr._peek_fast(r_pos)
            hop_param: int | None = None
            if cell is not None and cell.effects:
                for fx in cell.effects:
                    if fx is not None and fx.code.upper() == "H" and fx.param is not None:
                        hop_param = fx.param
            if hop_param is not None:
                if hop_param == 0xFF:
                    break
                hi = (hop_param >> 4) & 0x0F
                lo = hop_param & 0x0F
                if hi == 0:
                    s_idx += 1
                    r_pos = lo
                    hop_src_row = -1
                    hop_rem = 0
                    continue
                if hop_src_row != r_pos:
                    hop_src_row = r_pos
                    hop_rem = hi
                if hop_rem > 0:
                    hop_rem -= 1
                    r_pos = lo
                    continue
                hop_src_row = -1

            if cell is not None and cell.effects:
                for fx in cell.effects:
                    if fx is not None and fx.code.upper() == "G" and fx.param is not None:
                        g_new = fx.param & 0x1F
                        if g_new != g_idx:
                            g_idx = g_new
                            g_tbl = groove_tables[g_idx] if g_idx < len(groove_tables) else (6,)
                            g_pos = 0

            row_t = g_tbl[g_pos % len(g_tbl)]
            ticks += row_t
            last_loc[ch] = (sr, st_i, r_pos, row_t)
            g_pos = (g_pos + 1) % len(g_tbl)
            r_pos += 1
            if r_pos >= 16:
                r_pos = 0
                s_idx += 1
                hop_src_row = -1
                hop_rem = 0

        ch_ticks[ch] = ticks
        end_g[ch] = g_idx
        end_gpos[ch] = g_pos

    return ch_ticks, end_g, end_gpos, last_loc


def _concat_lsdj(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
    deduplicate_instruments: bool = False,
) -> Song:
    from .formats.lsdj.instruments import (
        LSDJ_CHAIN_COUNT,
        LSDJ_GROOVE_COUNT,
        LSDJ_GROOVE_LENGTH,
        LSDJ_PHRASE_COUNT,
        LSDJ_SONG_ROW_COUNT,
    )
    from .formats.lsdj.song import LSDJSong, _active_groove_ticks

    src0 = songs[0]
    assert isinstance(src0, LSDJSong)
    sub0_idx = resolved_subs[0][0]
    # Normalize concatenated output to a single-project .lsdsng so .sav self-concat never leaves
    # a dangling active_project with projects=() that wipes title/project_version on reload.
    out = src0.get_subsong_as_lsdsng(sub0_idx)
    out.subsongs[0].channel_names = list(src0.subsongs[sub0_idx].channel_names)

    dproj = out._projects[0]

    # Upgrade output format_version to max across all inputs so cross-version concat (e.g. v7 + v22)
    # never truncates v11+ ADSR fields or mis-encodes v16+ wave/synth nibbles on save/reload!
    target_fmt_ver = max(
        songs[i]._projects[resolved_subs[i][0]].format_version  # type: ignore[attr-defined]
        for i in range(len(songs))
    )
    if dproj.format_version < target_fmt_ver:
        from .formats.lsdj.instruments import LSDJInstrument

        old_ver = dproj.format_version
        dproj.format_version = target_fmt_ver
        for idx_i, inst in enumerate(dproj.instruments):
            inst._raw_bytes = b""
            inst._adsr_speed_bits = 4 if target_fmt_ver >= 13 else 3
            if inst.instrument_type == "wave" and old_ver < 16 <= target_fmt_ver:
                inst.wave = (inst.synth << 4) | (inst.wave & 0x0F)
            dproj.instruments[idx_i] = LSDJInstrument.from_raw_bytes(
                inst.to_raw_bytes(format_version=target_fmt_ver),
                name=inst.name,
                allocated=inst.allocated,
                format_version=target_fmt_ver,
            )

    def _channel_active_rows(proj_obj: Any, ch: int) -> int:
        r = 0
        while r < LSDJ_SONG_ROW_COUNT and proj_obj.song_chains[r][ch] is not None:
            r += 1
        return r

    # Track per-channel song-column cursors independently (LSDJ channels advance independently until None!)
    cursor_ch = [_channel_active_rows(dproj, ch) for ch in range(4)]

    # Clear dead scratchpad chain entries below the first None on every channel BEFORE appending so
    # bridging the None gap never resurrects unreachable scratchpad chains (e.g. UNTOLDST chain 127)!
    for ch in range(4):
        for r_dead in range(cursor_ch[ch], LSDJ_SONG_ROW_COUNT):
            dproj.song_chains[r_dead][ch] = None

    # Only pad/advance channels that are active in at least one input section (avoid 4x H00 LCM blowup
    # when channels 1..3 are completely empty across every section!).
    ever_active_ch = [
        any(
            _channel_active_rows(songs[i]._projects[resolved_subs[i][0]], ch) > 0  # type: ignore[attr-defined]
            for i in range(len(songs))
        )
        for ch in range(4)
    ]

    # Replace intermediate HFF halts in section 0 with H00 (immediate hop to next phrase, 0 silent drift!).
    for _pid, tr in list(dproj.phrases.items()):
        for row_i, cell in list(tr.iter_nonempty()):
            changed = False
            new_fx: list[Effect | None] = []
            for fx in cell.effects:
                if fx is not None and fx.code.upper() == "H" and fx.param == 0xFF:
                    new_fx.append(Effect("H", 0x00))
                    changed = True
                else:
                    new_fx.append(fx)
            if changed:
                upd = cell.copy()
                upd.effects = tuple(new_fx)
                tr.set_cell(row_i, upd)

    live_cids = {
        cid
        for ch in range(4)
        for r_i in range(cursor_ch[ch])
        if (cid := dproj.song_chains[r_i][ch]) is not None
    }
    free_cids = [
        cid
        for cid in range(LSDJ_CHAIN_COUNT)
        if cid not in live_cids
        and not dproj.chains[cid].allocated
        and all(st.phrase is None for st in dproj.chains[cid].steps)
    ]
    free_pids = [pid for pid in range(LSDJ_PHRASE_COUNT) if pid not in dproj.phrases]
    shared_empty_pid: int | None = None
    silent_chain_by_steps: dict[int, int] = {}
    hop_silent_chain_by_rows: dict[int, int] = {}
    reserved_grooves: set[int] = {0}

    def _used_grooves_in_dproj() -> set[int]:
        used_g = set(reserved_grooves)
        for tr_obj in dproj.phrases.values():
            for _r_g, cell_g in tr_obj.iter_nonempty():
                for fx_g in _nonnull_effects(cell_g.effects):
                    if fx_g.code.upper() == "G" and fx_g.param is not None:
                        used_g.add(fx_g.param & 0x1F)
        for tbl_g in dproj.tables:
            if tbl_g.allocated:
                for st_g in tbl_g.steps:
                    if st_g.cmd1.upper() == "G":
                        used_g.add(st_g.val1 & 0x1F)
                    if st_g.cmd2.upper() == "G":
                        used_g.add(st_g.val2 & 0x1F)
        return used_g

    def _alloc_groove_pattern(ticks_seq: Sequence[int]) -> int | None:
        if not ticks_seq or len(ticks_seq) > LSDJ_GROOVE_LENGTH:
            return None
        if any(t < 1 or t > 0x0F for t in ticks_seq):
            return None
        padded = list(ticks_seq) + [0] * (LSDJ_GROOVE_LENGTH - len(ticks_seq))
        target_tup = _active_groove_ticks(padded)
        used_g = _used_grooves_in_dproj()
        for gi in sorted(used_g):
            if gi < len(dproj.grooves) and _active_groove_ticks(dproj.grooves[gi]) == target_tup:
                return gi
        for gi in range(1, LSDJ_GROOVE_COUNT):
            if gi not in used_g:
                while len(dproj.grooves) <= gi:
                    dproj.grooves.append([6, 6] + [0] * (LSDJ_GROOVE_LENGTH - 2))
                dproj.grooves[gi] = padded
                reserved_grooves.add(gi)
                return gi
        return None

    def _get_silent_chain(n_steps: int) -> int:
        nonlocal shared_empty_pid
        assert 1 <= n_steps <= 16
        if n_steps in silent_chain_by_steps:
            return silent_chain_by_steps[n_steps]
        if shared_empty_pid is None:
            if not free_pids:
                raise ValueError("LSDJ phrase bank full during concatenation.")
            shared_empty_pid = free_pids.pop(0)
            dproj.phrases[shared_empty_pid] = Track(16)
            dproj.phrase_allocated[shared_empty_pid] = True
        if not free_cids:
            raise ValueError("LSDJ chain bank full during concatenation.")
        cid = free_cids.pop(0)
        for st_i in range(n_steps):
            dproj.chains[cid].steps[st_i].phrase = shared_empty_pid
        dproj.chains[cid].allocated = True
        silent_chain_by_steps[n_steps] = cid
        return cid

    def _get_hop_silent_chain(n_rows: int) -> int:
        """Return a 1-step silent chain whose phrase executes exactly ``n_rows`` (``1..15``) via ``H00``."""
        assert 1 <= n_rows <= 15
        if n_rows in hop_silent_chain_by_rows:
            return hop_silent_chain_by_rows[n_rows]
        if not free_pids:
            raise ValueError("LSDJ phrase bank full during concatenation.")
        if not free_cids:
            raise ValueError("LSDJ chain bank full during concatenation.")
        pid = free_pids.pop(0)
        tr_hop = Track(16)
        tr_hop.set_cell(n_rows, Cell(effects=(Effect("H", 0x00),)))
        dproj.phrases[pid] = tr_hop
        dproj.phrase_allocated[pid] = True
        cid = free_cids.pop(0)
        dproj.chains[cid].steps[0].phrase = pid
        dproj.chains[cid].allocated = True
        hop_silent_chain_by_rows[n_rows] = cid
        return cid

    def _pad_section_channels_exact(
        sec_start_ch: list[int],
        cur_ch: list[int],
        init_g_ch: Sequence[int],
        init_gpos_ch: Sequence[int],
    ) -> tuple[list[int], list[int], list[tuple[int, int, int, int] | None]]:
        """Pad every ever-active channel in ``[sec_start_ch[ch], cur_ch[ch])`` to exact tick lockstep."""
        ch_ticks, end_g, end_gpos, last_loc = _simulate_lsdj_slice_state(
            dproj, sec_start_ch, cur_ch, init_g_ch, init_gpos_ch
        )
        target_ticks = max((ch_ticks[ch] for ch in range(4) if ever_active_ch[ch]), default=0)
        if target_ticks <= 0:
            return end_g, end_gpos, last_loc

        padded_any = False
        for ch in range(4):
            if not ever_active_ch[ch]:
                continue
            missing = target_ticks - ch_ticks[ch]
            if missing <= 0:
                continue
            padded_any = True
            g_tbl = _active_groove_ticks(dproj.grooves[end_g[ch]])
            g_pos = end_gpos[ch] % len(g_tbl)
            full_phrases = 0

            def _flush_full_phrases() -> None:
                nonlocal full_phrases
                while full_phrases > 0:
                    chunk = min(16, full_phrases)
                    if cur_ch[ch] >= LSDJ_SONG_ROW_COUNT:
                        raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
                    dproj.song_chains[cur_ch[ch]][ch] = _get_silent_chain(chunk)
                    cur_ch[ch] += 1
                    full_phrases -= chunk

            while missing > 0:
                cum = [0]
                for r_i in range(16):
                    cum.append(cum[-1] + g_tbl[(g_pos + r_i) % len(g_tbl)])
                if missing >= cum[16]:
                    full_phrases += 1
                    missing -= cum[16]
                    g_pos = (g_pos + 16) % len(g_tbl)
                    continue
                _flush_full_phrases()
                exact_r = next((r_i for r_i in range(1, 16) if cum[r_i] == missing), None)
                if exact_r is not None:
                    if cur_ch[ch] >= LSDJ_SONG_ROW_COUNT:
                        raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
                    dproj.song_chains[cur_ch[ch]][ch] = _get_hop_silent_chain(exact_r)
                    cur_ch[ch] += 1
                    missing = 0
                    g_pos = (g_pos + exact_r) % len(g_tbl)
                    break
                # Sub-row tick remainder (different grooves across channels): synthesize an exact
                # custom padding groove (1..15 ticks per row) with H00 right after those rows!
                rem_steps: list[int] = []
                rem_left = missing
                while rem_left > 0 and len(rem_steps) < 15:
                    step_t = min(15, rem_left)
                    rem_steps.append(step_t)
                    rem_left -= step_t
                custom_g = _alloc_groove_pattern(rem_steps) if rem_left == 0 else None
                if custom_g is not None:
                    if not free_pids or not free_cids:
                        raise ValueError("LSDJ phrase/chain bank full during concatenation.")
                    if cur_ch[ch] >= LSDJ_SONG_ROW_COUNT:
                        raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
                    pid_c = free_pids.pop(0)
                    tr_c = Track(16)
                    tr_c.set_cell(0, Cell(effects=(Effect("G", custom_g),)))
                    if len(rem_steps) < 16:
                        tr_c.set_cell(len(rem_steps), Cell(effects=(Effect("H", 0x00),)))
                    dproj.phrases[pid_c] = tr_c
                    dproj.phrase_allocated[pid_c] = True
                    cid_c = free_cids.pop(0)
                    dproj.chains[cid_c].steps[0].phrase = pid_c
                    dproj.chains[cid_c].allocated = True
                    dproj.song_chains[cur_ch[ch]][ch] = cid_c
                    cur_ch[ch] += 1
                    end_g[ch] = custom_g
                    g_tbl = _active_groove_ticks(dproj.grooves[custom_g])
                    g_pos = 0
                    missing = 0
                    break
                # Fallback: closest row count <= missing (at least 1 row)
                best_r = max((r_i for r_i in range(1, 16) if cum[r_i] <= missing), default=1)
                if cur_ch[ch] >= LSDJ_SONG_ROW_COUNT:
                    raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
                dproj.song_chains[cur_ch[ch]][ch] = _get_hop_silent_chain(best_r)
                cur_ch[ch] += 1
                missing = 0
                g_pos = (g_pos + best_r) % len(g_tbl)
                break
            _flush_full_phrases()

        if padded_any:
            _, end_g, end_gpos, last_loc = _simulate_lsdj_slice_state(
                dproj, sec_start_ch, cur_ch, init_g_ch, init_gpos_ch
            )
        return end_g, end_gpos, last_loc

    def _write_lsdj_cell_fx(song_row: int, ch: int, step_idx: int, phrase_row: int, fx: Effect) -> bool:
        """Copy-on-write clone chain & phrase at ``(song_row, ch, step_idx)`` if shared, and set ``fx`` at ``phrase_row``."""
        if song_row < 0 or song_row >= LSDJ_SONG_ROW_COUNT or not (0 <= step_idx < 16) or not (0 <= phrase_row < 16):
            return False
        ch_cid = dproj.song_chains[song_row][ch]
        if ch_cid is None:
            return False
        p0 = dproj.chains[ch_cid].steps[step_idx].phrase
        if p0 is None or p0 not in dproj.phrases:
            return False
        tr0 = dproj.phrases[p0]
        c_refs = sum(
            1
            for r_i in range(LSDJ_SONG_ROW_COUNT)
            for c_i in range(4)
            if dproj.song_chains[r_i][c_i] == ch_cid
        )
        if c_refs > 1:
            if not free_cids:
                return False
            nc0 = free_cids.pop(0)
            dproj.chains[nc0] = dproj.chains[ch_cid].copy()
            dproj.chains[nc0].allocated = True
            dproj.song_chains[song_row][ch] = nc0
            ch_cid = nc0
        p_refs = sum(
            1
            for ch_obj in dproj.chains
            if ch_obj.allocated
            for st_obj in ch_obj.steps
            if st_obj.phrase == p0
        )
        if p_refs > 1:
            if not free_pids:
                return False
            np0 = free_pids.pop(0)
            dproj.phrases[np0] = tr0.copy()
            dproj.phrase_allocated[np0] = True
            dproj.chains[ch_cid].steps[step_idx].phrase = np0
            p0 = np0
            tr0 = dproj.phrases[p0]
        upd = tr0.peek_cell(phrase_row).copy()
        upd.effects = (fx,)
        tr0.set_cell(phrase_row, upd)
        return True

    def _write_lsdj_row0_fx(sec_row_ch: list[int], ch: int, fx: Effect) -> bool:
        return _write_lsdj_cell_fx(sec_row_ch[ch], ch, 0, 0, fx)

    def _peek_lsdj_cell(song_row: int, ch: int, step_idx: int, phrase_row: int) -> Cell | None:
        if song_row < 0 or song_row >= LSDJ_SONG_ROW_COUNT or not (0 <= step_idx < 16) or not (0 <= phrase_row < 16):
            return None
        cid = dproj.song_chains[song_row][ch]
        if cid is None:
            return None
        pid = dproj.chains[cid].steps[step_idx].phrase
        if pid is None or pid not in dproj.phrases:
            return None
        return dproj.phrases[pid].peek_cell(phrase_row)

    def _plan_bridge_groove(
        ch: int,
        sec_row_ch: list[int],
        target_g0: int,
        prev_end_g: int,
        prev_end_gpos: int,
        prev_last_loc: tuple[int, int, int, int] | None,
    ) -> tuple[bool, int, list[int] | None, list[int]] | None:
        """Plan an exact zero-drift groove transition around an occupied row-0 cell on channel ``ch``.

        Returns ``(needs_prev_bridge, r_fix, bridge_ticks_or_none, rot_target_ticks)`` or ``None``.
        """
        tgt_tbl = list(_active_groove_ticks(dproj.grooves[target_g0]))
        prev_tbl = list(_active_groove_ticks(dproj.grooves[prev_end_g]))
        m = len(tgt_tbl)
        r_c = sec_row_ch[ch]
        cid = dproj.song_chains[r_c][ch] if r_c < LSDJ_SONG_ROW_COUNT else None
        if cid is None:
            return None
        pid = dproj.chains[cid].steps[0].phrase
        if pid is None or pid not in dproj.phrases:
            return None
        tr0 = dproj.phrases[pid]

        # Collect candidate free rows r_fix in 1..15 BEFORE any Hxx or Gxx on phrase 0.
        free_rows: list[int] = []
        for r_i in range(1, 16):
            c_i = tr0.peek_cell(r_i)
            fxs_i = _nonnull_effects(c_i.effects)
            if any(fx.code.upper() in ("H", "G") for fx in fxs_i):
                break
            if not fxs_i:
                free_rows.append(r_i)
        if not free_rows:
            return None

        # Prefer a row aligned with target groove period (so target_g0 itself can be reused without a new slot!).
        ordered_rows = [r_i for r_i in free_rows if r_i % m == 0] + [r_i for r_i in free_rows if r_i % m != 0]

        # Case 1: prev groove's next step ALREADY matches target_g0[0] -> no edit needed on prev section!
        if prev_tbl[prev_end_gpos % len(prev_tbl)] == tgt_tbl[0]:
            for r_fix in ordered_rows:
                # Check rows 1..r_fix-1 also match prev_tbl continuation
                if all(
                    prev_tbl[(prev_end_gpos + off) % len(prev_tbl)] == tgt_tbl[off % m]
                    for off in range(r_fix)
                ):
                    shift = r_fix % m
                    rot = tgt_tbl[shift:] + tgt_tbl[:shift]
                    return False, r_fix, None, rot

        # Case 2: write a bridge groove [prev_last_ticks, tgt[0], ..., tgt[r_fix - 1]] on prev section's
        # last played row (if its effect slot is empty), then switch to rotated target_g0 on row r_fix!
        if prev_last_loc is not None:
            p_sr, p_st, p_row, p_ticks = prev_last_loc
            prev_c = _peek_lsdj_cell(p_sr, ch, p_st, p_row)
            if prev_c is not None and not _nonnull_effects(prev_c.effects) and 1 <= p_ticks <= 0x0F:
                for r_fix in ordered_rows:
                    if 1 + r_fix <= LSDJ_GROOVE_LENGTH:
                        bridge = [p_ticks] + [tgt_tbl[off % m] for off in range(r_fix)]
                        shift = r_fix % m
                        rot = tgt_tbl[shift:] + tgt_tbl[:shift]
                        return True, r_fix, bridge, rot
        return None

    def _apply_bridge_groove(
        ch: int,
        sec_row_ch: list[int],
        target_g0: int,
        prev_end_g: int,
        prev_end_gpos: int,
        prev_last_loc: tuple[int, int, int, int] | None,
    ) -> bool:
        plan = _plan_bridge_groove(ch, sec_row_ch, target_g0, prev_end_g, prev_end_gpos, prev_last_loc)
        if plan is None:
            return False
        needs_prev_bridge, r_fix, bridge_ticks, rot_ticks = plan
        tgt_tbl = list(_active_groove_ticks(dproj.grooves[target_g0]))
        rot_g = target_g0 if rot_ticks == tgt_tbl else _alloc_groove_pattern(rot_ticks)
        if rot_g is None:
            return False
        if needs_prev_bridge:
            assert prev_last_loc is not None and bridge_ticks is not None
            bridge_g = _alloc_groove_pattern(bridge_ticks)
            if bridge_g is None:
                return False
            p_sr, p_st, p_row, _ = prev_last_loc
            if not _write_lsdj_cell_fx(p_sr, ch, p_st, p_row, Effect("G", bridge_g & 0x1F)):
                return False
        return _write_lsdj_cell_fx(sec_row_ch[ch], ch, 0, r_fix, Effect("G", rot_g & 0x1F))

    def _inject_lsdj_boundary_tempo_and_grooves(
        sec_row_ch: list[int],
        *,
        target_g0: int,
        target_bpm: int,
        prev_end_bpm: int,
        prev_end_groove_ch: Sequence[int],
        prev_end_gpos_ch: Sequence[int],
        prev_last_loc_ch: Sequence[tuple[int, int, int, int] | None],
        strict: bool,
    ) -> None:
        """Jointly inject global ``Txx`` and per-channel ``Gxx`` resets at a section boundary without self-collision."""
        tgt_tbl = _active_groove_ticks(dproj.grooves[target_g0])
        need_tempo = target_bpm != prev_end_bpm
        if need_tempo:
            for ch_c in range(4):
                if not ever_active_ch[ch_c]:
                    continue
                c0 = _peek_lsdj_cell(sec_row_ch[ch_c], ch_c, 0, 0)
                if c0 is not None and any(fx.code.upper() == "T" for fx in _nonnull_effects(c0.effects)):
                    need_tempo = False
                    break

        need_g_ch = [False, False, False, False]
        row0_fxs_ch: list[tuple[Effect, ...]] = [(), (), (), ()]
        for ch in range(4):
            if not ever_active_ch[ch]:
                continue
            c0 = _peek_lsdj_cell(sec_row_ch[ch], ch, 0, 0)
            if c0 is None:
                continue
            fxs0 = _nonnull_effects(c0.effects)
            row0_fxs_ch[ch] = fxs0
            if any(fx.code.upper() == "G" for fx in fxs0):
                continue
            prev_tbl = _active_groove_ticks(dproj.grooves[prev_end_groove_ch[ch]])
            same_groove = prev_end_groove_ch[ch] == target_g0 or prev_tbl == tgt_tbl
            same_phase = (prev_end_gpos_ch[ch] % len(tgt_tbl)) == 0 or len(tgt_tbl) == 1
            if not (same_groove and same_phase):
                need_g_ch[ch] = True

        # Step 1: Place global Txx FIRST on the least-conflicting channel so Gxx never starves Txx!
        if need_tempo:
            t_byte = target_bpm & 0xFF
            placed_tempo = False
            # Priority 1: empty row-0 channel that does NOT need a groove reset
            for ch in range(4):
                if ever_active_ch[ch] and not need_g_ch[ch] and not row0_fxs_ch[ch]:
                    if _write_lsdj_row0_fx(sec_row_ch, ch, Effect("T", t_byte)):
                        row0_fxs_ch[ch] = (Effect("T", t_byte),)
                        placed_tempo = True
                        break
            # Priority 2: channel with a genuinely redundant Gxx (same groove & phase as incoming)
            if not placed_tempo:
                for ch in range(4):
                    if not ever_active_ch[ch] or need_g_ch[ch]:
                        continue
                    fxs0 = row0_fxs_ch[ch]
                    if (
                        len(fxs0) == 1
                        and fxs0[0].code.upper() == "G"
                        and fxs0[0].param is not None
                        and (fxs0[0].param & 0x1F) == prev_end_groove_ch[ch]
                    ):
                        if _write_lsdj_row0_fx(sec_row_ch, ch, Effect("T", t_byte)):
                            row0_fxs_ch[ch] = (Effect("T", t_byte),)
                            placed_tempo = True
                            break
            # Priority 3: empty row-0 channel that ALSO needs a groove reset, if bridge-groove can handle it!
            if not placed_tempo:
                for ch in range(4):
                    if ever_active_ch[ch] and need_g_ch[ch] and not row0_fxs_ch[ch]:
                        if (
                            _plan_bridge_groove(
                                ch,
                                sec_row_ch,
                                target_g0,
                                prev_end_groove_ch[ch],
                                prev_end_gpos_ch[ch],
                                prev_last_loc_ch[ch],
                            )
                            is not None
                        ):
                            if _write_lsdj_row0_fx(sec_row_ch, ch, Effect("T", t_byte)):
                                row0_fxs_ch[ch] = (Effect("T", t_byte),)
                                placed_tempo = True
                                break
            if not placed_tempo and strict:
                raise ValueError(
                    f"Cannot inject LSDJ tempo command T{t_byte:02X} at section boundary: "
                    "all active channels have non-redundant row-0 effects."
                )

        # Step 2: Inject per-channel Gxx resets (direct on empty row 0, or bridge groove around occupied row 0).
        for ch in range(4):
            if not need_g_ch[ch]:
                continue
            if not row0_fxs_ch[ch]:
                if _write_lsdj_row0_fx(sec_row_ch, ch, Effect("G", target_g0 & 0x1F)):
                    continue
            if _apply_bridge_groove(
                ch,
                sec_row_ch,
                target_g0,
                prev_end_groove_ch[ch],
                prev_end_gpos_ch[ch],
                prev_last_loc_ch[ch],
            ):
                continue
            if strict:
                raise ValueError(
                    f"Cannot inject LSDJ groove reset G{target_g0:02X} on channel {ch} at section boundary: "
                    "row 0 is occupied and no bridge-groove transition slot is available."
                )

    # Pad section 0 to exact tick lockstep across all ever-active channels!
    cur_end_groove_ch, cur_end_gpos_ch, cur_last_loc_ch = _pad_section_channels_exact(
        [0, 0, 0, 0], cursor_ch, [0, 0, 0, 0], [0, 0, 0, 0]
    )

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, LSDJSong)
        s_idx = resolved_subs[k][0]
        sproj = src._projects[s_idx]
        ctx = _merge_assets(out, src, s_idx, deduplicate_instruments=deduplicate_instruments)
        target_g0 = ctx.groove_remap.get(0, 0)
        reserved_grooves.add(target_g0)
        reserved_grooves.update(ctx.groove_remap.values())

        if gap_orders > 0:
            gap_start_ch = list(cursor_ch)
            gap_cid = _get_silent_chain(1)
            for ch in range(4):
                if not ever_active_ch[ch]:
                    continue
                if cursor_ch[ch] + gap_orders > LSDJ_SONG_ROW_COUNT:
                    raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
                for _ in range(gap_orders):
                    dproj.song_chains[cursor_ch[ch]][ch] = gap_cid
                    cursor_ch[ch] += 1
            # Normalize every active channel's groove on row 0 of the gap chain so gap chains stay
            # in exact lockstep across channels and enter section k already on target_g0!
            if preserve_tempo:
                tgt_tbl_gap = _active_groove_ticks(dproj.grooves[target_g0])
                for ch in range(4):
                    if not ever_active_ch[ch]:
                        continue
                    prev_tbl_gap = _active_groove_ticks(dproj.grooves[cur_end_groove_ch[ch]])
                    if cur_end_groove_ch[ch] != target_g0 or (
                        len(tgt_tbl_gap) > 1 and (cur_end_gpos_ch[ch] % len(prev_tbl_gap)) != 0
                    ):
                        _write_lsdj_row0_fx(gap_start_ch, ch, Effect("G", target_g0 & 0x1F))
            _, cur_end_groove_ch, cur_end_gpos_ch, cur_last_loc_ch = _simulate_lsdj_slice_state(
                dproj, gap_start_ch, cursor_ch, cur_end_groove_ch, cur_end_gpos_ch
            )

        is_final = k == len(songs) - 1
        c_remap: dict[int, int] = {}
        p_remap: dict[int, int] = {}
        sec_start_ch = list(cursor_ch)

        for ch in range(4):
            src_ch_rows = _channel_active_rows(sproj, ch)
            if cursor_ch[ch] + src_ch_rows > LSDJ_SONG_ROW_COUNT:
                raise ValueError(f"LSDJ song row limit ({LSDJ_SONG_ROW_COUNT}) exceeded during concatenation.")
            for r in range(src_ch_rows):
                old_c = sproj.song_chains[r][ch]
                if old_c is None:
                    break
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
                            cloned_p = _remap_track_copy(src_tr, ctx) if src_tr is not None else Track(16)
                            if not is_final:
                                for row_i, cell in list(cloned_p.iter_nonempty()):
                                    changed = False
                                    nfx: list[Effect | None] = []
                                    for fx in _norm_cell_effects(cell.effects):
                                        if fx is not None and fx.code.upper() == "H" and fx.param == 0xFF:
                                            nfx.append(Effect("H", 0x00))
                                            changed = True
                                        else:
                                            nfx.append(fx)
                                    if changed:
                                        upd = cell.copy()
                                        upd.effects = tuple(nfx)
                                        cloned_p.set_cell(row_i, upd)
                            dproj.phrases[np] = cloned_p
                            dproj.phrase_allocated[np] = True
                            p_remap[old_p] = np
                        st.phrase = p_remap[old_p]
                    dproj.chains[nc] = chain_copy
                    c_remap[old_c] = nc
                dproj.song_chains[cursor_ch[ch]][ch] = c_remap[old_c]
                cursor_ch[ch] += 1

        # Pad ALL sections (INCLUDING the final section!) to exact tick lockstep across ever-active channels!
        # Simulate using target_g0 entry state when preserve_tempo=True (since groove reset runs at section boundary).
        entry_g_ch = [target_g0 if preserve_tempo else cur_end_groove_ch[c] for c in range(4)]
        entry_gpos_ch = [0 if preserve_tempo else cur_end_gpos_ch[c] for c in range(4)]
        next_end_g_ch, next_end_gpos_ch, next_last_loc_ch = _pad_section_channels_exact(
            sec_start_ch, cursor_ch, entry_g_ch, entry_gpos_ch
        )

        # Jointly inject section k tempo (global) and groove resets (per-channel) without self-collision!
        if preserve_tempo:
            _, _, prev_end_hz, _, _ = _simulate_section_end_state(songs[k - 1], resolved_subs[k - 1][0])
            prev_end_bpm = round(prev_end_hz / 0.4)
            _inject_lsdj_boundary_tempo_and_grooves(
                sec_start_ch,
                target_g0=target_g0,
                target_bpm=sproj.tempo,
                prev_end_bpm=prev_end_bpm,
                prev_end_groove_ch=cur_end_groove_ch,
                prev_end_gpos_ch=cur_end_gpos_ch,
                prev_last_loc_ch=cur_last_loc_ch,
                strict=True,
            )

        cur_end_groove_ch = next_end_g_ch
        cur_end_gpos_ch = next_end_gpos_ch
        cur_last_loc_ch = next_last_loc_ch

    # Loop-wrap restoration on section 0 if final section ends on a different groove or BPM than section 0!
    if preserve_tempo:
        _, _, final_end_hz, _, _ = _simulate_section_end_state(songs[-1], resolved_subs[-1][0])
        final_end_bpm = round(final_end_hz / 0.4)
        _inject_lsdj_boundary_tempo_and_grooves(
            [0, 0, 0, 0],
            target_g0=0,
            target_bpm=dproj.tempo,
            prev_end_bpm=final_end_bpm,
            prev_end_groove_ch=cur_end_groove_ch,
            prev_end_gpos_ch=cur_end_gpos_ch,
            prev_last_loc_ch=cur_last_loc_ch,
            strict=False,
        )

    out.sync_orders(subsong=0)
    return out


def _concat_arkos(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
    deduplicate_instruments: bool,
) -> Song:
    from .formats.arkos.instruments import ArkosPattern, ArkosPosition, ArkosSpecialTrack, ArkosSubsong
    from .formats.arkos.song import ArkosSong

    out = songs[0].copy()
    assert isinstance(out, ArkosSong)
    sub0_idx = resolved_subs[0][0]
    out.subsongs = [out.subsongs[sub0_idx]]
    out.current_subsong = 0
    out_sub = out.subsongs[0]
    assert isinstance(out_sub, ArkosSubsong)

    eff0 = out._effective_n_orders(out_sub)
    while len(out_sub.orders) > eff0:
        out.delete_order(len(out_sub.orders) - 1, subsong=0)

    n_ch = out_sub.n_channels
    next_tid = max((max(b.keys(), default=-1) for b in out_sub.tracks), default=-1) + 1
    # IMPORTANT: Start new speed_tracks and event_tracks at >= 1 so slot 0 (empty default) is NEVER overwritten!
    next_sp = max(out_sub.speed_tracks.keys(), default=0) + 1
    next_ev = max(out_sub.event_tracks.keys(), default=0) + 1
    last_section_start = 0

    for k in range(1, len(songs)):
        src = songs[k]
        assert isinstance(src, ArkosSong)
        s_idx = resolved_subs[k][0]
        src_sub = src.subsongs[s_idx]
        assert isinstance(src_sub, ArkosSubsong)
        ctx = _merge_assets(out, src, s_idx, deduplicate_instruments=deduplicate_instruments)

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

        # Compare against PREVIOUS section's ending speed (so 3-song [6, 3, 6] resets back to 6!).
        prev_end_speed, _, _, _, _ = _simulate_section_end_state(songs[k - 1], resolved_subs[k - 1][0])

        last_section_start = len(out_sub.orders)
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
                        _remap_track_copy(src_tr, ctx)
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

            if preserve_tempo and pos_i == 0 and src_sub.initial_speed != prev_end_speed:
                base_st = out_sub.speed_tracks.get(eff_sp)
                st_cells = dict(base_st.cells) if base_st is not None else {}
                if 0 not in st_cells:
                    st_cells[0] = src_sub.initial_speed
                    out_sub.speed_tracks[next_sp] = ArkosSpecialTrack(index=next_sp, cells=st_cells)
                    eff_sp = next_sp
                    next_sp += 1

            old_ev = src_pat.event_track_index
            if old_ev not in ev_remap:
                et_obj = src_sub.event_tracks.get(old_ev)
                cells_ev = (
                    {r: ctx.inst_remap.get(v, v) for r, v in et_obj.cells.items()}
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

    if preserve_tempo and out_sub.loop_start_position == 0 and out_sub.positions:
        final_end_speed, _, _, _, _ = _simulate_section_end_state(songs[-1], resolved_subs[-1][0])
        if final_end_speed != out_sub.initial_speed:
            pat0 = out_sub.patterns[out_sub.positions[0].pattern_index]
            base_st = out_sub.speed_tracks.get(pat0.speed_track_index)
            st_cells = dict(base_st.cells) if base_st is not None else {}
            if 0 not in st_cells:
                st_cells[0] = out_sub.initial_speed
                out_sub.speed_tracks[next_sp] = ArkosSpecialTrack(index=next_sp, cells=st_cells)
                pat0.speed_track_index = next_sp
                next_sp += 1

    out.remove_unused_tracks(subsong=0)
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
    order_jumps: dict[int, int] = getattr(out, "order_jumps", {}) or {}
    if is_whole:
        used_p = _collect_used_order_tids(out_sub, 0, skip_orders=set(order_jumps))
        new_p = _alloc_free_tid(out_sub.tracks[0], out_sub.orders._max_track_idx, used_p)
        if new_p is None:
            raise ValueError(f"{fmt.upper()} pattern limit exceeded while inserting gap orders.")
        for ch in range(n_ch):
            out_sub.tracks[ch][new_p] = Track(out_sub.n_rows)
        return [new_p] * n_ch
    if is_shared:
        pool = out_sub.tracks[0]
        # ONLY reuse track 0 on AHX/HVL if track 0 is genuinely empty!
        if fmt in ("ahx", "hvl") and 0 in pool and _track_is_empty(pool[0]):
            return [0] * n_ch
        used_s = _collect_used_order_tids(out_sub, None)
        new_t = _alloc_free_tid(pool, out_sub.orders._max_track_idx, used_s)
        if new_t is None:
            raise ValueError(f"{fmt.upper()} track pool limit exceeded while inserting gap orders.")
        pool[new_t] = Track(out_sub.n_rows)
        return [new_t] * n_ch
    row: list[int] = []
    for ch in range(n_ch):
        used_c = _collect_used_order_tids(out_sub, ch)
        new_t = _alloc_free_tid(out_sub.tracks[ch], out_sub.orders._max_track_idx, used_c)
        if new_t is None:
            raise ValueError(f"{fmt.upper()} track limit exceeded while inserting gap orders.")
        out_sub.tracks[ch][new_t] = Track(out_sub.n_rows)
        row.append(new_t)
    return row


def _copy_whole_pattern_side_tables(
    dst: Song,
    src: Song,
    old_p: int,
    new_p: int,
    *,
    ornament_remap: dict[int, int] = {},
) -> None:
    fmt = dst.FORMAT_NAME
    if fmt == "vt2":
        from .formats.vt2.song import VT2Song

        assert isinstance(dst, VT2Song) and isinstance(src, VT2Song)
        if old_p in src.pattern_env_noise:
            dst.pattern_env_noise[new_p] = dict(src.pattern_env_noise[old_p])
        for (p, r, ch), (env, orn) in list(src.cell_env_orn.items()):
            if p == old_p:
                new_orn = ornament_remap.get(orn, orn) if orn is not None else None
                dst.cell_env_orn[(new_p, r, ch)] = (env, new_orn)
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


def _concat_order_matrix_songs(
    songs: Sequence[Song],
    resolved_subs: Sequence[tuple[int, Subsong]],
    *,
    gap_orders: int,
    preserve_tempo: bool,
    deduplicate_instruments: bool,
) -> Song:
    out = songs[0].copy()
    fmt = out.FORMAT_NAME
    sub0_idx = resolved_subs[0][0]
    if len(out.subsongs) > 1 or sub0_idx != 0:
        out.subsongs = [out.subsongs[sub0_idx]]
        out.current_subsong = 0
    out_sub = out.subsongs[0]

    if fmt in ("ahx", "hvl") and out_sub.start_order > 0:
        out_sub.start_order = 0

    max_orders = _MAX_ORDERS_BY_FORMAT.get(fmt, 256)
    is_whole = fmt in ("vt2", "rad", "a2m")
    is_shared = out_sub.shared_track_pool
    n_ch = out_sub.n_channels
    out_jumps: dict[int, int] | None = getattr(out, "order_jumps", None)

    if out_jumps:
        while out_sub.n_orders > 0 and (out_sub.n_orders - 1) in out_jumps:
            last_o = out_sub.n_orders - 1
            del out_jumps[last_o]
            out_sub.orders.remove_order(last_o)

    def _ftm_order_has_row0_halt(sub_obj: Subsong, order_idx: int) -> bool:
        if order_idx < 0 or order_idx >= sub_obj.n_orders:
            return False
        for ch_h in range(sub_obj.n_channels):
            tr_h = sub_obj.tracks[ch_h].get(sub_obj.orders.get(order_idx, ch_h))
            if tr_h is None or tr_h.n_rows <= 0:
                continue
            c_h = tr_h._peek_fast(0)
            if c_h is not None and any(fx.code.upper() == "C" for fx in _nonnull_effects(c_h.effects)):
                return True
        return False

    dropped_sections: set[int] = set()
    drop_sec0_orders = 0
    if fmt == "ftm" and len(songs) > 1 and out_sub.n_orders > 0 and _ftm_order_has_row0_halt(out_sub, 0):
        # Intermediate FTM section 0 halts at (0, 0) before any ticks play; defer removing its orders
        # until songs[1:] have been appended (OrderMatrix requires >= 1 row at all times).
        drop_sec0_orders = out_sub.n_orders
        dropped_sections.add(0)

    section_ranges: list[tuple[int, int, int]] = [(0, out_sub.n_orders, 0)]
    section_groove_remaps: list[dict[int, int]] = [{}]

    for k in range(1, len(songs)):
        src = songs[k]
        src_idx, src_sub = resolved_subs[k]
        src_jumps: dict[int, int] = getattr(src, "order_jumps", {}) or {}
        ctx = _merge_assets(out, src, src_idx, deduplicate_instruments=deduplicate_instruments)
        section_groove_remaps.append(dict(ctx.groove_remap))

        if gap_orders > 0:
            if out_sub.n_orders + gap_orders > max_orders:
                raise ValueError(f"{fmt.upper()} order limit ({max_orders}) exceeded during concatenation.")
            gap_row = _allocate_empty_order_row(out, out_sub, is_whole=is_whole, is_shared=is_shared)
            tr_zeros = [0] * n_ch if out_sub.orders._transposes is not None else None
            for _ in range(gap_orders):
                out_sub.orders.append_order(list(gap_row), transposes=tr_zeros)

        src_n_orders = src._effective_n_orders(src_sub)
        if fmt == "ftm" and k < len(songs) - 1 and src_n_orders > 0 and _ftm_order_has_row0_halt(src_sub, 0):
            # Intermediate FTM section k halts at (0, 0) -> 0 playable rows; drop its orders!
            sec_start = out_sub.n_orders
            section_ranges.append((sec_start, sec_start, sec_start))
            dropped_sections.add(k)
            continue

        if src_jumps and k < len(songs) - 1:
            while src_n_orders > 0 and (src_n_orders - 1) in src_jumps:
                src_n_orders -= 1

        if out_sub.n_orders + src_n_orders > max_orders:
            raise ValueError(f"{fmt.upper()} order limit ({max_orders}) exceeded during concatenation.")

        sec_start = out_sub.n_orders
        # If all preceding sections were 0-row FTM halts, initialize out_sub's native FTM speed/tempo/groove
        # directly from this first live section!
        if fmt == "ftm" and sec_start == drop_sec0_orders and dropped_sections:
            from .formats.famitracker.blocks import FTMSubsong

            if isinstance(out_sub, FTMSubsong) and isinstance(src_sub, FTMSubsong):
                out_sub.tempo = src_sub.tempo
                out_sub.use_groove = src_sub.use_groove
                out_sub.speed = (
                    ctx.groove_remap.get(src_sub.speed, src_sub.speed)
                    if src_sub.use_groove
                    else src_sub.speed
                )
                out_sub.tick_hz = src_sub.tick_hz
                out_sub.speeds = list(src_sub.speeds)

        if is_whole:
            used_w = _collect_used_order_tids(out_sub, 0, skip_orders=set(out_jumps or ()))
            pat_remap: dict[int, int] = {}
            for o in range(src_n_orders):
                if o in src_jumps:
                    out_sub.orders.append_order([0] * n_ch)
                    if out_jumps is not None:
                        out_jumps[sec_start + o] = sec_start + src_jumps[o]
                    continue
                old_p = src_sub.orders.get(o, 0)
                if old_p not in pat_remap:
                    new_p = _alloc_free_tid(out_sub.tracks[0], out_sub.orders._max_track_idx, used_w)
                    if new_p is None:
                        raise ValueError(f"{fmt.upper()} pattern limit exceeded during concatenation.")
                    for ch in range(n_ch):
                        src_tr = src_sub.tracks[ch].get(old_p)
                        out_sub.tracks[ch][new_p] = (
                            _remap_track_copy(src_tr, ctx)
                            if src_tr is not None
                            else Track(src_sub.n_rows)
                        )
                    _copy_whole_pattern_side_tables(
                        out, src, old_p, new_p, ornament_remap=ctx.ornament_remap
                    )
                    used_w.add(new_p)
                    pat_remap[old_p] = new_p
                np = pat_remap[old_p]
                out_sub.orders.append_order([np] * n_ch)
        elif is_shared:
            pool = out_sub.tracks[0]
            src_pool = src_sub.tracks[0]
            used_s = _collect_used_order_tids(out_sub, None)
            tid_remap: dict[int, int] = {}
            # ONLY reuse track 0 on AHX/HVL if BOTH dst track 0 and src track 0 are genuinely empty!
            if (
                fmt in ("ahx", "hvl")
                and 0 in pool
                and _track_is_empty(pool.get(0))
                and _track_is_empty(src_pool.get(0))
            ):
                tid_remap[0] = 0
            uge_tid_remap: dict[tuple[int, int], int] = {}
            for o in range(src_n_orders):
                row_tids: list[int] = []
                for ch in range(n_ch):
                    old_t = src_sub.orders.get(o, ch)
                    if fmt == "uge":
                        key_t = (ch, old_t)
                        if key_t not in uge_tid_remap:
                            new_t = _alloc_free_tid(pool, out_sub.orders._max_track_idx, used_s)
                            if new_t is None:
                                raise ValueError("hUGETracker pattern pool limit exceeded during concatenation.")
                            src_tr = src_pool.get(old_t)
                            pool[new_t] = (
                                _remap_track_copy(src_tr, ctx, uge_channel=ch)
                                if src_tr is not None
                                else Track(src_sub.n_rows)
                            )
                            if getattr(src, "_raw_cell_volumes", None):
                                for (pid_v, r_v), val_v in src._raw_cell_volumes.items():  # type: ignore[attr-defined]
                                    if pid_v == old_t:
                                        out._raw_cell_volumes[(new_t, r_v)] = val_v  # type: ignore[attr-defined]
                            used_s.add(new_t)
                            uge_tid_remap[key_t] = new_t
                        row_tids.append(uge_tid_remap[key_t])
                    else:
                        if old_t not in tid_remap:
                            new_t = _alloc_free_tid(pool, out_sub.orders._max_track_idx, used_s)
                            if new_t is None:
                                raise ValueError(f"{fmt.upper()} track pool limit exceeded during concatenation.")
                            src_tr = src_pool.get(old_t)
                            pool[new_t] = (
                                _remap_track_copy(src_tr, ctx)
                                if src_tr is not None
                                else Track(src_sub.n_rows)
                            )
                            used_s.add(new_t)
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
            used_by_ch = [_collect_used_order_tids(out_sub, ch) for ch in range(n_ch)]
            ch_remaps: list[dict[int, int]] = [{} for _ in range(n_ch)]
            for ch in range(n_ch):
                if src_sub.effect_columns[ch] > out_sub.effect_columns[ch]:
                    out_sub.effect_columns[ch] = src_sub.effect_columns[ch]
            for o in range(src_n_orders):
                row_tids = []
                for ch in range(n_ch):
                    old_t = src_sub.orders.get(o, ch)
                    if old_t not in ch_remaps[ch]:
                        new_t = _alloc_free_tid(out_sub.tracks[ch], out_sub.orders._max_track_idx, used_by_ch[ch])
                        if new_t is None:
                            raise ValueError(
                                f"{fmt.upper()} track limit exceeded on channel {ch} during concatenation."
                            )
                        src_tr = src_sub.tracks[ch].get(old_t)
                        out_sub.tracks[ch][new_t] = (
                            _remap_track_copy(src_tr, ctx)
                            if src_tr is not None
                            else Track(src_sub.n_rows)
                        )
                        used_by_ch[ch].add(new_t)
                        ch_remaps[ch][old_t] = new_t
                    row_tids.append(ch_remaps[ch][old_t])
                out_sub.orders.append_order(row_tids)

        sec_end = out_sub.n_orders
        section_ranges.append((sec_start, sec_end, sec_start))

        # On Furnace, if section k uses 0Fxx and its base speed table disagrees with out_sub.speeds
        # (different slot count, or groove mode is active with different base speeds), upgrade section k's
        # 0Fxx/09xx into grooves so live Furnace 0.6.8.3 doesn't exit groove mode back to out_sub.speeds!
        if (
            fmt == "fur"
            and preserve_tempo
            and _furnace_section_uses_0f(src, src_idx)
            and (
                len(src_sub.speeds) != len(out_sub.speeds)
                or (bool(getattr(out, "grooves", ())) and list(src_sub.speeds) != list(out_sub.speeds))
            )
        ):
            from .formats.furnace.song import FurnaceSong

            assert isinstance(out, FurnaceSong) and isinstance(src, FurnaceSong)
            if not out.grooves:
                _furnace_upgrade_legacy_09_to_grooves(out, out_sub, end_order=sec_start)
            _furnace_upgrade_legacy_09_to_grooves(
                out,
                out_sub,
                start_order=sec_start,
                end_order=sec_end,
                base_speeds=list(src_sub.speeds),
                upgrade_all_0f=True,
                legacy_09=not bool(src.grooves),
            )

        # Preserve restart_order (loop point) from final section on VT2, AHX, and HVL!
        if fmt in ("vt2", "ahx", "hvl") and k == len(songs) - 1:
            out_sub.restart_order = min(sec_start + src_sub.restart_order, max(0, out_sub.n_orders - 1))

    if drop_sec0_orders > 0 and out_sub.n_orders > drop_sec0_orders:
        for _ in range(drop_sec0_orders):
            out_sub.orders.remove_order(0)
        section_ranges = [
            (0, 0, 0) if i == 0 else (max(0, s - drop_sec0_orders), max(0, e - drop_sec0_orders), max(0, o - drop_sec0_orders))
            for i, (s, e, o) in enumerate(section_ranges)
        ]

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
        if not is_final and out_jumps and next_start is not None:
            for slot in list(out_jumps):
                if s_start <= slot < s_end:
                    tgt = out_jumps[slot]
                    if tgt <= slot or tgt >= s_end:
                        out_jumps[slot] = next_start

    if preserve_tempo:
        if fmt == "fur":
            from .formats.furnace.blocks import FurnaceSubsong

            if isinstance(out_sub, FurnaceSubsong) and (
                out_sub.virtual_tempo_num > 0xFF or out_sub.virtual_tempo_den > 0xFF
            ):
                base_n = max(1, out_sub.virtual_tempo_num)
                base_d = max(1, out_sub.virtual_tempo_den)
                has_vtempo_change = any(
                    isinstance(sub_k, FurnaceSubsong)
                    and max(1, sub_k.virtual_tempo_num) * base_d != base_n * max(1, sub_k.virtual_tempo_den)
                    for _, sub_k in resolved_subs[1:]
                )
                if has_vtempo_change:
                    # Normalize header virtual tempo into 1..255 matching FDxx/FExx loop-wrap
                    # so Furnace's Bresenham tempoAccum never spikes on Frame 0.
                    sn, sd = _scale_furnace_vtempo(base_n, base_d)
                    out_sub.virtual_tempo_num = sn
                    out_sub.virtual_tempo_den = sd

        def _advance_fur_speed_count(sec_idx: int, s_start_ord: int, entry_sc: int) -> int:
            if fmt != "fur":
                return entry_sc
            from .formats.furnace.song import FurnaceSong

            assert isinstance(out, FurnaceSong)
            if not out.grooves:
                return entry_sc
            sc = entry_sc
            grooves = out.grooves
            try:
                for pr in songs[sec_idx].iter_playback_rows(subsong=resolved_subs[sec_idx][0]):
                    out_o = s_start_ord + pr.order_idx
                    if 0 <= out_o < out_sub.n_orders:
                        for fx in out._collect_row_effects(out_sub, out_o, pr.row, skip_codes=frozenset({".."})):
                            if fx.code.upper() == "09" and fx.param is not None and 0 <= fx.param < len(grooves):
                                sc = max(1, len(grooves[fx.param]))
            except Exception:
                pass
            return sc

        active_fur_sc: int | None = (
            _simulate_furnace_end_speed_count(songs[0], resolved_subs[0][0]) if fmt == "fur" else None
        )
        live_sections = [i for i in range(len(songs)) if i not in dropped_sections]
        prev_live_k: int | None = 0 if 0 not in dropped_sections else None
        for k in range(1, len(songs)):
            if k in dropped_sections:
                continue
            s_start = section_ranges[k][0]
            if prev_live_k is not None and s_start < out_sub.n_orders:
                entry_sc = _inject_section_tempo_init(
                    out,
                    out_sub,
                    s_start,
                    songs[prev_live_k],
                    resolved_subs[prev_live_k][0],
                    songs[k],
                    resolved_subs[k][0],
                    prev_speed_count_override=active_fur_sc,
                    prev_groove_remap=section_groove_remaps[prev_live_k],
                    cur_groove_remap=section_groove_remaps[k],
                )
                if fmt == "fur":
                    active_fur_sc = _advance_fur_speed_count(k, s_start, entry_sc)
            prev_live_k = k
        # Loop-wrap restoration at (order=0, row=0) when the final section wraps back to order 0
        # with a different ending speed/tempo/groove than section 0's initial state!
        first_live_k = live_sections[0] if live_sections else 0
        last_live_k = live_sections[-1] if live_sections else len(songs) - 1
        if out_sub.n_orders > 0 and out_sub.restart_order == 0:
            _inject_section_tempo_init(
                out,
                out_sub,
                0,
                songs[last_live_k],
                resolved_subs[last_live_k][0],
                songs[first_live_k],
                resolved_subs[first_live_k][0],
                prev_speed_count_override=active_fur_sc,
                prev_groove_remap=section_groove_remaps[last_live_k],
                cur_groove_remap=section_groove_remaps[first_live_k],
            )

    return out


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _concatenate_songs(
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
    if isinstance(songs, (str, bytes, bytearray)) or not isinstance(songs, Sequence):
        raise TypeError(f"Expected a sequence of Song instances, got {type(songs).__name__}.")
    if not songs:
        raise ValueError("concatenate_songs requires at least one Song.")
    for idx, s in enumerate(songs):
        if not isinstance(s, Song):
            raise TypeError(f"songs[{idx}] must be a Song, got {type(s).__name__}.")
    gap = validate_int(gap_orders, min_value=0, max_value=64, name="gap_orders")
    tempo_flag = validate_bool(preserve_tempo, name="preserve_tempo")
    dedup_ins_flag = validate_bool(deduplicate_instruments, name="deduplicate_instruments")
    if title is not None and not isinstance(title, str):
        raise TypeError(f"title must be str or None, got {type(title).__name__}.")
    if author is not None and not isinstance(author, str):
        raise TypeError(f"author must be str or None, got {type(author).__name__}.")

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
        result: Any = _concat_goattracker(
            songs,
            resolved_subs,
            gap_orders=gap,
            preserve_tempo=tempo_flag,
            deduplicate_instruments=dedup_ins_flag,
        )
    elif fmt == "sf2":
        result = _concat_sf2(
            songs,
            resolved_subs,
            gap_orders=gap,
            preserve_tempo=tempo_flag,
            deduplicate_instruments=dedup_ins_flag,
        )
    elif fmt == "lsdj":
        result = _concat_lsdj(
            songs,
            resolved_subs,
            gap_orders=gap,
            preserve_tempo=tempo_flag,
            deduplicate_instruments=dedup_ins_flag,
        )
    elif fmt == "arkos":
        result = _concat_arkos(
            songs,
            resolved_subs,
            gap_orders=gap,
            preserve_tempo=tempo_flag,
            deduplicate_instruments=dedup_ins_flag,
        )
    else:
        result = _concat_order_matrix_songs(
            songs,
            resolved_subs,
            gap_orders=gap,
            preserve_tempo=tempo_flag,
            deduplicate_instruments=dedup_ins_flag,
        )

    # Concatenate VT2 TurboSound auxiliary second_chip recursively when present!
    if fmt == "vt2":
        from .formats.vt2.song import VT2Song

        if isinstance(result, VT2Song) and songs[0]._auxiliary_song() is not None:
            aux_list: list[VT2Song] = []
            for s in songs:
                aux = s._auxiliary_song()
                assert isinstance(aux, VT2Song)
                aux_list.append(aux)
            result.second_chip = _concatenate_songs(
                aux_list,
                gap_orders=gap,
                preserve_tempo=tempo_flag,
                deduplicate_instruments=dedup_ins_flag,
            )

    if title is not None:
        if fmt == "lsdj":
            from .formats.lsdj.song import LSDJSong

            assert isinstance(result, LSDJSong)
            lsdj_name = title[:8].rstrip(" ")
            result.project_name = lsdj_name
            result.title = lsdj_name
        else:
            result.title = title
    if author is not None:
        result.author = author
    return result  # type: ignore[no-any-return]
