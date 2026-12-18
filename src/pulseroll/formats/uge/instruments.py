"""Format-native hUGETracker (``.uge``) instruments, subpatterns, and 4-bit wavetables."""

from __future__ import annotations

import copy as _copy
from collections.abc import Sequence
from dataclasses import dataclass, field

from ..._validation import validate_bool, validate_format_int, validate_int, validate_optional_int
from ...effects import Effect
from ...errors import FormatError
from ...pcm import Wavetable

__all__ = [
    "UGE_CHANNEL_COUNT",
    "UGE_CHANNEL_NAMES",
    "UGE_COUNTER_STEPS",
    "UGE_DEFAULT_WAVES",
    "UGE_FORMAT_VERSION",
    "UGE_INSTRUMENTS_PER_BANK",
    "UGE_INSTRUMENT_TYPES",
    "UGE_MAX_SEMITONE",
    "UGE_MAX_VERSION",
    "UGE_MIN_SEMITONE",
    "UGE_MIN_VERSION",
    "UGE_NO_NOTE",
    "UGE_PATTERN_ROWS",
    "UGE_ROUTINE_COUNT",
    "UGE_SWEEP_DIRECTIONS",
    "UGE_TOTAL_INSTRUMENTS",
    "UGE_VBLANK_HZ",
    "UGE_WAVE_COUNT",
    "UGE_WAVE_LENGTH",
    "UGEInstrument",
    "UGESubpatternRow",
    "UGEWave",
]

UGE_FORMAT_VERSION: int = 6
UGE_MIN_VERSION: int = 0
UGE_MAX_VERSION: int = 6
UGE_CHANNEL_COUNT: int = 4
UGE_CHANNEL_NAMES: tuple[str, ...] = ("Duty 1", "Duty 2", "Wave", "Noise")
UGE_PATTERN_ROWS: int = 64
UGE_INSTRUMENTS_PER_BANK: int = 15
UGE_TOTAL_INSTRUMENTS: int = 45
UGE_WAVE_COUNT: int = 16
UGE_WAVE_LENGTH: int = 32
UGE_ROUTINE_COUNT: int = 16
UGE_NO_NOTE: int = 90
UGE_MIN_SEMITONE: int = 36  # C-3 (note code 0) = 65.41 Hz = MIDI 36
UGE_MAX_SEMITONE: int = 107  # B-8 (note code 71) = MIDI 107
UGE_VBLANK_HZ: float = 59.727500569606

UGE_INSTRUMENT_TYPES: tuple[str, ...] = ("duty", "wave", "noise")
UGE_SWEEP_DIRECTIONS: tuple[str, ...] = ("up", "down")
UGE_COUNTER_STEPS: tuple[int, ...] = (15, 7)

# 11 canonical hUGETracker default waveforms (plus 5 padding waveforms to fill 16 slots)
UGE_DEFAULT_WAVES: tuple[bytes, ...] = (
    bytes((0, 0, 0, 0, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15)),
    bytes((0, 0, 0, 0, 0, 0, 0, 0, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15)),
    bytes((0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15, 15)),
    bytes((0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 15, 15, 15, 15, 15, 15, 15, 15)),
    bytes((0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14, 15)),
    bytes((15, 14, 13, 12, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 15)),
    bytes((7, 10, 12, 13, 13, 11, 7, 5, 2, 1, 1, 3, 6, 8, 11, 13, 13, 12, 9, 7, 4, 1, 0, 1, 4, 7, 9, 12, 13, 13, 11, 8)),
    bytes((0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15, 0, 15)),
    bytes((15, 14, 15, 12, 15, 10, 15, 8, 15, 6, 15, 4, 15, 2, 15, 0, 15, 2, 15, 4, 15, 6, 15, 8, 15, 10, 15, 12, 15, 14, 15, 15)),
    bytes((15, 14, 13, 13, 12, 12, 11, 11, 10, 10, 9, 9, 8, 8, 7, 7, 8, 10, 11, 13, 15, 1, 2, 4, 5, 7, 8, 10, 11, 13, 14, 14)),
    bytes((8, 4, 1, 1, 6, 1, 14, 13, 5, 7, 4, 7, 5, 10, 10, 13, 12, 14, 10, 3, 1, 7, 7, 9, 13, 13, 2, 0, 0, 3, 4, 7)),
)


def _decode_uge_wave_raw(raw: bytes) -> list[int]:
    return [b & 0x0F for b in raw[:UGE_WAVE_LENGTH]]


def _encode_uge_wave_raw(samples: Sequence[int]) -> bytes:
    if len(samples) != UGE_WAVE_LENGTH:
        raise FormatError(f"hUGETracker wavetable must have {UGE_WAVE_LENGTH} samples, got {len(samples)}.")
    out = bytearray(UGE_WAVE_LENGTH)
    for i, v in enumerate(samples):
        out[i] = validate_format_int(v, min_value=0, max_value=15, name=f"UGEWave.data[{i}]")
    return bytes(out)


class UGEWave(Wavetable):
    """32-sample 4-bit Game Boy wave RAM waveform for hUGETracker (lazy-decoded)."""

    __slots__ = ()

    def __init__(
        self,
        data: Sequence[int] | None = None,
        *,
        pending_raw: bytes | None = None,
    ) -> None:
        if pending_raw is not None:
            raw = bytes(pending_raw)
            if len(raw) != UGE_WAVE_LENGTH:
                raise FormatError(f"hUGETracker raw wavetable must be {UGE_WAVE_LENGTH} bytes, got {len(raw)}.")
            super().__init__(width=UGE_WAVE_LENGTH, max_val=15, pending=(raw, _decode_uge_wave_raw))
            return
        if data is None:
            super().__init__(
                width=UGE_WAVE_LENGTH,
                max_val=15,
                pending=(UGE_DEFAULT_WAVES[0], _decode_uge_wave_raw),
            )
            return
        vals = list(data)
        if len(vals) != UGE_WAVE_LENGTH:
            raise ValueError(f"UGEWave requires exactly {UGE_WAVE_LENGTH} 4-bit samples, got {len(vals)}.")
        for idx, v in enumerate(vals):
            validate_int(v, min_value=0, max_value=15, name=f"data[{idx}]")
        super().__init__(width=UGE_WAVE_LENGTH, max_val=15, data=vals)

    def to_raw_bytes(self) -> bytes:
        """Serialize this wavetable to its 32-byte unpacked 4-bit hUGETracker wire form."""
        if self._pending is not None:
            return self._pending[0]
        return _encode_uge_wave_raw(self.data)

    @classmethod
    def from_raw_bytes(cls, data: bytes | bytearray | memoryview) -> UGEWave:
        """Construct a lazy :class:`UGEWave` from 32 unpacked 4-bit nibble bytes."""
        raw = bytes(data)
        if len(raw) != UGE_WAVE_LENGTH:
            raise FormatError(f"hUGETracker raw wavetable must be {UGE_WAVE_LENGTH} bytes, got {len(raw)}.")
        return cls(pending_raw=raw)

    def copy(self) -> UGEWave:
        """Return an independent copy of this wavetable preserving lazy state."""
        if self._pending is not None:
            return UGEWave(pending_raw=self._pending[0])
        return UGEWave(data=list(self.data))


@dataclass(slots=True)
class UGESubpatternRow:
    """One row (0..63) inside a hUGETracker v6 instrument subpattern."""

    note: int | None = None  # 0..71 (C-3..B-8) or None (90 = empty)
    jump: int = 0  # Subpattern jump target row (0 = none, 1..64 = 1-based row)
    effect: Effect | None = None
    _unused: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        self.note = validate_optional_int(self.note, min_value=0, max_value=71, name="note")
        self.jump = validate_int(self.jump, min_value=0, max_value=64, name="jump")
        if self.effect is not None:
            if not isinstance(self.effect, Effect):
                raise TypeError(f"Expected Effect or None for effect, got {type(self.effect).__name__}.")
            code = self.effect.code.upper()
            if len(code) != 1 or code not in "0123456789ABCDEF":
                raise ValueError(
                    f"Unsupported UGE subpattern effect code {self.effect.code!r}; expected single hex digit 0..F."
                )
            if self.effect.code != code:
                self.effect = Effect(code, self.effect.param)

    def copy(self) -> UGESubpatternRow:
        return UGESubpatternRow(note=self.note, jump=self.jump, effect=self.effect, _unused=self._unused)


def _default_subpattern() -> list[UGESubpatternRow]:
    return [UGESubpatternRow() for _ in range(UGE_PATTERN_ROWS)]


@dataclass(slots=True)
class UGEInstrument:
    """Format-native hUGETracker instrument (Duty, Wave, or Noise) with optional v6 subpattern."""

    name: str = ""
    instrument_type: str = "duty"  # "duty", "wave", "noise"
    length: int = 0  # Raw hardware length register value (0..63 duty/noise, 0..255 wave)
    length_enabled: bool = False

    # Duty & Noise hardware envelope (NR12 / NR22 / NR42)
    initial_volume: int = 15  # 0..15
    vol_sweep_direction: str = "down"  # "up" (0) or "down" (1)
    vol_sweep_amount: int = 0  # 0..7

    # Duty 1 frequency sweep (NR10) & pulse duty cycle (NR11)
    sweep_time: int = 0  # 0..7
    sweep_direction: str = "down"  # "up" (0) or "down" (1)
    sweep_shift: int = 0  # 0..7
    duty: int = 2  # 0=12.5%, 1=25%, 2=50%, 3=75%

    # Wave parameters (NR32 + wave RAM index)
    output_level: int = 1  # 0=mute, 1=100%, 2=50%, 3=25%
    waveform: int = 0  # 0..15

    # Noise LFSR counter step width (NR43 bit 3: 15-bit or 7-bit)
    counter_step: int = 15  # 15 or 7

    # v6 instrument subpattern (64 rows)
    subpattern_enabled: bool = False
    subpattern: list[UGESubpatternRow] = field(default_factory=_default_subpattern)

    # Legacy v1..v5 noise macro & unused fields preserved for inspection
    noise_macro: tuple[int, ...] = (0, 0, 0, 0, 0, 0)
    _legacy_shift_clock_freq: int = field(default=0, repr=False)
    _legacy_dividing_ratio: int = field(default=0, repr=False)
    _raw_name: bytes | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError(f"Expected str for name, got {type(self.name).__name__}.")
        if self.instrument_type not in UGE_INSTRUMENT_TYPES:
            raise ValueError(
                f"instrument_type must be one of {UGE_INSTRUMENT_TYPES}, got {self.instrument_type!r}."
            )
        max_len = 255 if self.instrument_type == "wave" else 63
        self.length = validate_int(self.length, min_value=0, max_value=max_len, name="length")
        self.length_enabled = validate_bool(self.length_enabled, name="length_enabled")
        self.initial_volume = validate_int(self.initial_volume, min_value=0, max_value=15, name="initial_volume")
        if self.vol_sweep_direction not in UGE_SWEEP_DIRECTIONS:
            raise ValueError(
                f"vol_sweep_direction must be 'up' or 'down', got {self.vol_sweep_direction!r}."
            )
        self.vol_sweep_amount = validate_int(self.vol_sweep_amount, min_value=0, max_value=7, name="vol_sweep_amount")
        self.sweep_time = validate_int(self.sweep_time, min_value=0, max_value=7, name="sweep_time")
        if self.sweep_direction not in UGE_SWEEP_DIRECTIONS:
            raise ValueError(f"sweep_direction must be 'up' or 'down', got {self.sweep_direction!r}.")
        self.sweep_shift = validate_int(self.sweep_shift, min_value=0, max_value=7, name="sweep_shift")
        self.duty = validate_int(self.duty, min_value=0, max_value=3, name="duty")
        self.output_level = validate_int(self.output_level, min_value=0, max_value=3, name="output_level")
        self.waveform = validate_int(self.waveform, min_value=0, max_value=UGE_WAVE_COUNT - 1, name="waveform")
        if self.counter_step not in UGE_COUNTER_STEPS:
            raise ValueError(f"counter_step must be 15 or 7, got {self.counter_step!r}.")
        self.subpattern_enabled = validate_bool(self.subpattern_enabled, name="subpattern_enabled")

    def copy(self) -> UGEInstrument:
        """Return an independent deep copy of this instrument."""
        cloned = _copy.copy(self)
        cloned.subpattern = [row.copy() for row in self.subpattern]
        return cloned
