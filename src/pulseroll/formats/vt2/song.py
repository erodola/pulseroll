"""VT2Song: format-faithful Vortex Tracker II (.vt2) AY-3-8910 / YM2149 song handler."""

from __future__ import annotations

import os
from typing import BinaryIO

from ..._validation import validate_int
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import Subsong
from .codec import (
    DEFAULT_VT2_CHIP_FREQ,
    DEFAULT_VT2_INT_FREQ,
    load_vt2_into,
    serialize_vt2,
)
from .effects import VT2_GLOBAL_EFFECTS, decode_vt2_effect, extract_vt2_timing_events
from .instruments import VT2Ornament, VT2Sample

__all__ = ["VT2Song"]

_HEX_DIGITS = frozenset("0123456789ABCDEF")
_HEX_OR_DOT = frozenset("0123456789ABCDEF.")


class VT2Song(Song):
    """Vortex Tracker II (``.vt2``) plain-text AY-3-8910 / YM2149 module.

    Models a 3-channel (A, B, C) AY module natively, with optional TurboSound
    dual-chip support via :attr:`second_chip`.
    """

    FORMAT_NAME = "vt2"
    MAX_EFFECT_COLUMNS = 1
    EFFECT_CODE_WIDTH = 2
    ALLOW_MISSING_EFFECT_PARAM = False
    MIN_SEMITONE = 12   # C-1
    MAX_SEMITONE = 107  # B-8
    ALLOWED_SPECIAL_NOTES = frozenset({"off"})
    MIN_VOLUME = 1
    MAX_VOLUME = 15
    GLOBAL_EFFECT_CODES = VT2_GLOBAL_EFFECTS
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
        self.ornaments: list[VT2Ornament] = [VT2Ornament(index=1)]
        self.instruments: list[VT2Sample] = [VT2Sample(index=1)]
        self.pattern_env_noise: dict[int, dict[int, tuple[int, int]]] = {}
        self.cell_env_orn: dict[tuple[int, int, int], tuple[int, int]] = {}
        self._second_chip: VT2Song | None = None

    @property
    def second_chip(self) -> VT2Song | None:
        """Optional second AY chip module for TurboSound 6-channel ``.vt2`` files."""
        return self._second_chip

    @second_chip.setter
    def second_chip(self, value: VT2Song | None) -> None:
        if value is not None:
            if not isinstance(value, VT2Song):
                raise TypeError(f"Expected VT2Song or None for second_chip, got {type(value).__name__}.")
            if value is self or value._second_chip is not None:
                raise ValueError("Nested or self-referential TurboSound second_chip is not supported.")
            self._second_chip = value
            self.system = "TurboSound (2x AY-3-8910 / YM2149)"
        else:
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
        return self.cell_env_orn.get((pat, r, ch), (0, 0))[0]

    def set_cell_envelope(self, order_idx: int, row: int, channel: int, envelope_type: int) -> None:
        """Set the per-channel AY envelope shape nibble (``0..15``) at ``(order_idx, row, channel)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        val = validate_int(envelope_type, min_value=0, max_value=15, name="envelope_type")
        cur_orn = self.cell_env_orn.get((pat, r, ch), (0, 0))[1]
        if val == 0 and cur_orn == 0:
            self.cell_env_orn.pop((pat, r, ch), None)
        else:
            self.cell_env_orn[(pat, r, ch)] = (val, cur_orn)

    def get_cell_ornament(self, order_idx: int, row: int, channel: int) -> int:
        """Return the per-channel ornament number (``0..15``) at ``(order_idx, row, channel)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        return self.cell_env_orn.get((pat, r, ch), (0, 0))[1]

    def set_cell_ornament(self, order_idx: int, row: int, channel: int, ornament: int) -> None:
        """Set the per-channel ornament number (``0..15``) at ``(order_idx, row, channel)``."""
        pat = self._pat_for_order(order_idx)
        r = validate_int(row, min_value=0, max_value=self._pattern_len(pat) - 1, name="row")
        ch = validate_int(channel, min_value=0, max_value=2, name="channel")
        val = validate_int(ornament, min_value=0, max_value=15, name="ornament")
        cur_env = self.cell_env_orn.get((pat, r, ch), (0, 0))[0]
        if cur_env == 0 and val == 0:
            self.cell_env_orn.pop((pat, r, ch), None)
        else:
            self.cell_env_orn[(pat, r, ch)] = (cur_env, val)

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

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_vt2_effect(fx)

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
            fxs: list[Effect] = []
            for ch in range(3):
                tr = sub.get_track_at(order_idx, ch)
                if tr is None or row >= tr.n_rows:
                    continue
                cell = tr.peek_cell(row)
                for fx in cell.effects:
                    if fx is not None:
                        fxs.append(fx)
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
        filename: str = "",
    ) -> None:
        raw = self._read_source_bytes(source)
        load_vt2_into(self, raw)

    def to_bytes(self) -> bytes:
        return serialize_vt2(self)
