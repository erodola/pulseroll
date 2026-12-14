"""Reality AdLib Tracker (``.rad`` v1.0 & v2.1) DOS OPL2/OPL3 song model."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from typing import Any, BinaryIO

from ..._validation import validate_bool, validate_int, validate_optional_int
from ...effects import Effect, EffectInfo
from ...song import UNSET, Song
from ...timing import TimingSetup
from ...types import Cell, OrderMatrix, Subsong
from ...views import CellView, PlaybackRowView
from .codec import load_rad_into, serialize_rad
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
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 1
    _DIFF_PROPERTIES = ("speed", "slow_timer", "bpm")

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

        orders = OrderMatrix(RAD_N_CHANNELS, [[0] * RAD_N_CHANNELS], max_track_idx=RAD_MAX_PATTERNS - 1)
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

    def _channel_order_track(self, sub: Subsong, order_idx: int, channel: int) -> int | None:
        if order_idx in self.order_jumps:
            return None
        return sub.orders.get(order_idx, channel)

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
                if not updated.note or updated.instrument is not None:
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
            if not text[1:].isdigit():
                raise ValueError(f"RAD effect parameter must be 2 decimal digits (00..99), got {effect!r}.")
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

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_rad_effect(fx)

    def remove_unused_instruments(self) -> dict[int, int]:
        """Remove unreferenced 1-based :class:`RADInstrument` slots and remap main patterns and riffs.

        Returns a ``{old_0based_idx: new_0based_idx}`` remap dictionary matching
        :meth:`Song.remove_unused_instruments`.
        """
        used: set[int] = set()
        sub = self.subsongs[0]
        seen_tracks: set[int] = set()
        for o in range(sub.n_orders):
            if o in self.order_jumps:
                continue
            for ch in range(RAD_N_CHANNELS):
                tr = sub.get_track_at(o, ch)
                if tr is None or id(tr) in seen_tracks:
                    continue
                seen_tracks.add(id(tr))
                for _, cell in tr.iter_nonempty():
                    if cell.instrument is not None:
                        used.add(cell.instrument)
        for riff in self.riffs.values():
            for cell in riff.cells.values():
                if cell.instrument is not None:
                    used.add(cell.instrument)

        # Iteratively include instruments referenced inside kept instruments' own riffs
        inst_by_0based = {ins.index - 1: ins for ins in self.instruments}
        changed = True
        while changed:
            changed = False
            for idx0 in list(used):
                ins = inst_by_0based.get(idx0)
                if ins is not None and ins.riff is not None:
                    for cell in ins.riff.cells.values():
                        if cell.instrument is not None and cell.instrument not in used:
                            used.add(cell.instrument)
                            changed = True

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

        all_tracks_seen: set[int] = set()
        for _, _, tr in sub.iter_unique_tracks():
            if id(tr) in all_tracks_seen:
                continue
            all_tracks_seen.add(id(tr))
            for r, cell in list(tr.iter_nonempty()):
                if cell.instrument is not None and cell.instrument in existing_0based:
                    updated = cell.copy()
                    updated.instrument = remap.get(cell.instrument)
                    tr.set_cell(r, updated)

        def _remap_riff(riff: RADRiff) -> None:
            for pos, cell in list(riff.cells.items()):
                if cell.instrument is not None and cell.instrument in existing_0based:
                    updated = cell.copy()
                    updated.instrument = remap.get(cell.instrument)
                    riff.cells[pos] = updated

        for riff in self.riffs.values():
            _remap_riff(riff)
        for ins in self.instruments:
            if ins.riff is not None:
                _remap_riff(ins.riff)

        return remap

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        raise NotImplementedError("RADSong overrides iter_playback_rows() directly for order-list jump markers.")

    def iter_playback_rows(
        self,
        *,
        subsong: int | None = None,
        include_cells: bool = True,
        max_steps: int = 250_000,
    ) -> Iterator[PlaybackRowView]:
        """Simulate Reality AdLib Tracker playback including order-list jump markers, ``Dxx``, and ``Fxx``."""
        sub_idx, sub = self._resolve_subsong(subsong)
        want_cells = validate_bool(include_cells, name="include_cells")
        steps_limit = validate_int(max_steps, min_value=1, name="max_steps")
        n_orders = sub.n_orders
        if n_orders == 0:
            return

        hz = self._compute_tick_hz()
        speed = self._speed
        visited: set[tuple[int, int]] = set()
        order = 0
        row = 0
        time_sec = 0.0
        visit_idx = 0

        # Resolve initial order jump marker (matching RADPlayer::GetTrack)
        if order in self.order_jumps:
            target = self.order_jumps[order]
            if not (0 <= target < n_orders):
                return
            order = target
            if order in self.order_jumps:
                return

        while True:
            state_key = (order, row)
            if state_key in visited:
                break
            if visit_idx >= steps_limit:
                raise RuntimeError(
                    f"Playback simulation exceeded maximum step limit ({steps_limit}); module may loop infinitely."
                )
            visited.add(state_key)

            line_jump: int | None = None
            row_cells: list[CellView] = []
            for ch in range(RAD_N_CHANNELS):
                pat_idx = sub.orders.get(order, ch)
                tr = sub.get_track(ch, pat_idx)
                cell = tr.peek_cell(row) if (tr is not None and row < tr.n_rows) else Cell()
                if want_cells:
                    row_cells.append(
                        CellView(
                            order,
                            row,
                            ch,
                            pat_idx,
                            cell.note,
                            cell.instrument,
                            cell.volume,
                            cell.effects,
                        )
                    )
                for fx in cell.effects:
                    if fx is None or fx.param is None:
                        continue
                    code = fx.code.upper()
                    if code == "F" and 1 <= fx.param <= 99:
                        speed = fx.param
                    elif code == "D" and 0 <= fx.param < RAD_PATTERN_ROWS:
                        line_jump = fx.param

            row_dur = speed / hz
            end_sec = time_sec + row_dur
            yield PlaybackRowView(
                visit_idx=visit_idx,
                subsong_idx=sub_idx,
                order_idx=order,
                row=row,
                start_sec=time_sec,
                end_sec=end_sec,
                ticks=speed,
                tick_hz=hz,
                cells=tuple(row_cells) if want_cells else (),
            )
            time_sec = end_sec
            visit_idx += 1

            row += 1
            if row >= RAD_PATTERN_ROWS or line_jump is not None:
                row = line_jump if line_jump is not None else 0
                order += 1
                if order >= n_orders:
                    order = 0
                if order in self.order_jumps:
                    target = self.order_jumps[order]
                    if not (0 <= target < n_orders):
                        break
                    order = target
                    if order in self.order_jumps:
                        break

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        del filename
        data = self._read_source_bytes(source)
        load_rad_into(self, data)

    def to_bytes(self) -> bytes:
        return serialize_rad(self)
