"""VT2Song: format-faithful Vortex Tracker II (.vt2) AY-3-8910 / YM2149 song handler."""

from __future__ import annotations

import math
import os
import weakref
from collections.abc import Iterator, Sequence
from dataclasses import replace as _dc_replace
from typing import Any, BinaryIO

from ..._validation import (
    ECHO_NOTE_SLOTS,
    HEX_DIGITS_UPPER,
    NON_TRIGGER_SPECIAL_NOTES,
    parse_note,
    semitone_to_note,
    validate_bool,
    validate_int,
    validate_optional_int,
)
from ...effects import Effect
from ...song import Song
from ...timeline import LegatoMode, NoteEvent, _CellNoteControls, _validate_note_event_args
from ...timing import LoopRules, TimingEvent, TimingSetup, _PlaybackOutcome
from ...types import Cell, Subsong, Track
from ...views import CellView
from .codec import (
    _VT2_NOTE_TABLES,
    DEFAULT_VT2_CHIP_FREQ,
    DEFAULT_VT2_INT_FREQ,
    load_vt2_into,
    serialize_vt2,
)
from .effects import VT2_GLOBAL_EFFECTS, decode_vt2_effect, extract_vt2_timing_events
from .instruments import VT2Ornament, VT2Sample

__all__ = ["VT2Song"]

_HEX_DIGITS = HEX_DIGITS_UPPER
_HEX_OR_DOT = HEX_DIGITS_UPPER | {"."}


class VT2Song(Song):
    """Vortex Tracker II (``.vt2``) plain-text AY-3-8910 / YM2149 module.

    Models a 3-channel (A, B, C) AY module natively, with optional TurboSound
    dual-chip support via :attr:`second_chip`.
    """

    FORMAT_NAME = "vt2"
    FILE_EXTENSIONS = (".vt2",)
    MAX_EFFECT_COLUMNS = 1
    EFFECT_CODE_WIDTH = 2
    ALLOW_MISSING_EFFECT_PARAM = False
    MIN_SEMITONE = 12   # C-1
    MAX_SEMITONE = 107  # B-8
    ALLOWED_SPECIAL_NOTES = frozenset({"off"})
    MIN_VOLUME = 1
    MAX_VOLUME = 15
    GLOBAL_EFFECT_CODES = VT2_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_vt2_effect)
    MAX_INSTRUMENTS = 31
    _DIFF_PROPERTIES = ("int_freq", "speed", "second_chip")

    def __init__(
        self,
        *,
        n_rows: int = 64,
        title: str = "",
        author: str = "",
        version: str = "3.7",
        note_table: int = 1,
        chip_freq: int = DEFAULT_VT2_CHIP_FREQ,
        int_freq: int = DEFAULT_VT2_INT_FREQ,
        speed: int = 3,
    ) -> None:
        rows = validate_int(n_rows, min_value=1, max_value=256, name="n_rows")
        if not isinstance(version, str) or not version:
            raise ValueError("VT2Song version must be a non-empty str.")
        nt = validate_int(note_table, min_value=0, max_value=4, name="note_table")
        cf = validate_int(chip_freq, min_value=1, max_value=100_000_000, name="chip_freq")
        inf = validate_int(int_freq, min_value=100, max_value=10_000_000, name="int_freq")
        spd = validate_int(speed, min_value=1, max_value=255, name="speed")
        hz = inf / 1000.0

        super().__init__(
            n_channels=3,
            n_rows=rows,
            title=title,
            author=author,
            system="AY-3-8910 / YM2149",
            tracker="Vortex Tracker II",
            tick_hz=hz,
            speeds=(spd,),
        )
        self.subsongs = [
            Subsong(
                3,
                n_rows=rows,
                tick_hz=hz,
                speeds=[spd],
                channel_names=["A", "B", "C"],
                max_track_idx=255,
            )
        ]
        self.vortex_header: bool = True
        self.version: str = version
        self.show_info: bool = False
        self.info: str = ""
        self.note_table: int = nt
        self.chip_freq: int = cf
        self._int_freq: int = inf
        self._speed: int = spd
        self.order_colors: list[int] = []
        self.extra_metadata: dict[str, str] = {}
        self.ornaments: list[VT2Ornament] = [VT2Ornament(index=i) for i in range(1, 16)]
        self.instruments: list[VT2Sample] = [VT2Sample(index=i) for i in range(1, 32)]
        self.pattern_env_noise: dict[int, dict[int, tuple[int, int]]] = {}
        self.cell_env_orn: dict[tuple[int, int, int], tuple[int, int | None]] = {}
        self._second_chip: VT2Song | None = None
        self._parent_chips: weakref.WeakSet[VT2Song] = weakref.WeakSet()

    def __getstate__(self) -> dict[str, Any]:
        state = self.__dict__.copy()
        state["_parent_chips"] = None
        return state

    def __setstate__(self, state: dict[str, Any]) -> None:
        self.__dict__.update(state)
        self._parent_chips = weakref.WeakSet()
        if self._second_chip is not None:
            self._second_chip._parent_chips.add(self)

    @property
    def second_chip(self) -> VT2Song | None:
        """Optional second AY chip module for TurboSound 6-channel ``.vt2`` files."""
        return self._second_chip

    @second_chip.setter
    def second_chip(self, value: VT2Song | None) -> None:
        old = self._second_chip
        if value is not None:
            if not isinstance(value, VT2Song):
                raise TypeError(f"Expected VT2Song or None for second_chip, got {type(value).__name__}.")
            if value is self or value._second_chip is not None or bool(self._parent_chips):
                raise ValueError("Nested or self-referential TurboSound second_chip is not supported.")
            if old is not None and old is not value:
                old._parent_chips.discard(self)
            self._second_chip = value
            value._parent_chips.add(self)
            self.system = "TurboSound (2x AY-3-8910 / YM2149)"
        else:
            if old is not None:
                old._parent_chips.discard(self)
            self._second_chip = None
            self.system = "AY-3-8910 / YM2149"

    @property
    def is_turbosound(self) -> bool:
        """Return ``True`` if this module carries a second AY chip (TurboSound 6-channel)."""
        return self._second_chip is not None

    @property
    def int_freq(self) -> int:
        """Interrupt frequency in millihertz (e.g. ``50000`` = 50.0 Hz, ``48828`` = 48.828 Hz)."""
        return self._int_freq

    @int_freq.setter
    def int_freq(self, value: int) -> None:
        self._int_freq = validate_int(value, min_value=100, max_value=10_000_000, name="int_freq")
        if self.subsongs:
            self.subsongs[0].tick_hz = self._int_freq / 1000.0

    @property
    def speed(self) -> int:
        """Initial playback speed in ticks per row (``1..255``)."""
        return self._speed

    @speed.setter
    def speed(self, value: int) -> None:
        self._speed = validate_int(value, min_value=1, max_value=255, name="speed")
        if self.subsongs:
            self.subsongs[0].speeds = [self._speed]

    def _pat_for_order(self, order_idx: int) -> int:
        sub = self.subsongs[0]
        ord_i = validate_int(order_idx, min_value=0, max_value=len(sub.orders) - 1, name="order_idx")
        return sub.orders.get(ord_i, 0)

    def _pattern_len(self, pat_idx: int) -> int:
        sub = self.subsongs[0]
        for ch in range(3):
            tr = sub.tracks[ch].get(pat_idx)
            if tr is not None:
                return tr.n_rows
        return sub.n_rows

    def _track_n_rows(self, sub: Subsong, channel: int, track_idx: int) -> int:
        del sub, channel
        return self._pattern_len(track_idx)

    def get_row_envelope(self, order_idx: int, row: int) -> int:
        """Return the 16-bit AY hardware envelope period (``0..65535``) for ``(order_idx, row)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        return self.pattern_env_noise.get(pat, {}).get(r, (0, 0))[0]

    def set_row_envelope(self, order_idx: int, row: int, period: int) -> None:
        """Set the 16-bit AY hardware envelope period (``0..65535``) for ``(order_idx, row)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        val = validate_int(period, min_value=0, max_value=0xFFFF, name="period")
        cur_noise = self.pattern_env_noise.get(pat, {}).get(r, (0, 0))[1]
        if val == 0 and cur_noise == 0:
            if pat in self.pattern_env_noise:
                self.pattern_env_noise[pat].pop(r, None)
                if not self.pattern_env_noise[pat]:
                    del self.pattern_env_noise[pat]
        else:
            self.pattern_env_noise.setdefault(pat, {})[r] = (val, cur_noise)

    def get_row_noise(self, order_idx: int, row: int) -> int:
        """Return the 5-bit AY noise period (``0..31``) for ``(order_idx, row)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        return self.pattern_env_noise.get(pat, {}).get(r, (0, 0))[1]

    def set_row_noise(self, order_idx: int, row: int, period: int) -> None:
        """Set the 5-bit AY noise period (``0..31``) for ``(order_idx, row)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        val = validate_int(period, min_value=0, max_value=31, name="period")
        cur_env = self.pattern_env_noise.get(pat, {}).get(r, (0, 0))[0]
        if cur_env == 0 and val == 0:
            if pat in self.pattern_env_noise:
                self.pattern_env_noise[pat].pop(r, None)
                if not self.pattern_env_noise[pat]:
                    del self.pattern_env_noise[pat]
        else:
            self.pattern_env_noise.setdefault(pat, {})[r] = (cur_env, val)

    def get_cell_envelope(self, order_idx: int, row: int, channel: int) -> int:
        """Return the per-channel AY envelope shape nibble (``0..15``, ``15`` = disable) at ``(order_idx, row, channel)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        return self.cell_env_orn.get((pat, r, ch), (0, None))[0]

    def set_cell_envelope(self, order_idx: int, row: int, channel: int, envelope_type: int) -> None:
        """Set the per-channel AY envelope shape nibble (``0..15``) at ``(order_idx, row, channel)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        val = validate_int(envelope_type, min_value=0, max_value=15, name="envelope_type")
        cur_orn = self.cell_env_orn.get((pat, r, ch), (0, None))[1]
        if val == 0 and cur_orn is None:
            self.cell_env_orn.pop((pat, r, ch), None)
        else:
            self.cell_env_orn[(pat, r, ch)] = (val, cur_orn)

    def get_cell_ornament(self, order_idx: int, row: int, channel: int) -> int | None:
        """Return the per-channel ornament number (``None`` = unset ``.``, ``0`` = disable, ``1..15`` = ornament)."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        return self.cell_env_orn.get((pat, r, ch), (0, None))[1]

    def set_cell_ornament(self, order_idx: int, row: int, channel: int, ornament: int | None) -> None:
        """Set the per-channel ornament number (``None`` = unset ``.``, ``0`` = disable, ``1..15`` = ornament)."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        val = validate_optional_int(ornament, min_value=0, max_value=15, name="ornament")
        cur_env = self.cell_env_orn.get((pat, r, ch), (0, None))[0]
        if cur_env == 0 and val is None:
            self.cell_env_orn.pop((pat, r, ch), None)
        else:
            self.cell_env_orn[(pat, r, ch)] = (cur_env, val)

    def clear_cell(
        self,
        order_idx: int,
        row: int,
        channel: int,
        *,
        preserve_global_effects: bool = False,
        subsong: int | None = None,
    ) -> None:
        _, sub = self._resolve_subsong(subsong)
        o, r, ch, pat_idx = self._validate_coords(sub, order_idx, row, channel)
        super().clear_cell(o, r, ch, preserve_global_effects=preserve_global_effects, subsong=subsong)
        self.cell_env_orn.pop((pat_idx, r, ch), None)

    def clear_channel_notes(
        self,
        channel: int,
        *,
        preserve_global_effects: bool = True,
        subsong: int | None = None,
    ) -> None:
        _, sub = self._resolve_subsong(subsong)
        ch = validate_int(channel, min_value=0, max_value=sub.n_channels - 1, name="channel")
        pats = {sub.orders.get(o, ch) for o in range(sub.n_orders)}
        super().clear_channel_notes(ch, preserve_global_effects=preserve_global_effects, subsong=subsong)
        for key in [k for k in self.cell_env_orn if k[0] in pats and k[2] == ch]:
            del self.cell_env_orn[key]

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
        """Copy one channel track into this :class:`VT2Song`, supporting variable pattern lengths (1..256)."""
        if not isinstance(other, Song):
            raise TypeError(f"Expected Song for other, got {type(other).__name__}.")
        _, src_sub = other._resolve_subsong(src_subsong)
        _, dst_sub = self._resolve_subsong(dst_subsong)
        src_ch = validate_int(src_channel, min_value=0, max_value=src_sub.n_channels - 1, name="src_channel")
        src_idx = validate_int(src_track_idx, min_value=0, name="src_track_idx")
        src_track = src_sub.get_track(src_ch, src_idx)
        if src_track is None:
            raise KeyError(f"Source track (channel={src_channel}, track={src_track_idx}) does not exist.")
        dst_ch = validate_int(dst_channel, min_value=0, max_value=dst_sub.n_channels - 1, name="dst_channel")
        dst_idx = validate_int(dst_track_idx, min_value=0, max_value=255, name="dst_track_idx")
        if src_track.n_rows > 256:
            raise ValueError(f"Source track has {src_track.n_rows} rows, which exceeds VT2 maximum 256.")
        for other_ch in range(3):
            if other_ch == dst_ch:
                continue
            other_tr = dst_sub.tracks[other_ch].get(dst_idx)
            if other_tr is not None and other_tr.n_rows != src_track.n_rows:
                raise ValueError(
                    f"VT2 pattern {dst_idx} channel {other_ch} has {other_tr.n_rows} rows; "
                    f"cannot copy {src_track.n_rows}-row track into channel {dst_ch}."
                )
        for r_key in self.pattern_env_noise.get(dst_idx, ()):
            if r_key >= src_track.n_rows:
                raise ValueError(
                    f"VT2 pattern {dst_idx} has row envelope/noise at row {r_key}; "
                    f"cannot resize pattern to {src_track.n_rows} rows."
                )
        for p_k, r_k, c_k in self.cell_env_orn:
            if p_k == dst_idx and c_k != dst_ch and r_k >= src_track.n_rows:
                raise ValueError(
                    f"VT2 pattern {dst_idx} channel {c_k} has envelope/ornament at row {r_k}; "
                    f"cannot resize pattern to {src_track.n_rows} rows."
                )

        copied: dict[int, Cell] = {}
        max_cols = dst_sub.effect_columns[dst_ch]
        for r, cell in src_track.iter_nonempty():
            note = self._validate_note_for_channel(cell.note, dst_sub, dst_ch)
            inst = self._validate_instrument_value(cell.instrument)
            vol = None if (self.MIN_VOLUME is None or cell.volume is None) else self._validate_volume_value(cell.volume)
            fx_list = [self._coerce_effect(fx) for fx in cell.effects[:max_cols]]
            copied[r] = Cell(note, inst, vol, fx_list)
        dst_sub.set_track(dst_ch, dst_idx, Track._from_cells(src_track.n_rows, copied, name=src_track.name))

        # Snapshot source cell_env_orn BEFORE clearing destination (handles self-copy in place)
        src_eo: list[tuple[int, tuple[int, int | None]]] = []
        if isinstance(other, VT2Song):
            src_eo = [
                (r, val)
                for (p, r, ch), val in other.cell_env_orn.items()
                if p == src_idx and ch == src_ch and r < src_track.n_rows
            ]
        for key in [k for k in self.cell_env_orn if k[0] == dst_idx and k[2] == dst_ch]:
            del self.cell_env_orn[key]
        for r, val in src_eo:
            self.cell_env_orn[(dst_idx, r, dst_ch)] = val

    def remove_unused_tracks(self, *, subsong: int | None = None) -> dict[tuple[int | None, int], int]:
        """Compact unreferenced VT2 patterns while remapping ``pattern_env_noise`` and ``cell_env_orn``."""
        mapping = super().remove_unused_tracks(subsong=subsong)
        ch0_remap = {old: new for (ch, old), new in mapping.items() if ch == 0}

        new_env_noise: dict[int, dict[int, tuple[int, int]]] = {}
        for old_pat, row_map in self.pattern_env_noise.items():
            if old_pat in ch0_remap:
                new_env_noise[ch0_remap[old_pat]] = dict(row_map)
        self.pattern_env_noise = new_env_noise

        new_cell_eo: dict[tuple[int, int, int], tuple[int, int | None]] = {}
        for (old_pat, row, ch), val in self.cell_env_orn.items():
            new_pat = mapping.get((ch, old_pat))
            if new_pat is not None:
                new_cell_eo[(new_pat, row, ch)] = val
        self.cell_env_orn = new_cell_eo
        return mapping

    def remove_unused_instruments(self) -> dict[int, int]:
        """Compact referenced :class:`VT2Sample` slots into 1..N, clearing remaining slots in the 31-sample bank."""
        used: set[int] = set()
        for idx in range(len(self.subsongs)):
            used.update(self.get_used_instruments(scope="order", order="sorted", subsong=idx))

        existing_0based = {smp.index - 1 for smp in self.instruments}
        kept = [smp for smp in self.instruments if (smp.index - 1) in used]
        kept.sort(key=lambda s: s.index)
        remap: dict[int, int] = {}
        for new_0based, smp in enumerate(kept):
            remap[smp.index - 1] = new_0based
            smp.index = new_0based + 1
        while len(kept) < self.MAX_INSTRUMENTS:
            kept.append(VT2Sample(index=len(kept) + 1))
        self.instruments = kept
        self._remap_track_instruments(lambda ins: remap.get(ins) if ins in existing_0based else ins)
        return remap

    def add_subsong(self, name: str = "") -> int:
        raise NotImplementedError("Vortex Tracker II (.vt2) supports only one subsong per chip.")

    def _coerce_effect(self, effect: object) -> Effect | None:
        if isinstance(effect, str):
            cleaned = effect.strip().upper()
            if not cleaned or cleaned == "....":
                return None
            if len(cleaned) == 4 and all(ch in _HEX_OR_DOT for ch in cleaned):
                normalized = cleaned.replace(".", "0")
                if normalized == "0000":
                    return None
                return Effect(normalized[:2], int(normalized[2:], 16))
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        if len(fx.code) != 2 or not all(ch in _HEX_DIGITS for ch in fx.code):
            raise ValueError(f"VT2 effect code must be 2 uppercase hex digits (command+delay), got {fx.code!r}.")
        if fx.code == "00" and (fx.param is None or fx.param == 0):
            return None
        return fx

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "AY-3-8910 #1" if self._second_chip is not None else "AY-3-8910"

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        """Resolve VT2 pitch from the active ``note_table`` period table and ``chip_freq``."""
        del subsong_idx, channel, instrument
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        abs_semi = octave * 12 + semi + transpose
        eff_note = semitone_to_note(abs_semi)
        note_idx = abs_semi - 12  # C-1 == 0 .. B-8 == 95
        if 0 <= note_idx < 96:
            tbl = _VT2_NOTE_TABLES[self.note_table] if 0 <= self.note_table < len(_VT2_NOTE_TABLES) else _VT2_NOTE_TABLES[1]
            period = tbl[note_idx]
            if period > 0:
                freq_hz = self.chip_freq / (16.0 * period)
                midi = round(69.0 + 12.0 * math.log2(freq_hz / 440.0))
                return eff_note, midi if 0 <= midi <= 127 else None
        midi = round(abs_semi + 12 + 12.0 * math.log2(self.chip_freq / DEFAULT_VT2_CHIP_FREQ))
        return eff_note, midi if 0 <= midi <= 127 else None

    def _song_chips(self, subsong_indices: Sequence[int] | None = None) -> list[str]:
        del subsong_indices
        if self._second_chip is not None:
            return ["AY-3-8910 #1", "AY-3-8910 #2"]
        return ["AY-3-8910"]

    def _auxiliary_song(self) -> Song | None:
        return self._second_chip

    def _supports_single_pass_export(self) -> bool:
        return (
            self._second_chip is None
            and type(self).iter_note_events is VT2Song.iter_note_events
            and type(self)._combine_loop_outcome is VT2Song._combine_loop_outcome
        )

    def _instrument_slot(self, list_idx: int, inst: Any) -> int:
        return (inst.index - 1) if isinstance(inst, VT2Sample) else list_idx

    def _midi_stream_source(
        self,
        subsong_idx: int,
        *,
        max_loops: int,
        max_seconds: float | None,
        max_steps: int,
        start_order: int | None,
        legato_mode: LegatoMode,
        include_second_chip: bool,
        end_sec_out: list[float] | None = None,
    ) -> tuple[Iterator[NoteEvent], int, dict[int, str | None]]:
        events = self.iter_note_events(
            subsong=subsong_idx,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
            include_second_chip=include_second_chip,
        )
        sub = self.subsongs[subsong_idx]
        chip2 = self._second_chip
        if end_sec_out is not None:
            o1 = self._simulate_outcome(
                subsong_idx,
                start_order=start_order,
                max_steps=max_steps,
                steady_state_loops=True,
            )
            if include_second_chip and chip2 is not None and chip2.subsongs[0].n_orders > 0 and (
                start_order is None or start_order < chip2.subsongs[0].n_orders
            ):
                o2 = chip2._simulate_outcome(
                    subsong_idx,
                    start_order=start_order,
                    max_steps=max_steps,
                    steady_state_loops=True,
                )
                outcome = self._combine_two_outcomes(o1, o2)
            else:
                outcome = o1
            nat = (
                outcome.intro_seconds + max_loops * outcome.loop_seconds
                if (outcome.loops and outcome.loop_seconds > 0.0)
                else outcome.total_seconds
            )
            end_sec_out.append(min(nat, max_seconds) if max_seconds is not None else nat)
        if include_second_chip and chip2 is not None:
            chips: dict[int, str | None] = {ch: "AY-3-8910 #1" for ch in range(sub.n_channels)}
            base = sub.n_channels
            for ch2 in range(chip2.n_channels):
                chips[base + ch2] = "AY-3-8910 #2"
            return events, sub.n_channels + chip2.n_channels, chips
        chips = {ch: self._channel_chip(subsong_idx, ch) for ch in range(sub.n_channels)}
        return events, sub.n_channels, chips

    def _midi_channel_name(self, subsong_idx: int, channel: int, chip_hint: str | None) -> str:
        sub = self.subsongs[subsong_idx]
        if 0 <= channel < 3:
            default_vt2 = ("A", "B", "C")[channel]
            cname = sub.channel_names[channel].strip() if channel < len(sub.channel_names) else ""
            if cname and cname != default_vt2:
                return cname
            prefix = chip_hint or ("AY-3-8910 #1" if self._second_chip is not None else "AY-3-8910")
            return f"{prefix} {default_vt2}"
        if self._second_chip is not None and 3 <= channel < 6:
            aux_ch = channel - 3
            default_vt2 = ("A", "B", "C")[aux_ch]
            aux_sub = self._second_chip.subsongs[0]
            cname = aux_sub.channel_names[aux_ch].strip() if aux_ch < len(aux_sub.channel_names) else ""
            if cname and cname != default_vt2:
                return cname
            prefix = chip_hint or "AY-3-8910 #2"
            return f"{prefix} {default_vt2}"
        return super()._midi_channel_name(subsong_idx, channel, chip_hint)

    def get_duration(
        self,
        *,
        subsong: int | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
    ) -> float:
        """Compute playback duration in seconds (spanning both chips on TurboSound modules).

        :param subsong: 0-based subsong index (defaults to :attr:`~pulseroll.song.Song.current_subsong`).
        :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
        :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
            On TurboSound modules, if ``start_order`` is at or beyond ``second_chip.n_orders``
            (or ``second_chip`` has no orders), only Chip 1 is simulated.
        """
        _, sub = self._resolve_subsong(subsong)
        start_ord = self._validate_start_order(sub, start_order)
        dur1 = super().get_duration(subsong=subsong, max_steps=max_steps, start_order=start_ord)
        chip2 = self._second_chip
        if chip2 is None:
            return dur1
        chip2_orders = chip2.subsongs[0].n_orders
        if chip2_orders == 0 or (start_ord is not None and start_ord >= chip2_orders):
            return dur1
        dur2 = chip2.get_duration(subsong=subsong, max_steps=max_steps, start_order=start_ord)
        return max(dur1, dur2)

    @staticmethod
    def _combine_two_outcomes(o1: _PlaybackOutcome, o2: _PlaybackOutcome) -> _PlaybackOutcome:
        """Combine Chip 1 and Chip 2 loop outcomes while always preserving Chip 1's ``visited_orders``."""
        if o2.termination_reason == "empty":
            return o1
        if o1.termination_reason == "empty":
            return _dc_replace(o2, visited_orders=o1.visited_orders, first_order=o1.first_order)
        if o1.loops and o2.loops:
            intro_sec = max(o1.intro_seconds, o2.intro_seconds)
            loop_sec = max(o1.loop_seconds, o2.loop_seconds)
            intro_ticks = max(o1.intro_ticks, o2.intro_ticks)
            loop_ticks = max(o1.loop_ticks, o2.loop_ticks)
            dom = o1 if o1.total_seconds >= o2.total_seconds else o2
            return _PlaybackOutcome(
                loops=True,
                intro_seconds=intro_sec,
                loop_seconds=loop_sec,
                total_seconds=intro_sec + loop_sec,
                loop_target=o1.loop_target,
                termination_reason=dom.termination_reason,
                visited_rows=max(o1.visited_rows, o2.visited_rows),
                visited_orders=o1.visited_orders,
                intro_ticks=intro_ticks,
                loop_ticks=loop_ticks,
                total_ticks=intro_ticks + loop_ticks,
                first_order=o1.first_order,
            )
        if o1.loops or o2.loops:
            looping = o1 if o1.loops else o2
            non_loop = o2 if o1.loops else o1
            intro_sec = max(looping.intro_seconds, non_loop.total_seconds)
            intro_ticks = max(looping.intro_ticks, non_loop.total_ticks)
            return _PlaybackOutcome(
                loops=True,
                intro_seconds=intro_sec,
                loop_seconds=looping.loop_seconds,
                total_seconds=intro_sec + looping.loop_seconds,
                loop_target=looping.loop_target,
                termination_reason=looping.termination_reason,
                visited_rows=max(o1.visited_rows, o2.visited_rows),
                visited_orders=o1.visited_orders,
                intro_ticks=intro_ticks,
                loop_ticks=looping.loop_ticks,
                total_ticks=intro_ticks + looping.loop_ticks,
                first_order=o1.first_order,
            )
        dom = o1 if o1.total_seconds >= o2.total_seconds else o2
        return _dc_replace(
            dom,
            visited_orders=o1.visited_orders,
            visited_rows=max(o1.visited_rows, o2.visited_rows),
            first_order=o1.first_order,
        )

    def _combine_loop_outcome(
        self,
        sub_idx: int,
        outcome1: _PlaybackOutcome,
        *,
        start_order: int | None,
        max_steps: int,
    ) -> _PlaybackOutcome:
        chip2 = self._second_chip
        if chip2 is None:
            return outcome1
        chip2_orders = chip2.subsongs[0].n_orders
        if chip2_orders == 0 or (start_order is not None and start_order >= chip2_orders):
            return outcome1
        outcome2 = chip2._simulate_outcome(
            sub_idx,
            start_order=start_order,
            max_steps=max_steps,
            steady_state_loops=True,
        )
        return self._combine_two_outcomes(outcome1, outcome2)

    def _extra_subsong_has_notes(
        self,
        sub_idx: int,
        *,
        start_order: int | None = None,
        max_steps: int = 250_000,
    ) -> bool:
        del sub_idx
        chip2 = self._second_chip
        if chip2 is None:
            return False
        sub2 = chip2.subsongs[0]
        if sub2.n_orders == 0 or (start_order is not None and start_order >= sub2.n_orders):
            return False
        out2 = chip2._simulate_outcome(0, start_order=start_order, max_steps=max_steps, steady_state_loops=True)
        for o in out2.visited_orders:
            order_row = sub2.orders._rows[o]
            for ch, tid in enumerate(order_row):
                tr = sub2.tracks[ch].get(tid)
                if tr is None:
                    continue
                for _, cell in tr.iter_nonempty():
                    if cell.note and cell.note not in NON_TRIGGER_SPECIAL_NOTES and cell.note not in ECHO_NOTE_SLOTS:
                        return True
        return False

    @staticmethod
    def _has_speed_effects(sub: Subsong) -> bool:
        for _, _, tr in sub.iter_unique_tracks():
            for _, cell in tr.iter_nonempty():
                for fx in cell.effects:
                    if fx is not None and fx.code.startswith(("B", "b")):
                        return True
        return False

    @staticmethod
    def _order_row_counts(sub: Subsong) -> list[int]:
        counts: list[int] = []
        banks = sub.tracks
        for order_row in sub.orders._rows:
            pat_idx = order_row[0]
            r_cnt = sub.n_rows
            for ch in range(3):
                tr = banks[ch].get(pat_idx)
                if tr is not None:
                    r_cnt = tr.n_rows
                    break
            counts.append(r_cnt)
        return counts

    def _chips_share_identical_timing(self, chip2: VT2Song, *, start_order: int | None = None) -> bool:
        sub1 = self.subsongs[0]
        sub2 = chip2.subsongs[0]
        if (
            sub1.n_orders == 0
            or sub1.n_orders != sub2.n_orders
            or (start_order is None and sub1.start_order != sub2.start_order)
            or sub1.restart_order != sub2.restart_order
            or self._int_freq != chip2._int_freq
            or self._speed != chip2._speed
        ):
            return False
        if self._order_row_counts(sub1) != self._order_row_counts(sub2):
            return False
        return not self._has_speed_effects(sub1) and not self._has_speed_effects(sub2)

    @staticmethod
    def _merge_dual_chip_events(
        it1: Iterator[NoteEvent],
        it2: Iterator[NoteEvent],
        *,
        same_clock: bool,
    ) -> Iterator[NoteEvent]:
        """Merge Chip 1 (ch 0..2) and Chip 2 (ch 3..5) event streams in exact chronological order."""
        e1 = next(it1, None)
        e2 = next(it2, None)
        while e1 is not None and e2 is not None:
            if same_clock:
                take_first = e1.start_tick <= e2.start_tick
            else:
                take_first = e1.start_seconds <= e2.start_seconds + 1e-9
            if take_first:
                yield e1
                e1 = next(it1, None)
            else:
                yield e2
                e2 = next(it2, None)
        if e1 is not None:
            yield e1
            yield from it1
        elif e2 is not None:
            yield e2
            yield from it2

    def iter_note_events(
        self,
        subsong: int | None = None,
        *,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
        legato_mode: LegatoMode = "merge",
        include_second_chip: bool = True,
    ) -> Iterator[NoteEvent]:
        """Simulate playback and yield :class:`~pulseroll.timeline.NoteEvent` instances.

        For TurboSound dual-chip modules (:attr:`second_chip` is not ``None``),
        ``include_second_chip=True`` (default) synchronizes Chip 1 (channels ``0..2``,
        ``chip="AY-3-8910 #1"``) and Chip 2 (channels ``3..5``,
        ``chip="AY-3-8910 #2"``) to a common playback horizon and merges them
        chronologically by ``(start_seconds, channel)``. Pass ``include_second_chip=False``
        to stream Chip 1 alone.

        :param subsong: 0-based subsong index (defaults to :attr:`~pulseroll.song.Song.current_subsong`).
        :param max_loops: Number of steady-state loop iterations to simulate (default ``1``).
        :param max_seconds: Optional playback horizon in seconds.
        :param max_steps: Maximum visited rows safety bound before raising :exc:`RuntimeError`.
        :param start_order: Optional 0-based order index overriding ``subsong.start_order``.
            On TurboSound modules, if ``start_order`` is at or beyond ``second_chip.n_orders``
            (or ``second_chip`` has no orders), only Chip 1 is streamed.
        :param legato_mode: ``"merge"`` (default) or ``"split"``.
        :param include_second_chip: When ``True`` (default), merge ``second_chip`` channels ``3..5``.
        """
        include_second = validate_bool(include_second_chip, name="include_second_chip")
        sub_idx, _sub, loops_limit, sec_limit, steps_limit, start_ord = _validate_note_event_args(
            self,
            subsong,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
        )
        if sec_limit is not None and sec_limit == 0.0:
            return iter(())

        if not include_second or self._second_chip is None:
            return super().iter_note_events(
                subsong=sub_idx,
                max_loops=loops_limit,
                max_seconds=sec_limit,
                max_steps=steps_limit,
                start_order=start_ord,
                legato_mode=legato_mode,
            )

        chip2 = self._second_chip
        chip2_orders = chip2.subsongs[0].n_orders
        if chip2_orders == 0 or (start_ord is not None and start_ord >= chip2_orders):
            return super().iter_note_events(
                subsong=sub_idx,
                max_loops=loops_limit,
                max_seconds=sec_limit,
                max_steps=steps_limit,
                start_order=start_ord,
                legato_mode=legato_mode,
            )

        # Fast path: when both chips share identical timing, order count, start/restart order,
        # per-order row lengths, and have no Bxxx speed commands, skip both pre-passes.
        if self._chips_share_identical_timing(chip2, start_order=start_ord):
            loops1 = loops2 = loops_limit
            cap1 = cap2 = sec_limit
            clamp_song_end1 = clamp_song_end2 = False
        else:
            o1 = self._simulate_outcome(
                sub_idx,
                start_order=start_ord,
                max_steps=steps_limit,
                steady_state_loops=True,
            )
            o2 = chip2._simulate_outcome(
                sub_idx,
                start_order=start_ord,
                max_steps=steps_limit,
                steady_state_loops=True,
            )
            combined = self._combine_two_outcomes(o1, o2)
            if combined.loops and combined.loop_seconds > 0.0:
                natural_target = combined.intro_seconds + loops_limit * combined.loop_seconds
            else:
                natural_target = combined.total_seconds
            eps = 1e-9
            capped_by_sec_limit = sec_limit is not None and sec_limit <= natural_target + eps
            target_horizon = min(natural_target, sec_limit) if sec_limit is not None else natural_target

            def _chip_loops_and_cap(out: _PlaybackOutcome) -> tuple[int, float | None, bool]:
                if not out.loops or out.loop_seconds <= 0.0:
                    return loops_limit, sec_limit, False
                natural_h = out.intro_seconds + loops_limit * out.loop_seconds
                if natural_h + eps < target_horizon:
                    needed = max(
                        loops_limit,
                        math.ceil((target_horizon - out.intro_seconds - eps) / out.loop_seconds),
                    )
                    extended_h = out.intro_seconds + needed * out.loop_seconds
                    if capped_by_sec_limit:
                        return needed, target_horizon, False
                    if extended_h > target_horizon + eps:
                        return needed, target_horizon, True
                    return needed, None, False
                if natural_h > target_horizon + eps:
                    if capped_by_sec_limit:
                        return loops_limit, target_horizon, False
                    return loops_limit, target_horizon, True
                return loops_limit, sec_limit, False

            loops1, cap1, clamp_song_end1 = _chip_loops_and_cap(o1)
            loops2, cap2, clamp_song_end2 = _chip_loops_and_cap(o2)

        chip1_iter = super().iter_note_events(
            subsong=sub_idx,
            max_loops=loops1,
            max_seconds=cap1,
            max_steps=steps_limit,
            start_order=start_ord,
            legato_mode=legato_mode,
        )
        if clamp_song_end1:
            chip1_iter = (
                _dc_replace(ev, end_reason="song_end") if ev.end_reason == "max_seconds" else ev
                for ev in chip1_iter
            )

        chip2_raw = chip2.iter_note_events(
            subsong=sub_idx,
            max_loops=loops2,
            max_seconds=cap2,
            max_steps=steps_limit,
            start_order=start_ord,
            legato_mode=legato_mode,
            include_second_chip=False,
        )
        chip2_iter = (
            _dc_replace(
                ev,
                channel=ev.channel + 3,
                chip="AY-3-8910 #2",
                end_reason="song_end" if (clamp_song_end2 and ev.end_reason == "max_seconds") else ev.end_reason,
            )
            for ev in chip2_raw
        )
        return self._merge_dual_chip_events(
            chip1_iter,
            chip2_iter,
            same_clock=(self._int_freq == chip2._int_freq),
        )

    def to_midi(
        self,
        *,
        subsong: int | None = None,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
        legato_mode: LegatoMode = "merge",
        ticks_per_beat: int = 480,
        bpm: float | None = None,
        velocity: int = 100,
        include_volume_cc: bool = True,
        include_program_changes: bool = True,
        include_pitch_bend: bool = False,
        include_empty_channels: bool = False,
        include_second_chip: bool = True,
        gm_percussion: bool = False,
    ) -> bytes:
        """Export this VT2 song as a Standard MIDI File (SMF Type 1) byte buffer.

        On TurboSound dual-chip modules, ``include_second_chip=True`` (default) exports
        both Chip 1 (channels ``0..2``) and Chip 2 (channels ``3..5``).
        """
        from ...midi import song_to_midi

        return song_to_midi(
            self,
            subsong=subsong,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
            ticks_per_beat=ticks_per_beat,
            bpm=bpm,
            velocity=velocity,
            include_volume_cc=include_volume_cc,
            include_program_changes=include_program_changes,
            include_pitch_bend=include_pitch_bend,
            include_empty_channels=include_empty_channels,
            include_second_chip=include_second_chip,
            gm_percussion=gm_percussion,
        )

    def save_midi(
        self,
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        subsong: int | None = None,
        max_loops: int = 1,
        max_seconds: float | None = None,
        max_steps: int = 250_000,
        start_order: int | None = None,
        legato_mode: LegatoMode = "merge",
        ticks_per_beat: int = 480,
        bpm: float | None = None,
        velocity: int = 100,
        include_volume_cc: bool = True,
        include_program_changes: bool = True,
        include_pitch_bend: bool = False,
        include_empty_channels: bool = False,
        include_second_chip: bool = True,
        gm_percussion: bool = False,
    ) -> None:
        """Write this VT2 song as a Standard MIDI File (SMF Type 1) to ``target``."""
        from ...midi import save_song_midi

        save_song_midi(
            self,
            target,
            subsong=subsong,
            max_loops=max_loops,
            max_seconds=max_seconds,
            max_steps=max_steps,
            start_order=start_order,
            legato_mode=legato_mode,
            ticks_per_beat=ticks_per_beat,
            bpm=bpm,
            velocity=velocity,
            include_volume_cc=include_volume_cc,
            include_program_changes=include_program_changes,
            include_pitch_bend=include_pitch_bend,
            include_empty_channels=include_empty_channels,
            include_second_chip=include_second_chip,
            gm_percussion=gm_percussion,
        )

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        tone_porta = any(
            fx is not None and fx.code.upper().startswith("3") and fx.param is not None and fx.param > 0
            for fx in cell.effects
        )
        return _CellNoteControls(tone_portamento=tone_porta)

    def _timing_setup(self, subsong: int) -> TimingSetup:
        _, sub = self._resolve_subsong(subsong)

        def _rows_for(order_idx: int) -> int:
            pat_idx = sub.orders.get(order_idx, 0)
            for ch in range(3):
                tr = sub.tracks[ch].get(pat_idx)
                if tr is not None:
                    return tr.n_rows
            return sub.n_rows

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            fxs = self._collect_row_effects(sub, order_idx, row)
            return extract_vt2_timing_events(fxs) if fxs else []

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=_rows_for,
            row_events=_row_events,
            tick_hz=self._int_freq / 1000.0,
            speeds=(self._speed,),
            start_order=sub.start_order,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(reset_loops_on_order_change=True),
        )

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str | os.PathLike[str] | None = None,
    ) -> None:
        raw = self._read_source_bytes(source, filename=filename)
        load_vt2_into(self, raw)

    def to_bytes(self) -> bytes:
        return serialize_vt2(self)
