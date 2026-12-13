"""AHXSong and HVLSong: format-faithful AHX and HivelyTracker song handlers."""

from __future__ import annotations

import os
from typing import BinaryIO

from ..._validation import validate_int
from ...effects import Effect, EffectInfo
from ...song import Song
from ...timing import LoopRules, TimingEvent, TimingSetup
from ...types import Subsong, Track
from .codec import load_ahx_or_hvl, serialize_ahx, serialize_hvl
from .effects import AHX_GLOBAL_EFFECTS, decode_ahx_effect, extract_ahx_timing_events
from .instruments import AHXInstrument

__all__ = ["AHXSong", "HVLSong"]


class _AHXBaseSong(Song):
    """Shared base for AHX (``.ahx``) and HivelyTracker (``.hvl``) modules."""

    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    MIN_SEMITONE = 12   # C-1
    MAX_SEMITONE = 71   # B-5
    ALLOWED_SPECIAL_NOTES: frozenset[str] = frozenset()
    MIN_VOLUME = None
    MAX_VOLUME = None
    GLOBAL_EFFECT_CODES = AHX_GLOBAL_EFFECTS
    MAX_INSTRUMENTS = 63
    IMMUTABLE_SHARED_TRACK_ZERO = True
    _DIFF_SKIP = frozenset({"format_version", "track_pool", "_speed_multiplier"})

    def __init__(
        self,
        *,
        n_channels: int = 4,
        n_rows: int = 64,
        title: str = "",
        speed_multiplier: int = 1,
        mixgain: int = 100,
        stereo_mode: int = 2,
        fx_columns: int = 1,
    ) -> None:
        mult = validate_int(speed_multiplier, min_value=1, max_value=4, name="speed_multiplier")
        rows = validate_int(n_rows, min_value=1, max_value=64, name="n_rows")
        super().__init__(
            n_channels=n_channels,
            n_rows=rows,
            title=title,
            system="Amiga Chip Synth",
            tracker="HivelyTracker" if fx_columns == 2 else "AHX",
            tick_hz=50.0 * mult,
            speeds=(6,),
            shared_track_pool=True,
            supports_transposes=True,
        )
        self.subsong.orders._max_track_idx = 255
        self.subsong.effect_columns = [fx_columns] * n_channels
        self.track_pool: dict[int, Track] = self.subsong.tracks[0]
        self._blank_track0: bool = True
        self.format_version: int = 1
        self._speed_multiplier: int = mult
        self.mixgain: int = validate_int(mixgain, min_value=0, max_value=255, name="mixgain")
        self.stereo_mode: int = validate_int(stereo_mode, min_value=0, max_value=4, name="stereo_mode")
        self.instruments: list[AHXInstrument] = []

    def _is_immutable_track(self, sub: Subsong, track_idx: int) -> bool:
        return self._blank_track0 and sub.shared_track_pool and track_idx == 0

    @property
    def speed_multiplier(self) -> int:
        """Frame timing multiplier (1 = 50 Hz .. 4 = 200 Hz)."""
        return self._speed_multiplier

    @speed_multiplier.setter
    def speed_multiplier(self, value: int) -> None:
        mult = validate_int(value, min_value=1, max_value=4, name="speed_multiplier")
        self._speed_multiplier = mult
        for sub in self.subsongs:
            sub.tick_hz = 50.0 * mult

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        if len(fx.code) != 1 or fx.code not in "0123456789ABCDEF":
            raise ValueError(f"AHX/HVL effect code must be a single hex digit '0'..'F', got {fx.code!r}.")
        if fx.code == "0" and fx.param == 0:
            raise ValueError("AHX/HVL effect '000' encodes an empty slot; pass None to clear.")
        return fx

    def remove_subsong(self, idx: int) -> None:
        target = validate_int(idx, min_value=0, max_value=len(self.subsongs) - 1, name="subsong")
        if target == 0:
            raise ValueError("Cannot remove AHX/HVL subsong 0 (main song).")
        super().remove_subsong(target)

    def add_subsong(self, name: str = "", *, start_order: int = 0) -> int:
        if not isinstance(name, str):
            raise TypeError(f"Expected str for subsong name, got {type(name).__name__}.")
        if name:
            raise ValueError(f"{self.FORMAT_NAME.upper()} format does not store per-subsong names; pass name=''.")
        base = self.subsongs[0]
        st = validate_int(start_order, min_value=0, max_value=base.n_orders - 1, name="start_order")
        new_sub = Subsong(
            base.n_channels,
            n_rows=base.n_rows,
            name="",
            orders=base.orders,
            tracks=[self.track_pool for _ in range(base.n_channels)],
            shared_track_pool=True,
            effect_columns=list(base.effect_columns),
            tick_hz=50.0 * self.speed_multiplier,
            speeds=[6],
            start_order=st,
            restart_order=base.restart_order,
            supports_transposes=True,
            max_track_idx=255,
        )
        self.subsongs.append(new_sub)
        return len(self.subsongs) - 1

    def decode_effect(self, effect: Effect | str) -> EffectInfo:
        fx = self._coerce_effect(effect)
        if fx is None:
            raise ValueError("Cannot decode an empty effect.")
        return decode_ahx_effect(fx)

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        trkl = sub.n_rows
        pos_jump_hi_state = [0]
        last_order = [-1]

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            # In HivelyTracker replay.c (lines 1910-1927), natural end-of-track order advance
            # goes through the ht_PatternBreak block and resets ht_PosJump = 0.
            if order_idx != last_order[0]:
                pos_jump_hi_state[0] = 0
                last_order[0] = order_idx
            fxs: list[Effect] = []
            for ch in range(sub.n_channels):
                tr = sub.get_track_at(order_idx, ch)
                if tr is None or row >= tr.n_rows:
                    continue
                for fx in tr.peek_cell(row).effects:
                    if fx is not None:
                        fxs.append(fx)
            if not fxs:
                return []
            return extract_ahx_timing_events(
                fxs,
                track_length=trkl,
                current_order=order_idx,
                pos_jump_hi_state=pos_jump_hi_state,
            )

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=lambda _o: trkl,
            row_events=_row_events,
            tick_hz=50.0 * self.speed_multiplier,
            speeds=(6,),
            start_order=sub.start_order,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(
                reset_loops_on_order_change=True,
                jump_out_of_range_restarts=True,
                halt_stops_immediately=True,
                stop_at_order_end=True,
            ),
        )


class AHXSong(_AHXBaseSong):
    """AHX (``.ahx``) 4-channel Amiga chip-synth tracker module."""

    FORMAT_NAME = "ahx"
    MAX_EFFECT_COLUMNS = 1
    MAX_INSTRUMENTS = 63
    _DIFF_SKIP = frozenset({"format_version", "track_pool", "_speed_multiplier", "mixgain", "stereo_mode"})

    def __init__(
        self,
        *,
        n_rows: int = 64,
        title: str = "",
        speed_multiplier: int = 1,
    ) -> None:
        super().__init__(
            n_channels=4,
            n_rows=n_rows,
            title=title,
            speed_multiplier=speed_multiplier,
            fx_columns=1,
        )

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        load_ahx_or_hvl(self, self._read_source_bytes(source), expect_hvl=False)

    def to_bytes(self) -> bytes:
        return serialize_ahx(self)


class HVLSong(_AHXBaseSong):
    """HivelyTracker (``.hvl``) 4–16 channel stereo chip-synth tracker module."""

    FORMAT_NAME = "hvl"
    MAX_EFFECT_COLUMNS = 2
    MAX_INSTRUMENTS = 64

    def __init__(
        self,
        *,
        n_channels: int = 4,
        n_rows: int = 64,
        title: str = "",
        speed_multiplier: int = 1,
        mixgain: int = 100,
        stereo_mode: int = 2,
    ) -> None:
        ch = validate_int(n_channels, min_value=4, max_value=16, name="n_channels")
        super().__init__(
            n_channels=ch,
            n_rows=n_rows,
            title=title,
            speed_multiplier=speed_multiplier,
            mixgain=mixgain,
            stereo_mode=stereo_mode,
            fx_columns=2,
        )

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        load_ahx_or_hvl(self, self._read_source_bytes(source), expect_hvl=True)

    def to_bytes(self) -> bytes:
        return serialize_hvl(self)
