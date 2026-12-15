"""AHXSong and HVLSong: format-faithful AHX and HivelyTracker song handlers."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import BinaryIO

from ..._validation import HEX_DIGITS_UPPER, validate_int
from ...effects import Effect
from ...song import Song
from ...timeline import _CellNoteControls, _SimulatedStep
from ...timing import LoopRules, TimingEvent, TimingSetup, _PlaybackOutcome, _simulate_with_outcome
from ...types import Subsong, Track
from ...views import CellView, PlaybackRowView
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
    _EFFECT_DECODER = staticmethod(decode_ahx_effect)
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
        if len(fx.code) != 1 or fx.code not in HEX_DIGITS_UPPER:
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

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "Paula"

    def _extract_cell_note_controls(self, cell: CellView) -> _CellNoteControls:
        delay: int | None = None
        cut: int | None = None
        tone_porta = False
        for fx in cell.effects:
            if fx is None:
                continue
            code = fx.code.upper()
            if code in ("3", "5"):
                tone_porta = True
            elif code == "E" and fx.param is not None:
                hi = (fx.param >> 4) & 0x0F
                lo = fx.param & 0x0F
                if hi == 0xC and lo > 0:
                    cut = lo
                elif hi == 0xD:
                    delay = lo
        return _CellNoteControls(
            note_delay=delay,
            note_cut=cut,
            tone_portamento=tone_porta,
            delay_defers_cut_release=False,
        )

    def _timing_setup(self, subsong_idx: int, *, start_order_override: int | None = None) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        trkl = sub.n_rows
        pos_jump_hi_state = [0]
        last_order = [-1]
        last_row = [-1]

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            # Natural end-of-track order advance (including wrapping back to the same order)
            # resets the pending 0xx position-jump hundreds digit to 0.
            if order_idx != last_order[0] or row <= last_row[0]:
                pos_jump_hi_state[0] = 0
            last_order[0] = order_idx
            last_row[0] = row
            fxs = self._collect_row_effects(sub, order_idx, row)
            if not fxs:
                return []
            return extract_ahx_timing_events(
                fxs,
                track_length=trkl,
                current_order=order_idx,
                pos_jump_hi_state=pos_jump_hi_state,
            )

        eff_start = sub.start_order if start_order_override is None else start_order_override
        # Standard subsong 0 (or any subsong whose restart_order lies within its own range)
        # wraps to ht_Restart (restart_order) at the end of the position list. Non-zero subsongs
        # (or start_order overrides above restart_order) stop cleanly at n_orders instead of
        # spilling into an earlier subsong.
        stop_at_end = eff_start > 0 and sub.restart_order < eff_start
        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=lambda _o: trkl,
            row_events=_row_events,
            tick_hz=50.0 * self.speed_multiplier,
            speeds=(6,),
            start_order=eff_start,
            restart_order=sub.restart_order,
            loop_rules=LoopRules(
                reset_loops_on_order_change=True,
                jump_out_of_range_restarts=not stop_at_end,
                halt_stops_immediately=True,
                stop_at_order_end=stop_at_end,
            ),
            state_key=lambda: pos_jump_hi_state[0],
        )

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
        setup = self._timing_setup(subsong_idx, start_order_override=start_order)
        for played, loop_iter in _simulate_with_outcome(
            setup,
            max_loops=max_loops,
            max_steps=max_steps,
            outcome_out=outcome_out,
            steady_state_loops=steady_state_loops,
        ):
            cells = self._snapshot_row_cells(sub, played.order_idx, played.row) if include_cells else ()
            yield _SimulatedStep(
                row_view=PlaybackRowView(
                    visit_idx=played.visit_idx,
                    subsong_idx=subsong_idx,
                    order_idx=played.order_idx,
                    row=played.row,
                    start_sec=played.start_sec,
                    end_sec=played.end_sec,
                    ticks=played.ticks,
                    tick_hz=played.tick_hz,
                    cells=cells,
                ),
                loop_iteration=loop_iter,
            )


class AHXSong(_AHXBaseSong):
    """AHX (``.ahx``) 4-channel Amiga chip-synth tracker module."""

    FORMAT_NAME = "ahx"
    FILE_EXTENSIONS = (".ahx",)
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
        load_ahx_or_hvl(self, self._read_source_bytes(source, filename=filename), expect_hvl=False)

    def to_bytes(self) -> bytes:
        return serialize_ahx(self)


class HVLSong(_AHXBaseSong):
    """HivelyTracker (``.hvl``) 4–16 channel stereo chip-synth tracker module."""

    FORMAT_NAME = "hvl"
    FILE_EXTENSIONS = (".hvl",)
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
        load_ahx_or_hvl(self, self._read_source_bytes(source, filename=filename), expect_hvl=True)

    def to_bytes(self) -> bytes:
        return serialize_hvl(self)
