"""Furnace (.fur) multi-chip tracker format package."""

from __future__ import annotations

from ...probe import _FormatSpec, _is_zlib_header, _register_format
from .blocks import FurnaceSubsong, is_damaged_fur, is_valid_fur, probe_fur
from .chips import CHIP_TABLE, FurnaceChip, chip_channel_count, chip_name
from .effects import FURNACE_EFFECT_NAMES, decode_furnace_effect
from .instruments import (
    C64Feature,
    FDSFeature,
    FMFeature,
    FMOperator,
    FurnaceInstrument,
    FurnaceMacro,
    FurnaceSample,
    FurnaceWavetable,
    GBFeature,
    GBHwSeqEntry,
    N163Feature,
    NESFeature,
    OPLDrumsFeature,
    RawFeatureBlock,
    SampleMapFeature,
    SNESFeature,
    WaveSynthFeature,
)
from .song import FurnaceSong

__all__ = [
    "CHIP_TABLE",
    "C64Feature",
    "FDSFeature",
    "FMFeature",
    "FMOperator",
    "FURNACE_EFFECT_NAMES",
    "FurnaceChip",
    "FurnaceInstrument",
    "FurnaceMacro",
    "FurnaceSample",
    "FurnaceSong",
    "FurnaceSubsong",
    "FurnaceWavetable",
    "GBFeature",
    "GBHwSeqEntry",
    "N163Feature",
    "NESFeature",
    "OPLDrumsFeature",
    "RawFeatureBlock",
    "SNESFeature",
    "SampleMapFeature",
    "WaveSynthFeature",
    "chip_channel_count",
    "chip_name",
    "decode_furnace_effect",
]


def register() -> None:
    """Register the Furnace (.fur) format with ``pulseroll.probe``."""
    _register_format(
        _FormatSpec(
            name="fur",
            loader_name="FurnaceSong",
            extensions=(".fur",),
            check_valid=is_valid_fur,
            check_damaged=is_damaged_fur,
            probe=probe_fur,
            factory=FurnaceSong,
            header_bounded=True,
            binary_prefixes=(b"-Furnace module-",),
            needs_extended_head=True,
            might_match_head=_is_zlib_header,
        )
    )
