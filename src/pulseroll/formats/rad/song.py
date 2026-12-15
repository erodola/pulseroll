"""Reality AdLib Tracker (``.rad`` v1.0 & v2.1) DOS OPL2/OPL3 song model."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

if TYPE_CHECKING:
    from ..opl import SBIInstrument

from ..._validation import validate_bool, validate_int, validate_optional_int
from ...effects import Effect
from ...song import UNSET, Song
from ...timeline import _CellNoteControls, _SimulatedStep
from ...timing import (
    TerminationReason,
    TimingSetup,
    _check_step_limit,
    _PlaybackOutcome,
    _validate_playback_options,
)
from ...types import Cell, Subsong, Track
from ...views import CellView, PlaybackRowView
from .codec import _RADOrderMatrix, load_rad_into, serialize_rad
from .effects import RAD_GLOBAL_EFFECTS, decode_rad_effect, rad_effect_int_from_code
from .instruments import (
    RAD_CHANNEL_NAMES,
    RAD_DEFAULT_HZ,
    RAD_DEFAULT_SPEED,
    RAD_MAX_BPM,
    RAD_MAX_INSTRUMENTS,
    RAD_MAX_ORDERS,
    RAD_MAX_PATTERNS,
    RAD_MAX_RIFF_TRACKS,
    RAD_MIN_BPM,
    RAD_N_CHANNELS,
    RAD_PATTERN_ROWS,
    RAD_SLOW_TIMER_HZ,
    RADInstrument,
    RADRiff,
)

__all__ = ["RADSong"]


class RADSong(Song):
    """DOS OPL2/OPL3 Reality AdLib Tracker (``.rad``) module (v1.0 ``0x10`` & v2.1 ``0x21``).

    Supports 9 OPL2/OPL3 channels, 64-row sparse patterns (up to 100 in v2.1,
    32 in v1.0), order lists (up to 128 entries) with ``0x80 | target`` jump
    markers, 1-based sparse OPL2/OPL3 2-op/4-op and MIDI instruments (``1..127``,
    indexed 0-based ``0..126`` in :class:`~pulseroll.types.Cell`), instrument
    riffs, global channel riffs (10 tracks x 9 channels), RLE-encoded song
    descriptions, and canonical v2.1 serialization.
    """

    FORMAT_NAME = "rad"
    FILE_EXTENSIONS = (".rad",)
    MIN_SEMITONE = 1   # C#0
    MAX_SEMITONE = 96  # C-8
    ALLOWED_SPECIAL_NOTES = frozenset({"off"})
    MAX_INSTRUMENTS = RAD_MAX_INSTRUMENTS
    MIN_VOLUME = None
    MAX_VOLUME = None
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    GLOBAL_EFFECT_CODES = RAD_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_rad_effect)
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 1
    _DIFF_SKIP = frozenset({"retrigger_cells"})
    _DIFF_PROPERTIES = ("speed", "slow_timer", "bpm", "effective_retrigger_cells")

    def __init__(
        self,
        *,
        speed: int = RAD_DEFAULT_SPEED,
        bpm: int | None = None,
        slow_timer: bool = False,
        description: str = "",
    ) -> None:
        spd = validate_int(speed, min_value=1, max_value=31, name="speed")
        slow = validate_bool(slow_timer, name="slow_timer")
        bpm_v = validate_optional_int(bpm, min_value=RAD_MIN_BPM, max_value=RAD_MAX_BPM, name="bpm")
        if not isinstance(description, str):
            raise TypeError(f"Expected str for description, got {type(description).__name__}.")

        super().__init__()
        self.system = "DOS OPL2/OPL3 (YM3812/YMF262)"
        self.tracker = "Reality AdLib Tracker"
        self._source_version: str = "2.1"
        self._speed: int = spd
        self._slow_timer: bool = slow
        self._bpm: int | None = bpm_v
        self.description: str = description

        self.instruments: list[RADInstrument] = []
        self.order_jumps: dict[int, int] = {}
        self.retrigger_cells: dict[int, set[tuple[int, int]]] = {}
        self.riffs: dict[tuple[int, int], RADRiff] = {}

        orders = _RADOrderMatrix(
            self.order_jumps,
            RAD_N_CHANNELS,
            [[0] * RAD_N_CHANNELS],
            max_track_idx=RAD_MAX_PATTERNS - 1,
        )
        sub = Subsong(
            RAD_N_CHANNELS,
            n_rows=RAD_PATTERN_ROWS,
            name="",
            orders=orders,
            shared_track_pool=False,
            effect_columns=[1] * RAD_N_CHANNELS,
            tick_hz=self._compute_tick_hz(),
            speeds=[spd],
            highlight_a=4,
            highlight_b=16,
            channel_names=list(RAD_CHANNEL_NAMES),
            supports_transposes=False,
            restart_order=0,
            max_track_idx=RAD_MAX_PATTERNS - 1,
        )
        self.subsongs = [sub]
        self.current_subsong = 0

    def _compute_tick_hz(self) -> float:
        if self._slow_timer:
            return RAD_SLOW_TIMER_HZ
        if self._bpm is not None:
            return self._bpm * 2.0 / 5.0
        return RAD_DEFAULT_HZ

    def _sync_subsong_timing(self) -> None:
        if self.subsongs:
            self.subsongs[0].tick_hz = self._compute_tick_hz()
            self.subsongs[0].speeds = [self._speed]

    @property
    def effective_retrigger_cells(self) -> dict[int, set[tuple[int, int]]]:
        """Return :attr:`retrigger_cells` pruned of empty per-pattern sets."""
        return {k: v for k, v in self.retrigger_cells.items() if v}

    @property
    def source_version(self) -> str:
        """Original RAD file version string loaded from disk (``'1.0'`` or ``'2.1'``)."""
        return self._source_version

    @property
    def speed(self) -> int:
        """Initial ticks per row (``1..31``, synchronized with ``subsong.speeds``)."""
        return self._speed

    @speed.setter
    def speed(self, value: int) -> None:
        self._speed = validate_int(value, min_value=1, max_value=31, name="speed")
        self._sync_subsong_timing()

    @property
    def slow_timer(self) -> bool:
        """True if legacy 18.2 Hz slow-timer mode is enabled (overrides :attr:`bpm`)."""
        return self._slow_timer

    @slow_timer.setter
    def slow_timer(self, value: bool) -> None:
        self._slow_timer = validate_bool(value, name="slow_timer")
        self._sync_subsong_timing()

    @property
    def bpm(self) -> int | None:
        """Optional RAD v2.1 custom BPM (``46..300``; ``tick_hz = bpm * 2 / 5``), or ``None`` for 50 Hz default."""
        return self._bpm

    @bpm.setter
    def bpm(self, value: int | None) -> None:
        self._bpm = validate_optional_int(value, min_value=RAD_MIN_BPM, max_value=RAD_MAX_BPM, name="bpm")
        self._sync_subsong_timing()

    def set_order_pattern(self, order_idx: int, pattern_idx: int) -> None:
        """Assign whole-pattern ``pattern_idx`` (``0..99``) across all 9 channels at ``order_idx``."""
        o = validate_int(order_idx, min_value=0, max_value=self.n_orders - 1, name="order_idx")
        p = validate_int(pattern_idx, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="pattern_idx")
        self.order_jumps.pop(o, None)
        for ch in range(RAD_N_CHANNELS):
            self.orders.set(o, ch, p)

    def set_order_jump(self, order_idx: int, target_order: int) -> None:
        """Mark ``order_idx`` as a RAD order-list jump marker (``0x80 | target_order``)."""
        o = validate_int(order_idx, min_value=0, max_value=self.n_orders - 1, name="order_idx")
        t = validate_int(target_order, min_value=0, max_value=self.n_orders - 1, name="target_order")
        self.order_jumps[o] = t
        for ch in range(RAD_N_CHANNELS):
            self.orders.set(o, ch, 0)

    def append_order_pattern(self, pattern_idx: int) -> int:
        """Append a whole-pattern entry ``pattern_idx`` (``0..99``) to the order list."""
        if self.n_orders >= RAD_MAX_ORDERS:
            raise ValueError(f"RAD supports at most {RAD_MAX_ORDERS} order list entries.")
        p = validate_int(pattern_idx, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="pattern_idx")
        self.orders.append_order([p] * RAD_N_CHANNELS)
        return self.n_orders - 1

    def append_order_jump(self, target_order: int) -> int:
        """Append a jump marker entry (``0x80 | target_order``) to the order list."""
        if self.n_orders >= RAD_MAX_ORDERS:
            raise ValueError(f"RAD supports at most {RAD_MAX_ORDERS} order list entries.")
        t = validate_int(target_order, min_value=0, max_value=self.n_orders, name="target_order")
        self.orders.append_order([0] * RAD_N_CHANNELS)
        idx = self.n_orders - 1
        self.order_jumps[idx] = t
        return idx

    def is_retrigger(self, pattern_idx: int, row: int, channel: int) -> bool:
        """Return True if ``(row, channel)`` in ``pattern_idx`` carries RAD v2.1's retrigger-last-instrument flag."""
        p = validate_int(pattern_idx, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="pattern_idx")
        r = validate_int(row, min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
        c = validate_int(channel, min_value=0, max_value=RAD_N_CHANNELS - 1, name="channel")
        return (r, c) in self.retrigger_cells.get(p, set())

    def set_retrigger(self, pattern_idx: int, row: int, channel: int, enabled: bool) -> None:
        """Set or clear RAD v2.1's retrigger-last-instrument note bit at ``(pattern_idx, row, channel)``."""
        p = validate_int(pattern_idx, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="pattern_idx")
        r = validate_int(row, min_value=0, max_value=RAD_PATTERN_ROWS - 1, name="row")
        c = validate_int(channel, min_value=0, max_value=RAD_N_CHANNELS - 1, name="channel")
        flag = validate_bool(enabled, name="enabled")
        if flag:
            tr = self.subsongs[0].get_track(c, p)
            if tr is None or r >= tr.n_rows:
                raise ValueError(
                    f"Cannot enable retrigger at empty cell (pattern={p}, row={r}, ch={c}); set a note first."
                )
            cell = tr.peek_cell(r)
            if not cell.note or cell.note == "off" or cell.instrument is not None:
                raise ValueError(
                    f"RAD retrigger flag requires a pitch note (not 'off') without an explicit instrument "
                    f"at (pattern={p}, row={r}, ch={c})."
                )
            self.retrigger_cells.setdefault(p, set()).add((r, c))
        else:
            s = self.retrigger_cells.get(p)
            if s is not None:
                s.discard((r, c))
                if not s:
                    del self.retrigger_cells[p]

    def get_riff(self, riff_track: int, riff_channel: int) -> RADRiff | None:
        """Return the channel :class:`RADRiff` at ``(riff_track 0..9, riff_channel 1..9)``, or ``None``."""
        rt = validate_int(riff_track, min_value=0, max_value=RAD_MAX_RIFF_TRACKS - 1, name="riff_track")
        rc = validate_int(riff_channel, min_value=1, max_value=RAD_N_CHANNELS, name="riff_channel")
        return self.riffs.get((rt, rc))

    def set_riff(self, riff_track: int, riff_channel: int, riff: RADRiff | None) -> None:
        """Assign or remove the channel :class:`RADRiff` at ``(riff_track 0..9, riff_channel 1..9)``."""
        rt = validate_int(riff_track, min_value=0, max_value=RAD_MAX_RIFF_TRACKS - 1, name="riff_track")
        rc = validate_int(riff_channel, min_value=1, max_value=RAD_N_CHANNELS, name="riff_channel")
        if riff is None or (isinstance(riff, RADRiff) and riff.is_empty()):
            self.riffs.pop((rt, rc), None)
            return
        if not isinstance(riff, RADRiff):
            raise TypeError(f"Expected RADRiff or None, got {type(riff).__name__}.")
        self.riffs[(rt, rc)] = riff

    def add_subsong(self, name: str = "", *, n_rows: int | None = None) -> int:
        raise NotImplementedError("Reality AdLib Tracker (.rad) modules do not support multiple subsongs.")

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        if order_idx in self.order_jumps:
            return None
        return sub.orders.get(order_idx, channel)

    def _format_effect(self, effect: Effect) -> str:
        code = effect.code.upper()
        if effect.param is None:
            return code
        return f"{code}{effect.param:02d}"

    def _effect_xy(self, effect: Effect) -> tuple[int | None, int | None]:
        if effect.param is None:
            return None, None
        return effect.param // 10, effect.param % 10

    def _format_cell_ascii(self, cell: Cell) -> str:
        special = {"": "---", "off": "===", "cut": "^^^", "release": "~~~", "macro_release": "==~"}
        note_s = special.get(cell.note, cell.note.ljust(3))
        ins_s = "--" if cell.instrument is None else f"{cell.instrument:02X}"
        vol_s = "--" if cell.volume is None else f"{cell.volume:02X}"
        if not cell.effects:
            return f"{note_s} {ins_s} {vol_s}"
        fx_s = " ".join("---" if fx is None else self._format_effect(fx) for fx in cell.effects)
        return f"{note_s} {ins_s} {vol_s} {fx_s}"

    def set_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        note: str | Any = UNSET,
        instrument: int | None | Any = UNSET,
        volume: int | None | Any = UNSET,
        effects: Sequence[Effect | str | None] | Any = UNSET,
        subsong: int | None = None,
    ) -> None:
        super().set_cell(
            order_idx,
            row,
            channel,
            note=note,
            instrument=instrument,
            volume=volume,
            effects=effects,
            subsong=subsong,
        )
        _, sub = self._resolve_subsong(subsong)
        pat_idx = self._channel_order_track(sub, order_idx, channel)
        if pat_idx is not None:
            tr = sub.get_track(channel, pat_idx)
            if tr is not None and row < tr.n_rows:
                updated = tr.peek_cell(row)
                if not updated.note or updated.note == "off" or updated.instrument is not None:
                    self.set_retrigger(pat_idx, row, channel, False)

    def clear_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        preserve_global_effects: bool = False,
        subsong: int | None = None,
    ) -> None:
        super().clear_cell(
            order_idx,
            row,
            channel,
            preserve_global_effects=preserve_global_effects,
            subsong=subsong,
        )
        _, sub = self._resolve_subsong(subsong)
        pat_idx = self._channel_order_track(sub, order_idx, channel)
        if pat_idx is not None:
            self.set_retrigger(pat_idx, row, channel, False)

    def clear_channel_notes(
        self,
        channel: int,
        *,
        preserve_global_effects: bool = True,
        subsong: int | None = None,
    ) -> None:
        super().clear_channel_notes(
            channel,
            preserve_global_effects=preserve_global_effects,
            subsong=subsong,
        )
        _, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        for o in range(sub.n_orders):
            pat_idx = self._channel_order_track(sub, o, ch)
            if pat_idx is None:
                continue
            rt_set = self.retrigger_cells.get(pat_idx)
            if rt_set is not None:
                for row in [r for r, c in rt_set if c == ch]:
                    rt_set.discard((row, ch))
                if not rt_set:
                    del self.retrigger_cells[pat_idx]

    def _coerce_effect(self, effect: object) -> Effect | None:
        if effect is None:
            return None
        if isinstance(effect, str):
            text = effect.strip().upper()
            if not text:
                return None
            if len(text) != 3:
                raise ValueError(f"RAD effect string must be 3 characters (e.g. 'F06', 'D12', 'R23'), got {effect!r}.")
            code = text[0]
            rad_effect_int_from_code(code)
            if not (text[1].isascii() and text[1].isdigit() and text[2].isascii() and text[2].isdigit()):
                raise ValueError(f"RAD effect parameter must be 2 ASCII decimal digits (00..99), got {effect!r}.")
            param = int(text[1:], 10)
            return Effect(code, param)
        if isinstance(effect, Effect):
            code = effect.code.upper()
            rad_effect_int_from_code(code)
            if effect.param is None:
                raise ValueError(f"RAD effect {code!r} requires a decimal parameter (0..99).")
            param = validate_int(effect.param, min_value=0, max_value=99, name="effect.param")
            return Effect(code, param)
        raise TypeError(f"Expected Effect, str, or None, got {type(effect).__name__}.")

    def copy_track_from(
        self,
        other: Song,
        src_channel: int,
        src_track_idx: int,
        dst_channel: int,
        dst_track_idx: int,
        *,
        src_subsong: int | None = None,
        dst_subsong: int | None = None,
    ) -> None:
        super().copy_track_from(
            other,
            src_channel,
            src_track_idx,
            dst_channel,
            dst_track_idx,
            src_subsong=src_subsong,
            dst_subsong=dst_subsong,
        )
        _, dst_sub = self._resolve_subsong(dst_subsong)
        dst_ch = validate_int(dst_channel, min_value=0, max_value=RAD_N_CHANNELS - 1, name="dst_channel")
        dst_pat = validate_int(dst_track_idx, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="dst_track_idx")
        copied_tr = dst_sub.get_track(dst_ch, dst_pat)
        if copied_tr is not None and copied_tr.n_rows < RAD_PATTERN_ROWS:
            dst_sub.set_track(
                dst_ch,
                dst_pat,
                Track._from_cells(RAD_PATTERN_ROWS, dict(copied_tr.iter_nonempty()), name=copied_tr.name),
            )
        # Capture source retrigger rows BEFORE clearing destination (handles self-copy in place)
        src_retrig_rows: list[int] = []
        if isinstance(other, RADSong):
            src_ch = validate_int(src_channel, min_value=0, max_value=RAD_N_CHANNELS - 1, name="src_channel")
            src_pat = validate_int(src_track_idx, min_value=0, max_value=RAD_MAX_PATTERNS - 1, name="src_track_idx")
            src_rt = other.retrigger_cells.get(src_pat)
            if src_rt:
                src_retrig_rows = [r for r, c in src_rt if c == src_ch]

        # Clear any stale destination retrigger flags for (dst_pat, dst_ch)
        dst_rt = self.retrigger_cells.get(dst_pat)
        if dst_rt is not None:
            for r in [r for r, c in dst_rt if c == dst_ch]:
                dst_rt.discard((r, dst_ch))
            if not dst_rt:
                del self.retrigger_cells[dst_pat]

        # Propagate valid retrigger flags when copying from another RADSong
        for r in src_retrig_rows:
            if copied_tr is not None and r < copied_tr.n_rows:
                cell = copied_tr.peek_cell(r)
                if cell.note and cell.note != "off" and cell.instrument is None:
                    self.retrigger_cells.setdefault(dst_pat, set()).add((r, dst_ch))

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Remove unreferenced whole-patterns (ignoring order-jump placeholders) and remap ``retrigger_cells``."""
        _, sub = self._resolve_subsong(subsong)
        pat_remap, mapping = self._compact_whole_pattern_tracks(sub, skip_orders=self.order_jumps)
        new_retriggers: dict[int, set[tuple[int, int]]] = {}
        for old_p, coords in self.retrigger_cells.items():
            if old_p in pat_remap and coords:
                new_retriggers[pat_remap[old_p]] = set(coords)
        self.retrigger_cells = new_retriggers
        return mapping

    def get_used_instruments(
        self,
        *,
        scope: Literal["order", "reachable", "all"] = "order",
        order: Literal["sorted", "first_use"] = "sorted",
        subsong: int | None = None,
    ) -> list[int]:
        """Return 0-based instrument indices referenced in patterns, global riffs, and kept instruments' riffs."""
        base_used = super().get_used_instruments(scope=scope, order=order, subsong=subsong)
        seen: list[int] = list(base_used)
        seen_set: set[int] = set(base_used)

        def _record(inst: int | None) -> None:
            if inst is not None and inst not in seen_set:
                seen_set.add(inst)
                seen.append(inst)

        riff_queue: list[tuple[int, int]] = []
        visited_riffs: set[tuple[int, int]] = set()

        def _enqueue_riff(key: tuple[int, int]) -> None:
            if key in self.riffs and key not in visited_riffs:
                visited_riffs.add(key)
                riff_queue.append(key)

        def _scan_effects(effects: Sequence[Effect | None]) -> None:
            for fx in effects:
                if fx is not None and fx.code.upper() in ("R", "T") and fx.param is not None:
                    _enqueue_riff((fx.param // 10, fx.param % 10))

        if scope in ("order", "all"):
            for r_key in sorted(self.riffs):
                _enqueue_riff(r_key)
        else:  # reachable: also follow Rxy and Txy global channel riff triggers transitively
            for row_view in self._iter_reachable_rows_for_used(subsong):
                for cell_view in row_view.cells:
                    _scan_effects(cell_view.effects)

        inst_by_0based = {ins.index - 1: ins for ins in self.instruments}
        inst_idx = 0
        riff_idx = 0
        while inst_idx < len(seen) or riff_idx < len(riff_queue):
            while riff_idx < len(riff_queue):
                riff = self.riffs[riff_queue[riff_idx]]
                riff_idx += 1
                for pos in sorted(riff.cells):
                    c = riff.cells[pos]
                    _record(c.instrument)
                    _scan_effects(c.effects)
            while inst_idx < len(seen):
                ins = inst_by_0based.get(seen[inst_idx])
                inst_idx += 1
                if ins is not None and ins.riff is not None:
                    for pos in sorted(ins.riff.cells):
                        c = ins.riff.cells[pos]
                        _record(c.instrument)
                        _scan_effects(c.effects)

        return sorted(seen) if order == "sorted" else seen

    def remove_unused_instruments(self) -> dict[int, int]:
        """Remove unreferenced 1-based :class:`RADInstrument` slots and remap main patterns and riffs.

        Returns a ``{old_0based_idx: new_0based_idx}`` remap dictionary matching
        :meth:`Song.remove_unused_instruments`.
        """
        used = set(self.get_used_instruments(scope="order", order="sorted"))
        inst_by_0based = {ins.index - 1: ins for ins in self.instruments}
        existing_0based = set(inst_by_0based)
        kept = sorted((ins for ins in self.instruments if (ins.index - 1) in used), key=lambda x: x.index)
        remap: dict[int, int] = {}
        new_insts: list[RADInstrument] = []
        for new_0, ins in enumerate(kept):
            old_0 = ins.index - 1
            remap[old_0] = new_0
            ins.index = new_0 + 1
            new_insts.append(ins)
        self.instruments = new_insts
        remapped_targets = set(remap.values())

        def _remap_inst(inst_val: int) -> int | None:
            if inst_val in remap:
                return remap[inst_val]
            if inst_val in existing_0based or inst_val in remapped_targets:
                return None
            return inst_val

        self._remap_track_instruments(_remap_inst)

        def _remap_riff(riff: RADRiff) -> None:
            for pos, cell in list(riff.cells.items()):
                if cell.instrument is not None:
                    new_i = _remap_inst(cell.instrument)
                    if new_i != cell.instrument:
                        updated = cell.copy()
                        updated.instrument = new_i
                        if updated.is_empty():
                            del riff.cells[pos]
                        else:
                            riff.cells[pos] = updated

        for r_key, riff in list(self.riffs.items()):
            _remap_riff(riff)
            if not riff.cells:
                del self.riffs[r_key]
        for ins in self.instruments:
            if ins.riff is not None:
                _remap_riff(ins.riff)
                if not ins.riff.cells:
                    ins.riff = None

        return remap

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "OPL2" if self._source_version == "1.0" else "OPL3"

    def _extract_cell_note_controls(self, cell: CellView) -> _CellNoteControls:
        tone_porta = any(
            fx is not None and fx.code.upper() in ("3", "5")
            for fx in cell.effects
        )
        return _CellNoteControls(tone_portamento=tone_porta)

    def _order_jump_slots(self, subsong_idx: int) -> frozenset[int]:
        del subsong_idx
        return frozenset(self.order_jumps.keys())

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        raise NotImplementedError("RADSong overrides _simulate_playback_rows() directly for order-list jump markers.")

    def _simulate_playback_rows(
        self,
        subsong_idx: int,
        *,
        start_order: int | None = None,
        max_loops: int = 1,
        max_steps: int = 250_000,
        include_cells: bool = False,
        outcome_out: list[_PlaybackOutcome] | None = None,
        steady_state_loops: bool = False,
    ) -> Iterator[_SimulatedStep]:
        sub = self.subsongs[subsong_idx]
        n_orders = sub.n_orders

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

        hz = self._compute_tick_hz()
        speed = self._speed
        visited_pass1: dict[tuple[int, int, int | None], tuple[float, int]] = {}
        visited_orders: set[int] = set()
        visited_loop: set[tuple[int, int, int | None]] = set()
        loop_anchor: tuple[int, int, int | None] | None = None
        loop_iter = 0
        raw_start = sub.start_order if start_order is None else start_order
        init_ord = raw_start if 0 <= raw_start < n_orders else 0
        row = 0
        time_sec = 0.0
        total_ticks = 0
        visit_idx = 0
        last_cycle_cause: Literal["order_wrap", "backward_jump"] = "backward_jump"

        def _finish_non_loop(reason: TerminationReason) -> None:
            if loop_iter == 0:
                eff_reason: TerminationReason = "empty" if visit_idx == 0 else reason
                _emit_outcome(
                    _PlaybackOutcome(
                        loops=False,
                        intro_seconds=time_sec,
                        loop_seconds=0.0,
                        total_seconds=time_sec,
                        loop_target=None,
                        termination_reason=eff_reason,
                        visited_rows=visit_idx,
                        visited_orders=tuple(sorted(visited_orders)),
                        intro_ticks=total_ticks,
                        loop_ticks=0,
                        total_ticks=total_ticks,
                    )
                )

        def _resolve_order(start_o: int) -> tuple[int | None, bool]:
            """Resolve multi-hop ``0x80 | target`` order-list jump chains with cycle protection."""
            cur = start_o
            seen_jumps: set[int] = set()
            used_jump = False
            while True:
                if cur < 0 or cur >= n_orders:
                    return None, used_jump
                if cur not in self.order_jumps:
                    return cur, used_jump
                if cur in seen_jumps:
                    return None, used_jump
                seen_jumps.add(cur)
                used_jump = True
                cur = self.order_jumps[cur]

        first_opt, _ = _resolve_order(init_ord)
        if first_opt is None:
            _finish_non_loop("empty")
            return
        order = first_opt

        while True:
            _check_step_limit(visit_idx, max_steps)

            line_jump: int | None = None
            for ch in range(RAD_N_CHANNELS):
                pat_idx = sub.orders.get(order, ch)
                tr = sub.get_track(ch, pat_idx)
                if tr is None or row >= tr.n_rows:
                    continue
                for fx in tr.peek_cell(row).effects:
                    if fx is None or fx.param is None:
                        continue
                    code = fx.code.upper()
                    if code == "F" and 1 <= fx.param <= 99:
                        speed = fx.param
                    elif code == "D" and 0 <= fx.param < RAD_PATTERN_ROWS:
                        line_jump = fx.param

            state_key = (order, row, speed if steady_state_loops else None)
            if loop_iter == 0:
                if state_key in visited_pass1:
                    intro_sec, intro_t = visited_pass1[state_key]
                    reason: TerminationReason = last_cycle_cause
                    _emit_outcome(
                        _PlaybackOutcome(
                            loops=True,
                            intro_seconds=intro_sec,
                            loop_seconds=time_sec - intro_sec,
                            total_seconds=time_sec,
                            loop_target=(order, row),
                            termination_reason=reason,
                            visited_rows=visit_idx,
                            visited_orders=tuple(sorted(visited_orders)),
                            intro_ticks=intro_t,
                            loop_ticks=total_ticks - intro_t,
                            total_ticks=total_ticks,
                        )
                    )
                    if max_loops <= 1:
                        break
                    loop_iter = 1
                    loop_anchor = state_key
                    visited_loop = {state_key}
                else:
                    visited_pass1[state_key] = (time_sec, total_ticks)
                    visited_orders.add(order)
            else:
                if state_key == loop_anchor or state_key in visited_loop:
                    loop_iter += 1
                    if loop_iter >= max_loops:
                        break
                    visited_loop = {state_key}
                else:
                    visited_loop.add(state_key)

            row_dur = speed / hz
            end_sec = time_sec + row_dur
            yield _SimulatedStep(
                row_view=PlaybackRowView(
                    visit_idx=visit_idx,
                    subsong_idx=subsong_idx,
                    order_idx=order,
                    row=row,
                    start_sec=time_sec,
                    end_sec=end_sec,
                    ticks=speed,
                    tick_hz=hz,
                    cells=self._snapshot_row_cells(sub, order, row) if include_cells else (),
                ),
                loop_iteration=loop_iter,
            )
            time_sec = end_sec
            total_ticks += speed
            visit_idx += 1

            row += 1
            if row >= RAD_PATTERN_ROWS or line_jump is not None:
                row = line_jump if line_jump is not None else 0
                order += 1
                wrapped = False
                if order >= n_orders:
                    order = 0
                    wrapped = True
                nxt_opt, used_jump = _resolve_order(order)
                if nxt_opt is None:
                    _finish_non_loop("order_end")
                    break
                order = nxt_opt
                if used_jump:
                    last_cycle_cause = "backward_jump"
                elif wrapped:
                    last_cycle_cause = "order_wrap"

    def iter_playback_rows(
        self,
        *,
        subsong: int | None = None,
        include_cells: bool = False,
        max_steps: int = 250_000,
        start_order: int | None = None,
    ) -> Iterator[PlaybackRowView]:
        """Simulate Reality AdLib Tracker playback including order-list jump markers, ``Dxx``, and ``Fxx``.

        Pass ``start_order`` to override ``subsong.start_order``.
        """
        sub_idx, sub = self._resolve_subsong(subsong)
        want_cells, steps_limit = _validate_playback_options(include_cells=include_cells, max_steps=max_steps)
        start_ord = self._validate_start_order(sub, start_order)
        for step in self._simulate_playback_rows(
            sub_idx,
            start_order=start_ord,
            max_loops=1,
            max_steps=steps_limit,
            include_cells=want_cells,
        ):
            yield step.row_view

    def export_instrument(self, index: int) -> RADInstrument:
        """Return a deep copy of the :class:`RADInstrument` at 0-based cell slot ``index`` (``RADInstrument.index == index + 1``)."""
        import copy

        idx = validate_int(index, min_value=0, max_value=RAD_MAX_INSTRUMENTS - 1, name="index")
        target = next((ins for ins in self.instruments if ins.index == idx + 1), None)
        if target is None:
            raise IndexError(f"RADSong has no instrument at 0-based slot {idx} (1-based RAD index {idx + 1}).")
        return copy.deepcopy(target)

    def import_instrument(self, inst: RADInstrument | SBIInstrument, *, index: int | None = None) -> int:
        """Import a :class:`RADInstrument` (or :class:`~pulseroll.SBIInstrument`) into this song.

        ``index`` is the 0-based cell instrument slot (``0..126``, stored as
        1-based ``RADInstrument.index == slot + 1``). When ``index`` is ``None``,
        allocates the lowest free 0-based slot. Returns the 0-based slot index.
        """
        import copy

        from ..opl import SBIInstrument

        if not isinstance(inst, (RADInstrument, SBIInstrument)):
            raise TypeError(f"Expected RADInstrument or SBIInstrument, got {type(inst).__name__}.")

        used_0based = {ins.index - 1 for ins in self.instruments}
        if index is None:
            free = next((i for i in range(RAD_MAX_INSTRUMENTS) if i not in used_0based), None)
            if free is None:
                raise ValueError(f"RADSong has no free instrument slots (max {RAD_MAX_INSTRUMENTS}).")
            slot = free
        else:
            slot = validate_int(index, min_value=0, max_value=RAD_MAX_INSTRUMENTS - 1, name="index")

        if isinstance(inst, SBIInstrument):
            cloned = inst.to_rad_instrument(index=slot + 1)
        else:
            cloned = copy.deepcopy(inst)
            cloned.index = slot + 1

        self.instruments = [ins for ins in self.instruments if ins.index != slot + 1]
        self.instruments.append(cloned)
        self.instruments.sort(key=lambda ins: ins.index)
        return slot

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        data = self._read_source_bytes(source, filename=filename)
        load_rad_into(self, data)

    def to_bytes(self) -> bytes:
        return serialize_rad(self)
