"""GoatTracker 2 (``.sng``) Commodore 64 SID format support."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    GT2_SUPPORTED_MAGICS,
    GT_ALL_MAGICS,
    is_damaged_goattracker,
    is_valid_goattracker,
    probe_goattracker,
)
from .effects import GOATTRACKER_EFFECT_NAMES, decode_goattracker_effect
from .instruments import (
    DEFAULT_GT_NTSC_HZ,
    DEFAULT_GT_PAL_HZ,
    DEFAULT_GT_PATTERN_ROWS,
    DEFAULT_GT_TEMPO,
    GT_TABLE_FILTER,
    GT_TABLE_PULSE,
    GT_TABLE_SPEED,
    GT_TABLE_WAVE,
    MAX_GT_HEADER_STR_LEN,
    MAX_GT_INSTR_NAME_LEN,
    MAX_GT_INSTRUMENTS,
    MAX_GT_ORDER_BYTES,
    MAX_GT_PATTERN_ROWS,
    MAX_GT_PATTERNS,
    MAX_GT_SONGS,
    MAX_GT_TABLE_LEN,
    GoatInstrument,
    GoatOrderList,
    GoatOrderStep,
    GoatTableEntry,
)
from .song import GoatTrackerSong

__all__ = [
    "DEFAULT_GT_NTSC_HZ",
    "DEFAULT_GT_PAL_HZ",
    "DEFAULT_GT_PATTERN_ROWS",
    "DEFAULT_GT_TEMPO",
    "GOATTRACKER_EFFECT_NAMES",
    "GT2_SUPPORTED_MAGICS",
    "GT_ALL_MAGICS",
    "GT_TABLE_FILTER",
    "GT_TABLE_PULSE",
    "GT_TABLE_SPEED",
    "GT_TABLE_WAVE",
    "GoatInstrument",
    "GoatOrderList",
    "GoatOrderStep",
    "GoatTableEntry",
    "GoatTrackerSong",
    "MAX_GT_HEADER_STR_LEN",
    "MAX_GT_INSTRUMENTS",
    "MAX_GT_INSTR_NAME_LEN",
    "MAX_GT_ORDER_BYTES",
    "MAX_GT_PATTERNS",
    "MAX_GT_PATTERN_ROWS",
    "MAX_GT_SONGS",
    "MAX_GT_TABLE_LEN",
    "decode_goattracker_effect",
    "is_damaged_goattracker",
    "is_valid_goattracker",
    "probe_goattracker",
]


def register() -> None:
    """Register the GoatTracker 2 (.sng) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="goattracker",
            loader_name="GoatTrackerSong",
            extensions=(".sng",),
            check_valid=is_valid_goattracker,
            check_damaged=is_damaged_goattracker,
            probe=probe_goattracker,
            factory=GoatTrackerSong,
            binary_prefixes=(b"GTS!", b"GTS2", b"GTS3", b"GTS4", b"GTS5"),
        )
    )
