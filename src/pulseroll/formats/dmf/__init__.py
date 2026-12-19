"""DefleMask (.dmf) chip-tracker format support."""

from __future__ import annotations

from ...probe import _FormatSpec, _is_zlib_header, _register_format
from .codec import (
    CANONICAL_DMF_VERSION,
    DMF_MAGIC,
    MAX_DMF_VERSION,
    MIN_DMF_VERSION,
    is_damaged_dmf,
    is_valid_dmf,
    probe_dmf,
)
from .effects import DMF_EFFECT_NAMES, DMF_GLOBAL_EFFECTS, decode_dmf_effect, extract_dmf_timing_events
from .instruments import (
    DMFC64Params,
    DMFFMOperator,
    DMFFMParams,
    DMFGBParams,
    DMFInstrument,
    DMFMacro,
    DMFSample,
    DMFWavetable,
)
from .song import DMFSong
from .systems import (
    DMF_SAMPLE_PITCHES,
    DMF_SAMPLE_RATES,
    DMF_SYSTEM_ARCADE,
    DMF_SYSTEM_C64_6581,
    DMF_SYSTEM_C64_8580,
    DMF_SYSTEM_GB,
    DMF_SYSTEM_GENESIS,
    DMF_SYSTEM_GENESIS_EXT,
    DMF_SYSTEM_MSX2,
    DMF_SYSTEM_NEOGEO,
    DMF_SYSTEM_NEOGEO_EXT,
    DMF_SYSTEM_NES,
    DMF_SYSTEM_NES_FDS,
    DMF_SYSTEM_NES_VRC7,
    DMF_SYSTEM_PCE,
    DMF_SYSTEM_SMS,
    DMF_SYSTEM_SMS_OPLL,
    DMF_SYSTEM_YMU759,
    DMF_SYSTEMS,
    DMFSystemInfo,
    dmf_rate_to_hz,
    dmf_scaled_sample_length,
    get_dmf_system,
    hz_to_dmf_rate,
)

__all__ = [
    "CANONICAL_DMF_VERSION",
    "DMFC64Params",
    "DMFFMOperator",
    "DMFFMParams",
    "DMFGBParams",
    "DMFInstrument",
    "DMFMacro",
    "DMFSample",
    "DMFSong",
    "DMFSystemInfo",
    "DMFWavetable",
    "DMF_EFFECT_NAMES",
    "DMF_GLOBAL_EFFECTS",
    "DMF_MAGIC",
    "DMF_SAMPLE_PITCHES",
    "DMF_SAMPLE_RATES",
    "DMF_SYSTEMS",
    "DMF_SYSTEM_ARCADE",
    "DMF_SYSTEM_C64_6581",
    "DMF_SYSTEM_C64_8580",
    "DMF_SYSTEM_GB",
    "DMF_SYSTEM_GENESIS",
    "DMF_SYSTEM_GENESIS_EXT",
    "DMF_SYSTEM_MSX2",
    "DMF_SYSTEM_NEOGEO",
    "DMF_SYSTEM_NEOGEO_EXT",
    "DMF_SYSTEM_NES",
    "DMF_SYSTEM_NES_FDS",
    "DMF_SYSTEM_NES_VRC7",
    "DMF_SYSTEM_PCE",
    "DMF_SYSTEM_SMS",
    "DMF_SYSTEM_SMS_OPLL",
    "DMF_SYSTEM_YMU759",
    "MAX_DMF_VERSION",
    "MIN_DMF_VERSION",
    "decode_dmf_effect",
    "dmf_rate_to_hz",
    "dmf_scaled_sample_length",
    "extract_dmf_timing_events",
    "get_dmf_system",
    "hz_to_dmf_rate",
    "is_damaged_dmf",
    "is_valid_dmf",
    "probe_dmf",
]


def register() -> None:
    """Register the DefleMask (.dmf) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="dmf",
            loader_name="DMFSong",
            extensions=(".dmf",),
            check_valid=is_valid_dmf,
            check_damaged=is_damaged_dmf,
            probe=probe_dmf,
            probe_bounded=lambda path, data, cap: probe_dmf(path, data, max_decompressed_bytes=cap),
            factory=DMFSong,
            header_bounded=True,
            binary_prefixes=(b".DelekDefleMask.",),
            needs_extended_head=True,
            might_match_head=_is_zlib_header,
        )
    )
