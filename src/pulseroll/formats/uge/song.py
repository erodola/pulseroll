"""hUGETracker (``.uge`` v0–v6) Game Boy / GB Studio song model."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any, BinaryIO

from ..._validation import parse_note, semitone_to_note, validate_bool, validate_int
from ...effects import Effect
from ...song import Song
from ...timeline import NoteEvent, _CellNoteControls
from ...timing import TimingEvent, TimingSetup
from ...types import Cell, OrderMatrix, Subsong, Track
from ...views import CellView, SongDifference
from .codec import parse_uge_bytes, serialize_uge_bytes, uge_tick_hz
from .effects import UGE_EFFECT_NAMES, UGE_GLOBAL_EFFECTS, decode_uge_effect, extract_uge_timing_events
from .instruments import (
    UGE_CHANNEL_COUNT,
    UGE_CHANNEL_NAMES,
    UGE_DEFAULT_WAVES,
    UGE_FORMAT_VERSION,
    UGE_INSTRUMENTS_PER_BANK,
    UGE_MAX_SEMITONE,
    UGE_MIN_SEMITONE,
    UGE_PATTERN_ROWS,
    UGE_ROUTINE_COUNT,
    UGE_WAVE_COUNT,
    UGEInstrument,
    UGEWave,
)

__all__ = ["UGESong"]

_VALID_UGE_CODES: frozenset[str] = frozenset(UGE_EFFECT_NAMES)


class UGESong(Song):
    """hUGETracker / GB Studio Game Boy song (``.uge`` v0–v6).

    Models hUGETracker's 4 Game Boy DMG channels (``Duty 1``, ``Duty 2``, ``Wave``,
    ``Noise``), shared 64-row pattern pool, per-channel order matrix, 3 × 15
    channel-banked instruments (Duty, Wave, Noise) with v6 64-row subpatterns,
    16 custom 4-bit 32-sample wavetables, 16 custom assembly/callback routines,
    and both VBlank (59.73 Hz) and Game Boy Timer Divider tempo modes.
    """

    FORMAT_NAME = "uge"
    FILE_EXTENSIONS = (".uge",)
    MIN_SEMITONE = UGE_MIN_SEMITONE
    MAX_SEMITONE = UGE_MAX_SEMITONE
    ALLOWED_SPECIAL_NOTES = frozenset()
    MAX_INSTRUMENTS = UGE_INSTRUMENTS_PER_BANK
    MIN_VOLUME = None
    MAX_VOLUME = None
    EFFECT_CODE_WIDTH = 1
    ALLOW_MISSING_EFFECT_PARAM = False
    GLOBAL_EFFECT_CODES = UGE_GLOBAL_EFFECTS
    _EFFECT_DECODER = staticmethod(decode_uge_effect)
    IMMUTABLE_SHARED_TRACK_ZERO = False
    MAX_EFFECT_COLUMNS = 1
    _DIFF_PROPERTIES = ("comment", "ticks_per_row", "timer_enabled", "timer_divider", "routines")

    def __init__(
        self,
        *,
        title: str = "",
        author: str = "",
        comment: str = "",
        ticks_per_row: int = 7,
        timer_enabled: bool = False,
        timer_divider: int = 0,
    ) -> None:
        if not isinstance(comment, str):
            raise TypeError(f"Expected str for comment, got {type(comment).__name__}.")
        tpr = validate_int(ticks_per_row, min_value=1, max_value=255, name="ticks_per_row")
        t_en = validate_bool(timer_enabled, name="timer_enabled")
        t_div = validate_int(timer_divider, min_value=0, max_value=255, name="timer_divider")
        hz = uge_tick_hz(t_en, t_div)

        super().__init__(
            n_channels=UGE_CHANNEL_COUNT,
            n_rows=UGE_PATTERN_ROWS,
            title=title,
            author=author,
            system="Game Boy DMG",
            tracker="hUGETracker",
            tick_hz=hz,
            speeds=(tpr,),
            shared_track_pool=True,
            supports_transposes=False,
        )
        self.format_version: int = UGE_FORMAT_VERSION
        self.comment: str = comment
        self._ticks_per_row: int = tpr
        self._timer_enabled: bool = t_en
        self._timer_divider: int = t_div

        self._duty_instruments: list[UGEInstrument] = [
            UGEInstrument(instrument_type="duty", duty=2, initial_volume=15)
            for _ in range(UGE_INSTRUMENTS_PER_BANK)
        ]
        self._wave_instruments: list[UGEInstrument] = [
            UGEInstrument(instrument_type="wave", output_level=1, waveform=i % UGE_WAVE_COUNT)
            for i in range(UGE_INSTRUMENTS_PER_BANK)
        ]
        self._noise_instruments: list[UGEInstrument] = [
            UGEInstrument(instrument_type="noise", initial_volume=15, counter_step=15)
            for _ in range(UGE_INSTRUMENTS_PER_BANK)
        ]
        self._wavetables: list[UGEWave] = [
            UGEWave.from_raw_bytes(UGE_DEFAULT_WAVES[i % len(UGE_DEFAULT_WAVES)])
            for i in range(UGE_WAVE_COUNT)
        ]
        self.routines: list[str] = [""] * UGE_ROUTINE_COUNT

        # Match hUGETracker InitializeSong default: order 0 maps [0, 1, 2, 3]
        pool: dict[int, Track] = {i: Track(UGE_PATTERN_ROWS) for i in range(UGE_CHANNEL_COUNT)}
        matrix = OrderMatrix(UGE_CHANNEL_COUNT, [[0, 1, 2, 3]], supports_transposes=False, max_track_idx=255)
        self.subsongs = [
            Subsong(
                UGE_CHANNEL_COUNT,
                n_rows=UGE_PATTERN_ROWS,
                orders=matrix,
                tracks=[pool] * UGE_CHANNEL_COUNT,
                shared_track_pool=True,
                effect_columns=[1, 1, 1, 1],
                tick_hz=hz,
                speeds=[tpr],
                highlight_a=4,
                highlight_b=16,
                name=title,
                channel_names=list(UGE_CHANNEL_NAMES),
                supports_transposes=False,
                restart_order=0,
                max_track_idx=255,
            )
        ]
        self.current_subsong = 0
        self._pattern_key_order: list[int] = [0, 1, 2, 3]
        self._raw_title: bytes | None = None
        self._raw_artist: bytes | None = None
        self._raw_comment: bytes | None = None
        self._raw_trailing_orders: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._raw_cell_volumes: dict[tuple[int, int], int] = {}

    @property
    def track_pool(self) -> dict[int, Track]:
        """Shared dictionary mapping pattern IDs to 64-row :class:`~pulseroll.Track` instances."""
        return self.subsongs[0].tracks[0]

    @property
    def ticks_per_row(self) -> int:
        """Initial song speed in ticks per row (``1..255``)."""
        return self._ticks_per_row

    @ticks_per_row.setter
    def ticks_per_row(self, value: int) -> None:
        v = validate_int(value, min_value=1, max_value=255, name="ticks_per_row")
        self._ticks_per_row = v
        self.subsongs[0].speeds = [v]

    @property
    def timer_enabled(self) -> bool:
        """Whether Game Boy Timer Divider tempo mode is enabled (v6+; False uses 59.73 Hz VBlank)."""
        return self._timer_enabled

    @timer_enabled.setter
    def timer_enabled(self, value: bool) -> None:
        self._timer_enabled = validate_bool(value, name="timer_enabled")
        self.subsongs[0].tick_hz = uge_tick_hz(self._timer_enabled, self._timer_divider)

    @property
    def timer_divider(self) -> int:
        """Game Boy TMA timer divider byte (``0..255``) used when :attr:`timer_enabled` is ``True``."""
        return self._timer_divider

    @timer_divider.setter
    def timer_divider(self, value: int) -> None:
        self._timer_divider = validate_int(value, min_value=0, max_value=255, name="timer_divider")
        self.subsongs[0].tick_hz = uge_tick_hz(self._timer_enabled, self._timer_divider)

    @property
    def duty_instruments(self) -> list[UGEInstrument]:
        """15 Duty-channel (CH1/CH2) :class:`UGEInstrument` slots (cell instruments ``0..14``)."""
        return self._duty_instruments

    @duty_instruments.setter
    def duty_instruments(self, value: list[UGEInstrument]) -> None:
        self._validate_bank_list(value, "duty_instruments")
        self._duty_instruments = value

    @property
    def wave_instruments(self) -> list[UGEInstrument]:
        """15 Wave-channel (CH3) :class:`UGEInstrument` slots (cell instruments ``0..14``)."""
        return self._wave_instruments

    @wave_instruments.setter
    def wave_instruments(self, value: list[UGEInstrument]) -> None:
        self._validate_bank_list(value, "wave_instruments")
        self._wave_instruments = value

    @property
    def noise_instruments(self) -> list[UGEInstrument]:
        """15 Noise-channel (CH4) :class:`UGEInstrument` slots (cell instruments ``0..14``)."""
        return self._noise_instruments

    @noise_instruments.setter
    def noise_instruments(self, value: list[UGEInstrument]) -> None:
        self._validate_bank_list(value, "noise_instruments")
        self._noise_instruments = value

    @staticmethod
    def _validate_bank_list(value: object, name: str) -> None:
        if not isinstance(value, list):
            raise TypeError(f"Expected list[UGEInstrument] for {name}, got {type(value).__name__}.")
        if len(value) != UGE_INSTRUMENTS_PER_BANK:
            raise ValueError(f"{name} must have exactly {UGE_INSTRUMENTS_PER_BANK} entries, got {len(value)}.")
        for i, item in enumerate(value):
            if not isinstance(item, UGEInstrument):
                raise TypeError(f"Expected UGEInstrument at {name}[{i}], got {type(item).__name__}.")

    @property
    def instruments(self) -> list[UGEInstrument]:
        """All 45 :class:`UGEInstrument` definitions (``0..14`` Duty, ``15..29`` Wave, ``30..44`` Noise)."""
        return [*self._duty_instruments, *self._wave_instruments, *self._noise_instruments]

    @instruments.setter
    def instruments(self, value: list[UGEInstrument]) -> None:
        if not hasattr(self, "_duty_instruments"):
            return
        if not isinstance(value, list):
            raise TypeError(f"Expected list[UGEInstrument] for instruments, got {type(value).__name__}.")
        if len(value) != 45:
            raise ValueError(f"UGE instruments must contain exactly 45 entries (15 duty + 15 wave + 15 noise), got {len(value)}.")
        for i, item in enumerate(value):
            if not isinstance(item, UGEInstrument):
                raise TypeError(f"Expected UGEInstrument at instruments[{i}], got {type(item).__name__}.")
        self._duty_instruments = list(value[0:15])
        self._wave_instruments = list(value[15:30])
        self._noise_instruments = list(value[30:45])

    @property
    def wavetables(self) -> list[UGEWave]:
        """16 custom 32-sample 4-bit :class:`UGEWave` wavetables."""
        return self._wavetables

    @wavetables.setter
    def wavetables(self, value: list[UGEWave]) -> None:
        if not hasattr(self, "_wavetables"):
            return
        if not isinstance(value, list):
            raise TypeError(f"Expected list[UGEWave] for wavetables, got {type(value).__name__}.")
        if len(value) != UGE_WAVE_COUNT:
            raise ValueError(f"UGE wavetables must contain exactly {UGE_WAVE_COUNT} entries, got {len(value)}.")
        for i, item in enumerate(value):
            if not isinstance(item, UGEWave):
                raise TypeError(f"Expected UGEWave at wavetables[{i}], got {type(item).__name__}.")
        self._wavetables = value

    def add_subsong(self, name: str = "") -> int:
        raise NotImplementedError("hUGETracker .uge files contain a single song (no multi-subsong support).")

    def remove_subsong(self, idx: int) -> None:
        raise NotImplementedError("hUGETracker .uge files contain a single song (no multi-subsong support).")

    def remove_unused_instruments(self) -> dict[int, int]:
        """Reset unreferenced instrument slots per channel bank while preserving fixed 15-slot bank layout."""
        sub = self.subsongs[0]
        used_duty: set[int] = set()
        used_wave: set[int] = set()
        used_noise: set[int] = set()
        for o in range(sub.n_orders):
            for ch in range(UGE_CHANNEL_COUNT):
                tr = sub.get_track_at(o, ch)
                if tr is None:
                    continue
                target = used_duty if ch < 2 else (used_wave if ch == 2 else used_noise)
                for _, cell in tr.iter_nonempty():
                    if cell.instrument is not None:
                        target.add(cell.instrument)
        for i in range(UGE_INSTRUMENTS_PER_BANK):
            if i not in used_duty:
                self._duty_instruments[i] = UGEInstrument(instrument_type="duty", duty=2, initial_volume=15)
            if i not in used_wave:
                self._wave_instruments[i] = UGEInstrument(
                    instrument_type="wave", output_level=1, waveform=i % UGE_WAVE_COUNT
                )
            if i not in used_noise:
                self._noise_instruments[i] = UGEInstrument(instrument_type="noise", initial_volume=15, counter_step=15)
        kept = sorted(used_duty | used_wave | used_noise)
        return {i: i for i in kept}

    def _coerce_effect(self, effect: object) -> Effect | None:
        fx = super()._coerce_effect(effect)
        if fx is None:
            return None
        code = fx.code.upper()
        if code not in _VALID_UGE_CODES:
            raise ValueError(f"Unsupported UGE effect code {fx.code!r}; expected single hex digit 0..F.")
        if code == "0" and (fx.param is None or fx.param == 0):
            return None
        return Effect(code, fx.param)

    def _channel_chip(self, subsong_idx: int, channel: int) -> str | None:
        del subsong_idx, channel
        return "Game Boy DMG"

    def _midi_channel_name(self, subsong_idx: int, channel: int, chip_hint: str | None) -> str:
        del subsong_idx, chip_hint
        if 0 <= channel < len(UGE_CHANNEL_NAMES):
            return UGE_CHANNEL_NAMES[channel]
        return f"Ch {channel}"

    def _format_cell_ascii(self, cell: Cell) -> str:
        note_s = cell.note if cell.note else "..."
        inst_s = "--" if cell.instrument is None else f"{cell.instrument:02X}"
        if cell.effects:
            fx_parts = [fx.raw() if fx is not None else "..." for fx in cell.effects]
            return f"{note_s} {inst_s} {' '.join(fx_parts)}"
        return f"{note_s} {inst_s} ..."

    def _ascii_channel_headers(self, sub: Subsong, channels: Sequence[int]) -> list[str] | None:
        del sub
        return [UGE_CHANNEL_NAMES[ch] if 0 <= ch < len(UGE_CHANNEL_NAMES) else f"Ch {ch}" for ch in channels]

    def _timing_setup(self, subsong_idx: int) -> TimingSetup:
        sub = self.subsongs[subsong_idx]
        hz = uge_tick_hz(self._timer_enabled, self._timer_divider)

        def _rows_for(order_idx: int) -> int:
            del order_idx
            return UGE_PATTERN_ROWS

        def _row_events(order_idx: int, row: int) -> list[TimingEvent]:
            fxs = self._collect_row_effects(sub, order_idx, row)
            if not fxs:
                return []
            return extract_uge_timing_events(fxs)

        return TimingSetup(
            n_orders=sub.n_orders,
            n_rows_for_order=_rows_for,
            row_events=_row_events,
            tick_hz=hz,
            speeds=(self._ticks_per_row,),
            start_order=sub.start_order,
            restart_order=sub.restart_order,
        )

    def _extract_cell_note_controls(self, cell: CellView | Cell) -> _CellNoteControls:
        note_delay: int | None = None
        note_cut: int | None = None
        tone_porta = False
        for fx in cell.effects:
            if fx is None:
                continue
            code = fx.code.upper()
            p = 0 if fx.param is None else fx.param
            if code == "7":
                note_delay = p
            elif code == "E":
                note_cut = p
            elif code == "3" and p > 0:
                tone_porta = True
        return _CellNoteControls(
            note_delay=note_delay,
            note_cut=note_cut,
            tone_portamento=tone_porta,
        )

    def _resolve_event_pitch(
        self,
        subsong_idx: int,
        channel: int,
        raw_note: str,
        transpose: int,
        instrument: int | None,
    ) -> tuple[str, int | None]:
        del subsong_idx, channel, instrument
        parsed = parse_note(raw_note)
        if parsed is None:
            return raw_note, None
        semi, octave = parsed
        abs_semi = octave * 12 + semi + transpose
        eff_note = semitone_to_note(abs_semi)
        # hUGETracker Game Boy DMG convention: C-3 (code 0) = 65.41 Hz = MIDI 36, C-5 = 60, A-5 = 69.
        return eff_note, abs_semi if 0 <= abs_semi <= 127 else None

    def _extract_midi_velocity(
        self,
        ev: NoteEvent,
        subsong_idx: int,
        channel: int,
        default_velocity: int = 100,
    ) -> int:
        del subsong_idx
        nr32_vel = (1, 127, 64, 32)
        for fx in reversed(ev.effects):
            if fx.code.upper() == "C" and fx.param is not None:
                if channel == 2:
                    lvl = (fx.param >> 5) & 0x03 if fx.param > 3 else fx.param
                    return nr32_vel[lvl]
                vol = fx.param & 0x0F
                return max(1, round(vol * 127 / 15)) if vol > 0 else 1
        if ev.instrument is not None and 0 <= ev.instrument < UGE_INSTRUMENTS_PER_BANK:
            if channel == 2:
                inst = self._wave_instruments[ev.instrument]
                return nr32_vel[inst.output_level & 0x03]
            inst = self._duty_instruments[ev.instrument] if channel < 2 else self._noise_instruments[ev.instrument]
            vol = inst.initial_volume
            return max(1, round(vol * 127 / 15)) if vol > 0 else 1
        return default_velocity

    def copy(self) -> UGESong:
        """Return an independent deep copy of this :class:`UGESong`."""
        clone = UGESong(
            title=self.title,
            author=self.author,
            comment=self.comment,
            ticks_per_row=self._ticks_per_row,
            timer_enabled=self._timer_enabled,
            timer_divider=self._timer_divider,
        )
        clone.format_version = self.format_version
        clone._duty_instruments = [i.copy() for i in self._duty_instruments]
        clone._wave_instruments = [i.copy() for i in self._wave_instruments]
        clone._noise_instruments = [i.copy() for i in self._noise_instruments]
        clone._wavetables = [w.copy() for w in self._wavetables]
        clone.routines = list(self.routines)
        clone.subsongs = [s.copy() for s in self.subsongs]
        clone._pattern_key_order = list(self._pattern_key_order)
        clone._raw_title = self._raw_title
        clone._raw_artist = self._raw_artist
        clone._raw_comment = self._raw_comment
        clone._raw_trailing_orders = self._raw_trailing_orders
        clone._raw_cell_volumes = dict(self._raw_cell_volumes)
        return clone

    def __copy__(self) -> UGESong:
        return self.copy()

    def __deepcopy__(self, memo: dict[int, Any]) -> UGESong:
        clone = self.copy()
        memo[id(self)] = clone
        return clone

    def diff(
        self,
        other: Song,
        *,
        buffers: bool = True,
        max_differences: int | None = None,
    ) -> list[SongDifference]:
        return super().diff(other, buffers=buffers, max_differences=max_differences)

    def load(
        self,
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes] | BinaryIO,
        *,
        filename: str = "",
    ) -> None:
        """Load a hUGETracker ``.uge`` v0–v6 file into this instance."""
        data = self._read_source_bytes(source, filename=filename)
        parsed = parse_uge_bytes(data)
        self.format_version = parsed.format_version
        self.title = parsed.title
        self.author = parsed.artist
        self.comment = parsed.comment
        self._ticks_per_row = parsed.ticks_per_row
        self._timer_enabled = parsed.timer_enabled
        self._timer_divider = parsed.timer_divider
        self._duty_instruments = parsed.duty_instruments
        self._wave_instruments = parsed.wave_instruments
        self._noise_instruments = parsed.noise_instruments
        self._wavetables = parsed.wavetables
        self.routines = parsed.routines
        self._pattern_key_order = parsed.pattern_key_order
        self._raw_title = parsed._raw_title
        self._raw_artist = parsed._raw_artist
        self._raw_comment = parsed._raw_comment
        self._raw_trailing_orders = parsed._raw_trailing_orders
        self._raw_cell_volumes = parsed._raw_cell_volumes

        assert parsed.orders is not None
        hz = uge_tick_hz(parsed.timer_enabled, parsed.timer_divider)
        self.subsongs = [
            Subsong(
                UGE_CHANNEL_COUNT,
                n_rows=UGE_PATTERN_ROWS,
                orders=parsed.orders,
                tracks=[parsed.patterns] * UGE_CHANNEL_COUNT,
                shared_track_pool=True,
                effect_columns=[1, 1, 1, 1],
                tick_hz=hz,
                speeds=[parsed.ticks_per_row],
                highlight_a=4,
                highlight_b=16,
                name=parsed.title,
                channel_names=list(UGE_CHANNEL_NAMES),
                supports_transposes=False,
                restart_order=0,
                max_track_idx=parsed.orders._max_track_idx,
            )
        ]
        self.current_subsong = 0

    def to_bytes(self) -> bytes:
        """Serialize this song to canonical hUGETracker v6 ``.uge`` binary bytes."""
        return serialize_uge_bytes(self)
