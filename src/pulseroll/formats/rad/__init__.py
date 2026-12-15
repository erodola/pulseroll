"""Reality AdLib Tracker (``.rad`` v1.0 & v2.1) DOS OPL2/OPL3 format support."""

from __future__ import annotations

from ...probe import _FormatSpec, _register_format
from .codec import (
    decode_rad_description,
    encode_rad_description,
    is_damaged_rad,
    is_valid_rad,
    load_rad_into,
    probe_rad,
    serialize_rad,
)
from .effects import (
    RAD_EFFECT_NAMES,
    RAD_GLOBAL_EFFECTS,
    decode_rad_effect,
    rad_effect_code_from_int,
    rad_effect_int_from_code,
)
from .instruments import (
    RAD_ALG_2OP_ADD,
    RAD_ALG_2OP_FM,
    RAD_ALG_4OP_ADD_ADD,
    RAD_ALG_4OP_ADD_FM,
    RAD_ALG_4OP_ALL_ADD,
    RAD_ALG_4OP_FM_ADD,
    RAD_ALG_4OP_FM_FM,
    RAD_ALG_MIDI,
    RAD_CHANNEL_NAMES,
    RAD_DEFAULT_HZ,
    RAD_DEFAULT_SPEED,
    RAD_MAGIC,
    RAD_MAX_BPM,
    RAD_MAX_INSTRUMENTS,
    RAD_MAX_INSTRUMENTS_V1,
    RAD_MAX_ORDERS,
    RAD_MAX_PATTERNS,
    RAD_MAX_PATTERNS_V1,
    RAD_MAX_RIFF_TRACKS,
    RAD_MIN_BPM,
    RAD_N_CHANNELS,
    RAD_PATTERN_ROWS,
    RAD_SLOW_TIMER_HZ,
    RAD_VERSION_10,
    RAD_VERSION_21,
    RADInstrument,
    RADOPLOperator,
    RADRiff,
    validate_rad_effect,
)
from .song import RADSong

__all__ = [
    "RAD_ALG_2OP_ADD",
    "RAD_ALG_2OP_FM",
    "RAD_ALG_4OP_ADD_ADD",
    "RAD_ALG_4OP_ADD_FM",
    "RAD_ALG_4OP_ALL_ADD",
    "RAD_ALG_4OP_FM_ADD",
    "RAD_ALG_4OP_FM_FM",
    "RAD_ALG_MIDI",
    "RAD_CHANNEL_NAMES",
    "RAD_DEFAULT_HZ",
    "RAD_DEFAULT_SPEED",
    "RAD_EFFECT_NAMES",
    "RAD_GLOBAL_EFFECTS",
    "RAD_MAGIC",
    "RAD_MAX_BPM",
    "RAD_MAX_INSTRUMENTS",
    "RAD_MAX_INSTRUMENTS_V1",
    "RAD_MAX_ORDERS",
    "RAD_MAX_PATTERNS",
    "RAD_MAX_PATTERNS_V1",
    "RAD_MAX_RIFF_TRACKS",
    "RAD_MIN_BPM",
    "RAD_N_CHANNELS",
    "RAD_PATTERN_ROWS",
    "RAD_SLOW_TIMER_HZ",
    "RAD_VERSION_10",
    "RAD_VERSION_21",
    "RADInstrument",
    "RADOPLOperator",
    "RADRiff",
    "RADSong",
    "decode_rad_description",
    "decode_rad_effect",
    "encode_rad_description",
    "is_damaged_rad",
    "is_valid_rad",
    "load_rad_into",
    "probe_rad",
    "rad_effect_code_from_int",
    "rad_effect_int_from_code",
    "serialize_rad",
    "validate_rad_effect",
]

def register() -> None:
    """Register Reality AdLib Tracker (``.rad``) with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="rad",
            loader_name="RADSong",
            extensions=(".rad",),
            check_valid=is_valid_rad,
            check_damaged=is_damaged_rad,
            probe=probe_rad,
            factory=RADSong,
            binary_prefixes=(b"RAD by REALiTY!!",),
        )
    )
