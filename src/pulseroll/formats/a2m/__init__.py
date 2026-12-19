"""AdLib Tracker II (``.a2m`` v1–v14) DOS OPL2/OPL3 format support."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import compute_a2m_crc32, is_damaged_a2m, is_valid_a2m, load_a2m_into, probe_a2m, serialize_a2m
from .effects import (
    A2M_EFFECT_NAMES,
    A2M_FX_DIGITS,
    A2M_GLOBAL_EFFECTS,
    a2m_effect_code_from_int,
    a2m_effect_int_from_code,
    decode_a2m_effect,
    validate_a2m_effect,
)
from .instruments import (
    A2M_CANONICAL_VERSION,
    A2M_CHANNEL_NAMES,
    A2M_DEFAULT_CHANNELS,
    A2M_DEFAULT_PATT_LEN,
    A2M_DEFAULT_SPEED,
    A2M_DEFAULT_TEMPO,
    A2M_DIS_FMREG_COLS,
    A2M_MAGIC,
    A2M_MAX_CHANNELS,
    A2M_MAX_INSTRUMENTS,
    A2M_MAX_MACRO_STEPS,
    A2M_MAX_MACRO_TABLES,
    A2M_MAX_ORDERS,
    A2M_MAX_PATTERNS,
    A2M_MAX_ROWS,
    A2M_MAX_VERSION,
    A2M_MIN_VERSION,
    A2M_PERCUSSION_CHANNEL_NAMES,
    A2MArpeggioTable,
    A2MFMOPLData,
    A2MFMRegEntry,
    A2MFMRegTable,
    A2MInstrument,
    A2MVibratoTable,
)
from .song import A2MSong

__all__ = [
    "A2MArpeggioTable",
    "A2MFMOPLData",
    "A2MFMRegEntry",
    "A2MFMRegTable",
    "A2MInstrument",
    "A2MSong",
    "A2MVibratoTable",
    "A2M_CANONICAL_VERSION",
    "A2M_CHANNEL_NAMES",
    "A2M_DEFAULT_CHANNELS",
    "A2M_DEFAULT_PATT_LEN",
    "A2M_DEFAULT_SPEED",
    "A2M_DEFAULT_TEMPO",
    "A2M_DIS_FMREG_COLS",
    "A2M_EFFECT_NAMES",
    "A2M_FX_DIGITS",
    "A2M_GLOBAL_EFFECTS",
    "A2M_MAGIC",
    "A2M_MAX_CHANNELS",
    "A2M_MAX_INSTRUMENTS",
    "A2M_MAX_MACRO_STEPS",
    "A2M_MAX_MACRO_TABLES",
    "A2M_MAX_ORDERS",
    "A2M_MAX_PATTERNS",
    "A2M_MAX_ROWS",
    "A2M_MAX_VERSION",
    "A2M_MIN_VERSION",
    "A2M_PERCUSSION_CHANNEL_NAMES",
    "a2m_effect_code_from_int",
    "a2m_effect_int_from_code",
    "compute_a2m_crc32",
    "decode_a2m_effect",
    "is_damaged_a2m",
    "is_valid_a2m",
    "load_a2m_into",
    "probe_a2m",
    "serialize_a2m",
    "validate_a2m_effect",
]


def register() -> None:
    """Register AdLib Tracker II (``.a2m``) with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="a2m",
            loader_name="A2MSong",
            extensions=(".a2m",),
            check_valid=is_valid_a2m,
            check_damaged=is_damaged_a2m,
            probe=probe_a2m,
            probe_bounded=lambda path, data, cap: probe_a2m(path, data, max_decompressed_bytes=cap),
            factory=A2MSong,
            binary_prefixes=(b"_A2module_",),
        )
    )
