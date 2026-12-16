"""hUGETracker / GB Studio (``.uge`` v0–v6) format subpackage."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    UGEParsedData,
    is_damaged_uge,
    is_valid_uge,
    parse_uge_bytes,
    probe_uge,
    serialize_uge_bytes,
    uge_tick_hz,
)
from .effects import UGE_EFFECT_NAMES, UGE_GLOBAL_EFFECTS, decode_uge_effect, extract_uge_timing_events
from .instruments import (
    UGE_CHANNEL_COUNT,
    UGE_CHANNEL_NAMES,
    UGE_COUNTER_STEPS,
    UGE_DEFAULT_WAVES,
    UGE_FORMAT_VERSION,
    UGE_INSTRUMENT_TYPES,
    UGE_INSTRUMENTS_PER_BANK,
    UGE_MAX_SEMITONE,
    UGE_MAX_VERSION,
    UGE_MIN_SEMITONE,
    UGE_MIN_VERSION,
    UGE_NO_NOTE,
    UGE_PATTERN_ROWS,
    UGE_ROUTINE_COUNT,
    UGE_SWEEP_DIRECTIONS,
    UGE_TOTAL_INSTRUMENTS,
    UGE_VBLANK_HZ,
    UGE_WAVE_COUNT,
    UGE_WAVE_LENGTH,
    UGEInstrument,
    UGESubpatternRow,
    UGEWave,
)
from .song import UGESong

__all__ = [
    "UGE_CHANNEL_COUNT",
    "UGE_CHANNEL_NAMES",
    "UGE_COUNTER_STEPS",
    "UGE_DEFAULT_WAVES",
    "UGE_EFFECT_NAMES",
    "UGE_FORMAT_VERSION",
    "UGE_GLOBAL_EFFECTS",
    "UGE_INSTRUMENT_TYPES",
    "UGE_INSTRUMENTS_PER_BANK",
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
    "UGEParsedData",
    "UGESong",
    "UGESubpatternRow",
    "UGEWave",
    "decode_uge_effect",
    "extract_uge_timing_events",
    "is_damaged_uge",
    "is_valid_uge",
    "parse_uge_bytes",
    "probe_uge",
    "serialize_uge_bytes",
    "uge_tick_hz",
]


def _might_be_uge_head(head: bytes, filename: str = "") -> bool:
    """Fast 4 KiB prefix filter for stream probing of ``.uge`` payloads."""
    if filename.lower().endswith(".uge"):
        return True
    return is_damaged_uge(head)


def register() -> None:
    """Register the hUGETracker (``.uge``) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="uge",
            loader_name="UGESong",
            extensions=(".uge",),
            check_valid=is_valid_uge,
            check_damaged=is_damaged_uge,
            probe=probe_uge,
            factory=UGESong,
            might_match_head=_might_be_uge_head,
        )
    )
