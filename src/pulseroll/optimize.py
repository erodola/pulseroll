"""Automagic playback-equivalent song optimizer and size compactor."""

from __future__ import annotations

import copy as _copy
from dataclasses import dataclass
from typing import Any, TypeVar

from ._validation import validate_bool, validate_int
from .analysis import _group_subsongs_by_orders
from .effects import Effect
from .song import Song
from .types import Cell, OrderMatrix, Subsong, Track, _norm_cell_effects

__all__ = [
    "CompactReport",
    "compact_song",
    "optimize_song",
]

_SongT = TypeVar("_SongT", bound=Song)

# Order-jump effect codes per format (all 0-based except UGE where Bxx>=1 is 1-based).
_ORDER_JUMP_CODE_BY_FORMAT: dict[str, str] = {
    "fur": "0B",
    "dmf": "0B",
    "btm": "0B",
    "ftm": "B",
    "ahx": "B",
    "hvl": "B",
    "a2m": "B",
    "uge": "B",
}

# Pattern-break effect codes whose parameter specifies a non-zero landing row in the next order.
_PATTERN_BREAK_CODES_BY_FORMAT: dict[str, frozenset[str]] = {
    "fur": frozenset({"0D"}),
    "dmf": frozenset({"0D"}),
    "btm": frozenset({"0D"}),
    "ftm": frozenset({"D"}),
    "ahx": frozenset({"D"}),
    "hvl": frozenset({"D"}),
    "vt2": frozenset(),
    "rad": frozenset({"D"}),
    "a2m": frozenset({"D"}),
    "uge": frozenset({"D"}),
}

# Continuous volume-slide / tremolo effect codes that remain active across subsequent rows until stopped (param==0).
_CONTINUOUS_VOL_FX_BY_FORMAT: dict[str, frozenset[str]] = {
    "fur": frozenset({"07", "0A", "FA", "F8", "F9"}),
    "dmf": frozenset({"07", "0A"}),
    "btm": frozenset({"07", "0A"}),
    "ftm": frozenset({"7", "A"}),
}

# Row-delay effect codes (delayed cells must not be assumed to execute unconditionally immediately).
_DELAY_FX_BY_FORMAT: dict[str, frozenset[str]] = {
    "fur": frozenset({"ED"}),
    "dmf": frozenset({"ED"}),
    "btm": frozenset({"ED"}),
    "ftm": frozenset({"G"}),
}

# Volume-modifying effect codes that invalidate tracked constant channel volume for redundant-volume stripping.
_VOLUME_MOD_CODES_BY_FORMAT: dict[str, frozenset[str]] = {
    "fur": frozenset({"07", "0A", "14", "FA", "F3", "F4", "F8", "F9"}),
    "dmf": frozenset({"07", "0A", "14"}),
    "btm": frozenset({"0A", "07"}),
    "ftm": frozenset({"A", "7", "Q", "R"}),
    "vt2": frozenset({"3", "4", "5", "6", "9", "A", "C", "D", "E", "F"}),
}

# Furnace chips whose channels default to wavetable 0 when no explicit wave macro is set.
_FUR_WAVETABLE_CHIP_IDS: frozenset[int] = frozenset({
    0x04,  # Game Boy
    0x05,  # PC Engine
    0x8A,  # FDS
    0x8C,  # Namco 163
    0x8D,  # Konami SCC
    0x8E,  # Namco WSG
    0x90,  # WonderSwan
    0x91,  # Virtual Boy
    0x93,  # Bubble System WSG
    0x95,  # Seta X1-010
    0x97,  # Sharp SM8521
    0xA8,  # VERA
    0xAC,  # Sound Unit
    0xB5,  # Namco C15
    0xB6,  # Namco C30
    0xC7,  # Konami SCC+
    0xDA,  # PV-1000
    0xDC,  # DAVE
    0xE1,  # Bubble System WSG
})

# Furnace instrument types that can implicitly reference wavetable 0.
_FUR_WAVETABLE_INST_TYPES: frozenset[int] = frozenset({
    2,   # GB
    5,   # PCE
    6,   # NAMCO
    12,  # FDS
    16,  # VBOY
    17,  # N163
    18,  # SCC
    24,  # SWAN
    27,  # X1-010
    31,  # BUBSYS_WSG
    34,  # SM8521
    38,  # VERA
    42,  # SOUND_UNIT
})

# Furnace chips where re-writing the same cell volume value can have hardware envelope/wave-level side effects.
_FUR_VOL_SIDE_EFFECT_CHIP_IDS: frozenset[int] = frozenset({
    0x04,  # Game Boy (CH3 Wave output-level reload / hardware envelope)
    0x06,  # NES 2A03 (14xx hardware envelope / reload)
    0xF1,  # 5E01
})


@dataclass(frozen=True, slots=True)
class CompactReport:
    """Structured summary of playback-equivalent optimizations applied to a :class:`Song`."""

    format: str
    bytes_before: int
    bytes_after: int
    orders_removed: int = 0
    tracks_deduplicated: int = 0
    tracks_removed: int = 0
    instruments_deduplicated: int = 0
    instruments_removed: int = 0
    wavetables_removed: int = 0
    samples_removed: int = 0
    sequences_removed: int = 0
    redundant_cells_cleaned: int = 0
    actions: tuple[str, ...] = ()

    @property
    def bytes_saved(self) -> int:
        """Net serialized byte reduction (may be 0 or negative if format padding/recompression changed)."""
        return self.bytes_before - self.bytes_after

    @property
    def compression_ratio(self) -> float:
        """Return ``bytes_after / bytes_before`` (``1.0`` when ``bytes_before <= 0``)."""
        return 1.0 if self.bytes_before <= 0 else self.bytes_after / self.bytes_before

    def to_dict(self) -> dict[str, Any]:
        """Serialize this report to a JSON-friendly dictionary."""
        return {
            "format": self.format,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "bytes_saved": self.bytes_saved,
            "compression_ratio": self.compression_ratio,
            "orders_removed": self.orders_removed,
            "tracks_deduplicated": self.tracks_deduplicated,
            "tracks_removed": self.tracks_removed,
            "instruments_deduplicated": self.instruments_deduplicated,
            "instruments_removed": self.instruments_removed,
            "wavetables_removed": self.wavetables_removed,
            "samples_removed": self.samples_removed,
            "sequences_removed": self.sequences_removed,
            "redundant_cells_cleaned": self.redundant_cells_cleaned,
            "actions": list(self.actions),
        }

    def format_text(self) -> str:
        """Render a concise multi-line human-readable optimization report."""
        pct = 0.0 if self.bytes_before <= 0 else (self.bytes_saved / self.bytes_before) * 100.0
        lines = [
            f"CompactReport ({self.format.upper()}): "
            f"{self.bytes_before} B -> {self.bytes_after} B "
            f"({self.bytes_saved:+d} B, {pct:.1f}% saved)",
            f"  orders removed: {self.orders_removed} | "
            f"tracks deduplicated: {self.tracks_deduplicated} | "
            f"tracks removed: {self.tracks_removed}",
            f"  instruments deduplicated: {self.instruments_deduplicated} | "
            f"instruments removed: {self.instruments_removed} | "
            f"wavetables removed: {self.wavetables_removed} | "
            f"samples removed: {self.samples_removed} | "
            f"sequences removed: {self.sequences_removed} | "
            f"redundant cells cleaned: {self.redundant_cells_cleaned}",
        ]
        for action in self.actions:
            lines.append(f"  - {action}")
        return "\n".join(lines)


def _measure_bytes(song: Song) -> int:
    try:
        return len(song.to_bytes())
    except NotImplementedError:
        return 0


def _nonnull_effects(effects: Any) -> tuple[Effect, ...]:
    return tuple(fx for fx in _norm_cell_effects(effects) if fx is not None)


def _track_fingerprint(
    track: Track | None,
    default_rows: int,
) -> tuple[int, tuple[tuple[int, str, int | None, int | None, tuple[tuple[str, int | None], ...]], ...]]:
    if track is None:
        return (default_rows, ())
    rows = tuple(
        (
            r,
            cell.note,
            cell.instrument,
            cell.volume,
            tuple((fx.code, fx.param) for fx in _nonnull_effects(cell.effects)),
        )
        for r, cell in track.iter_nonempty()
    )
    return (track.n_rows, rows)


def _count_unique_tracks(song: Song) -> int:
    seen: set[int] = set()
    total = 0
    for sub in song.subsongs:
        for _, _, tr in sub.iter_unique_tracks():
            tid_obj = id(tr)
            if tid_obj not in seen:
                seen.add(tid_obj)
                total += 1
    return total


def _count_active_instruments(song: Song) -> int:
    fmt = song.FORMAT_NAME
    if fmt == "vt2":
        from .formats.vt2.song import VT2Song

        if isinstance(song, VT2Song):
            return sum(1 for s in song.instruments if not _vt2_sample_is_blank(s))
    if fmt == "lsdj":
        from .formats.lsdj.song import LSDJSong

        if isinstance(song, LSDJSong):
            return sum(
                1
                for proj in song._projects
                for inst in proj.instruments
                if inst.allocated
            )
    if fmt == "uge":
        from .formats.uge.instruments import UGE_INSTRUMENTS_PER_BANK, UGE_WAVE_COUNT, UGEInstrument
        from .formats.uge.song import UGESong

        if isinstance(song, UGESong):
            # Count slots that differ from UGESong.remove_unused_instruments()'s reset defaults.
            count = 0
            for i in range(UGE_INSTRUMENTS_PER_BANK):
                if song._duty_instruments[i] != UGEInstrument(instrument_type="duty", duty=2, initial_volume=15):
                    count += 1
                if song._wave_instruments[i] != UGEInstrument(
                    instrument_type="wave", output_level=1, waveform=i % UGE_WAVE_COUNT
                ):
                    count += 1
                if song._noise_instruments[i] != UGEInstrument(
                    instrument_type="noise", initial_volume=15, counter_step=15
                ):
                    count += 1
            return count
    if fmt == "sf2":
        from .formats.sf2.song import SF2Song

        if isinstance(song, SF2Song):
            return sum(1 for inst in song.instruments if not inst.is_empty())
    if fmt == "goattracker":
        from .formats.goattracker.instruments import GoatInstrument
        from .formats.goattracker.song import GoatTrackerSong

        if isinstance(song, GoatTrackerSong):
            blank = GoatInstrument()
            return sum(1 for inst in song.instruments if inst != blank)
    if fmt == "a2m":
        from .formats.a2m.instruments import A2MInstrument
        from .formats.a2m.song import A2MSong

        if isinstance(song, A2MSong):
            blank_a2m = A2MInstrument()
            return sum(1 for inst in song.instruments if inst != blank_a2m)
    return len(song.instruments)


def _vt2_sample_is_blank(smp: Any) -> bool:
    lines = getattr(smp, "lines", ())
    if not lines:
        return True
    if len(lines) == 1:
        ln = lines[0]
        if (
            not getattr(ln, "tone", False)
            and not getattr(ln, "noise", False)
            and not getattr(ln, "envelope", False)
            and getattr(ln, "volume", 0) == 0
            and getattr(ln, "tone_shift", 0) == 0
            and getattr(ln, "noise_or_env_shift", 0) == 0
            and not getattr(ln, "tone_accum", False)
            and not getattr(ln, "noise_or_env_accum", False)
            and getattr(ln, "volume_slide", 0) == 0
        ):
            return True
    return False


# ---------------------------------------------------------------------------
# Pass 1: Prune unreachable orders (timing-engine verified)
# ---------------------------------------------------------------------------


def _normalize_arkos_track_heights(sub: Any, *, trim_past_height: bool = False) -> None:
    """Resync ``sub.n_rows`` and every referenced ``Track.n_rows`` to match ``.aks`` XML reload."""
    n_ord = len(sub.orders)
    max_sub_h = 1
    track_heights: dict[tuple[int, int], int] = {}
    for pos_idx in range(n_ord):
        h = sub.positions[pos_idx].height if pos_idx < len(sub.positions) else sub.n_rows
        if h > max_sub_h:
            max_sub_h = h
        row = sub.orders[pos_idx]
        for ch, tidx in enumerate(row):
            prev = track_heights.get((ch, tidx), 0)
            if h > prev:
                track_heights[(ch, tidx)] = h
    sub.n_rows = max_sub_h
    for (ch, tidx), h in track_heights.items():
        tr = sub.tracks[ch].get(tidx)
        if tr is None:
            continue
        all_cells = list(tr.iter_nonempty())
        cells = {r: c for r, c in all_cells if (not trim_past_height or r < h)}
        max_cell_row = max(cells.keys(), default=-1)
        target_rows = max(h, max_cell_row + 1)
        if tr.n_rows != target_rows or len(cells) != len(all_cells):
            sub.tracks[ch][tidx] = Track._from_cells(target_rows, cells, name=tr.name)


def _prune_unreachable_orders(song: Song, *, max_steps: int) -> int:
    fmt = song.FORMAT_NAME
    # GoatTracker, SF2, and LSDJ use per-channel independent order lists / song_chains rather than lockstep rows.
    if fmt in ("goattracker", "sf2", "lsdj"):
        return 0

    if fmt == "arkos":
        from .formats.arkos.instruments import ArkosSubsong
        from .formats.arkos.song import ArkosSong

        if not isinstance(song, ArkosSong):
            return 0
        removed = 0
        for s_idx, sub in enumerate(song.subsongs):
            if not isinstance(sub, ArkosSubsong):
                continue
            eff = song._effective_n_orders(sub)
            n_total = len(sub.orders)
            pruned_here = False
            if eff >= 1 and n_total > eff:
                for pos_idx in range(n_total - 1, eff - 1, -1):
                    song.delete_order(pos_idx, subsong=s_idx)
                    removed += 1
                pruned_here = True
            # Always resync sub.n_rows and per-track Track.n_rows to max referencing position height
            # so in-memory heights match reloaded .aks XML cleanly (even when sub.n_rows stays unchanged!).
            _normalize_arkos_track_heights(sub, trim_past_height=pruned_here)
        return removed

    groups = _group_subsongs_by_orders(song, list(range(len(song.subsongs))))
    total_removed = 0
    jump_code = _ORDER_JUMP_CODE_BY_FORMAT.get(fmt)

    for rep_idx, member_indices in groups:
        sub = song.subsongs[rep_idx]
        n_orders = song._effective_n_orders(sub)
        if n_orders <= 1:
            continue

        reachable: set[int] = set()
        for s_idx in member_indices:
            s_obj = song.subsongs[s_idx]
            if 0 <= s_obj.start_order < n_orders:
                reachable.add(s_obj.start_order)
            for row_info in song.iter_playback_rows(subsong=s_idx, max_steps=max_steps):
                if 0 <= row_info.order_idx < n_orders:
                    reachable.add(row_info.order_idx)

        # Include live RAD / A2M order_jumps slots entered from reachable orders or jump chains.
        order_jumps: dict[int, int] | None = getattr(song, "order_jumps", None)
        if order_jumps:
            changed = True
            while changed:
                changed = False
                for o in list(reachable):
                    nxt = o + 1
                    if nxt in order_jumps and 0 <= nxt < n_orders and nxt not in reachable:
                        reachable.add(nxt)
                        changed = True
                    if o in order_jumps:
                        tgt = order_jumps[o]
                        if 0 <= tgt < n_orders and tgt not in reachable:
                            reachable.add(tgt)
                            changed = True

        if not reachable or len(reachable) >= n_orders:
            continue

        kept = sorted(reachable)
        old_to_new = {old: new for new, old in enumerate(kept)}

        # Check safety of remapping any order-jump effects in kept orders.
        if not _check_order_jump_remap_safe(song, sub, member_indices, kept, old_to_new, jump_code, n_orders):
            continue

        # Build compacted OrderMatrix preserving transposes when enabled.
        kept_rows = [list(sub.orders._rows[old_o]) for old_o in kept]
        kept_trans = (
            [list(sub.orders._transposes[old_o]) for old_o in kept]
            if sub.orders._transposes is not None
            else None
        )
        new_orders = OrderMatrix(
            sub.n_channels,
            rows=kept_rows,
            transposes=kept_trans,
            supports_transposes=sub.orders._transposes is not None,
            max_track_idx=sub.orders._max_track_idx,
        )

        # Replace orders in place on sub.orders (so any shared reference across member subsongs stays in sync).
        sub.orders._rows = new_orders._rows
        sub.orders._transposes = new_orders._transposes

        for s_idx in member_indices:
            s_obj = song.subsongs[s_idx]
            if s_obj.start_order in old_to_new:
                s_obj.start_order = old_to_new[s_obj.start_order]
            else:
                s_obj.start_order = 0
            if s_obj.restart_order in old_to_new:
                s_obj.restart_order = old_to_new[s_obj.restart_order]
            else:
                s_obj.restart_order = min(s_obj.restart_order, len(kept) - 1)

        if order_jumps is not None and fmt in ("rad", "a2m"):
            new_jumps: dict[int, int] = {}
            for old_slot, old_tgt in order_jumps.items():
                if old_slot in old_to_new:
                    new_tgt = old_to_new.get(old_tgt, 0)
                    new_jumps[old_to_new[old_slot]] = new_tgt
            order_jumps.clear()
            order_jumps.update(new_jumps)

        if jump_code is not None:
            _remap_order_jump_effects(song, sub, old_to_new, jump_code, is_uge=(fmt == "uge"))

        total_removed += n_orders - len(kept)

    return total_removed


def _check_order_jump_remap_safe(
    song: Song,
    sub: Subsong,
    member_indices: list[int],
    kept: list[int],
    old_to_new: dict[int, int],
    jump_code: str | None,
    n_orders: int,
) -> bool:
    # Collect track IDs referenced by kept orders in this OrderMatrix group.
    group_track_ids: set[int] = set()
    fmt = song.FORMAT_NAME
    order_jumps: dict[int, int] = getattr(song, "order_jumps", {}) or {}
    for o in kept:
        if o in order_jumps:
            continue
        for ch in range(sub.n_channels):
            tid = song._channel_order_track(sub, o, ch)
            if tid is None:
                continue
            tr = sub.tracks[ch].get(tid)
            if tr is None:
                continue
            group_track_ids.add(id(tr))
            for _r, cell in tr.iter_nonempty():
                for fx in _nonnull_effects(cell.effects):
                    code = fx.code.upper()
                    # AHX/HVL 0xx sets high byte of order jump target -> skip conservatively.
                    if fmt in ("ahx", "hvl") and code == "0" and fx.param:
                        return False
                    if jump_code is not None and code == jump_code and fx.param is not None:
                        if fmt == "uge":
                            if fx.param == 0:
                                continue
                            target = fx.param - 1
                        else:
                            target = fx.param
                        if 0 <= target < n_orders and target not in old_to_new:
                            return False

    # Ensure no track we need to mutate is shared with a different OrderMatrix group.
    if jump_code is not None:
        member_set = set(member_indices)
        for other_idx, other_sub in enumerate(song.subsongs):
            if other_idx in member_set:
                continue
            for _, _, other_tr in other_sub.iter_unique_tracks():
                if id(other_tr) in group_track_ids:
                    return False

    return True


def _remap_order_jump_effects(
    song: Song,
    sub: Subsong,
    old_to_new: dict[int, int],
    jump_code: str,
    *,
    is_uge: bool,
) -> None:
    order_jumps: dict[int, int] = getattr(song, "order_jumps", {}) or {}
    seen_tracks: set[int] = set()
    for o in range(sub.n_orders):
        if o in order_jumps:
            continue
        for ch in range(sub.n_channels):
            tid = song._channel_order_track(sub, o, ch)
            if tid is None:
                continue
            tr = sub.tracks[ch].get(tid)
            if tr is None or id(tr) in seen_tracks:
                continue
            seen_tracks.add(id(tr))
            for r, cell in list(tr.iter_nonempty()):
                norm_fx = _norm_cell_effects(cell.effects)
                changed = False
                new_fx: list[Effect | None] = []
                for fx in cell.effects:
                    if fx is not None and fx.code.upper() == jump_code and fx.param is not None:
                        if is_uge:
                            if fx.param > 0:
                                target = fx.param - 1
                                if target in old_to_new and old_to_new[target] != target:
                                    new_fx.append(Effect(fx.code, old_to_new[target] + 1))
                                    changed = True
                                    continue
                        else:
                            if fx.param in old_to_new and old_to_new[fx.param] != fx.param:
                                new_fx.append(Effect(fx.code, old_to_new[fx.param]))
                                changed = True
                                continue
                    new_fx.append(fx)
                if changed and norm_fx:
                    updated = cell.copy()
                    updated.effects = tuple(new_fx)
                    tr.set_cell(r, updated)


# ---------------------------------------------------------------------------
# Pass 2: Optional safe redundant-cell cleanup
# ---------------------------------------------------------------------------


def _collect_break_landing_rows(song: Song, sub: Subsong) -> set[int]:
    """Return non-zero row indices targeted by pattern-break commands in ``sub``."""
    fmt = song.FORMAT_NAME
    break_codes = _PATTERN_BREAK_CODES_BY_FORMAT.get(fmt, frozenset())
    if not break_codes:
        return set()
    landings: set[int] = set()
    seen: set[int] = set()
    for _, _, tr in sub.iter_unique_tracks():
        if id(tr) in seen:
            continue
        seen.add(id(tr))
        for _r, cell in tr.iter_nonempty():
            for fx in _nonnull_effects(cell.effects):
                if fx.code.upper() in break_codes and fx.param is not None and fx.param > 0:
                    if fmt == "uge":
                        landings.add(fx.param - 1)
                    else:
                        landings.add(fx.param)
    return landings


def _channels_with_vol_side_effects(song: Song, sub: Subsong) -> set[int]:
    """Return channels where writing the same volume value on a note-less row has hardware side effects."""
    fmt = song.FORMAT_NAME
    if fmt == "fur":
        from .formats.furnace.song import FurnaceSong

        if isinstance(song, FurnaceSong):
            unsafe: set[int] = set()
            cursor = 0
            for chip in song.chips:
                if chip.chip_id in _FUR_VOL_SIDE_EFFECT_CHIP_IDS:
                    for c in range(cursor, min(cursor + chip.channels, sub.n_channels)):
                        unsafe.add(c)
                cursor += chip.channels
            return unsafe
    if fmt == "dmf":
        from .formats.dmf.song import DMFSong
        from .formats.dmf.systems import DMF_SYSTEM_GB, DMF_SYSTEM_NES, DMF_SYSTEM_NES_FDS, DMF_SYSTEM_NES_VRC7

        if isinstance(song, DMFSong) and song.system_id in (
            DMF_SYSTEM_GB,
            DMF_SYSTEM_NES,
            DMF_SYSTEM_NES_FDS,
            DMF_SYSTEM_NES_VRC7,
        ):
            return set(range(sub.n_channels))
    return set()


def _strip_redundant_cells(song: Song) -> int:
    fmt = song.FORMAT_NAME
    cleaned = 0
    seen_tracks: set[int] = set()
    vol_mod_codes = _VOLUME_MOD_CODES_BY_FORMAT.get(fmt, frozenset())
    cont_vol_codes = _CONTINUOUS_VOL_FX_BY_FORMAT.get(fmt, frozenset())
    delay_codes = _DELAY_FX_BY_FORMAT.get(fmt, frozenset())
    has_volume = type(song).MIN_VOLUME is not None and type(song).MAX_VOLUME is not None
    vt2_cell_eo: dict[tuple[int, int, int], tuple[int, int | None]] = getattr(song, "cell_env_orn", {}) or {}

    for sub in song.subsongs:
        break_rows = _collect_break_landing_rows(song, sub)
        unsafe_vol_chs = _channels_with_vol_side_effects(song, sub)
        for ch_u, tid, tr in sub.iter_unique_tracks():
            if id(tr) in seen_tracks:
                continue
            seen_tracks.add(id(tr))

            # 1. Always safe: trim trailing None placeholders from cell.effects tuples.
            for r, cell in list(tr.iter_nonempty()):
                if cell.effects and cell.effects[-1] is None:
                    trimmed = list(cell.effects)
                    while trimmed and trimmed[-1] is None:
                        trimmed.pop()
                    updated = cell.copy()
                    updated.effects = tuple(trimmed)
                    tr.set_cell(r, updated)
                    cleaned += 1

            # 2. Safe redundant-volume stripping on note-less rows with no intervening break/note/slide/delay/hw-env.
            if not has_volume:
                continue
            if ch_u is not None and ch_u in unsafe_vol_chs:
                continue
            active_vol: int | None = None
            active_cont_vol: set[str] = set()
            for r in range(tr.n_rows):
                if r in break_rows:
                    active_vol = None
                    active_cont_vol.clear()
                cell_opt = tr._peek_fast(r)
                if cell_opt is None:
                    continue
                norm_fx = _nonnull_effects(cell_opt.effects)
                has_delay = any(
                    fx.code.upper() in delay_codes and (fx.param is None or fx.param > 0)
                    for fx in norm_fx
                )
                # Track continuous volume slides/tremolo across rows until explicitly stopped (param == 0).
                for fx in norm_fx:
                    code_u = fx.code.upper()
                    if code_u in cont_vol_codes:
                        if fx.param == 0:
                            active_cont_vol.discard(code_u)
                        else:
                            active_cont_vol.add(code_u)
                has_vol_mod = any(fx.code.upper() in vol_mod_codes for fx in norm_fx)

                if cell_opt.note or cell_opt.instrument is not None or norm_fx:
                    if cell_opt.note and cell_opt.note not in ("off", "cut", "release", "macro_release"):
                        # Note-on resets continuous slides only when no slide is on this row; be conservative!
                        if not any(fx.code.upper() in cont_vol_codes and fx.param != 0 for fx in norm_fx):
                            active_cont_vol.clear()
                    if (
                        cell_opt.volume is not None
                        and not has_vol_mod
                        and not has_delay
                        and not active_cont_vol
                        and cell_opt.note not in ("off", "cut", "release", "macro_release")
                    ):
                        active_vol = cell_opt.volume
                    else:
                        active_vol = None
                    continue
                # Pure volume-only cell (no note, no instrument, no effects)
                if cell_opt.volume is not None:
                    if fmt == "vt2" and ch_u is not None and (tid, r, ch_u) in vt2_cell_eo:
                        active_vol = None
                        continue
                    if active_cont_vol:
                        active_vol = None
                        continue
                    if active_vol is not None and cell_opt.volume == active_vol:
                        tr.set_cell(r, Cell())
                        cleaned += 1
                    else:
                        active_vol = cell_opt.volume

    return cleaned


# ---------------------------------------------------------------------------
# Pass 3: Identical track / pattern / chain / phrase deduplication
# ---------------------------------------------------------------------------


def _deduplicate_tracks(song: Song) -> int:
    fmt = song.FORMAT_NAME

    if fmt in ("vt2", "rad", "a2m"):
        return _dedup_whole_pattern_song(song)
    if fmt == "lsdj":
        return _dedup_lsdj(song)
    if fmt == "goattracker":
        return _dedup_goattracker(song)
    if fmt == "sf2":
        return _dedup_sf2(song)
    if fmt in ("ahx", "hvl", "uge"):
        return _dedup_shared_pool_song(song)
    if fmt == "arkos":
        return _dedup_arkos(song)
    return _dedup_per_channel_song(song)


def _dedup_per_channel_song(song: Song) -> int:
    deduped = 0
    for sub in song.subsongs:
        for ch in range(sub.n_channels):
            bank = sub.tracks[ch]
            used = sorted(set(sub.orders.channel_order(ch)))
            fp_to_canon: dict[Any, int] = {}
            remap: dict[int, int] = {}
            for tid in used:
                tr = bank.get(tid)
                fp = _track_fingerprint(tr, sub.n_rows)
                if fp in fp_to_canon:
                    remap[tid] = fp_to_canon[fp]
                    deduped += 1
                else:
                    fp_to_canon[fp] = tid
            if remap:
                for o in range(sub.n_orders):
                    cur = sub.orders.get(o, ch)
                    if cur in remap:
                        sub.orders.set(o, ch, remap[cur])
    return deduped


def _dedup_shared_pool_song(song: Song) -> int:
    fmt = song.FORMAT_NAME
    raw_vols: dict[tuple[int, int], int] = getattr(song, "_raw_cell_volumes", {}) or {}
    deduped = 0
    seen_pools: set[int] = set()

    for sub in song.subsongs:
        pool = sub.tracks[0]
        if id(pool) in seen_pools:
            continue
        seen_pools.add(id(pool))

        # Gather all subsongs sharing this pool.
        peers = [s for s in song.subsongs if s.tracks[0] is pool]
        used: set[int] = set()
        for s in peers:
            for row in s.orders:
                used.update(row)

        fp_to_canon: dict[Any, int] = {}
        # On AHX/HVL, track 0 is the canonical immutable empty track.
        if fmt in ("ahx", "hvl") and 0 in pool:
            fp_to_canon[_track_fingerprint(pool[0], sub.n_rows)] = 0

        remap: dict[int, int] = {}
        for tid in sorted(used):
            if fmt in ("ahx", "hvl") and tid == 0:
                continue
            tr = pool.get(tid)
            base_fp = _track_fingerprint(tr, sub.n_rows)
            if fmt == "uge" and raw_vols:
                vol_fp = tuple(sorted((r, v) for (pid, r), v in raw_vols.items() if pid == tid))
                fp: Any = (base_fp, vol_fp)
            else:
                fp = base_fp
            if fp in fp_to_canon:
                remap[tid] = fp_to_canon[fp]
                deduped += 1
            else:
                fp_to_canon[fp] = tid

        if remap:
            seen_orders: set[int] = set()
            for s in peers:
                if id(s.orders) in seen_orders:
                    continue
                seen_orders.add(id(s.orders))
                for o in range(s.n_orders):
                    for ch in range(s.n_channels):
                        cur = s.orders.get(o, ch)
                        if cur in remap:
                            s.orders.set(o, ch, remap[cur])

    return deduped


def _dedup_whole_pattern_song(song: Song) -> int:
    fmt = song.FORMAT_NAME
    sub = song.subsongs[0]
    order_jumps: dict[int, int] = getattr(song, "order_jumps", {}) or {}
    used_pats: set[int] = set()
    for o in range(sub.n_orders):
        if o in order_jumps:
            continue
        used_pats.add(sub.orders.get(o, 0))

    fp_to_canon: dict[Any, int] = {}
    remap: dict[int, int] = {}
    deduped = 0

    for pat in sorted(used_pats):
        ch_fps = tuple(_track_fingerprint(sub.tracks[ch].get(pat), sub.n_rows) for ch in range(sub.n_channels))
        extra: Any = None
        if fmt == "vt2":
            from .formats.vt2.song import VT2Song

            if isinstance(song, VT2Song):
                en = tuple(sorted(song.pattern_env_noise.get(pat, {}).items()))
                eo = tuple(sorted((r, ch, val) for (p, r, ch), val in song.cell_env_orn.items() if p == pat))
                extra = (en, eo)
        elif fmt == "rad":
            from .formats.rad.song import RADSong

            if isinstance(song, RADSong):
                extra = tuple(sorted(song.retrigger_cells.get(pat, ())))
        elif fmt == "a2m":
            from .formats.a2m.song import A2MSong

            if isinstance(song, A2MSong):
                extra = tuple(sorted(song.fixed_note_cells.get(pat, ())))
        fp = (ch_fps, extra)
        if fp in fp_to_canon:
            remap[pat] = fp_to_canon[fp]
            deduped += 1
        else:
            fp_to_canon[fp] = pat

    if remap:
        for o in range(sub.n_orders):
            if o in order_jumps:
                continue
            cur = sub.orders.get(o, 0)
            if cur in remap:
                new_p = remap[cur]
                for ch in range(sub.n_channels):
                    sub.orders.set(o, ch, new_p)

    return deduped


def _dedup_goattracker(song: Song) -> int:
    from .formats.goattracker.song import GoatTrackerSong

    if not isinstance(song, GoatTrackerSong):
        return 0
    pool = song._shared_pool()
    used: set[int] = set()
    for sub_ols in song.order_lists:
        for ol in sub_ols:
            for step in ol.steps:
                used.add(step.pattern)

    fp_to_canon: dict[Any, int] = {}
    remap: dict[int, int] = {}
    deduped = 0
    for pid in sorted(used):
        tr = pool.get(pid)
        fp = _track_fingerprint(tr, song.subsongs[0].n_rows)
        if fp in fp_to_canon:
            remap[pid] = fp_to_canon[fp]
            deduped += 1
        else:
            fp_to_canon[fp] = pid

    if remap:
        seen_steps: set[int] = set()
        for s_idx, sub_ols in enumerate(song.order_lists):
            for ol in sub_ols:
                for step in ol.steps:
                    if id(step) not in seen_steps:
                        seen_steps.add(id(step))
                        if step.pattern in remap:
                            step.pattern = remap[step.pattern]
            song.sync_orders_from_order_lists(subsong=s_idx)

    return deduped


def _dedup_sf2(song: Song) -> int:
    from .formats.sf2.song import SF2Song

    if not isinstance(song, SF2Song):
        return 0
    pool = song.sequences
    used: set[int] = set()
    for sub_ols in song.order_lists:
        for ol in sub_ols:
            for step in ol.steps:
                used.add(step.sequence)

    fp_to_canon: dict[Any, int] = {}
    remap: dict[int, int] = {}
    deduped = 0
    for sid in sorted(used):
        tr = pool.get(sid)
        fp = _track_fingerprint(tr, song.subsongs[0].n_rows)
        if fp in fp_to_canon:
            remap[sid] = fp_to_canon[fp]
            deduped += 1
        else:
            fp_to_canon[fp] = sid

    if remap:
        seen_steps: set[int] = set()
        for s_idx, sub_ols in enumerate(song.order_lists):
            for ol in sub_ols:
                for step in ol.steps:
                    if id(step) not in seen_steps:
                        seen_steps.add(id(step))
                        if step.sequence in remap:
                            step.sequence = remap[step.sequence]
            song.sync_orders_from_order_lists(subsong=s_idx)
        song._orig_ol_snapshots.clear()

    return deduped


def _dedup_lsdj(song: Song) -> int:
    from .formats.lsdj.song import LSDJSong

    if not isinstance(song, LSDJSong):
        return 0
    deduped = 0
    for proj_idx, proj in enumerate(song._projects):
        # 1. Collect active chains and phrases referenced from song_chains.
        active_chains: set[int] = set()
        for row in proj.song_chains:
            for cid in row:
                if cid is not None:
                    active_chains.add(cid)
        active_phrases: set[int] = set()
        for cid in active_chains:
            for st in proj.chains[cid].active_steps():
                if st.phrase is not None:
                    active_phrases.add(st.phrase)

        # Deduplicate identical active phrases.
        p_fp_to_canon: dict[Any, int] = {}
        p_remap: dict[int, int] = {}
        for pid in sorted(active_phrases):
            fp = _track_fingerprint(proj.phrases.get(pid), 16)
            if fp in p_fp_to_canon:
                p_remap[pid] = p_fp_to_canon[fp]
                deduped += 1
            else:
                p_fp_to_canon[fp] = pid
        if p_remap:
            for cid in active_chains:
                for st in proj.chains[cid].steps:
                    if st.phrase is not None and st.phrase in p_remap:
                        st.phrase = p_remap[st.phrase]

        # 2. Deduplicate identical active chains.
        c_fp_to_canon: dict[Any, int] = {}
        c_remap: dict[int, int] = {}
        for cid in sorted(active_chains):
            cfp = tuple((st.phrase, st.transpose) for st in proj.chains[cid].steps)
            if cfp in c_fp_to_canon:
                c_remap[cid] = c_fp_to_canon[cfp]
                deduped += 1
            else:
                c_fp_to_canon[cfp] = cid
        if c_remap:
            for r in range(len(proj.song_chains)):
                for ch in range(4):
                    cur = proj.song_chains[r][ch]
                    if cur is not None and cur in c_remap:
                        proj.song_chains[r][ch] = c_remap[cur]

        if p_remap or c_remap:
            song.sync_orders(subsong=proj_idx)

    return deduped


def _dedup_arkos(song: Song) -> int:
    from .formats.arkos.instruments import ArkosSpecialTrack, ArkosSubsong
    from .formats.arkos.song import ArkosSong

    if not isinstance(song, ArkosSong):
        return 0
    deduped = _dedup_per_channel_song(song)

    # Also deduplicate identical speed_tracks & event_tracks per ArkosSubsong and prune unused ones.
    for sub in song.subsongs:
        if not isinstance(sub, ArkosSubsong):
            continue
        used_sp = {pat.speed_track_index for pat in sub.patterns}
        sp_fp_to_canon: dict[tuple[tuple[int, int], ...], int] = {}
        sp_remap: dict[int, int] = {}
        for sp_idx in sorted(used_sp):
            st = sub.speed_tracks.get(sp_idx)
            fp = tuple(sorted(st.cells.items())) if st is not None else ()
            if fp in sp_fp_to_canon:
                sp_remap[sp_idx] = sp_fp_to_canon[fp]
            else:
                sp_fp_to_canon[fp] = sp_idx
        if sp_remap:
            for pat in sub.patterns:
                if pat.speed_track_index in sp_remap:
                    pat.speed_track_index = sp_remap[pat.speed_track_index]
        # Prune unreferenced speed_tracks (keeping index 0 if referenced or empty fallback).
        live_sp = {pat.speed_track_index for pat in sub.patterns}
        if not live_sp:
            live_sp = {0}
        new_sp_remap = {old: new for new, old in enumerate(sorted(live_sp))}
        new_sp: dict[int, ArkosSpecialTrack] = {}
        for old, new in new_sp_remap.items():
            tr = sub.speed_tracks.get(old)
            if tr is not None and tr.cells:
                new_sp[new] = ArkosSpecialTrack(index=new, cells=dict(tr.cells))
        sub.speed_tracks = new_sp
        for pat in sub.patterns:
            pat.speed_track_index = new_sp_remap.get(pat.speed_track_index, 0)

        used_ev = {pat.event_track_index for pat in sub.patterns}
        ev_fp_to_canon: dict[tuple[tuple[int, int], ...], int] = {}
        ev_remap: dict[int, int] = {}
        for ev_idx in sorted(used_ev):
            et = sub.event_tracks.get(ev_idx)
            fp = tuple(sorted(et.cells.items())) if et is not None else ()
            if fp in ev_fp_to_canon:
                ev_remap[ev_idx] = ev_fp_to_canon[fp]
            else:
                ev_fp_to_canon[fp] = ev_idx
        if ev_remap:
            for pat in sub.patterns:
                if pat.event_track_index in ev_remap:
                    pat.event_track_index = ev_remap[pat.event_track_index]
        live_ev = {pat.event_track_index for pat in sub.patterns}
        if not live_ev:
            live_ev = {0}
        new_ev_remap = {old: new for new, old in enumerate(sorted(live_ev))}
        new_ev: dict[int, ArkosSpecialTrack] = {}
        for old, new in new_ev_remap.items():
            tr = sub.event_tracks.get(old)
            if tr is not None and tr.cells:
                new_ev[new] = ArkosSpecialTrack(index=new, cells=dict(tr.cells))
        sub.event_tracks = new_ev
        for pat in sub.patterns:
            pat.event_track_index = new_ev_remap.get(pat.event_track_index, 0)

    return deduped


# ---------------------------------------------------------------------------
# Pass 4 & 5: Unused tracks and unused instruments
# ---------------------------------------------------------------------------


def _prune_unused_tracks(song: Song) -> int:
    before = _count_unique_tracks(song)
    seen_pools: set[int] = set()
    for s_idx, sub in enumerate(song.subsongs):
        if sub.shared_track_pool:
            pid = id(sub.tracks[0])
            if pid in seen_pools:
                continue
            seen_pools.add(pid)
        song.remove_unused_tracks(subsong=s_idx)
    after = _count_unique_tracks(song)
    return max(0, before - after)


def _normalize_btm_exported_instrument(exp: Any) -> Any:
    """Return a normalized copy of an exported BTMInstrument with property/sample slot indices zeroed."""
    from .formats.bambootracker.instruments import (
        BTM_INST_ADPCM,
        BTM_INST_DRUMKIT,
        BTM_INST_FM,
        BTM_INST_SSG,
        BTMProperties,
        PROP_ADPCM_ARPEGGIO,
        PROP_ADPCM_ENVELOPE,
        PROP_ADPCM_PAN,
        PROP_ADPCM_PITCH,
        PROP_FM_ARPEGGIO,
        PROP_FM_OPSEQ_START,
        PROP_FM_PAN,
        PROP_FM_PITCH,
        PROP_SSG_ARPEGGIO,
        PROP_SSG_ENVELOPE,
        PROP_SSG_PITCH,
        PROP_SSG_TONE_NOISE,
        PROP_SSG_WAVEFORM,
    )

    norm = _copy.deepcopy(exp)
    norm.index = 0
    old_props = norm.embedded_properties
    new_props = BTMProperties()

    if norm.inst_type == BTM_INST_FM:
        if old_props is not None and norm.env_idx in old_props.fm_envelopes:
            env = _copy.deepcopy(old_props.fm_envelopes[norm.env_idx])
            env.index = 0
            new_props.fm_envelopes[0] = env
        norm.env_idx = 0
        if norm.lfo_enabled and old_props is not None and norm.lfo_idx in old_props.fm_lfos:
            lfo = _copy.deepcopy(old_props.fm_lfos[norm.lfo_idx])
            lfo.index = 0
            new_props.fm_lfos[0] = lfo
        norm.lfo_idx = 0
        for op_i in range(38):
            if norm.opseq_enabled[op_i] and old_props is not None:
                key = (PROP_FM_OPSEQ_START + op_i, norm.opseq_idx[op_i])
                if key in old_props.sequences:
                    sq = _copy.deepcopy(old_props.sequences[key])
                    sq.index = 0
                    new_props.sequences[(PROP_FM_OPSEQ_START + op_i, 0)] = sq
            norm.opseq_idx[op_i] = 0
        arp_map: dict[int, int] = {}
        pitch_map: dict[int, int] = {}
        for slot in range(5):
            if norm.arp_enabled[slot] and old_props is not None:
                old_a = norm.arp_idx[slot]
                if old_a not in arp_map:
                    new_a = len(arp_map)
                    arp_map[old_a] = new_a
                    if (PROP_FM_ARPEGGIO, old_a) in old_props.sequences:
                        sq = _copy.deepcopy(old_props.sequences[(PROP_FM_ARPEGGIO, old_a)])
                        sq.index = new_a
                        new_props.sequences[(PROP_FM_ARPEGGIO, new_a)] = sq
                norm.arp_idx[slot] = arp_map[old_a]
            else:
                norm.arp_idx[slot] = 0
            if norm.pitch_enabled[slot] and old_props is not None:
                old_p = norm.pitch_idx[slot]
                if old_p not in pitch_map:
                    new_p = len(pitch_map)
                    pitch_map[old_p] = new_p
                    if (PROP_FM_PITCH, old_p) in old_props.sequences:
                        sq = _copy.deepcopy(old_props.sequences[(PROP_FM_PITCH, old_p)])
                        sq.index = new_p
                        new_props.sequences[(PROP_FM_PITCH, new_p)] = sq
                norm.pitch_idx[slot] = pitch_map[old_p]
            else:
                norm.pitch_idx[slot] = 0
        if norm.pan_enabled and old_props is not None and (PROP_FM_PAN, norm.pan_idx) in old_props.sequences:
            sq = _copy.deepcopy(old_props.sequences[(PROP_FM_PAN, norm.pan_idx)])
            sq.index = 0
            new_props.sequences[(PROP_FM_PAN, 0)] = sq
        norm.pan_idx = 0
    elif norm.inst_type == BTM_INST_SSG:
        for attr_en, pid, attr_idx in (
            ("ssg_wave_enabled", PROP_SSG_WAVEFORM, "ssg_wave_idx"),
            ("ssg_tn_enabled", PROP_SSG_TONE_NOISE, "ssg_tn_idx"),
            ("ssg_env_enabled", PROP_SSG_ENVELOPE, "ssg_env_idx"),
            ("ssg_arp_enabled", PROP_SSG_ARPEGGIO, "ssg_arp_idx"),
            ("ssg_pitch_enabled", PROP_SSG_PITCH, "ssg_pitch_idx"),
        ):
            if getattr(norm, attr_en) and old_props is not None:
                old_si = getattr(norm, attr_idx)
                if (pid, old_si) in old_props.sequences:
                    sq = _copy.deepcopy(old_props.sequences[(pid, old_si)])
                    sq.index = 0
                    new_props.sequences[(pid, 0)] = sq
            setattr(norm, attr_idx, 0)
    elif norm.inst_type == BTM_INST_ADPCM:
        norm.adpcm_sample_idx = 0
        if norm.embedded_samples:
            norm.embedded_samples[0].index = 0
        for attr_en, pid, attr_idx in (
            ("adpcm_env_enabled", PROP_ADPCM_ENVELOPE, "adpcm_env_idx"),
            ("adpcm_arp_enabled", PROP_ADPCM_ARPEGGIO, "adpcm_arp_idx"),
            ("adpcm_pitch_enabled", PROP_ADPCM_PITCH, "adpcm_pitch_idx"),
            ("adpcm_pan_enabled", PROP_ADPCM_PAN, "adpcm_pan_idx"),
        ):
            if getattr(norm, attr_en) and old_props is not None:
                old_si = getattr(norm, attr_idx)
                if (pid, old_si) in old_props.sequences:
                    sq = _copy.deepcopy(old_props.sequences[(pid, old_si)])
                    sq.index = 0
                    new_props.sequences[(pid, 0)] = sq
            setattr(norm, attr_idx, 0)
    elif norm.inst_type == BTM_INST_DRUMKIT:
        smp_by_idx = {s.index: s for s in norm.embedded_samples}
        s_map: dict[int, int] = {}
        new_smps = []
        for entry in norm.drumkit:
            old_si = entry.sample_idx
            if old_si not in s_map:
                new_si = len(s_map)
                s_map[old_si] = new_si
                if old_si in smp_by_idx:
                    sc = _copy.deepcopy(smp_by_idx[old_si])
                    sc.index = new_si
                    new_smps.append(sc)
            entry.sample_idx = s_map[old_si]
        norm.embedded_samples = new_smps

    norm.embedded_properties = new_props
    return norm


def _deduplicate_instruments(song: Song) -> int:
    """Merge exact-content duplicate instrument definitions and remap pattern references."""
    fmt = song.FORMAT_NAME

    if fmt == "uge":
        from .formats.uge.instruments import UGE_INSTRUMENTS_PER_BANK
        from .formats.uge.song import UGESong

        if not isinstance(song, UGESong):
            return 0
        sub = song.subsongs[0]
        pool = sub.tracks[0]
        # UGE shares a single track pool across all 4 channels! Compute referenced TIDs strictly per bank
        # from sub.orders, and copy-on-write clone any TID shared across different channel banks before remapping!
        bank_specs = (
            (song._duty_instruments, (0, 1)),
            (song._wave_instruments, (2,)),
            (song._noise_instruments, (3,)),
        )
        deduped = 0
        for bank_idx, (bank, channels) in enumerate(bank_specs):
            bank_tids: set[int] = {
                sub.orders.get(o, ch)
                for o in range(sub.n_orders)
                for ch in channels
            }
            other_channels = tuple(c for bi, (_b, chs) in enumerate(bank_specs) if bi != bank_idx for c in chs)
            other_tids: set[int] = {
                sub.orders.get(o, ch)
                for o in range(sub.n_orders)
                for ch in other_channels
            }
            used: set[int] = set()
            for tid in bank_tids:
                tr = pool.get(tid)
                if tr is None:
                    continue
                for _, cell in tr.iter_nonempty():
                    if cell.instrument is not None and 0 <= cell.instrument < UGE_INSTRUMENTS_PER_BANK:
                        used.add(cell.instrument)
            canon_by_idx: list[int] = []
            remap: dict[int, int] = {}
            for idx in sorted(used):
                inst = bank[idx]
                match = next((c for c in canon_by_idx if bank[c] == inst), None)
                if match is not None:
                    remap[idx] = match
                else:
                    canon_by_idx.append(idx)
            if remap:
                deduped += len(remap)
                all_used_tids = set(pool) | {
                    sub.orders.get(o, ch) for o in range(sub.n_orders) for ch in range(4)
                }
                for tid in sorted(bank_tids):
                    tr = pool.get(tid)
                    if tr is None:
                        continue
                    needs_edit = any(
                        cell.instrument is not None and cell.instrument in remap
                        for _, cell in tr.iter_nonempty()
                    )
                    if not needs_edit:
                        continue
                    target_tr = tr
                    if tid in other_tids:
                        # Copy-on-write clone so remapping this bank NEVER corrupts another channel bank!
                        free_tid = next((i for i in range(max(all_used_tids, default=0) + 2) if i not in all_used_tids), None)
                        assert free_tid is not None
                        cloned = tr.copy()
                        pool[free_tid] = cloned
                        all_used_tids.add(free_tid)
                        for o in range(sub.n_orders):
                            for ch in channels:
                                if sub.orders.get(o, ch) == tid:
                                    sub.orders.set(o, ch, free_tid)
                        target_tr = cloned
                    for r, cell in list(target_tr.iter_nonempty()):
                        if cell.instrument is not None and cell.instrument in remap:
                            upd = cell.copy()
                            upd.instrument = remap[cell.instrument]
                            target_tr.set_cell(r, upd)
        return deduped

    if fmt == "lsdj":
        from .formats.lsdj.song import LSDJSong

        if not isinstance(song, LSDJSong):
            return 0
        deduped = 0
        for proj in song._projects:
            used_p: set[int] = set()
            for tr in proj.phrases.values():
                for _, cell in tr.iter_nonempty():
                    if cell.instrument is not None and 0 <= cell.instrument < len(proj.instruments):
                        used_p.add(cell.instrument)
            canon_list: list[int] = []
            remap_p: dict[int, int] = {}
            for idx in sorted(used_p):
                l_inst = proj.instruments[idx]
                if not l_inst.allocated:
                    continue
                match = next((c for c in canon_list if proj.instruments[c] == l_inst), None)
                if match is not None:
                    remap_p[idx] = match
                else:
                    canon_list.append(idx)
            if remap_p:
                deduped += len(remap_p)
                for tr in proj.phrases.values():
                    for r, cell in list(tr.iter_nonempty()):
                        if cell.instrument is not None and cell.instrument in remap_p:
                            upd = cell.copy()
                            upd.instrument = remap_p[cell.instrument]
                            tr.set_cell(r, upd)
        return deduped

    if fmt == "vt2":
        from .formats.vt2.song import VT2Song

        if not isinstance(song, VT2Song):
            return 0
        used_v = set(song.get_used_instruments(scope="all", order="sorted"))
        seen_v: dict[tuple[Any, ...], int] = {}
        remap_v: dict[int, int] = {}
        for smp in sorted(song.instruments, key=lambda s: s.index):
            slot0 = smp.index - 1
            if slot0 not in used_v or _vt2_sample_is_blank(smp):
                continue
            key_v = (
                smp.loop,
                tuple(
                    (
                        ln.tone,
                        ln.noise,
                        ln.envelope,
                        ln.tone_shift,
                        ln.tone_accum,
                        ln.noise_or_env_shift,
                        ln.noise_or_env_accum,
                        ln.volume,
                        ln.volume_slide,
                    )
                    for ln in smp.lines
                ),
            )
            if key_v in seen_v:
                remap_v[slot0] = seen_v[key_v]
            else:
                seen_v[key_v] = slot0
        if remap_v:
            song._remap_track_instruments(lambda ins: remap_v.get(ins, ins))
        return len(remap_v)

    if fmt == "ftm":
        from .formats.famitracker.song import FTMSong

        if not isinstance(song, FTMSong):
            return 0
        used_f = set(song.get_used_instruments(scope="all", order="sorted"))
        canon_f: list[tuple[int, Any]] = []
        remap_f: dict[int, int] = {}
        for ins in sorted(song.instruments, key=lambda i: i.index):
            if ins.index not in used_f:
                continue
            probe = _copy.deepcopy(ins)
            probe.index = 0
            probe.sequences = [(en, s_i if en else 0) for en, s_i in probe.sequences]
            match = next((ci for ci, cp in canon_f if cp == probe), None)
            if match is not None:
                remap_f[ins.index] = match
            else:
                canon_f.append((ins.index, probe))
        if remap_f:
            song._remap_track_instruments(lambda ins: remap_f.get(ins, ins))
        return len(remap_f)

    if fmt == "btm":
        from .formats.bambootracker.song import BambooTrackerSong

        if not isinstance(song, BambooTrackerSong):
            return 0
        used_b = set(song.get_used_instruments(scope="all", order="sorted"))
        canon_b: list[tuple[int, Any]] = []
        remap_b: dict[int, int] = {}
        for b_ins in sorted(song.instruments, key=lambda i: i.index):
            if b_ins.index not in used_b:
                continue
            try:
                exp = _normalize_btm_exported_instrument(song.export_instrument(b_ins.index))
            except Exception:
                continue
            match = next((ci for ci, ce in canon_b if ce == exp), None)
            if match is not None:
                remap_b[b_ins.index] = match
            else:
                canon_b.append((b_ins.index, exp))
        if remap_b:
            song._remap_track_instruments(lambda ins: remap_b.get(ins, ins))
        return len(remap_b)

    if fmt == "rad":
        from .formats.rad.song import RADSong

        if not isinstance(song, RADSong):
            return 0
        used_r = set(song.get_used_instruments(scope="all", order="sorted"))
        canon_r: list[tuple[int, Any]] = []
        remap_r: dict[int, int] = {}
        for r_ins in sorted(song.instruments, key=lambda i: i.index):
            slot0 = r_ins.index - 1
            if slot0 not in used_r:
                continue
            r_probe = _copy.deepcopy(r_ins)
            r_probe.index = 1
            match = next((ci for ci, cp in canon_r if cp == r_probe), None)
            if match is not None:
                remap_r[slot0] = match
            else:
                canon_r.append((slot0, r_probe))
        if remap_r:
            song._remap_track_instruments(lambda ins: remap_r.get(ins, ins))
        return len(remap_r)

    # Standard 0-based list formats: fur, dmf, ahx, hvl, arkos, goattracker, a2m
    skip_slots: set[int] = set()
    if fmt == "arkos":
        skip_slots.add(0)  # Reserved RST slot
    elif fmt == "goattracker":
        skip_slots.add(62)  # Reserved tempo override slot (1-based 63)
    elif fmt == "a2m":
        from .formats.a2m.song import A2MSong

        if isinstance(song, A2MSong):
            if song.flag_4op != 0:
                return 0
            skip_slots.update(range(song.n_channels))

    used_std = set(song.get_used_instruments(scope="all", order="sorted"))
    canon_std: list[int] = []
    remap_std: dict[int, int] = {}
    for idx in sorted(used_std):
        if idx in skip_slots or not (0 <= idx < len(song.instruments)):
            continue
        std_inst = song.instruments[idx]
        match = next((c for c in canon_std if song.instruments[c] == std_inst), None)
        if match is not None:
            remap_std[idx] = match
        else:
            canon_std.append(idx)
    if remap_std:
        song._remap_track_instruments(lambda ins: remap_std.get(ins, ins))
        if fmt == "arkos":
            from .formats.arkos.instruments import ArkosSubsong

            for sub in song.subsongs:
                if isinstance(sub, ArkosSubsong):
                    for et in sub.event_tracks.values():
                        for r, val in list(et.cells.items()):
                            if val in remap_std:
                                et.cells[r] = remap_std[val]
    return len(remap_std)


def _prune_unused_instruments(song: Song) -> int:
    fmt = song.FORMAT_NAME
    before = _count_active_instruments(song)
    if fmt == "lsdj":
        from .formats.lsdj.song import LSDJSong

        if isinstance(song, LSDJSong):
            saved_cur = song.current_subsong
            try:
                for idx in range(len(song._projects)):
                    song.current_subsong = idx
                    song.remove_unused_instruments()
            finally:
                song.current_subsong = saved_cur
            after = _count_active_instruments(song)
            return max(0, before - after)
    if fmt == "a2m":
        from .formats.a2m.song import A2MSong

        if isinstance(song, A2MSong):
            song.remove_unused_instruments(preserve_voice_table=True)
            after = _count_active_instruments(song)
            return max(0, before - after)
    if fmt == "rad":
        from .formats.rad.song import RADSong

        if isinstance(song, RADSong):
            # Avoid silently renumbering sparse RAD slots when no instrument is actually unused.
            used = set(song.get_used_instruments(scope="order", order="sorted"))
            if all((ins.index - 1) in used for ins in song.instruments):
                return 0
    song.remove_unused_instruments()
    after = _count_active_instruments(song)
    return max(0, before - after)


# ---------------------------------------------------------------------------
# Pass 6: Unused wavetables, samples, and sequences (format-safe)
# ---------------------------------------------------------------------------


def _has_pattern_effect_codes(song: Song, codes: frozenset[str]) -> bool:
    seen: set[int] = set()
    for sub in song.subsongs:
        for _, _, tr in sub.iter_unique_tracks():
            if id(tr) in seen:
                continue
            seen.add(id(tr))
            for _r, cell in tr.iter_nonempty():
                for fx in _nonnull_effects(cell.effects):
                    if fx.code.upper() in codes:
                        return True
    return False


def _prune_unused_assets(song: Song) -> tuple[int, int, int]:
    """Prune unreferenced wavetables, samples, and sequences/tables; return ``(waves, samples, sequences)``."""
    fmt = song.FORMAT_NAME
    if fmt == "fur":
        w, s = _prune_furnace_assets(song)
        return w, s, 0
    if fmt == "dmf":
        w, s = _prune_dmf_assets(song)
        return w, s, 0
    if fmt == "ftm":
        return _prune_ftm_assets(song)
    if fmt == "btm":
        return _prune_btm_assets(song)
    if fmt == "goattracker":
        return 0, 0, _prune_gt2_tables(song)
    return 0, 0, 0


def _prune_furnace_assets(song: Song) -> tuple[int, int]:
    from .formats.furnace.song import FurnaceSong
    from .lint.general import _collect_referenced_samples

    if not isinstance(song, FurnaceSong):
        return 0, 0
    # Conservative guard: if any instrument has opaque raw_features or legacy_raw, don't remap wavetable/sample tables.
    if any(inst.raw_features or inst.legacy_raw is not None for inst in song.instruments):
        return 0, 0

    waves_removed = 0
    samples_removed = 0

    # Wavetables (skip if pattern effect 10xx dynamically selects waveforms)
    if song.wavetables and not _has_pattern_effect_codes(song, frozenset({"10"})):
        n_w = len(song.wavetables)
        used_w: set[int] = set()
        has_wave_chip = any(c.chip_id in _FUR_WAVETABLE_CHIP_IDS for c in song.chips)
        if has_wave_chip and not song.instruments:
            used_w.add(0)
        for inst in song.instruments:
            inst_has_explicit_wave = False
            if inst.wave_synth is not None:
                inst_has_explicit_wave = True
                if 0 <= inst.wave_synth.wave1 < n_w:
                    used_w.add(inst.wave_synth.wave1)
                if 0 <= inst.wave_synth.wave2 < n_w:
                    used_w.add(inst.wave_synth.wave2)
            if inst.n163 is not None and 0 <= inst.n163.wave < n_w:
                inst_has_explicit_wave = True
                used_w.add(inst.n163.wave)
            for m in inst.macros:
                if m.code == 3:  # Furnace macro code 3 == Wave (NOT 2 == Duty/Noise!)
                    inst_has_explicit_wave = True
                    for v in m.data:
                        if 0 <= v < n_w:
                            used_w.add(v)
            if not inst_has_explicit_wave and (has_wave_chip or inst.type in _FUR_WAVETABLE_INST_TYPES):
                # Wavetable chips/instruments implicitly default to wavetable 0 when no wave macro is set.
                used_w.add(0)
        if len(used_w) < n_w:
            kept_w = sorted(used_w)
            w_remap = {old: new for new, old in enumerate(kept_w)}
            song.wavetables = [song.wavetables[i] for i in kept_w]
            for inst in song.instruments:
                if inst.wave_synth is not None:
                    if inst.wave_synth.wave1 in w_remap:
                        inst.wave_synth.wave1 = w_remap[inst.wave_synth.wave1]
                    if inst.wave_synth.wave2 in w_remap:
                        inst.wave_synth.wave2 = w_remap[inst.wave_synth.wave2]
                if inst.n163 is not None and inst.n163.wave in w_remap:
                    inst.n163.wave = w_remap[inst.n163.wave]
                for m in inst.macros:
                    if m.code == 3:
                        m.data = [w_remap.get(v, v) for v in m.data]
            waves_removed = n_w - len(kept_w)

    # Samples (skip if pattern effect 17xx dynamically selects sample/DAC/ZX Beeper mode)
    if song.samples and not _has_pattern_effect_codes(song, frozenset({"17"})):
        n_s = len(song.samples)
        used_s_raw, has_opaque = _collect_referenced_samples(song)
        if not has_opaque:
            used_s = {idx for idx in used_s_raw if 0 <= idx < n_s}
            if len(used_s) < n_s:
                kept_s = sorted(used_s)
                s_remap = {old: new for new, old in enumerate(kept_s)}
                song.samples = [song.samples[i] for i in kept_s]
                for inst in song.instruments:
                    sm = inst.sample_map
                    if sm is not None:
                        if sm.init_sample in s_remap:
                            sm.init_sample = s_remap[sm.init_sample]
                        if sm.sample_map:
                            sm.sample_map = [
                                (note, s_remap.get(smp_idx, smp_idx))
                                for note, smp_idx in sm.sample_map
                            ]
                    for m in inst.macros:
                        if m.code == 10:  # sample macro
                            m.data = [s_remap.get(v, v) for v in m.data]
                samples_removed = n_s - len(kept_s)

    return waves_removed, samples_removed


def _prune_btm_assets(song: Song) -> tuple[int, int, int]:
    from .formats.bambootracker.instruments import (
        BTM_INST_ADPCM,
        BTM_INST_DRUMKIT,
        BTM_INST_FM,
        BTM_INST_SSG,
        PROP_ADPCM_ARPEGGIO,
        PROP_ADPCM_ENVELOPE,
        PROP_ADPCM_PAN,
        PROP_ADPCM_PITCH,
        PROP_FM_ARPEGGIO,
        PROP_FM_OPSEQ_START,
        PROP_FM_PAN,
        PROP_FM_PITCH,
        PROP_SSG_ARPEGGIO,
        PROP_SSG_ENVELOPE,
        PROP_SSG_PITCH,
        PROP_SSG_TONE_NOISE,
        PROP_SSG_WAVEFORM,
    )
    from .formats.bambootracker.song import BambooTrackerSong

    if not isinstance(song, BambooTrackerSong):
        return 0, 0, 0

    samples_removed = 0
    if song.samples:
        used_s: set[int] = set()
        for inst in song.instruments:
            if inst.inst_type == BTM_INST_ADPCM:
                used_s.add(inst.adpcm_sample_idx)
            elif inst.inst_type == BTM_INST_DRUMKIT:
                for entry in inst.drumkit:
                    used_s.add(entry.sample_idx)
        before = len(song.samples)
        kept = sorted((s for s in song.samples if s.index in used_s), key=lambda s: s.index)
        if len(kept) < before:
            s_remap: dict[int, int] = {}
            for new_i, smp in enumerate(kept):
                s_remap[smp.index] = new_i
                smp.index = new_i
            song.samples = kept
            for inst in song.instruments:
                if inst.inst_type == BTM_INST_ADPCM and inst.adpcm_sample_idx in s_remap:
                    inst.adpcm_sample_idx = s_remap[inst.adpcm_sample_idx]
                elif inst.inst_type == BTM_INST_DRUMKIT:
                    for entry in inst.drumkit:
                        if entry.sample_idx in s_remap:
                            entry.sample_idx = s_remap[entry.sample_idx]
            samples_removed = before - len(kept)

    # Prune unreferenced BTMProperties (fm_envelopes, fm_lfos, sequences)
    props = song.properties
    used_envs: set[int] = set()
    used_lfos: set[int] = set()
    used_seqs: set[tuple[int, int]] = set()
    for inst in song.instruments:
        if inst.inst_type == BTM_INST_FM:
            used_envs.add(inst.env_idx)
            if inst.lfo_enabled:
                used_lfos.add(inst.lfo_idx)
            for op_i in range(min(38, len(inst.opseq_enabled), len(inst.opseq_idx))):
                if inst.opseq_enabled[op_i]:
                    used_seqs.add((PROP_FM_OPSEQ_START + op_i, inst.opseq_idx[op_i]))
            for slot in range(min(5, len(inst.arp_enabled), len(inst.arp_idx))):
                if inst.arp_enabled[slot]:
                    used_seqs.add((PROP_FM_ARPEGGIO, inst.arp_idx[slot]))
            for slot in range(min(5, len(inst.pitch_enabled), len(inst.pitch_idx))):
                if inst.pitch_enabled[slot]:
                    used_seqs.add((PROP_FM_PITCH, inst.pitch_idx[slot]))
            if inst.pan_enabled:
                used_seqs.add((PROP_FM_PAN, inst.pan_idx))
        elif inst.inst_type == BTM_INST_SSG:
            for enabled, pid, s_idx in (
                (inst.ssg_wave_enabled, PROP_SSG_WAVEFORM, inst.ssg_wave_idx),
                (inst.ssg_tn_enabled, PROP_SSG_TONE_NOISE, inst.ssg_tn_idx),
                (inst.ssg_env_enabled, PROP_SSG_ENVELOPE, inst.ssg_env_idx),
                (inst.ssg_arp_enabled, PROP_SSG_ARPEGGIO, inst.ssg_arp_idx),
                (inst.ssg_pitch_enabled, PROP_SSG_PITCH, inst.ssg_pitch_idx),
            ):
                if enabled:
                    used_seqs.add((pid, s_idx))
        elif inst.inst_type == BTM_INST_ADPCM:
            for enabled, pid, s_idx in (
                (inst.adpcm_env_enabled, PROP_ADPCM_ENVELOPE, inst.adpcm_env_idx),
                (inst.adpcm_arp_enabled, PROP_ADPCM_ARPEGGIO, inst.adpcm_arp_idx),
                (inst.adpcm_pitch_enabled, PROP_ADPCM_PITCH, inst.adpcm_pitch_idx),
                (inst.adpcm_pan_enabled, PROP_ADPCM_PAN, inst.adpcm_pan_idx),
            ):
                if enabled:
                    used_seqs.add((pid, s_idx))

    props_removed = 0
    for k in [k for k in props.fm_envelopes if k not in used_envs]:
        del props.fm_envelopes[k]
        props_removed += 1
    for k in [k for k in props.fm_lfos if k not in used_lfos]:
        del props.fm_lfos[k]
        props_removed += 1
    for sk in [sk for sk in props.sequences if sk not in used_seqs]:
        del props.sequences[sk]
        props_removed += 1

    return 0, samples_removed, props_removed


def _prune_dmf_assets(song: Song) -> tuple[int, int]:
    from .formats.dmf.song import DMFSong

    if not isinstance(song, DMFSong):
        return 0, 0
    waves_removed = 0
    if song.wavetables and not _has_pattern_effect_codes(song, frozenset({"10"})):
        n_w = len(song.wavetables)
        used_w: set[int] = set()
        for inst in song.instruments:
            if inst.wave_macro is not None:
                for v in inst.wave_macro.values:
                    if 0 <= v < n_w:
                        used_w.add(v)
        if len(used_w) < n_w:
            kept_w = sorted(used_w)
            w_remap = {old: new for new, old in enumerate(kept_w)}
            song.wavetables = [song.wavetables[i] for i in kept_w]
            for inst in song.instruments:
                if inst.wave_macro is not None:
                    inst.wave_macro.values = [w_remap.get(v, v) for v in inst.wave_macro.values]
            waves_removed = n_w - len(kept_w)
    # DMF samples are indexed directly by note numbers in DAC mode (17xx), so keep samples unless empty.
    return waves_removed, 0


def _prune_ftm_assets(song: Song) -> tuple[int, int, int]:
    from .formats.famitracker.instruments import INST_2A03, INST_N163, INST_S5B, INST_VRC6
    from .formats.famitracker.song import FTMSong

    if not isinstance(song, FTMSong):
        return 0, 0, 0

    samples_removed = 0
    sequences_removed = 0
    # 1. Prune unused DPCM samples (referenced via 1-based sample_idx in inst.dpcm_keymap).
    if song.samples:
        used_1based: set[int] = set()
        for inst in song.instruments:
            for smp_idx_1based, _pl, _delta in inst.dpcm_keymap.values():
                if smp_idx_1based > 0:
                    used_1based.add(smp_idx_1based)
        before_s = len(song.samples)
        kept_samples = [s for s in song.samples if (s.index + 1) in used_1based]
        if len(kept_samples) < before_s:
            kept_samples.sort(key=lambda s: s.index)
            old1_to_new1: dict[int, int] = {}
            for new_idx, smp in enumerate(kept_samples):
                old1_to_new1[smp.index + 1] = new_idx + 1
                smp.index = new_idx
            song.samples = kept_samples
            for inst in song.instruments:
                if inst.dpcm_keymap:
                    inst.dpcm_keymap = {
                        note: (old1_to_new1.get(smp_i, smp_i), pl, delta)
                        for note, (smp_i, pl, delta) in inst.dpcm_keymap.items()
                        if smp_i in old1_to_new1
                    }
            samples_removed = before_s - len(kept_samples)

    # 2. Prune unused FTMSequence entries not referenced by any surviving instrument.
    if song.sequences:
        before_seq = len(song.sequences)
        chip_map = {
            INST_2A03: "2a03",
            INST_VRC6: "vrc6",
            INST_N163: "n163",
            INST_S5B: "s5b",
        }
        used_seqs: set[tuple[str, int, int]] = set()
        for inst in song.instruments:
            chip_key = chip_map.get(inst.inst_type)
            if chip_key is None:
                continue
            for seq_type, (enabled, seq_idx) in enumerate(inst.sequences):
                if enabled:
                    used_seqs.add((chip_key, seq_type, seq_idx))
        song.sequences = [
            seq for seq in song.sequences if (seq.chip, seq.seq_type, seq.index) in used_seqs
        ]
        sequences_removed = before_seq - len(song.sequences)

    return 0, samples_removed, sequences_removed


def _prune_gt2_tables(song: Song) -> int:
    """Prune unreachable rows from GoatTracker 2 wave/pulse/filter/speed tables and remap all pointers."""
    from .formats.goattracker.song import GoatTrackerSong

    if not isinstance(song, GoatTrackerSong):
        return 0

    # Collect unique tracks referenced across all subsongs.
    unique_tracks: list[Track] = []
    seen_tr_ids: set[int] = set()
    for sub in song.subsongs:
        for _, _, tr in sub.iter_unique_tracks():
            if id(tr) not in seen_tr_ids:
                seen_tr_ids.add(id(tr))
                unique_tracks.append(tr)

    # Collect pattern effect roots across all tracks.
    pat_wave_roots: set[int] = set()
    pat_pulse_roots: set[int] = set()
    pat_filter_roots: set[int] = set()
    pat_speed_roots: set[int] = set()
    for tr in unique_tracks:
        for _r, cell in tr.iter_nonempty():
            for fx in _nonnull_effects(cell.effects):
                if fx.param is None or fx.param <= 0:
                    continue
                code = fx.code.upper()
                if code == "8":
                    pat_wave_roots.add(fx.param)
                elif code == "9":
                    pat_pulse_roots.add(fx.param)
                elif code == "A":
                    pat_filter_roots.add(fx.param)
                elif code in ("1", "2", "3", "4", "E"):
                    pat_speed_roots.add(fx.param)

    def _walk_sequential_table(
        tbl: list[Any],
        roots: set[int],
        *,
        is_wave: bool = False,
    ) -> set[int]:
        n = len(tbl)
        visited: set[int] = set()
        queue = [r for r in roots if 1 <= r <= n]
        while queue:
            cur = queue.pop()
            while 1 <= cur <= n and cur not in visited:
                visited.add(cur)
                entry = tbl[cur - 1]
                if entry.is_jump:
                    if 1 <= entry.right <= n:
                        cur = entry.right
                    else:
                        break
                else:
                    if is_wave and entry.left == 0xF8 and 1 <= entry.right <= n and entry.right not in visited:
                        queue.append(entry.right)
                    cur += 1
        return visited

    total_removed = 0

    def _is_tempo_sentinel(idx: int, inst: Any) -> bool:
        return idx == 62 and inst.wave_ptr == 0 and inst.ad >= 2

    # 1. Wave table (pruned first so dead wave-table 0xF1..0xFE commands don't keep dead pulse/filter/speed rows!)
    wave_remap: dict[int, int] = {}
    if song.wave_table:
        w_roots = set(pat_wave_roots)
        for idx, inst in enumerate(song.instruments):
            if not _is_tempo_sentinel(idx, inst) and inst.wave_ptr > 0:
                w_roots.add(inst.wave_ptr)
        w_used = _walk_sequential_table(song.wave_table, w_roots, is_wave=True)
        if len(w_used) < len(song.wave_table):
            kept_w = sorted(w_used)
            wave_remap = {old: new for new, old in enumerate(kept_w, start=1)}
            new_wt = []
            for old in kept_w:
                ec = song.wave_table[old - 1].copy()
                if ec.is_jump and ec.right in wave_remap:
                    ec.right = wave_remap[ec.right]
                elif ec.left == 0xF8 and ec.right in wave_remap:
                    ec.right = wave_remap[ec.right]
                new_wt.append(ec)
            total_removed += len(song.wave_table) - len(new_wt)
            song.wave_table = new_wt
            for idx, inst in enumerate(song.instruments):
                if not _is_tempo_sentinel(idx, inst) and inst.wave_ptr in wave_remap:
                    inst.wave_ptr = wave_remap[inst.wave_ptr]

    # Collect embedded wave-table command roots from SURVIVING wave_table entries!
    wt_pulse_roots: set[int] = set()
    wt_filter_roots: set[int] = set()
    wt_speed_roots: set[int] = set()
    for entry in song.wave_table:
        if entry.right <= 0:
            continue
        if entry.left == 0xF9:
            wt_pulse_roots.add(entry.right)
        elif entry.left == 0xFA:
            wt_filter_roots.add(entry.right)
        elif entry.left in (0xF1, 0xF2, 0xF3, 0xF4, 0xFE):
            wt_speed_roots.add(entry.right)

    # 2. Pulse table
    pulse_remap: dict[int, int] = {}
    if song.pulse_table:
        p_roots = pat_pulse_roots | wt_pulse_roots
        for idx, inst in enumerate(song.instruments):
            if not _is_tempo_sentinel(idx, inst) and inst.pulse_ptr > 0:
                p_roots.add(inst.pulse_ptr)
        p_used = _walk_sequential_table(song.pulse_table, p_roots)
        if len(p_used) < len(song.pulse_table):
            kept_p = sorted(p_used)
            pulse_remap = {old: new for new, old in enumerate(kept_p, start=1)}
            new_pt = []
            for old in kept_p:
                ec = song.pulse_table[old - 1].copy()
                if ec.is_jump and ec.right in pulse_remap:
                    ec.right = pulse_remap[ec.right]
                new_pt.append(ec)
            total_removed += len(song.pulse_table) - len(new_pt)
            song.pulse_table = new_pt
            for idx, inst in enumerate(song.instruments):
                if not _is_tempo_sentinel(idx, inst) and inst.pulse_ptr in pulse_remap:
                    inst.pulse_ptr = pulse_remap[inst.pulse_ptr]

    # 3. Filter table
    filter_remap: dict[int, int] = {}
    if song.filter_table:
        f_roots = pat_filter_roots | wt_filter_roots
        for idx, inst in enumerate(song.instruments):
            if not _is_tempo_sentinel(idx, inst) and inst.filter_ptr > 0:
                f_roots.add(inst.filter_ptr)
        f_used = _walk_sequential_table(song.filter_table, f_roots)
        if len(f_used) < len(song.filter_table):
            kept_f = sorted(f_used)
            filter_remap = {old: new for new, old in enumerate(kept_f, start=1)}
            new_ft = []
            for old in kept_f:
                ec = song.filter_table[old - 1].copy()
                if ec.is_jump and ec.right in filter_remap:
                    ec.right = filter_remap[ec.right]
                new_ft.append(ec)
            total_removed += len(song.filter_table) - len(new_ft)
            song.filter_table = new_ft
            for idx, inst in enumerate(song.instruments):
                if not _is_tempo_sentinel(idx, inst) and inst.filter_ptr in filter_remap:
                    inst.filter_ptr = filter_remap[inst.filter_ptr]

    # 4. Speed table (direct 1-based row lookups — no sequential fallthrough or 0xFF jumps)
    speed_remap: dict[int, int] = {}
    if song.speed_table:
        s_roots = pat_speed_roots | wt_speed_roots
        for idx, inst in enumerate(song.instruments):
            if not _is_tempo_sentinel(idx, inst) and inst.speed_ptr > 0:
                s_roots.add(inst.speed_ptr)
        n_s = len(song.speed_table)
        s_used = {r for r in s_roots if 1 <= r <= n_s}
        if len(s_used) < n_s:
            kept_s = sorted(s_used)
            speed_remap = {old: new for new, old in enumerate(kept_s, start=1)}
            new_st = [song.speed_table[old - 1].copy() for old in kept_s]
            total_removed += n_s - len(new_st)
            song.speed_table = new_st
            for idx, inst in enumerate(song.instruments):
                if not _is_tempo_sentinel(idx, inst) and inst.speed_ptr in speed_remap:
                    inst.speed_ptr = speed_remap[inst.speed_ptr]

    # Remap embedded wave_table commands referencing pulse/filter/speed tables
    if pulse_remap or filter_remap or speed_remap:
        for entry in song.wave_table:
            if entry.left == 0xF9 and entry.right in pulse_remap:
                entry.right = pulse_remap[entry.right]
            elif entry.left == 0xFA and entry.right in filter_remap:
                entry.right = filter_remap[entry.right]
            elif entry.left in (0xF1, 0xF2, 0xF3, 0xF4, 0xFE) and entry.right in speed_remap:
                entry.right = speed_remap[entry.right]

    # Remap pattern effects referencing wave/pulse/filter/speed tables
    if wave_remap or pulse_remap or filter_remap or speed_remap:
        for tr in unique_tracks:
            for r, cell in list(tr.iter_nonempty()):
                if not cell.effects:
                    continue
                changed = False
                new_fxs: list[Effect | None] = []
                for fx_opt in _norm_cell_effects(cell.effects):
                    if fx_opt is not None and fx_opt.param is not None:
                        code = fx_opt.code.upper()
                        if code == "8" and fx_opt.param in wave_remap:
                            new_fxs.append(Effect(fx_opt.code, wave_remap[fx_opt.param]))
                            changed = True
                            continue
                        if code == "9" and fx_opt.param in pulse_remap:
                            new_fxs.append(Effect(fx_opt.code, pulse_remap[fx_opt.param]))
                            changed = True
                            continue
                        if code == "A" and fx_opt.param in filter_remap:
                            new_fxs.append(Effect(fx_opt.code, filter_remap[fx_opt.param]))
                            changed = True
                            continue
                        if code in ("1", "2", "3", "4", "E") and fx_opt.param in speed_remap:
                            new_fxs.append(Effect(fx_opt.code, speed_remap[fx_opt.param]))
                            changed = True
                            continue
                    new_fxs.append(fx_opt)
                if changed:
                    upd = cell.copy()
                    upd.effects = tuple(new_fxs)
                    tr.set_cell(r, upd)

    return total_removed


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def compact_song(
    song: Song,
    *,
    deduplicate_tracks: bool = True,
    deduplicate_instruments: bool = False,
    prune_unreachable_orders: bool = True,
    prune_unused_tracks: bool = True,
    prune_unused_instruments: bool = True,
    prune_unused_assets: bool = True,
    strip_redundant_cells: bool = False,
    max_steps: int = 250_000,
) -> CompactReport:
    """Compact and optimize ``song`` in place while preserving playback equivalence.

    Returns a :class:`CompactReport` detailing serialized byte savings and every
    structural optimization performed.

    Parameters
    ----------
    deduplicate_instruments:
        When ``True``, merge exact-content duplicate instrument definitions and
        remap pattern references before pruning unused instruments (respecting
        reserved slots such as Arkos slot 0, GoatTracker slot 62, A2M initial
        ``voice_table`` slots, and UGE per-bank boundaries).
    strip_redundant_cells:
        When ``True``, clear redundant same-volume cells on continuation rows
        (rows with no note trigger, no instrument change, and no active
        volume-modifying or row-delay effects; skipped on chips with volume
        reload side effects such as Game Boy and NES). Repeated instrument
        numbers on note triggers are intentionally preserved because triggering
        a note resets/reloads the instrument envelope.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    dedup_flag = validate_bool(deduplicate_tracks, name="deduplicate_tracks")
    dedup_ins_flag = validate_bool(deduplicate_instruments, name="deduplicate_instruments")
    prune_ord_flag = validate_bool(prune_unreachable_orders, name="prune_unreachable_orders")
    prune_tr_flag = validate_bool(prune_unused_tracks, name="prune_unused_tracks")
    prune_ins_flag = validate_bool(prune_unused_instruments, name="prune_unused_instruments")
    prune_ast_flag = validate_bool(prune_unused_assets, name="prune_unused_assets")
    strip_flag = validate_bool(strip_redundant_cells, name="strip_redundant_cells")
    steps_limit = validate_int(max_steps, min_value=1, name="max_steps")

    bytes_before = _measure_bytes(song)
    actions: list[str] = []

    orders_removed = 0
    if prune_ord_flag:
        orders_removed = _prune_unreachable_orders(song, max_steps=steps_limit)
        if orders_removed:
            actions.append(f"pruned {orders_removed} unreachable order(s)")

    redundant_cleaned = 0
    if strip_flag:
        redundant_cleaned = _strip_redundant_cells(song)
        if redundant_cleaned:
            actions.append(f"cleaned {redundant_cleaned} redundant cell(s)")

    instruments_deduped = 0
    if dedup_ins_flag:
        instruments_deduped = _deduplicate_instruments(song)
        if instruments_deduped:
            actions.append(f"deduplicated {instruments_deduped} identical instrument(s)")

    tracks_deduped = 0
    if dedup_flag:
        tracks_deduped = _deduplicate_tracks(song)
        if tracks_deduped:
            actions.append(f"deduplicated {tracks_deduped} identical track/pattern(s)")

    tracks_removed = 0
    if prune_tr_flag:
        tracks_removed = _prune_unused_tracks(song)
        if tracks_removed:
            actions.append(f"removed {tracks_removed} unused track(s)")

    instruments_removed = 0
    if prune_ins_flag:
        instruments_removed = _prune_unused_instruments(song)
        if instruments_removed:
            actions.append(f"removed {instruments_removed} unused instrument(s)")

    waves_removed = 0
    samples_removed = 0
    sequences_removed = 0
    if prune_ast_flag:
        waves_removed, samples_removed, sequences_removed = _prune_unused_assets(song)
        if waves_removed:
            actions.append(f"removed {waves_removed} unused wavetable(s)")
        if samples_removed:
            actions.append(f"removed {samples_removed} unused sample(s)")
        if sequences_removed:
            actions.append(f"removed {sequences_removed} unused sequence/table row(s)")

    # Compact attached second_chip on VT2 TurboSound modules too.
    aux = song._auxiliary_song()
    if aux is not None:
        aux_report = compact_song(
            aux,
            deduplicate_tracks=dedup_flag,
            deduplicate_instruments=dedup_ins_flag,
            prune_unreachable_orders=prune_ord_flag,
            prune_unused_tracks=prune_tr_flag,
            prune_unused_instruments=prune_ins_flag,
            prune_unused_assets=prune_ast_flag,
            strip_redundant_cells=strip_flag,
            max_steps=steps_limit,
        )
        orders_removed += aux_report.orders_removed
        tracks_deduped += aux_report.tracks_deduplicated
        tracks_removed += aux_report.tracks_removed
        instruments_deduped += aux_report.instruments_deduplicated
        instruments_removed += aux_report.instruments_removed
        waves_removed += aux_report.wavetables_removed
        samples_removed += aux_report.samples_removed
        sequences_removed += aux_report.sequences_removed
        redundant_cleaned += aux_report.redundant_cells_cleaned
        for act in aux_report.actions:
            actions.append(f"second_chip: {act}")

    bytes_after = _measure_bytes(song)
    return CompactReport(
        format=song.FORMAT_NAME,
        bytes_before=bytes_before,
        bytes_after=bytes_after,
        orders_removed=orders_removed,
        tracks_deduplicated=tracks_deduped,
        tracks_removed=tracks_removed,
        instruments_deduplicated=instruments_deduped,
        instruments_removed=instruments_removed,
        wavetables_removed=waves_removed,
        samples_removed=samples_removed,
        sequences_removed=sequences_removed,
        redundant_cells_cleaned=redundant_cleaned,
        actions=tuple(actions),
    )


def optimize_song(
    song: _SongT,
    *,
    in_place: bool = False,
    deduplicate_tracks: bool = True,
    deduplicate_instruments: bool = False,
    prune_unreachable_orders: bool = True,
    prune_unused_tracks: bool = True,
    prune_unused_instruments: bool = True,
    prune_unused_assets: bool = True,
    strip_redundant_cells: bool = False,
    max_steps: int = 250_000,
) -> tuple[_SongT, CompactReport]:
    """Optimize ``song`` and return ``(optimized_song, CompactReport)``.

    By default ``in_place=False`` returns a compacted copy without mutating the
    input song; set ``in_place=True`` to compact ``song`` directly. See
    :func:`compact_song` for option semantics including
    ``deduplicate_instruments`` and ``strip_redundant_cells``.
    """
    if not isinstance(song, Song):
        raise TypeError(f"Expected Song, got {type(song).__name__}.")
    in_place_flag = validate_bool(in_place, name="in_place")
    target: _SongT = song if in_place_flag else song.copy()
    report = compact_song(
        target,
        deduplicate_tracks=deduplicate_tracks,
        deduplicate_instruments=deduplicate_instruments,
        prune_unreachable_orders=prune_unreachable_orders,
        prune_unused_tracks=prune_unused_tracks,
        prune_unused_instruments=prune_unused_instruments,
        prune_unused_assets=prune_unused_assets,
        strip_redundant_cells=strip_redundant_cells,
        max_steps=max_steps,
    )
    return target, report
